"""Read-only document snapshots and fail-closed element anchors."""
from __future__ import annotations

import hashlib
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from lxml import etree

from formatter.io.fs import canonical_json
from formatter.anchors.stories import (
    ContainerPath, ParagraphRecord, W14_PARA_ID, W_NS, W_P, W_T,
    iter_story_paragraphs, object_fingerprint, paragraph_style_id, sha256_bytes,
    story_type_for_part,
)
from formatter.anchors.tminus import accepted_text, baseline_text, object_hashes, paragraph_texts
from formatter.anchors.locate import (
    AnchorLocateResult, AnchorLocator, CommentAnnotation, CommentRange, ParagraphPoint,
    locate_comments, parse_comment_bundle, read_docx_parts,
)

W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
ANCHOR_SCHEMA_VERSION = "wp.anchor/1"
RSID_RE = re.compile(r"^\{[^}]+}rsid[A-Za-z0-9]*$")
STORY_PART_RE = re.compile(r"^word/(header\d+|footer\d+|footnotes|endnotes|comments)\.xml$")
CANONICAL_STORY_TYPES = frozenset({"body", "header", "footer", "footnote"})
ALLOWED_STORY_TYPES = CANONICAL_STORY_TYPES | frozenset({"endnote", "textbox", "comment", "other"})



