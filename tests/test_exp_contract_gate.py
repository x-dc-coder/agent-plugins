"""tests/test_exp_contract_gate.py — scripts/exp-contract-gate.py 暂存区门禁测试。"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import pytest


@pytest.fixture
def gate(load_script):
    return load_script("exp-contract-gate.py", "exp_contract_gate")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "gate@example.invalid")
    _git(repo, "config", "user.name", "Gate Test")
    _git(repo, "commit", "--allow-empty", "-q", "-m", "init")
    return repo


def _write_and_stage(repo: Path, relative: str, content: str | bytes) -> None:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8") if isinstance(content, str) else content
    path.write_bytes(data)
    _git(repo, "add", "--", relative)


def test_secret_scan_blocks_staged_plaintext_and_redacts_value(gate, tmp_path, capsys):
    repo = _init_repo(tmp_path)
    leaked = "sk-" + "A" * 24
    content = "API_" + "KEY" + " = " + '"' + leaked + '"' + "\n"
    _write_and_stage(repo, "src/leak.py", content)

    code = gate.run_gate(repo)
    captured = capsys.readouterr()
    assert code == 1
    assert "src/leak.py:1" in captured.out
    assert "secret-scan" in captured.out
    assert leaked not in captured.out
    assert leaked not in captured.err


def test_assignment_secret_pattern_blocks_plaintext_value(gate, tmp_path, capsys):
    repo = _init_repo(tmp_path)
    secret_line = "".join(["pass", "word", " = ", "correct-horse-battery"]) + "\n"
    _write_and_stage(repo, "config.env", secret_line)

    code = gate.run_gate(repo)
    captured = capsys.readouterr()
    assert code == 1
    assert "config.env:1" in captured.out
    assert "correct-horse-battery" not in captured.out


def test_env_reference_is_allowed_by_secret_scan(gate, tmp_path, capsys):
    repo = _init_repo(tmp_path)
    _write_and_stage(repo, "config.env", 'api_key = "${MY_API_KEY}"\n')

    code = gate.run_gate(repo)
    captured = capsys.readouterr()
    assert code == 0
    assert "secret scan passed" in captured.out


def test_prereg_frozen_hash_sync_and_drift(gate, tmp_path, capsys):
    repo = _init_repo(tmp_path)
    prereg = {"schema_version": 1, "exp_slug": "sft", "params": {"lr": 0.0001}, "title": "baseline"}
    prereg_bytes = json.dumps(prereg, indent=2).encode("utf-8")
    digest = gate.canonical_json_sha256(prereg_bytes)
    frozen = {
        "schema_version": 1,
        "prereg_version": "v1",
        "prereg_sha256": digest,
        "canonicalization": gate.CANONICALIZATION_NAME,
    }
    _write_and_stage(repo, "prereg/sft/v1/prereg.json", prereg_bytes)
    _write_and_stage(repo, "prereg/sft/v1/prereg.frozen.json", json.dumps(frozen).encode("utf-8"))

    assert gate.run_gate(repo) == 0
    assert "prereg/frozen hash sync verified" in capsys.readouterr().out

    modified = {"schema_version": 1, "exp_slug": "sft", "params": {"lr": 0.0002}, "title": "baseline"}
    modified_bytes = json.dumps(modified).encode("utf-8")
    _write_and_stage(repo, "prereg/sft/v1/prereg.json", modified_bytes)

    assert gate.run_gate(repo) == 1
    output = capsys.readouterr().out
    assert "prereg.frozen.json" in output
    assert "不一致" in output

    frozen["prereg_sha256"] = gate.canonical_json_sha256(modified_bytes)
    _write_and_stage(repo, "prereg/sft/v1/prereg.frozen.json", json.dumps(frozen).encode("utf-8"))
    assert gate.run_gate(repo) == 0
    assert "prereg/frozen hash sync verified" in capsys.readouterr().out


def test_prereg_without_frozen_record_is_blocked(gate, tmp_path, capsys):
    repo = _init_repo(tmp_path)
    _write_and_stage(repo, "prereg/new/v1/prereg.json", json.dumps({"schema_version": 1}).encode("utf-8"))

    code = gate.run_gate(repo)
    captured = capsys.readouterr()
    assert code == 1
    assert "prereg.frozen.json" in captured.out


def test_canonical_partial_staging_skips_and_full_staging_verifies(gate, tmp_path, capsys):
    repo = _init_repo(tmp_path)
    snapshot_bytes = json.dumps(
        {"schema_version": 1, "version": "v1-submission"},
        separators=(",", ":"),
    ).encode("utf-8")
    snapshot_sha = hashlib.sha256(snapshot_bytes).hexdigest()
    pointer = {
        "schema_version": 1,
        "current_version": "v1-submission",
        "snapshot_path": "snapshots/v1-submission.json",
        "snapshot_sha256": snapshot_sha,
    }
    _write_and_stage(repo, "canonical/CANONICAL.json", json.dumps(pointer).encode("utf-8"))

    assert gate.run_gate(repo) == 0
    assert "skip: partial canonical staging" in capsys.readouterr().out

    _write_and_stage(repo, "canonical/snapshots/v1-submission.json", snapshot_bytes)
    assert gate.run_gate(repo) == 0
    assert "canonical snapshot hash verified" in capsys.readouterr().out

    _write_and_stage(repo, "canonical/snapshots/v1-submission.json", snapshot_bytes + b" ")
    assert gate.run_gate(repo) == 1
    output = capsys.readouterr().out
    assert "snapshot_sha256" in output
    assert "不一致" in output


def test_canonical_snapshot_only_is_partial_skip(gate, tmp_path, capsys):
    repo = _init_repo(tmp_path)
    _write_and_stage(repo, "canonical/snapshots/v1-submission.json", b'{"version":"v1-submission"}\n')

    assert gate.run_gate(repo) == 0
    assert "skip: partial canonical staging" in capsys.readouterr().out


def test_unrelated_changes_skip_specialized_checks(gate, tmp_path, capsys):
    repo = _init_repo(tmp_path)
    _write_and_stage(repo, "README.md", "# hello\n")

    assert gate.run_gate(repo) == 0
    output = capsys.readouterr().out
    assert "secret scan passed" in output
    assert "skip: no prereg changes" in output
    assert "skip: no canonical changes" in output
