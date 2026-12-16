"""三件批注 XML 解析与 L1→L2a→L2b→L3→L4 定位。"""
from __future__ import annotations

import difflib
import hashlib
import posixpath
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from lxml import etree

from formatter.anchors.stories import (
    ContainerPath,
    ParagraphRecord,
    W14_PARA_ID,
    W_P,
    W_TXBX_CONTENT,
    iter_story_paragraphs,
    object_fingerprint,
    sha256_bytes,
    story_type_for_part,
)
from formatter.anchors.tminus import baseline_text, ngrams, object_hashes, paragraph_texts

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W15_NS = "http://schemas.microsoft.com/office/word/2012/wordml"
W16CID_NS = "http://schemas.microsoft.com/office/word/2016/wordml/cid"
W16CE_NS = "http://schemas.microsoft.com/office/word/2018/wordml/ce"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
W_COMMENT = f"{{{W_NS}}}comment"
W_COMMENT_ID = f"{{{W_NS}}}id"
W_AUTHOR = f"{{{W_NS}}}author"
W_DATE = f"{{{W_NS}}}date"
W_COMMENT_RANGE_START = f"{{{W_NS}}}commentRangeStart"
W_COMMENT_RANGE_END = f"{{{W_NS}}}commentRangeEnd"
W_COMMENT_REFERENCE = f"{{{W_NS}}}commentReference"
W_DONE = f"{{{W15_NS}}}done"
W15_PARA_ID = f"{{{W15_NS}}}paraId"
W15_PARA_ID_PARENT = f"{{{W15_NS}}}paraIdParent"
W16CID_DURABLE_ID = f"{{{W16CID_NS}}}durableId"


def parse_xml(data: bytes) -> etree._Element:
    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def read_docx_parts(path: str | Path) -> dict[str, bytes]:
    with zipfile.ZipFile(Path(path)) as archive:
        return {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}


def document_paragraphs(docx_path: str | Path) -> list[ParagraphRecord]:
    return _records_for_parts(read_docx_parts(docx_path))


def _records_for_parts(parts: dict[str, bytes]) -> list[ParagraphRecord]:
    records: list[ParagraphRecord] = []
    for part, data in sorted(parts.items()):
        if not (part == "word/document.xml" or part.startswith(("word/header", "word/footer", "word/footnote", "word/endnote"))):
            continue
        records.extend(iter_story_paragraphs(parse_xml(data), part))
    return records


@dataclass(frozen=True)
class ParagraphPoint:
    para_id: str | None
    para_index_in_container: int
    container: ContainerPath
    char_offset: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "para_id": self.para_id,
            "para_index_in_container": self.para_index_in_container,
            "container": self.container.to_dict(),
            "char_offset": self.char_offset,
        }


@dataclass
class CommentRange:
    start: ParagraphPoint
    end: ParagraphPoint
    selected_text: str
    range_crossed: bool = False

    @property
    def single_paragraph(self) -> bool:
        return (
            self.start.container.compatible_with(self.end.container)
            and self.start.para_index_in_container == self.end.para_index_in_container
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "start": self.start.to_dict(), "end": self.end.to_dict(),
            "selected_text": self.selected_text, "range_crossed": self.range_crossed,
        }


@dataclass
class CommentAnnotation:
    numeric_id: str
    comment_key: str
    author: str
    date: str | None
    body_text: str
    durable_id: str | None = None
    para_id: str | None = None
    para_id_parent: str | None = None
    word_done: str = "unknown"
    thread_parent_key: str | None = None
    ranges: list[CommentRange] = field(default_factory=list)
    has_reference: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "numeric_id": self.numeric_id, "comment_key": self.comment_key,
            "author": self.author, "date": self.date, "body_text": self.body_text,
            "durable_id": self.durable_id, "para_id": self.para_id,
            "para_id_parent": self.para_id_parent, "word_done": self.word_done,
            "thread_parent_key": self.thread_parent_key,
            "ranges": [item.to_dict() for item in self.ranges],
            "has_reference": self.has_reference,
        }


