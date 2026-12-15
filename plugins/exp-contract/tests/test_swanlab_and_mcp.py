"""Tests for SwanLab offline/approval sync, read-only MCP server, and hook pattern parity."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from exp_contract import canonical as canonical_mod
from exp_contract import env_profile as env_mod
from exp_contract import guards as guards_mod
from exp_contract import run_ctx as run_ctx_mod
from exp_contract import run_id as run_id_mod
from exp_contract import swanlab_gate as sync_mod
from exp_contract.guards import PreconditionError, ValidationError


def _secret_file(tmp_path: Path, value: str) -> Path:
    path = tmp_path / "secrets.env"
    key_name = "SWAN" + "LAB_API_KEY"
    path.write_text(f"{key_name}={value}\n", encoding="utf-8")
    return path


def test_offline_mode_is_default_and_writes_local_dir(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="smoke")
    run_id = created["run_id"]
    assert sync_mod.default_mode() == "offline"
    offline_dir = env.root / created["output_dir"] / sync_mod.OFFLINE_DIRNAME
    config_path = offline_dir / "offline_config.json"
    assert config_path.is_file()
    config = json.loads(config_path.read_text(encoding="utf-8"))
    assert config["mode"] == "offline"
    assert config["api_key_required"] is False
    state = run_ctx_mod.load_run_state(env.root, run_id)
    assert state["projection"]["sync_status"] == "not_synced"
    # Idempotent preparation preserves the existing metadata file.
    before = config_path.read_text(encoding="utf-8")
    sync_mod.prepare_offline_dir(env.root / created["output_dir"])
    assert config_path.read_text(encoding="utf-8") == before


def test_sync_prepare_approve_execute_end_to_end(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path, artifact_rows=2)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="official")
    run_id = completed.run_id
    sentinel_dir = env.root / "canonical"
    sentinel_dir.mkdir()
    canonical_sentinel = sentinel_dir / "CANONICAL.json"
    canonical_sentinel.write_text('{"sentinel":true}\n', encoding="utf-8")
    sentinel_bytes = canonical_sentinel.read_bytes()

    prepared = sync_mod.prepare_sync(env.root)
    plan_id = prepared["plan_id"]
    assert sync_mod.PLAN_ID_RE.fullmatch(plan_id)
    assert prepared["eligible_count"] == 1 and prepared["ineligible_count"] == 0
    plan = prepared["plan"]
    assert plan["runs"][0]["run_id"] == run_id
    assert plan["runs"][0]["eligible"] is True
    assert plan["runs"][0]["reasons"] == []
    assert plan["plan_sha256"] == prepared["plan_sha256"]
    assert (env.root / prepared["plan_path"]).is_file()
    assert (env.root / "sync" / "sync_plan.json").is_file()
    assert sync_mod.pending_plan_count(env.root) == 1
    assert run_ctx_mod.load_run_state(env.root, run_id)["projection"]["sync_status"] == "prepared"

    missing_secret_provider = env_mod.SecretProvider(
        use_keyring=False,
        environ={"EXP_CONTRACT_SECRETS_FILE": str(tmp_path / "absent-secrets.env")},
    )
    with pytest.raises(PreconditionError) as no_approval:
        sync_mod.execute_sync(
            env.root, plan_id, secret_provider=missing_secret_provider
        )
    assert no_approval.value.code == "APPROVAL_MISSING"
    assert no_approval.value.exit_code == 2

    approved = sync_mod.approve_sync(env.root, plan_id, approver_alias="x-dc")
    assert approved["approval"]["plan_id"] == plan_id
    assert approved["approval"]["plan_sha256"] == plan["plan_sha256"]
    assert approved["approval_sha256"] == approved["approval"]["approval_sha256"]
    assert (env.root / approved["approval_path"]).is_file()
    assert sync_mod.pending_plan_count(env.root) == 0
    assert run_ctx_mod.load_run_state(env.root, run_id)["projection"]["sync_status"] == "approved"
    with pytest.raises(PreconditionError) as duplicate:
        sync_mod.approve_sync(env.root, plan_id, approver_alias="x-dc")
    assert duplicate.value.code == "ALREADY_APPROVED"
    assert duplicate.value.exit_code == 2

    with pytest.raises(PreconditionError) as no_secret:
        sync_mod.execute_sync(
            env.root, plan_id, secret_provider=missing_secret_provider
        )
    assert no_secret.value.code == "SECRET_UNAVAILABLE"
    assert no_secret.value.exit_code == 2

    secret_value = "runtime-sync-secret-123456"
    secrets_file = _secret_file(tmp_path, secret_value)
    provider = env_mod.SecretProvider(
        use_keyring=False, environ={"EXP_CONTRACT_SECRETS_FILE": str(secrets_file)}
    )
    calls: list[tuple[list[str], dict[str, str], Path]] = []

    def runner(command, child_env, cwd, timeout):
        calls.append((list(command), dict(child_env), Path(cwd)))
        return 0, "sync ok https://example.invalid/run/1?token=abc#frag\n", ""

    executed = sync_mod.execute_sync(
        env.root, plan_id, runner=runner, secret_provider=provider
    )
    assert executed["ok"] is True
    assert executed["exit_code"] == 0
    assert executed["synced_count"] == 1
    assert len(calls) == 1
    command, child_env, cwd = calls[0]
    assert secret_value not in " ".join(command)
    assert child_env["SWANLAB_API_KEY"] == secret_value
    assert cwd == env.root
    receipt = executed["receipts"][0]
    assert receipt["status"] == "synced"
    assert receipt["remote_url"] == "https://example.invalid/run/1"
    assert receipt["plan_id"] == plan_id
    assert receipt["approval_sha256"] == approved["approval_sha256"]
    receipts_file = env.root / "sync" / "receipts.jsonl"
    mirror_file = env.root / "sync" / "sync_receipts.jsonl"
    assert receipts_file.is_file() and mirror_file.is_file()
    receipt_lines = [line for line in receipts_file.read_text(encoding="utf-8").splitlines() if line]
    assert json.loads(receipt_lines[0])["receipt_id"] == receipt["receipt_id"]
    assert mirror_file.read_text(encoding="utf-8") == receipts_file.read_text(encoding="utf-8")
    projection = run_ctx_mod.load_run_state(env.root, run_id)["projection"]
    assert projection["sync_status"] == "synced"
    assert projection["sync_receipt_id"] == receipt["receipt_id"]
    assert canonical_sentinel.read_bytes() == sentinel_bytes

    with pytest.raises(PreconditionError) as already:
        sync_mod.execute_sync(
            env.root, plan_id, runner=runner, secret_provider=provider
        )
    assert already.value.code == "ALREADY_EXECUTED"
    assert already.value.exit_code == 2


def test_sync_include_ineligible_tamper_and_expiry(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="smoke")
    run_id = created["run_id"]

    default_plan = sync_mod.prepare_sync(env.root)
    assert default_plan["plan"]["runs"] == []
    assert default_plan["eligible_count"] == 0

    plan_result = sync_mod.prepare_sync(env.root, include_ineligible=True)
    plan = plan_result["plan"]
    assert len(plan["runs"]) == 1
    assert plan["runs"][0]["run_id"] == run_id
    assert plan["runs"][0]["eligible"] is False
    assert "run_kind:smoke" in plan["runs"][0]["reasons"]
    plan_id = plan_result["plan_id"]

    sync_mod.approve_sync(env.root, plan_id, approver_alias="x-dc")
    runner_called = {"count": 0}

    def runner(command, child_env, cwd, timeout):
        runner_called["count"] += 1
        return 0, "", ""

    missing_provider = env_mod.SecretProvider(
        use_keyring=False,
        environ={"EXP_CONTRACT_SECRETS_FILE": str(tmp_path / "absent.env")},
    )
    executed = sync_mod.execute_sync(
        env.root, plan_id, runner=runner, secret_provider=missing_provider
    )
    assert runner_called["count"] == 0
    assert executed["ok"] is False
    assert executed["exit_code"] == 1
    assert executed["failed_count"] == 1
    receipt = executed["receipts"][0]
    assert receipt["status"] == "failed_policy"
    assert "ineligible" in receipt["error_redacted"]

    # Tampering with the plan file breaks plan_sha256 verification.
    plan_path = env.root / plan_result["plan_path"]
    tampered = json.loads(plan_path.read_text(encoding="utf-8"))
    tampered["project"] = "changed-project"
    plan_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValidationError) as tamper_exc:
        sync_mod.execute_sync(env.root, plan_id, runner=runner, secret_provider=missing_provider)
    assert tamper_exc.value.code == "PLAN_HASH_MISMATCH"
    assert tamper_exc.value.exit_code == 1

    # Approval and plan expiry are checked with the injected clock.
    base_moment = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
    fresh = sync_mod.prepare_sync(
        env.root, include_ineligible=True, expires_hours=1, now=base_moment
    )
    fresh_id = fresh["plan_id"]
    with pytest.raises(ValidationError) as expired_approve:
        sync_mod.approve_sync(
            env.root,
            fresh_id,
            approver_alias="x-dc",
            now=base_moment + timedelta(hours=2),
        )
    assert expired_approve.value.code == "PLAN_EXPIRED"
    assert expired_approve.value.exit_code == 1
    sync_mod.approve_sync(
        env.root, fresh_id, approver_alias="x-dc", now=base_moment + timedelta(minutes=5)
    )
    with pytest.raises(ValidationError) as expired_execute:
        sync_mod.execute_sync(
            env.root,
            fresh_id,
            now=base_moment + timedelta(hours=2),
            runner=runner,
            secret_provider=missing_provider,
        )
    assert expired_execute.value.code == "APPROVAL_EXPIRED"
    assert expired_execute.value.exit_code == 1


def test_sync_execute_failed_network_receipt_and_retry(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path, artifact_rows=2)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="official")
    run_id = completed.run_id
    secret_value = "sk-" + "R" * 24
    provider = env_mod.SecretProvider(
        use_keyring=False,
        environ={"EXP_CONTRACT_SECRETS_FILE": str(_secret_file(tmp_path, secret_value))},
    )
    plan_result = sync_mod.prepare_sync(env.root)
    plan_id = plan_result["plan_id"]
    sync_mod.approve_sync(env.root, plan_id, approver_alias="x-dc")

    def failing_runner(command, child_env, cwd, timeout):
        return 1, "", "connection refused while uploading " + secret_value

    failed = sync_mod.execute_sync(
        env.root, plan_id, runner=failing_runner, secret_provider=provider
    )
    assert failed["ok"] is False
    assert failed["exit_code"] == 1
    assert failed["failed_count"] == 1
    failed_receipt = failed["receipts"][0]
    assert failed_receipt["status"] == "failed_network"
    assert secret_value not in (failed_receipt["error_redacted"] or "")
    assert "[REDACTED" in (failed_receipt["error_redacted"] or "")
    projection = run_ctx_mod.load_run_state(env.root, run_id)["projection"]
    assert projection["sync_status"] == "failed_network"

    def policy_runner(command, child_env, cwd, timeout):
        return 1, "", "401 unauthorized: policy rejected token"

    policy_failed = sync_mod.execute_sync(
        env.root, plan_id, runner=policy_runner, secret_provider=provider
    )
    assert policy_failed["receipts"][0]["status"] == "failed_policy"

    def success_runner(command, child_env, cwd, timeout):
        return 0, "https://example.invalid/synced/run", ""

    retried = sync_mod.execute_sync(
        env.root, plan_id, runner=success_runner, secret_provider=provider
    )
    assert retried["ok"] is True
    assert retried["exit_code"] == 0
    assert retried["synced_count"] == 1
    receipts_file = env.root / "sync" / "receipts.jsonl"
    lines = [line for line in receipts_file.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 3
    assert run_ctx_mod.load_run_state(env.root, run_id)["projection"]["sync_status"] == "synced"


def _build_mcp_fixture(tmp_path: Path, helpers) -> SimpleNamespace:
    root = tmp_path / "exp"
    root.mkdir()
    (root / ".exp-contract.yaml").write_text(
        "schema_version: 1\nproject: paper-x\n", encoding="utf-8"
    )
    prereg = {"schema_version": 1, "exp_slug": "sft", "prereg_version": "v1"}
    prereg_path = root / "prereg" / "sft" / "v1" / "prereg.json"
    helpers.write_json(prereg_path, prereg, indent=None)
    prereg_sha = guards_mod.canonical_json_sha256(prereg)
    frozen = {
        "schema_version": 1,
        "level": "smoke",
        "prereg_version": "v1",
        "prereg_path": "prereg/sft/v1/prereg.json",
        "prereg_sha256": prereg_sha,
        "canonicalization": "json-sort-keys-compact-utf8",
        "frozen_at_utc": "2026-12-15T09:00:00Z",
        "frozen_by": "x-dc",
        "git_commit": "a" * 40,
        "git_dirty": False,
        "git_untracked_count": 0,
        "anchor_tag": None,
        "anchor_commit": None,
        "prereg_blob_sha256": prereg_sha,
        "tag_signature_verified": False,
    }
    helpers.write_json(prereg_path.parent / "prereg.frozen.json", frozen, indent=None)

    run_id = run_id_mod.build_run_id(
        "gpu03",
        "sft",
        moment=datetime(2026, 12, 15, 9, 30, 12, tzinfo=timezone.utc),
        random_hex="a" * 32,
        generated_slug=False,
    )
    run_rel = f"runs/official/{run_id}"
    output_rel = f"outputs/official/{run_id}"
    run_dir = root / run_rel
    run_dir.mkdir(parents=True)
    helpers.write_json(
        run_dir / "run_record.json",
        {
            "schema_version": 1,
            "run_id": run_id,
            "node_id": "gpu03",
            "exp_slug": "sft",
            "project": "paper-x",
            "run_kind": "official",
            "tags": ["baseline"],
            "seed": 42,
            "prereg_version": "v1",
            "prereg_path": "prereg/sft/v1/prereg.json",
            "frozen_path": "prereg/sft/v1/prereg.frozen.json",
            "prereg_sha256": prereg_sha,
            "git_commit": "a" * 40,
            "git_dirty": False,
            "git_untracked_count": 0,
            "env_profile_sha256": "b" * 64,
            "evaluation_sha256": "c" * 64,
            "status": "succeeded",
            "sync_status": "not_synced",
            "run_dir": run_rel,
            "output_dir": output_rel,
            "expected_artifacts": [{"path": "predictions.jsonl", "rows": 2}],
            "row_identity": {"column": "id"},
        },
        indent=None,
    )

    t1 = datetime(2026, 12, 15, 9, 30, 12, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 15, 9, 31, 12, tzinfo=timezone.utc)
    common = {
        "run_id": run_id,
        "exp_slug": "sft",
        "project": "paper-x",
        "run_kind": "official",
        "git_dirty": False,
        "git_untracked_count": 0,
        "tags": ["baseline"],
        "prereg_version": "v1",
        "prereg_sha256": prereg_sha,
        "evaluation_sha256": "c" * 64,
        "sync_status": "not_synced",
    }
    created_event = run_ctx_mod.new_event(
        "run_created", node_id="gpu03", moment=t1, status="created", **common
    )
    finished_event = run_ctx_mod.new_event(
        "run_finished",
        node_id="gpu03",
        moment=t2,
        status="succeeded",
        metrics_summary={"accuracy": 0.5},
        artifacts=[{"path": "predictions.jsonl", "rows": 2, "sha256": "d" * 64}],
        row_counts={"expected": 2, "actual": 2},
        **common,
    )
    run_ctx_mod.append_index_event(root, created_event, node_id="gpu03")
    run_ctx_mod.append_index_event(root, finished_event, node_id="gpu03")

    snapshot = {
        "schema_version": 1,
        "version": "v1-submission",
        "stage": "submission",
        "parent_version": None,
        "supersedes": [],
        "created_at_utc": "2026-12-15T10:00:00Z",
        "paper_anchor": None,
        "bindings": [
            {
                "claim_id": "C1",
                "run_id": run_id,
                "metric": "accuracy",
                "value": 0.5,
                "n": 2,
            }
        ],
        "entries": [
            {
                "run_id": run_id,
                "exp_slug": "sft",
                "status": "active",
                "prereg_version": "v1",
                "prereg_sha256": prereg_sha,
                "env_profile_sha256": "b" * 64,
                "evaluation_sha256": "c" * 64,
                "guard_report_sha256": None,
                "retraction": None,
            }
        ],
    }
    snapshot_bytes = guards_mod.canonical_json_bytes(snapshot)
    snapshot_sha = guards_mod.sha256_bytes(snapshot_bytes)
    snapshots_dir = root / "canonical" / "snapshots"
    snapshots_dir.mkdir(parents=True)
    (snapshots_dir / "v1-submission.json").write_bytes(snapshot_bytes)
    helpers.write_json(
        root / "canonical" / "CANONICAL.json",
        {
            "schema_version": 1,
            "current_version": "v1-submission",
            "snapshot_path": "snapshots/v1-submission.json",
            "snapshot_sha256": snapshot_sha,
            "previous_version": None,
            "event_seq": 1,
            "updated_at_utc": "2026-12-15T10:00:00Z",
            "approved_by_alias": "x-dc",
        },
        indent=None,
    )

    pending_plan_id = "syncplan-20261215T100000Z-1a2b3c4d"
    approved_plan_id = "syncplan-20261215T110000Z-2b3c4d5e6"
    plans_dir = root / "sync" / "plans"
    approvals_dir = root / "sync" / "approvals"
    plans_dir.mkdir(parents=True)
    approvals_dir.mkdir(parents=True)
    for plan_id, expires in (
        (pending_plan_id, "2026-12-16T10:00:00Z"),
        (approved_plan_id, "2026-12-16T11:00:00Z"),
    ):
        helpers.write_json(
            plans_dir / f"{plan_id}.json",
            {
                "schema_version": 1,
                "plan_id": plan_id,
                "created_at_utc": "2026-12-15T10:00:00Z",
                "expires_at_utc": expires,
                "project": "paper-x",
                "runs": [
                    {
                        "run_id": run_id,
                        "eligible": True,
                        "reasons": [],
                    }
                ],
                "plan_sha256": "e" * 64,
            },
            indent=None,
        )
    helpers.write_json(
        approvals_dir / f"{approved_plan_id}.json",
        {
            "schema_version": 1,
            "plan_id": approved_plan_id,
            "plan_sha256": "e" * 64,
            "approver_alias": "x-dc",
        },
        indent=None,
    )
    return SimpleNamespace(
        root=root,
        run_id=run_id,
        pending_plan_id=pending_plan_id,
        approved_plan_id=approved_plan_id,
    )


def test_mcp_config_declaration_is_stdio_and_secret_free(helpers):
    plugin_root = helpers.PLUGIN_ROOT
    text = (plugin_root / "mcp_config.json").read_text(encoding="utf-8")
    config = json.loads(text)
    assert list(config.keys()) == ["mcpServers"]
    servers = config["mcpServers"]
    assert list(servers.keys()) == ["exp-contract-ledger"]
    server = servers["exp-contract-ledger"]
    assert set(server.keys()) == {"command", "args", "env"}
    assert server["command"] == "uv"
    assert server["args"][0:2] == ["run", "--project"]
    assert "${CLAUDE_PLUGIN_ROOT}" in server["args"]
    assert server["args"][-2:] == ["-m", "exp_contract.mcp_server"]
    assert server["env"] == {"EXP_CONTRACT_ROOT": "${EXP_CONTRACT_ROOT}"}
    lowered = text.lower()
    assert "sse" not in lowered
    assert "serverurl" not in lowered
    assert "headers" not in lowered
    assert guards_mod.find_secret_findings(text, path="mcp_config.json") == []


def test_mcp_stdio_jsonrpc_read_only_tools(helpers, tmp_path):
    fixture = _build_mcp_fixture(tmp_path, helpers)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(helpers.LIB_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    env["EXP_CONTRACT_ROOT"] = str(fixture.root)
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "ledger_list_runs", "arguments": {"limit": 10}},
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "ledger_get_run", "arguments": {"run_id": fixture.run_id}},
        },
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "ledger_get_canonical", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "ledger_list_sync_pending", "arguments": {}},
        },
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "ledger_get_run", "arguments": {"run_id": "not-a-run"}},
        },
        {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "ledger_write_something", "arguments": {}},
        },
        {"jsonrpc": "2.0", "id": 9, "method": "ping"},
    ]
    input_text = "\n".join(json.dumps(item) for item in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "exp_contract.mcp_server"],
        input=input_text,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(helpers.PLUGIN_ROOT),
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    by_id = {item["id"]: item for item in responses}
    assert all(item.get("jsonrpc") == "2.0" for item in responses)
    assert len(responses) == 9

    init = by_id[1]["result"]
    assert init["serverInfo"]["name"] == "exp-contract-ledger"
    assert "tools" in init["capabilities"]
    assert isinstance(init["protocolVersion"], str)

    tools = by_id[2]["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert names == {
        "ledger_list_runs",
        "ledger_get_run",
        "ledger_get_canonical",
        "ledger_list_sync_pending",
    }
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["description"]
        assert tool["inputSchema"]["type"] == "object"
        assert "write" not in tool["name"]

    def payload(response_id: int) -> dict:
        result = by_id[response_id]["result"]
        assert result["isError"] is False
        return json.loads(result["content"][0]["text"])

    listed = payload(3)
    assert listed["ok"] is True
    assert listed["data"]["total_estimated"] == 1
    assert listed["data"]["items"][0]["run_id"] == fixture.run_id
    assert listed["data"]["items"][0]["status"] == "succeeded"
    assert listed["data"]["items"][0]["metrics_summary"] == {"accuracy": 0.5}

    run_data = payload(4)["data"]
    assert run_data["run_record"]["run_id"] == fixture.run_id
    assert run_data["projection"]["status"] == "succeeded"
    assert run_data["artifacts"][0]["path"] == "predictions.jsonl"
    assert run_data["row_counts"] == {"expected": 2, "actual": 2}
    assert run_data["evaluation_sha256"] == "c" * 64
    assert run_data["void_marker"] is None

    canonical_data = payload(5)["data"]
    assert canonical_data["version"] == "v1-submission"
    assert canonical_data["verified"] is True
    assert canonical_data["snapshot"]["entries"][0]["run_id"] == fixture.run_id
    assert canonical_data["pointer"]["current_version"] == "v1-submission"

    pending_data = payload(6)["data"]
    assert pending_data["pending_approval_count"] == 1
    assert pending_data["total"] == 2
    statuses = {item["plan_id"]: item["status"] for item in pending_data["items"]}
    assert statuses[fixture.pending_plan_id] == "pending_approval"
    assert statuses[fixture.approved_plan_id] == "approved"

    bad_run_result = by_id[7]["result"]
    assert bad_run_result["isError"] is True
    bad_run_payload = json.loads(bad_run_result["content"][0]["text"])
    assert bad_run_payload["ok"] is False
    assert bad_run_payload["error"]["code"] == "INVALID_RUN_ID"

    unknown_tool_result = by_id[8]["result"]
    assert unknown_tool_result["isError"] is True
    unknown_payload = json.loads(unknown_tool_result["content"][0]["text"])
    assert unknown_payload["error"]["code"] == "TOOL_NOT_FOUND"

    assert by_id[9]["result"] == {}


def test_mcp_exp_root_missing_and_self_check(helpers, tmp_path):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(helpers.LIB_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    env["EXP_CONTRACT_ROOT"] = str(tmp_path / "missing-root")
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "ledger_list_runs", "arguments": {}},
        },
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "exp_contract.mcp_server"],
        input="\n".join(json.dumps(item) for item in requests) + "\n",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(helpers.PLUGIN_ROOT),
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    responses = {json.loads(line)["id"]: json.loads(line) for line in proc.stdout.splitlines() if line.strip()}
    assert responses[1]["result"]["serverInfo"]["name"] == "exp-contract-ledger"
    result = responses[2]["result"]
    assert result["isError"] is True
    payload = json.loads(result["content"][0]["text"])
    assert payload["ok"] is False
    assert payload["error"]["code"] == "EXP_ROOT_NOT_FOUND"

    self_check = subprocess.run(
        [sys.executable, "-m", "exp_contract.mcp_server", "--self-check"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
        cwd=str(helpers.PLUGIN_ROOT),
        timeout=30,
        check=False,
    )
    assert self_check.returncode == 0, self_check.stderr
    info = json.loads(self_check.stdout)
    assert info["ok"] is True
    assert info["read_only"] is True
    assert info["write_tools"] == 0
    assert info["server"] == "exp-contract-ledger"
    assert set(info["tools"]) == {
        "ledger_list_runs",
        "ledger_get_run",
        "ledger_get_canonical",
        "ledger_list_sync_pending",
    }
    assert info["all_tools_read_only"] is True


def _extract_secret_patterns(text: str) -> list[str]:
    match = re.search(
        r"(?:export\s+)?const\s+SECRET_PATTERNS\s*=\s*\[(.*?)\];",
        text,
        flags=re.S,
    )
    assert match is not None, "SECRET_PATTERNS declaration not found"
    body = match.group(1)
    patterns: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.strip().rstrip(",").strip()
        if not line:
            continue
        assert line.startswith("/") and "/" in line[1:], f"unexpected pattern line: {line}"
        patterns.append(line)
    return patterns


def _extract_assignment_pattern(text: str) -> str:
    match = re.search(
        r"(?:export\s+)?const\s+ASSIGNMENT_SECRET_PATTERN\s*=\s*/(.+?)/[a-z]*;",
        text,
        flags=re.S,
    )
    assert match is not None, "ASSIGNMENT_SECRET_PATTERN declaration not found"
    return re.sub(r"\s+", "", match.group(1))


def test_plugin_policy_secret_patterns_match_diagram_drawing(helpers):
    plugin_policy = (helpers.PLUGIN_ROOT / "hooks" / "core" / "policy.mjs").read_text(
        encoding="utf-8"
    )
    repo_root = helpers.PLUGIN_ROOT.parents[1]
    diagram_policy_path = (
        repo_root / "plugins" / "diagram-drawing" / "hooks" / "core" / "policy.mjs"
    )
    diagram_policy = diagram_policy_path.read_text(encoding="utf-8")

    plugin_patterns = _extract_secret_patterns(plugin_policy)
    diagram_patterns = _extract_secret_patterns(diagram_policy)
    assert len(plugin_patterns) == 7
    assert set(plugin_patterns) == set(diagram_patterns)
    assert _extract_assignment_pattern(plugin_policy) == _extract_assignment_pattern(
        diagram_policy
    )
    assert "export const SECRET_PATTERNS" in plugin_policy
    assert "export const ASSIGNMENT_SECRET_PATTERN" in plugin_policy
