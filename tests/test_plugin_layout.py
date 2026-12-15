"""Slice B1 plugin layout and manifest invariants."""

from __future__ import annotations

from pathlib import Path
import re

import yaml

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib


ROOT = Path(__file__).resolve().parent.parent
PLUGINS_ROOT = ROOT / "plugins"

EXPECTED_PLUGINS = {
    "agent-infra",
    "diagram-drawing",
    "dsh-plugin-dev",
    "task-hub",
}
EXPECTED_SKILLS = {
    "diagram-drawing": {"diagram"},
    "dsh-plugin-dev": {"dsh-plugin-troubleshooting", "dsh-ui-optimization"},
    "agent-infra": {"agent-infra"},
    "task-hub": {"task-hub"},
}
EXPECTED_HELPERS = {
    "diagram-er",
    "diagram-module",
    "diagram-sequence",
    "diagram-usecase",
}
RETIRED_SKILLS = {
    "thesis-writing",
    "thesis-ref-check",
    "md-to-thesis-latex",
    "paper-metrics",
    "paper-reader",
    "design-ui",
    "design-diagram",
    "design-dataviz",
    "programming",
    "debugging",
    "git-master",
    "remove-ai-slops",
    "test-guardian",
    "codegraph-explore",
    "orca-orchestration",
    "unified-search",
    "kimi-webbridge",
    "vision-workflow",
    "drawio-xml",
    "unified-gateway",
    "agent-balances",
    "db-skill",
    "word-extractor",
    "wsl-windows-bridge",
    "proxy-ops",
    "cloudreve-storage",
    "dc-skill-creator",
}
RETIRED_DIAGRAM_DIRS = {"diagram-ers", "diagram-draft", "drawio-xml"}
EXPECTED_MCPS = {"codegraph", "context7", "exp-contract-ledger"}
EXPECTED_CLIS = {
    "uv",
    "node",
    "git",
    "gh",
    "mmdc",
    "graph-easy",
    "codegraph",
    "grok",
    "codex",
    "claude",
}
RETIRED_MCPS = {
    "keenable",
    "vision",
    "browser",
    "zai-web-search",
    "zai-vision",
    "github",
    "tasks",
}
RETIRED_CLIS = {
    "keenable",
    "lark-cli",
    "dsh",
    "orca-ide",
    "zcode",
    "xelatex",
    "officecli",
    "mysql",
}
EXPECTED_PLUGIN_METADATA = {
    "diagram-drawing": {
        "visibility": "public",
        "version": "1.0.0",
        "category": "drawing",
        "description": "Generate and validate ER, module, sequence, and use case diagrams.",
        "author": {"name": "x-dc"},
        "homepage": "https://github.com/example/agent-plugins-public",
        "repository": "https://github.com/example/agent-plugins-public.git",
        "skills": ["diagram"],
        "helper_dirs": ["diagram-er", "diagram-module", "diagram-sequence", "diagram-usecase"],
    },
    "dsh-plugin-dev": {
        "visibility": "private",
        "version": "1.0.0",
        "category": "dsh",
        "description": "DSH plugin troubleshooting and UI optimization skills.",
        "author": {"name": "x-dc"},
        "skills": ["dsh-plugin-troubleshooting", "dsh-ui-optimization"],
    },
    "agent-infra": {
        "visibility": "private",
        "version": "1.0.0",
        "category": "infra",
        "description": "Agent infrastructure management and gateway diagnostics.",
        "author": {"name": "x-dc"},
        "skills": ["agent-infra"],
    },
    "task-hub": {
        "visibility": "private",
        "version": "1.0.0",
        "category": "productivity",
        "description": "Personal task hub and cross-session task management.",
        "author": {"name": "x-dc"},
        "skills": ["task-hub"],
    },
}


def load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as stream:
        data = yaml.safe_load(stream)
    assert isinstance(data, dict)
    return data


def test_exact_plugin_and_active_skill_layout() -> None:
    agent_map = load_yaml(ROOT / "agent-map.yaml")
    configured_plugins = agent_map["plugins"]
    plugin_dirs = {path.name for path in PLUGINS_ROOT.iterdir() if path.is_dir()}
    assert EXPECTED_PLUGINS <= plugin_dirs
    assert EXPECTED_PLUGINS <= set(configured_plugins)
    assert plugin_dirs <= set(configured_plugins)
    # 切片 1 仅完成 exp-contract 注册，插件目录与生成物由切片 2 落盘。
    assert set(configured_plugins) - plugin_dirs <= {"exp-contract"}

    skill_files = sorted(PLUGINS_ROOT.glob("*/skills/*/SKILL.md"))
    actual_skills: dict[str, set[str]] = {}
    for skill_file in skill_files:
        plugin_name = skill_file.relative_to(PLUGINS_ROOT).parts[0]
        actual_skills.setdefault(plugin_name, set()).add(skill_file.parent.name)
    for core_plugin, core_skills in EXPECTED_SKILLS.items():
        assert actual_skills.get(core_plugin) == core_skills
    assert actual_skills == {
        plugin_id: set(config["skills"])
        for plugin_id, config in configured_plugins.items()
        if plugin_id in plugin_dirs
    }
    assert configured_plugins["exp-contract"]["skills"] == ["exp-contract", "swanlab-sync"]


