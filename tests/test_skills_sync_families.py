"""tests/test_skills_sync_families.py — skills-sync Lean v2 插件技能布局校验单测。"""

from __future__ import annotations

from pathlib import Path
import pytest
import yaml


def _create_plugin_skill(
    root: Path,
    plugin: str,
    skill: str,
    *,
    fm_extra: str = "",
    metadata_extra: str = "",
    create_skill_md: bool = True,
    agents_openai: bool = False,
) -> Path:
    skill_dir = root / "plugins" / plugin / "skills" / skill
    skill_dir.mkdir(parents=True, exist_ok=True)
    if create_skill_md:
        content = (
            "---\n"
            f"name: {skill}\n"
            "description: Test skill description.\n"
            f"{fm_extra}"
            "metadata:\n"
            f"  plugin: {plugin}\n"
            "  version: \"1.0.0\"\n"
            f"{metadata_extra}"
            "---\n"
            f"# Content of {skill}\n"
        )
        (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")
    if agents_openai:
        oa = skill_dir / "agents" / "openai.yaml"
        oa.parent.mkdir(parents=True, exist_ok=True)
        oa.write_text("policy:\n  allow_implicit_invocation: false\n", encoding="utf-8")
    return skill_dir


def _manifest(skills_by_plugin: dict[str, list[str]]) -> dict:
    plugins = {}
    for plugin, skills in skills_by_plugin.items():
        plugins[plugin] = {
            "visibility": "private",
            "version": "1.0.0",
            "description": f"{plugin} desc",
            "skills": skills,
        }
    return {"plugins": plugins, "retired": ["thesis-writing", "diagram-ers"]}


class TestCheckSkills:
    def test_valid_plugin_skill_passes(self, skills_sync, tmp_path):
        manifest = _manifest({"task-hub": ["task-hub"]})
        _create_plugin_skill(tmp_path, "task-hub", "task-hub")
        assert skills_sync.check_skills(manifest, tmp_path) == []

    def test_real_repo_layout_consistent(self, skills_sync):
        manifest = skills_sync.load_manifest()
        assert skills_sync.check_skills(manifest, skills_sync.ROOT) == []

    def test_retired_skill_in_active_plugin_rejected(self, skills_sync, tmp_path):
        manifest = _manifest({"task-hub": ["thesis-writing"]})
        _create_plugin_skill(tmp_path, "task-hub", "thesis-writing")
        problems = skills_sync.check_skills(manifest, tmp_path)
        assert any("退役技能" in p for p in problems)

    def test_retired_directory_in_plugins_rejected(self, skills_sync, tmp_path):
        manifest = _manifest({"task-hub": ["task-hub"]})
        _create_plugin_skill(tmp_path, "task-hub", "task-hub")
        _create_plugin_skill(tmp_path, "task-hub", "thesis-writing")
        problems = skills_sync.check_skills(manifest, tmp_path)
        assert any("R05" in p and "thesis-writing" in p for p in problems)

    def test_missing_directory_and_missing_frontmatter(self, skills_sync, tmp_path):
        manifest = _manifest({"task-hub": ["task-hub", "ghost-skill"]})
        _create_plugin_skill(tmp_path, "task-hub", "task-hub", create_skill_md=False)
        problems = skills_sync.check_skills(manifest, tmp_path)
        assert any("目录缺失" in p and "ghost-skill" in p for p in problems)
        assert any("SKILL.md 缺失" in p for p in problems)

    def test_bad_frontmatter_and_legacy_markers(self, skills_sync, tmp_path):
        manifest = _manifest({"task-hub": ["task-hub"]})
        skill_dir = tmp_path / "plugins" / "task-hub" / "skills" / "task-hub"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\n: invalid: [yaml\n---\n", encoding="utf-8")
        problems = skills_sync.check_skills(manifest, tmp_path)
        assert any("frontmatter 缺失或 YAML 错误" in p for p in problems)

        _create_plugin_skill(
            tmp_path, "task-hub", "task-hub",
            fm_extra="disable-model-invocation: true\n",
            metadata_extra="  family: legacy\n  load-mode: manual\n",
            agents_openai=True,
        )
        problems2 = skills_sync.check_skills(manifest, tmp_path)
        text = "\n".join(problems2)
        assert "非规范顶层字段" in text
        assert "metadata.family" in text
        assert "metadata.load-mode" in text
        assert "agents/openai.yaml" in text

    def test_metadata_plugin_mismatch_and_unregistered_skill(self, skills_sync, tmp_path):
        manifest = _manifest({"task-hub": ["task-hub"]})
        skill_dir = _create_plugin_skill(tmp_path, "task-hub", "task-hub")
        md = skill_dir / "SKILL.md"
        md.write_text(md.read_text(encoding="utf-8").replace("plugin: task-hub", "plugin: agent-infra"), encoding="utf-8")
        _create_plugin_skill(tmp_path, "task-hub", "extra-skill")
        problems = skills_sync.check_skills(manifest, tmp_path)
        text = "\n".join(problems)
        assert "metadata.plugin 应为 task-hub" in text
        assert "未登记技能目录: extra-skill" in text

    def test_resolve_skill_sources_uses_plugin_paths(self, skills_sync, tmp_path):
        manifest = _manifest({"alpha": ["a-skill"], "beta": ["b-skill"]})
        sources = skills_sync.resolve_skill_sources(manifest, tmp_path)
        assert sources["a-skill"] == tmp_path / "plugins" / "alpha" / "skills" / "a-skill"
        assert sources["b-skill"] == tmp_path / "plugins" / "beta" / "skills" / "b-skill"

    def test_check_mode_does_not_require_master_win(self, skills_sync, tmp_path):
        """旧 Windows master_win UNC 依赖已移除；check 模式无需写权限。"""
        manifest = _manifest({"task-hub": ["task-hub"]})
        _create_plugin_skill(tmp_path, "task-hub", "task-hub")
        sources = skills_sync.resolve_skill_sources(manifest, tmp_path)
        farm = tmp_path / "farm"
        actions = skills_sync.sync_farm(str(farm), sources, tmp_path, check=True)
        assert any("农场目录缺失" in line for line in actions)
        assert not farm.exists()
