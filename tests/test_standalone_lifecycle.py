"""Standalone / incubating single-skill plugin lifecycle tests (R01/R05/R47)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent


def _load_plugin_catalog():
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

import validate as validator  # noqa: E402


@pytest.fixture
def exporter(load_script):
    return load_script("export-public.py", "export_public")


def _write_skill(root: Path, plugin: str, skill: str) -> Path:
    skill_root = root / "plugins" / plugin / "skills" / skill
    skill_root.mkdir(parents=True, exist_ok=True)
    skill_md = skill_root / "SKILL.md"
    skill_md.write_text(
        "---\n"
        f"name: {skill}\n"
        "description: Standalone lifecycle test skill.\n"
        "metadata:\n"
        f"  plugin: {plugin}\n"
        "  version: \"0.1.0\"\n"
        "---\n"
        f"# {skill}\n",
        encoding="utf-8",
    )
    return skill_md


def _build_repo(tmp_path: Path) -> Path:
    source = yaml.safe_load((ROOT / "agent-map.yaml").read_text(encoding="utf-8"))
    (tmp_path / "agent-map.yaml").write_text(
        yaml.safe_dump(source, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    for plugin_id, config in source["plugins"].items():
        plugin_root = tmp_path / "plugins" / plugin_id
        for skill in config["skills"]:
            _write_skill(tmp_path, plugin_id, skill)
        for helper in config.get("helper_dirs", []):
            scripts_root = plugin_root / "skills" / config["skills"][0] / "scripts"
            (scripts_root / helper).mkdir(parents=True, exist_ok=True)
    catalog.apply_outputs(tmp_path)
    assert validator.validate_plugins(tmp_path) == []
    return tmp_path


def _add_standalone(
    root: Path,
    skill: str = "adhoc-ops",
    *,
    visibility: str = "private",
    lifecycle: str = "incubating",
) -> None:
    map_path = root / "agent-map.yaml"
    data = yaml.safe_load(map_path.read_text(encoding="utf-8"))
    data["plugins"][skill] = {
        "visibility": visibility,
        "version": "0.1.0",
        "category": "standalone",
        "lifecycle": lifecycle,
        # 0012 P2：standalone 插件必须声明不等于 ID 的 displayName
        "displayName": "Adhoc Ops",
        "description": "Ad hoc standalone skill plugin.",
        "author": {"name": "x-dc"},
        "skills": [skill],
    }
    map_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    _write_skill(root, skill, skill)
    plugin_root = root / "plugins" / skill
    (plugin_root / "README.md").write_text(f"# {skill}\n", encoding="utf-8")
    (plugin_root / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")
    (plugin_root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    catalog.apply_outputs(root)


def test_validate_accepts_standalone_incubating_private_plugin(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _build_repo(tmp_path)
    _add_standalone(root, visibility="private", lifecycle="incubating")
    assert validator.validate_plugins(root) == []
    assert catalog.check_outputs(root) == []
    assert validator.main(["plugins", "--root", str(root), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is True


@pytest.mark.parametrize("lifecycle", ["incubating", "retiring"])
def test_validate_rejects_public_incubating_or_retiring_plugin(tmp_path: Path, lifecycle: str) -> None:
    root = _build_repo(tmp_path)
    _add_standalone(root, visibility="public", lifecycle=lifecycle)
    issues = validator.validate_plugins(root)
    assert any(
        issue["rule"] == "R01"
        and lifecycle in issue["message"]
        and "private" in issue["message"]
        for issue in issues
    )


def test_validate_rejects_unregistered_plugin_directory(tmp_path: Path) -> None:
    root = _build_repo(tmp_path)
    (root / "plugins" / "ghost-plugin").mkdir()
    issues = validator.validate_plugins(root)
    assert any(
        "未登记插件目录" in issue["message"] and "ghost-plugin" in issue["message"]
        for issue in issues
    )


def test_validate_rejects_retired_skill_reactivation(tmp_path: Path) -> None:
    root = _build_repo(tmp_path)
    map_path = root / "agent-map.yaml"
    data = yaml.safe_load(map_path.read_text(encoding="utf-8"))
    data["plugins"]["task-hub"]["skills"].append("thesis-writing")
    map_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    _write_skill(root, "task-hub", "thesis-writing")
    catalog.apply_outputs(root)
    issues = validator.validate_plugins(root)
    assert any(issue["rule"] == "R05" and "thesis-writing" in issue["message"] for issue in issues)


def test_export_public_isolates_dynamic_private_standalone(exporter, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    plugins_root = workspace / "plugins"
    shutil.copytree(
        ROOT / "plugins" / "diagram-drawing",
        plugins_root / "diagram-drawing",
        ignore=shutil.ignore_patterns("__pycache__", ".venv", ".pytest_cache"),
    )
    shutil.copy2(ROOT / "agent-map.yaml", workspace / "agent-map.yaml")
    map_path = workspace / "agent-map.yaml"
    data = yaml.safe_load(map_path.read_text(encoding="utf-8"))
    data["plugins"]["adhoc-lint"] = {
        "visibility": "private",
        "version": "0.1.0",
        "category": "standalone",
        "lifecycle": "incubating",
        "description": "Ad hoc standalone lint plugin.",
        "author": {"name": "x-dc"},
        "skills": ["adhoc-lint"],
    }
    map_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    # Private standalone trees may be unhealthy; exporter must isolate them dynamically.
    private_skill = plugins_root / "adhoc-lint" / "skills" / "adhoc-lint"
    private_skill.mkdir(parents=True)
    (private_skill / "SKILL.md").write_text("# adhoc-lint\n", encoding="utf-8")
    (plugins_root / "adhoc-lint" / "README.md").write_text(
        "ghp_" + "A" * 36 + "\n", encoding="utf-8"
    )

    plan = exporter.build_export(workspace)
    assert all("adhoc-lint" not in path for path in plan.files)
    assert any(path.startswith("plugins/diagram-drawing/") for path in plan.files)
    assert exporter.main(["--check"], root=workspace) == 0
    assert {"adhoc-lint", "dsh-plugin-dev", "agent-infra", "task-hub"} <= exporter._private_dependency_names(data)

    # R47 still enforced when an incubating standalone plugin tries to become public.
    data["plugins"]["adhoc-lint"]["visibility"] = "public"
    map_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    with pytest.raises(exporter.ExportError, match="R47"):
        exporter.build_export(workspace)


def test_new_skill_standalone_creates_valid_plugin_and_expands(
    tmp_path: Path, load_script, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _build_repo(tmp_path)
    new_skill = load_script("new_skill.py", "new_skill")
    monkeypatch.setattr(new_skill, "ROOT", root)
    monkeypatch.setattr(new_skill, "MANIFEST", root / "agent-map.yaml")

    new_skill.main([
        "adhoc-ops",
        "--standalone",
        "--desc",
        "Ad hoc operation helper for temporary workflows.",
        "--apply",
    ])

    plugin_root = root / "plugins" / "adhoc-ops"
    assert (plugin_root / "README.md").is_file()
    assert (plugin_root / "CHANGELOG.md").is_file()
    assert (plugin_root / "LICENSE").is_file()
    skill_md = plugin_root / "skills" / "adhoc-ops" / "SKILL.md"
    assert skill_md.is_file()
    skill_text = skill_md.read_text(encoding="utf-8")
    assert "plugin: adhoc-ops" in skill_text
    assert 'version: "0.1.0"' in skill_text

    data = yaml.safe_load((root / "agent-map.yaml").read_text(encoding="utf-8"))
    entry = data["plugins"]["adhoc-ops"]
    assert entry["visibility"] == "private"
    assert entry["category"] == "standalone"
    assert entry["lifecycle"] == "incubating"
    assert entry["skills"] == ["adhoc-ops"]
    assert catalog.check_outputs(root) == []
    assert validator.validate_plugins(root) == []

    # Expanding a former standalone plugin via --plugin keeps it valid.
    new_skill.main([
        "adhoc-extra",
        "--plugin",
        "adhoc-ops",
        "--desc",
        "Extra skill absorbed by the former standalone plugin.",
        "--apply",
    ])
    expanded = yaml.safe_load((root / "agent-map.yaml").read_text(encoding="utf-8"))
    assert expanded["plugins"]["adhoc-ops"]["skills"] == ["adhoc-ops", "adhoc-extra"]
    assert validator.validate_plugins(root) == []


def test_farm_model_rejects_invalid_lifecycle_and_public_incubating(farm_model) -> None:
    invalid = {
        "plugins": {
            "adhoc-ops": {
                "visibility": "private",
                "lifecycle": "bogus",
                "skills": ["adhoc-ops"],
            }
        },
        "retired": [],
    }
    with pytest.raises(farm_model.FarmModelError, match="lifecycle"):
        list(farm_model.iter_plugins(invalid))

    public_incubating = {
        "plugins": {
            "adhoc-ops": {
                "visibility": "public",
                "lifecycle": "incubating",
                "skills": ["adhoc-ops"],
            }
        },
        "retired": [],
    }
    with pytest.raises(farm_model.FarmModelError, match="private"):
        list(farm_model.iter_plugins(public_incubating))
