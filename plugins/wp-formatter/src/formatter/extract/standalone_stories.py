"""Self-contained OOXML extraction of all stories and the thirteen W3.1 properties."""
from __future__ import annotations

import hashlib
import posixpath
import unicodedata
import zipfile
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from lxml import etree

from formatter.io.fs import canonical_json

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
W = f"{{{W_NS}}}"
A = f"{{{A_NS}}}"
W_UNDEFINED = 9999999
ATTRIBUTES = (
    "font", "latin_font", "font_size", "bold", "italic", "alignment",
    "line_spacing", "space_before", "space_after", "first_line_indent",
    "left_indent", "keep_next", "snap_to_grid",
)
CONFIDENCES = frozenset({"verified_com", "verified_xml", "inferred_low_sample", "missing_gap"})
SOURCE_CHANNELS = frozenset({"template_observed", "user_explicit", "preset_fallback", "agent_derived"})
STORY_PART_RE = __import__("re").compile(r"^word/(document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml$")


def _short_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()[:16]


def _canonical_number(value: Any) -> Any:
    return None if value is None else round(float(value), 6)


FONT_ALIASES = {
    "simsun": "宋体", "simhei": "黑体", "kaiti": "楷体", "fangsong": "仿宋",
    "microsoft yahei": "微软雅黑", "dengxian": "等线", "nsimsun": "新宋体",
    "arial": "Arial", "times new roman": "Times New Roman",
}


