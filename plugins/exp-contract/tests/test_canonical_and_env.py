"""Tests for CANONICAL evolution/CAS/retraction and environment grading/redaction."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from exp_contract import canonical as canonical_mod
from exp_contract import cli as cli_mod
from exp_contract import env_profile as env_mod
from exp_contract import guards as guards_mod
from exp_contract.guards import PreconditionError, ValidationError


def _runtime_secret(prefix: str = "sk-", width: int = 24) -> str:
    return prefix + "A" * width


def test_canonical_multi_version_cas_retract_and_immutability(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path, artifact_rows=2)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="official")
    run_id = completed.run_id
    accuracy = completed.eval_result["metrics"]["accuracy"]
    assert isinstance(accuracy, float)

    bindings_file = env.root / "bindings" / "v1.json"
    helpers.write_json(
        bindings_file,
        {
            "bindings": [
                {
                    "claim_id": "C1",
                    "run_id": run_id,
                    "metric": "accuracy",
                    "value": accuracy,
                    "n": 2,
                    "figure": "fig2",
                    "table": "tab1",
                }
            ],
            "paper_anchor": {
                "venue": "target-venue",
                "submission_id": "sub-001",
                "anchor_tag": "canonical/v1-submission",
            },
        },
    )
    v1 = canonical_mod.promote(env.root, stage="submission", bindings_path=bindings_file)
    assert v1["version"] == "v1-submission"
    pointer = json.loads((env.root / "canonical" / "CANONICAL.json").read_text(encoding="utf-8"))
    assert pointer["current_version"] == "v1-submission"
    assert pointer["event_seq"] == 1
    snapshot_v1_path = env.root / "canonical" / "snapshots" / "v1-submission.json"
    assert pointer["snapshot_sha256"] == guards_mod.sha256_file(snapshot_v1_path)
    snapshot_v1_bytes = snapshot_v1_path.read_bytes()
    snapshot_v1 = json.loads(snapshot_v1_bytes.decode("utf-8"))
    assert snapshot_v1["bindings"][0]["claim_id"] == "C1"
    assert snapshot_v1["bindings"][0]["value"] == accuracy
    assert snapshot_v1["entries"][0]["status"] == "active"
    for forbidden in ("sync_status", "sync_receipt_id", "remote_url"):
        assert forbidden not in snapshot_v1_bytes.decode("utf-8")

    # Decision pack re-check against v1 snapshot succeeds, then catches tampering.
    decision_pack_path = env.root / "canonical" / "decision_pack.json"
    helpers.write_json(
        decision_pack_path,
        {
            "schema_version": 1,
            "snapshot_version": "v1-submission",
            "numbers": [
                {
                    "number_id": "N1",
                    "claim_id": "C1",
                    "run_id": run_id,
                    "metric": "accuracy",
                    "value": accuracy,
                    "n": 2,
                    "unit": "ratio",
                    "figure": "fig2",
                    "table": "tab1",
                }
            ],
            "generated_at_utc": "2026-12-15T12:30:00Z",
        },
    )
    assert (
        cli_mod.main(
            ["verify", "--decision-pack", "canonical/decision_pack.json", "--exp-root", str(env.root)]
        )
        == 0
    )
    tampered_pack = json.loads(decision_pack_path.read_text(encoding="utf-8"))
    tampered_pack["numbers"][0]["value"] = 0.99
    helpers.write_json(decision_pack_path, tampered_pack)
    assert (
        cli_mod.main(
            ["verify", "--decision-pack", "canonical/decision_pack.json", "--exp-root", str(env.root)]
        )
        == 1
    )

    v2 = canonical_mod.promote(env.root, stage="revision", actor_alias="x-dc")
    assert v2["version"] == "v2-revision"
    assert v2["snapshot"]["parent_version"] == "v1-submission"
    assert snapshot_v1_path.read_bytes() == snapshot_v1_bytes
    assert v2["pointer"]["previous_version"] == "v1-submission"
    assert v2["pointer"]["event_seq"] == 2

    v3 = canonical_mod.retract_run(
        env.root, run_id=run_id, reason="recheck failed", stage="revision", actor_alias="x-dc"
    )
    assert v3["version"] == "v3-revision"
    v3_snapshot = json.loads(
        (env.root / "canonical" / "snapshots" / "v3-revision.json").read_text(encoding="utf-8")
    )
    entry = v3_snapshot["entries"][0]
    assert entry["status"] == "retracted"
    assert entry["retraction"]["retracted_in"] == "v3-revision"
    assert entry["retraction"]["reason"] == "recheck failed"
    v2_snapshot = json.loads(
        (env.root / "canonical" / "snapshots" / "v2-revision.json").read_text(encoding="utf-8")
    )
    assert v2_snapshot["entries"][0]["status"] == "active"
    events_lines = (env.root / "canonical" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in events_lines if line.strip()]
    assert [event["seq"] for event in events] == [1, 2, 3, 4]
    assert {event["event_type"] for event in events} >= {"promote", "retract"}
    verified = canonical_mod.verify_canonical(env.root)
    assert verified["ok"] is True, verified["errors"]
    assert verified["version"] == "v3-revision"
    assert verified["event_seq"] == 4

    # New bindings must not reference a retracted run.
    with pytest.raises(PreconditionError) as retracted_exc:
        canonical_mod.promote(
            env.root,
            stage="camera-ready",
            bindings={
                "bindings": [
                    {
                        "claim_id": "C2",
                        "run_id": run_id,
                        "metric": "accuracy",
                        "value": accuracy,
                        "n": 2,
                    }
                ]
            },
        )
    assert retracted_exc.value.code == "BINDING_RUN_RETRACTED"
    assert retracted_exc.value.exit_code == 2

    # CAS conflict on stale expected_event_seq.
    with pytest.raises(PreconditionError) as cas_exc:
        canonical_mod.promote(env.root, stage="camera-ready", expected_event_seq=0)
    assert cas_exc.value.code == "CANONICAL_CAS_CONFLICT"
    assert cas_exc.value.exit_code == 2
    assert cas_exc.value.details["current_version"] == "v3-revision"
    assert cas_exc.value.details["event_seq"] == 4

    # Existing snapshot filename with different content is immutable.
    preexisting = env.root / "canonical" / "snapshots" / "v4-camera-ready.json"
    preexisting.write_text('{"version":"v4-camera-ready","tampered":true}\n', encoding="utf-8")
    with pytest.raises(PreconditionError) as immutable_exc:
        canonical_mod.promote(env.root, stage="camera-ready")
    assert immutable_exc.value.code == "SNAPSHOT_IMMUTABLE"
    assert immutable_exc.value.exit_code == 2

    # Tampering with the current snapshot breaks pointer verification and is rejected.
    (env.root / "canonical" / "snapshots" / "v3-revision.json").write_bytes(
        (env.root / "canonical" / "snapshots" / "v3-revision.json").read_bytes() + b" "
    )
    broken = canonical_mod.verify_canonical(env.root)
    assert broken["ok"] is False
    with pytest.raises(ValidationError) as hash_exc:
        canonical_mod.get_canonical(env.root)
    assert hash_exc.value.code == "SNAPSHOT_HASH_MISMATCH"


def test_environment_three_tiers_value_scan_and_profile_roundtrip(tmp_path):
    exp_root = tmp_path / "exp"
    exp_root.mkdir()
    schema = {
        "schema_version": 1,
        "variables": [
            {"name": "CUDA_VISIBLE_DEVICES", "tier": "public", "required": False, "normalize": "string"},
            {"name": "PUBLIC_NOTE", "tier": "public", "required": False},
            {"name": "MY_API_KEY", "tier": "public", "required": False},
            {"name": "USER_ALIAS_SOURCE", "tier": "fingerprint", "method": "sha256_hex[:8]"},
            {"name": "SWANLAB_API_KEY", "tier": "secret", "record": "presence_only"},
        ],
        "fingerprints": [
            {"id": "host_alias", "source": "hostname", "method": "sha256_hex[:8]"}
        ],
        "hardware": [],
        "dependencies": [],
    }
    validated = env_mod.validate_env_schema(schema)
    by_name = {entry["name"]: entry for entry in validated["variables"]}
    assert by_name["MY_API_KEY"]["tier"] == "secret"
    assert by_name["MY_API_KEY"]["downgraded_from"] == "public"

    secret_value = _runtime_secret()
    provider = env_mod.SecretProvider(
        use_keyring=False,
        environ={"EXP_CONTRACT_SECRETS_FILE": str(tmp_path / "missing-secrets.env")},
    )
    moment = datetime(2026, 12, 15, 9, 0, 0, tzinfo=timezone.utc)
    profile = env_mod.collect_env_profile(
        exp_root,
        "gpu03",
        schema=validated,
        environ={
            "CUDA_VISIBLE_DEVICES": "0,1",
            "PUBLIC_NOTE": secret_value,
            "MY_API_KEY": "plain-value-must-not-land",
            "USER_ALIAS_SOURCE": "alice",
            "EXP_NODE_ID": "gpu03",
        },
        now=moment,
        secret_provider=provider,
        include_hardware=False,
    )
    assert profile["public"]["CUDA_VISIBLE_DEVICES"] == "0,1"
    assert "PUBLIC_NOTE" not in profile["public"]
    assert "MY_API_KEY" not in profile["public"]
    assert profile["secret_presence"]["PUBLIC_NOTE"] is True
    assert profile["secret_presence"]["SWANLAB_API_KEY"] is False
    assert profile["fingerprints"]["USER_ALIAS_SOURCE"] == (
        __import__("hashlib").sha256(b"alice").hexdigest()[:8]
    )
    assert "alice" not in json.dumps(profile, ensure_ascii=False)
    assert secret_value not in json.dumps(profile, ensure_ascii=False)
    assert "plain-value-must-not-land" not in json.dumps(profile, ensure_ascii=False)
    assert len(profile["fingerprints"]["host_alias"]) == 8

    secrets_file = tmp_path / "with-secret.env"
    secrets_file.write_text(f"SWANLAB_API_KEY={secret_value}\n", encoding="utf-8")
    provider_with_secret = env_mod.SecretProvider(
        use_keyring=False,
        environ={"EXP_CONTRACT_SECRETS_FILE": str(secrets_file)},
    )
    profile_with_secret = env_mod.collect_env_profile(
        exp_root,
        "gpu03",
        schema=validated,
        environ={"CUDA_VISIBLE_DEVICES": "0,1"},
        now=moment,
        secret_provider=provider_with_secret,
        include_hardware=False,
    )
    assert profile_with_secret["secret_presence"]["SWANLAB_API_KEY"] is True
    assert secret_value not in json.dumps(profile_with_secret, ensure_ascii=False)

    digest = env_mod.env_profile_sha256(profile)
    assert env_mod.env_profile_sha256({**profile, "env_profile_sha256": "ignored"}) == digest
    profile_path, written_digest = env_mod.write_env_profile(exp_root, profile)
    assert written_digest == digest
    assert profile_path.name == "20261215T090000Z.json"
    assert profile_path.parent == exp_root / "env" / "profiles" / "gpu03"
    sidecar = profile_path.with_name("20261215T090000Z.sha256")
    assert sidecar.read_text(encoding="utf-8").strip() == digest
    text = profile_path.read_text(encoding="utf-8")
    assert secret_value not in text
    assert "env_profile_sha256" not in json.loads(text)

    loaded, loaded_digest, loaded_path = env_mod.load_env_profile(
        exp_root, "gpu03", sha256=digest
    )
    assert loaded_digest == digest
    assert loaded_path == profile_path
    assert loaded["node_id"] == "gpu03"
    with pytest.raises(PreconditionError) as missing_exc:
        env_mod.load_env_profile(exp_root, "gpu03", sha256="0" * 64)
    assert missing_exc.value.code == "ENV_PROFILE_MISMATCH"

    bad_schema = {"schema_version": 2, "variables": []}
    with pytest.raises(PreconditionError) as schema_exc:
        env_mod.validate_env_schema(bad_schema)
    assert schema_exc.value.code == "SCHEMA_VERSION_UNSUPPORTED"
    assert schema_exc.value.exit_code == 2


def test_public_sanitization_masks_paths_and_downgrades_secret_values(tmp_path):
    home = tmp_path / "fakehome"
    exp_root = tmp_path / "exp"
    home.mkdir()
    exp_root.mkdir()

    workspace_value = str(exp_root / "data" / "file.csv")
    sanitized = env_mod.sanitize_public_entry("DATA_PATH", workspace_value, exp_root=exp_root, home=home)
    assert sanitized["kept"] is True
    assert sanitized["value"] == "<WORKSPACE>/data/file.csv"

    home_value = str(home / "notes.txt")
    sanitized = env_mod.sanitize_public_entry("HOME_PATH", home_value, exp_root=exp_root, home=home)
    assert sanitized["kept"] is True
    assert sanitized["value"] == "<HOME>/notes.txt"

    drive_value = "D" + ":" + "\\datasets\\raw.bin"
    masked = env_mod.mask_sensitive_paths(drive_value, exp_root=exp_root, home=home)
    assert masked == "<PATH>"

    secret_value = _runtime_secret()
    downgraded = env_mod.sanitize_public_entry(
        "PUBLIC_NOTE", secret_value, exp_root=exp_root, home=home
    )
    assert downgraded["kept"] is False
    assert downgraded["tier"] == "secret"
    assert downgraded["reason"] == "secret-pattern"
    assert "api-key" in downgraded["categories"]
    assert secret_value not in json.dumps(downgraded)

    sensitive_name = env_mod.sanitize_public_entry(
        "MY_API_KEY", "some-value", exp_root=exp_root, home=home
    )
    assert sensitive_name["kept"] is False
    assert sensitive_name["reason"] == "sensitive-name"


def test_secret_provider_secrets_file_injection_and_redaction(tmp_path, monkeypatch):
    key_name = "SWAN" + "LAB_API_KEY"
    secret_value = "plain-" + "secret-value-123456"
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text(
        f"# local secrets\n{key_name}={secret_value}\nOTHER_KEY='quoted-value'\n",
        encoding="utf-8",
    )
    provider = env_mod.SecretProvider(
        use_keyring=False, environ={"EXP_CONTRACT_SECRETS_FILE": str(secrets_file)}
    )
    assert provider.get(key_name) == secret_value
    assert provider.get("OTHER_KEY") == "quoted-value"
    assert provider.has(key_name) is True
    assert provider.source_of(key_name) == "secrets_file"
    base_env = {"KEEP": "1"}
    injected = provider.inject([key_name], base_env=base_env)
    assert injected[key_name] == secret_value
    assert injected["KEEP"] == "1"
    assert key_name not in base_env
    assert key_name not in os.environ or os.environ.get(key_name) != secret_value

    missing = env_mod.SecretProvider(
        use_keyring=False, environ={"EXP_CONTRACT_SECRETS_FILE": str(tmp_path / "absent.env")}
    )
    assert missing.get(key_name) is None
    assert env_mod.check_secrets_file_permissions(tmp_path / "absent.env") == (
        False,
        "secrets-file-missing",
    )

    token = _runtime_secret()
    text = "\n".join(
        [
            "header",
            "leak " + token,
            "api_" + "key" + ' = "' + token + '"',
            "Bearer " + "C" * 24,
            "-----BEGIN " + "PRIVATE KEY-----",
            "body",
        ]
    )
    findings = guards_mod.find_secret_findings(text, path="sample.txt")
    categories = {item.category for item in findings}
    assert {"api-key", "secret-assignment", "bearer-token", "private-key"} <= categories
    assert all(item.line > 0 and item.path == "sample.txt" for item in findings)
    serialized_findings = json.dumps([item.to_dict() for item in findings], ensure_ascii=False)
    assert token not in serialized_findings
    assert "C" * 24 not in serialized_findings

    redacted = guards_mod.redact_text(text)
    assert token not in redacted
    assert "[REDACTED:api-key]" in redacted
    assert "[REDACTED:bearer-token]" in redacted
    assert "[REDACTED:secret-assignment]" in redacted
    assert "[REDACTED:private-key]" in redacted
    assert guards_mod.find_secret_findings('api_key = "${MY_API_KEY}"') == []

    home = tmp_path / "fakehome"
    home.mkdir()
    drive_text = "D" + ":" + "\\data\\set.csv"
    masked = guards_mod.redact_absolute_paths(f"at {home}/a.txt and {drive_text}", home=home)
    assert str(home) not in masked
    assert "<HOME>/a.txt" in masked
    assert "<PATH>" in masked
