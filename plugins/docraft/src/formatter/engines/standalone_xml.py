"""Standalone OOXML phases: S0a preflight, w14:paraId seeding and S7 post-fill."""
from __future__ import annotations

import os
import re
import secrets
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Iterable, Mapping

from lxml import etree
from pydantic import BaseModel, ConfigDict

from formatter.compile.ops import FixOperation
from formatter.errors import FormatterError
from formatter.io.fs import sha256_file
from formatter.io.zip_guard import ZipSecurityError, validate_zip_file

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
XML_NS = "http://www.w3.org/XML/1998/namespace"

NSMAP = {"w": W_NS, "w14": W14_NS, "mc": MC_NS}

REQUIRED_PARTS = ("word/document.xml", "[Content_Types].xml")
STORY_PART_RE = re.compile(
    r"^word/(?:document|header[^/]*|footer[^/]*|footnotes|endnotes)\.xml$"
)
_HEX8_RE = re.compile(r"^[0-9A-Fa-f]{8}$")
_RESERVED_PARA_IDS = {"00000000", "FFFFFFFF"}
_PARA_ID_PREFIXES = ("para:", "paraId:", "paragraph:", "p:", "id:")


def _w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


def _w14(tag: str) -> str:
    return f"{{{W14_NS}}}{tag}"


def _mc(tag: str) -> str:
    return f"{{{MC_NS}}}{tag}"


def _xml_parser() -> etree.XMLParser:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        remove_blank_text=False,
        huge_tree=False,
        recover=False,
    )


def _parse_xml(data: bytes) -> etree._Element:
    return etree.fromstring(data, parser=_xml_parser())


class PreflightStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stories: dict[str, int]
    story_count: int
    paragraph_count: int
    required_parts: tuple[str, ...] = REQUIRED_PARTS

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


class PostfillResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    applied: int
    applied_by_kind: dict[str, int]
    validated: bool
    output_sha256: str

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)


def _story_parts(names: Iterable[str]) -> list[str]:
    return sorted(name for name in names if STORY_PART_RE.match(name))


def _read_zip_entries(path: Path) -> list[tuple[zipfile.ZipInfo, bytes]]:
    try:
        with zipfile.ZipFile(path) as zf:
            return [(info, zf.read(info.filename)) for info in zf.infolist()]
    except (zipfile.BadZipFile, OSError) as exc:
        raise FormatterError(
            "INVALID_INPUT",
            f"无法读取 DOCX: {path}",
            details={"path": str(path), "cause": f"{type(exc).__name__}: {exc}"},
        ) from exc


