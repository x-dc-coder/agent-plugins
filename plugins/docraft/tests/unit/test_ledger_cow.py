from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path

import pytest
from pydantic import ValidationError

import formatter.versions.refs as refs_module
from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.io.acl import is_write_denied, unprotect_file
from formatter.io.fs import sha256_bytes, sha256_file
from formatter.reviews import ReviewStore
from formatter.schema.version import RefPointer, ReviewEvent, ReviewRecord, VersionNode
from formatter.service import FormatterService
from formatter.versions import ObjectStore, VersionLedger
from formatter.versions.ledger import GENESIS_SHA256

pytestmark = pytest.mark.ledger_cow


@pytest.fixture(autouse=True)
def cleanup_protected_files(tmp_path):
    yield
    if not tmp_path.exists():
        return
    for candidate in sorted(tmp_path.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if candidate.is_file():
            try:
                unprotect_file(candidate)
            except OSError:
                pass


def _write(path: Path, payload: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def _initial_ledger(tmp_path: Path, payload: bytes = b"base-v1"):
    paths = FormatterPaths(tmp_path / "project")
    ledger = VersionLedger(paths)
    staging = _write(tmp_path / "staging-initial.docx", payload)
    node = ledger.create_initial_version(staging)
    return paths, ledger, staging, node


def _ledger_lines(paths: FormatterPaths) -> list[str]:
    return (paths.project / "versions/ledger.jsonl").read_text(encoding="utf-8").splitlines()


def _assert_readonly(path: Path) -> None:
    assert not (path.stat().st_mode & stat.S_IWRITE)
    if os.name == "nt":
        assert is_write_denied(path)


def test_service_version_writes_bind_transaction_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("WP_FORMATTER_GLOBAL_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("WP_FORMATTER_PROJECT_DIR", str(tmp_path / "project"))
    service = FormatterService()
    first_payload = _write(tmp_path / "service-v1.docx", b"service-v1")
    second_payload = _write(tmp_path / "service-v2.docx", b"service-v2")

    first = service.create_initial_version(first_payload)
    second = service.fork_version("v001", second_payload)

    assert first["txn_id"]
    assert second["txn_id"]
    assert first["txn_id"] != second["txn_id"]
    receipt_ids = {
        json.loads(path.read_text(encoding="utf-8"))["txn_id"]
        for path in (service.paths.project / "transactions").glob("*/receipt.json")
    }
    assert receipt_ids == {first["txn_id"], second["txn_id"]}
    ledger_records = [json.loads(line) for line in _ledger_lines(service.paths)]
    assert [record["txn_id"] for record in ledger_records] == [first["txn_id"], second["txn_id"]]


def test_schema_contracts_extra_forbid_lowercase_hash_and_utc():
    node = VersionNode(
        version_id="v001",
        base_sha256="a" * 64,
        reason="bootstrap",
        created_at="2026-12-14T08:00:00+08:00",
    )
    assert node.created_at == "2026-12-14T00:00:00+00:00"
    assert node.parent_version_id is None
    with pytest.raises(ValidationError):
        VersionNode(version_id="v001", base_sha256="A" * 64, reason="bootstrap")
    with pytest.raises(ValidationError):
        VersionNode(version_id="v001", base_sha256="a" * 64, reason="bootstrap", unexpected=1)

    review = ReviewRecord(
        review_id="rv_late",
        base_version_id="v001",
        base_sha256="a" * 64,
        path="versions/v001/reviews/rv_late.docx",
        source_sha256="b" * 64,
        ledger_fp="wp.ledger-fp/1:abc",
        intake_status="clean",
        mounted_at="2026-12-14T08:00:00+08:00",
    )
    assert review.mounted_at.endswith("+00:00")
    assert review.unmounted_at is None
    with pytest.raises(ValidationError):
        ReviewRecord(
            review_id="rv_late",
            base_version_id="v001",
            base_sha256="a" * 64,
            path="x",
            source_sha256="b" * 64,
            ledger_fp="fp",
            intake_status="unknown",
        )

    event = ReviewEvent(review_id="rv_late", event="deferred", details={"comment_key": "c1"})
    assert event.created_at.endswith("+00:00")
    assert ReviewEvent(review_id="rv_late", event_type="extracted").event == "extracted"

    pointer = RefPointer(ref="head", version_id="v001", updated_at="2026-12-14T08:00:00+08:00")
    assert pointer.updated_at.endswith("+00:00")
    with pytest.raises(ValidationError):
        RefPointer(ref="head", version_id="v001", unexpected=True)


def test_object_seal_readonly_reuse_and_guards(tmp_path):
    paths = FormatterPaths(tmp_path / "project")
    store = ObjectStore(paths)
    staging = _write(tmp_path / "staging.docx", b"PK\x03\x04 sealed-docx-v1")
    digest = store.seal_bytes(staging)
    obj = paths.project / "versions/objects" / digest[:2] / f"{digest}.docx"
    assert obj.is_file()
    assert sha256_file(obj) == digest
    assert obj.read_bytes() == staging.read_bytes()
    _assert_readonly(obj)
    before_stat = obj.stat()
    assert store.seal_bytes(staging) == digest
    assert sha256_file(obj) == digest
    assert obj.stat().st_mtime_ns == before_stat.st_mtime_ns

    with pytest.raises(FormatterError) as caught:
        store.assert_writable_target(obj)
    assert caught.value.code == "SEALED_TARGET"

    view = paths.project / "versions/v001/base.docx"
    with pytest.raises(FormatterError) as caught:
        store.materialize_readonly_view(digest, view)
    assert caught.value.code == "SEALED_TARGET"
    assert not view.exists()

    view.parent.mkdir(parents=True)
    (view.parent / ".pending").write_bytes(b"pending\n")
    store.materialize_readonly_view(digest, view)
    assert view.read_bytes() == staging.read_bytes()
    assert sha256_file(view) == digest
    _assert_readonly(view)
    with pytest.raises(FormatterError) as caught:
        store.assert_writable_target(view)
    assert caught.value.code == "SEALED_TARGET"
    with pytest.raises(FormatterError) as caught:
        store.materialize_readonly_view(digest, view)
    assert caught.value.code == "SEALED_TARGET"

    external_copy = tmp_path / "external-copy.docx"
    shutil.copyfile(obj, external_copy)
    with pytest.raises(FormatterError) as caught:
        store.assert_not_sealed_bytes(external_copy)
    assert caught.value.code == "SEALED_BYTES"
    view_copy = tmp_path / "external-view-copy.docx"
    shutil.copyfile(view, view_copy)
    with pytest.raises(FormatterError) as caught:
        store.assert_not_sealed_bytes(view_copy)
    assert caught.value.code == "SEALED_BYTES"

    plain = _write(tmp_path / "plain.docx", b"not sealed bytes")
    store.assert_writable_target(plain)
    store.assert_not_sealed_bytes(plain)

    assert ObjectStore.export_version_name("paper", "v001") == "paper.v001.docx"
    assert ObjectStore.export_version_name("paper.docx", "v012") == "paper.v012.docx"

    unprotect_file(obj)
    unprotect_file(view)
    assert obj.stat().st_mode & stat.S_IWRITE
    if os.name == "nt":
        assert not is_write_denied(obj)


def test_initial_fork_refs_atomic_and_history_immutable(tmp_path, monkeypatch):
    paths = FormatterPaths(tmp_path / "project")
    ledger = VersionLedger(paths)
    staging1 = _write(tmp_path / "staging1.docx", b"base-v1")
    v1 = ledger.create_initial_version(staging1)
    assert v1.version_id == "v001"
    assert v1.parent_version_id is None
    assert v1.reason == "bootstrap"
    assert v1.base_sha256 == sha256_file(staging1)
    obj1 = ledger.objects.object_path(v1.base_sha256)
    base1 = ledger.version_dir("v001") / "base.docx"
    version1_json = ledger.version_dir("v001") / "version.json"
    assert base1.is_file() and sha256_file(base1) == v1.base_sha256
    _assert_readonly(base1)
    assert ledger.refs.get_head().version_id == "v001"
    assert ledger.refs.get_branch("main").version_id == "v001"
    assert ledger.verify_integrity() == 1
    lines_initial = _ledger_lines(paths)
    assert len(lines_initial) == 1
    line1 = json.loads(lines_initial[0])
    assert line1["seq"] == 1
    assert line1["prev_line_sha256"] == GENESIS_SHA256
    assert line1["version_id"] == "v001"
    line1_sha = sha256_bytes(lines_initial[0].encode("utf-8"))
    obj1_sha = sha256_file(obj1)
    base1_sha = sha256_file(base1)
    version1_json_sha = sha256_file(version1_json)

    writes: list[Path] = []
    real_write = refs_module.atomic_write_json

    def spy_write(path, value):
        writes.append(Path(path))
        return real_write(path, value)

    monkeypatch.setattr(refs_module, "atomic_write_json", spy_write)
    staging2 = _write(tmp_path / "staging2.docx", b"base-v2")
    v2 = ledger.fork_version(
        "v001",
        staging2,
        reason="fix",
        resolved_review_items=["rv_a#c1"],
        spec_sha256="c" * 64,
    )
    assert v2.version_id == "v002"
    assert v2.parent_version_id == "v001"
    assert v2.base_sha256 == sha256_file(staging2)
    assert v2.reason == "fix"
    assert v2.resolved_review_items == ["rv_a#c1"]
    assert v2.spec_sha256 == "c" * 64
    assert {path.name for path in writes} == {"head.json", "main.json"}
    assert not list((paths.project / "versions/refs").rglob("*.tmp"))

    assert sha256_file(obj1) == obj1_sha
    assert sha256_file(base1) == base1_sha
    assert sha256_file(version1_json) == version1_json_sha
    lines = _ledger_lines(paths)
    assert len(lines) == 2
    assert lines[0] == lines_initial[0]
    assert sha256_bytes(lines[0].encode("utf-8")) == line1_sha
    line2 = json.loads(lines[1])
    assert line2["seq"] == 2
    assert line2["prev_line_sha256"] == line1["line_sha256"]
    assert line2["input_sha256"] == v1.base_sha256
    assert line2["output_sha256"] == v2.base_sha256
    assert line2["resolved_review_items"] == ["rv_a#c1"]
    assert ledger.refs.get_head().version_id == "v002"
    assert ledger.refs.get_branch().version_id == "v002"
    assert [node.version_id for node in ledger.list_versions()] == ["v001", "v002"]


def test_restore_forward_checkout_preserves_history(tmp_path):
    paths, ledger, staging1, v1 = _initial_ledger(tmp_path)
    staging2 = _write(tmp_path / "staging2.docx", b"base-v2")
    v2 = ledger.fork_version("v001", staging2)
    obj1 = ledger.objects.object_path(v1.base_sha256)
    base1 = ledger.version_dir("v001") / "base.docx"
    version1_json = ledger.version_dir("v001") / "version.json"
    obj2 = ledger.objects.object_path(v2.base_sha256)
    base2 = ledger.version_dir("v002") / "base.docx"
    version2_json = ledger.version_dir("v002") / "version.json"
    before_hashes = {
        "obj1": sha256_file(obj1),
        "base1": sha256_file(base1),
        "version1": sha256_file(version1_json),
        "obj2": sha256_file(obj2),
        "base2": sha256_file(base2),
        "version2": sha256_file(version2_json),
    }
    lines_before = _ledger_lines(paths)

    restored = ledger.restore_version("v001")
    assert restored.version_id == "v003"
    assert restored.parent_version_id == "v002"
    assert restored.restored_from == "v001"
    assert restored.reason == "restore"
    assert restored.base_sha256 == v1.base_sha256
    restored_view = ledger.version_dir("v003") / "base.docx"
    assert sha256_file(restored_view) == v1.base_sha256
    _assert_readonly(restored_view)
    assert ledger.refs.get_head().version_id == "v003"
    assert ledger.refs.get_branch("main").version_id == "v003"

    assert sha256_file(obj1) == before_hashes["obj1"]
    assert sha256_file(base1) == before_hashes["base1"]
    assert sha256_file(version1_json) == before_hashes["version1"]
    assert sha256_file(obj2) == before_hashes["obj2"]
    assert sha256_file(base2) == before_hashes["base2"]
    assert sha256_file(version2_json) == before_hashes["version2"]
    lines_after = _ledger_lines(paths)
    assert lines_after[:2] == lines_before
    new_line = json.loads(lines_after[2])
    assert new_line["reason"] == "restore"
    assert new_line["restored_from"] == "v001"
    assert new_line["input_sha256"] == v2.base_sha256
    assert new_line["output_sha256"] == v1.base_sha256
    assert [node.version_id for node in ledger.list_versions()] == ["v001", "v002", "v003"]


def test_late_review_mount_foreign_parent_guard_and_resolution_only(tmp_path):
    paths = FormatterPaths(tmp_path / "project")
    ledger = VersionLedger(paths)
    staging1 = _write(tmp_path / "staging1.docx", b"base-v1")
    v1 = ledger.create_initial_version(staging1)
    staging2 = _write(tmp_path / "staging2.docx", b"base-v2")
    v2 = ledger.fork_version("v001", staging2)
    reviews = ReviewStore(paths, ledger)

    version1_json = ledger.version_dir("v001") / "version.json"
    base1 = ledger.version_dir("v001") / "base.docx"
    obj1 = ledger.objects.object_path(v1.base_sha256)
    v1_json_sha = sha256_file(version1_json)
    base1_sha = sha256_file(base1)
    obj1_sha = sha256_file(obj1)

    late_source = _write(tmp_path / "rv_late.docx", b"late review comments")
    record = reviews.mount_review("v001", late_source, "wp.ledger-fp/1:abc", "clean")
    assert record.review_id == "rv_late"
    assert record.base_version_id == "v001"
    assert record.base_sha256 == v1.base_sha256
    assert record.source_sha256 == sha256_file(late_source)
    assert record.ledger_fp == "wp.ledger-fp/1:abc"
    assert record.intake_status == "clean"
    assert record.unmounted_at is None
    assert record.path == "versions/v001/reviews/rv_late.docx"
    mounted_docx = paths.project / record.path
    mounted_meta = paths.project / "versions/v001/reviews/rv_late.review.json"
    assert mounted_docx.is_file() and mounted_docx.read_bytes() == late_source.read_bytes()
    assert mounted_meta.is_file()
    assert ReviewRecord.model_validate(json.loads(mounted_meta.read_text(encoding="utf-8"))) == record
    assert sha256_file(version1_json) == v1_json_sha
    assert sha256_file(base1) == base1_sha
    assert sha256_file(obj1) == obj1_sha
    assert reviews.list_mounts() == [record]
    assert reviews.list_mounts("v001") == [record]
    assert reviews.list_mounts("v002") == []
    mounts_lines = (paths.project / "versions/mounts.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(mounts_lines) == 1
    mount_line = json.loads(mounts_lines[0])
    assert mount_line["seq"] == 1
    assert mount_line["prev_line_sha256"] == GENESIS_SHA256
    assert mount_line["review_id"] == "rv_late"

    event = reviews.append_event(
        ReviewEvent(review_id="rv_late", event="deferred", details={"comment_key": "c9"})
    )
    assert event.event == "deferred"
    assert reviews.verify_integrity() == 2
    events_lines = (paths.project / "versions/review_events.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(events_lines[0])["review_id"] == "rv_late"

    mounts_before = (paths.project / "versions/mounts.jsonl").read_bytes()
    foreign_source = _write(tmp_path / "rv_foreign.docx", b"foreign review")
    with pytest.raises(FormatterError) as caught:
        reviews.mount_review("v001", foreign_source, "wp.ledger-fp/1:bad", intake_status="foreign")
    assert caught.value.code == "REVIEW_BASE_MISMATCH"
    assert (paths.project / "versions/mounts.jsonl").read_bytes() == mounts_before
    assert not (paths.project / "versions/v001/reviews/rv_foreign.docx").exists()

    staging3 = _write(tmp_path / "staging3.docx", b"base-v3")
    with pytest.raises(FormatterError) as caught:
        ledger.fork_version("rv_late", staging3)
    assert caught.value.code in {"INVALID_INPUT", "REVIEW_BASE_MISMATCH"}
    with pytest.raises(FormatterError):
        ledger.fork_version("v009", staging3)
    assert [node.version_id for node in ledger.list_versions()] == ["v001", "v002"]
    assert ledger.refs.get_head().version_id == "v002"

    lines_before_resolution = _ledger_lines(paths)
    base2 = ledger.version_dir("v002") / "base.docx"
    version2_json = ledger.version_dir("v002") / "version.json"
    base2_sha = sha256_file(base2)
    version2_json_sha = sha256_file(version2_json)
    resolved = ledger.fork_version(
        "v002",
        staging_docx=None,
        reason="resolution_only",
        resolved_review_items=["rv_late#c9"],
    )
    assert resolved.version_id == "v003"
    assert resolved.parent_version_id == "v002"
    assert resolved.base_sha256 == v2.base_sha256
    assert resolved.reason == "resolution_only"
    assert resolved.resolved_review_items == ["rv_late#c9"]
    resolved_view = ledger.version_dir("v003") / "base.docx"
    assert sha256_file(resolved_view) == v2.base_sha256
    _assert_readonly(resolved_view)
    assert sha256_file(base2) == base2_sha
    assert sha256_file(version2_json) == version2_json_sha
    lines_after_resolution = _ledger_lines(paths)
    assert lines_after_resolution[:2] == lines_before_resolution
    resolution_line = json.loads(lines_after_resolution[2])
    assert resolution_line["reason"] == "resolution_only"
    assert resolution_line["input_sha256"] == v2.base_sha256
    assert resolution_line["output_sha256"] == v2.base_sha256
    assert ledger.refs.get_head().version_id == "v003"
    assert [node.version_id for node in ledger.list_versions()] == ["v001", "v002", "v003"]


@pytest.mark.parametrize(
    ("field", "value"),
    [("reason", "fix"), ("spec_sha256", "d" * 64)],
)
def test_version_node_non_id_tamper_detected_by_get_and_list(tmp_path, field, value):
    paths = FormatterPaths(tmp_path / "project")
    ledger = VersionLedger(paths)
    staging = _write(tmp_path / "node-tamper.docx", b"node-tamper")
    ledger.create_initial_version(staging, spec_sha256="c" * 64)
    version_json = ledger.version_dir("v001") / "version.json"
    payload = json.loads(version_json.read_text(encoding="utf-8"))
    payload[field] = value
    version_json.chmod(stat.S_IWRITE | stat.S_IREAD)
    version_json.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(FormatterError) as caught:
        ledger.get_version("v001")
    assert caught.value.code == "LEDGER_TAMPERED"
    assert caught.value.details["field"] == field
    with pytest.raises(FormatterError) as caught:
        ledger.list_versions()
    assert caught.value.code == "LEDGER_TAMPERED"
    assert caught.value.details["field"] == field


@pytest.mark.parametrize("mutation", ["modify", "delete_last", "delete_middle", "truncate"])
def test_ledger_tamper_detected_and_writes_rejected(tmp_path, mutation):
    paths = FormatterPaths(tmp_path / "project")
    ledger = VersionLedger(paths)
    first = _write(tmp_path / "s1.docx", b"base-v1")
    ledger.create_initial_version(first)
    second = _write(tmp_path / "s2.docx", b"base-v2")
    ledger.fork_version("v001", second)
    third = _write(tmp_path / "s3.docx", b"base-v3")
    ledger.fork_version("v002", third)
    ledger_path = paths.project / "versions/ledger.jsonl"
    original = ledger_path.read_text(encoding="utf-8").splitlines()
    if mutation == "modify":
        changed = original[0].replace('"v001"', '"v999"', 1)
        assert changed != original[0]
        new_lines = [changed, *original[1:]]
    elif mutation == "delete_last":
        new_lines = original[:-1]
    elif mutation == "delete_middle":
        new_lines = [original[0], *original[2:]]
    else:
        new_lines = []
    ledger_path.write_text(("\n".join(new_lines) + "\n") if new_lines else "", encoding="utf-8")
    with pytest.raises(FormatterError) as caught:
        ledger.verify_integrity()
    assert caught.value.code == "LEDGER_TAMPERED"

    new_staging = _write(tmp_path / f"new-{mutation}.docx", f"new-{mutation}".encode())
    before_dirs = sorted(entry.name for entry in (paths.project / "versions").iterdir() if entry.is_dir())
    before_tampered = ledger_path.read_bytes()
    with pytest.raises(FormatterError) as caught:
        ledger.fork_version("v001", new_staging)
    assert caught.value.code == "LEDGER_TAMPERED"
    after_dirs = sorted(entry.name for entry in (paths.project / "versions").iterdir() if entry.is_dir())
    assert after_dirs == before_dirs
    assert ledger_path.read_bytes() == before_tampered


@pytest.mark.parametrize("mutation", ["modify", "delete_last", "truncate"])
def test_mounts_tamper_detected_and_mount_rejected(tmp_path, mutation):
    paths, ledger, _, _ = _initial_ledger(tmp_path)
    reviews = ReviewStore(paths, ledger)
    first = _write(tmp_path / "rv_a.docx", b"review-a")
    second = _write(tmp_path / "rv_b.docx", b"review-b")
    reviews.mount_review("v001", first, "fp-a")
    reviews.mount_review("v001", second, "fp-b")
    mounts_path = paths.project / "versions/mounts.jsonl"
    original = mounts_path.read_text(encoding="utf-8").splitlines()
    if mutation == "modify":
        changed = original[0].replace("fp-a", "fp-hacked")
        assert changed != original[0]
        new_lines = [changed, *original[1:]]
    elif mutation == "delete_last":
        new_lines = original[:-1]
    else:
        new_lines = []
    mounts_path.write_text(("\n".join(new_lines) + "\n") if new_lines else "", encoding="utf-8")
    with pytest.raises(FormatterError) as caught:
        reviews.verify_integrity()
    assert caught.value.code == "LEDGER_TAMPERED"

    third = _write(tmp_path / "rv_c.docx", b"review-c")
    before = mounts_path.read_bytes()
    with pytest.raises(FormatterError) as caught:
        reviews.mount_review("v001", third, "fp-c")
    assert caught.value.code == "LEDGER_TAMPERED"
    assert mounts_path.read_bytes() == before
    assert not (paths.project / "versions/v001/reviews/rv_c.docx").exists()


def test_deleted_mounts_ledger_with_remaining_reviews_is_tampered(tmp_path):
    paths, ledger, _, _ = _initial_ledger(tmp_path)
    reviews = ReviewStore(paths, ledger)
    source = _write(tmp_path / "rv_remaining.docx", b"remaining-review")
    reviews.mount_review("v001", source, "fp-remaining")
    review_meta = paths.project / "versions/v001/reviews/rv_remaining.review.json"
    assert review_meta.is_file()

    (paths.project / "versions/mounts.jsonl").unlink()
    (paths.project / "versions/mounts.head.json").unlink()

    with pytest.raises(FormatterError) as caught:
        reviews.verify_integrity()
    assert caught.value.code == "LEDGER_TAMPERED"
    assert caught.value.details["disk"] == ["rv_remaining"]
    assert caught.value.details["mounted"] == []


def test_review_events_tamper_detected(tmp_path):
    paths, ledger, _, _ = _initial_ledger(tmp_path)
    reviews = ReviewStore(paths, ledger)
    reviews.append_event(ReviewEvent(review_id="rv_a", event="extracted"))
    events_path = paths.project / "versions/review_events.jsonl"
    line = events_path.read_text(encoding="utf-8").splitlines()[0]
    tampered = line.replace('"extracted"', '"tampered"')
    assert tampered != line
    events_path.write_text(tampered + "\n", encoding="utf-8")
    with pytest.raises(FormatterError) as caught:
        reviews.verify_integrity()
    assert caught.value.code == "LEDGER_TAMPERED"
    with pytest.raises(FormatterError) as caught:
        reviews.append_event(ReviewEvent(review_id="rv_b", event="deferred"))
    assert caught.value.code == "LEDGER_TAMPERED"