def file_sha256(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_xml(data: bytes) -> etree._Element:
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def paragraph_text(element: etree._Element) -> str:
    """常规接受态文本；文本框内容由独立 story 表示。"""
    return accepted_text(element)


_TOC_STYLE_LEVELS = {
    "toc1": "1", "toc10": "1",
    "toc2": "2", "toc20": "2",
    "toc3": "3", "toc30": "3",
}
_TOC_EXTRA_STYLES = frozenset({
    "toc4", "toc5", "toc6", "toc7", "toc8", "toc9",
})
_TOC_HEADING_STYLES = frozenset({"tocheading", "目录标题"})
_TOC_HEADING_TEXTS = frozenset({"tableofcontents", "contents", "目录"})
_FIELD_TAGS = (
    f"{{{W_NS}}}fldChar",
    f"{{{W_NS}}}fldSimple",
    f"{{{W_NS}}}instrText",
)


def toc_entry_level(element: etree._Element) -> str | None:
    """段落样式是 TOC1..3（含 Pandoc 的 TOC10/20/30）时返回级别，否则 None。"""
    folded = paragraph_style_id(element).replace(" ", "").casefold()
    return _TOC_STYLE_LEVELS.get(folded)


def is_toc_entry_paragraph(element: etree._Element) -> bool:
    return toc_entry_level(element) is not None


def is_toc_heading_paragraph(element: etree._Element) -> bool:
    """判断段落样式是否为 TOC Heading（含 TOCHeading / 目录标题）。"""
    folded = paragraph_style_id(element).replace(" ", "").casefold()
    return folded in _TOC_HEADING_STYLES


def _is_toc_entry_style(element: etree._Element) -> bool:
    """判断段落是否为 TOC1..9（含 Pandoc 的 TOC10/20/30）条目段。"""
    if is_toc_entry_paragraph(element):
        return True
    folded = paragraph_style_id(element).replace(" ", "").casefold()
    return folded in _TOC_EXTRA_STYLES


def _is_toc_heading_text(text: str) -> bool:
    """判断文本是否为常见中英文目录标题。"""
    return re.sub(r"\s+", "", text).casefold() in _TOC_HEADING_TEXTS


def _paragraph_has_field(element: etree._Element) -> bool:
    """判断段落内是否包含 Word 域节点。"""
    return any(next(element.iter(tag), None) is not None for tag in _FIELD_TAGS)


def paragraph_anchor(
    element: etree._Element, index: int, *, part: str, document_sha256: str,
    record: ParagraphRecord | None = None,
) -> "ElementAnchor":
    text = paragraph_text(element)
    return ElementAnchor(
        document_sha256=document_sha256, part=part,
        story_type=record.container.story if record else story_type_for_part(part),
        para_id=element.get(W14_PARA_ID), para_index=index,
        text_prefix=text[:80], text_sha256=sha256_bytes(text.encode("utf-8")),
        container=record.container if record else None,
        para_index_in_container=record.para_index_in_container if record else None,
        style_id=record.style_id if record else paragraph_style_id(element),
        object_hashes=record.object_hashes if record else tuple(object_hashes(element)),
        baseline_text_sha256=sha256_bytes(baseline_text(element).encode("utf-8")),
    )


def fingerprint_parts(parts: dict[str, bytes]) -> str:
    canonical: dict[str, str] = {}
    included = {"word/styles.xml", "word/numbering.xml", "docProps/core.xml", "docProps/app.xml"}
    for part, data in sorted(parts.items()):
        is_story = part.endswith(".xml") and (part == "word/document.xml"
            or part.startswith(("word/header", "word/footer", "word/footnote", "word/endnote", "word/comment")))
        if not is_story and part not in included:
            continue
        root = parse_xml(data)
        for element in root.iter():
            for attr in list(element.attrib):
                if RSID_RE.match(attr) or attr in {W14_PARA_ID, f"{{{W14_NS}}}textId"}:
                    del element.attrib[attr]
            if part in {"docProps/core.xml", "docProps/app.xml"} and etree.QName(element).localname in {
                "created", "modified", "lastPrinted", "revision", "totalTime"
            }:
                element.text = ""
        canonical[part] = etree.tostring(root, method="xml").decode("utf-8")
    return sha256_bytes(canonical_json(canonical).encode("utf-8"))


class AnchorError(RuntimeError):
    code = "stale_anchor"


class StaleAnchorError(AnchorError):
    pass


class StaleSnapshotError(AnchorError):
    code = "stale_snapshot"


@dataclass(frozen=True)
class ElementAnchor:
    document_sha256: str
    part: str
    story_type: str
    para_id: str | None
    para_index: int
    text_prefix: str
    text_sha256: str
    container: ContainerPath | None = None
    para_index_in_container: int | None = None
    style_id: str = ""
    object_hashes: tuple[str, ...] = ()
    baseline_text_sha256: str | None = None

    def __post_init__(self) -> None:
        if self.para_index < 0:
            raise ValueError("para_index 必须非负")
        if self.story_type not in ALLOWED_STORY_TYPES:
            raise ValueError(f"不支持的 story_type: {self.story_type}")

    @property
    def schema_version(self) -> str:
        return ANCHOR_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        payload = dict(self.__dict__)
        if self.container is not None:
            payload["container"] = self.container.to_dict()
            payload["object_hashes"] = list(self.object_hashes)
        return {"schema_version": ANCHOR_SCHEMA_VERSION, **payload}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ElementAnchor":
        payload = {k: v for k, v in data.items() if k != "schema_version"}
        if isinstance(payload.get("container"), dict):
            raw = dict(payload["container"])
            raw["table_path"] = tuple(tuple(item) for item in raw.get("table_path", []))
            payload["container"] = ContainerPath(**raw)
        if "object_hashes" in payload:
            payload["object_hashes"] = tuple(payload["object_hashes"])
        return cls(**payload)


@dataclass
class DocumentSnapshot:
    document_sha256: str
    content_fingerprint: str
    parts: dict[str, bytes] = field(repr=False)
    anchors: list[ElementAnchor] = field(default_factory=list)
    paragraphs: list[ParagraphRecord] = field(default_factory=list, repr=False)
    styles: dict[str, Any] = field(default_factory=dict)

    def root(self, part: str = "word/document.xml") -> etree._Element:
        if part not in self.parts:
            raise StaleSnapshotError(f"部件不存在: {part}")
        return parse_xml(self.parts[part])

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "wp.doc-snapshot/1",
            "document_sha256": self.document_sha256,
            "content_fingerprint": self.content_fingerprint,
            "anchors": [a.to_dict() for a in self.anchors],
            "styles": self.styles,
        }


def inspect_xml_snapshot(docx_path: Path | str) -> DocumentSnapshot:
    """Build an anchor index without writing or normalizing the source file."""
    path = Path(docx_path).resolve()
    digest = file_sha256(path)
    with zipfile.ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}
    fingerprint = fingerprint_parts(parts)
    snapshot = DocumentSnapshot(digest, fingerprint, parts)
    anchors: list[ElementAnchor] = []
    paragraphs: list[ParagraphRecord] = []
    for part, data in sorted(parts.items()):
        if not (part == "word/document.xml" or STORY_PART_RE.match(part)):
            continue
        for record in iter_story_paragraphs(parse_xml(data), part):
            paragraphs.append(record)
            anchors.append(paragraph_anchor(
                record.element, len(anchors), part=part, document_sha256=digest, record=record,
            ))
    snapshot.anchors = anchors
    snapshot.paragraphs = paragraphs
    if "word/styles.xml" in parts:
        root = parse_xml(parts["word/styles.xml"])
        snapshot.styles = {
            style.get(f"{{{W_NS}}}styleId", ""): {
                "name": style.find(f"{{{W_NS}}}name").get(f"{{{W_NS}}}val")
                if style.find(f"{{{W_NS}}}name") is not None else "",
                "type": style.get(f"{{{W_NS}}}type", ""),
            }
            for style in root.findall(f"{{{W_NS}}}style")
        }
    return snapshot


