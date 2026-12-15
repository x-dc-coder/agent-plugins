"""tests/test_family_load_mode.py — Lean v2 插件技能模型与遗留标记清理单测。"""

from __future__ import annotations

from pathlib import Path
import yaml
import pytest


class TestPluginModel:
    def test_iter_skills_resolves_plugin_paths(self, farm_model, tmp_path):
        manifest = {
            "plugins": {
                "zeta-plugin": {
                    "visibility": "private",
                    "version": "1.0.0",
                    "description": "Zeta",
                    "skills": ["zeta-skill"],
                },
                "alpha-plugin": {
                    "visibility": "public",
                    "version": "2.0.0",
                    "description": "Alpha",
                    "skills": ["alpha-skill", "alpha-extra"],
                },
            },
            "retired": ["retired-skill"],
        }
        specs = list(farm_model.iter_skills(manifest, root=tmp_path))
        names = [s.name for s in specs]
        assert names == ["alpha-skill", "alpha-extra", "zeta-skill"]
        by_name = {s.name: s for s in specs}
        assert by_name["alpha-skill"].plugin == "alpha-plugin"
        assert by_name["alpha-skill"].visibility == "public"
        assert by_name["alpha-skill"].version == "2.0.0"
        assert by_name["alpha-skill"].skill_path == (
            tmp_path / "plugins" / "alpha-plugin" / "skills" / "alpha-skill"
        )
        assert farm_model.resolve_skill_path("zeta-plugin", "zeta-skill", tmp_path).as_posix().endswith(
            "plugins/zeta-plugin/skills/zeta-skill"
        )
        # 兼容旧助手名
        assert [s.name for s in farm_model.iter_members(manifest, root=tmp_path)] == names

    def test_real_agent_map_has_four_plugins_five_skills(self, farm_model):
        manifest = farm_model.load_manifest(Path(__file__).resolve().parent.parent)
        plugins = list(farm_model.iter_plugins(manifest))
        skills = list(farm_model.iter_skills(manifest))
        expected_core = {"diagram-drawing", "dsh-plugin-dev", "agent-infra", "task-hub"}
        assert len(plugins) == len(manifest["plugins"])
        assert len(skills) == sum(len(cfg["skills"]) for cfg in manifest["plugins"].values())
        assert expected_core <= {p.plugin_id for p in plugins}
        assert all(
            p.visibility == "private"
            for p in plugins
            if p.plugin_id not in expected_core
        )
        assert all(len(p.skills) >= 1 for p in plugins)
        assert all("plugins" in s.skill_path.parts for s in skills)

    def test_retired_skill_rejected_in_active_plugin(self, farm_model, tmp_path):
        manifest = {
            "plugins": {
                "task-hub": {
                    "visibility": "private",
                    "version": "1.0.0",
                    "description": "Task hub",
                    "skills": ["thesis-writing"],
                }
            },
            "retired": ["thesis-writing"],
        }
        with pytest.raises(farm_model.FarmModelError, match="退役技能"):
            list(farm_model.iter_skills(manifest, root=tmp_path))

    def test_duplicate_skill_across_plugins_rejected(self, farm_model, tmp_path):
        manifest = {
            "plugins": {
                "one": {"visibility": "private", "version": "1", "description": "1", "skills": ["shared"]},
                "two": {"visibility": "private", "version": "1", "description": "2", "skills": ["shared"]},
            },
            "retired": [],
        }
        with pytest.raises(farm_model.FarmModelError, match="重复技能"):
            list(farm_model.iter_skills(manifest, root=tmp_path))

    def test_plugin_requires_nonempty_skills_and_no_dc_prefix(self, farm_model, tmp_path):
        empty = {"plugins": {"task-hub": {"skills": []}}, "retired": []}
        with pytest.raises(farm_model.FarmModelError, match="非空列表"):
            list(farm_model.iter_plugins(empty, root=tmp_path))
        prefixed = {"plugins": {"dc-test": {"skills": ["x"]}}, "retired": []}
        with pytest.raises(farm_model.FarmModelError, match="dc-"):
            list(farm_model.iter_plugins(prefixed, root=tmp_path))


class TestLegacyCleanup:
    def test_apply_skill_never_generates_agents_and_cleans_legacy_markers(self, family_apply, farm_model, tmp_path):
        skill_dir = tmp_path / "standalone-ops"
        skill_dir.mkdir(parents=True)
        agents_dir = skill_dir / "agents"
        agents_dir.mkdir()
        (agents_dir / "openai.yaml").write_text(
            "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8"
        )
        skill_md = skill_dir / "SKILL.md"
        skill_md.write_text(
            "---\n"
            "name: standalone-ops\n"
            "description: Legacy skill.\n"
            "metadata:\n"
            "  plugin: task-hub\n"
            "  version: \"1.0.0\"\n"
            "  family: oldfam\n"
            "  role: member\n"
            "  load-mode: manual\n"
            "disable-model-invocation: true\n"
            "---\n"
            "# Body\n",
            encoding="utf-8",
        )
        spec = farm_model.SkillLoadSpec(
            name="standalone-ops",
            plugin="task-hub",
            visibility="private",
            version="1.0.0",
            skill_path=skill_dir,
        )

        changed, logs = family_apply.apply_skill(spec, apply=True)
        assert changed == 1
        assert not (skill_dir / "agents" / "openai.yaml").exists()
        assert not (skill_dir / "agents").exists()

        new_text = skill_md.read_text(encoding="utf-8")
        fm_txt, _, _ = family_apply.split_frontmatter(new_text)
        fm = yaml.safe_load(fm_txt)
        meta = fm.get("metadata", {})
        assert meta.get("plugin") == "task-hub"
        assert meta.get("version") == "1.0.0"
        assert "family" not in meta
        assert "role" not in meta
        assert "load-mode" not in meta
        assert "disable-model-invocation" not in fm

    def test_clean_skill_is_noop(self, family_apply, farm_model, tmp_path):
        skill_dir = tmp_path / "clean-skill"
        skill_dir.mkdir(parents=True)
        skill_md = skill_dir / "SKILL.md"
        skill_md.write_text(
            "---\nname: clean-skill\ndescription: Clean.\nmetadata:\n  plugin: task-hub\n  version: \"1.0.0\"\n---\n# Body\n",
            encoding="utf-8",
        )
        spec = farm_model.SkillLoadSpec(
            name="clean-skill", plugin="task-hub", visibility="private", version="1.0.0", skill_path=skill_dir
        )
        changed, _logs = family_apply.apply_skill(spec, apply=True)
        assert changed == 0
        assert not (skill_dir / "agents").exists()
        assert skill_md.read_text(encoding="utf-8").startswith("---\nname: clean-skill")