@dataclass
class AnchorLocateResult:
    comment_key: str
    tier: str
    code: str
    evidence: dict[str, Any]
    review_id: str | None = None
    paragraph: ParagraphRecord | None = None
    located_range: CommentRange | None = None
    comment: CommentAnnotation | None = None

    @property
    def ok(self) -> bool:
        return self.tier in {"L1", "L2a", "L2b", "L3", "manual"}

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": "wp.anchor-locate/1",
            "comment_key": self.comment_key, "review_id": self.review_id,
            "tier": self.tier, "code": self.code,
            "located_range": self.located_range.to_dict() if self.located_range else None,
            "evidence": self.evidence,
        }


def _comment_body(comment: etree._Element) -> str:
    chunks: list[str] = []
    for paragraph in comment.iter(W_P):
        chunks.append(baseline_text(paragraph))
    return "\n".join(chunks)


def _marker_offsets(paragraph: etree._Element) -> dict[str, list[tuple[str, int]]]:
    markers: dict[str, list[tuple[str, int]]] = {}

    def walk(node: etree._Element, offset: int) -> int:
        if node.tag in {W_COMMENT_RANGE_START, W_COMMENT_RANGE_END, W_COMMENT_REFERENCE}:
            markers.setdefault(etree.QName(node).localname, []).append((node.get(W_COMMENT_ID, ""), offset))
            return offset
        if node.tag == W_TXBX_CONTENT:
            return offset
        if node.tag == f"{{{W_NS}}}ins":
            # 基线上的批注标记通常位于修订外；修订内标记不参与基线定位。
            return offset
        if node.tag in {f"{{{W_NS}}}t", f"{{{W_NS}}}delText"}:
            return offset + len(node.text or "")
        for child in node:
            offset = walk(child, offset)
        return offset

    walk(paragraph, 0)
    return markers


def _point_for_marker(
    records: list[ParagraphRecord],
    marker: tuple[str, int],
) -> tuple[ParagraphRecord, ParagraphPoint] | None:
    comment_id, offset = marker
    for record in records:
        offsets = _marker_offsets(record.element)
        if any(cid == comment_id for cid, _ in offsets.get("commentRangeStart", [])):
            return record, ParagraphPoint(
                record.para_id, record.para_index_in_container, record.container, offset,
            )
    return None


def _ordered_record_key(record: ParagraphRecord) -> tuple[Any, ...]:
    container = record.container
    return (
        container.part, container.story, container.section_index, container.table_path,
        container.textbox_id or "", record.para_index_in_container,
    )