class AnchorResolver:
    """Resolve only through text-verified identity; para_index is display-only."""

    def __init__(self, snapshot: DocumentSnapshot | Path | str):
        self.snapshot = snapshot if isinstance(snapshot, DocumentSnapshot) else inspect_xml_snapshot(snapshot)

    def resolve(self, anchor: ElementAnchor, *, part: str | None = None) -> etree._Element:
        if anchor.document_sha256 != self.snapshot.document_sha256:
            raise StaleSnapshotError("document_sha256 已漂移")
        target_part = part or anchor.part
        if target_part not in self.snapshot.parts:
            raise StaleAnchorError(f"锚点部件不存在: {target_part}")
        part_story = story_type_for_part(target_part)
        if anchor.story_type in CANONICAL_STORY_TYPES and part_story != anchor.story_type:
            raise StaleAnchorError(f"story_type 与部件不一致: {anchor.story_type} / {target_part}")
        records = [record for record in self.snapshot.paragraphs if record.container.part == target_part]
        if anchor.container is not None:
            records = [record for record in records if record.container.compatible_with(anchor.container)]
        elif anchor.story_type in ALLOWED_STORY_TYPES:
            records = [record for record in records if record.container.story == anchor.story_type]
        by_id = [record for record in records if anchor.para_id and record.para_id == anchor.para_id]
        matches = [record for record in by_id
                   if sha256_bytes(paragraph_text(record.element).encode("utf-8")) == anchor.text_sha256]
        if not matches:
            matches = [record for record in records
                       if sha256_bytes(paragraph_text(record.element).encode("utf-8")) == anchor.text_sha256]
        if len(matches) == 1:
            return matches[0].element
        if len(by_id) == 1 and anchor.text_sha256 == sha256_bytes(paragraph_text(by_id[0].element).encode("utf-8")):
            return by_id[0].element
        if not matches and anchor.para_id:
            root = self.snapshot.root(target_part)
            bookmarks = [node for node in root.iter(f"{{{W_NS}}}bookmarkStart")
                         if node.get(f"{{{W_NS}}}name") == anchor.para_id]
            if len(bookmarks) == 1:
                matches = [record for record in records if record.element in set(bookmarks[0].iterancestors(W_P))
                           and sha256_bytes(paragraph_text(record.element).encode("utf-8")) == anchor.text_sha256]
        if not matches:
            raise StaleAnchorError(f"锚点文本已变更: {anchor.part}/{anchor.para_id or anchor.text_prefix}")
        if len(matches) != 1:
            raise StaleAnchorError(f"锚点文本匹配不唯一 ({len(matches)} 个段落)，拒绝写入")
        return matches[0].element


def _build_paragraph_lookup(
    paragraphs: list[etree._Element],
) -> tuple[dict[str, list[int]], dict[str, list[int]], list[str]]:
    """为局部重绑构建按文本哈希与 w14:paraId 的下标索引。"""
    located: dict[str, list[int]] = {}
    by_para_id: dict[str, list[int]] = {}
    digests: list[str] = []
    for index, paragraph in enumerate(paragraphs):
        digest = sha256_bytes(paragraph_text(paragraph).encode("utf-8"))
        digests.append(digest)
        located.setdefault(digest, []).append(index)
        para_id = paragraph.get(W14_PARA_ID)
        if para_id:
            by_para_id.setdefault(para_id, []).append(index)
    return located, by_para_id, digests


def _disambiguate_window_matches(
    anchor: ElementAnchor,
    orig_idx: int,
    chosen: list[int],
    *,
    old_same_hash: list[tuple[int, ElementAnchor]],
    origin: int,
    growth: int,
    paragraph_count: int,
    window: int,
) -> int | None:
    """在局部窗口多匹配时，仅在零位移原位或固有重复组数量守恒时消歧。"""
    if len(chosen) == 1:
        return chosen[0]
    if len(chosen) <= 1:
        return None
    if growth == 0 and paragraph_count == origin and anchor.para_index in chosen:
        return anchor.para_index
    old_lo = anchor.para_index - window
    old_hi = anchor.para_index + window
    old_group = [
        (idx, item) for idx, item in old_same_hash
        if old_lo <= item.para_index <= old_hi
    ]
    if len(old_group) >= 2 and len(chosen) == len(old_group):
        rank = next((i for i, (idx, _) in enumerate(old_group) if idx == orig_idx), None)
        if rank is not None:
            return chosen[rank]
    return None


