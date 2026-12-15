"""Deterministic cross-platform manifest generation contracts (R02, R06, R10-R12, R56)."""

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


@pytest.fixture
def synthetic_root(tmp_path: Path) -> Path:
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
                f"---\nname: {skill}\ndescription: Test skill.\n"
                f"metadata:\n  plugin: {plugin_id}\n  version: '1.0'\n---\n",
                encoding="utf-8",
            )
        for helper in config.get("helper_dirs", []):
            (plugin_root / "skills" / "diagram" / "scripts" / helper).mkdir(parents=True)
    catalog.apply_outputs(tmp_path)
    return tmp_path


def test_antigravity_manifests_use_strict_ten_field_whitelist(synthetic_root: Path) -> None:
    agent_map = catalog.load_agent_map(synthetic_root)
    outputs = catalog.build_outputs(synthetic_root)
    antigravity_paths = [path for path in outputs if path.name == "plugin.json" and path.parent.name != ".claude-plugin"]
    assert len(antigravity_paths) == len(agent_map["plugins"])
    base_fields = {"name", "description", "version", "author"}
    optional_fields = set(catalog.ANTIGRAVITY_FIELDS) - base_fields
    for path in antigravity_paths:
        manifest = json.loads(path.read_bytes())
        assert set(manifest) <= set(catalog.ANTIGRAVITY_FIELDS)
        plugin_cfg = agent_map["plugins"][path.parent.name]
        expected = base_fields | (optional_fields & set(plugin_cfg))
        assert set(manifest) == expected
        assert manifest["name"] == path.parent.name


def test_generator_rejects_extra_antigravity_field() -> None:
    with pytest.raises(ValueError, match="visibility"):
        catalog.build_antigravity_manifest(
            "diagram-drawing",
            {"description": "Draw diagrams.", "version": "1.0.0", "visibility": "public"},
        )


def test_claude_and_antigravity_metadata_are_consistent(synthetic_root: Path) -> None:
    agent_map = catalog.load_agent_map(synthetic_root)
    outputs = catalog.build_outputs(synthetic_root)
    for plugin_id in agent_map["plugins"]:
        plugin_root = synthetic_root / "plugins" / plugin_id
        antigravity = json.loads((plugin_root / "plugin.json").read_bytes())
        claude = json.loads((plugin_root / ".claude-plugin" / "plugin.json").read_bytes())
        assert {key: claude[key] for key in catalog.SHARED_FIELDS if key in claude} == {
            key: antigravity[key] for key in catalog.SHARED_FIELDS if key in antigravity
        }
        assert "skills" not in claude
        assert "strict" not in claude
    assert len(outputs) == len(agent_map["plugins"]) * 2 + 2


def test_optional_claude_components_require_files_on_disk(synthetic_root: Path) -> None:
    plugin_root = synthetic_root / "plugins" / "task-hub"
    config = catalog.load_agent_map(synthetic_root)["plugins"]["task-hub"]
    assert "hooks" not in catalog.build_claude_manifest("task-hub", config, plugin_root)
    assert "mcpServers" not in catalog.build_claude_manifest("task-hub", config, plugin_root)
    (plugin_root / "hooks").mkdir()
    (plugin_root / "hooks" / "hooks.json").write_text("{}\n", encoding="utf-8")
    (plugin_root / "mcp_config.json").write_text("{}\n", encoding="utf-8")
    claude = catalog.build_claude_manifest("task-hub", config, plugin_root)
    assert claude["hooks"] == "./hooks/hooks.json"
    assert claude["mcpServers"] == "./mcp_config.json"


def test_marketplace_and_antigravity_registration(synthetic_root: Path) -> None:
    agent_map = catalog.load_agent_map(synthetic_root)
    marketplace = json.loads((synthetic_root / ".claude-plugin" / "marketplace.json").read_bytes())
    assert marketplace["name"] == "agent-plugins"
    assert marketplace["owner"] == {"name": "x-dc"}
    assert len(marketplace["plugins"]) == len(agent_map["plugins"])
    for entry in marketplace["plugins"]:
        assert set(entry) == {"name", "source", "description", "version", "category", "strict"}
        assert entry["source"] == f"./plugins/{entry['name']}"
        assert entry["strict"] is True
    registration = json.loads((synthetic_root / ".agents" / "plugins.json").read_bytes())
    assert registration == {"entries": [{"path": "./plugins"}]}


def test_public_only_filters_to_diagram_drawing(synthetic_root: Path) -> None:
    outputs = catalog.build_outputs(synthetic_root, public_only=True)
    assert len(outputs) == 4
    marketplace = json.loads(outputs[synthetic_root / ".claude-plugin" / "marketplace.json"])
    assert [entry["name"] for entry in marketplace["plugins"]] == ["diagram-drawing"]
    assert marketplace["plugins"][0]["source"] == "./plugins/diagram-drawing"
    assert marketplace["plugins"][0]["strict"] is True


def test_check_detects_byte_drift_and_cli_returns_nonzero(
    synthetic_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert catalog.check_outputs(synthetic_root) == []
    manifest = synthetic_root / "plugins" / "task-hub" / "plugin.json"
    manifest.write_bytes(manifest.read_bytes() + b"\n")
    assert catalog.check_outputs(synthetic_root) == [manifest]
    assert catalog.main(["--root", str(synthetic_root), "--check"]) == 1
    assert "漂移" in capsys.readouterr().out


def test_check_detects_missing_generated_file(synthetic_root: Path) -> None:
    manifest = synthetic_root / "plugins" / "task-hub" / "plugin.json"
    manifest.unlink()
    assert catalog.check_outputs(synthetic_root) == [manifest]


def test_apply_is_idempotent_and_cli_check_passes(
    synthetic_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns)
              for path in catalog.build_outputs(synthetic_root)}
    assert catalog.apply_outputs(synthetic_root) == []
    assert catalog.main(["--root", str(synthetic_root), "--apply"]) == 0
    for path, (content, modified) in before.items():
        assert path.read_bytes() == content
        assert path.stat().st_mtime_ns == modified
    assert catalog.main(["--root", str(synthetic_root), "--check"]) == 0
    assert "逐字节一致" in capsys.readouterr().out
    assert b"\r\n" not in b"".join(content for content, _ in before.values())


def test_committed_generated_files_match_source_of_truth() -> None:
    assert catalog.check_outputs(ROOT) == []