def parse_comment_bundle(parts: dict[str, bytes]) -> list[CommentAnnotation]:
    comments_root = parse_xml(parts["word/comments.xml"]) if "word/comments.xml" in parts else None
    if comments_root is None:
        return []
    annotations: dict[str, CommentAnnotation] = {}
    durable_to_id: dict[str, str] = {}
    para_to_id: dict[str, str] = {}
    for comment in comments_root.iter(W_COMMENT):
        numeric_id = comment.get(W_COMMENT_ID, "")
        if not numeric_id or numeric_id in annotations:
            continue
        durable_id = comment.get(W16CID_DURABLE_ID)
        author = comment.get(W_AUTHOR, "")
        date = comment.get(W_DATE)
        body = _comment_body(comment)
        body_hash = sha256_bytes(body.encode("utf-8"))
        key = durable_id or f"{author}|{date or ''}|{body_hash}"
        annotation = CommentAnnotation(numeric_id, key, author, date, body, durable_id)
        annotations[numeric_id] = annotation
        if durable_id:
            durable_to_id[durable_id] = numeric_id
        p = next(comment.iter(W_P), None)
        para_id = p.get(f"{{{W14_NS}}}paraId") if p is not None else None
        if para_id:
            annotation.para_id = para_id
            para_to_id[para_id] = numeric_id

    extended: dict[str, etree._Element] = {}
    if "word/commentsExtended.xml" in parts:
        for item in parse_xml(parts["word/commentsExtended.xml"]):
            para_id = item.get(W15_PARA_ID)
            if para_id:
                extended[para_id] = item
    if "word/commentsIds.xml" in parts:
        id_items = [item for item in parse_xml(parts["word/commentsIds.xml"]).iter()
                    if item.tag in {f"{{{W16CID_NS}}}commentId", f"{{{W16CE_NS}}}commentId"}]
        ordered_ids = list(annotations)
        for position, item in enumerate(id_items):
            durable_id = item.get(W16CID_DURABLE_ID)
            para_id = item.get(W15_PARA_ID)
            numeric_id = durable_to_id.get(durable_id or "")
            if numeric_id is None and position < len(ordered_ids):
                numeric_id = ordered_ids[position]
            if numeric_id and para_id:
                annotations[numeric_id].para_id = para_id
                para_to_id[para_id] = numeric_id
    for para_id, item in extended.items():
        numeric_id = para_to_id.get(para_id)
        if numeric_id is None:
            continue
        annotation = annotations[numeric_id]
        done = item.get(W_DONE)
        annotation.word_done = done if done is not None else "unknown"
        annotation.para_id_parent = item.get(W15_PARA_ID_PARENT)

    fallback_counts: dict[str, int] = {}
    for annotation in annotations.values():
        if annotation.durable_id is None:
            fallback_counts[annotation.comment_key] = fallback_counts.get(annotation.comment_key, 0) + 1
    for annotation in annotations.values():
        if annotation.durable_id is None and fallback_counts[annotation.comment_key] > 1:
            annotation.comment_key = f"{annotation.comment_key}#{annotation.numeric_id}"
    for annotation in annotations.values():
        if annotation.para_id_parent:
            parent_id = para_to_id.get(annotation.para_id_parent)
            annotation.thread_parent_key = annotations[parent_id].comment_key if parent_id else annotation.para_id_parent

    records = _records_for_parts(parts)
    starts: dict[str, tuple[ParagraphRecord, ParagraphPoint]] = {}
    ends: dict[str, tuple[ParagraphRecord, ParagraphPoint]] = {}
    marker_order: dict[tuple[str, str], int] = {}
    references: set[str] = set()
    sequence = 0
    marker_tags = {W_COMMENT_RANGE_START, W_COMMENT_RANGE_END, W_COMMENT_REFERENCE}
    for record in records:
        markers = _marker_offsets(record.element)
        offsets = {
            (etree.QName(node).localname, node.get(W_COMMENT_ID, "")): offset
            for localname, values in markers.items() for cid, offset in values
            for node in [next((item for item in record.element.iter()
                               if item.tag in marker_tags
                               and etree.QName(item).localname == localname
                               and item.get(W_COMMENT_ID, "") == cid), None)]
            if node is not None
        }
        for node in record.element.iter():
            if node.tag not in marker_tags:
                continue
            localname = etree.QName(node).localname
            cid = node.get(W_COMMENT_ID, "")
            offset = offsets[(localname, cid)]
            marker_order[(cid, localname)] = sequence
            sequence += 1
            if node.tag == W_COMMENT_RANGE_START:
                starts.setdefault(cid, (record, ParagraphPoint(
                    record.para_id, record.para_index_in_container, record.container, offset,
                )))
            elif node.tag == W_COMMENT_RANGE_END:
                ends.setdefault(cid, (record, ParagraphPoint(
                    record.para_id, record.para_index_in_container, record.container, offset,
                )))
            else:
                references.add(cid)
    for numeric_id, annotation in annotations.items():
        annotation.has_reference = numeric_id in references
        if numeric_id not in starts or numeric_id not in ends:
            continue
        start_record, start = starts[numeric_id]
        end_record, end = ends[numeric_id]
        crossed = _ordered_record_key(end_record) < _ordered_record_key(start_record)
        if start_record is end_record:
            crossed = crossed or end.char_offset < start.char_offset
            crossed = crossed or marker_order[(numeric_id, "commentRangeEnd")] < marker_order[(numeric_id, "commentRangeStart")]
        if crossed:
            selected = ""
        elif start_record is end_record:
            selected = baseline_text(start_record.element)[start.char_offset:end.char_offset]
        else:
            first = baseline_text(start_record.element)[start.char_offset:]
            last = baseline_text(end_record.element)[:end.char_offset]
            selected = "\n".join([first, last])
        annotation.ranges.append(CommentRange(start, end, selected, crossed))
    return list(annotations.values())