def rebind_anchors_local_text_window(
    anchors: list[ElementAnchor],
    paragraphs: list[etree._Element],
    *,
    part: str,
    document_sha256: str,
    window: int = 12,
    allow_rewritten_para_ids: set[str] | frozenset[str] | None = None,
    allow_rewritten_indices: dict[int, int] | None = None,
) -> list[ElementAnchor]:
    """S5 插题注后的局部重绑：优先 paraId+text 唯一匹配，再按窗口与安全消歧匹配。

    空文本哈希无法区分段，保持原锚点（写入路径本就不用 para_index）。
    ``allow_rewritten_para_ids`` 与 ``allow_rewritten_indices`` 仅用于 S5 自身
    原位改写过文本的段落放行，其余段落仍严格校验 ``text_sha256``。
    """
    if window < 0:
        raise ValueError("window 必须非负")
    empty_hash = sha256_bytes(b"")
    located, by_para_id, digests = _build_paragraph_lookup(paragraphs)
    old_by_hash: dict[str, list[tuple[int, ElementAnchor]]] = {}
    for orig_idx, anchor in enumerate(anchors):
        if anchor.part == part and anchor.text_sha256 != empty_hash:
            old_by_hash.setdefault(anchor.text_sha256, []).append((orig_idx, anchor))
    for group in old_by_hash.values():
        group.sort(key=lambda pair: (pair[1].para_index, pair[0]))

    origin = max((anchor.para_index for anchor in anchors if anchor.part == part), default=-1) + 1
    growth = max(0, len(paragraphs) - origin)
    rebound: list[ElementAnchor] = []
    for orig_idx, anchor in enumerate(anchors):
        if anchor.part != part or anchor.text_sha256 == empty_hash:
            rebound.append(anchor)
            continue
        target_index: int | None = None
        if anchor.para_id:
            if allow_rewritten_para_ids and anchor.para_id in allow_rewritten_para_ids:
                rewritten_id_matches = by_para_id.get(anchor.para_id, [])
                if len(rewritten_id_matches) == 1:
                    target_index = rewritten_id_matches[0]
            if target_index is None:
                id_matches = [
                    index for index in by_para_id.get(anchor.para_id, [])
                    if digests[index] == anchor.text_sha256
                ]
                if len(id_matches) == 1:
                    target_index = id_matches[0]
        elif allow_rewritten_indices and anchor.para_index in allow_rewritten_indices:
            mapped_index = allow_rewritten_indices[anchor.para_index]
            if (
                isinstance(mapped_index, int)
                and not isinstance(mapped_index, bool)
                and 0 <= mapped_index < len(paragraphs)
            ):
                target_index = mapped_index
        if target_index is None:
            candidates = located.get(anchor.text_sha256, [])
            lo = max(0, anchor.para_index - window)
            hi = min(len(paragraphs) - 1, anchor.para_index + window + growth)
            chosen = [index for index in candidates if lo <= index <= hi]
            target_index = _disambiguate_window_matches(
                anchor,
                orig_idx,
                chosen,
                old_same_hash=old_by_hash.get(anchor.text_sha256, []),
                origin=origin,
                growth=growth,
                paragraph_count=len(paragraphs),
                window=window,
            )
            if target_index is None:
                raise StaleAnchorError(
                    f"局部锚点重绑失败: {anchor.part}/{anchor.text_prefix!r} 窗口内 {len(chosen)} 个匹配"
                )
        paragraph = paragraphs[target_index]
        rebound.append(paragraph_anchor(
            paragraph, target_index, part=part, document_sha256=document_sha256,
        ))
    return rebound