def _write_zip_atomic(
    path: Path, entries: list[tuple[zipfile.ZipInfo, bytes]], replacements: Mapping[str, bytes]
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        with zipfile.ZipFile(temp_path, "w") as zf:
            for info, data in entries:
                payload = replacements.get(info.filename, data)
                new_info = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
                new_info.compress_type = (
                    zipfile.ZIP_DEFLATED if info.filename in replacements else info.compress_type
                )
                new_info.external_attr = info.external_attr
                new_info.internal_attr = info.internal_attr
                new_info.create_system = info.create_system
                zf.writestr(new_info, payload)
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def _validate_zip_or_raise(path: Path) -> list[str]:
    if not path.exists():
        raise FormatterError("INVALID_INPUT", f"DOCX 不存在: {path}", details={"path": str(path)})
    try:
        return validate_zip_file(path, required_parts=REQUIRED_PARTS)
    except ZipSecurityError as exc:
        raise FormatterError(
            "INVALID_INPUT",
            f"DOCX ZIP 安全校验失败: {exc}",
            details={"path": str(path), "cause": str(exc)},
        ) from exc
    except OSError as exc:
        raise FormatterError(
            "INVALID_INPUT",
            f"DOCX 读取失败: {exc}",
            details={"path": str(path), "cause": f"{type(exc).__name__}: {exc}"},
        ) from exc


def run_s0a_preflight(staging_docx: Path | str) -> PreflightStats:
    """S0a：ZIP 安全/必需部件校验并统计各 story 段落数。"""
    path = Path(staging_docx)
    names = _validate_zip_or_raise(path)
    entries = _read_zip_entries(path)
    payloads = {info.filename: data for info, data in entries}
    stories: dict[str, int] = {}
    for part in _story_parts(names):
        try:
            root = _parse_xml(payloads[part])
        except etree.XMLSyntaxError as exc:
            raise FormatterError(
                "INVALID_INPUT",
                f"OOXML 部件解析失败: {part}",
                details={"part": part, "cause": str(exc)},
            ) from exc
        stories[part] = sum(1 for _ in root.iter(_w("p")))
    if "word/document.xml" not in stories:
        raise FormatterError("INVALID_INPUT", "缺少 word/document.xml")
    return PreflightStats(
        stories=stories,
        story_count=len(stories),
        paragraph_count=sum(stories.values()),
    )


def _valid_para_id(value: str | None) -> bool:
    if not value:
        return False
    upper = value.upper()
    return bool(_HEX8_RE.match(value)) and upper not in _RESERVED_PARA_IDS


def _new_para_id(used: set[str]) -> str:
    while True:
        candidate = secrets.token_hex(4).upper()
        if candidate in _RESERVED_PARA_IDS or candidate in used:
            continue
        used.add(candidate)
        return candidate


def _ensure_root_w14_declaration(root: etree._Element) -> etree._Element:
    nsmap: dict[str | None, str] = dict(root.nsmap)
    nsmap["w14"] = W14_NS
    if nsmap.get("mc") != MC_NS:
        nsmap["mc"] = MC_NS
    new_root = etree.Element(root.tag, nsmap=nsmap)
    for key, value in root.attrib.items():
        new_root.set(key, value)
    new_root.text = root.text
    for child in list(root):
        new_root.append(child)
    ignorable = new_root.get(_mc("Ignorable"), "")
    tokens = ignorable.split()
    if "w14" not in tokens:
        tokens.append("w14")
    new_root.set(_mc("Ignorable"), " ".join(tokens))
    return new_root


def _serialize_xml(root: etree._Element) -> bytes:
    return etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True
    )


def ensure_para_ids(docx_path: Path | str) -> int:
    """为全部 story 部件中的 w:p 补种合法唯一 w14:paraId，并确保根节点声明 w14。"""
    path = Path(docx_path)
    names = _validate_zip_or_raise(path)
    entries = _read_zip_entries(path)
    payloads = {info.filename: data for info, data in entries}
    story_parts = _story_parts(names)
    if "word/document.xml" not in story_parts:
        raise FormatterError("INVALID_INPUT", "缺少 word/document.xml")

    roots: dict[str, etree._Element] = {}
    for part in story_parts:
        try:
            roots[part] = _parse_xml(payloads[part])
        except etree.XMLSyntaxError as exc:
            raise FormatterError(
                "INVALID_INPUT",
                f"OOXML 部件解析失败: {part}",
                details={"part": part, "cause": str(exc)},
            ) from exc

    used: set[str] = set()
    seeded = 0
    # 先登记全部现存合法 ID，保证跨 story 唯一。
    existing_by_part: dict[str, list[etree._Element]] = {}
    for part in story_parts:
        root = roots[part]
        paragraphs = list(root.iter(_w("p")))
        existing_by_part[part] = paragraphs
        for paragraph in paragraphs:
            current = paragraph.get(_w14("paraId"))
            if _valid_para_id(current) and current.upper() not in used:
                used.add(current.upper())

    replacements: dict[str, bytes] = {}
    kept: set[str] = set()
    for part in story_parts:
        root = roots[part]
        for paragraph in existing_by_part[part]:
            current = paragraph.get(_w14("paraId"))
            if _valid_para_id(current):
                upper = current.upper()
                if upper not in kept:
                    kept.add(upper)
                    continue
            paragraph.set(_w14("paraId"), _new_para_id(used))
            seeded += 1
        new_root = _ensure_root_w14_declaration(root)
        roots[part] = new_root
        replacements[part] = _serialize_xml(new_root)

    _write_zip_atomic(path, entries, replacements)
    return seeded


def _strip_target_prefix(target: str) -> str:
    text = target.strip()
    for prefix in _PARA_ID_PREFIXES:
        if text.lower().startswith(prefix.lower()):
            return text[len(prefix):].strip()
    return text