def _unique_para_id(records: Iterable[ParagraphRecord], para_id: str | None) -> list[ParagraphRecord]:
    if not para_id:
        return []
    return [record for record in records if record.para_id == para_id]


def _map_interval_unique(base: str, review: str, start: int, end: int) -> tuple[int, int] | None:
    matcher = difflib.SequenceMatcher(a=base, b=review, autojunk=False)

    def boundary_map(position: int, *, from_end: bool) -> set[int]:
        values: set[int] = set()
        for tag, a1, a2, b1, b2 in matcher.get_opcodes():
            if tag != "equal":
                continue
            if from_end:
                if b1 <= position <= b2:
                    values.add(a1 + (position - b1))
            elif b1 <= position <= b2:
                values.add(a1 + (position - b1))
        return values

    starts = boundary_map(start, from_end=False)
    ends = boundary_map(end, from_end=True)
    if len(starts) != 1 or len(ends) != 1:
        return None
    mapped = (next(iter(starts)), next(iter(ends)))
    return mapped if mapped[0] <= mapped[1] else None


def _lcs_bijection(
    old: list[ParagraphRecord], new: list[ParagraphRecord],
) -> dict[int, int] | None:
    old_keys = [(r.style_id, sha256_bytes(baseline_text(r.element)[:80].encode("utf-8")), r.object_count) for r in old]
    new_keys = [(r.style_id, sha256_bytes(baseline_text(r.element)[:80].encode("utf-8")), r.object_count) for r in new]
    rows, cols = len(old_keys), len(new_keys)
    lengths = [[0] * (cols + 1) for _ in range(rows + 1)]
    for i in range(rows - 1, -1, -1):
        for j in range(cols - 1, -1, -1):
            if old_keys[i] == new_keys[j]:
                lengths[i][j] = lengths[i + 1][j + 1] + 1
            else:
                lengths[i][j] = max(lengths[i + 1][j], lengths[i][j + 1])
    pairs: list[tuple[int, int]] = []
    i = j = 0
    while i < rows and j < cols:
        if old_keys[i] == new_keys[j] and lengths[i][j] == lengths[i + 1][j + 1] + 1:
            pairs.append((i, j))
            i += 1
            j += 1
        elif lengths[i + 1][j] >= lengths[i][j + 1]:
            i += 1
        else:
            j += 1
    forward = dict(pairs)
    reverse = {j: i for i, j in pairs}
    if len(forward) != len(reverse):
        return None
    for new_index, old_index in forward.items():
        if baseline_text(old[old_index].element) != baseline_text(new[new_index].element):
            return None
        if old[old_index].style_id != new[new_index].style_id:
            return None
    return forward


