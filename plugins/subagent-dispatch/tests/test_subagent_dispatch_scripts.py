"""Fault-injection and regression tests for subagent-dispatch PowerShell scripts."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PLUGIN_ROOT / "skills" / "subagent-dispatch" / "scripts"
PWSH = shutil.which("pwsh")

pytestmark = pytest.mark.skipif(PWSH is None, reason="pwsh 7.6+ is required")


def _run_pwsh(script_text: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [PWSH, "-NoProfile", "-NonInteractive", "-Command", script_text],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _check_status(scratch_dir: Path, name: str) -> dict:
    script = SCRIPTS_DIR / "check-grok-status.ps1"
    res = _run_pwsh(f'& "{script}" -Dir "{scratch_dir}" -Names "{name}" -Json')
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    return data[0] if isinstance(data, list) else data


def test_max_turns_reached_without_result_event(tmp_path: Path) -> None:
    jsonl = tmp_path / "case-max.jsonl"
    debug = tmp_path / "case-max.debug.log"
    debug.write_text("2026-12-15 INFO cancellationCategory=max_turns_reached\n", encoding="utf-8")

    tee = SCRIPTS_DIR / "grok-tee.ps1"
    init_line = json.dumps({"type": "system", "subtype": "init", "session_id": "s-1", "model": "m-1"})
    res = _run_pwsh(f"'{init_line}' | & \"{tee}\" -JsonlPath \"{jsonl}\" -DebugPath \"{debug}\"")
    assert res.returncode == 0, res.stderr

    status = json.loads((tmp_path / "case-max.jsonl.status.json").read_text(encoding="utf-8"))
    assert status["max_turns_reached"] is True
    assert status["aborted_without_result"] is False
    assert isinstance(status["wall_duration_ms"], int)

    row = _check_status(tmp_path, "case-max")
    assert row["State"] == "MAX_TURNS_REACHED"


def test_prompt_ack_timeout_detected_from_debug_log(tmp_path: Path) -> None:
    jsonl = tmp_path / "case-ack.jsonl"
    debug = tmp_path / "case-ack.debug.log"
    debug.write_text(
        "Error: prompt_ack_timeout: the agent did not acknowledge the prompt within 120s\n",
        encoding="utf-8",
    )

    tee = SCRIPTS_DIR / "grok-tee.ps1"
    res = _run_pwsh(f"'' | & \"{tee}\" -JsonlPath \"{jsonl}\" -DebugPath \"{debug}\"")
    assert res.returncode == 0, res.stderr

    row = _check_status(tmp_path, "case-ack")
    assert row["State"] == "PROMPT_ACK_TIMEOUT"


def test_preinit_status_prevents_missing_race(tmp_path: Path) -> None:
    status_file = tmp_path / "case-start.jsonl.status.json"
    status_file.write_text(
        json.dumps({"schema_version": 2, "exited": False, "has_result": False}),
        encoding="utf-8",
    )
    row = _check_status(tmp_path, "case-start")
    assert row["State"] == "STARTING"


def test_dead_pid_prevents_false_running(tmp_path: Path) -> None:
    jsonl = tmp_path / "case-dead.jsonl"
    jsonl.write_text('{"type":"system","subtype":"init","session_id":"s-dead"}\n', encoding="utf-8")
    status_file = tmp_path / "case-dead.jsonl.status.json"
    status_file.write_text(
        json.dumps({
            "schema_version": 2,
            "pid": 99999999,
            "exited": False,
            "has_result": False,
        }),
        encoding="utf-8",
    )
    row = _check_status(tmp_path, "case-dead")
    assert row["State"] == "ABORTED_NO_RESULT"


def test_sensitive_query_and_bearer_masked_in_last_error(tmp_path: Path) -> None:
    jsonl = tmp_path / "case-mask.jsonl"
    tee = SCRIPTS_DIR / "grok-tee.ps1"
    err_line = "permission required: https://mcp.local/sse?api_key=secret123 Bearer tok_abc999"
    res = _run_pwsh(f"'{err_line}' | & \"{tee}\" -JsonlPath \"{jsonl}\"")
    assert res.returncode == 0, res.stderr

    status = json.loads((tmp_path / "case-mask.jsonl.status.json").read_text(encoding="utf-8"))
    assert "secret123" not in status["last_error"]
    assert "tok_abc999" not in status["last_error"]
    assert "***" in status["last_error"]


def test_invoke_grok_dry_run_exits_zero(tmp_path: Path) -> None:
    prompt = tmp_path / "p.md"
    prompt.write_text("# Test prompt\n", encoding="utf-8")
    invoke = SCRIPTS_DIR / "invoke-grok.ps1"
    res = _run_pwsh(
        f'& "{invoke}" -Mode A1 -Dir "{tmp_path}" -Slug "dry-test" -NoSkill '
        f'-m "test-model" --prompt-file "{prompt}" -DryRun'
    )
    assert res.returncode == 0, res.stderr
    assert "[invoke-grok] DRY-RUN" in res.stdout


def test_utc_timestamp_idle_sec_no_timezone_shift(tmp_path: Path) -> None:
    jsonl = tmp_path / "case-tz.jsonl"
    tee = SCRIPTS_DIR / "grok-tee.ps1"
    init_line = json.dumps({"type": "system", "subtype": "init", "session_id": "s-tz", "model": "m-tz"})
    res = _run_pwsh(f"'{init_line}' | & \"{tee}\" -JsonlPath \"{jsonl}\"")
    assert res.returncode == 0, res.stderr

    row = _check_status(tmp_path, "case-tz")
    assert row["State"] == "RUNNING"
    assert 0 <= row["IdleSec"] < 30