def _match_elements(
    root: etree._Element, target: str, tag: str, params: Mapping[str, Any] | None = None
) -> list[etree._Element]:
    params = params or {}
    xpath = params.get("xpath")
    if isinstance(xpath, str) and xpath.strip():
        found = root.xpath(xpath, namespaces=NSMAP)
        return [el for el in found if isinstance(el, etree._Element)]
    text = target.strip()
    if text in {"", "*", "all", "document"}:
        return list(root.iter(_w(tag)))
    if text.startswith("/"):
        found = root.xpath(text, namespaces=NSMAP)
        return [el for el in found if isinstance(el, etree._Element)]
    stripped = _strip_target_prefix(text)
    if _HEX8_RE.match(stripped):
        matches: list[etree._Element] = []
        for paragraph in root.iter(_w("p")):
            pid = paragraph.get(_w14("paraId"))
            if pid and pid.upper() == stripped.upper():
                matches.extend(paragraph.iter(_w(tag)))
        return matches
    index_match = re.fullmatch(r"p(\d+)", stripped, flags=re.IGNORECASE)
    if index_match:
        paragraphs = list(root.iter(_w("p")))
        index = int(index_match.group(1)) - 1
        if 0 <= index < len(paragraphs):
            return list(paragraphs[index].iter(_w(tag)))
        return []
    # 未识别 target 时按文本精确匹配所在段落。
    matches = []
    for paragraph in root.iter(_w("p")):
        paragraph_text = "".join(paragraph.itertext())
        if paragraph_text == text:
            matches.extend(paragraph.iter(_w(tag)))
    return matches


def _ensure_rpr(run: etree._Element) -> etree._Element:
    rpr = run.find(_w("rPr"))
    if rpr is None:
        rpr = etree.Element(_w("rPr"))
        run.insert(0, rpr)
    return rpr


def _set_rstyle(run: etree._Element, style_id: str) -> None:
    rpr = _ensure_rpr(run)
    rstyle = rpr.find(_w("rStyle"))
    if rstyle is None:
        rstyle = etree.Element(_w("rStyle"))
        rpr.insert(0, rstyle)
    rstyle.set(_w("val"), style_id)


def _set_rfonts(rpr: etree._Element, params: Mapping[str, Any]) -> None:
    font = params.get("font")
    attrs: dict[str, str] = {}
    if isinstance(font, str) and font.strip():
        attrs["ascii"] = font.strip()
        attrs["hAnsi"] = font.strip()
        attrs["eastAsia"] = font.strip()
    alias_map = {
        "ascii": ("ascii",),
        "latin": ("ascii", "hAnsi"),
        "latin_font": ("ascii", "hAnsi"),
        "hAnsi": ("hAnsi",),
        "eastAsia": ("eastAsia",),
        "east_asia": ("eastAsia",),
        "cs": ("cs",),
        "hint": ("hint",),
    }
    for src_key, target_keys in alias_map.items():
        value = params.get(src_key)
        if isinstance(value, str) and value.strip():
            for target_key in target_keys:
                attrs[target_key] = value.strip()
    if not attrs:
        return
    rfonts = rpr.find(_w("rFonts"))
    if rfonts is None:
        rfonts = etree.Element(_w("rFonts"))
        rstyle = rpr.find(_w("rStyle"))
        if rstyle is not None:
            rstyle.addnext(rfonts)
        else:
            rpr.insert(0, rfonts)
    for key, value in attrs.items():
        rfonts.set(_w(key), value)


def _set_run_size(rpr: etree._Element, params: Mapping[str, Any]) -> None:
    half_points: int | None = None
    for key in ("sz_half_points", "half_points", "sz"):
        raw = params.get(key)
        if raw is not None and not isinstance(raw, bool):
            try:
                half_points = int(round(float(raw)))
            except (TypeError, ValueError):
                raise FormatterError(
                    "INVALID_INPUT", f"无效字号参数 {key}={raw!r}"
                ) from None
            break
    if half_points is None:
        for key in ("size_pt", "pt", "font_size_pt", "size"):
            raw = params.get(key)
            if raw is not None and not isinstance(raw, bool):
                try:
                    half_points = int(round(float(raw) * 2))
                except (TypeError, ValueError):
                    raise FormatterError(
                        "INVALID_INPUT", f"无效字号参数 {key}={raw!r}"
                    ) from None
                break
    if half_points is None:
        return
    if half_points <= 0:
        raise FormatterError("INVALID_INPUT", f"字号必须为正数: {half_points}")
    value = str(half_points)
    for tag in ("sz", "szCs"):
        node = rpr.find(_w(tag))
        if node is None:
            node = etree.SubElement(rpr, _w(tag))
        node.set(_w("val"), value)