def _lcs_matches(
    review_record: ParagraphRecord,
    base_records: list[ParagraphRecord],
    review_records: list[ParagraphRecord],
) -> list[tuple[ParagraphRecord, str]]:
    old = [r for r in base_records if r.container.compatible_with(review_record.container)]
    new = [r for r in review_records if r.container.compatible_with(review_record.container)]
    matches: list[tuple[ParagraphRecord, str]] = []
    if not old or not new:
        return matches
    review_index = next((i for i, r in enumerate(new) if r is review_record), None)
    if review_index is None:
        return matches
    forward = _lcs_bijection(old, new)
    backward = _lcs_bijection(list(reversed(old)), list(reversed(new)))
    if forward is None or backward is None:
        return matches
    backward_forward = {len(old) - 1 - oi: len(new) - 1 - ni for ni, oi in backward.items()}
    if forward != backward_forward:
        return matches
    old_index = forward.get(review_index)
    if old_index is not None and baseline_text(old[old_index].element) == baseline_text(review_record.element):
        matches.append((old[old_index], f"container={review_record.container.to_dict()}"))
    return matches


def _locate_comment(
    base_records: list[ParagraphRecord],
    review_records: list[ParagraphRecord],
    review_record: ParagraphRecord,
    annotation: CommentAnnotation,
    review_range: CommentRange,
    review_id: str | None,
) -> AnchorLocateResult:
    def result(tier: str, code: str, evidence: dict[str, Any], **kwargs: Any) -> AnchorLocateResult:
        return AnchorLocateResult(
            annotation.comment_key, tier, code, {"review_range": review_range.to_dict(), **evidence},
            review_id=review_id, comment=annotation, **kwargs,
        )

    if review_range.range_crossed:
        return result("L4", "range_crossed", {"reason": "选区起点晚于终点"})
    compatible = [r for r in base_records if r.container.compatible_with(review_record.container)]
    id_matches = _unique_para_id(compatible, review_record.para_id)
    review_text = baseline_text(review_record.element)
    selected = review_range.selected_text
    start, end = review_range.start.char_offset, review_range.end.char_offset

    if len(id_matches) == 1:
        candidate = id_matches[0]
        if object_hashes(candidate.element) != object_hashes(review_record.element):
            return result("L4", "OBJECT_CHANGED", {"reason": "paraId 对应段落对象指纹改变", "candidate": candidate.to_dict()})
        base_text = baseline_text(candidate.element)
        if review_text == base_text:
            if base_text[start:end] == selected:
                located = CommentRange(
                    ParagraphPoint(candidate.para_id, candidate.para_index_in_container, candidate.container, start),
                    ParagraphPoint(candidate.para_id, candidate.para_index_in_container, candidate.container, end),
                    selected,
                )
                return result("L1", "OK", {"candidate": candidate.to_dict(), "text_equal": True}, paragraph=candidate, located_range=located)
        else:
            mapped = _map_interval_unique(base_text, review_text, start, end)
            if mapped and base_text[mapped[0]:mapped[1]] == selected:
                located = CommentRange(
                    ParagraphPoint(candidate.para_id, candidate.para_index_in_container, candidate.container, mapped[0]),
                    ParagraphPoint(candidate.para_id, candidate.para_index_in_container, candidate.container, mapped[1]),
                    selected,
                )
                return result("L2a", "OK", {"candidate": candidate.to_dict(), "mapped_interval": mapped}, paragraph=candidate, located_range=located)

    # L2b：全文 6-gram 检索，并同时核对唯一段落、唯一偏移和选区文本。
    context_start = max(0, start - 40)
    context_end = min(len(review_text), end + 40)
    context = review_text[context_start:context_end]
    query = [item for item in ngrams(context) if item]
    l2b_matches: list[tuple[ParagraphRecord, int, int]] = []
    if query:
        for candidate in compatible:
            text = baseline_text(candidate.element)
            offsets: set[tuple[int, int]] = set()
            for gram_index, gram in enumerate(query):
                position = text.find(gram)
                while position >= 0:
                    context_position = position - gram_index
                    local_start = context_position + start - context_start
                    local_end = context_position + end - context_start
                    if 0 <= local_start <= local_end <= len(text) and text[local_start:local_end] == selected:
                        offsets.add((local_start, local_end))
                    position = text.find(gram, position + 1)
            l2b_matches.extend((candidate, lo, hi) for lo, hi in offsets)
    if len(l2b_matches) == 1:
        candidate, local_start, local_end = l2b_matches[0]
        located = CommentRange(
            ParagraphPoint(candidate.para_id, candidate.para_index_in_container, candidate.container, local_start),
            ParagraphPoint(candidate.para_id, candidate.para_index_in_container, candidate.container, local_end),
            selected,
        )
        return result("L2b", "OK", {"candidate": candidate.to_dict(), "candidate_count": 1}, paragraph=candidate, located_range=located)

    l3_matches = _lcs_matches(review_record, base_records, review_records)
    if len(l3_matches) == 1:
        candidate, detail = l3_matches[0]
        if review_range.single_paragraph:
            text = baseline_text(candidate.element)
            local_start, local_end = start, end
            if text[local_start:local_end] == selected:
                located = CommentRange(
                    ParagraphPoint(candidate.para_id, candidate.para_index_in_container, candidate.container, local_start),
                    ParagraphPoint(candidate.para_id, candidate.para_index_in_container, candidate.container, local_end),
                    selected,
                )
                return result("L3", "OK", {"candidate": candidate.to_dict(), "lcs": detail}, paragraph=candidate, located_range=located)

    evidence: dict[str, Any] = {"l2b_candidates": len(l2b_matches), "l3_candidates": len(l3_matches)}
    if len(l2b_matches) > 1 or len(l3_matches) > 1:
        evidence["reason"] = "存在多个候选，拒绝自动选择"
    elif len(id_matches) > 1:
        evidence["reason"] = "paraId 在兼容容器中不唯一"
    else:
        evidence["reason"] = "各级证据不足"
    return result("L4", "UNLOCATED_COMMENT", evidence)