def rebind_anchors_insert_file(
    anchors: list[ElementAnchor],
    paragraphs: list[etree._Element],
    *,
    part: str,
    document_sha256: str,
    paragraph_offset: int,
    window: int = 12,
) -> list[ElementAnchor]:
    """S1 InsertFile：按插入前序号的排他半径重绑正文，再加封面前缀位移。

    ``window`` 是相对 ``anchor.para_index`` 的排他半径。``window=1`` 只接受原槽位，
    更大的窗口会把相邻同文段落判为歧义。``paragraphs`` 若是未含封面的正文序列，
    命中下标加上 ``paragraph_offset`` 才是插入后的段落序号；若传入的已是插入后的
    全文，调用方应传 ``paragraph_offset=0``，并把窗口加宽到能覆盖封面位移。
    """
    if window < 0 or paragraph_offset < 0:
        raise ValueError("window 与 paragraph_offset 必须非负")
    empty_hash = sha256_bytes(b"")
    located: dict[str, list[int]] = {}
    for index, paragraph in enumerate(paragraphs):
        digest = sha256_bytes(paragraph_text(paragraph).encode("utf-8"))
        located.setdefault(digest, []).append(index)
    rebound: list[ElementAnchor] = []
    for anchor in anchors:
        if anchor.part != part or anchor.text_sha256 == empty_hash:
            rebound.append(anchor)
            continue
        candidates = [
            index for index in located.get(anchor.text_sha256, [])
            if abs(index - anchor.para_index) < window
        ]
        if len(candidates) != 1:
            raise StaleAnchorError(
                f"InsertFile 锚点重绑失败: {anchor.part}/{anchor.text_prefix!r} 窗口内 {len(candidates)} 个匹配"
            )
        chosen = candidates[0]
        rebound.append(paragraph_anchor(
            paragraphs[chosen], chosen + paragraph_offset,
            part=part, document_sha256=document_sha256,
        ))
    return rebound


def rebind_anchors_continuous_sections(
    anchors: list[ElementAnchor],
    paragraphs: list[etree._Element],
    *,
    part: str,
    document_sha256: str,
) -> list[ElementAnchor]:
    """S0 adds empty section paragraphs; preserve text identity around the insertion."""
    return rebind_anchors_local_text_window(
        anchors, paragraphs, part=part, document_sha256=document_sha256,
    )


def _match_unique_para_id_for_toc(
    anchor: ElementAnchor,
    paragraphs: list[etree._Element],
    by_para_id: dict[str, list[int]],
    digests: list[str],
) -> int | None:
    """按唯一 w14:paraId 匹配；含域或 TOC Heading 段落允许 S6 改写后重绑。"""
    if not anchor.para_id:
        return None
    id_candidates = by_para_id.get(anchor.para_id, [])
    if len(id_candidates) != 1:
        return None
    idx = id_candidates[0]
    candidate = paragraphs[idx]
    if digests[idx] == anchor.text_sha256:
        return idx
    if _paragraph_has_field(candidate) or is_toc_heading_paragraph(candidate):
        return idx
    return None


def _rebind_or_skip_toc_internal(
    anchor: ElementAnchor,
    paragraphs: list[etree._Element],
    old_paragraph: etree._Element | None,
    *,
    lo: int,
    hi: int,
    part: str,
    document_sha256: str,
) -> ElementAnchor | None:
    """识别 TOC 内部段（目录标题与 TOC 1..9 条目）；无法在窗口重绑时跳过。"""
    old_is_heading = (
        (old_paragraph is not None and is_toc_heading_paragraph(old_paragraph))
        or _is_toc_heading_text(anchor.text_prefix)
    )
    if old_is_heading:
        heading_candidates = [
            index for index in range(lo, hi + 1)
            if is_toc_heading_paragraph(paragraphs[index])
        ]
        if not heading_candidates:
            heading_candidates = [
                index for index in range(lo, hi + 1)
                if _is_toc_heading_text(paragraph_text(paragraphs[index]))
            ]
        if len(heading_candidates) == 1:
            idx = heading_candidates[0]
            return paragraph_anchor(
                paragraphs[idx], idx, part=part, document_sha256=document_sha256,
            )
        return anchor
    if old_paragraph is not None and _is_toc_entry_style(old_paragraph):
        return anchor
    return None


