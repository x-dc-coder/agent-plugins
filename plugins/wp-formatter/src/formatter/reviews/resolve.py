"""多审阅冲突检测、人工裁决与 Copy-on-Write resolve 事务。"""
from __future__ import annotations

import copy
import re
import secrets
import shutil
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from lxml import etree
from pydantic import Field

from formatter.anchors.locate import (
    AnchorLocateResult,
    CommentRange,
    ParagraphPoint,
    document_paragraphs,
)
from formatter.anchors.stories import ContainerPath, ParagraphRecord, W_P, W_TXBX_CONTENT
from formatter.anchors.tminus import baseline_text
from formatter.errors import FormatterError
from formatter.io.fs import atomic_write_bytes, atomic_write_json, sha256_file
from formatter.reviews.intake import ReviewItem, extract_review_items
from formatter.reviews.store import ReviewStore
from formatter.schema.common import ContractModel, utc_now
from formatter.schema.version import ReviewEvent, VersionNode
from formatter.versions.ledger import VersionLedger

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_PARA_ID = f"{{http://schemas.microsoft.com/office/word/2010/wordml}}paraId"


class ResolutionDecision(ContractModel):
    schema_version: Literal["wp.fmt-resolution/1"] = "wp.fmt-resolution/1"
    review_id: str = Field(pattern=r"^rv_[A-Za-z0-9][A-Za-z0-9_-]*$")
    comment_key: str = Field(min_length=1)
    action: Literal["accept", "reject", "defer"]
    anchor_tier: str | None = None
    evidence: Any = None
    decided_by: str = Field(min_length=1)
    manual_anchor: dict[str, Any] | None = None


class ResolutionResult(ContractModel):
    schema_version: Literal["wp.fmt-resolution-result/1"] = "wp.fmt-resolution-result/1"
    resolution_id: str
    base_version_id: str
    version_id: str
    reason: str
    resolution_path: str
    resolved_review_items: list[str]
    accepted_text_changes: int


def _decision_key(decision: ResolutionDecision) -> tuple[str, str]:
    return decision.review_id, decision.comment_key


def _item_key(item: ReviewItem) -> tuple[str, str]:
    return item.review_id, item.comment_key


def _same_paragraph(left: ReviewItem, right: ReviewItem) -> bool:
    a, b = left.location.located_range, right.location.located_range
    if a is None or b is None:
        return False
    return (
        a.start.container.compatible_with(b.start.container)
        and a.start.para_index_in_container == b.start.para_index_in_container
        and a.end.para_index_in_container == b.end.para_index_in_container
    )


def _overlap(left: ReviewItem, right: ReviewItem) -> bool:
    a, b = left.location.located_range, right.location.located_range
    if a is None or b is None or not _same_paragraph(left, right):
        return False
    return max(a.start.char_offset, b.start.char_offset) < min(a.end.char_offset, b.end.char_offset)


def detect_review_conflicts(
    items: list[ReviewItem],
    decisions: list[ResolutionDecision] | None = None,
) -> list[dict[str, Any]]:
    decision_map = {_decision_key(item): item for item in decisions or []}
    active = [
        item for item in items
        if decision_map.get(_item_key(item)) is None
        or decision_map[_item_key(item)].action == "accept"
    ]
    conflicts: list[dict[str, Any]] = []
    for index, left in enumerate(active):
        for right in active[index + 1:]:
            if _item_key(left) == _item_key(right) or not _overlap(left, right):
                continue
            left_sig = (left.operation, left.replacement if left.replacement is not None else left.body_text.strip())
            right_sig = (right.operation, right.replacement if right.replacement is not None else right.body_text.strip())
            if left_sig == right_sig:
                continue
            a, b = left.location.located_range, right.location.located_range
            assert a is not None and b is not None
            conflicts.append({
                "left": {
                    "review_id": left.review_id, "comment_key": left.comment_key,
                    "interval": [a.start.char_offset, a.end.char_offset],
                    "operation": left.operation, "replacement": left.replacement,
                },
                "right": {
                    "review_id": right.review_id, "comment_key": right.comment_key,
                    "interval": [b.start.char_offset, b.end.char_offset],
                    "operation": right.operation, "replacement": right.replacement,
                },
            })
    return conflicts