def locate_comments(
    base_docx: str | Path,
    review_docx: str | Path,
    *,
    review_id: str | None = None,
) -> list[AnchorLocateResult]:
    base_records = _records_for_parts(read_docx_parts(base_docx))
    review_parts = read_docx_parts(review_docx)
    review_records = _records_for_parts(review_parts)
    annotations = parse_comment_bundle(review_parts)
    results: list[AnchorLocateResult] = []
    for annotation in annotations:
        if not annotation.ranges or not annotation.has_reference or annotation.ranges[0].range_crossed:
            code = "range_crossed" if annotation.ranges and annotation.ranges[0].range_crossed else "ORPHAN_COMMENT"
            results.append(AnchorLocateResult(
                annotation.comment_key, "L4", code,
                {"annotation": annotation.to_dict(), "reason": "批注选区或引用不完整"},
                review_id=review_id, comment=annotation,
            ))
            continue
        review_range = annotation.ranges[0]
        start_matches = [r for r in review_records if r.container.compatible_with(review_range.start.container)
                         and r.para_index_in_container == review_range.start.para_index_in_container]
        if not review_range.single_paragraph or len(start_matches) != 1:
            results.append(AnchorLocateResult(
                annotation.comment_key, "L4", "UNLOCATED_COMMENT",
                {"reason": "当前定位仅接受单段落完整选区", "annotation": annotation.to_dict()},
                review_id=review_id, comment=annotation,
            ))
            continue
        results.append(_locate_comment(base_records, review_records, start_matches[0], annotation, review_range, review_id))
    return results


class AnchorLocator:
    """可复用基线记录的精确定位器。"""

    def __init__(self, base_docx: str | Path):
        self.base_docx = Path(base_docx)
        self.base_records = _records_for_parts(read_docx_parts(self.base_docx))

    def locate(self, review_docx: str | Path, *, review_id: str | None = None) -> list[AnchorLocateResult]:
        return locate_comments(self.base_docx, review_docx, review_id=review_id)


__all__ = [
    "AnchorLocateResult", "AnchorLocator", "CommentAnnotation", "CommentRange",
    "ParagraphPoint", "document_paragraphs", "locate_comments", "parse_comment_bundle", "read_docx_parts",
]
