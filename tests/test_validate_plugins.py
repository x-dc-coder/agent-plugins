"""Plugin validator acceptance and rejection tests against isolated trees."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


def _load_plugin_catalog():
    """Load scripts/plugin-catalog.py, whose hyphenated filename is not importable by name."""
    cached = sys.modules.get("plugin_catalog")
    if cached is not None:
        return cached
    script_path = ROOT / "scripts" / "plugin-catalog.py"
    spec = importlib.util.spec_from_file_location("plugin_catalog", script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法为 {script_path} 创建 module spec")
    module = importlib.util.module_from_spec(spec)
    sys.modules["plugin_catalog"] = module
    spec.loader.exec_module(module)
    return module


catalog = _load_plugin_catalog()

import validate as validator  # noqa: E402  (validate.py lives in scripts/, added to sys.path by conftest)


@pytest.fixture
def valid_plugins(tmp_path: Path) -> Path:
    source = yaml.safe_load((ROOT / "agent-map.yaml").read_text(encoding="utf-8"))
    (tmp_path / "agent-map.yaml").write_text(
        yaml.safe_dump(source, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    for plugin_id, config in source["plugins"].items():
        plugin_root = tmp_path / "plugins" / plugin_id
        for skill in config["skills"]:
            skill_root = plugin_root / "skills" / skill
            skill_root.mkdir(parents=True)
            (skill_root / "SKILL.md").write_text(
                f"---\nname: {skill}\ndescription: Generate useful results.\n"
                f"metadata:\n  plugin: {plugin_id}\n  version: '1.0'\n---\n"
                f"# {skill}\n\nSee [helper](references/helper.md).\n",
                encoding="utf-8",
            )
            (skill_root / "references").mkdir()
            (skill_root / "references" / "helper.md").write_text("# Helper\n", encoding="utf-8")
        for helper in config.get("helper_dirs", []):
            (plugin_root / "skills" / "diagram" / "scripts" / helper).mkdir(parents=True)
    catalog.apply_outputs(tmp_path)
    assert validator.validate_plugins(tmp_path) == []
    return tmp_path


def _write_skill(root: Path, plugin: str, skill: str) -> Path:
    path = root / "plugins" / plugin / "skills" / skill / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        f"---\nname: {skill}\ndescription: Generate useful results.\n"
        f"metadata:\n  plugin: {plugin}\n  version: '1.0'\n---\n# Test\n",
        encoding="utf-8",
    )
    return path


def _update_manifest(root: Path, plugin: str, mutation) -> None:
    path = root / "plugins" / plugin / "plugin.json"
    data = json.loads(path.read_bytes())
    mutation(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _rules(root: Path) -> set[str]:
    return {issue["rule"] for issue in validator.validate_plugins(root)}


def test_valid_synthetic_tree_and_json_cli(valid_plugins: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert validator.main(["plugins", "--root", str(valid_plugins), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True
    assert result["errors"] == []


def test_retired_skill_is_rejected(valid_plugins: Path) -> None:
    _write_skill(valid_plugins, "task-hub", "thesis-writing")
    issues = validator.validate_plugins(valid_plugins)
    assert "R01" in {issue["rule"] for issue in issues}
    assert any("退役目录" in issue["message"] for issue in issues)


@pytest.mark.parametrize("retired", ["diagram-ers", "diagram-draft", "drawio-xml"])
def test_retired_diagram_directory_is_rejected(valid_plugins: Path, retired: str) -> None:
    (valid_plugins / "plugins" / "diagram-drawing" / "skills" / "diagram" / "scripts" / retired).mkdir()
    assert "R05" in _rules(valid_plugins)


def test_illegal_antigravity_field_is_rejected(valid_plugins: Path) -> None:
    _update_manifest(valid_plugins, "task-hub", lambda data: data.update(visibility="private"))
    assert "R10" in _rules(valid_plugins)


def test_agents_directory_is_rejected(valid_plugins: Path) -> None:
    (valid_plugins / "plugins" / "task-hub" / "agents").mkdir()
    assert "R09" in _rules(valid_plugins)


def test_forbidden_personal_path_is_rejected(valid_plugins: Path) -> None:
    (valid_plugins / "plugins" / "task-hub" / "README.md").write_text(
        "Run /home/dc/project/script.py\n", encoding="utf-8"
    )
    assert "R18" in _rules(valid_plugins)


def test_r14_frontmatter_whitelist_violation_is_rejected(valid_plugins: Path) -> None:
    skill = valid_plugins / "plugins" / "task-hub" / "skills" / "task-hub" / "SKILL.md"
    skill.write_text(
        skill.read_text(encoding="utf-8").replace("description:", "when_to_use: forbidden\ndescription:", 1),
        encoding="utf-8",
    )
    assert "R14" in _rules(valid_plugins)


def test_metadata_plugin_must_match_actual_plugin(valid_plugins: Path) -> None:
    skill = valid_plugins / "plugins" / "task-hub" / "skills" / "task-hub" / "SKILL.md"
    skill.write_text(
        skill.read_text(encoding="utf-8").replace("plugin: task-hub", "plugin: agent-infra"),
        encoding="utf-8",
    )
    assert "R15" in _rules(valid_plugins)


def test_claude_manifest_consistency_is_enforced(valid_plugins: Path) -> None:
    path = valid_plugins / "plugins" / "task-hub" / ".claude-plugin" / "plugin.json"
    data = json.loads(path.read_bytes())
    data["version"] = "9.0.0"
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")
    assert "R11" in _rules(valid_plugins)


def test_relative_link_must_resolve_inside_plugin(valid_plugins: Path) -> None:
    readme = valid_plugins / "plugins" / "task-hub" / "README.md"
    readme.write_text("[missing](references/missing.md)\n", encoding="utf-8")
    assert "R17" in _rules(valid_plugins)
    readme.write_text("[outside](../../agent-map.yaml)\n", encoding="utf-8")
    assert any("越出插件根" in issue["message"] for issue in validator.validate_plugins(valid_plugins))


def test_public_description_limit(valid_plugins: Path) -> None:
    skill = valid_plugins / "plugins" / "diagram-drawing" / "skills" / "diagram" / "SKILL.md"
    skill.write_text(
        f"---\nname: diagram\ndescription: {'x' * 501}\n"
        "metadata:\n  plugin: diagram-drawing\n  version: '1.0'\n---\n",
        encoding="utf-8",
    )
    assert "R14" in _rules(valid_plugins)


def test_helper_directory_cannot_contain_skill_document(valid_plugins: Path) -> None:
    helper = valid_plugins / "plugins" / "diagram-drawing" / "skills" / "diagram" / "scripts" / "diagram-er"
    (helper / "SKILL.md").write_text("# Helper\n", encoding="utf-8")
    assert "R03" in _rules(valid_plugins)


def test_invalid_tree_returns_nonzero_json(valid_plugins: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (valid_plugins / "plugins" / "task-hub" / "agents").mkdir()
    assert validator.main(["plugins", "--root", str(valid_plugins), "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False


def test_plugin_id_must_be_kebab_case(valid_plugins: Path) -> None:
    source = yaml.safe_load((valid_plugins / "agent-map.yaml").read_text(encoding="utf-8"))
    bad = dict(source["plugins"]["task-hub"])
    source["plugins"]["task_hub"] = bad
    del source["plugins"]["task-hub"]
    (valid_plugins / "agent-map.yaml").write_text(
        yaml.safe_dump(source, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    assert "NAM1" in _rules(valid_plugins)


def test_standalone_plugin_id_must_not_occupy_cli_name(valid_plugins: Path) -> None:
    source = yaml.safe_load((valid_plugins / "agent-map.yaml").read_text(encoding="utf-8"))
    config = dict(source["plugins"]["subagent-dispatch"])
    source["plugins"]["grok"] = config
    plugin_root = valid_plugins / "plugins" / "grok"
    for skill in config["skills"]:
        (plugin_root / "skills" / skill).mkdir(parents=True)
    (valid_plugins / "agent-map.yaml").write_text(
        yaml.safe_dump(source, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    # P2 数据源：registry.yaml 的 CLI 冻结清单（合成树需自带一份）
    (valid_plugins / "registry.yaml").write_text(
        "version: 1\ncli:\n  - name: grok\n    type: cli\n    bin: grok\n",
        encoding="utf-8",
    )
    assert "NAM2" in _rules(valid_plugins)


def test_standalone_brand_style_requires_display_name(valid_plugins: Path) -> None:
    source = yaml.safe_load((valid_plugins / "agent-map.yaml").read_text(encoding="utf-8"))
    entry = source["plugins"]["doc-craft"]
    assert entry.get("displayName"), "前置条件：doc-craft 必须配 displayName"
    del entry["displayName"]
    (valid_plugins / "agent-map.yaml").write_text(
        yaml.safe_dump(source, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    assert "NAM2" in _rules(valid_plugins)


def test_skill_name_must_not_occupy_other_plugin_id(valid_plugins: Path) -> None:
    source = yaml.safe_load((valid_plugins / "agent-map.yaml").read_text(encoding="utf-8"))
    source["plugins"]["task-hub"]["skills"] = ["task-hub", "agent-infra"]
    (valid_plugins / "plugins" / "task-hub" / "skills" / "agent-infra").mkdir()
    (valid_plugins / "agent-map.yaml").write_text(
        yaml.safe_dump(source, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    assert "NAM3" in _rules(valid_plugins)
