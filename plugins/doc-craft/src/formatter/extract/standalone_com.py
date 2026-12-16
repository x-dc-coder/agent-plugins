"""Channel A: COM style anchors, representative fingerprints and isolated .doc conversion."""
from __future__ import annotations

import gc
import hashlib
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from formatter.errors import FormatterError
from formatter.extract.standalone_stories import ATTRIBUTES, _short_hash
from formatter.io.fs import canonical_json
from formatter.runtime.word import IsolatedWordRuntime, save_as_staging

LINE_SPACING_RULES = {
    0: "single", 1: "one_point_five", 2: "double",
    3: "at_least", 4: "exactly", 5: "multiple",
}
ALIGNMENTS = {0: "left", 1: "center", 2: "right", 3: "both", 4: "distribute", 5: "both", 7: "both", 8: "both", 9: "distribute"}


def _get(obj: Any, name: str, default: Any = None) -> Any:
    try:
        return getattr(obj, name)
    except Exception:
        return default


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool) or value == 9999999 or str(value).strip() in {"", "9999999", "mixed"}:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str | None:
    if value is None or value == 9999999:
        return None
    text = str(value).strip()
    return text if text and text != "9999999" else None


def _tri_bool(value: Any) -> bool | None:
    if value is None or value == 9999999 or str(value).strip().lower() in {"9999999", "mixed", ""}:
        return None
    return bool(value)


def _font_properties(font: Any) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for attribute, names in (("font", ("NameFarEast", "Name")), ("latin_font", ("NameAscii", "NameOther", "Name"))):
        candidates: list[str] = []
        for name in names:
            value = _text(_get(font, name))
            if value and value not in candidates:
                candidates.append(value)
        result[attribute] = candidates[0] if candidates else None
        if len(candidates) > 1:
            result[attribute] = None
            result.setdefault("_gaps", {})[attribute] = {"reason": "COM 字体字段冲突", "candidates": candidates}
    size = _number(_get(font, "Size"))
    result["font_size"] = round(size, 4) if size and size > 0 else None
    result["bold"] = _tri_bool(_get(font, "Bold"))
    result["italic"] = _tri_bool(_get(font, "Italic"))
    return result


def _spacing(value: Any, points: Any, host_size: float | None) -> dict[str, Any] | None:
    lines = _number(value)
    pt = _number(points)
    if lines is not None and lines != 0:
        basis = host_size if host_size and host_size > 0 else None
        return {"pt": round(lines * basis, 4) if basis else None, "lines": round(lines, 4), "conversion_basis": "com_line_units*host_font_size_pt"}
    if pt is not None:
        basis = host_size if host_size and host_size > 0 else None
        return {"pt": round(pt, 4), "lines": round(pt / basis, 4) if basis else None, "conversion_basis": "com_points/host_font_size_pt"}
    return None


def _indent(chars: Any, points: Any, host_size: float | None) -> dict[str, Any] | None:
    char_value = _number(chars)
    pt = _number(points)
    if char_value is not None and char_value != 0:
        return {"chars": round(char_value, 4), "pt": round(char_value * (host_size or 0), 4) if host_size else None, "basis": "CharacterUnit*host_font_size_pt", "host_font_size_pt": host_size}
    if pt is not None:
        return {"chars": round(pt / host_size, 4) if host_size else None, "pt": round(pt, 4), "basis": "com_points", "host_font_size_pt": host_size}
    return None


def _line_spacing(fmt: Any) -> dict[str, Any] | None:
    raw_rule = _get(fmt, "LineSpacingRule")
    rule_number = _number(raw_rule)
    if rule_number is None:
        return None
    rule = LINE_SPACING_RULES.get(int(rule_number))
    if rule is None:
        return None
    spacing = _number(_get(fmt, "LineSpacing"))
    if rule in {"at_least", "exactly"}:
        return {"rule": rule, "pt": round(spacing, 4) if spacing is not None else None}
    if rule == "multiple":
        # Word defines wdLineSpaceMultiple relative to a 12 pt single line.
        return {"rule": rule, "lines": round(spacing / 12, 4) if spacing is not None else None}
    return {"rule": rule}


def _properties(font: Any, fmt: Any) -> dict[str, Any]:
    values = _font_properties(font)
    alignment = _number(_get(fmt, "Alignment"))
    values["alignment"] = ALIGNMENTS.get(int(alignment)) if alignment is not None else None
    values["line_spacing"] = _line_spacing(fmt)
    host_size = values.get("font_size")
    values["space_before"] = _spacing(_get(fmt, "LineUnitBefore"), _get(fmt, "SpaceBefore"), host_size)
    values["space_after"] = _spacing(_get(fmt, "LineUnitAfter"), _get(fmt, "SpaceAfter"), host_size)
    values["first_line_indent"] = _indent(_get(fmt, "CharacterUnitFirstLineIndent"), _get(fmt, "FirstLineIndent"), host_size)
    values["left_indent"] = _indent(_get(fmt, "CharacterUnitLeftIndent"), _get(fmt, "LeftIndent"), host_size)
    values["keep_next"] = _tri_bool(_get(fmt, "KeepWithNext"))
    disabled = _tri_bool(_get(fmt, "DisableLineHeightGrid"))
    values["snap_to_grid"] = None if disabled is None else not disabled
    values.setdefault("_gaps", {})
    return values