def canonical_font_name(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    return FONT_ALIASES.get(stripped.casefold(), stripped)


def normalize_property_value(attribute: str, value: Any) -> Any:
    """Canonical comparison/value form; raw conversion evidence stays in the report."""
    if attribute in {"font", "latin_font"}:
        return canonical_font_name(value)
    if value is None or not isinstance(value, dict):
        return deepcopy(value)
    if attribute == "line_spacing":
        keys = ("rule", "pt") if value.get("rule") in {"at_least", "exactly"} else ("rule", "lines") if value.get("rule") == "multiple" else ("rule",)
        return {key: value.get(key) for key in keys}
    if attribute in {"space_before", "space_after"}:
        return {"pt": _canonical_number(value.get("pt")), "lines": _canonical_number(value.get("lines"))}
    if attribute in {"first_line_indent", "left_indent"}:
        return {"chars": _canonical_number(value.get("chars")), "pt": _canonical_number(value.get("pt"))}
    return deepcopy(value)


def _on_off(node: etree._Element | None) -> bool | None:
    if node is None:
        return None
    value = node.get(W + "val")
    if value is None:
        return True
    return value.strip().lower() not in {"0", "false", "off", "no"}


def _number(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _is_undefined(value: Any) -> bool:
    return value is None or value == W_UNDEFINED or str(value).strip() in {"", "9999999", "mixed"}


def _cjk_weight(text: str) -> int:
    return sum(1 for char in text if "\u3400" <= char <= "\u9fff" or "\uf900" <= char <= "\ufaff")


def _latin_weight(text: str) -> int:
    return sum(1 for char in text if char.isalpha() and "LATIN" in unicodedata.name(char, ""))


def _host_text(paragraph: etree._Element) -> str:
    """Text belonging to the paragraph's own story, excluding nested text boxes."""
    pieces: list[str] = []
    for node in paragraph.iter():
        if node.tag == W + "txbxContent":
            continue
        if node.tag in {W + "t", W + "delText", W + "instrText"}:
            pieces.append(node.text or "")
        elif node.tag in {W + "tab", W + "br", W + "cr"}:
            pieces.append(" ")
    return "".join(pieces)


def _container(paragraph: etree._Element, part: str, counters: dict[str, int]) -> dict[str, Any]:
    ancestors = list(paragraph.iterancestors())
    table_path: list[list[int]] = []
    for ancestor in ancestors:
        if ancestor.tag != W + "tbl":
            continue
        parent = ancestor.getparent()
        if parent is None:
            continue
        table_index = sum(1 for item in parent if item.tag == W + "tbl" and list(parent).index(item) <= list(parent).index(ancestor))
        row = next((item for item in ancestor if item.tag == W + "tr" and paragraph in list(item.iterancestors())), None)
        row_index = list(ancestor).index(row) if row is not None else 0
        cell = next((item for item in row if item.tag == W + "tc" and paragraph in list(item.iterancestors())), None) if row is not None else None
        cell_index = list(row).index(cell) if cell is not None else 0
        table_path.append([table_index, row_index, cell_index])
    table_path.reverse()
    textbox_id = None
    story = posixpath.basename(part).removesuffix(".xml")
    for ancestor in ancestors:
        if ancestor.tag == W + "txbxContent":
            counters["textbox"] = counters.get("textbox", 0) + 1
            textbox_id = f"txbx_{counters['textbox']}"
            story = "textbox"
            break
    if not textbox_id:
        story = next((name for prefix, name in (("header", "header"), ("footer", "footer"), ("footnote", "footnote"), ("endnote", "endnote"), ("comment", "comment")) if story.startswith(prefix)), "body")
    return {"story": story, "part": part, "table_path": table_path, "textbox_id": textbox_id}


def _iter_paragraphs(root: etree._Element, part: str) -> Iterator[tuple[etree._Element, dict[str, Any], int]]:
    counters = {"textbox": 0}
    container_counts: dict[str, int] = {}
    # A DOM walk keeps host and text-box paragraphs distinct while retaining table paths.
    def walk(parent: etree._Element) -> Iterator[tuple[etree._Element, dict[str, Any], int]]:
        for child in parent:
            if child.tag == W + "p":
                container = _container(child, part, counters)
                key = canonical_json(container)
                index = container_counts.get(key, 0)
                container_counts[key] = index + 1
                yield child, container, index
                for nested in child.iter(W + "txbxContent"):
                    yield from walk(nested)
            elif child.tag == W + "tbl":
                for row in child.findall(W + "tr"):
                    for cell in row.findall(W + "tc"):
                        yield from walk(cell)
            elif child.tag != W + "txbxContent":
                yield from walk(child)
    yield from walk(root)


def _resolve_theme(theme: etree._Element | None, token: str | None) -> str | None:
    if not token or not token.startswith(("major", "minor")):
        return token
    scheme = token[:5]
    suffix = token[5:]
    if theme is None:
        return None
    group = theme.find(f".//{A}fontScheme/{A}{scheme}Font")
    if group is None:
        return None
    tag_suffix = {"eastasia": "ea", "hans": "ea", "hant": "ea", "ascii": "latin", "hansi": "latin", "cs": "cs"}.get(suffix.lower(), suffix.lower())
    node = group.find(A + tag_suffix)
    return node.get("typeface") if node is not None else None


@dataclass
class ExtractionResult:
    paragraphs: list[dict[str, Any]] = field(default_factory=list)
    styles: dict[str, dict[str, Any]] = field(default_factory=dict)
    defaults: dict[str, Any] = field(default_factory=dict)
    evidence: dict[str, Any] = field(default_factory=dict)
    gaps: list[dict[str, Any]] = field(default_factory=list)

    def report_payload(self, tpl_sha256: str | None, *, extracted_at: str | None = None) -> dict[str, Any]:
        return {
            "tpl_sha256": tpl_sha256,
            "styles": self.styles,
            "paragraphs": self.paragraphs,
            "conflicts": [],
            "evidence": self.evidence,
            "sample_count": len(self.paragraphs),
            "extracted_at": extracted_at,
        }


class _XmlReader:
    def __init__(self, archive: zipfile.ZipFile):
        self.archive = archive
        self.names = set(archive.namelist())
        self.style_root = self._root("word/styles.xml")
        self.settings_root = self._root("word/settings.xml")
        self.theme = self._root("word/theme/theme1.xml")
        self.style_nodes = {node.get(W + "styleId", ""): node for node in self.style_root.findall(W + "style")}
        self.default_style = next((key for key, node in self.style_nodes.items() if node.get(W + "type") == "paragraph" and _on_off(node) is not None and node.get(W + "default") in {"1", "true", "on"}), "Normal")
        self.style_cache: dict[str, dict[str, Any]] = {}
        doc_defaults = self.style_root.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr")
        self.default_run = doc_defaults if doc_defaults is not None else etree.Element(W + "rPr")
        pdefaults = self.style_root.find(f"{W}docDefaults/{W}pPrDefault/{W}pPr")
        self.default_paragraph = pdefaults if pdefaults is not None else etree.Element(W + "pPr")
        self._style_chain: dict[str, list[str]] = {}

    def _root(self, name: str) -> etree._Element:
        if name not in self.names:
            return etree.Element(W + "root")
        return etree.fromstring(self.archive.read(name))

    def chain(self, style_id: str) -> list[str]:
        if style_id in self._style_chain:
            return self._style_chain[style_id]
        chain: list[str] = []
        current = style_id
        seen: set[str] = set()
        while current and current not in seen:
            seen.add(current)
            node = self.style_nodes.get(current)
            if node is None:
                break
            chain.append(current)
            based = node.find(W + "basedOn")
            current = based.get(W + "val", "") if based is not None else ""
        self._style_chain[style_id] = chain
        return chain

    def _font_attr(self, rpr: etree._Element | None, slot: str) -> str | None:
        if rpr is None:
            return None
        fonts = rpr.find(W + "rFonts")
        if fonts is None:
            return None
        value = fonts.get(W + slot)
        theme_value = fonts.get(slot + "Theme") or fonts.get(W + slot + "Theme")
        return _resolve_theme(self.theme, theme_value) if theme_value else value

    def _font_property(self, rpr: etree._Element | None, slot: str) -> str | None:
        value = self._font_attr(rpr, slot)
        return None if _is_undefined(value) else value

    def _size_property(self, rpr: etree._Element | None) -> float | None:
        if rpr is None:
            return None
        node = rpr.find(W + "sz")
        value = _number(node.get(W + "val")) if node is not None else None
        return value / 2 if value is not None and value > 0 else None

    def _bool_property(self, rpr: etree._Element | None, name: str) -> bool | None:
        return _on_off(rpr.find(W + name)) if rpr is not None else None

    def style_properties(self, style_id: str, host_size: float | None = None) -> dict[str, Any]:
        if style_id in self.style_cache:
            return deepcopy(self.style_cache[style_id])
        values: dict[str, Any] = {}
        for key in reversed(self.chain(style_id or self.default_style)):
            node = self.style_nodes[key]
            rpr = node.find(W + "rPr")
            ppr = node.find(W + "pPr")
            candidates = {
                "font": self._font_property(rpr, "eastAsia"),
                "latin_font": self._font_property(rpr, "ascii"),
                "font_size": self._size_property(rpr),
                "bold": self._bool_property(rpr, "b"),
                "italic": self._bool_property(rpr, "i"),
                "alignment": self._alignment(ppr),
                "keep_next": _on_off(ppr.find(W + "keepNext")) if ppr is not None else None,
            }
            spacing = ppr.find(W + "spacing") if ppr is not None else None
            ind = ppr.find(W + "ind") if ppr is not None else None
            candidates.update({
                "line_spacing": self._line_spacing(spacing),
                "space_before": self._space(spacing, "before", host_size),
                "space_after": self._space(spacing, "after", host_size),
                "first_line_indent": self._indent(ind, "firstLine", host_size),
                "left_indent": self._indent(ind, "left", host_size),
                "snap_to_grid": self._snap(ppr),
            })
            values.update({key: value for key, value in candidates.items() if value is not None})
        self.style_cache[style_id] = deepcopy(values)
        return values

    def _alignment(self, ppr: etree._Element | None) -> str | None:
        node = ppr.find(W + "jc") if ppr is not None else None
        value = node.get(W + "val") if node is not None else None
        return {"start": "left", "end": "right", "justify": "both", "distribute": "distribute", "left": "left", "center": "center", "right": "right", "both": "both"}.get(value or "")

    def _line_spacing(self, spacing: etree._Element | None) -> dict[str, Any] | None:
        if spacing is None:
            return None
        rule = spacing.get(W + "lineRule", "auto")
        line = _number(spacing.get(W + "line"))
        if line is None:
            return None
        if rule == "auto":
            if line == 240:
                return {"rule": "single"}
            if line == 360:
                return {"rule": "one_point_five"}
            if line == 480:
                return {"rule": "double"}
            return {"rule": "multiple", "lines": round(line / 240, 4)}
        return {"rule": "at_least" if rule == "atLeast" else "exactly", "pt": round(line / 20, 4)}

    def _space(self, spacing: etree._Element | None, edge: str, host_size: float | None) -> dict[str, Any] | None:
        if spacing is None:
            return None
        raw = spacing.get(W + edge)
        points = _number(raw)
        if points is None:
            # OOXML also permits spacing lines; Word normally normalizes these to twips.
            lines = _number(spacing.get(W + edge + "Lines"))
            if lines is None:
                return None
            return {"pt": round(lines * (host_size or 0), 4), "lines": lines, "conversion_basis": "host_font_size_pt"}
        points /= 20
        basis = host_size if host_size and host_size > 0 else None
        return {"pt": round(points, 4), "lines": round(points / basis, 4) if basis else None, "conversion_basis": "host_font_size_pt"}

    def _indent(self, ind: etree._Element | None, edge: str, host_size: float | None) -> dict[str, Any] | None:
        if ind is None:
            return None
        chars_node = ind.get(W + edge + "Chars")
        chars = _number(chars_node)
        points = _number(ind.get(W + edge))
        points = points / 20 if points is not None else None
        if chars is not None:
            return {"chars": round(chars / 100, 4), "pt": round(chars / 100 * (host_size or 0), 4) if host_size else None, "basis": "firstLineChars/100" if edge == "firstLine" else "leftChars/100", "host_font_size_pt": host_size}
        if points is not None:
            return {"chars": round(points / host_size, 4) if host_size else None, "pt": round(points, 4), "basis": "twips/20", "host_font_size_pt": host_size}
        return None

    def _snap(self, ppr: etree._Element | None) -> bool | None:
        if ppr is not None and ppr.find(W + "snapToGrid") is not None:
            return _on_off(ppr.find(W + "snapToGrid"))
        return None

    def default_snap(self) -> bool:
        value = self._snap(self.default_paragraph)
        if value is not None:
            return value
        # Some producers place the default on docDefaults/ pPrDefault directly.
        value = _on_off(self.style_root.find(f"{W}docDefaults/{W}pPrDefault/{W}pPr/{W}snapToGrid"))
        return True if value is None else value

    def run_properties(self, run: etree._Element, inherited_rpr: etree._Element | None = None) -> etree._Element:
        merged = etree.Element(W + "rPr")
        if inherited_rpr is not None:
            for child in inherited_rpr:
                merged.append(deepcopy(child))
        rpr = run.find(W + "rPr")
        if rpr is not None:
            for child in rpr:
                for old in list(merged):
                    if old.tag == child.tag:
                        merged.remove(old)
                merged.append(deepcopy(child))
        return merged

    def _runs(self, paragraph: etree._Element) -> list[tuple[etree._Element, str]]:
        runs: list[tuple[etree._Element, str]] = []
        for run in paragraph.iter(W + "r"):
            if any(ancestor.tag == W + "txbxContent" for ancestor in run.iterancestors()):
                continue
            text = "".join(node.text or "" for node in run.iter() if node.tag in {W + "t", W + "delText"})
            runs.append((run, text))
        return runs

    def _weighted(self, candidates: list[tuple[str | None, int]], attribute: str) -> tuple[Any, dict[str, Any]]:
        weights = Counter()
        for value, weight in candidates:
            if value and weight > 0:
                weights[value] += weight
        total = sum(weights.values())
        if not weights:
            return None, {"reason": "没有可用字符权重", "candidates": []}
        ranked = weights.most_common()
        tied = len(ranked) > 1 and ranked[0][1] == ranked[1][1]
        ratio = ranked[0][1] / total
        record = {"weighted_ratio": round(ratio, 6), "candidates": [{"value": value, "weight": weight} for value, weight in ranked], "total_weight": total, "tied": tied}
        if tied or ratio < 0.60:
            return None, {**record, "reason": "并列主频" if tied else "主频占比低于 0.60"}
        return ranked[0][0], record

    def paragraph_properties(self, paragraph: etree._Element, style_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        effective = self.style_properties(style_id)
        default_run = self.style_properties("", self.default_size())
        values: dict[str, Any] = {"font": self._font_property(self.default_run, "eastAsia"), "latin_font": self._font_property(self.default_run, "ascii"), "font_size": self._size_property(self.default_run), "bold": self._bool_property(self.default_run, "b"), "italic": self._bool_property(self.default_run, "i"), **effective}
        ppr = paragraph.find(W + "pPr")
        pmark = ppr.find(W + "pPrChange") if ppr is not None else None
        paragraph_rpr = ppr.find(W + "rPr") if ppr is not None else None
        run_evidence: list[dict[str, Any]] = []
        font_values: dict[str, list[tuple[str | None, int]]] = {"font": [], "latin_font": []}
        size_values: list[tuple[float | None, int]] = []
        bool_values: dict[str, list[bool]] = {"bold": [], "italic": []}
        for run, text in self._runs(paragraph):
            rpr = self.run_properties(run, paragraph_rpr)
            font_values["font"].append((self._font_property(rpr, "eastAsia"), _cjk_weight(text)))
            font_values["latin_font"].append((self._font_property(rpr, "ascii"), _latin_weight(text)))
            size_values.append((self._size_property(rpr), len(text)))
            bool_values["bold"].append(self._bool_property(rpr, "b"))
            bool_values["italic"].append(self._bool_property(rpr, "i"))
            run_evidence.append({"text_weight": len(text), "font": self._font_property(rpr, "eastAsia"), "latin_font": self._font_property(rpr, "ascii"), "font_size": self._size_property(rpr)})
        direct: dict[str, Any] = {}
        if paragraph_rpr is not None:
            direct.update({"font": self._font_property(paragraph_rpr, "eastAsia"), "latin_font": self._font_property(paragraph_rpr, "ascii"), "font_size": self._size_property(paragraph_rpr), "bold": self._bool_property(paragraph_rpr, "b"), "italic": self._bool_property(paragraph_rpr, "i")})
        single_sizes = [item[0] for item in size_values if item[0] is not None]
        host_size = direct.get("font_size") or values.get("font_size") or (single_sizes[0] if len(set(single_sizes)) == 1 and single_sizes else None)
        spacing = ppr.find(W + "spacing") if ppr is not None else None
        ind = ppr.find(W + "ind") if ppr is not None else None
        direct.update({
            "alignment": self._alignment(ppr), "line_spacing": self._line_spacing(spacing),
            "space_before": self._space(spacing, "before", host_size), "space_after": self._space(spacing, "after", host_size),
            "first_line_indent": self._indent(ind, "firstLine", host_size), "left_indent": self._indent(ind, "left", host_size),
            "keep_next": _on_off(ppr.find(W + "keepNext")) if ppr is not None else None,
            "snap_to_grid": self._snap(ppr),
        })
        values.update({key: value for key, value in direct.items() if value is not None})
        # Fonts and sizes require character-weighted run evidence. Single values inherit safely.
        gaps: dict[str, Any] = {}
        mixed: dict[str, Any] = {}
        for attribute, bucket, weight in (("font", font_values["font"], _cjk_weight(_host_text(paragraph))), ("latin_font", font_values["latin_font"], _latin_weight(_host_text(paragraph)))):
            candidates = [item for item in bucket if item[1] > 0]
            distinct = {item[0] for item in candidates if item[0]}
            if weight == 0 or not distinct:
                if values.get(attribute) is not None:
                    values[attribute] = values.get(attribute)
                else:
                    gaps[attribute] = {"reason": "没有对应字符集的字体证据"}
            elif len(distinct) > 1 or len(candidates) > 1:
                value, stats = self._weighted(candidates, attribute)
                values[attribute] = value
                mixed[attribute] = stats
                if value is None:
                    gaps[attribute] = stats
            elif len(candidates) == 1 and candidates[0][0] is not None:
                values[attribute] = candidates[0][0]
        size_distinct = {item[0] for item in size_values if item[0] is not None}
        if len(size_distinct) > 1:
            value, stats = self._weighted(size_values, "font_size")  # type: ignore[arg-type]
            values["font_size"] = value
            mixed["font_size"] = stats
            if value is None:
                gaps["font_size"] = stats
        elif size_distinct:
            values["font_size"] = next(iter(size_distinct))
            host_size = values["font_size"]
        for attribute, observations in bool_values.items():
            explicit = [item for item in observations if item is not None]
            if len(set(explicit)) > 1:
                values[attribute] = None
                gaps[attribute] = {"reason": "粗体/斜体直接覆盖冲突"}
            elif explicit:
                values[attribute] = explicit[0]
        if values.get("font_size") is None:
            gaps.setdefault("font_size", {"reason": "字号缺失或混合未消解"})
            for attribute in ("space_before", "space_after", "first_line_indent", "left_indent"):
                if values.get(attribute) is not None:
                    values[attribute] = {**values[attribute], "conversion_basis": "missing_host_font_size"}
        if values.get("snap_to_grid") is None:
            values["snap_to_grid"] = self.default_snap()
        for attribute in ATTRIBUTES:
            values.setdefault(attribute, None)
        evidence = {
            "runs": run_evidence,
            "paragraph_direct": direct,
            "style_chain": self.chain(style_id or self.default_style),
            "mixed": mixed,
            "host_font_size_pt": values.get("font_size"),
            "doc_default_snap_to_grid": self.default_snap(),
            "pmark_present": pmark is not None,
        }
        return values, evidence, direct, gaps

    def default_size(self) -> float | None:
        return self._size_property(self.default_run)

    def style_fact_properties(self, style_id: str) -> dict[str, Any]:
        """Effective style-anchor values, including Word's documented defaults."""
        size = self.default_size()
        props = self.style_properties(style_id, size)
        defaults = {
            "font": self._font_property(self.default_run, "eastAsia"),
            "latin_font": self._font_property(self.default_run, "ascii"),
            "font_size": size, "alignment": "left", "line_spacing": {"rule": "single"},
            "space_before": {"pt": 0, "lines": 0}, "space_after": {"pt": 0, "lines": 0},
            "first_line_indent": {"chars": 0, "pt": 0}, "left_indent": {"chars": 0, "pt": 0},
            "keep_next": False, "snap_to_grid": self.default_snap(),
        }
        for key, value in defaults.items():
            props.setdefault(key, value)
        return props


def style_name_aliases(path: str | Path) -> dict[str, str]:
    """Map Word style display names to stable OOXML styleIds for cross-channel keys."""
    with zipfile.ZipFile(Path(path)) as archive:
        if "word/styles.xml" not in archive.namelist():
            return {}
        root = etree.fromstring(archive.read("word/styles.xml"))
    aliases: dict[str, str] = {}
    for node in root.findall(W + "style"):
        style_id = node.get(W + "styleId", "")
        name = node.find(W + "name")
        display = name.get(W + "val") if name is not None else None
        if style_id and display:
            aliases[display] = style_id
            aliases[style_id] = style_id
    return aliases


def extract_xml_stories(path: str | Path) -> ExtractionResult:
    """Read every textual OOXML story, preserving style and paragraph evidence."""
    result = ExtractionResult()
    with zipfile.ZipFile(Path(path)) as archive:
        reader = _XmlReader(archive)
        result.defaults = {"snap_to_grid": reader.default_snap(), "font_size": reader.default_size()}
        for style_id in reader.style_nodes:
            if reader.style_nodes[style_id].get(W + "type") != "paragraph":
                continue
            props = reader.style_fact_properties(style_id)
            result.styles[style_id] = {key: {"value": props.get(key), "explicit": props.get(key) is not None, "based_on": reader.chain(style_id)[1:]} for key in ATTRIBUTES}
        for part in sorted(name for name in reader.names if STORY_PART_RE.match(name)):
            root = etree.fromstring(archive.read(part))
            for paragraph, container, index in _iter_paragraphs(root, part):
                ppr = paragraph.find(W + "pPr")
                style_node = ppr.find(W + "pStyle") if ppr is not None else None
                style_id = style_node.get(W + "val", "") if style_node is not None else ""
                style_id = style_id or reader.default_style
                values, evidence, direct, gaps = reader.paragraph_properties(paragraph, style_id)
                paragraph_id = paragraph.get(f"{{{W14_NS}}}paraId") or f"{part}:{index}"
                confidence = {key: "missing_gap" if gaps.get(key) or values[key] is None else "verified_xml" if reader.style_properties(style_id, reader.default_size()).get(key) == values[key] and key not in direct else "inferred_low_sample" for key in ATTRIBUTES}
                record = {
                    "paragraph_id": paragraph_id, "part": part, "story": container["story"],
                    "container": container, "paragraph_index": index, "style_id": style_id,
                    "text": _host_text(paragraph), "properties": values, "confidence": confidence,
                    "direct_override": {key: key in direct for key in ATTRIBUTES},
                    "evidence": evidence, "gaps": gaps,
                    "fingerprint": _short_hash({"style": style_id, "properties": values}),
                }
                result.paragraphs.append(record)
                if gaps:
                    result.gaps.extend({"rule_id": f"{style_id}.{key}", "paragraph_id": paragraph_id, **detail} for key, detail in gaps.items())
    used_styles = {item["style_id"] for item in result.paragraphs}
    result.styles = {key: value for key, value in result.styles.items() if key in used_styles}
    for style_id in result.styles:
        for attribute in ATTRIBUTES:
            rule_id = f"{style_id}.{attribute}"
            samples = [item for item in result.paragraphs if item["style_id"] == style_id]
            evidence = {"value": result.styles[style_id][attribute]["value"], "method": "xml_style_cascade", "paragraph_refs": [f"paragraphs.{index}.properties.{attribute}" for index, item in enumerate(result.paragraphs) if item["style_id"] == style_id][:20]}
            result.evidence[rule_id] = evidence
    return result


__all__ = ["ATTRIBUTES", "CONFIDENCES", "SOURCE_CHANNELS", "ExtractionResult", "extract_xml_stories", "normalize_property_value", "canonical_font_name", "style_name_aliases"]
