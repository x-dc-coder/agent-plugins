"""Tests for run_ctx: layout, lock/rotation, git_dirty gate, resume, void, hooks, zero deps."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from exp_contract import guards as guards_mod
from exp_contract import run_ctx as run_ctx_mod
from exp_contract import run_id as run_id_mod
from exp_contract.guards import PreconditionError, ValidationError


def test_resolve_exp_root_precedence_and_missing(tmp_path):
    root = tmp_path / "exp"
    child = root / "nested" / "deep"
    child.mkdir(parents=True)
    (root / ".exp-contract.yaml").write_text("schema_version: 1\nproject: paper-x\n", encoding="utf-8")

    assert run_ctx_mod.resolve_exp_root(None, environ={}, cwd=child) == root.resolve()
    env_root = tmp_path / "env-root"
    env_root.mkdir()
    assert (
        run_ctx_mod.resolve_exp_root(None, environ={"EXP_CONTRACT_ROOT": str(env_root)}, cwd=child)
        == env_root.resolve()
    )
    explicit = tmp_path / "explicit"
    explicit.mkdir()
    assert (
        run_ctx_mod.resolve_exp_root(
            str(explicit), environ={"EXP_CONTRACT_ROOT": str(env_root)}, cwd=child
        )
        == explicit.resolve()
    )

    empty = tmp_path / "no-marker"
    empty.mkdir()
    with pytest.raises(PreconditionError) as exc_info:
        run_ctx_mod.resolve_exp_root(None, environ={}, cwd=empty)
    assert exc_info.value.code == "EXP_ROOT_NOT_FOUND"
    assert exc_info.value.exit_code == 2


def test_load_contract_config_parses_ledger_and_ttl(tmp_path):
    root = tmp_path / "exp"
    root.mkdir()
    (root / ".exp-contract.yaml").write_text(
        "schema_version: 1\n"
        "project: paper-x\n"
        "sync_plan_ttl_hours: 12\n"
        "ledger:\n"
        "  max_bytes: 2048\n"
        "  max_lines: 3\n",
        encoding="utf-8",
    )
    cfg = run_ctx_mod.load_contract_config(root)
    assert cfg["project"] == "paper-x"
    assert cfg["sync_plan_ttl_hours"] == 12.0
    assert cfg["ledger"] == {"max_bytes": 2048, "max_lines": 3}

    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / ".exp-contract.yaml").write_text("schema_version: 9\n", encoding="utf-8")
    with pytest.raises(PreconditionError) as exc_info:
        run_ctx_mod.load_contract_config(bad)
    assert exc_info.value.code == "SCHEMA_VERSION_UNSUPPORTED"
    assert exc_info.value.exit_code == 2


def test_file_lock_exclusive_timeout_and_stale_cleanup(tmp_path):
    lock_path = tmp_path / "runs" / "index.lock"
    with run_ctx_mod.file_lock(lock_path, purpose="test", node_id="gpu03"):
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
        assert payload["purpose"] == "test"
        assert payload["node_id"] == "gpu03"
        assert isinstance(payload["pid"], int)
        with pytest.raises(PreconditionError) as exc_info:
            with run_ctx_mod.file_lock(
                lock_path, purpose="nested", node_id="gpu03", timeout=0.1, poll_interval=0.02
            ):
                pass
        assert exc_info.value.code == "LOCK_TIMEOUT"
        assert exc_info.value.exit_code == 2
    assert not lock_path.exists()

    # Stale lock left by a dead process on the same node is cleaned with a warning.
    stale_payload = {
        "pid": 999999,
        "node_id": "gpu03",
        "acquired_at_utc": "2000-01-01T00:00:00Z",
        "purpose": "stale",
    }
    lock_path.write_text(json.dumps(stale_payload), encoding="utf-8")
    warnings: list[str] = []
    with run_ctx_mod.file_lock(
        lock_path,
        purpose="fresh",
        node_id="gpu03",
        stale_after=0.01,
        timeout=1.0,
        warn=warnings.append,
    ):
        assert json.loads(lock_path.read_text(encoding="utf-8"))["purpose"] == "fresh"
    assert warnings and "陈旧锁" in warnings[0]
    assert not lock_path.exists()


def test_index_rotation_checksum_and_partial_tail_repair(tmp_path):
    root = tmp_path / "exp"
    root.mkdir()
    run_id = run_id_mod.build_run_id(
        "gpu03",
        "sft",
        moment=datetime(2026, 12, 15, 9, 0, 0, tzinfo=timezone.utc),
        random_hex="1" * 32,
        generated_slug=False,
    )
    cfg = {"ledger": {"max_bytes": 16 * 1024 * 1024, "max_lines": 2}}
    for index in range(3):
        event = run_ctx_mod.new_event(
            "run_checkpoint",
            node_id="gpu03",
            run_id=run_id,
            status="running",
            stage=f"s{index}",
            segment_key=f"seg-{index}",
        )
        run_ctx_mod.append_index_event(root, event, config=cfg, node_id="gpu03")

    archive_dir = run_ctx_mod.archive_dir(root)
    archives = sorted(archive_dir.glob("index-*.jsonl"))
    assert len(archives) == 1
    archive = archives[0]
    sidecar = archive.with_name(archive.name + ".sha256")
    assert sidecar.is_file()
    assert sidecar.read_text(encoding="utf-8").strip() == guards_mod.sha256_file(archive)

    result = run_ctx_mod.read_index_events(root)
    assert result["archives"] == archives
    assert len(result["events"]) == 4  # 2 archived + index_header + 1 new event
    headers = [event for event in result["events"] if event["event_type"] == "index_header"]
    assert len(headers) == 1
    assert headers[0]["previous_archive"].endswith(archive.name)
    assert headers[0]["archive_sha256"] == guards_mod.sha256_file(archive)
    assert run_ctx_mod.verify_index(root)["ok"] is True

    active = run_ctx_mod.index_path(root)
    with active.open("a", encoding="utf-8", newline="") as stream:
        stream.write('{"broken":')
    read_after = run_ctx_mod.read_index_events(root)
    assert any(issue["code"] == "partial_tail" for issue in read_after["issues"])
    repaired = run_ctx_mod.verify_index(root, repair=True)
    assert "truncated_partial_tail" in repaired["repaired"]
    assert active.read_text(encoding="utf-8").endswith("\n")

    sidecar.write_text("0" * 64 + "\n", encoding="utf-8")
    tampered = run_ctx_mod.verify_index(root)
    assert tampered["ok"] is False
    assert any(item["code"] == "archive_checksum_mismatch" for item in tampered["errors"])


def test_run_layout_separates_light_runs_and_heavy_outputs(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="smoke", node_id="gpu03")
    root = env.root
    run_id = created["run_id"]

    run_dir = root / created["run_dir"]
    output_dir = root / created["output_dir"]
    assert run_dir == run_ctx_mod.run_dir_path(root, "smoke", run_id)
    assert output_dir == run_ctx_mod.output_dir_path(root, "smoke", run_id)
    assert run_dir.is_dir() and output_dir.is_dir()
    assert (run_dir / "run_record.json").is_file()
    assert (run_dir / "events.jsonl").is_file()
    assert (output_dir / "swanlab_offline" / "offline_config.json").is_file()

    (output_dir / "predictions.jsonl").write_text('{"id":"a"}\n', encoding="utf-8")
    assert not (run_dir / "predictions.jsonl").exists()
    assert run_ctx_mod.run_dir_size_bytes(run_dir) <= run_ctx_mod.MAX_RUN_DIR_BYTES
    record = json.loads((run_dir / "run_record.json").read_text(encoding="utf-8"))
    assert record["status"] == "created"
    assert record["sync_status"] == "not_synced"
    assert record["prereg_sha256"]


def test_git_dirty_gate_rejects_official_but_allows_smoke_recording(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    # Dirty tracked file after freeze.
    marker = env.root / ".exp-contract.yaml"
    marker.write_text(marker.read_text(encoding="utf-8") + "# local edit\n", encoding="utf-8")

    with pytest.raises(PreconditionError) as exc_info:
        helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="official")
    assert exc_info.value.code == "GIT_TREE_DIRTY"
    assert exc_info.value.exit_code == 2

    created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="smoke")
    record = json.loads(
        (env.root / created["run_dir"] / "run_record.json").read_text(encoding="utf-8")
    )
    assert record["git_dirty"] is True
    assert record["git_untracked_count"] >= 0
    assert record["run_kind"] == "smoke"


def test_resume_checkpoint_recover_and_composite_key(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="smoke")
    run_id = created["run_id"]
    rows_path = run_ctx_mod.default_resume_rows_path(env.root, run_id)

    rows = [{"id": "r1", "v": 1}, {"id": "r2", "v": 2}]
    run_ctx_mod.append_rows(rows_path, rows)
    checkpoint = run_ctx_mod.record_checkpoint(
        env.root, run_id, stage="train", segment_key="shard-000:0-1"
    )
    assert checkpoint["checkpoint"]["line_count"] == 2
    byte_offset = checkpoint["checkpoint"]["byte_offset"]
    assert rows_path.stat().st_size == byte_offset

    # Extra unconfirmed complete row: normal resume fails, --recover truncates it.
    run_ctx_mod.append_rows(rows_path, [{"id": "r3", "v": 3}])
    with pytest.raises(PreconditionError) as exc_info:
        run_ctx_mod.prepare_resume(env.root, run_id, stage="train", segment_key="shard-000:0-1")
    assert exc_info.value.code == "RESUME_TAIL_UNCONFIRMED"
    assert exc_info.value.exit_code == 2

    resumed = run_ctx_mod.prepare_resume(
        env.root, run_id, stage="train", segment_key="shard-000:0-1", recover=True
    )
    assert resumed["recovered"] is True
    assert resumed["recovery_events"] == ["truncated_to_checkpoint_offset"]
    assert resumed["line_count"] == 2
    assert rows_path.stat().st_size == byte_offset

    # Partial tail row is also rejected in normal mode and truncated in recover mode.
    with rows_path.open("a", encoding="utf-8", newline="") as stream:
        stream.write('{"id":"partial"')
    with pytest.raises(PreconditionError) as tail_exc:
        run_ctx_mod.prepare_resume(env.root, run_id, stage="train", segment_key="shard-000:0-1")
    assert tail_exc.value.code == "RESUME_TAIL_UNCONFIRMED"
    recovered_again = run_ctx_mod.prepare_resume(
        env.root, run_id, stage="train", segment_key="shard-000:0-1", recover=True
    )
    assert recovered_again["recovered"] is True
    assert rows_path.stat().st_size == byte_offset

    # Composite key mismatch is rejected even when files are intact.
    checkpoint_file = env.root / checkpoint["checkpoint_path"]
    payload = json.loads(checkpoint_file.read_text(encoding="utf-8"))
    payload["spec_sha256"] = "f" * 64
    checkpoint_file.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(PreconditionError) as mismatch_exc:
        run_ctx_mod.prepare_resume(env.root, run_id, stage="train", segment_key="shard-000:0-1")
    assert mismatch_exc.value.code == "RESUME_STATE_MISMATCH"

    # Duplicate identity rows are rejected before writing a checkpoint.
    dup_rows = rows_path.with_name("dup.rows.jsonl")
    run_ctx_mod.append_rows(dup_rows, [{"id": "dup", "v": 1}, {"id": "dup", "v": 2}])
    with pytest.raises(ValidationError) as dup_exc:
        run_ctx_mod.record_checkpoint(
            env.root,
            run_id,
            stage="train",
            segment_key="dup-seg",
            rows_file=dup_rows,
        )
    assert dup_exc.value.exit_code == 1


def test_resume_rejects_git_commit_mismatch(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="smoke")
    run_id = created["run_id"]
    rows_path = run_ctx_mod.default_resume_rows_path(env.root, run_id)
    run_ctx_mod.append_rows(rows_path, [{"id": "r1"}])
    run_ctx_mod.record_checkpoint(env.root, run_id, stage="train", segment_key="seg")

    # A new commit invalidates the run's recorded git_commit for resume.
    (env.root / "README.md").write_text("new commit\n", encoding="utf-8")
    helpers.git_commit(env.root, "advance")
    with pytest.raises(PreconditionError) as exc_info:
        run_ctx_mod.prepare_resume(env.root, run_id, stage="train", segment_key="seg")
    assert exc_info.value.code == "RESUME_GIT_MISMATCH"
    assert exc_info.value.exit_code == 2


def test_void_marker_is_immutable_and_blocks_resume(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="smoke")
    run_id = created["run_id"]

    result = run_ctx_mod.void_run(env.root, run_id, reason="invalid result", actor_alias="x-dc")
    assert result["void_marker"].startswith("RUN.voided-")
    assert result["void_marker"].endswith(".json")
    marker_path = env.root / result["marker_path"]
    assert marker_path.is_file()
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["run_id"] == run_id
    assert marker["reason"] == "invalid result"

    state = run_ctx_mod.load_run_state(env.root, run_id)
    assert state["projection"]["status"] == "voided"
    assert state["void_marker"]["name"] == result["void_marker"]
    event_types = [event.get("event_type") for event in state["events"] if event.get("run_id") == run_id]
    assert "run_voided" in event_types

    with pytest.raises(PreconditionError) as exc_info:
        run_ctx_mod.void_run(env.root, run_id, reason="again")
    assert exc_info.value.code == "ALREADY_VOIDED"
    assert exc_info.value.exit_code == 2

    with pytest.raises(PreconditionError) as resume_exc:
        run_ctx_mod.prepare_resume(env.root, run_id)
    assert resume_exc.value.code == "RUN_VOIDED"


def test_lifecycle_hooks_emit_payloads_and_isolate_callback_errors(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    seen: list[tuple[str, dict]] = []
    run_ctx_mod.clear_hooks()
    try:
        def on_enter(payload):
            seen.append(("on_enter", payload))

        def on_stage(payload):
            seen.append(("on_stage", payload))
            raise RuntimeError("hook bug")

        def on_exit(payload):
            seen.append(("on_exit", payload))

        def on_void(payload):
            seen.append(("on_void", payload))

        run_ctx_mod.register_hook("on_enter", on_enter)
        run_ctx_mod.register_hook("on_stage", on_stage)
        run_ctx_mod.register_hook("on_exit", on_exit)
        run_ctx_mod.register_hook("on_void", on_void)
        assert run_ctx_mod.list_hooks() == {"on_enter": 1, "on_stage": 1, "on_exit": 1, "on_void": 1}

        created = run_ctx_mod.create_run(
            env.root, frozen_path, kind="smoke", node_id="gpu03", tags=["baseline"]
        )
        run_id = created["run_id"]
        assert created["hook_errors"] == []

        rows_path = run_ctx_mod.default_resume_rows_path(env.root, run_id)
        run_ctx_mod.append_rows(rows_path, [{"id": "a"}])
        checkpoint = run_ctx_mod.record_checkpoint(
            env.root, run_id, stage="train", segment_key="seg"
        )
        assert any("hook bug" in item for item in checkpoint["hook_errors"])

        finished = run_ctx_mod.finish_run(env.root, run_id, status="succeeded")
        assert finished["hook_errors"] == []

        voided = run_ctx_mod.void_run(env.root, run_id, reason="stop")
        assert voided["hook_errors"] == []

        events = [name for name, _ in seen]
        assert events == ["on_enter", "on_stage", "on_exit", "on_void"]
        assert seen[0][1]["run_id"] == run_id
        assert seen[1][1]["stage"] == "train"
        assert seen[2][1]["status"] == "succeeded"
        assert seen[3][1]["void_marker"].startswith("RUN.voided-")
    finally:
        run_ctx_mod.clear_hooks()
    assert run_ctx_mod.list_hooks() == {"on_enter": 0, "on_stage": 0, "on_exit": 0, "on_void": 0}


def test_zero_dependency_core_imports_without_third_party_modules(tmp_path, helpers):
    root = tmp_path / "exp"
    root.mkdir()
    (root / ".exp-contract.yaml").write_text(
        "schema_version: 1\nproject: paper-x\n", encoding="utf-8"
    )
    code = (
        "import sys\n"
        "BLOCK = {'yaml', 'keyring', 'swanlab', 'numpy', 'pandas'}\n"
        "class Block:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name.split('.')[0] in BLOCK:\n"
        "            raise ImportError('blocked ' + name)\n"
        "        return None\n"
        "sys.meta_path.insert(0, Block())\n"
        "from pathlib import Path\n"
        "from exp_contract import run_ctx, guards, run_id, canonical, prereg\n"
        "cfg = run_ctx.load_contract_config(Path(sys.argv[1]))\n"
        "assert cfg['schema_version'] == 1\n"
        "assert cfg['project'] == 'paper-x'\n"
        "assert guards.canonical_json_sha256({'b': 1, 'a': 2}) == guards.canonical_json_sha256({'a': 2, 'b': 1})\n"
        "assert run_id.resolve_node_id('gpu03') == 'gpu03'\n"
        "print('zero-dep-ok')\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(helpers.LIB_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-c", code, str(root)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        check=False,
        timeout=20,
    )
    assert proc.returncode == 0, proc.stderr
    assert "zero-dep-ok" in proc.stdout
