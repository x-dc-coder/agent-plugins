from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from docx_samples import commented_paragraph, make_docx, paragraph
from formatter.anchors import baseline_text
from formatter.anchors.locate import document_paragraphs
from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.io.acl import unprotect_file
from formatter.io.fs import sha256_file
from formatter.reviews import (
    ResolutionDecision,
    ReviewStore,
    attach_review,
    classify_review,
    extract_review_items,
    resolve_reviews,
)
from formatter.versions import VersionLedger

pytestmark = pytest.mark.reviews


@pytest.fixture(autouse=True)
def cleanup_readonly_files(tmp_path):
    yield
    if not tmp_path.exists():
        return
    for candidate in sorted(tmp_path.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if candidate.is_file():
            try:
                unprotect_file(candidate)
            except OSError:
                pass


def _ledger(tmp_path: Path, paragraphs=None) -> tuple[FormatterPaths, VersionLedger, ReviewStore, Path]:
    paths = FormatterPaths(tmp_path / "project")
    ledger = VersionLedger(paths)
    base = make_docx(tmp_path / "base.docx", paragraphs or [
        paragraph("alpha beta gamma", "p1"), paragraph("second paragraph", "p2"),
    ])
    ledger.create_initial_version(base)
    return paths, ledger, ReviewStore(paths, ledger), ledger.version_dir("v001") / "base.docx"


def _decision(review_id: str, key: str, action: str, **kwargs) -> ResolutionDecision:
    return ResolutionDecision(
        review_id=review_id, comment_key=key, action=action, decided_by="x-dc", **kwargs,
    )


def test_ledger_fingerprint_clean_drifted_foreign(tmp_path):
    _, _, _, base = _ledger(tmp_path)
    clean = make_docx(
        tmp_path / "rv_clean.docx", [commented_paragraph("alpha beta gamma", 6, 10, para_id="p1"), paragraph("second paragraph", "p2")],
        comments=[{"id": 0, "body": "replace beta with delta"}],
    )
    drifted = make_docx(tmp_path / "rv_drifted.docx", [
        commented_paragraph("alpha beta gamma changed", 6, 10, para_id="p1"), paragraph("second paragraph", "p2"),
    ], comments=[{"id": 0, "body": "replace beta with delta"}])
    foreign = make_docx(tmp_path / "rv_foreign.docx", [paragraph("完全无关的另一篇论文内容", "x1")])

    assert classify_review(base, clean).status == "clean"
    drift_result = classify_review(base, drifted)
    assert drift_result.status == "drifted"
    assert drift_result.ledger_fp.startswith("wp.ledger-fp/1:")
    assert classify_review(base, foreign).status == "foreign"
    foreign_paths, foreign_ledger, foreign_reviews, _ = _ledger(tmp_path / "foreign-project")
    with pytest.raises(FormatterError) as caught:
        attach_review(foreign_ledger, foreign_reviews, "v001", foreign)
    assert caught.value.code == "REVIEW_BASE_MISMATCH"


def test_two_reviews_conflict_then_single_pass_fork_preserves_history(tmp_path):
    paths, ledger, reviews, base = _ledger(tmp_path)
    source_a = make_docx(
        tmp_path / "rv_a.docx", [commented_paragraph("alpha beta gamma", 6, 10, para_id="p1"), paragraph("second paragraph", "p2")],
        comments=[{"id": 0, "author": "Mentor A", "body": "replace beta with delta"}],
    )
    source_b = make_docx(
        tmp_path / "rv_b.docx", [commented_paragraph("alpha beta gamma", 6, 10, para_id="p1"), paragraph("second paragraph", "p2")],
        comments=[{"id": 0, "author": "Mentor B", "body": "delete beta"}],
    )
    mount_a = attach_review(ledger, reviews, "v001", source_a)
    mount_b = attach_review(ledger, reviews, "v001", source_b)
    items_a = extract_review_items(base, paths.project / mount_a.path, review_id=mount_a.review_id)
    items_b = extract_review_items(base, paths.project / mount_b.path, review_id=mount_b.review_id)
    key_a, key_b = items_a[0].comment_key, items_b[0].comment_key

    old_base_sha = sha256_file(base)
    old_object_sha = sha256_file(ledger.objects.object_path(ledger.get_version("v001").base_sha256))
    old_version_json_sha = sha256_file(ledger.version_dir("v001") / "version.json")
    mounts_path = paths.project / "versions/mounts.jsonl"
    old_mounts_sha = sha256_file(mounts_path)
    assert len(ledger.list_versions()) == 1

    with pytest.raises(FormatterError) as caught:
        resolve_reviews(ledger, reviews, "v001", [])
    assert caught.value.code == "REVIEW_CONFLICT"
    assert len(caught.value.details["conflicts"]) == 1
    assert {item["review_id"] for item in caught.value.details["conflicts"][0].values()} == {"rv_a", "rv_b"}
    assert len(ledger.list_versions()) == 1
    assert sha256_file(mounts_path) == old_mounts_sha

    result = resolve_reviews(ledger, reviews, "v001", [
        _decision("rv_a", key_a, "accept", anchor_tier=items_a[0].location.tier, evidence=items_a[0].location.to_dict()),
        _decision("rv_b", key_b, "reject", anchor_tier=items_b[0].location.tier),
    ])
    assert result.reason == "review_resolve"
    assert result.accepted_text_changes == 1
    assert len(ledger.list_versions()) == 2
    version = ledger.get_version(result.version_id)
    assert version.reason == "review_resolve"
    assert version.resolved_review_items == [f"rv_a#{key_a}"]
    resolved_text = [baseline_text(record.element) for record in document_paragraphs(ledger.version_dir("v002") / "base.docx")]
    assert resolved_text == ["alpha delta gamma", "second paragraph"]

    assert sha256_file(base) == old_base_sha
    assert sha256_file(ledger.objects.object_path(version.parent_version_id and ledger.get_version("v001").base_sha256)) == old_object_sha
    assert sha256_file(ledger.version_dir("v001") / "version.json") == old_version_json_sha
    assert sha256_file(mounts_path) == old_mounts_sha
    events = [json.loads(line) for line in (paths.project / "versions/review_events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(event["review_id"], event["action"]) for event in events] == [("rv_a", "accept"), ("rv_b", "reject")]
    resolution = json.loads((paths.project / result.resolution_path).read_text(encoding="utf-8"))
    assert resolution["version_id"] == "v002"
    assert resolution["schema_version"] == "wp.fmt-resolution/1"


def test_all_rejected_still_forks_resolution_only(tmp_path):
    paths, ledger, reviews, base = _ledger(tmp_path)
    review_docx = make_docx(
        tmp_path / "rv_reject.docx", [commented_paragraph("alpha beta gamma", 6, 10, para_id="p1"), paragraph("second paragraph", "p2")],
        comments=[{"id": 0, "body": "delete beta"}],
    )
    mount = attach_review(ledger, reviews, "v001", review_docx)
    item = extract_review_items(base, paths.project / mount.path, review_id=mount.review_id)[0]
    parent_sha = ledger.get_version("v001").base_sha256
    result = resolve_reviews(ledger, reviews, "v001", [_decision("rv_reject", item.comment_key, "reject")])
    version = ledger.get_version(result.version_id)
    assert result.reason == version.reason == "resolution_only"
    assert version.base_sha256 == parent_sha
    assert sha256_file(ledger.version_dir("v002") / "base.docx") == parent_sha
    assert version.resolved_review_items == [f"rv_reject#{item.comment_key}"]
    assert (paths.project / result.resolution_path).is_file()
    assert len(ledger.list_versions()) == 2


def test_unresolved_l4_blocks_then_defer_allows_resolution_only(tmp_path):
    paths, ledger, reviews, base = _ledger(tmp_path)
    review_docx = make_docx(
        tmp_path / "rv_orphan.docx", [paragraph("alpha beta gamma", "p1"), paragraph("second paragraph", "p2")],
        comments=[{"id": 0, "body": "delete beta"}],
    )
    mount = attach_review(ledger, reviews, "v001", review_docx)
    item = extract_review_items(base, paths.project / mount.path, review_id=mount.review_id)[0]
    assert item.location.code == "ORPHAN_COMMENT"
    with pytest.raises(FormatterError) as caught:
        resolve_reviews(ledger, reviews, "v001", [])
    assert caught.value.code == "UNLOCATED_COMMENT"
    assert len(ledger.list_versions()) == 1
    result = resolve_reviews(ledger, reviews, "v001", [_decision("rv_orphan", item.comment_key, "defer")])
    assert result.reason == "resolution_only"
    assert len(ledger.list_versions()) == 2


def test_manual_anchor_allows_l4_accept(tmp_path):
    paths, ledger, reviews, base = _ledger(tmp_path)
    review_docx = make_docx(
        tmp_path / "rv_manual.docx", [paragraph("alpha beta gamma", "p1"), paragraph("second paragraph", "p2")],
        comments=[{"id": 0, "body": "replace beta with omega"}],
    )
    mount = attach_review(ledger, reviews, "v001", review_docx)
    item = extract_review_items(base, paths.project / mount.path, review_id=mount.review_id)[0]
    decision = _decision(
        "rv_manual", item.comment_key, "accept", anchor_tier="manual",
        manual_anchor={"para_id": "p1", "start": 6, "end": 10},
    )
    result = resolve_reviews(ledger, reviews, "v001", [decision])
    assert result.reason == "review_resolve"
    text = baseline_text(document_paragraphs(ledger.version_dir("v002") / "base.docx")[0].element)
    assert text == "alpha omega gamma"


def test_multiple_accepted_edits_apply_right_to_left(tmp_path):
    from lxml import etree
    from docx_samples import W

    paths, ledger, reviews, base = _ledger(tmp_path)
    text = "alpha beta gamma"
    multi = etree.Element(f"{{{W}}}p")
    multi.set("{http://schemas.microsoft.com/office/word/2010/wordml}paraId", "p1")
    marker = etree.SubElement(multi, f"{{{W}}}commentRangeStart")
    marker.set(f"{{{W}}}id", "0")
    run = etree.SubElement(multi, f"{{{W}}}r")
    etree.SubElement(run, f"{{{W}}}t").text = "alpha"
    marker = etree.SubElement(multi, f"{{{W}}}commentRangeEnd")
    marker.set(f"{{{W}}}id", "0")
    run = etree.SubElement(multi, f"{{{W}}}r")
    etree.SubElement(run, f"{{{W}}}commentReference").set(f"{{{W}}}id", "0")
    run = etree.SubElement(multi, f"{{{W}}}r")
    etree.SubElement(run, f"{{{W}}}t").text = " beta "
    marker = etree.SubElement(multi, f"{{{W}}}commentRangeStart")
    marker.set(f"{{{W}}}id", "1")
    run = etree.SubElement(multi, f"{{{W}}}r")
    etree.SubElement(run, f"{{{W}}}t").text = "gamma"
    marker = etree.SubElement(multi, f"{{{W}}}commentRangeEnd")
    marker.set(f"{{{W}}}id", "1")
    run = etree.SubElement(multi, f"{{{W}}}r")
    etree.SubElement(run, f"{{{W}}}commentReference").set(f"{{{W}}}id", "1")
    review_docx = make_docx(
        tmp_path / "rv_multi.docx", [multi, paragraph("second paragraph", "p2")],
        comments=[
            {"id": 0, "body": "replace alpha with ALPHA"},
            {"id": 1, "body": "replace gamma with GAMMA"},
        ],
    )
    mount = attach_review(ledger, reviews, "v001", review_docx)
    items = extract_review_items(base, paths.project / mount.path, review_id=mount.review_id)
    decisions = [_decision(mount.review_id, item.comment_key, "accept") for item in items]
    result = resolve_reviews(ledger, reviews, "v001", decisions)
    assert result.accepted_text_changes == 2
    text = baseline_text(document_paragraphs(ledger.version_dir("v002") / "base.docx")[0].element)
    assert text == "ALPHA beta GAMMA"
