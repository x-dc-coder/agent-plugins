"""Tests for immutable run_id generation, validation, and exclusive directory reservation."""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from exp_contract import run_id as run_id_mod


def test_build_and_parse_run_id_contract():
    moment = datetime(2026, 12, 15, 9, 30, 12, tzinfo=timezone.utc)
    token = "9f86d081884c7d659a2feaa0c55ad015"
    value = run_id_mod.build_run_id(
        "gpu03", "sft-lr1e4", moment=moment, random_hex=token, generated_slug=False
    )
    assert value == f"20261215T093012Z-gpu03-sft-lr1e4-{token}"
    assert run_id_mod.validate_run_id(value) == value
    parsed = run_id_mod.parse_run_id(value)
    assert parsed == {
        "timestamp": "20261215T093012Z",
        "node_id": "gpu03",
        "exp_slug": "sft-lr1e4",
        "random_hex": token,
    }


def test_max_length_107_passes_and_108_or_bad_node_exits_2():
    moment = datetime(2026, 12, 15, 9, 30, 12, tzinfo=timezone.utc)
    node_id = "n" + "a" * 23  # 24 chars
    exp_slug = "s" + "b" * 31  # 32 chars
    token = "0" * 32
    run_id = run_id_mod.build_run_id(
        node_id, exp_slug, moment=moment, random_hex=token, generated_slug=False
    )
    assert len(run_id) == run_id_mod.MAX_RUN_ID_LENGTH == 107
    assert run_id_mod.validate_run_id(run_id) == run_id

    too_long = run_id + "f"
    assert len(too_long) == 108
    with pytest.raises(run_id_mod.RunIdError) as exc_info:
        run_id_mod.validate_run_id(too_long)
    assert exc_info.value.exit_code == 2

    with pytest.raises(run_id_mod.RunIdError) as node_exc:
        run_id_mod.build_run_id(
            "a", "sft", moment=moment, random_hex=token, generated_slug=False
        )
    assert node_exc.value.exit_code == 2

    with pytest.raises(run_id_mod.RunIdError) as slug_exc:
        run_id_mod.validate_exp_slug("bad_slug")
    assert slug_exc.value.exit_code == 2

    with pytest.raises(run_id_mod.RunIdError) as regex_exc:
        run_id_mod.validate_run_id("20261215T093012Z-gpu03-sft-lr1e4-nothex")
    assert regex_exc.value.exit_code == 2


def test_generate_run_id_slug_normalization_truncation_and_fallback():
    moment = datetime(2026, 12, 15, 9, 30, 12, tzinfo=timezone.utc)
    folded = run_id_mod.generate_run_id(
        "gpu03", "  SFT / LR=1e-4 Experiment Name  ", moment=moment
    )
    parsed = run_id_mod.parse_run_id(folded)
    assert parsed["exp_slug"].startswith("sft-lr-1e-4-experiment")
    assert len(parsed["exp_slug"]) <= run_id_mod.GENERATED_SLUG_MAX_LENGTH

    empty = run_id_mod.generate_run_id("gpu03", "", moment=moment)
    assert run_id_mod.parse_run_id(empty)["exp_slug"] == "exp"

    two_runs = {
        run_id_mod.generate_run_id("gpu03", "sft", moment=moment),
        run_id_mod.generate_run_id("gpu03", "sft", moment=moment),
    }
    assert len(two_runs) == 2
    assert all(len(item) <= 107 for item in two_runs)


def test_resolve_node_id_precedence_and_host_fallback():
    env = {"EXP_NODE_ID": "Gpu-03"}
    assert run_id_mod.resolve_node_id("node-x", environ=env) == "node-x"
    assert run_id_mod.resolve_node_id(None, environ=env) == "gpu-03"
    fallback = run_id_mod.resolve_node_id(None, environ={})
    assert fallback.startswith("node-")
    assert len(fallback) == len("node-") + 8
    assert run_id_mod.resolve_node_id(None, environ={}) == fallback
    with pytest.raises(run_id_mod.RunIdError):
        run_id_mod.resolve_node_id("A", environ={})


def test_reserve_run_dir_retries_on_collision_without_overwriting(tmp_path, monkeypatch):
    moment = datetime(2026, 12, 15, 9, 30, 12, tzinfo=timezone.utc)
    kind_root = tmp_path / "runs" / "official"
    fixed_token = "a" * 32
    collision = kind_root / f"20261215T093012Z-gpu03-sft-{fixed_token}"
    collision.mkdir(parents=True)
    sentinel = collision / "keep.txt"
    sentinel.write_text("existing", encoding="utf-8")

    tokens = iter([fixed_token, fixed_token, "b" * 32])
    monkeypatch.setattr(run_id_mod.secrets, "token_hex", lambda _n: next(tokens))

    run_id, run_dir = run_id_mod.reserve_run_dir(
        kind_root,
        node_id="gpu03",
        exp_slug="sft",
        moment=moment,
        max_retries=3,
        generated_slug=False,
    )
    assert run_id.endswith("-" + "b" * 32)
    assert run_dir.is_dir()
    assert sentinel.read_text(encoding="utf-8") == "existing"


def test_reserve_run_dir_exhausted_retries_raises_conflict_exit_2(tmp_path, monkeypatch):
    moment = datetime(2026, 12, 15, 9, 30, 12, tzinfo=timezone.utc)
    kind_root = tmp_path / "runs" / "official"
    fixed_token = "c" * 32
    collision = kind_root / f"20261215T093012Z-gpu03-sft-{fixed_token}"
    collision.mkdir(parents=True)
    (collision / "keep.txt").write_text("existing", encoding="utf-8")
    monkeypatch.setattr(run_id_mod.secrets, "token_hex", lambda _n: fixed_token)

    with pytest.raises(run_id_mod.RunIdConflictError) as exc_info:
        run_id_mod.reserve_run_dir(
            kind_root,
            node_id="gpu03",
            exp_slug="sft",
            moment=moment,
            max_retries=3,
            generated_slug=False,
        )
    assert exc_info.value.exit_code == 2
    assert (collision / "keep.txt").read_text(encoding="utf-8") == "existing"
    assert len(list(kind_root.iterdir())) == 1


def test_reserve_run_dir_concurrent_threads_are_unique(tmp_path):
    moment = datetime(2026, 12, 15, 9, 30, 12, tzinfo=timezone.utc)
    kind_root = tmp_path / "runs" / "smoke"
    results: list[tuple[str, str]] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            run_id, run_dir = run_id_mod.reserve_run_dir(
                kind_root,
                node_id="gpu03",
                exp_slug="sft",
                moment=moment,
                generated_slug=False,
            )
            with lock:
                results.append((run_id, str(run_dir)))
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert len(results) == 8
    run_ids = [item[0] for item in results]
    assert len(set(run_ids)) == 8
    for run_id, run_dir in results:
        assert run_id_mod.validate_run_id(run_id) == run_id
        assert Path(run_dir).is_dir()
        assert (kind_root / run_id).is_dir()
