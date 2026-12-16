from __future__ import annotations

import io
import json
import os
import stat
import zipfile
from pathlib import Path

import pytest

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.io.acl import deny_write, is_write_denied, set_readonly
from formatter.io.fs import atomic_write_bytes, atomic_write_json, canonical_json, read_json, sha256_file
from formatter.io.zip_guard import ZipSecurityError, safe_extract_zip
from formatter.transactions.manager import TransactionManager
from formatter.versions.ledger import ChainedJsonl

pytestmark = pytest.mark.txn_io


def test_double_layout_and_project_priority(tmp_path, monkeypatch):
    paths = FormatterPaths(tmp_path / "project")
    paths.initialize()
    assert (paths.project / "versions/objects").is_dir()
    assert (paths.project / "audit").is_dir()
    assert (paths.project / ".gitignore").is_file()
    assert (paths.global_dir / "runtime/locks").is_dir()
    for root, spec_id in ((paths.project, "demo"), (paths.global_dir, "global-demo")):
        package = root / "specs" / spec_id
        package.mkdir(parents=True)
        (package / "manifest.json").write_text("{}", encoding="utf-8")
        (package / "format_spec.json").write_text(
            json.dumps({"schema_version": "wp.fmt-spec/2"}), encoding="utf-8"
        )
    assert paths.resolve_spec("demo") == paths.project / "specs/demo"
    assert paths.resolve_spec("global-demo") == paths.global_dir / "specs/global-demo"


def test_corrupt_project_spec_never_falls_back(tmp_path):
    paths = FormatterPaths(tmp_path / "project")
    paths.initialize()
    for root in (paths.project, paths.global_dir):
        package = root / "specs/demo"
        package.mkdir(parents=True)
        (package / "format_spec.json").write_text(json.dumps({"schema_version": "wp.fmt-spec/2"}), encoding="utf-8")
    (paths.project / "specs/demo/format_spec.json").write_text("broken", encoding="utf-8")
    with pytest.raises(FormatterError) as caught:
        paths.resolve_spec("demo")
    assert caught.value.code == "SPEC_CHAIN_BROKEN"


@pytest.mark.parametrize("name", ["../escape.txt", "/absolute.txt", "C:" + "\\escape.txt", "C:escape.txt", "", "a/../../escape.txt"])
def test_zip_path_attacks_rejected(tmp_path, name):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(name, b"bad")
    with pytest.raises(ZipSecurityError):
        safe_extract_zip(archive, tmp_path / "extracted")


def test_zip_expansion_limit(tmp_path):
    archive = tmp_path / "bomb.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("large.txt", b"x" * 200_000)
    with pytest.raises(ZipSecurityError):
        safe_extract_zip(archive, tmp_path / "extracted", max_total_bytes=100)


def test_atomic_hash_json_readonly_acl(tmp_path):
    target = tmp_path / "value.json"
    atomic_write_json(target, {"b": 2, "a": "中文"})
    assert target.read_text(encoding="utf-8") == canonical_json({"a": "中文", "b": 2})
    assert read_json(target) == {"a": "中文", "b": 2}
    assert sha256_file(target) == sha256_file(target)
    atomic_write_bytes(target, b"replaced")
    assert target.read_bytes() == b"replaced"
    set_readonly(target)
    assert target.stat().st_mode & stat.S_IWRITE == 0
    deny_write(target)
    try:
        assert is_write_denied(target) or os.name == "nt"
    finally:
        from formatter.io.acl import cleanup_protection
        cleanup_protection(target)
    assert target.read_bytes() == b"replaced"


@pytest.mark.parametrize("failure", ["seal", "audit", "interrupt"])
def test_fault_injection_repeated_and_recovery(tmp_path, monkeypatch, failure):
    for index in range(10):
        root = tmp_path / f"{failure}-{index}"
        paths = FormatterPaths(root / "project")
        manager = TransactionManager(paths)
        original = manager._seal if failure == "seal" else manager._append_audit
        def injected(self, *args, **kwargs):
            if failure in ("audit", "interrupt") and self.state == "intent":
                return original(*args, **kwargs)
            raise OSError("injected")
        monkeypatch.setattr(manager, "_seal" if failure == "seal" else "_append_audit", injected.__get__(manager))
        receipt = manager.run(kind="seal", inputs={"payload": "中文"}, payload=b"complete staging")
        assert receipt is None
        assert manager.visible_version_count() == 0
        assert manager.receipt_count() == 0
        monkeypatch.setattr(manager, "_seal" if failure == "seal" else "_append_audit", original)
        if failure == "interrupt":
            (manager.transaction_dir / "staging" / "validate.json").unlink()
        recovered = TransactionManager(paths).recover_transactions()
        expected = 1 if failure == "audit" else 0
        assert recovered["committed"] == expected
        assert recovered["aborted"] == (0 if failure == "audit" else 1)
        assert manager.visible_version_count() == 0
        assert manager.receipt_count() == expected
        if failure == "audit":
            assert recovered["audit_pending"] == 1
            audit = (paths.project / "audit/transactions.jsonl").read_text(encoding="utf-8")
            assert manager.txn_id in audit
        receipts = list((paths.project / "transactions").glob("*/receipt.json"))
        complete = list((paths.project / "transactions").glob("*/staging/validate.json"))
        assert len(receipts) == (len(complete) if failure == "audit" else 0)


def test_ledger_sidecar_catches_up_after_append_crash(tmp_path):
    paths = FormatterPaths(tmp_path / "project")
    paths.initialize()
    ledger_path = paths.project / "versions/ledger.jsonl"
    sidecar_path = paths.project / "versions/ledger.head.json"
    chain = ChainedJsonl(ledger_path, sidecar_path)
    chain.append({"event": "first"})
    previous_sidecar = sidecar_path.read_bytes()
    chain.append({"event": "second"})
    sidecar_path.write_bytes(previous_sidecar)

    assert ChainedJsonl(ledger_path, sidecar_path).verify_integrity() == 2
    assert json.loads(sidecar_path.read_text(encoding="utf-8"))["line_count"] == 2


def test_recover_transactions_cleans_orphan_pending_version(tmp_path):
    paths = FormatterPaths(tmp_path / "project")
    manager = TransactionManager(paths)
    orphan = paths.project / "versions/v009"
    orphan.mkdir(parents=True)
    (orphan / ".pending").write_bytes(b"pending\n")
    atomic_write_bytes(orphan / "base.docx", b"uncommitted")

    result = TransactionManager(paths).recover_transactions()

    assert result["orphans_cleaned"] == 1
    assert not orphan.exists()


def test_audit_pending_compensation_commits_complete_staging(tmp_path, monkeypatch):
    paths = FormatterPaths(tmp_path / "project")
    manager = TransactionManager(paths)
    original = manager._append_audit
    calls = 0
    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("audit unavailable")
        return original(*args, **kwargs)
    monkeypatch.setattr(manager, "_append_audit", fail_once)
    assert manager.run(kind="seal", inputs={}, payload=b"complete") is None
    assert manager.visible_version_count() == 0
    result = TransactionManager(paths).recover_transactions()
    assert result["audit_pending"] == 1
    assert manager.receipt_count() == 1
    assert manager.visible_version_count() == 0
    lines = (paths.project / "audit/transactions.jsonl").read_text(encoding="utf-8").splitlines()
    assert len({json.loads(line)["txn_id"] for line in lines}) == 1
