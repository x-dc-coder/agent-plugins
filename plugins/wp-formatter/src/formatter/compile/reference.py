"""FormatSpec owner compilation and deterministic Pandoc reference.docx cache."""
from __future__ import annotations

import hashlib
import os
import platform
import re
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from lxml import etree

from formatter.compile.ops import FixOperation, compile_fix_plan
from formatter.compile.pandoc import PandocInfo, find_pandoc
from formatter.errors import FormatterError
from formatter.io.fs import atomic_write_bytes, sha256_bytes, sha256_file
from formatter.schema.spec import FormatSpecV2, NeedsConfirmationError, compute_reference_cache_key, compute_spec_sha256

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
W = f"{{{W_NS}}}"
PANDOC_OWNER = "pandoc_reference"
ENGINE_OWNER = "s0_s7_engine"
_OWNER_ALIASES = {
    "pandoc": PANDOC_OWNER, "pandoc_reference": PANDOC_OWNER, "reference": PANDOC_OWNER,
    "engine": ENGINE_OWNER, "s0_s7_engine": ENGINE_OWNER, "s0-s7": ENGINE_OWNER,
}
_STYLE_NAMES = {
    "body": ("Body Text", "BodyText"), "normal": ("Normal", "Normal"),
    "body_text": ("Body Text", "BodyText"), "first_paragraph": ("First Paragraph", "FirstParagraph"),
    "heading1": ("Heading 1", "Heading1"), "heading_1": ("Heading 1", "Heading1"),
    "heading2": ("Heading 2", "Heading2"), "heading_2": ("Heading 2", "Heading2"),
    "heading3": ("Heading 3", "Heading3"), "heading_3": ("Heading 3", "Heading3"),
    "heading4": ("Heading 4", "Heading4"), "heading_4": ("Heading 4", "Heading4"),
    "image_caption": ("Image Caption", "ImageCaption"), "figure_caption": ("Image Caption", "ImageCaption"),
    "table_caption": ("Table Caption", "TableCaption"),
    "code": ("Source Code", "SourceCode"), "code_block": ("Source Code", "SourceCode"),
    "quote": ("Block Text", "BlockText"), "block_quote": ("Block Text", "BlockText"),
    "list": ("Compact", "Compact"),
}
_PANDOC_CATEGORIES = {
    "page", "paper", "section", "single_section", "margin", "margins", "layout",
    "body", "normal", "body_text", "first_paragraph", "heading", "headings",
    "heading1", "heading2", "heading3", "heading4", "heading_1", "heading_2", "heading_3", "heading_4",
    "caption", "image_caption", "figure_caption", "table_caption", "code", "code_block",
    "quote", "block_quote", "list", "header", "footer", "toc", "seq",
}
_ENGINE_MARKERS = (
    "multi_section", "multisection", "table_cell", "run_mixed", "mixed_run", "hanging",
    "cross_reference", "complex_caption", "direct_format", "paragraph", "run",
)


def _error(message: str, **details: Any) -> FormatterError:
    return FormatterError("OWNER_CONFLICT", message, details=details)


def _explicit_owner(value: Any) -> str | None:
    if not isinstance(value, Mapping):
        return None
    owner = value.get("owner") or value.get("engine")
    if owner is None:
        return None
    normalized = str(owner).strip().lower()
    if normalized not in _OWNER_ALIASES:
        raise _error("未知 owner", owner=owner)
    return _OWNER_ALIASES[normalized]


def _default_owner(rule: Any) -> str:
    category = rule.category.strip().lower().replace("-", "_").replace(" ", "_")
    attribute = rule.attribute.strip().lower().replace("-", "_").replace(" ", "_")
    explicit = _explicit_owner(rule.final_value)
    if explicit:
        return explicit
    marker_text = " ".join((rule.rule_id, category, attribute)).lower()
    if category in _STYLE_NAMES:
        return PANDOC_OWNER
    if any(marker in marker_text for marker in _ENGINE_MARKERS):
        return ENGINE_OWNER
    if category in _PANDOC_CATEGORIES:
        return PANDOC_OWNER
    return ENGINE_OWNER


def _leaf(rule: Any) -> str:
    # category/attribute identify a format leaf; rule_id is provenance only.
    return f"{rule.category.strip().lower()}#{rule.attribute.strip().lower()}"


def _value_without_owner(rule: Any) -> Any:
    value = rule.final_value
    if isinstance(value, Mapping) and ("owner" in value or "engine" in value):
        return {key: item for key, item in value.items() if key not in {"owner", "engine"}}
    return value


