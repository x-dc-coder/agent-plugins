"""Offline contract tests for the wp-formatter plugin (pure-CLI source package)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
PYPROJECT = PLUGIN_ROOT / "pyproject.toml"
CLI_SOURCE = PLUGIN_ROOT / "src" / "formatter" / "cli.py"
SKILL_MD = PLUGIN_ROOT / "skills" / "wp-formatter" / "SKILL.md"

EXPECTED_FRONTMATTER = {"name", "description", "license", "compatibility", "metadata"}
EXPECTED_COMPATIBILITY = (
    "Requires Python >= 3.12 and uv "
    "(optional Windows Word COM / Pandoc / Poppler for full mode)."
)
NEW_CLI_COMMANDS = {
    "doctor",
    "init",
    "schema-list",
    "schema-validate",
    "recover",
    "spec-list",
    "spec-get",
    "spec-export",
    "version-list",
    "version-show",
    "version-fork",
    "version-restore",
    "bootstrap",
    "inspect",
    "lint",
    "fix-preview",
    "fix-apply",
    "verify",
    "review-attach",
    "review-extract",
    "review-resolve",
    "template-extract",
    "template-confirm",
    "visual-verify",
    "escape-request",
    "escape-status",
}
TEXT_SUFFIXES = {".md", ".json", ".toml", ".py", ".txt", ".ps1", ".yaml", ".yml"}
SKIP_PARTS = {"__pycache__", ".pytest_cache", ".git", ".venv"}


def _read_skill_text() -> str:
    return SKILL_MD.read_text(encoding="utf-8-sig")


def _split_frontmatter(text: str) -> dict:
    match = re.match(r"^---\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)", text)
    assert match is not None, "SKILL.md 缺少 YAML frontmatter"
    frontmatter = yaml.safe_load(match.group(1))
    assert isinstance(frontmatter, dict)
    return frontmatter


def test_source_package_declares_cli_entry_point_and_subcommands() -> None:
    assert PYPROJECT.is_file(), f"缺少插件根 pyproject.toml: {PYPROJECT}"
    assert CLI_SOURCE.is_file(), f"缺少本地 CLI 源码: {CLI_SOURCE}"
    config = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    scripts = config.get("project", {}).get("scripts", {})
    assert scripts.get("wp-formatter") == "formatter.cli:main"
    assert "formatter-mcp" not in scripts

    cli_source = CLI_SOURCE.read_text(encoding="utf-8")
    for command in sorted(NEW_CLI_COMMANDS):
        assert f'"{command}"' in cli_source, f"CLI 源码缺少子命令声明: {command}"


def test_skill_frontmatter_and_line_limit() -> None:
    text = _read_skill_text()
    assert len(text.splitlines()) <= 400
    frontmatter = _split_frontmatter(text)
    assert set(frontmatter) == EXPECTED_FRONTMATTER
    assert frontmatter["name"] == "wp-formatter"
    description = frontmatter["description"]
    assert isinstance(description, str) and 0 < len(description) <= 1024
    assert "wp-formatter" in description
    assert "Use when" in description
    assert "当用户" in description
    assert frontmatter["license"] == "MIT"
    assert frontmatter["compatibility"] == EXPECTED_COMPATIBILITY
    metadata = frontmatter["metadata"]
    assert isinstance(metadata, dict)
    assert all(isinstance(key, str) and isinstance(value, str) for key, value in metadata.items())
    assert metadata["plugin"] == "wp-formatter"
    assert metadata["version"] == "0.2.0"
    assert metadata["requires-bins"] == "uv"
    assert metadata["related-skills"] == ""


def test_no_mcp_config_or_legacy_layout() -> None:
    assert not (PLUGIN_ROOT / "mcp_config.json").exists()
    assert not (PLUGIN_ROOT / "src" / "formatter" / "mcp.py").exists()
    assert not (PLUGIN_ROOT / "runtime").exists()
    assert not (PLUGIN_ROOT / "vendor").exists()
    claude_manifest = PLUGIN_ROOT / ".claude-plugin" / "plugin.json"
    if claude_manifest.is_file():
        manifest = json.loads(claude_manifest.read_text(encoding="utf-8-sig"))
        assert "mcpServers" not in manifest


def test_skill_uses_root_cli_and_documents_all_subcommands() -> None:
    text = _read_skill_text()
    assert "uv run --project <PLUGIN_ROOT> wp-formatter" in text
    assert "<PLUGIN_ROOT>/runtime" not in text
    for command in sorted(NEW_CLI_COMMANDS):
        assert f"`{command}`" in text, f"SKILL.md 缺少子命令说明: {command}"
    assert "formatter_" not in text
    assert "mcp_config.json" in text  # 明确声明不提供 MCP 配置的说明文本


def test_markdown_links_stay_inside_plugin() -> None:
    for markdown in PLUGIN_ROOT.rglob("*.md"):
        if SKIP_PARTS & set(markdown.parts):
            continue
        text = markdown.read_text(encoding="utf-8-sig")
        in_fence = False
        for line in text.splitlines():
            if re.match(r"^\s*(```|~~~)", line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for match in re.finditer(r"!?\[[^\]]*\]\(\s*(<[^>]+>|[^\s)]+)", line):
                target = match.group(1).strip("<>")
                parsed = urlsplit(target)
                if parsed.scheme or parsed.netloc or target.startswith("#"):
                    continue
                destination = (markdown.parent / unquote(parsed.path)).resolve()
                destination.relative_to(PLUGIN_ROOT.resolve())
                assert destination.exists(), f"{markdown.name} 链接目标不存在: {target}"


def test_no_forbidden_paths_or_hardcoded_service_urls() -> None:
    drive_path = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
    forbidden = (
        "/ho" + "me/",
        "~/pro" + "jects/",
        "//wsl." + "localhost/",
        "docs/sp" + "ecs/",
        "docs/ar" + "ch/",
        "agents.m" + "d",
        "127.0." + "0.1",
        "localho" + "st:",
    )
    for path in PLUGIN_ROOT.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if SKIP_PARTS & set(path.relative_to(PLUGIN_ROOT).parts):
            continue
        text = path.read_text(encoding="utf-8-sig")
        lowered = text.lower()
        for needle in forbidden:
            assert needle not in lowered, f"{path.relative_to(PLUGIN_ROOT)} 含禁用片段: {needle}"
        assert not drive_path.search(text), f"{path.relative_to(PLUGIN_ROOT)} 含固定盘符路径"


def test_readme_and_changelog_document_cli_version() -> None:
    readme = (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8-sig")
    changelog = (PLUGIN_ROOT / "CHANGELOG.md").read_text(encoding="utf-8-sig")
    assert "0.2.0" in readme
    assert "uv run --project plugins/wp-formatter wp-formatter" in readme
    assert "## [0.2.0]" in changelog
    assert "mcp_config.json" in changelog