def _inherit(own: dict[str, Any], parent: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(parent)
    for attribute in ATTRIBUTES:
        if own.get(attribute) is not None:
            result[attribute] = deepcopy(own[attribute])
    gaps = {**parent.get("_gaps", {}), **own.get("_gaps", {})}
    result["_gaps"] = {key: value for key, value in gaps.items() if result.get(key) is None}
    return result


def _style_facts(document: Any, required_styles: set[str] | None = None, aliases: dict[str, str] | None = None) -> dict[str, dict[str, Any]]:
    styles = _get(document, "Styles")
    aliases = aliases or {}
    names_by_id: dict[str, list[str]] = {}
    for display, style_id in aliases.items():
        names_by_id.setdefault(style_id, []).append(display)
    raw: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    def find_style(style_id: str) -> Any | None:
        for name in [*names_by_id.get(style_id, []), style_id]:
            try:
                candidate = styles(name)
            except Exception:
                continue
            display = _text(_get(candidate, "NameLocal")) or _text(_get(candidate, "Name"))
            if aliases.get(display or "", display) == style_id:
                return candidate
        return None

    def load(style_id: str) -> None:
        if style_id in raw:
            return
        style = find_style(style_id)
        if style is None:
            return
        based_obj = _get(style, "BasedOn")
        based_display = _text(_get(based_obj, "NameLocal")) or _text(_get(based_obj, "Name"))
        based_on = aliases.get(based_display, based_display) if based_display else None
        raw[style_id] = {"properties": _properties(_get(style, "Font"), _get(style, "ParagraphFormat")), "based_on": based_on}
        order.append(style_id)
        if based_on:
            load(based_on)

    # Deep-read only used styles and their basedOn ancestors. Unused built-ins
    # do not become template observations and otherwise dominate COM latency.
    for style_id in sorted(required_styles or set()):
        load(style_id)
    resolved: dict[str, dict[str, Any]] = {}

    def resolve(style_id: str, active: tuple[str, ...] = ()) -> dict[str, Any]:
        if style_id in resolved:
            return deepcopy(resolved[style_id])
        if style_id in active or style_id not in raw:
            return {attribute: None for attribute in ATTRIBUTES}
        item = raw[style_id]
        parent = resolve(item["based_on"], (*active, style_id)) if item["based_on"] else {attribute: None for attribute in ATTRIBUTES}
        resolved[style_id] = _inherit(item["properties"], parent)
        return deepcopy(resolved[style_id])

    for style_id in order:
        resolve(style_id)
    return {
        style_id: {
            **{attribute: {"value": values.get(attribute), "confidence": "missing_gap" if values.get(attribute) is None else "verified_com"} for attribute in ATTRIBUTES},
            "based_on": raw[style_id]["based_on"],
        }
        for style_id, values in resolved.items()
    }


def _paragraph_records(document: Any, aliases: dict[str, str] | None = None) -> list[dict[str, Any]]:
    aliases = aliases or {}
    records: list[dict[str, Any]] = []
    ranges: list[tuple[str, Any]] = [("body", _get(document, "Content"))]
    for story_type in ("Header", "Footer"):
        collection = _get(document, "Sections")
        seen_starts: set[float] = set()
        for section_index in range(1, int(_get(collection, "Count", 0)) + 1):
            section = collection(section_index)
            for suffix in ("", "_FirstPage", "_EvenPages"):
                wrapper = _get(section, story_type + suffix)
                for range_name in ("Range", "Shapes"):
                    obj = _get(wrapper, range_name)
                    start = _number(_get(obj, "Start"))
                    if obj is not None and start is not None and (story_type, start) not in seen_starts:
                        seen_starts.add((story_type, start))
                        ranges.append((story_type.lower() + suffix.lower(), obj))
    for story, content in ranges:
        paragraphs = _get(content, "Paragraphs")
        if paragraphs is None:
            continue
        for index in range(1, int(_get(paragraphs, "Count", 0)) + 1):
            paragraph = paragraphs(index)
            style = _get(paragraph, "Style")
            display_style = _text(_get(style, "NameLocal")) or _text(_get(style, "Name")) or "Normal"
            style_id = aliases.get(display_style, display_style)
            paragraph_range = _get(paragraph, "Range")
            values = _properties(_get(paragraph_range, "Font"), _get(paragraph, "ParagraphFormat"))
            text = str(_get(_get(paragraph, "Range"), "Text") or "").replace("\r", "").replace("\x07", "").strip()
            records.append({
                "story": story, "paragraph_index": index - 1, "style_id": style_id,
                "text": text, "properties": {key: values.get(key) for key in ATTRIBUTES},
                "gaps": values.get("_gaps", {}),
                "fingerprint": _short_hash({"style": style_id, "properties": {key: values.get(key) for key in ATTRIBUTES}}),
            })
    return records


def calibrate_paragraphs(paragraphs: list[dict[str, Any]], style_facts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Keep paragraph and aggregate views; exact fingerprints inherit style anchors."""
    groups: dict[str, list[dict[str, Any]]] = {}
    calibrated = deepcopy(paragraphs)
    for original_index, paragraph in enumerate(calibrated):
        style = style_facts.get(paragraph["style_id"], {})
        differences = [key for key in ATTRIBUTES if style.get(key, {}).get("value") != paragraph["properties"].get(key)]
        paragraph["direct_override"] = bool(differences)
        paragraph["override_attributes"] = differences
        paragraph["confidence"] = {key: "verified_xml" if style.get(key, {}).get("value") == paragraph["properties"].get(key) and paragraph["properties"].get(key) is not None else "inferred_low_sample" if paragraph["properties"].get(key) is not None else "missing_gap" for key in ATTRIBUTES}
        group_key = _short_hash({"style": paragraph["style_id"], "properties": paragraph["properties"]})
        groups.setdefault(group_key, []).append((original_index, paragraph))
    aggregates = []
    for fingerprint, items in groups.items():
        first = items[0][1]
        aggregates.append({"fingerprint": fingerprint, "style_id": first["style_id"], "sample_count": len(items), "paragraph_refs": [f"com_paragraphs.{index}" for index, _ in items], "properties": first["properties"], "direct_override": first["direct_override"]})
    return {"paragraphs": calibrated, "groups": aggregates}


@dataclass
class ComExtraction:
    style_facts: dict[str, dict[str, Any]] = field(default_factory=dict)
    paragraphs: list[dict[str, Any]] = field(default_factory=list)
    groups: list[dict[str, Any]] = field(default_factory=list)
    word_version: str | None = None
    word_build: str | None = None

    def report_payload(self) -> dict[str, Any]:
        return {"styles": self.style_facts, "paragraphs": self.paragraphs, "groups": self.groups, "word_version": self.word_version, "word_build": self.word_build}


def extract_com_template(path: str | Path, runtime: IsolatedWordRuntime | None = None, *, style_aliases: dict[str, str] | None = None) -> ComExtraction:
    """Run all COM access on the isolated STA worker and always open read-only."""
    owns_runtime = runtime is None
    if owns_runtime:
        runtime = IsolatedWordRuntime()
    assert runtime is not None
    try:
        runtime.start()
    except Exception as exc:
        if owns_runtime:
            runtime.close()
        raise FormatterError("COM_REQUIRED_FOR_DOC", "模板提取需要可用的本机 Word COM", details={"cause": f"{type(exc).__name__}: {exc}"}) from exc

    try:
        payload = runtime.submit(_read_document, runtime, str(Path(path).resolve()), style_aliases)
        _anchor_from_paragraphs(payload["styles"], payload["paragraphs"])
        calibrated = calibrate_paragraphs(payload["paragraphs"], payload["styles"])
        return ComExtraction(style_facts=payload["styles"], paragraphs=calibrated["paragraphs"], groups=calibrated["groups"], word_version=payload["version"], word_build=payload["build"])
    finally:
        if owns_runtime:
            runtime.close()


def _read_document(runtime: IsolatedWordRuntime, path: str, aliases: dict[str, str] | None) -> dict[str, Any]:
    """Keep every COM proxy in this one STA call; only plain data crosses the queue."""
    document = _open_document(runtime, path)
    try:
        paragraphs = _paragraph_records(document, aliases)
        required_styles = {item["style_id"] for item in paragraphs}
        styles = _style_facts(document, required_styles, aliases)
        return {
            "styles": styles, "paragraphs": paragraphs,
            "version": str(_get(runtime._app, "Version", "")),
            "build": str(_get(runtime._app, "Build", "")),
        }
    finally:
        _close_document(document)
        # Release dynamic COM proxies on their owning STA thread before the
        # plain-data result is handed back to the caller.
        gc.collect()


def _anchor_from_paragraphs(style_facts: dict[str, dict[str, Any]], paragraphs: list[dict[str, Any]]) -> None:
    """Use a unanimous representative paragraph when a style property is undefined."""
    for style_id, style in style_facts.items():
        samples = [item for item in paragraphs if item["style_id"] == style_id]
        for attribute in ATTRIBUTES:
            fact = style[attribute]
            if fact.get("value") is not None or not samples:
                continue
            values = [item["properties"].get(attribute) for item in samples]
            usable = [value for value in values if value is not None]
            if usable and all(canonical_json(value) == canonical_json(usable[0]) for value in usable):
                fact["value"] = deepcopy(usable[0])
                fact["confidence"] = "verified_com"
                fact["evidence"] = "unanimous_representative_paragraphs"


def _open_document(runtime: IsolatedWordRuntime, path: str) -> Any:
    """Open read-only; caller must execute this function on the runtime STA worker."""
    return runtime._app.Documents.Open(path, ReadOnly=True, AddToRecentFiles=False, ConfirmConversions=False, Visible=False)


def _close_document(document: Any) -> None:
    document.Close(SaveChanges=0)


def document_tuple(document: Any) -> dict[str, int]:
    words = int(_get(_get(document, "Words"), "Count", 0) or 0)
    pages = int(_get(_get(document, "ComputeStatistics", lambda _: 0)(2), "Value", 0) or 0)
    return {
        "paragraphs": int(_get(document, "Paragraphs") and _get(document.Paragraphs, "Count", 0) or 0),
        "sections": int(_get(document, "Sections") and _get(document.Sections, "Count", 0) or 0),
        "objects": int(_get(document, "InlineShapes") and _get(document.InlineShapes, "Count", 0) or 0) + int(_get(document, "Tables") and _get(document.Tables, "Count", 0) or 0),
        "words": words,
        "pages": pages,
    }


def verify_doc_conversion(before: dict[str, int], after: dict[str, int]) -> dict[str, Any]:
    """Compare the four required counters; page count is retained as an additional diagnostic."""
    differences = {key: {"before": before.get(key), "after": after.get(key)} for key in ("paragraphs", "sections", "objects", "words") if before.get(key) != after.get(key)}
    return {"doc_conversion_lossy": bool(differences), "differences": differences, "before": before, "after": after, "words_pages_changed": before.get("pages") != after.get("pages")}


def apply_doc_conversion_outcome(extraction: ComExtraction, outcome: dict[str, Any]) -> ComExtraction:
    if not outcome.get("doc_conversion_lossy"):
        return extraction
    for style in extraction.style_facts.values():
        for fact in style.values():
            if isinstance(fact, dict) and "confidence" in fact:
                fact["confidence"] = "inferred_low_sample"
    for paragraph in extraction.paragraphs:
        paragraph["confidence"] = {key: "inferred_low_sample" if value != "missing_gap" else value for key, value in paragraph["confidence"].items()}
    return extraction


def _convert_document(runtime: IsolatedWordRuntime, source: str, target: Path, target_exists: bool) -> tuple[dict[str, int], dict[str, int]]:
    """Convert and measure in one STA call, retaining no COM proxy in the caller."""
    document = _open_document(runtime, source)
    try:
        before = document_tuple(document)
    finally:
        _close_document(document)
    if not target_exists:
        document = _open_document(runtime, source)
        try:
            save_as_staging(document, target)
        finally:
            _close_document(document)
    converted = _open_document(runtime, str(target.resolve()))
    try:
        after = document_tuple(converted)
    finally:
        _close_document(converted)
    return before, after


def prepare_doc_template(path: str | Path, cache_dir: str | Path, runtime: IsolatedWordRuntime | None = None) -> tuple[Path, dict[str, Any]]:
    """Convert legacy .doc read-only into a hashed cache file and verify structural counters."""
    source = Path(path)
    meta: dict[str, Any] = {"converted_from": source.name, "doc_conversion_lossy": False}
    if source.suffix.lower() != ".doc":
        return source, meta
    owns_runtime = runtime is None
    if runtime is None:
        try:
            runtime = IsolatedWordRuntime()
            runtime.start()
        except Exception as exc:
            raise FormatterError("COM_REQUIRED_FOR_DOC", ".doc 模板需要本机 Word COM 进行隔离转换", details={"cause": f"{type(exc).__name__}: {exc}"}) from exc
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    target = cache / f"{source_hash}.docx"
    try:
        before, after = runtime.submit(_convert_document, runtime, str(source.resolve()), target, target.exists())
        outcome = verify_doc_conversion(before, after)
        meta["doc_conversion"] = outcome
        meta["doc_conversion_lossy"] = outcome["doc_conversion_lossy"]
        meta["converted_path"] = str(target)
        return target, meta
    finally:
        if owns_runtime:
            runtime.close()


__all__ = ["ComExtraction", "apply_doc_conversion_outcome", "calibrate_paragraphs", "document_tuple", "extract_com_template", "prepare_doc_template", "verify_doc_conversion"]