def _numbering_mode(rule: Any) -> str | None:
    value = _value_without_owner(rule)
    marker = f"{rule.category} {rule.attribute} {rule.rule_id}".lower()
    if isinstance(value, Mapping):
        mode = value.get("numbering") or value.get("numbering_mode") or value.get("mode")
        if isinstance(mode, str) and mode.lower() in {"static", "seq"}:
            return mode.lower()
        if value.get("use_seq") is True or "SEQ" in str(value.get("field", "")).upper():
            return "seq"
    if "static_number" in marker or "numbering" in marker and "static" in str(value).lower():
        return "static"
    if "seq" in marker or "SEQ" in str(value):
        return "seq"
    return None


def require_confirmed_spec(spec: FormatSpecV2) -> str:
    if spec.confirmation is None:
        raise NeedsConfirmationError("冷启动需要已确认的 FormatSpecV2", details={"spec_id": spec.spec_id})
    digest = spec.spec_sha256 or compute_spec_sha256(spec)
    if spec.confirmation.spec_sha256 != digest or compute_spec_sha256(spec) != digest:
        raise NeedsConfirmationError("规范确认已失效，请重新确认", details={"spec_id": spec.spec_id})
    if spec.legacy_unverified:
        raise NeedsConfirmationError("旧规范缺少上游证据，需要重新确认", details={"spec_id": spec.spec_id})
    return digest


def compile_owners(spec: FormatSpecV2) -> dict[str, str]:
    """Assign one owner per category/attribute leaf and reject all competition."""
    if not isinstance(spec, FormatSpecV2):
        raise FormatterError("INVALID_INPUT", "reference 编译需要 FormatSpecV2")
    resolved: dict[str, str] = {}
    evidence: dict[str, list[str]] = {}
    numbering: dict[str, dict[str, list[str]]] = {}
    for rule in spec.rules:
        leaf = _leaf(rule)
        owner = _default_owner(rule)
        if leaf in resolved and resolved[leaf] != owner:
            raise _error("同一格式叶节点存在多 owner 竞争", leaf=leaf, owners=sorted({resolved[leaf], owner}))
        resolved[leaf] = owner
        evidence.setdefault(leaf, []).append(rule.rule_id)
        mode = _numbering_mode(rule)
        if mode:
            target = rule.category.strip().lower()
            numbering.setdefault(target, {}).setdefault(mode, []).append(rule.rule_id)
    for target, modes in sorted(numbering.items()):
        if "static" in modes and "seq" in modes:
            raise _error("静态编号与 SEQ 域并存", target=target,
                         static_rule_ids=sorted(modes["static"]), seq_rule_ids=sorted(modes["seq"]))
    return dict(sorted(resolved.items()))


def compiler_fingerprint() -> str:
    """Content hash of the actual compiler closure (A4), independent of mtimes."""
    digest = hashlib.sha256(b"wp.fmt-reference-compiler/1\0")
    for name in ("reference.py", "pandoc.py", "ops.py"):
        digest.update((Path(__file__).parent / name).read_bytes())
    return digest.hexdigest()


def platform_id() -> str:
    return f"{platform.system().lower()}-{platform.machine().lower()}-{platform.python_implementation().lower()}"


def _xml(data: bytes) -> etree._Element:
    return etree.fromstring(data, parser=etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))