def _manual_location(item: ReviewItem, records: list[ParagraphRecord]) -> AnchorLocateResult | None:
    raw = item.location.evidence.get("manual_anchor") if isinstance(item.location.evidence, dict) else None
    if not isinstance(raw, dict):
        return None
    para_id = raw.get("para_id")
    container_raw = raw.get("container")
    candidates = [record for record in records if para_id and record.para_id == para_id]
    if isinstance(container_raw, dict):
        container_data = dict(container_raw)
        container_data["table_path"] = tuple(tuple(value) for value in container_data.get("table_path", []))
        container = ContainerPath(**container_data)
        candidates = [record for record in candidates if record.container.compatible_with(container)]
    if len(candidates) != 1:
        return None
    record = candidates[0]
    start = int(raw.get("start", raw.get("char_start", 0)))
    end = int(raw.get("end", raw.get("char_end", len(baseline_text(record.element)))))
    text = baseline_text(record.element)
    if not 0 <= start <= end <= len(text):
        return None
    located = CommentRange(
        ParagraphPoint(record.para_id, record.para_index_in_container, record.container, start),
        ParagraphPoint(record.para_id, record.para_index_in_container, record.container, end),
        text[start:end],
    )
    return AnchorLocateResult(
        item.comment_key, "manual", "OK", {"manual_anchor": raw}, review_id=item.review_id,
        paragraph=record, located_range=located, comment=item.location.comment,
    )


def _location_with_manual(item: ReviewItem, decision: ResolutionDecision, records: list[ParagraphRecord]) -> AnchorLocateResult:
    if decision.action != "accept" or not decision.manual_anchor:
        return item.location
    evidence = dict(item.location.evidence or {})
    evidence["manual_anchor"] = decision.manual_anchor
    manual_item = item.model_copy(update={"location": replace(item.location, evidence=evidence)})
    located = _manual_location(manual_item, records)
    if located is None:
        raise FormatterError(
            "UNLOCATED_COMMENT", "人工锚点无法唯一定位",
            details={"review_id": item.review_id, "comment_key": item.comment_key},
        )
    return located


def _text_nodes(paragraph: etree._Element) -> list[etree._Element]:
    nodes: list[etree._Element] = []
    for node in paragraph.iter():
        if any(ancestor.tag == W_TXBX_CONTENT for ancestor in node.iterancestors()):
            continue
        if node.tag in {f"{{{W_NS}}}t", f"{{{W_NS}}}delText"}:
            nodes.append(node)
    return nodes


def _replace_text_range(paragraph: etree._Element, start: int, end: int, replacement: str) -> None:
    nodes = _text_nodes(paragraph)
    offset = 0
    inserted = False
    for node in nodes:
        value = node.text or ""
        node_start, node_end = offset, offset + len(value)
        offset = node_end
        if node_end < start or (node_start > end and inserted):
            continue
        prefix = value[:max(0, start - node_start)] if node_start <= start else value
        suffix = value[max(0, end - node_start):] if node_end > end else ""
        if node_start <= start <= node_end and not inserted:
            node.text = prefix + replacement + suffix
            inserted = True
        elif node_start < end < node_end:
            node.text = suffix
        elif node_start >= start and node_end <= end:
            node.text = ""
    if not inserted:
        run = etree.SubElement(paragraph, f"{{{W_NS}}}r")
        text = etree.SubElement(run, f"{{{W_NS}}}t")
        text.text = replacement


