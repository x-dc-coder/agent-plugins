"""Tests for prereg precheck/freeze, guards, anchor sources, leakage checks and decision pack."""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path

import pytest

from exp_contract import guards as guards_mod
from exp_contract import prereg as prereg_mod
from exp_contract.guards import PreconditionError, ValidationError


def test_precheck_records_input_sha_and_freeze_rejects_post_precheck_edit(tmp_path, helpers):
    env = helpers.create_exp_repo(tmp_path)
    report, report_path = prereg_mod.run_precheck(env.root, env.prereg_path)
    assert report["passed"] is True, report["issues"]
    assert report_path is not None and report_path.is_file()
    data = json.loads(env.prereg_path.read_text(encoding="utf-8"))
    expected_sha = guards_mod.canonical_json_sha256(data)
    assert report["prereg_sha256"] == expected_sha
    assert report["precheck_input_sha256"] == expected_sha

    # Edit prereg.json after precheck without rerunning it.
    data["params"]["lr"] = 0.5
    env.prereg_path.write_text(json.dumps(data, sort_keys=True, indent=2), encoding="utf-8")
    with pytest.raises(PreconditionError) as exc_info:
        prereg_mod.freeze_prereg(env.root, env.prereg_path, level="smoke")
    assert exc_info.value.code == "PRECHECK_HASH_MISMATCH"
    assert exc_info.value.exit_code == 2