def _serialize(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _element(parent: etree._Element, tag: str, attributes: Mapping[str, Any] | None = None) -> etree._Element:
    node = parent.find(W + tag)
    if node is None:
        node = etree.SubElement(parent, W + tag)
    for key, value in (attributes or {}).items():
        node.set(W + key, str(value))
    return node


def _number(value: Any, key: str) -> float:
    if isinstance(value, bool):
        raise FormatterError("INVALID_INPUT", f"格式数值不能为布尔值: {key}")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise FormatterError("INVALID_INPUT", f"无效格式数值 {key}={value!r}") from exc


def _style_id(rule: Any) -> tuple[str, str]:
    category = rule.category.strip().lower().replace("-", "_").replace(" ", "_")
    if category in _STYLE_NAMES:
        return _STYLE_NAMES[category]
    if category == "heading" and rule.attribute.strip().lower() in {"1", "2", "3", "4"}:
        return _STYLE_NAMES[f"heading{rule.attribute.strip()}"]
    value = _value_without_owner(rule)
    if isinstance(value, Mapping):
        for key in ("style", "style_id"):
            if isinstance(value.get(key), str) and value[key].strip():
                name = value[key].strip()
                return name, re.sub(r"[^A-Za-z0-9_]", "", name)
    return rule.category.strip(), re.sub(r"[^A-Za-z0-9_]", "", rule.category.strip()) or "CustomStyle"


def _ensure_style(root: etree._Element, rule: Any) -> etree._Element:
    name, style_id = _style_id(rule)
    for style in root.findall(W + "style"):
        if style.get(W + "styleId") == style_id or (
            style.find(W + "name") is not None
            and style.find(W + "name").get(W + "val") == name
        ):
            style.set(W + "styleId", style_id)
            return style
    style = etree.SubElement(root, W + "style", {W + "type": "paragraph", W + "styleId": style_id})
    _element(style, "name", {"val": name})
    _element(style, "basedOn", {"val": "Normal"})
    _element(style, "next", {"val": "Normal"})
    _element(style, "qFormat")
    return style


def _apply_style_value(style: etree._Element, rule: Any) -> None:
    value = _value_without_owner(rule)
    attr = rule.attribute.strip().lower().replace("-", "_").replace(" ", "_")
    params = dict(value) if isinstance(value, Mapping) else {attr: value}
    aliases = {
        "font_size": "size_pt", "size": "size_pt", "font": "ascii", "latin_font": "ascii",
        "latin": "ascii", "east_asia": "eastAsia", "font_cn": "eastAsia",
        "first_line_indent_chars": "firstLineChars", "first_line_indent": "first_line_indent_pt",
        "space_before": "space_before_pt", "space_after": "space_after_pt",
        "line_spacing_exact_pt": "line_spacing_pt", "line_spacing_multiple": "line_spacing",
        "keep_with_next": "keep_next", "jc": "alignment", "eastasia": "eastAsia",
        "firstlinechars": "firstLineChars", "firstlineindentchars": "firstLineChars",
    }
    for source, target in aliases.items():
        if source in params and target not in params:
            params[target] = params[source]
    rpr = style.find(W + "rPr")
    ppr = style.find(W + "pPr")
    if any(key in params for key in ("ascii", "hAnsi", "eastAsia", "cs", "size_pt", "bold", "italic")):
        if rpr is None:
            rpr = etree.SubElement(style, W + "rPr")
        fonts = {key: params[key] for key in ("ascii", "hAnsi", "eastAsia", "cs") if params.get(key) is not None}
        if "ascii" in fonts:
            fonts.setdefault("hAnsi", fonts["ascii"])
        if fonts:
            node = _element(rpr, "rFonts")
            for key, val in fonts.items():
                node.set(W + key, str(val))
        if params.get("size_pt") is not None:
            size = _number(params["size_pt"], "size_pt")
            if size <= 0:
                raise FormatterError("INVALID_INPUT", "字号必须为正数")
            for tag in ("sz", "szCs"):
                _element(rpr, tag, {"val": int(round(size * 2))})
        for key, tag in (("bold", "b"), ("italic", "i")):
            if params.get(key) is not None:
                _element(rpr, tag, {"val": "1" if params[key] else "0"})
    paragraph_keys = {"alignment", "line_spacing", "line_spacing_pt", "space_before_pt", "space_after_pt",
                      "first_line_indent_pt", "left_indent_pt", "right_indent_pt", "firstLineChars", "keep_next"}
    if paragraph_keys.intersection(params):
        if ppr is None:
            ppr = etree.SubElement(style, W + "pPr")
        spacing = {key: params[key] for key in ("space_before_pt", "space_after_pt", "line_spacing_pt", "line_spacing") if params.get(key) is not None}
        if spacing:
            node = _element(ppr, "spacing")
            if spacing.get("space_before_pt") is not None:
                node.set(W + "before", str(int(round(_number(spacing["space_before_pt"], "before") * 20))))
            if spacing.get("space_after_pt") is not None:
                node.set(W + "after", str(int(round(_number(spacing["space_after_pt"], "after") * 20))))
            if spacing.get("line_spacing_pt") is not None:
                node.set(W + "line", str(int(round(_number(spacing["line_spacing_pt"], "line") * 20))))
                node.set(W + "lineRule", "exact")
            elif spacing.get("line_spacing") is not None:
                node.set(W + "line", str(int(round(_number(spacing["line_spacing"], "line") * 240))))
                node.set(W + "lineRule", "auto")
        indentation = {key: params[key] for key in ("first_line_indent_pt", "left_indent_pt", "right_indent_pt", "firstLineChars") if params.get(key) is not None}
        if indentation:
            node = _element(ppr, "ind")
            for key, xml_key in (("first_line_indent_pt", "firstLine"), ("left_indent_pt", "left"), ("right_indent_pt", "right")):
                if indentation.get(key) is not None:
                    node.set(W + xml_key, str(int(round(_number(indentation[key], key) * 20))))
            if indentation.get("firstLineChars") is not None:
                node.set(W + "firstLineChars", str(int(_number(indentation["firstLineChars"], "firstLineChars"))))
        if params.get("alignment") is not None:
            alignment = str(params["alignment"]).lower()
            alignment = {"justify": "both", "left": "left", "center": "center", "right": "right", "both": "both", "distribute": "distribute"}.get(alignment, alignment)
            _element(ppr, "jc", {"val": alignment})
        if params.get("keep_next") is not None:
            _element(ppr, "keepNext", {"val": "1" if params["keep_next"] else "0"})


def _rule_value(rule: Any) -> dict[str, Any]:
    value = _value_without_owner(rule)
    return dict(value) if isinstance(value, Mapping) else {rule.attribute: value}


def _paragraph_xml(text: str = "", alignment: str = "center", page_field: bool = False) -> bytes:
    root = etree.Element(W + "p", nsmap={"w": W_NS})
    if alignment:
        ppr = etree.SubElement(root, W + "pPr")
        etree.SubElement(ppr, W + "jc", {W + "val": alignment})
    if text:
        run = etree.SubElement(root, W + "r")
        etree.SubElement(run, W + "t").text = text
    if page_field:
        for kind, payload in (("begin", None), ("instruction", " PAGE "), ("separate", None), ("value", "1"), ("end", None)):
            run = etree.SubElement(root, W + "r")
            if kind == "instruction":
                node = etree.SubElement(run, W + "instrText", {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
                node.text = payload
            elif kind == "value":
                etree.SubElement(run, W + "t").text = payload
            else:
                etree.SubElement(run, W + "fldChar", {W + "fldCharType": kind})
    return _serialize(root)


def _hdrftr_xml(text: str) -> bytes:
    root = etree.Element(W + "hdr", nsmap={"w": W_NS})
    root.append(_xml(_paragraph_xml(text)))
    return _serialize(root)


def _apply_page_and_stories(parts: dict[str, bytes], spec: FormatSpecV2, owners: Mapping[str, str]) -> None:
    document = _xml(parts["word/document.xml"])
    body = document.find(W + "body")
    if body is None:
        raise FormatterError("INVALID_INPUT", "Pandoc reference 缺少 body")
    sections = list(document.iter(W + "sectPr"))
    if len(sections) != 1:
        raise FormatterError("INVALID_INPUT", "Pandoc 默认模板必须只有一个节", details={"sections": len(sections)})
    section = sections[0]
    for rule in spec.rules:
        if owners.get(_leaf(rule)) != PANDOC_OWNER:
            continue
        category = rule.category.strip().lower().replace("-", "_").replace(" ", "_")
        params = _rule_value(rule)
        if category in {"page", "paper"}:
            size = _element(section, "pgSz")
            for source, target in (("page_width_pt", "w"), ("page_height_pt", "h"), ("width_cm", "w"), ("height_cm", "h")):
                if params.get(source) is not None:
                    value = _number(params[source], source)
                    size.set(W + target, str(int(round(value * (566.929 if "cm" in source else 20)))))
        if category in {"page", "paper", "section", "single_section", "margin", "margins", "layout"}:
            margins = _element(section, "pgMar")
            for key, target in (("margin_top_pt", "top"), ("margin_bottom_pt", "bottom"),
                                ("margin_left_pt", "left"), ("margin_right_pt", "right"),
                                ("header_distance_pt", "header"), ("footer_distance_pt", "footer")):
                if params.get(key) is not None:
                    margins.set(W + target, str(int(round(_number(params[key], key) * 20))))
            title_pg = section.find(W + "titlePg")
            if params.get("different_first_page") is False and title_pg is not None:
                section.remove(title_pg)
    # Exactly one static header/footer story for the single reference section.
    relationships = _xml(parts["word/_rels/document.xml.rels"])
    used_ids = {node.get("Id") for node in relationships}
    next_id = 1
    for which, kind in (("header", "header"), ("footer", "footer")):
        rules = [rule for rule in spec.rules if rule.category.strip().lower() == which and owners.get(_leaf(rule)) == PANDOC_OWNER]
        if not rules:
            continue
        values = {key: val for rule in rules for key, val in _rule_value(rule).items()}
        part_name = f"word/{kind}1.xml"
        parts[part_name] = _hdrftr_xml(str(values.get("text", "")))
        if values.get("page_number") or values.get("page_field") or kind == "footer" and values.get("page"):
            parts[part_name] = _paragraph_xml("", str(values.get("alignment", "center")), True)
        while f"rId{next_id}" in used_ids:
            next_id += 1
        rel_id = f"rId{next_id}"
        used_ids.add(rel_id)
        etree.SubElement(relationships, f"{{{R_NS}}}Relationship", {
            "Id": rel_id, "Type": f"{REL_NS}/{kind}", "Target": f"{kind}1.xml",
        })
        _element(section, f"{kind}Reference", {"type": "default"})
        reference = section.find(W + f"{kind}Reference")
        reference.set(f"{{{R_NS}}}id", rel_id)
        types = _xml(parts["[Content_Types].xml"])
        etree.SubElement(types, f"{{{CT_NS}}}Override", {
            "PartName": f"/{part_name}",
            "ContentType": f"application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}+xml",
        })
        parts["[Content_Types].xml"] = _serialize(types)
    parts["word/document.xml"] = _serialize(document)
    parts["word/_rels/document.xml.rels"] = _serialize(relationships)


def build_reference_docx(default_bytes: bytes, spec: FormatSpecV2) -> bytes:
    owners = compile_owners(spec)
    with zipfile.ZipFile(__import__("io").BytesIO(default_bytes)) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    styles = _xml(parts["word/styles.xml"])
    for rule in spec.rules:
        if owners.get(_leaf(rule)) != PANDOC_OWNER:
            continue
        category = rule.category.strip().lower().replace("-", "_").replace(" ", "_")
        if category in _STYLE_NAMES or category == "heading" and rule.attribute.strip() in {"1", "2", "3", "4"}:
            _apply_style_value(_ensure_style(styles, rule), rule)
    parts["word/styles.xml"] = _serialize(styles)
    _apply_page_and_stories(parts, spec, owners)
    output = __import__("io").BytesIO()
    # Fixed order, timestamps and permissions make output reproducible byte-for-byte.
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name in sorted(parts):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, parts[name], compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return output.getvalue()


def _default_reference_bytes(pandoc: PandocInfo) -> bytes:
    try:
        completed = subprocess.run(
            [pandoc.path, "--print-default-data-file", "reference.docx"],
            check=False, capture_output=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FormatterError("PANDOC_FAILED", "读取 Pandoc 默认 reference.docx 失败", details={"cause": str(exc)}) from exc
    if completed.returncode != 0 or not completed.stdout.startswith(b"PK"):
        raise FormatterError("PANDOC_FAILED", "Pandoc 默认 reference.docx 无效", details={"stderr": completed.stderr.decode("utf-8", "replace")})
    return completed.stdout


@dataclass(frozen=True)
class ReferenceCompilation:
    path: str
    cache_key: str
    spec_sha256: str
    pandoc_version: str
    cache_hit: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path, "cache_key": self.cache_key, "spec_sha256": self.spec_sha256,
            "pandoc_version": self.pandoc_version, "cache_hit": self.cache_hit,
        }


class ReferenceCache:
    def __init__(self, cache_dir: str | Path | None = None):
        self.cache_dir = Path(cache_dir).expanduser().resolve() if cache_dir else Path.home() / ".wp-formatter/cache/templates"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def get_or_build(self, spec: FormatSpecV2, *, pandoc: PandocInfo | None = None) -> ReferenceCompilation:
        spec_sha = require_confirmed_spec(spec)
        owners = compile_owners(spec)
        pandoc = pandoc or find_pandoc()
        key = compute_reference_cache_key(spec_sha, compiler_fingerprint(), pandoc.version, platform_id())
        target = self.cache_dir / f"{key}.docx"
        metadata_path = self.cache_dir / f"{key}.json"
        if target.is_file() and metadata_path.is_file():
            try:
                import json
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                if metadata.get("sha256") == sha256_file(target) and metadata.get("cache_key") == key:
                    return ReferenceCompilation(str(target), key, spec_sha, pandoc.version, True)
            except (OSError, ValueError):
                pass
        data = build_reference_docx(_default_reference_bytes(pandoc), spec)
        atomic_write_bytes(target, data)
        digest = sha256_bytes(data)
        atomic_write_bytes(metadata_path, (
            '{"cache_key":"' + key + '","sha256":"' + digest + '","owners":'
            + __import__("json").dumps(owners, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + '}'
        ).encode("utf-8"))
        return ReferenceCompilation(str(target), key, spec_sha, pandoc.version, False)


def compile_engine_operations(
    spec: FormatSpecV2,
    *,
    before_sha256: str,
    mode: str = "docx",
) -> tuple[Any, dict[str, str]]:
    """Compile engine-owned rules for DOCX intake or direct overrides for MD."""
    if mode not in {"docx", "md"}:
        raise FormatterError("INVALID_INPUT", "mode 必须为 docx 或 md")
    owners = compile_owners(spec)
    spec_sha = spec.spec_sha256 or compute_spec_sha256(spec)
    operations: list[FixOperation] = []
    for index, rule in enumerate(spec.rules):
        owner = owners[_leaf(rule)]
        category = rule.category.strip().lower().replace("-", "_").replace(" ", "_")
        if mode == "md" and owner == PANDOC_OWNER:
            continue
        if mode == "docx" and category in _STYLE_NAMES or mode == "md" and owner == ENGINE_OWNER and category in _STYLE_NAMES:
            operations.append(FixOperation(
                op_id=f"rule-{index:04d}", phase="S2", kind="style_define",
                target=_style_id(rule)[0], owner=ENGINE_OWNER,
                params={"style": _style_id(rule)[0], **_rule_value(rule)},
            ))
            continue
        if mode == "docx" and owner == PANDOC_OWNER and category in {"page", "paper", "section", "single_section", "margin", "margins"}:
            params = _rule_value(rule)
            operations.append(FixOperation(
                op_id=f"rule-{index:04d}", phase="S1", kind="section_setup", target="document",
                owner=ENGINE_OWNER, params=params,
            ))
            continue
        params = _rule_value(rule)
        attribute = rule.attribute.lower()
        if category in {"run", "run_format", "run_mixed", "mixed_run"} or attribute.startswith("run_"):
            operations.append(FixOperation(op_id=f"rule-{index:04d}", phase="S3", kind="run_format", target="document", owner=ENGINE_OWNER, params=params))
        elif category in {"paragraph", "direct_format"} or attribute.startswith("paragraph_"):
            operations.append(FixOperation(op_id=f"rule-{index:04d}", phase="S3", kind="paragraph_format", target="document", owner=ENGINE_OWNER, params=params))
        elif category in {"header", "footer"}:
            kind = "header_footer"
            params.setdefault("which", category)
            operations.append(FixOperation(op_id=f"rule-{index:04d}", phase="S4", kind=kind, target="document", owner=ENGINE_OWNER, params=params))
        elif category in {"table_cell", "table"}:
            operations.append(FixOperation(op_id=f"rule-{index:04d}", phase="S5", kind="table_format", target="document", owner=ENGINE_OWNER, params=params))
        elif _numbering_mode(rule) == "seq" or category in {"caption", "seq", "complex_caption"}:
            kind = "caption_seq" if _numbering_mode(rule) == "seq" else "caption"
            operations.append(FixOperation(op_id=f"rule-{index:04d}", phase="S5", kind=kind, target="document", owner=ENGINE_OWNER, params=params))
        elif category in {"toc"}:
            operations.append(FixOperation(op_id=f"rule-{index:04d}", phase="S6", kind="update_toc", target="document", owner=ENGINE_OWNER, params=params))
        elif owner == ENGINE_OWNER:
            # Remaining declarative properties are paragraph-level overrides.
            operations.append(FixOperation(op_id=f"rule-{index:04d}", phase="S3", kind="paragraph_format", target="document", owner=ENGINE_OWNER, params=params))
    plan = compile_fix_plan(operations, before_sha256=before_sha256, spec_sha256=spec_sha, owner_map=owners)
    return plan, owners


__all__ = [
    "ENGINE_OWNER", "PANDOC_OWNER", "ReferenceCache", "ReferenceCompilation",
    "build_reference_docx", "compile_engine_operations", "compile_owners",
    "compiler_fingerprint", "platform_id", "require_confirmed_spec",
]
