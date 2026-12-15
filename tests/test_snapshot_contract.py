"""tests/test_snapshot_contract.py — Lean v2 插件资产快照契约与 HTML 驾驶舱测试。"""

from __future__ import annotations

import json
from pathlib import Path
import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent

from snapshot import (
    build_snapshot,
    export_snapshot,
    render_html_dashboard,
    DEFAULT_SNAPSHOT_PATH,
    DEFAULT_HTML_PATH,
)


class DummyReport:
    """模拟 assets-doctor 的 Report 实例。"""

    def __init__(self, items=None, counts_dict=None):
        self.items = items or [
            {"group": "contract", "level": "warn", "name": "agent-infra", "msg": "测试告警", "hint": ""},
            {"group": "farm", "level": "ok", "name": "farm", "msg": "布局一致", "hint": ""},
        ]
        self._counts = counts_dict or {"crit": 0, "warn": 1, "ok": 20}

    def counts(self):
        return self._counts

    def by(self, group):
        return [i for i in self.items if i.get("group") == group]


class TestSnapshotContract:
    def test_default_paths_use_agent_plugins(self):
        assert DEFAULT_SNAPSHOT_PATH.as_posix().endswith("agent-plugins/skills-snapshot.json")
        assert "dc-skills" not in DEFAULT_SNAPSHOT_PATH.as_posix()
        assert DEFAULT_HTML_PATH.as_posix().endswith("skills-output/dashboard/skills-dashboard.html")

    def test_build_snapshot_plugin_aware_schema_and_fields(self):
        rep = DummyReport()
        doc = build_snapshot(rep, started=0.0, offline=True)

        assert doc["schema_version"] == 1
        meta = doc["meta"]
        assert meta["producer"] == "assets-doctor"
        assert meta["offline"] is True
        assert meta.get("product") == "agent-plugins"
        assert "generated_at" in meta
        assert "duration_ms" in meta
        assert "master_commit" in meta

        import yaml
        agent_map = yaml.safe_load((ROOT / "agent-map.yaml").read_text(encoding="utf-8"))
        expected_plugins = len(agent_map["plugins"])
        expected_skills = sum(len(cfg["skills"]) for cfg in agent_map["plugins"].values())
        expected_private = sum(1 for cfg in agent_map["plugins"].values() if cfg["visibility"] == "private")
        expected_public = sum(1 for cfg in agent_map["plugins"].values() if cfg["visibility"] == "public")

        summary = doc["summary"]
        assert summary["plugins_total"] == expected_plugins
        assert summary["skills_total"] == expected_skills
        assert summary["visibility"] == {"public": expected_public, "private": expected_private}
        assert summary["retired_total"] == 27
        assert summary["doctor"]["warn"] == 1

        plugins = doc["plugins"]
        assert len(plugins) == expected_plugins
        plugin_map = {p["name"]: p for p in plugins}
        assert plugin_map["diagram-drawing"]["visibility"] == "public"
        assert plugin_map["diagram-drawing"]["skills"] == ["diagram"]
        assert plugin_map["task-hub"]["visibility"] == "private"
        assert plugin_map["dsh-plugin-dev"]["skills"] == [
            "dsh-plugin-troubleshooting", "dsh-ui-optimization",
        ]

        skills = doc["skills"]
        assert len(skills) == expected_skills
        skill_map = {s["name"]: s for s in skills}
        assert {
            "diagram", "dsh-plugin-troubleshooting", "dsh-ui-optimization",
            "agent-infra", "task-hub",
        } <= set(skill_map)
        # 退役技能不得进入活跃健康统计
        assert "thesis-writing" not in skill_map
        assert "proxy-ops" not in skill_map
        assert skill_map["agent-infra"]["status"] == "warn"
        assert skill_map["agent-infra"]["plugin"] == "agent-infra"
        assert skill_map["agent-infra"]["visibility"] == "private"
        assert skill_map["diagram"]["visibility"] == "public"
        assert skill_map["diagram"]["status"] == "ok"
        assert "plugins/" in skill_map["diagram"]["path"]

    def test_export_snapshot_atomic(self, tmp_path):
        rep = DummyReport()
        doc = build_snapshot(rep, started=0.0, offline=True)
        target = tmp_path / "sub" / "skills-snapshot.json"
        exported = export_snapshot(doc, target)
        assert exported == target
        assert target.is_file()
        assert not list(tmp_path.glob("*.tmp.*"))
        loaded = json.loads(target.read_text(encoding="utf-8"))
        import yaml
        agent_map = yaml.safe_load((ROOT / "agent-map.yaml").read_text(encoding="utf-8"))
        expected_skills = sum(len(cfg["skills"]) for cfg in agent_map["plugins"].values())
        assert loaded["schema_version"] == 1
        assert loaded["summary"]["skills_total"] == expected_skills

    def test_render_html_dashboard_offline(self, tmp_path):
        rep = DummyReport()
        doc = build_snapshot(rep, started=0.0, offline=True)
        target = tmp_path / "skills-dashboard.html"
        rendered = render_html_dashboard(doc, target)
        assert rendered == target
        assert target.is_file()
        content = target.read_text(encoding="utf-8")
        assert "<!DOCTYPE html>" in content
        assert "agent-plugins" in content
        assert "dc-skills" not in content
        assert "diagram" in content
        assert "agent-infra" in content
        assert "src=\"http" not in content
        assert "href=\"http" not in content

    def test_assets_doctor_render_with_snapshot_and_html(self, assets_doctor, tmp_path):
        rep = DummyReport()
        import argparse
        snap_file = tmp_path / "custom-snap.json"
        html_file = tmp_path / "custom-dash.html"
        args = argparse.Namespace(
            check=True,
            strict=False,
            json=False,
            only=None,
            offline=True,
            deep=False,
            export_snapshot=True,
            snapshot_path=str(snap_file),
            html=True,
            html_path=str(html_file),
        )
        code = assets_doctor.render(rep, args, started=0.0)
        assert code == 1  # DummyReport 有 1 个 warn，--check 下返回 1
        assert snap_file.is_file()
        assert html_file.is_file()
        data = json.loads(snap_file.read_text(encoding="utf-8"))
        import yaml
        agent_map = yaml.safe_load((ROOT / "agent-map.yaml").read_text(encoding="utf-8"))
        assert data["schema_version"] == 1
        assert data["summary"]["plugins_total"] == len(agent_map["plugins"])
        html = html_file.read_text(encoding="utf-8")
        assert "agent-plugins" in html
        assert "dc-skills" not in html
