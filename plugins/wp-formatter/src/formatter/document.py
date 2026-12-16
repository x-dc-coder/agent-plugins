"""只读 DOCX 检查：段落锚点、样式事实与规范差异。"""
from __future__ import annotations

import hashlib
import re
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

from formatter.anchors.locate import document_paragraphs
from formatter.anchors.tminus import accepted_text
from formatter.engines.standalone_xml import _parse_xml, _story_parts, _validate_zip_or_raise
from formatter.errors import FormatterError
from formatter.io.fs import sha256_file
from formatter.schema.spec import FormatSpecV2

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
W = f"{{{W_NS}}}"
W14 = f"{{{W14_NS}}}"
_HEX8 = re.compile(r"^[0-9A-Fa-f]{8}$")


def _normalized_value(value: Any) -> Any:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    return value


def _style_facts(styles: etree._Element) -> list[dict[str, Any]]:
    defaults_root = styles.find(W + "docDefaults/" + W + "rPrDefault/" + W + "rPr")
    default_size = defaults_root.find(W + "sz") if defaults_root is not None else None
    default_size_pt = int(default_size.get(W + "val")) / 2 if default_size is not None and default_size.get(W + "val") else None
    facts: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for style in styles.findall(W + "style"):
        if style.get(W + "type") != "paragraph":
            continue
        name = style.find(W + "name")
        rpr, ppr = style.find(W + "rPr"), style.find(W + "pPr")
        fonts = rpr.find(W + "rFonts") if rpr is not None else None
        size = rpr.find(W + "sz") if rpr is not None else None
        spacing = ppr.find(W + "spacing") if ppr is not None else None
        indentation = ppr.find(W + "ind") if ppr is not None else None
        jc = ppr.find(W + "jc") if ppr is not None else None
        based = style.find(W + "basedOn")
        fact = {
            "style_id": style.get(W + "styleId", ""), "name": name.get(W + "val", "") if name is not None else "",
            "font": fonts.get(W + "ascii") if fonts is not None else None,
            "eastAsia": fonts.get(W + "eastAsia") if fonts is not None else None,
            "size_pt": int(size.get(W + "val")) / 2 if size is not None and size.get(W + "val") else None,
            "based_on": based.get(W + "val") if based is not None else None,
            "line_spacing_pt": int(spacing.get(W + "line")) / 20 if spacing is not None and spacing.get(W + "lineRule") == "exact" and spacing.get(W + "line") else None,
            "space_before_pt": int(spacing.get(W + "before")) / 20 if spacing is not None and spacing.get(W + "before") else None,
            "space_after_pt": int(spacing.get(W + "after")) / 20 if spacing is not None and spacing.get(W + "after") else None,
            "first_line_indent_pt": int(indentation.get(W + "firstLine")) / 20 if indentation is not None and indentation.get(W + "firstLine") else None,
            "alignment": jc.get(W + "val") if jc is not None else None,
        }
        facts.append(fact)
        by_id[fact["style_id"]] = fact

    def effective_size(fact: dict[str, Any], visiting: set[str]) -> float | None:
        if fact["size_pt"] is not None:
            return fact["size_pt"]
        parent = by_id.get(fact["based_on"] or "")
        if parent is not None and fact["style_id"] not in visiting:
            return effective_size(parent, visiting | {fact["style_id"]})
        return default_size_pt

    def effective_text(fact: dict[str, Any], key: str, visiting: set[str]) -> Any:
        if fact[key] is not None:
            return fact[key]
        parent = by_id.get(fact["based_on"] or "")
        if parent is not None and fact["style_id"] not in visiting:
            return effective_text(parent, key, visiting | {fact["style_id"]})
        return None

    for fact in facts:
        fact["size_pt"] = effective_size(fact, set())
        for key in ("font", "eastAsia"):
            fact[key] = effective_text(fact, key, set())
        # OOXML 省略 w:jc 时按默认左对齐复验。
        fact["alignment"] = effective_text(fact, "alignment", set()) or "left"
    return facts