def _clean_revisions_and_comments(root: etree._Element) -> None:
    for node in list(root.iter()):
        if node.tag in {
            f"{{{W_NS}}}commentRangeStart", f"{{{W_NS}}}commentRangeEnd", f"{{{W_NS}}}commentReference",
        }:
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
            continue
        if node.tag == f"{{{W_NS}}}del" or node.tag == f"{{{W_NS}}}moveFrom":
            parent = node.getparent()
            if parent is not None:
                parent.remove(node)
            continue
        if node.tag in {f"{{{W_NS}}}ins", f"{{{W_NS}}}moveTo"}:
            parent = node.getparent()
            if parent is not None:
                position = parent.index(node)
                for child in list(node):
                    parent.insert(position, child)
                    position += 1
                parent.remove(node)
            continue
        if node.tag == f"{{{W_NS}}}delText":
            node.tag = f"{{{W_NS}}}t"


def _write_resolved_docx(source: Path, destination: Path, edits: list[tuple[ParagraphRecord, int, int, str]]) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    grouped: dict[str, list[tuple[ParagraphRecord, int, int, str]]] = {}
    for edit in edits:
        grouped.setdefault(edit[0].container.part, []).append(edit)
    with zipfile.ZipFile(destination, "r") as archive:
        members = {name: archive.read(name) for name in archive.namelist()}
    for part in {name for name in members if name.startswith("word/") and name.endswith(".xml")}:
        root = etree.fromstring(members[part], etree.XMLParser(resolve_entities=False, no_network=True))
        if part in grouped:
            by_para_id = {
                edit[0].para_id: edit[0] for edit in grouped[part] if edit[0].para_id is not None
            }
            applied: set[int] = set()
            for paragraph in root.iter(W_P):
                record = by_para_id.get(paragraph.get(W14_PARA_ID))
                if record is None:
                    continue
                for edit_record, start, end, replacement in sorted(
                    (edit for edit in grouped[part] if edit[0] is record),
                    key=lambda edit: edit[1], reverse=True,
                ):
                    _replace_text_range(paragraph, start, end, replacement)
                    applied.add(id(edit_record))
            if len(applied) != len({id(edit[0]) for edit in grouped[part]}):
                raise FormatterError("UNLOCATED_COMMENT", "事务段落与基线记录不一致", details={"part": part})
        _clean_revisions_and_comments(root)
        members[part] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    temporary = destination.with_suffix(".tmp")
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    temporary.replace(destination)