def _apply_run_font(story_roots: Mapping[str, etree._Element], op: FixOperation) -> int:
    applied = 0
    for root in story_roots.values():
        for run in _match_elements(root, op.target, "r", op.params):
            rpr = _ensure_rpr(run)
            _set_rfonts(rpr, op.params)
            _set_run_size(rpr, op.params)
            applied += 1
    if applied == 0:
        raise FormatterError(
            "INVALID_INPUT",
            f"S7 run 字体回填未匹配到任何 run: target={op.target!r}",
            details={"op_id": op.op_id, "target": op.target},
        )
    return applied


def _apply_hyperlink_style(
    story_roots: Mapping[str, etree._Element], op: FixOperation
) -> int:
    style_id = (
        op.params.get("style_id")
        or op.params.get("style")
        or op.params.get("rStyle")
        or op.params.get("value")
        or "Hyperlink"
    )
    if not isinstance(style_id, str) or not style_id.strip():
        raise FormatterError("INVALID_INPUT", "超链接样式 ID 不能为空", details={"op_id": op.op_id})
    applied = 0
    for root in story_roots.values():
        links = _match_elements(root, op.target, "hyperlink", op.params)
        if not links and op.target.strip() in {"", "*", "all", "document"}:
            links = list(root.iter(_w("hyperlink")))
        for link in links:
            runs = list(link.iter(_w("r"))) if link.tag == _w("hyperlink") else [link]
            for run in runs:
                _set_rstyle(run, style_id.strip())
                applied += 1
    if applied == 0:
        raise FormatterError(
            "INVALID_INPUT",
            f"S7 超链接样式回填未匹配到任何超链接: target={op.target!r}",
            details={"op_id": op.op_id, "target": op.target},
        )
    return applied


def _apply_footnote_numfmt(roots: Mapping[str, etree._Element], op: FixOperation) -> int:
    num_fmt = (
        op.params.get("numFmt")
        or op.params.get("num_fmt")
        or op.params.get("format")
        or op.params.get("value")
    )
    if not isinstance(num_fmt, str) or not num_fmt.strip():
        raise FormatterError("INVALID_INPUT", "脚注 numFmt 不能为空", details={"op_id": op.op_id})
    num_fmt = num_fmt.strip()
    applied = 0
    for part in ("word/footnotes.xml", "word/document.xml", "word/settings.xml"):
        root = roots.get(part)
        if root is None:
            continue
        for footnote_pr in root.iter(_w("footnotePr")):
            node = footnote_pr.find(_w("numFmt"))
            if node is None:
                node = etree.SubElement(footnote_pr, _w("numFmt"))
            node.set(_w("val"), num_fmt)
            applied += 1
    footnotes_root = roots.get("word/footnotes.xml")
    if footnotes_root is not None:
        has_pr = footnotes_root.find(_w("footnotePr"))
        if has_pr is None:
            has_pr = etree.Element(_w("footnotePr"))
            footnotes_root.insert(0, has_pr)
        num_node = has_pr.find(_w("numFmt"))
        if num_node is None:
            num_node = etree.SubElement(has_pr, _w("numFmt"))
        if num_node.get(_w("val")) != num_fmt:
            num_node.set(_w("val"), num_fmt)
            applied += 1
        elif applied == 0:
            applied += 1
    if applied == 0:
        raise FormatterError(
            "INVALID_INPUT",
            "S7 脚注 numFmt 回填未找到可写入部件",
            details={"op_id": op.op_id},
        )
    return applied


def _style_property(parent: etree._Element, tag: str) -> etree._Element:
    node = parent.find(_w(tag))
    if node is None:
        node = etree.SubElement(parent, _w(tag))
    return node