def _canonical_font(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return {"simsun": "宋体", "宋体": "宋体", "simhei": "黑体", "黑体": "黑体"}.get(
        value.strip().casefold(), value.strip()
    )


def _style_name(rule: Any) -> str:
    names = {"body": "Body Text", "body_text": "Body Text", "normal": "Normal",
             "heading_1": "Heading 1", "heading1": "Heading 1", "heading_2": "Heading 2",
             "heading2": "Heading 2", "heading_3": "Heading 3", "heading3": "Heading 3",
             "heading_4": "Heading 4", "heading4": "Heading 4"}
    value = rule.final_value if isinstance(rule.final_value, dict) else {}
    explicit = value.get("style") or value.get("style_id")
    return str(explicit or names.get(rule.category.lower().replace("-", "_").replace(" ", "_"), rule.category))


def _rule_differences(spec: FormatSpecV2, styles: list[dict[str, Any]], section: etree._Element | None) -> list[dict[str, Any]]:
    findings = []
    aliases = {"font": "font", "ascii": "font", "latin": "font", "font_size": "size_pt", "size": "size_pt",
               "line_spacing_exact_pt": "line_spacing_pt", "space_before": "space_before_pt",
               "space_after": "space_after_pt", "first_line_indent": "first_line_indent_pt"}
    for rule in spec.rules:
        value = rule.final_value if isinstance(rule.final_value, dict) else {rule.attribute: rule.final_value}
        checks: list[tuple[str, Any, Any]] = []
        category = rule.category.lower().replace("-", "_").replace(" ", "_")
        if category in {"body", "body_text", "normal", "heading1", "heading_1", "heading2", "heading_2",
                        "heading3", "heading_3", "heading4", "heading_4", "first_paragraph", "image_caption",
                        "figure_caption", "table_caption", "caption", "code", "quote", "list"}:
            name = _style_name(rule)
            matches = [item for item in styles if item["style_id"].casefold() == name.casefold()
                       or item["name"].casefold() == name.casefold()]
            actual = matches[0] if len(matches) == 1 else {}
            for source, expected in value.items():
                fact = aliases.get(source, source)
                if fact in {"font", "eastAsia", "size_pt", "line_spacing_pt", "space_before_pt", "space_after_pt", "first_line_indent_pt", "alignment"}:
                    checks.append((fact, actual.get(fact), expected))
        elif section is not None and category in {"page", "paper", "section", "margin", "margins", "layout"}:
            targets = {"width_cm": (W + "pgSz", "w", 566.929), "page_width_pt": (W + "pgSz", "w", 20),
                       "height_cm": (W + "pgSz", "h", 566.929), "page_height_pt": (W + "pgSz", "h", 20),
                       "margin_top_pt": (W + "pgMar", "top", 20), "margin_bottom_pt": (W + "pgMar", "bottom", 20),
                       "margin_left_pt": (W + "pgMar", "left", 20), "margin_right_pt": (W + "pgMar", "right", 20)}
            for source, expected in value.items():
                if source not in targets:
                    continue
                tag, attr, factor = targets[source]
                node = section.find(tag)
                actual_value = int(node.get(W + attr)) / factor if node is not None and node.get(W + attr) else None
                checks.append((source, actual_value, expected))
        for fact, actual, expected in checks:
            if isinstance(actual, float) and isinstance(expected, (int, float)):
                equal = abs(actual - float(expected)) < 0.02
            elif fact == "alignment" and actual is not None:
                equal = str(actual).lower() == str(expected).lower() or str(actual).lower() == {"justify": "both", "left": "left", "center": "center", "right": "right"}.get(str(expected).lower(), "")
            elif fact in {"font", "eastAsia"}:
                equal = _canonical_font(actual) == _canonical_font(expected)
            else:
                equal = _normalized_value(actual) == _normalized_value(expected)
            if not equal:
                findings.append({"code": "STYLE_MISMATCH" if category not in {"page", "paper", "section", "margin", "margins", "layout"} else "LAYOUT_MISMATCH",
                                 "rule_id": rule.rule_id, "attribute": fact, "target": _style_name(rule) if category not in {"page", "paper", "section", "margin", "margins", "layout"} else "document",
                                 "actual": actual, "expected": expected, "repair_hint": f"按规范将 {fact} 设为 {expected}"})
    return findings


def inspect_document(docx_path: str | Path) -> dict[str, Any]:
    path = Path(docx_path).expanduser().resolve()
    names = _validate_zip_or_raise(path)
    with zipfile.ZipFile(path) as archive:
        document = _parse_xml(archive.read("word/document.xml"))
        styles = _parse_xml(archive.read("word/styles.xml")) if "word/styles.xml" in names else etree.Element(W + "styles")
        paragraphs = document_paragraphs(path)
        anchors = []
        for record in paragraphs:
            anchors.append({"container": record.container.to_dict(), "para_index_in_container": record.para_index_in_container,
                            "para_id": record.para_id, "style_id": record.style_id, "text_sha256": hashlib.sha256(accepted_text(record.element).encode("utf-8")).hexdigest(),
                            "object_count": record.object_count})
        section = document.find(f"{W}body/{W}sectPr")
        style_facts = _style_facts(styles)
        return {"docx_path": str(path), "docx_sha256": sha256_file(path), "paragraph_count": len(anchors),
                "story_count": len({item["container"]["part"] for item in anchors}), "anchors": anchors,
                "style_count": len(style_facts), "styles": style_facts,
                "style_statistics": {"total": len(style_facts), "named": sum(bool(item["name"]) for item in style_facts)},
                "ooxml_valid": True}


def lint_document(docx_path: str | Path, spec: FormatSpecV2) -> dict[str, Any]:
    inspection = inspect_document(docx_path)
    findings = []
    with zipfile.ZipFile(docx_path) as archive:
        names = archive.namelist()
        roots = {name: _parse_xml(archive.read(name)) for name in _story_parts(names)}
        styles = _parse_xml(archive.read("word/styles.xml")) if "word/styles.xml" in names else etree.Element(W + "styles")
        document = roots["word/document.xml"]
        section = document.find(f"{W}body/{W}sectPr")
        seen: set[str] = set()
        for part, root in roots.items():
            for paragraph in root.iter(W + "p"):
                para_id = paragraph.get(W14 + "paraId")
                valid = bool(para_id and _HEX8.fullmatch(para_id) and para_id.upper() not in {"00000000", "FFFFFFFF"})
                duplicate = bool(para_id and para_id.upper() in seen)
                if para_id:
                    seen.add(para_id.upper())
                if not valid or duplicate:
                    findings.append({"code": "PARA_ID_INVALID" if not valid else "PARA_ID_DUPLICATE",
                                     "part": part, "para_id": para_id, "target": para_id or "missing",
                                     "repair_hint": "为段落补种合法且全局唯一的 w14:paraId"})
        findings.extend(_rule_differences(spec, _style_facts(styles), section))
    status = "needs_confirmation" if spec.conflicts or spec.unresolved or spec.confirmation is None else "confirmed"
    return {"docx_sha256": inspection["docx_sha256"], "paragraph_count": inspection["paragraph_count"],
            "spec_sha256": spec.spec_sha256, "confirmation_status": status, "valid": not findings,
            "findings": findings, "repair_hints": [item["repair_hint"] for item in findings]}


__all__ = ["inspect_document", "lint_document"]
