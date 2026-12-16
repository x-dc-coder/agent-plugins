"""wp.ledger-fp/1 审阅副本指纹、三态分类与审阅项提取。"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import ConfigDict, Field

from formatter.anchors.locate import (
    AnchorLocateResult,
    document_paragraphs,
    locate_comments,
    parse_comment_bundle,
    read_docx_parts,
)
from formatter.anchors.tminus import baseline_text, object_hashes
from formatter.errors import FormatterError
from formatter.io.fs import canonical_json
from formatter.reviews.store import ReviewStore
from formatter.schema.common import ContractModel
from formatter.schema.version import ReviewRecord
from formatter.versions.ledger import VersionLedger

LEDGER_FP_SCHEMA = "wp.ledger-fp/1"


class IntakeResult(ContractModel):
    schema_version: Literal["wp.ledger-fp/1"] = LEDGER_FP_SCHEMA
    status: Literal["clean", "drifted", "foreign"]
    ledger_fp: str
    similarity: float
    matched_characters: int
    base_characters: int
    evidence: dict[str, Any] = Field(default_factory=dict)


class ReviewItem(ContractModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, arbitrary_types_allowed=True)

    schema_version: Literal["wp.review-item/1"] = "wp.review-item/1"
    review_id: str
    comment_key: str
    operation: str
    replacement: str | None = None
    selected_text: str
    body_text: str
    location: AnchorLocateResult
    author: str = ""
    date: str | None = None
    word_done: str = "unknown"
    thread_parent_key: str | None = None

    @property
    def actionable(self) -> bool:
        return self.operation in {"replace", "delete", "insert"}


def _paragraph_facts(docx_path: str | Path) -> list[dict[str, Any]]:
    facts: list[dict[str, Any]] = []
    for record in document_paragraphs(docx_path):
        facts.append({
            "part": record.container.part,
            "story": record.container.story,
            "section_index": record.container.section_index,
            "table_path": [list(item) for item in record.container.table_path],
            "textbox_id": record.container.textbox_id,
            "text": baseline_text(record.element),
            "object_hashes": list(object_hashes(record.element)),
        })
    return facts


def fingerprint_review(base_docx: str | Path, review_docx: str | Path) -> IntakeResult:
    base = _paragraph_facts(base_docx)
    review = _paragraph_facts(review_docx)
    base_sequence = [item["text"] for item in base]
    review_sequence = [item["text"] for item in review]
    matcher = difflib.SequenceMatcher(a=base_sequence, b=review_sequence, autojunk=False)
    matching_blocks = matcher.get_matching_blocks()
    base_characters = sum(len(text) for text in base_sequence)
    matched_characters = sum(
        len(base_sequence[i]) for block in matching_blocks for i in range(block.a, block.a + block.size)
    )
    paragraph_similarity = matcher.ratio()
    character_matcher = difflib.SequenceMatcher(
        a="\n".join(base_sequence), b="\n".join(review_sequence), autojunk=False,
    )
    character_similarity = character_matcher.ratio()
    similarity = max(paragraph_similarity, character_similarity)
    clean = (
        len(base) == len(review)
        and all(
            all(base_item[key] == review_item[key] for key in (
                "part", "story", "section_index", "table_path", "textbox_id", "text", "object_hashes",
            ))
            for base_item, review_item in zip(base, review)
        )
    )
    coverage = matched_characters / base_characters if base_characters else float(base_sequence == review_sequence)
    if clean:
        status = "clean"
    elif similarity >= 0.60 and coverage >= 0.50:
        status = "drifted"
    else:
        status = "foreign"
    digest = hashlib.sha256(canonical_json({"base": base, "review": review}).encode("utf-8")).hexdigest()
    return IntakeResult(
        status=status,
        ledger_fp=f"{LEDGER_FP_SCHEMA}:{digest}",
        similarity=round(similarity, 6),
        matched_characters=matched_characters,
        base_characters=base_characters,
        evidence={"paragraph_similarity": similarity, "matched_coverage": coverage},
    )


def classify_review(base_docx: str | Path, review_docx: str | Path) -> IntakeResult:
    return fingerprint_review(base_docx, review_docx)


def attach_review(
    ledger: VersionLedger,
    review_store: ReviewStore,
    base_version_id: str,
    review_docx_path: str | Path,
) -> ReviewRecord:
    node = ledger.get_version(base_version_id)
    base_docx = ledger.version_dir(node.version_id) / "base.docx"
    intake = classify_review(base_docx, review_docx_path)
    if intake.status == "foreign":
        raise FormatterError(
            "REVIEW_BASE_MISMATCH",
            "审阅副本与基线严重偏离，拒绝挂载",
            details={"base_version_id": base_version_id, "ledger_fp": intake.ledger_fp, "evidence": intake.evidence},
        )
    return review_store.mount_review(
        base_version_id,
        review_docx_path,
        intake.ledger_fp,
        intake.status,
        review_id=Path(review_docx_path).stem if Path(review_docx_path).stem.startswith("rv_") else None,
    )


def _operation_from_body(body: str) -> tuple[str, str | None]:
    text = body.strip()
    delete = re.match(r"^(?:delete|remove|删除|移除)\s*[:：]?\s*(.*)$", text, re.IGNORECASE | re.DOTALL)
    if delete:
        return "delete", None
    replace = re.match(
        r"^(?:replace|substitute|替换)\s*(?:with|to|为|成)?\s*[:：]?\s*(.*?)\s*(?:=>|->|→|with|to|为|成)\s*(.*)$",
        text, re.IGNORECASE | re.DOTALL,
    )
    if replace:
        return "replace", replace.group(2).strip()
    insert = re.match(r"^(?:insert|插入)\s*[:：]?\s*(.*)$", text, re.IGNORECASE | re.DOTALL)
    if insert:
        return "insert", insert.group(1).strip()
    return "comment", None


def extract_review_items(
    base_docx: str | Path,
    review_docx: str | Path,
    *,
    review_id: str | None = None,
) -> list[ReviewItem]:
    review_parts = read_docx_parts(review_docx)
    annotations = {item.comment_key: item for item in parse_comment_bundle(review_parts)}
    derived_id = review_id or Path(review_docx).stem
    if not re.fullmatch(r"^rv_[A-Za-z0-9][A-Za-z0-9_-]*$", derived_id):
        derived_id = "rv_review"
    results = locate_comments(base_docx, review_docx, review_id=derived_id)
    items: list[ReviewItem] = []
    for location in results:
        annotation = annotations[location.comment_key]
        operation, replacement = _operation_from_body(annotation.body_text)
        items.append(ReviewItem(
            review_id=derived_id,
            comment_key=location.comment_key,
            operation=operation,
            replacement=replacement,
            selected_text=location.comment.ranges[0].selected_text if location.comment and location.comment.ranges else "",
            body_text=annotation.body_text,
            location=location,
            author=annotation.author,
            date=annotation.date,
            word_done=annotation.word_done,
            thread_parent_key=annotation.thread_parent_key,
        ))
    return items


__all__ = [
    "LEDGER_FP_SCHEMA", "IntakeResult", "ReviewItem", "attach_review", "classify_review",
    "extract_review_items", "fingerprint_review",
]
