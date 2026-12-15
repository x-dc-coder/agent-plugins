"""Tests for assets-doctor（Lean v2 契约与只读巡检）。

跑法：uv run python -m pytest scripts/test_assets_doctor.py -q
（注：需 import 无扩展名脚本，用 importlib 按路径加载。）
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOCTOR = ROOT / "scripts" / "assets-doctor"


def _load():
    from importlib.machinery import SourceFileLoader
    loader = SourceFileLoader("assets_doctor_test", str(DOCTOR))
    spec = importlib.util.spec_from_loader("assets_doctor_test", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(DOCTOR), *args],
                          capture_output=True, text=True, cwd=ROOT, timeout=120)


class TestModes:
    def test_json_schema_offline(self) -> None:
        r = run("--json", "--offline")
        data = json.loads(r.stdout)
        assert set(data) >= {"counts", "items", "exit"}
        assert set(data["counts"]) >= {"ok", "warn", "crit"}
        for item in data["items"]:
            assert set(item) >= {"group", "level", "name", "msg"}

    def test_check_exit_semantics(self) -> None:
        mod = _load()
        rep = mod.Report()
        rep.add("cli", "ok", "x", "ok")
        args = argparse.Namespace(check=True, strict=False, json=False, only=None,
                                  offline=True, deep=False)
        assert mod.render(rep, args, 0.0) == 0
        rep.add("cli", "warn", "y", "warn")
        assert mod.render(rep, args, 0.0) == 1
        rep.add("cli", "crit", "z", "crit")
        assert mod.render(rep, args, 0.0) == 2
        args.check = False
        assert mod.render(rep, args, 0.0) == 2

    def test_real_machine_check_exit(self) -> None:
        r = run("--json", "--check", "--offline")
        data = json.loads(r.stdout)
        assert r.returncode == data["exit"]

    def test_strict_is_not_worse_than_check(self) -> None:
        a, b = run("--check", "--offline"), run("--check", "--strict", "--offline")
        assert b.returncode >= a.returncode

    def test_only_limits_groups(self) -> None:
        r = run("--json", "--only", "landing", "--offline")
        data = json.loads(r.stdout)
        assert {i["group"] for i in data["items"]} <= {"landing", "app_roots"}

    def test_offline_runs(self) -> None:
        r = run("--offline")
        assert r.returncode in (0, 1)
        assert "assets-doctor" in r.stdout


class TestNoKeyLeakage:
    def test_no_secrets_in_output(self) -> None:
        for args in (["--json", "--offline"], ["--offline"]):
            out = run(*args).stdout
            assert "sk-" not in out
            assert not re.search(r"[A-Za-z0-9]{32,}", out), "疑似密钥泄漏"


class TestLeanV2Policy:
    def test_forbidden_sse_helper(self) -> None:
        mod = _load()
        assert mod._forbidden_sse({"transport": "stdio"}) == []
        assert mod._forbidden_sse({"transport": "sse"})
        assert mod._forbidden_sse({"type": "sse"})
        assert mod._forbidden_sse({"serverUrl": "https://example.invalid"})
        assert mod._forbidden_sse({"url": "https://example.invalid/sse"})

    def test_contract_real_repo_no_crit(self) -> None:
        mod = _load()
        rep = mod.Report()
        mod.check_contract(rep)
        crits = [i for i in rep.items if i["level"] == "crit"]
        assert crits == [], crits

    def test_farm_real_repo_no_crit(self) -> None:
        mod = _load()
        rep = mod.Report()
        mod.check_farm(rep)
        crits = [i for i in rep.items if i["level"] == "crit"]
        assert crits == [], crits


class TestReadOnly:
    def test_no_repo_mutation(self) -> None:
        before = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"],
                                capture_output=True, text=True).stdout
        run("--offline", "--check")
        after = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"],
                               capture_output=True, text=True).stdout
        assert before == after
