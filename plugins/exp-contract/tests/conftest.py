"""Shared fixtures and helpers for the exp-contract plugin test suite."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
LIB_DIR = PLUGIN_ROOT / "lib"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

DEFAULT_ENV_SCHEMA_TEXT = """schema_version: 1
variables:
  - name: CUDA_VISIBLE_DEVICES
    tier: public
    required: false
    normalize: string
  - name: EXP_NODE_ID
    tier: public
    required: false
    normalize: string
  - name: SWANLAB_API_KEY
    tier: secret
    provider: keyring
    required_for: [sync]
    record: presence_only
fingerprints:
  - id: host_alias
    source: hostname
    method: "sha256_hex[:8]"
"""


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc


def git_commit(root: Path, message: str = "update") -> str:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD").stdout.strip()


def init_git(root: Path) -> None:
    if not (root / ".git").exists():
        _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Exp Contract Test")
    _git(root, "config", "commit.gpgsign", "false")


def write_json(path: Path, value: object, *, indent: int | None = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if indent is None:
        text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(value, sort_keys=True, ensure_ascii=False, indent=indent)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def build_prereg(
    exp_slug: str,
    version: str,
    exp_root: Path,
    data_rel: str = "data/train.jsonl",
    *,
    artifact_rows: int = 2,
) -> dict:
    data_bytes = (exp_root / data_rel).read_bytes()
    md5 = hashlib.md5(data_bytes).hexdigest()
    sha256 = hashlib.sha256(data_bytes).hexdigest()
    return {
        "schema_version": 1,
        "exp_slug": exp_slug,
        "prereg_version": version,
        "title": "Experiment contract baseline",
        "hypothesis": "Primary metric reproduces under frozen parameters.",
        "primary_metric": "accuracy",
        "metrics": [
            {
                "name": "accuracy",
                "direction": "maximize",
                "aggregation": "mean",
                "metric_spec_version": "1",
                "type": "accuracy",
                "label_key": "y_true",
                "pred_key": "y_pred",
            },
            {
                "name": "loss",
                "direction": "minimize",
                "aggregation": "mean",
                "metric_spec_version": "1",
                "type": "mean",
                "field": "loss",
            },
        ],
        "params": {"lr": 0.01, "batch_size": 8},
        "datasets": [
            {
                "id": "ds1",
                "original_md5": md5,
                "sha256": sha256,
                "split": {"strategy": "entity"},
                "path": data_rel,
            }
        ],
        "admission": {
            "result": "pass",
            "comparability": {"dataset": True, "metric_spec": True, "protocol": True},
            "power": {
                "sesoi": 0.01,
                "alpha": 0.05,
                "power": 0.8,
                "n_min": 10,
                "n": 20,
                "achieved_power": 0.85,
            },
        },
        "gates": [
            {"id": "g1", "stage": "train", "when": "all(metrics.accuracy >= 0.5)", "on_fail": "stop"}
        ],
        "stop_loss": {"max_hours": 24},
        "row_identity": {"column": "id", "unique": True, "non_null": True},
        "expected_artifacts": [{"path": "predictions.jsonl", "rows": artifact_rows}],
        "author_alias": "x-dc",
        "created_at_utc": "2026-12-15T09:00:00Z",
    }


def create_exp_repo(
    base_dir: Path,
    *,
    exp_slug: str = "sft",
    version: str = "v1",
    artifact_rows: int = 2,
    prereg_mutator=None,
) -> SimpleNamespace:
    root = base_dir / "exp"
    (root / "data").mkdir(parents=True, exist_ok=True)
    data_file = root / "data" / "train.jsonl"
    data_file.write_text(
        "\n".join(
            [
                json.dumps({"id": "d1", "text": "sample one"}, sort_keys=True),
                json.dumps({"id": "d2", "text": "sample two"}, sort_keys=True),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (root / ".exp-contract.yaml").write_text(
        "schema_version: 1\nproject: paper-x\n", encoding="utf-8"
    )
    (root / "env.schema.yaml").write_text(DEFAULT_ENV_SCHEMA_TEXT, encoding="utf-8")
    prereg = build_prereg(
        exp_slug, version, root, data_rel="data/train.jsonl", artifact_rows=artifact_rows
    )
    if prereg_mutator is not None:
        prereg_mutator(prereg)
    prereg_path = root / "prereg" / exp_slug / version / "prereg.json"
    write_json(prereg_path, prereg)
    init_git(root)
    git_commit(root, "init experiment contract fixture")
    return SimpleNamespace(
        root=root,
        data_file=data_file,
        prereg_path=prereg_path,
        exp_slug=exp_slug,
        version=version,
        artifact_rows=artifact_rows,
        prereg=prereg,
    )


def fake_signed_tag_verify(root, tag_name: str, expected_commit: str | None = None):
    return {
        "anchor_tag": tag_name,
        "anchor_commit": expected_commit or "0" * 40,
        "tag_type": "tag",
        "signature_verified": True,
    }


def precheck_and_freeze(
    env: SimpleNamespace,
    monkeypatch,
    *,
    level: str = "smoke",
    frozen_by: str = "x-dc",
    tag: str | None = None,
    commit: bool = True,
) -> tuple[Path, dict]:
    from exp_contract import prereg as prereg_mod

    report, _ = prereg_mod.run_precheck(env.root, env.prereg_path)
    assert report["passed"] is True, report.get("issues")
    if level == "official":
        monkeypatch.setattr(prereg_mod, "verify_signed_tag", fake_signed_tag_verify)
    frozen = prereg_mod.freeze_prereg(
        env.root,
        env.prereg_path,
        level=level,
        frozen_by=frozen_by,
        tag=tag,
    )
    frozen_path = env.prereg_path.parent / "prereg.frozen.json"
    if commit:
        git_commit(env.root, "freeze prereg")
    return frozen_path, frozen


def create_run_with_tag(
    env: SimpleNamespace,
    frozen_path: Path,
    monkeypatch,
    *,
    kind: str = "official",
    node_id: str = "gpu03",
    tags: list[str] | None = None,
    seed: int = 42,
):
    from exp_contract import run_ctx as run_ctx_mod

    monkeypatch.setattr(run_ctx_mod, "verify_signed_tag", fake_signed_tag_verify)
    return run_ctx_mod.create_run(
        env.root,
        frozen_path,
        kind=kind,
        node_id=node_id,
        tags=tags if tags is not None else ["baseline"],
        seed=seed,
    )


def complete_run(
    env: SimpleNamespace,
    frozen_path: Path,
    monkeypatch,
    *,
    kind: str = "official",
    node_id: str = "gpu03",
    rows: list[dict] | None = None,
):
    from exp_contract import guards as guards_mod
    from exp_contract import run_ctx as run_ctx_mod

    created = create_run_with_tag(env, frozen_path, monkeypatch, kind=kind, node_id=node_id)
    run_id = created["run_id"]
    output_dir = env.root / created["output_dir"]
    if rows is None:
        rows = [
            {
                "id": f"row-{index}",
                "y_true": "pos",
                "y_pred": "pos" if index % 2 == 0 else "neg",
                "loss": 0.25,
            }
            for index in range(env.artifact_rows)
        ]
    rows_path = output_dir / "predictions.jsonl"
    rows_path.parent.mkdir(parents=True, exist_ok=True)
    rows_path.write_text(
        "\n".join(json.dumps(row, sort_keys=True, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    eval_result = run_ctx_mod.run_evaluation(env.root, run_id)
    manifest = guards_mod.build_manifest(
        output_dir,
        run_id=run_id,
        run_kind=kind,
        files=["predictions.jsonl"],
        expected_totals={"rows": env.artifact_rows},
        evaluation_sha256=eval_result["evaluation_sha256"],
        guard_report_sha256=None,
        finalized=True,
    )
    guards_mod.atomic_write_json(output_dir / "manifest.json", manifest)
    run_ctx_mod.finish_run(
        env.root,
        run_id,
        status="succeeded",
        metrics_summary=eval_result["metrics_summary"],
    )
    return SimpleNamespace(
        created=created,
        run_id=run_id,
        run_dir=env.root / created["run_dir"],
        output_dir=output_dir,
        eval_result=eval_result,
        manifest=manifest,
    )


@pytest.fixture
def helpers():
    return SimpleNamespace(
        PLUGIN_ROOT=PLUGIN_ROOT,
        LIB_DIR=LIB_DIR,
        DEFAULT_ENV_SCHEMA_TEXT=DEFAULT_ENV_SCHEMA_TEXT,
        git=_git,
        git_commit=git_commit,
        init_git=init_git,
        write_json=write_json,
        build_prereg=build_prereg,
        create_exp_repo=create_exp_repo,
        precheck_and_freeze=precheck_and_freeze,
        create_run_with_tag=create_run_with_tag,
        complete_run=complete_run,
        fake_signed_tag_verify=fake_signed_tag_verify,
    )