def _apply_style_definition(styles: etree._Element, op: FixOperation) -> None:
    params = op.params
    name = str(params.get("style") or params.get("style_name") or op.target).strip()
    if not name:
        raise FormatterError("INVALID_INPUT", "S2 样式名称不能为空", details={"op_id": op.op_id})
    style = next((node for node in styles.findall(_w("style"))
                  if node.find(_w("name")) is not None
                  and str(node.find(_w("name")).get(_w("val")) or "").casefold() == name.casefold()), None)
    if style is None:
        style_id = re.sub(r"[^A-Za-z0-9_]", "", name) or "CustomStyle"
        style = etree.SubElement(styles, _w("style"), {_w("type"): "paragraph", _w("styleId"): style_id})
        _style_property(style, "name").set(_w("val"), name)
        _style_property(style, "basedOn").set(_w("val"), "Normal")

    rpr = style.find(_w("rPr"))
    font = params.get("font") or params.get("ascii") or params.get("latin")
    east_asia = params.get("eastAsia") or params.get("east_asia")
    if any(isinstance(value, str) and value.strip() for value in (font, east_asia)):
        if rpr is None:
            rpr = etree.SubElement(style, _w("rPr"))
        fonts = _style_property(rpr, "rFonts")
        if isinstance(font, str) and font.strip():
            for attr in ("ascii", "hAnsi"):
                fonts.set(_w(attr), font.strip())
        if isinstance(east_asia, str) and east_asia.strip():
            fonts.set(_w("eastAsia"), east_asia.strip())
    size = params.get("size_pt") or params.get("font_size") or params.get("font_size_pt") or params.get("size")
    if size is not None:
        if rpr is None:
            rpr = etree.SubElement(style, _w("rPr"))
        for tag in ("sz", "szCs"):
            _style_property(rpr, tag).set(_w("val"), str(int(round(float(size) * 2))))
    for key, tag in (("bold", "b"), ("italic", "i")):
        if params.get(key) is not None:
            if rpr is None:
                rpr = etree.SubElement(style, _w("rPr"))
            _style_property(rpr, tag).set(_w("val"), "1" if params[key] else "0")

    ppr = style.find(_w("pPr"))
    spacing = {key: params[key] for key in
               ("space_before_pt", "space_after_pt", "line_spacing_pt", "line_spacing", "line_spacing_multiple")
               if params.get(key) is not None}
    if spacing:
        if ppr is None:
            ppr = etree.SubElement(style, _w("pPr"))
        node = _style_property(ppr, "spacing")
        for key, attr in (("space_before_pt", "before"), ("space_after_pt", "after")):
            if key in spacing:
                node.set(_w(attr), str(int(round(float(spacing[key]) * 20))))
        if "line_spacing_pt" in spacing:
            node.set(_w("line"), str(int(round(float(spacing["line_spacing_pt"]) * 20))))
            node.set(_w("lineRule"), "exact")
        elif "line_spacing_multiple" in spacing or "line_spacing" in spacing:
            multiple = spacing.get("line_spacing_multiple", spacing.get("line_spacing"))
            node.set(_w("line"), str(int(round(float(multiple) * 240))))
            node.set(_w("lineRule"), "auto")
    if params.get("alignment") is not None:
        if ppr is None:
            ppr = etree.SubElement(style, _w("pPr"))
        alignment = str(params["alignment"]).lower()
        alignment = {"justify": "both"}.get(alignment, alignment)
        _style_property(ppr, "jc").set(_w("val"), alignment)
    for key, tag in (("keep_next", "keepNext"), ("keep_together", "keepLines")):
        if params.get(key) is not None:
            if ppr is None:
                ppr = etree.SubElement(style, _w("pPr"))
            _style_property(ppr, tag).set(_w("val"), "1" if params[key] else "0")


def apply_style_definitions(
    docx_path: Path | str, ops: Iterable[FixOperation | Mapping[str, Any]]
) -> int:
    """COM 保存后回填 S2 样式，避免 Word 规范化字体或省略默认对齐。"""
    normalized: list[FixOperation] = []
    try:
        for item in ops:
            op = item if isinstance(item, FixOperation) else FixOperation.model_validate(item)
            if op.phase == "S2" and op.kind == "style_define":
                normalized.append(op)
    except FormatterError:
        raise
    except Exception as exc:
        raise FormatterError("INVALID_INPUT", f"S2 样式回填校验失败: {exc}") from exc
    if not normalized:
        return 0
    path = Path(docx_path)
    names = _validate_zip_or_raise(path)
    if "word/styles.xml" not in names:
        raise FormatterError("INVALID_INPUT", "S2 样式回填缺少 word/styles.xml")
    entries = _read_zip_entries(path)
    payloads = {info.filename: data for info, data in entries}
    styles = _parse_xml(payloads["word/styles.xml"])
    for op in normalized:
        _apply_style_definition(styles, op)
    _write_zip_atomic(path, entries, {"word/styles.xml": _serialize_xml(styles)})
    return len(normalized)


