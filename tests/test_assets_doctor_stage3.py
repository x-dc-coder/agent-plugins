"""tests/test_assets_doctor_stage3.py — assets-doctor Lean v2 契约与巡检单测。"""

from __future__ import annotations

import argparse
from pathlib import Path
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


def _make_valid_tree(tmp_path: Path) -> Path:
    """构造满足 4 插件 / 5 技能 / 4 辅助目录 / 2 MCP / 10 CLI 的最小仓库树。"""
    (tmp_path / "agent-map.yaml").write_text(
        (ROOT / "agent-map.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "registry.yaml").write_text(
        (ROOT / "registry.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    manifest = yaml.safe_load((tmp_path / "agent-map.yaml").read_text(encoding="utf-8"))
    for plugin_id, cfg in manifest["plugins"].items():
        for skill in cfg["skills"]:
            skill_dir = tmp_path / "plugins" / plugin_id / "skills" / skill
            skill_dir.mkdir(parents=True, exist_ok=True)
            (skill_dir / "SKILL.md").write_text(
                "---\n"
                f"name: {skill}\n"
                "description: Test skill.\n"
                "license: MIT\n"
                "metadata:\n"
                f"  plugin: {plugin_id}\n"
                "  version: \"1.0.0\"\n"
                "  requires-bins: \"\"\n"
                "  related-skills: \"\"\n"
                "---\n"
                f"# {skill}\n",
                encoding="utf-8",
            )
        for helper in cfg.get("helper_dirs", []):
            scripts_root = tmp_path / "plugins" / plugin_id / "skills" / cfg["skills"][0] / "scripts"
            (scripts_root / helper).mkdir(parents=True, exist_ok=True)
    return tmp_path


class TestAssetsDoctorExitCodes:
    def test_exit_codes_semantic(self, assets_doctor):
        rep = assets_doctor.Report()
        rep.add("cli", "ok", "test-item", "All good")

        args_check = argparse.Namespace(check=True, strict=False, json=False, only=None, offline=True, deep=False)
        assert assets_doctor.render(rep, args_check, 0.0) == 0

        rep.add("cli", "warn", "warn-item", "Warning message")
        assert assets_doctor.render(rep, args_check, 0.0) == 1

        args_no_check = argparse.Namespace(check=False, strict=False, json=False, only=None, offline=True, deep=False)
        assert assets_doctor.render(rep, args_no_check, 0.0) == 0

        rep.add("farm", "crit", "crit-item", "Critical breach")
        assert assets_doctor.render(rep, args_check, 0.0) == 2
        assert assets_doctor.render(rep, args_no_check, 0.0) == 2


class TestAssetsDoctorContract:
    def test_valid_synthetic_tree_has_no_crit(self, assets_doctor, monkeypatch, tmp_path):
        root = _make_valid_tree(tmp_path)
        monkeypatch.setattr(assets_doctor, "ROOT", root)
        monkeypatch.setattr(assets_doctor, "AGENT_MAP", root / "agent-map.yaml")
        monkeypatch.setattr(assets_doctor, "REGISTRY", root / "registry.yaml")

        rep = assets_doctor.Report()
        assets_doctor.check_contract(rep)
        crits = [i["msg"] for i in rep.by("contract") if i["level"] == "crit"]
        assert crits == []

    def test_retired_skill_injection_is_rejected_r05(self, assets_doctor, monkeypatch, tmp_path):
        root = _make_valid_tree(tmp_path)
        retired_dir = root / "plugins" / "task-hub" / "skills" / "thesis-writing"
        retired_dir.mkdir(parents=True)
        (retired_dir / "SKILL.md").write_text(
            "---\nname: thesis-writing\ndescription: x\nmetadata:\n  plugin: task-hub\n  version: \"1\"\n---\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(assets_doctor, "ROOT", root)
        monkeypatch.setattr(assets_doctor, "AGENT_MAP", root / "agent-map.yaml")
        monkeypatch.setattr(assets_doctor, "REGISTRY", root / "registry.yaml")
        rep = assets_doctor.Report()
        assets_doctor.check_contract(rep)
        msgs = "\n".join(i["msg"] for i in rep.by("contract") if i["level"] == "crit")
        assert "R05" in msgs
        assert "thesis-writing" in msgs

    def test_mcp_policy_violation_r32(self, assets_doctor, monkeypatch, tmp_path):
        root = _make_valid_tree(tmp_path)
        data = yaml.safe_load((root / "agent-map.yaml").read_text(encoding="utf-8"))
        data["mcps"]["keenable"] = {"transport": "http", "url": "https://example.invalid/mcp"}
        (root / "agent-map.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        monkeypatch.setattr(assets_doctor, "ROOT", root)
        monkeypatch.setattr(assets_doctor, "AGENT_MAP", root / "agent-map.yaml")
        monkeypatch.setattr(assets_doctor, "REGISTRY", root / "registry.yaml")
        rep = assets_doctor.Report()
        assets_doctor.check_contract(rep)
        msgs = "\n".join(i["msg"] for i in rep.by("contract") if i["level"] == "crit")
        assert "R32" in msgs

    def test_cli_policy_violation_r37(self, assets_doctor, monkeypatch, tmp_path):
        root = _make_valid_tree(tmp_path)
        data = yaml.safe_load((root / "registry.yaml").read_text(encoding="utf-8"))
        data["cli"] = [entry for entry in data["cli"] if entry["name"] != "claude"]
        (root / "registry.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        monkeypatch.setattr(assets_doctor, "ROOT", root)
        monkeypatch.setattr(assets_doctor, "AGENT_MAP", root / "agent-map.yaml")
        monkeypatch.setattr(assets_doctor, "REGISTRY", root / "registry.yaml")
        rep = assets_doctor.Report()
        assets_doctor.check_contract(rep)
        msgs = "\n".join(i["msg"] for i in rep.by("contract") if i["level"] == "crit")
        assert "R37" in msgs

    def test_personal_path_violation_r18(self, assets_doctor, monkeypatch, tmp_path):
        root = _make_valid_tree(tmp_path)
        (root / "plugins" / "task-hub" / "README.md").write_text(
            "Run /home/dc/project/script.py\n", encoding="utf-8"
        )
        monkeypatch.setattr(assets_doctor, "ROOT", root)
        monkeypatch.setattr(assets_doctor, "AGENT_MAP", root / "agent-map.yaml")
        monkeypatch.setattr(assets_doctor, "REGISTRY", root / "registry.yaml")
        rep = assets_doctor.Report()
        assets_doctor.check_contract(rep)
        msgs = "\n".join(i["msg"] for i in rep.by("contract") if i["level"] == "crit")
        assert "R18" in msgs

    def test_sse_transport_is_rejected_r35(self, assets_doctor, monkeypatch, tmp_path):
        root = _make_valid_tree(tmp_path)
        data = yaml.safe_load((root / "agent-map.yaml").read_text(encoding="utf-8"))
        data["mcps"]["codegraph"]["transport"] = "sse"
        (root / "agent-map.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        monkeypatch.setattr(assets_doctor, "ROOT", root)
        monkeypatch.setattr(assets_doctor, "AGENT_MAP", root / "agent-map.yaml")
        monkeypatch.setattr(assets_doctor, "REGISTRY", root / "registry.yaml")
        rep = assets_doctor.Report()
        assets_doctor.check_contract(rep)
        msgs = "\n".join(i["msg"] for i in rep.by("contract") if i["level"] == "crit")
        assert "R35" in msgs


class TestAssetsDoctorFarm:
    def test_check_farm_detects_legacy_metadata_and_agents(self, assets_doctor, monkeypatch, tmp_path):
        root = tmp_path
        skill_dir = root / "plugins" / "task-hub" / "skills" / "task-hub"
        skill_dir.mkdir(parents=True)
        (skill_dir / "agents").mkdir()
        (skill_dir / "agents" / "openai.yaml").write_text("policy: {}\n", encoding="utf-8")
        (skill_dir / "SKILL.md").write_text(
            "---\nname: task-hub\ndescription: x\nmetadata:\n  plugin: task-hub\n  version: \"1\"\n  family: wrong\n  load-mode: manual\n---\n",
            encoding="utf-8",
        )
        agent_map = root / "agent-map.yaml"
        agent_map.write_text(
            yaml.safe_dump(
                {
                    "plugins": {
                        "task-hub": {
                            "visibility": "private",
                            "version": "1.0.0",
                            "description": "x",
                            "skills": ["task-hub"],
                        }
                    },
                    "retired": ["thesis-writing"],
                },
                allow_unicode=True,
            ),
            encoding="utf-8",
        )
        registry = root / "registry.yaml"
        registry.write_text("cli: []\nmcp: []\n", encoding="utf-8")
        monkeypatch.setattr(assets_doctor, "ROOT", root)
        monkeypatch.setattr(assets_doctor, "AGENT_MAP", agent_map)
        monkeypatch.setattr(assets_doctor, "REGISTRY", registry)

        rep = assets_doctor.Report()
        assets_doctor.check_farm(rep)
        msgs = "\n".join(i["msg"] for i in rep.by("farm") if i["level"] == "crit")
        assert "metadata.family" in msgs
        assert "metadata.load-mode" in msgs
        assert "agents/" in msgs


class TestAssetsDoctorMcpAndBundled:
    def test_grok_mcp_marker_broken_alarm(self, assets_doctor, monkeypatch, tmp_path):
        fake_home = tmp_path / "home"
        grok_dir = fake_home / ".grok"
        grok_dir.mkdir(parents=True)
        (grok_dir / "config.toml").write_text("# BEGIN dc-farm mcp\n[mcp_servers]\n", encoding="utf-8")
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        rep = assets_doctor.Report()
        assets_doctor.check_mcp(rep, reg={"mcp": []}, offline=True, deep=False)
        crit_msgs = [i["msg"] for i in rep.by("mcp") if i["level"] == "crit"]
        assert any("标记块单侧缺失（损坏）" in msg for msg in crit_msgs)

    def test_grok_bundled_skills_status_audit(self, assets_doctor, monkeypatch, tmp_path):
        fake_home = tmp_path / "home"
        grok_dir = fake_home / ".grok"
        bundled_skills_dir = grok_dir / "bundled" / "skills"
        bundled_skills_dir.mkdir(parents=True)
        for sname in ["docx", "create-skill", "pptx", "design", "code-review"]:
            (bundled_skills_dir / sname).mkdir()
        (grok_dir / "config.toml").write_text(
            '[skills]\ndisabled = ["docx", "create-skill", "pptx"]\n', encoding="utf-8"
        )
        monkeypatch.setattr(Path, "home", lambda: fake_home)
        reg = {
            "app_roots": [
                {
                    "name": "grok-bundled",
                    "location": str(bundled_skills_dir),
                    "count_baseline": {"dirs": 5},
                    "asserts": ["count_unchanged"],
                }
            ]
        }
        rep = assets_doctor.Report()
        assets_doctor.check_app_roots(rep, reg)
        ok_items = [i for i in rep.by("app_roots") if i["level"] == "ok" and i["name"] == "grok-bundled-status"]
        assert len(ok_items) == 1
        assert "2 启用, 3 禁用 (create-skill/docx/pptx)" in ok_items[0]["msg"]