def resolve_reviews(
    ledger: VersionLedger,
    review_store: ReviewStore,
    base_version_id: str,
    decisions: list[ResolutionDecision],
) -> ResolutionResult:
    ledger.verify_integrity()
    review_store.verify_integrity()
    base_node = ledger.get_version(base_version_id)
    base_docx = ledger.version_dir(base_version_id) / "base.docx"
    mounts = review_store.list_mounts(base_version_id)
    items: list[ReviewItem] = []
    for mount in mounts:
        mounted_docx = review_store.paths.project / mount.path
        items.extend(extract_review_items(base_docx, mounted_docx, review_id=mount.review_id))

    decision_map: dict[tuple[str, str], ResolutionDecision] = {}
    for decision in decisions:
        key = _decision_key(decision)
        if key in decision_map:
            raise FormatterError("INVALID_INPUT", "同一审阅项存在重复裁决", details={"review_id": key[0], "comment_key": key[1]})
        if not any(_item_key(item) == key for item in items):
            raise FormatterError("INVALID_INPUT", "裁决引用了不存在的审阅项", details={"review_id": key[0], "comment_key": key[1]})
        decision_map[key] = decision

    unresolved_l4 = [item for item in items if not item.location.ok and _decision_key(item) not in decision_map]
    if unresolved_l4:
        first = unresolved_l4[0]
        raise FormatterError(
            "UNLOCATED_COMMENT", "存在未人工裁决的 L4 审阅项，阻断 fork",
            details={"review_id": first.review_id, "comment_key": first.comment_key,
                     "error_code": first.location.code, "count": len(unresolved_l4)},
        )

    conflicts = detect_review_conflicts(items, decisions)
    if conflicts:
        raise FormatterError(
            "REVIEW_CONFLICT", "同一选区存在冲突审阅指令，等待人工裁决",
            details={"base_version_id": base_version_id, "conflicts": conflicts},
        )

    # 所有裁决先落只追加事件，再进入可丢弃的事务目录。
    for decision in decisions:
        review_store.append_event(ReviewEvent(
            review_id=decision.review_id, base_version_id=base_version_id,
            event=decision.action, actor=decision.decided_by, decided_by=decision.decided_by,
            comment_key=decision.comment_key, action=decision.action,
            anchor_tier=decision.anchor_tier, evidence=decision.evidence,
            details={"manual_anchor": decision.manual_anchor, "schema_version": decision.schema_version},
        ))

    records = document_paragraphs(base_docx)
    edits: list[tuple[ParagraphRecord, int, int, str]] = []
    for item in items:
        decision = decision_map.get(_item_key(item))
        if decision is None or decision.action != "accept" or not item.actionable:
            continue
        location = _location_with_manual(item, decision, records)
        if not location.ok or location.located_range is None or location.paragraph is None:
            raise FormatterError(
                "UNLOCATED_COMMENT", "接受裁决仍缺少有效锚点",
                details={"review_id": item.review_id, "comment_key": item.comment_key},
            )
        selected = location.located_range
        if not selected.single_paragraph:
            raise FormatterError(
                "UNLOCATED_COMMENT", "跨段落文本修改需要逐段人工锚点",
                details={"review_id": item.review_id, "comment_key": item.comment_key},
            )
        replacement = "" if item.operation == "delete" else (item.replacement or "")
        edits.append((location.paragraph, selected.start.char_offset, selected.end.char_offset, replacement))

    # 同段严格按字符偏移降序，保证单趟应用不改变尚未处理的位置。
    story_order = {"body": 0, "header": 1, "footer": 2, "footnote": 3, "endnote": 4, "textbox": 5}
    edits.sort(key=lambda edit: (
        story_order.get(edit[0].container.story, 99), edit[0].container.part,
        edit[0].container.section_index, edit[0].container.table_path,
        edit[0].para_index_in_container, -edit[1],
    ))
    txn_id = f"txn_{utc_now()[:10].replace('-', '')}_{utc_now()[11:19].replace(':', '')}_{secrets.token_hex(4)}"
    staging = review_store.paths.project / "transactions" / txn_id / "staging" / "base.docx"
    _write_resolved_docx(base_docx, staging, edits)
    accepted_keys = [f"{item.review_id}#{item.comment_key}" for item in items
                     if (decision_map.get(_item_key(item)) is not None
                         and decision_map[_item_key(item)].action == "accept" and item.actionable)]
    decided_keys = [f"{key[0]}#{key[1]}" for key in decision_map]
    reason = "review_resolve" if accepted_keys else "resolution_only"
    version = ledger.fork_version(
        base_version_id,
        staging_docx=staging if accepted_keys else None,
        reason=reason,
        resolved_review_items=accepted_keys or decided_keys,
        txn_id=txn_id,
    )
    resolution_id = f"rs_{secrets.token_hex(8)}"
    relative_path = f"versions/{base_version_id}/resolutions/{resolution_id}.json"
    payload = {
        "schema_version": "wp.fmt-resolution/1",
        "resolution_id": resolution_id,
        "base_version_id": base_version_id,
        "version_id": version.version_id,
        "reason": reason,
        "txn_id": txn_id,
        "created_at": utc_now(),
        "decisions": [decision.model_dump(mode="json") for decision in decisions],
        "resolved_review_items": accepted_keys or decided_keys,
        "accepted_text_changes": len(edits),
    }
    atomic_write_json(review_store.paths.project / relative_path, payload)
    return ResolutionResult(
        resolution_id=resolution_id, base_version_id=base_version_id,
        version_id=version.version_id, reason=reason, resolution_path=relative_path,
        resolved_review_items=accepted_keys or decided_keys, accepted_text_changes=len(edits),
    )


__all__ = [
    "ResolutionDecision", "ResolutionResult", "detect_review_conflicts", "resolve_reviews",
]