def _validate_final_ooxml(path: Path) -> None:
    names = _validate_zip_or_raise(path)
    entries = _read_zip_entries(path)
    payloads = {info.filename: data for info, data in entries}
    for name in names:
        if not (name.endswith(".xml") or name.endswith(".rels")):
            continue
        try:
            _parse_xml(payloads[name])
        except etree.XMLSyntaxError as exc:
            raise FormatterError(
                "INVALID_INPUT",
                f"最终 OOXML 完整性校验失败: {name}",
                details={"part": name, "cause": str(exc)},
            ) from exc
    if "word/document.xml" not in payloads:
        raise FormatterError("INVALID_INPUT", "最终 OOXML 缺少 word/document.xml")


def run_s7_postfill(
    staging_docx: Path | str, ops: Iterable[FixOperation | Mapping[str, Any]]
) -> PostfillResult:
    """S7：会话关闭后的单趟 OOXML 回填与最终完整性校验。"""
    path = Path(staging_docx)
    normalized: list[FixOperation] = []
    try:
        for item in ops:
            op = item if isinstance(item, FixOperation) else FixOperation.model_validate(item)
            if op.phase != "S7":
                raise FormatterError(
                    "INVALID_INPUT",
                    f"S7 回填拒绝非 S7 操作: {op.phase}",
                    details={"op_id": op.op_id, "phase": op.phase},
                )
            if op.changes_structure:
                raise FormatterError(
                    "INVALID_INPUT",
                    f"S7 回填严禁结构变更: {op.op_id}",
                    details={"op_id": op.op_id},
                )
            normalized.append(op)
    except FormatterError:
        raise
    except Exception as exc:
        raise FormatterError(
            "INVALID_INPUT",
            f"S7 操作校验失败: {exc}",
            details={"cause": f"{type(exc).__name__}: {exc}"},
        ) from exc

    names = _validate_zip_or_raise(path)
    entries = _read_zip_entries(path)
    payloads = {info.filename: data for info, data in entries}

    story_parts = _story_parts(names)
    xml_parts_to_load = set(story_parts)
    xml_parts_to_load.update(
        part
        for part in ("word/footnotes.xml", "word/settings.xml")
        if part in payloads
    )
    roots: dict[str, etree._Element] = {}
    for part in sorted(xml_parts_to_load):
        if part not in payloads:
            continue
        try:
            roots[part] = _parse_xml(payloads[part])
        except etree.XMLSyntaxError as exc:
            raise FormatterError(
                "INVALID_INPUT",
                f"OOXML 部件解析失败: {part}",
                details={"part": part, "cause": str(exc)},
            ) from exc

    story_roots = {part: roots[part] for part in story_parts if part in roots}
    applied_by_kind: dict[str, int] = {}
    touched: set[str] = set()
    for op in normalized:
        if op.kind == "postfill_run_font":
            count = _apply_run_font(story_roots, op)
            touched.update(story_roots)
        elif op.kind == "postfill_hyperlink_style":
            count = _apply_hyperlink_style(story_roots, op)
            touched.update(story_roots)
        elif op.kind == "postfill_footnote_numfmt":
            count = _apply_footnote_numfmt(roots, op)
            for part in ("word/footnotes.xml", "word/document.xml", "word/settings.xml"):
                if part in roots:
                    touched.add(part)
        else:
            raise FormatterError(
                "INVALID_INPUT",
                f"S7 不支持操作 kind: {op.kind}",
                details={"op_id": op.op_id, "kind": op.kind},
            )
        applied_by_kind[op.kind] = applied_by_kind.get(op.kind, 0) + 1

    replacements = {part: _serialize_xml(roots[part]) for part in touched}
    _write_zip_atomic(path, entries, replacements)
    _validate_final_ooxml(path)
    return PostfillResult(
        applied=len(normalized),
        applied_by_kind=dict(sorted(applied_by_kind.items())),
        validated=True,
        output_sha256=sha256_file(path),
    )