def test_diagram_helpers_are_exact_directories_without_skill_documents() -> None:
    scripts_root = PLUGINS_ROOT / "diagram-drawing" / "skills" / "diagram" / "scripts"
    helper_dirs = {path.name for path in scripts_root.iterdir() if path.is_dir()}
    assert helper_dirs == EXPECTED_HELPERS
    for helper_name in EXPECTED_HELPERS:
        assert not list((scripts_root / helper_name).rglob("SKILL.md"))


def test_plugins_contain_no_agents_directories() -> None:
    assert not [path for path in PLUGINS_ROOT.rglob("agents") if path.is_dir()]


def test_retired_skills_and_diagram_directories_are_absent_from_active_layout() -> None:
    root_entries = {path.name for path in ROOT.iterdir()}
    plugin_entries = {path.name for path in PLUGINS_ROOT.rglob("*")}
    for retired_name in RETIRED_SKILLS | RETIRED_DIAGRAM_DIRS:
        assert retired_name not in root_entries
        assert retired_name not in plugin_entries


def test_agent_map_plugin_retirement_and_mcp_invariants() -> None:
    agent_map = load_yaml(ROOT / "agent-map.yaml")
    plugins = agent_map["plugins"]
    assert EXPECTED_PLUGINS <= set(plugins)
    for core_id, core_meta in EXPECTED_PLUGIN_METADATA.items():
        assert plugins[core_id] == core_meta
    for plugin_id, meta in plugins.items():
        if plugin_id not in EXPECTED_PLUGINS:
            assert meta.get("visibility") == "private"
            assert meta.get("lifecycle", "active") in {"incubating", "active", "retiring"}

    active_skills = {skill for plugin in plugins.values() for skill in plugin["skills"]}
    assert {s for skills in EXPECTED_SKILLS.values() for s in skills} <= active_skills
    assert not active_skills & RETIRED_SKILLS

    retired = agent_map["retired"]
    assert len(retired) == 27
    assert set(retired) == RETIRED_SKILLS
    assert len(retired) == len(set(retired))
    assert agent_map["retired_diagram_helpers"] == ["diagram-ers", "diagram-draft"]

    mcps = agent_map["mcps"]
    assert set(mcps) == EXPECTED_MCPS
    assert len(mcps) == 3
    assert mcps["codegraph"] == {
        "scope": "global_temporary",
        "transport": "stdio",
        "command": "codegraph",
        "args": ["serve", "--mcp"],
        "plugin": None,
    }
    assert mcps["context7"] == {
        "managed_by": "official_marketplace",
        "plugin": None,
    }
    ledger = mcps["exp-contract-ledger"]
    assert ledger["scope"] == "plugin"
    assert ledger["plugin"] == "exp-contract"
    assert ledger["transport"] == "stdio"
    assert ledger["managed"] is False
    exp_contract = plugins["exp-contract"]
    assert exp_contract["visibility"] == "private"
    assert exp_contract["category"] == "standalone"
    assert exp_contract["lifecycle"] == "incubating"
    assert exp_contract["skills"] == ["exp-contract", "swanlab-sync"]


def test_registry_contains_only_expected_clis_and_mcps() -> None:
    registry = load_yaml(ROOT / "registry.yaml")
    clis = registry["cli"]
    mcp_entries = registry["mcp"]

    cli_names = [entry["name"] for entry in clis]
    mcp_names = [entry["name"] for entry in mcp_entries]
    assert len(clis) == 10
    assert len(cli_names) == len(set(cli_names))
    assert set(cli_names) == EXPECTED_CLIS
    assert len(mcp_entries) == 3
    assert len(mcp_names) == len(set(mcp_names))
    assert set(mcp_names) == EXPECTED_MCPS
    assert not set(cli_names) & RETIRED_CLIS
    assert not set(mcp_names) & RETIRED_MCPS


def test_governance_manifests_do_not_contain_personal_paths() -> None:
    for filename in ("agent-map.yaml", "registry.yaml"):
        text = (ROOT / filename).read_text(encoding="utf-8")
        assert "/home/" not in text.lower()
        assert "//wsl.localhost/" not in text.lower()
        assert re.search(r"(?<![A-Za-z])[A-Za-z]:[\\/]", text) is None


def test_root_pyproject_uses_agent_plugins_test_layout() -> None:
    with (ROOT / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)
    assert project["project"]["name"] == "agent-plugins"
    assert project["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]
    dependencies = project["project"]["dependencies"]
    assert not any(dependency.lower().startswith("jieba") for dependency in dependencies)
    pytest_options = project["tool"]["pytest"]["ini_options"]
    assert not set(pytest_options["testpaths"]) & {
        "word-extractor/scripts",
        "paper-metrics/scripts",
        "thesis-writing/scripts",
        "unified-search/scripts",
        "cloudreve-storage/scripts",
    }