def test_precheck_detects_frozen_hash_drift_and_freeze_is_immutable(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, frozen = helpers.precheck_and_freeze(
        env, monkeypatch, level="smoke", commit=True
    )
    assert frozen_path.is_file()
    assert frozen["tag_signature_verified"] is False
    assert frozen["canonicalization"] == "json-sort-keys-compact-utf8"
    assert frozen["prereg_sha256"] == guards_mod.canonical_json_sha256(env.prereg)

    # Re-freezing with a different frozen_by is rejected as immutable.
    with pytest.raises(PreconditionError) as immutable_exc:
        prereg_mod.freeze_prereg(
            env.root, env.prereg_path, level="smoke", frozen_by="other-alias"
        )
    assert immutable_exc.value.code == "FROZEN_IMMUTABLE"
    assert immutable_exc.value.exit_code == 2

    # Modify prereg.json: precheck reports frozen hash drift and fails.
    data = json.loads(env.prereg_path.read_text(encoding="utf-8"))
    data["params"]["lr"] = 0.5
    env.prereg_path.write_text(json.dumps(data, sort_keys=True, indent=2), encoding="utf-8")
    report, _ = prereg_mod.run_precheck(env.root, env.prereg_path)
    assert report["passed"] is False
    frozen_check = next(check for check in report["checks"] if check["name"] == "frozen_hash")
    assert frozen_check["ok"] is False


def test_freeze_requires_clean_tree_and_precheck_report(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    with pytest.raises(PreconditionError) as missing_report:
        prereg_mod.freeze_prereg(env.root, env.prereg_path, level="smoke")
    assert missing_report.value.code == "PRECHECK_REPORT_MISSING"
    assert missing_report.value.exit_code == 2

    report, _ = prereg_mod.run_precheck(env.root, env.prereg_path)
    assert report["passed"] is True
    # Untracked non-report file makes the working tree dirty.
    (env.root / "notes.txt").write_text("draft\n", encoding="utf-8")
    with pytest.raises(PreconditionError) as dirty_exc:
        prereg_mod.freeze_prereg(env.root, env.prereg_path, level="smoke")
    assert dirty_exc.value.code == "GIT_TREE_DIRTY"
    assert dirty_exc.value.exit_code == 2


def test_freeze_official_requires_signed_tag_anchor(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    report, _ = prereg_mod.run_precheck(env.root, env.prereg_path)
    assert report["passed"] is True

    def missing_tag(root, tag_name, expected_commit=None):
        raise PreconditionError("Tag 不存在", code="TAG_MISSING")

    monkeypatch.setattr(prereg_mod, "verify_signed_tag", missing_tag)
    with pytest.raises(PreconditionError) as tag_exc:
        prereg_mod.freeze_prereg(env.root, env.prereg_path, level="official")
    assert tag_exc.value.code == "TAG_MISSING"
    assert tag_exc.value.exit_code == 2

    monkeypatch.setattr(prereg_mod, "verify_signed_tag", helpers.fake_signed_tag_verify)
    record = prereg_mod.freeze_prereg(env.root, env.prereg_path, level="official")
    assert record["anchor_tag"] == "prereg/sft/v1"
    assert record["tag_signature_verified"] is True
    assert record["level"] == "official"
    assert record["git_dirty"] is False
    assert record["git_untracked_count"] == 0


def test_unsupported_schema_version_and_invalid_level_exit_2(tmp_path, helpers):
    env = helpers.create_exp_repo(tmp_path)
    bad = dict(env.prereg)
    bad["schema_version"] = 2
    path = env.prereg_path.parent / "bad-prereg.json"
    helpers.write_json(path, bad)
    with pytest.raises(PreconditionError) as schema_exc:
        prereg_mod.check_schema_version(bad)
    assert schema_exc.value.code == "SCHEMA_VERSION_UNSUPPORTED"
    assert schema_exc.value.exit_code == 2

    with pytest.raises(PreconditionError) as level_exc:
        prereg_mod.freeze_prereg(env.root, env.prereg_path, level="nightly")
    assert level_exc.value.code == "LEVEL_INVALID"
    assert level_exc.value.exit_code == 2


def test_guard_bitwise_tolerance_nan_and_infinity():
    assert guards_mod.guard(0.912, 0.912).passed is True
    assert guards_mod.guard(0.912, 0.913).passed is False
    # IEEE-754 bitwise comparison distinguishes +0.0 and -0.0.
    positive_zero = struct.unpack(">d", struct.pack(">d", 0.0))[0]
    negative_zero = -0.0
    assert guards_mod.guard(positive_zero, negative_zero, mode="bitwise").passed is False
    assert guards_mod.guard(0.912001, 0.912, mode="abs_rel", abs_tol=0.0, rel_tol=1e-4).passed is True
    assert guards_mod.guard(0.913, 0.912, mode="abs_rel", abs_tol=0.0, rel_tol=1e-4).passed is False
    assert guards_mod.guard(float("nan"), float("nan"), mode="abs_rel", abs_tol=1.0).passed is False
    assert guards_mod.guard(float("inf"), float("inf"), mode="abs_rel").passed is True
    assert guards_mod.guard(float("inf"), float("-inf"), mode="abs_rel").passed is False
    with pytest.raises(ValidationError):
        guards_mod.parse_tolerance({"mode": "fuzzy"})
    with pytest.raises(ValidationError):
        guards_mod.parse_tolerance({"mode": "abs_rel", "abs_tol": -1})


def test_anchor_source_roundtrip_and_checks():
    source = guards_mod.AnchorSource.from_dict(
        {
            "anchor_run_id": "run-anchor-1",
            "artifact_sha256": "a" * 64,
            "metric": "accuracy",
            "expected": 0.9,
            "tolerance": {"mode": "abs_rel", "abs_tol": 0.0, "rel_tol": 0.01},
            "split_manifest_sha256": "b" * 64,
            "dedup_report_sha256": "c" * 64,
            "pin_id": "pin-1",
        }
    )
    assert source.anchor_run_id == "run-anchor-1"
    assert source.to_dict()["pin_id"] == "pin-1"
    passed = source.check(
        artifact_sha256="a" * 64,
        metric_value=0.905,
        split_manifest_sha256="b" * 64,
        dedup_report_sha256="c" * 64,
    )
    assert all(item.passed for item in passed)

    failed = source.check(
        artifact_sha256="d" * 64,
        metric_value=0.95,
        split_manifest_sha256="e" * 64,
        dedup_report_sha256="f" * 64,
    )
    assert any(not item.passed for item in failed)
    assert len(failed) == 4
    with pytest.raises(ValidationError):
        guards_mod.AnchorSource.from_dict({"metric": "accuracy"})

    loaded = guards_mod.load_anchor_sources(
        {"guards": {"anchor_runs": [source.to_dict()]}}
    )
    assert len(loaded) == 1 and loaded[0].anchor_run_id == "run-anchor-1"


def test_split_no_leakage_bidirectional_dedup_and_precheck_integration(tmp_path, helpers):
    root = tmp_path / "exp"
    root.mkdir()
    train = root / "train.jsonl"
    test = root / "test.jsonl"
    train.write_text(
        "\n".join([json.dumps({"entity_id": "e1"}), json.dumps({"entity_id": "e2"})]) + "\n",
        encoding="utf-8",
    )
    test.write_text(
        "\n".join([json.dumps({"entity_id": "e2"}), json.dumps({"entity_id": "e3"})]) + "\n",
        encoding="utf-8",
    )
    manifest = {
        "strategy": "entity",
        "seed": 42,
        "entity_key": "entity_id",
        "train": "train.jsonl",
        "test": "test.jsonl",
    }
    leaked = guards_mod.verify_split_no_leakage(manifest, data_dir=root)
    assert leaked["ok"] is False
    assert leaked["dedup"]["train_to_test"]["hit_count"] == 1
    assert leaked["dedup"]["test_to_train"]["hit_count"] == 1

    clean_root = tmp_path / "clean"
    clean_root.mkdir()
    (clean_root / "train.jsonl").write_text('{"entity_id":"e1"}\n', encoding="utf-8")
    (clean_root / "test.jsonl").write_text('{"entity_id":"e3"}\n', encoding="utf-8")
    clean = guards_mod.verify_split_no_leakage(manifest, data_dir=clean_root)
    assert clean["ok"] is True
    assert clean["dedup"]["train_to_test"]["hit_count"] == 0

    asymmetric = guards_mod.check_dedup(
        [{"entity_id": "a"}], [{"entity_id": "a"}], key_fields=("entity_id",)
    )
    assert asymmetric["ok"] is False
    assert asymmetric["train_to_test"]["hits"] == ["entity_id=a"]

    # Precheck integration: prereg references a leaking split_manifest and dedup_report.
    env = helpers.create_exp_repo(tmp_path / "repo")
    split_dir = env.root / "splits"
    split_dir.mkdir()
    (split_dir / "train.jsonl").write_text('{"entity_id":"x"}\n', encoding="utf-8")
    (split_dir / "test.jsonl").write_text('{"entity_id":"x"}\n', encoding="utf-8")
    split_manifest = {
        "strategy": "entity",
        "seed": 7,
        "entity_key": "entity_id",
        "train": "splits/train.jsonl",
        "test": "splits/test.jsonl",
    }
    dedup_report = {
        "ok": True,
        "train_to_test": {"hit_count": 1, "hits": ["entity_id=x"]},
        "test_to_train": {"hit_count": 1, "hits": ["entity_id=x"]},
    }
    helpers.write_json(env.root / "split_manifest.json", split_manifest)
    helpers.write_json(env.root / "dedup_report.json", dedup_report)
    report, _ = prereg_mod.run_precheck(env.root, env.prereg_path)
    assert report["passed"] is False
    assert any("查重" in issue or "泄漏" in issue for issue in report["issues"])


def test_param_ssot_override_and_dataset_md5_guard(tmp_path, helpers):
    effective = guards_mod.apply_param_overrides({"lr": 0.01, "batch_size": 8}, {"seed_extra": 1})
    assert effective["lr"] == 0.01 and effective["seed_extra"] == 1
    with pytest.raises(PreconditionError) as exc_info:
        guards_mod.apply_param_overrides({"lr": 0.01}, {"lr": 0.02})
    assert exc_info.value.code == "PARAM_OVERRIDE_REJECTED"
    assert exc_info.value.exit_code == 2

    env = helpers.create_exp_repo(tmp_path / "repo")
    env.data_file.write_text('{"id":"tampered"}\n', encoding="utf-8")
    report, _ = prereg_mod.run_precheck(env.root, env.prereg_path)
    assert report["passed"] is False
    assert any("MD5" in issue or "MD5" in " ".join(report["issues"]) for issue in report["issues"])


def _snapshot_fixture():
    snapshot = {
        "schema_version": 1,
        "version": "v2-revision",
        "stage": "revision",
        "entries": [
            {
                "run_id": "run-a",
                "exp_slug": "sft",
                "status": "active",
                "prereg_version": "v1",
                "prereg_sha256": "1" * 64,
                "env_profile_sha256": "2" * 64,
                "evaluation_sha256": "3" * 64,
                "guard_report_sha256": None,
                "retraction": None,
            },
            {
                "run_id": "run-b",
                "exp_slug": "sft",
                "status": "retracted",
                "prereg_version": "v1",
                "prereg_sha256": "4" * 64,
                "env_profile_sha256": "5" * 64,
                "evaluation_sha256": "6" * 64,
                "guard_report_sha256": None,
                "retraction": {
                    "retracted_in": "v2-revision",
                    "reason": "invalid",
                    "actor_alias": "x-dc",
                    "retracted_at_utc": "2026-12-15T10:00:00Z",
                },
            },
        ],
        "bindings": [
            {
                "claim_id": "C1",
                "run_id": "run-a",
                "metric": "accuracy",
                "value": 0.912,
                "n": 1000,
            }
        ],
    }
    pack = {
        "schema_version": 1,
        "snapshot_version": "v2-revision",
        "numbers": [
            {
                "number_id": "N1",
                "claim_id": "C1",
                "run_id": "run-a",
                "metric": "accuracy",
                "value": 0.912,
                "n": 1000,
                "unit": "ratio",
            }
        ],
        "generated_at_utc": "2026-12-15T12:00:00Z",
    }
    return snapshot, pack


def test_decision_pack_verification_matches_and_reports_differences():
    snapshot, pack = _snapshot_fixture()
    ok = guards_mod.verify_decision_pack(pack, snapshot, replay_results={"run-a": {"accuracy": 0.912}})
    assert ok["ok"] is True
    assert ok["checked"] == 1
    assert ok["excluded_retracted"] == []

    value_bad = json.loads(json.dumps(pack))
    value_bad["numbers"][0]["value"] = 0.8
    result = guards_mod.verify_decision_pack(value_bad, snapshot)
    assert result["ok"] is False
    codes = {diff["code"] for diff in result["differences"]}
    assert "value_mismatch" in codes

    n_bad = json.loads(json.dumps(pack))
    n_bad["numbers"][0]["n"] = 999
    result = guards_mod.verify_decision_pack(n_bad, snapshot)
    assert any(diff["code"] == "sample_count_mismatch" for diff in result["differences"])

    retracted_pack = json.loads(json.dumps(pack))
    retracted_pack["numbers"][0]["run_id"] = "run-b"
    result = guards_mod.verify_decision_pack(retracted_pack, snapshot)
    assert result["ok"] is False
    assert "run-b" in result["excluded_retracted"]
    assert any(diff["code"] == "retracted_run" for diff in result["differences"])

    missing_binding = json.loads(json.dumps(pack))
    missing_binding["numbers"][0]["metric"] = "f1"
    result = guards_mod.verify_decision_pack(missing_binding, snapshot)
    assert any(diff["code"] == "missing_binding" for diff in result["differences"])

    missing_run = json.loads(json.dumps(pack))
    missing_run["numbers"][0]["run_id"] = "run-unknown"
    result = guards_mod.verify_decision_pack(missing_run, snapshot)
    assert any(diff["code"] == "missing_run_entry" for diff in result["differences"])

    replay_bad = guards_mod.verify_decision_pack(
        pack, snapshot, replay_results={"run-a": {"accuracy": 0.5}}
    )
    assert any(diff["code"] == "replay_mismatch" for diff in replay_bad["differences"])

    version_bad = json.loads(json.dumps(pack))
    version_bad["snapshot_version"] = "v1-submission"
    result = guards_mod.verify_decision_pack(version_bad, snapshot)
    assert any(diff["code"] == "snapshot_version_mismatch" for diff in result["differences"])

    schema_bad = json.loads(json.dumps(pack))
    schema_bad["schema_version"] = 9
    result = guards_mod.verify_decision_pack(schema_bad, snapshot)
    assert any(diff["code"] == "schema_version" for diff in result["differences"])