def rebind_anchors_toc_expansion(
    anchors: list[ElementAnchor],
    paragraphs: list[etree._Element],
    *,
    part: str,
    document_sha256: str,
    window: int = 12,
    before_paragraphs: list[etree._Element] | None = None,
) -> list[ElementAnchor]:
    """S6 目录展开与域刷新后的重绑。

    优先按唯一 ``w14:paraId`` 精确匹配（含域或 ``TOC Heading`` 段落允许在 S6 求值或
    本地化后刷新锚点）。窗口匹配时正文优先于同文 TOC 条目，多匹配复用
    ``_disambiguate_window_matches`` 做固有重复消歧；找不到的目录内部段跳过，
    普通无域正文文本变化仍 fail-closed。
    """
    if window < 0:
        raise ValueError("window 必须非负")
    empty_hash = sha256_bytes(b"")
    located, by_para_id, digests = _build_paragraph_lookup(paragraphs)
    old_by_hash: dict[str, list[tuple[int, ElementAnchor]]] = {}
    for orig_idx, anchor in enumerate(anchors):
        if anchor.part == part and anchor.text_sha256 != empty_hash:
            old_by_hash.setdefault(anchor.text_sha256, []).append((orig_idx, anchor))
    for group in old_by_hash.values():
        group.sort(key=lambda pair: (pair[1].para_index, pair[0]))

    origin = max((anchor.para_index for anchor in anchors if anchor.part == part), default=-1) + 1
    growth = max(0, len(paragraphs) - origin)
    rebound: list[ElementAnchor] = []
    for orig_idx, anchor in enumerate(anchors):
        if anchor.part != part:
            rebound.append(anchor)
            continue

        target_index = _match_unique_para_id_for_toc(anchor, paragraphs, by_para_id, digests)
        if target_index is not None:
            rebound.append(paragraph_anchor(
                paragraphs[target_index], target_index, part=part, document_sha256=document_sha256,
            ))
            continue

        if anchor.text_sha256 == empty_hash:
            rebound.append(anchor)
            continue

        lo = max(0, anchor.para_index - window)
        hi = min(len(paragraphs) - 1, anchor.para_index + window + growth)
        chosen = [index for index in located.get(anchor.text_sha256, []) if lo <= index <= hi]
        body = [index for index in chosen if not _is_toc_entry_style(paragraphs[index])]
        if body:
            chosen = body

        if chosen:
            target_index = _disambiguate_window_matches(
                anchor,
                orig_idx,
                chosen,
                old_same_hash=old_by_hash.get(anchor.text_sha256, []),
                origin=origin,
                growth=growth,
                paragraph_count=len(paragraphs),
                window=window,
            )
            if target_index is None:
                raise StaleAnchorError(
                    f"目录展开后锚点重绑失败: {anchor.part}/{anchor.text_prefix!r} 窗口内 {len(chosen)} 个匹配"
                )
            rebound.append(paragraph_anchor(
                paragraphs[target_index], target_index, part=part, document_sha256=document_sha256,
            ))
            continue

        old_paragraph = (
            before_paragraphs[anchor.para_index]
            if before_paragraphs is not None and 0 <= anchor.para_index < len(before_paragraphs)
            else None
        )
        toc_rebound = _rebind_or_skip_toc_internal(
            anchor, paragraphs, old_paragraph,
            lo=lo, hi=hi, part=part, document_sha256=document_sha256,
        )
        if toc_rebound is not None:
            rebound.append(toc_rebound)
            continue

        raise StaleAnchorError(
            f"目录展开后锚点重绑失败: {anchor.part}/{anchor.text_prefix!r} 窗口内 0 个匹配"
        )
    return rebound


__all__ = [
    "ALLOWED_STORY_TYPES", "ANCHOR_SCHEMA_VERSION", "AnchorError", "AnchorLocateResult",
    "AnchorLocator", "CANONICAL_STORY_TYPES", "CommentAnnotation", "CommentRange", "ContainerPath",
    "DocumentSnapshot", "ElementAnchor", "ParagraphPoint", "ParagraphRecord", "RSID_RE",
    "STORY_PART_RE", "StaleAnchorError", "StaleSnapshotError", "W14_NS", "W14_PARA_ID",
    "W_NS", "W_P", "W_T", "accepted_text", "baseline_text", "file_sha256",
    "fingerprint_parts", "inspect_xml_snapshot", "is_toc_entry_paragraph",
    "is_toc_heading_paragraph", "iter_story_paragraphs", "locate_comments", "object_fingerprint",
    "object_hashes", "paragraph_anchor", "paragraph_style_id", "paragraph_text", "paragraph_texts",
    "parse_comment_bundle", "parse_xml", "rebind_anchors_continuous_sections",
    "rebind_anchors_insert_file", "rebind_anchors_local_text_window",
    "read_docx_parts", "rebind_anchors_toc_expansion", "sha256_bytes", "story_type_for_part", "toc_entry_level",
]
