#!/usr/bin/env python3
"""Validate plugin layout and contracts (R01-R18, R55).

Usage: uv run python scripts/validate.py plugins [--json] [--root PATH]
Exit codes: 0 valid, 1 contract violations, 2 invalid environment/configuration.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import unquote, urlsplit

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _load_plugin_catalog() -> Any:
    """Load scripts/plugin-catalog.py, whose hyphenated filename is not importable by name."""
    cached = sys.modules.get("plugin_catalog")
    if cached is not None:
        return cached
    script_path = Path(__file__).resolve().parent / "plugin-catalog.py"
    spec = importlib.util.spec_from_file_location("plugin_catalog", script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法为 {script_path} 创建 module spec")
    module = importlib.util.module_from_spec(spec)
    sys.modules["plugin_catalog"] = module
    spec.loader.exec_module(module)
    return module


plugin_catalog = _load_plugin_catalog()
import farm_model  # noqa: E402  (scripts/ 已在 sys.path 中)
from farm_model import CORE_PLUGINS, CORE_SKILLS  # noqa: E402

ANTIGRAVITY_FIELDS = plugin_catalog.ANTIGRAVITY_FIELDS
ROOT = plugin_catalog.ROOT
SHARED_FIELDS = plugin_catalog.SHARED_FIELDS
build_marketplace = plugin_catalog.build_marketplace
canonical_json = plugin_catalog.canonical_json
load_agent_map = plugin_catalog.load_agent_map

# 核心基线（R01）：必须存在；agent-map.yaml 可额外声明私有 standalone/incubating 插件。
EXPECTED_PLUGINS = {plugin_id: set(skills) for plugin_id, skills in CORE_PLUGINS.items()}
EXPECTED_SKILLS = set(CORE_SKILLS)
EXPECTED_HELPERS = {"diagram-er", "diagram-module", "diagram-sequence", "diagram-usecase"}
RETIRED_SKILLS = {
    "thesis-writing", "thesis-ref-check", "md-to-thesis-latex", "paper-metrics",
    "paper-reader", "design-ui", "design-diagram", "design-dataviz", "programming",
    "debugging", "git-master", "remove-ai-slops", "test-guardian", "codegraph-explore",
    "orca-orchestration", "unified-search", "kimi-webbridge", "vision-workflow",
    "drawio-xml", "unified-gateway", "agent-balances", "db-skill", "word-extractor",
    "wsl-windows-bridge", "proxy-ops", "cloudreve-storage", "dc-skill-creator",
}
RETIRED_DIAGRAM_DIRS = {"diagram-ers", "diagram-draft", "drawio-xml"}
ALLOWED_MCP_NAMES = {"codegraph", "context7", "exp-contract-ledger"}
PLUGIN_MCP_BINDINGS = {"exp-contract-ledger": "exp-contract"}
PLUGIN_MCP_ALLOWED_KEYS = {"scope", "plugin", "transport", "managed", "command", "args", "env"}
PLUGIN_MCP_FORBIDDEN_KEYS = {"headers", "url", "serverUrl", "type"}
SENSITIVE_ENV_KEY_PATTERN = re.compile(r"(?i)(key|secret|token|password|auth|credential|api_key|access_token)")
SAFE_ENV_VAR_PATTERN = re.compile(r"^(Bearer\s+)?\$\{[A-Za-z0-9_]+\}$")
FRONTMATTER_FIELDS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
FORBIDDEN_PATHS = {
    "/home/": "个人 /home 路径",
    "~/projects/": "个人项目路径",
    "//wsl.localhost/": "WSL UNC 路径",
    "docs/specs/": "仓库 docs/specs 引用",
    "docs/arch/": "仓库 docs/arch 引用",
    "agents.md": "仓库 AGENTS.md 引用",
}
DRIVE_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")
IGNORED_SCAN_DIRS = {".venv", "__pycache__", ".pytest_cache", "node_modules", ".git", "skills-output"}
TEXT_SUFFIXES = {
    ".md", ".markdown", ".py", ".pyi", ".mjs", ".cjs", ".js", ".ts", ".tsx",
    ".json", ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".sh", ".ps1",
    ".txt", ".sql", ".html", ".css", ".xml",
}


def split_frontmatter(text: str) -> tuple[str, str]:
    match = re.match(r"^---\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)", text)
    if not match:
        return "", text
    return match.group(1), text[match.end():]


def _read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8-sig")


def _load_json(path: Path) -> Any:
    return json.loads(_read_text(path))


def _markdown_targets(text: str) -> list[tuple[int, str]]:
    """Extract inline and reference-style Markdown destinations outside fences."""
    targets: list[tuple[int, str]] = []
    in_fence = False
    fence = ""
    for line_number, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        marker = re.match(r"(`{3,}|~{3,})", stripped)
        if marker:
            run = marker.group(1)
            if not in_fence:
                in_fence, fence = True, run[0]
            elif run[0] == fence:
                in_fence = False
            continue
        if in_fence:
            continue
        for match in re.finditer(r"!?\[[^\]]*\]\(\s*(<[^>]+>|[^\s)]+)", line):
            targets.append((line_number, match.group(1).strip("<>")))
        for match in re.finditer(r"^\s{0,3}\[[^\]]+\]:\s*(<[^>]+>|\S+)", line):
            target = match.group(1).rstrip("<>")
            if not target.startswith("<"):
                target = target.split(' "', 1)[0].split(" '", 1)[0]
            targets.append((line_number, target))
    return targets


def _iter_scan_files(root: Path, pattern: str = "*") -> list[Path]:
    """List files under root while pruning caches, VCS dirs and build output trees."""
    files: list[Path] = []
    for path in sorted(root.rglob(pattern)):
        relative_parts = path.relative_to(root).parts
        if any(part in IGNORED_SCAN_DIRS for part in relative_parts[:-1]):
            continue
        if path.is_file():
            files.append(path)
    return files


def _check_links(path: Path, plugin_root: Path, issues: list[dict[str, str]]) -> None:
    text = _read_text(path)
    for line_number, target in _markdown_targets(text):
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc or target.startswith(("//", "#")):
            continue
        relative_target = unquote(parsed.path)
        if not relative_target:
            continue
        destination = (path.parent / relative_target).resolve()
        try:
            destination.relative_to(plugin_root.resolve())
        except ValueError:
            issues.append({"rule": "R17", "level": "E", "message":
                           f"{path.name}:{line_number} 链接越出插件根: {target}"})
            continue
        if not destination.exists():
            issues.append({"rule": "R17", "level": "E", "message":
                           f"{path.name}:{line_number} 链接目标不存在: {target}"})


def _check_forbidden_paths(plugin_root: Path, issues: list[dict[str, str]]) -> None:
    for path in _iter_scan_files(plugin_root):
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        text = _read_text(path)
        for needle, label in FORBIDDEN_PATHS.items():
            if needle in text.lower():
                issues.append({"rule": "R18", "level": "E", "message":
                               f"{path.relative_to(plugin_root).as_posix()} 含{label}: {needle}"})
        if DRIVE_PATH.search(text):
            issues.append({"rule": "R18", "level": "E", "message":
                           f"{path.relative_to(plugin_root).as_posix()} 含固定盘符路径"})


def _check_antigravity(
    manifest: Any, plugin_id: str, plugin_root: Path, issues: list[dict[str, str]]
) -> None:
    prefix = f"{plugin_id}/plugin.json"
    if not isinstance(manifest, dict):
        issues.append({"rule": "R10", "level": "E", "message": f"{prefix} 必须是 JSON 对象"})
        return
    extra = set(manifest) - set(ANTIGRAVITY_FIELDS)
    if extra:
        issues.append({"rule": "R10", "level": "E", "message": f"{prefix} 含非法字段: {sorted(extra)}"})
    for required in ("name", "description", "version"):
        if required not in manifest:
            issues.append({"rule": "R10", "level": "E", "message": f"{prefix} 缺少 {required}"})
    if manifest.get("name") != plugin_id:
        issues.append({"rule": "R02", "level": "E", "message": f"{prefix} name 与插件目录不一致"})
    if not isinstance(manifest.get("description"), str) or not manifest.get("description"):
        issues.append({"rule": "R10", "level": "E", "message": f"{prefix} description 必须非空"})
    version = manifest.get("version")
    if not isinstance(version, str) or not re.fullmatch(
        r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?",
        version,
    ):
        issues.append({"rule": "R10", "level": "E", "message": f"{prefix} version 必须是 SemVer"})
    author = manifest.get("author")
    if author is not None and not (
        isinstance(author, str) and author
        or isinstance(author, dict) and bool(author.get("name"))
        and set(author) <= {"name", "url"}
    ):
        issues.append({"rule": "R10", "level": "E", "message": f"{prefix} author 类型或字段非法"})
    for field in ("homepage", "repository"):
        value = manifest.get(field)
        if value is None:
            continue
        if field == "homepage":
            valid = isinstance(value, str) and value.startswith("https://")
        else:
            valid = (
                isinstance(value, str) and value.startswith("https://")
                or isinstance(value, dict) and set(value) == {"type", "url"}
                and value.get("type") == "git" and isinstance(value.get("url"), str)
                and value["url"].startswith("https://")
            )
        if not valid:
            issues.append({"rule": "R10", "level": "E", "message": f"{prefix} {field} 必须是 HTTPS 地址"})
    if "disabled" in manifest and not isinstance(manifest["disabled"], bool):
        issues.append({"rule": "R10", "level": "E", "message": f"{prefix} disabled 必须是布尔值"})
    prompts = manifest.get("suggestedPrompts")
    if prompts is not None and (
        not isinstance(prompts, list) or not 1 <= len(prompts) <= 3
        or any(not isinstance(item, str) or not item for item in prompts)
    ):
        issues.append({"rule": "R10", "level": "E", "message": f"{prefix} suggestedPrompts 须为 1–3 条非空字符串"})
    logo = manifest.get("logo")
    if logo is not None:
        if not isinstance(logo, str) or Path(logo).suffix.lower() not in {".png", ".svg", ".jpg", ".jpeg", ".webp"}:
            issues.append({"rule": "R10", "level": "E", "message": f"{prefix} logo 扩展名非法"})
        elif not (plugin_root / logo).is_file():
            issues.append({"rule": "R10", "level": "E", "message": f"{prefix} logo 目标不存在"})
    if "displayName" in manifest and not isinstance(manifest["displayName"], str):
        issues.append({"rule": "R10", "level": "E", "message": f"{prefix} displayName 必须是字符串"})


def _check_claude(
    manifest: Any, antigravity: Any, plugin_id: str, plugin_root: Path,
    issues: list[dict[str, str]],
) -> None:
    prefix = f"{plugin_id}/.claude-plugin/plugin.json"
    if not isinstance(manifest, dict):
        issues.append({"rule": "R11", "level": "E", "message": f"{prefix} 必须是 JSON 对象"})
        return
    allowed = set(SHARED_FIELDS) | {"hooks", "mcpServers"}
    extra = set(manifest) - allowed
    if extra:
        issues.append({"rule": "R11", "level": "E", "message": f"{prefix} 含禁止字段: {sorted(extra)}"})
    if isinstance(antigravity, dict):
        for field in SHARED_FIELDS:
            if manifest.get(field) != antigravity.get(field):
                issues.append({"rule": "R11", "level": "E", "message": f"{prefix} {field} 与 Antigravity 不一致"})
    for field, expected, exists in (
        ("hooks", "./hooks/hooks.json", (plugin_root / "hooks" / "hooks.json").is_file()),
        ("mcpServers", "./mcp_config.json", (plugin_root / "mcp_config.json").is_file()),
    ):
        if exists and manifest.get(field) != expected:
            issues.append({"rule": "R08", "level": "E", "message": f"{prefix} 组件存在时必须声明 {field}: {expected}"})
        if not exists and field in manifest:
            issues.append({"rule": "R08", "level": "E", "message": f"{prefix} 不得声明不存在的 {field}"})


def _check_skill(
    skill_file: Path, plugin_id: str, visibility: str, issues: list[dict[str, str]]
) -> None:
    relative = skill_file.relative_to(skill_file.parents[2]).as_posix()
    text = _read_text(skill_file)
    frontmatter_text, _ = split_frontmatter(text)
    if not frontmatter_text:
        issues.append({"rule": "R14", "level": "E", "message": f"{relative} 缺少 YAML frontmatter"})
        return
    try:
        frontmatter = yaml.safe_load(frontmatter_text)
    except yaml.YAMLError as exc:
        issues.append({"rule": "R14", "level": "E", "message": f"{relative} frontmatter YAML 非法: {exc}"})
        return
    if not isinstance(frontmatter, dict):
        issues.append({"rule": "R14", "level": "E", "message": f"{relative} frontmatter 必须是映射"})
        return
    extra = set(frontmatter) - FRONTMATTER_FIELDS
    if extra:
        issues.append({"rule": "R14", "level": "E", "message": f"{relative} 含非法顶层字段: {sorted(extra)}"})
    name = frontmatter.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or len(name) > 64:
        issues.append({"rule": "R14", "level": "E", "message": f"{relative} name 违反 kebab-case 或长度约束"})
    elif name != skill_file.parent.name:
        issues.append({"rule": "R14", "level": "E", "message": f"{relative} name 与目录名不一致"})
    description = frontmatter.get("description")
    if not isinstance(description, str) or not description:
        issues.append({"rule": "R14", "level": "E", "message": f"{relative} description 必须非空"})
    else:
        limit = 500 if visibility == "public" else 1024
        if len(description) > limit:
            issues.append({"rule": "R14", "level": "E", "message": f"{relative} description 超过 {limit} 字符"})
    compatibility = frontmatter.get("compatibility")
    if compatibility is not None and (not isinstance(compatibility, str) or len(compatibility) > 500):
        issues.append({"rule": "R14", "level": "E", "message": f"{relative} compatibility 必须是不超过 500 字符的字符串"})
    metadata = frontmatter.get("metadata")
    if not isinstance(metadata, dict) or any(
        not isinstance(key, str) or not isinstance(value, str) for key, value in metadata.items()
    ):
        issues.append({"rule": "R14", "level": "E", "message": f"{relative} metadata 必须是 string→string 映射"})
    else:
        if metadata.get("plugin") != plugin_id:
            issues.append({"rule": "R15", "level": "E", "message": f"{relative} metadata.plugin 必须为 {plugin_id}"})
        if not metadata.get("version"):
            issues.append({"rule": "R15", "level": "E", "message": f"{relative} 缺少 metadata.version"})
    if len(text.splitlines()) > 400:
        issues.append({"rule": "R16", "level": "E", "message": f"{relative} 超过 400 行"})


def _check_registration(root: Path, agent_map: dict[str, Any], issues: list[dict[str, str]]) -> None:
    try:
        expected = build_marketplace(agent_map)
    except ValueError as exc:
        # 非法插件 ID（0012 P1）由 NAMING 规则集报告，此处跳过生成物比对避免崩溃
        issues.append({"rule": "NAM1", "level": "E", "message": f"插件 ID 未通过生成器词法校验: {exc}"})
        return
    for relative, data, rule in (
        (".claude-plugin/marketplace.json", expected, "R06"),
        (".agents/plugins.json", {"entries": [{"path": "./plugins"}]}, "R12"),
    ):
        path = root / relative
        try:
            actual = _load_json(path)
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            issues.append({"rule": rule, "level": "E", "message": f"{relative} 无法读取: {exc}"})
            continue
        if actual != data:
            issues.append({"rule": rule, "level": "E", "message": f"{relative} 与规范或 agent-map.yaml 不一致"})
        elif path.read_bytes() != canonical_json(data):
            issues.append({"rule": rule, "level": "E", "message": f"{relative} 不是确定性生成格式，请运行 plugin-catalog.py --apply"})


def _mcp_transport_issues(node: Any, where: str, issues: list[dict[str, str]]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            key_l = str(key).lower()
            if key_l == "serverurl":
                issues.append({"rule": "R35", "level": "E", "message": f"{where}: 禁止使用 serverUrl 字段（R35）"})
            if key_l in ("type", "transport") and isinstance(value, str) and value.lower() == "sse":
                issues.append({"rule": "R35", "level": "E", "message": f"{where}: 禁止使用 SSE 传输（R35）"})
            if isinstance(value, str) and "/sse" in value.lower():
                issues.append({"rule": "R35", "level": "E", "message": f"{where}: 禁止使用 /sse 端点（R35）"})
            _mcp_transport_issues(value, f"{where}.{key}", issues)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            _mcp_transport_issues(item, f"{where}[{index}]", issues)
    elif isinstance(node, str) and "/sse" in node.lower():
        issues.append({"rule": "R35", "level": "E", "message": f"{where}: 禁止使用 /sse 端点（R35）"})


def _check_plugin_mcp_declaration(
    name: str, cfg: Any, expected_plugin: str, where: str, issues: list[dict[str, str]]
) -> None:
    def add(rule: str, message: str) -> None:
        issues.append({"rule": rule, "level": "E", "message": f"{where}: {message}"})

    if not isinstance(cfg, Mapping):
        add("R32", f"{name} 声明必须为映射")
        return
    if cfg.get("scope") != "plugin":
        add("R32", f"{name} 必须声明 scope: plugin")
    if cfg.get("plugin") != expected_plugin:
        add("R36", f"{name} 必须绑定 plugin: {expected_plugin}")
    if not name.startswith(f"{expected_plugin}-") or len(name) <= len(expected_plugin) + 1:
        add("R36", f"{name} 服务名必须使用 <plugin-id>-<server> 前缀")
    if cfg.get("transport") != "stdio":
        add("R35", f"{name} 必须使用 transport: stdio")
    if cfg.get("managed") is not False:
        add("R32", f"{name} 必须声明 managed: false，不得进入全局分发")
    forbidden = PLUGIN_MCP_FORBIDDEN_KEYS & set(cfg)
    if forbidden:
        add("R35", f"{name} 禁止字段: {sorted(forbidden)}")
    extra = set(cfg) - PLUGIN_MCP_ALLOWED_KEYS
    if extra:
        add("R36", f"{name} 含非法声明字段: {sorted(extra)}")
    command = cfg.get("command")
    if command is not None and (not isinstance(command, str) or not command.strip()):
        add("R36", f"{name} 的 command 必须为非空字符串")
    args = cfg.get("args")
    if args is not None and (not isinstance(args, list) or any(not isinstance(item, str) for item in args)):
        add("R36", f"{name} 的 args 必须为字符串列表")
    env = cfg.get("env")
    if env is not None:
        if not isinstance(env, Mapping):
            add("R36", f"{name} 的 env 必须为映射")
        else:
            for key, value in env.items():
                if not isinstance(key, str) or not isinstance(value, str):
                    add("R36", f"{name} 的 env 键值必须为字符串")
                elif SENSITIVE_ENV_KEY_PATTERN.search(key) and not SAFE_ENV_VAR_PATTERN.match(value.strip()):
                    add("R36", f"{name} 的环境变量 {key!r} 必须使用 ${{ENV_VAR}} 引用")


def _check_mcp_declarations(root: Path, agent_map: dict[str, Any], issues: list[dict[str, str]]) -> None:
    """校验 agent-map.yaml / registry.yaml / 插件 mcp_config.json 的 MCP 声明（R32/R35/R36/R57）。"""
    mcps = agent_map.get("mcps")
    if not isinstance(mcps, Mapping):
        issues.append({"rule": "R32", "level": "E", "message": "agent-map.yaml 缺少 mcps 映射"})
        return
    unknown = sorted(set(mcps) - ALLOWED_MCP_NAMES)
    if unknown:
        issues.append({"rule": "R32", "level": "E", "message": f"agent-map.yaml 含未保留 MCP: {unknown}（R32）"})
    _mcp_transport_issues(dict(mcps), "agent-map.mcps", issues)
    for name, expected_plugin in PLUGIN_MCP_BINDINGS.items():
        if name in mcps:
            _check_plugin_mcp_declaration(
                name, mcps[name], expected_plugin, f"agent-map.mcps.{name}", issues
            )

    registry_path = root / "registry.yaml"
    if registry_path.is_file():
        try:
            registry = yaml.safe_load(registry_path.read_text(encoding="utf-8")) or {}
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            issues.append({"rule": "R32", "level": "E", "message": f"registry.yaml 无法读取: {exc}"})
            registry = None
        if isinstance(registry, dict):
            reg_mcp = registry.get("mcp")
            if reg_mcp is not None and not isinstance(reg_mcp, list):
                issues.append({"rule": "R32", "level": "E", "message": "registry.yaml 的 mcp 必须为列表"})
            elif isinstance(reg_mcp, list):
                reg_names = [str(entry.get("name")) for entry in reg_mcp if isinstance(entry, dict)]
                bad = sorted(set(reg_names) - ALLOWED_MCP_NAMES)
                if bad:
                    issues.append({"rule": "R32", "level": "E", "message": f"registry.yaml 含未保留 MCP: {bad}（R32）"})
                if len(reg_names) != len(set(reg_names)):
                    issues.append({"rule": "R32", "level": "E", "message": "registry.yaml 的 mcp 存在重复条目"})
                _mcp_transport_issues(reg_mcp, "registry.mcp", issues)
                for name, expected_plugin in PLUGIN_MCP_BINDINGS.items():
                    in_manifest = name in mcps
                    in_registry = name in reg_names
                    if in_manifest != in_registry:
                        issues.append({
                            "rule": "R32", "level": "E",
                            "message": f"agent-map.yaml 与 registry.yaml 的 {name} 声明必须成对出现（R32/R57）",
                        })
                    if in_registry:
                        entry = next(
                            (item for item in reg_mcp if isinstance(item, dict) and item.get("name") == name),
                            None,
                        )
                        if not isinstance(entry, dict):
                            issues.append({"rule": "R32", "level": "E", "message": f"registry.yaml 的 {name} 必须为映射"})
                        else:
                            if entry.get("scope") != "plugin" or entry.get("plugin") != expected_plugin:
                                issues.append({
                                    "rule": "R32", "level": "E",
                                    "message": f"registry.yaml 的 {name} 必须声明 scope: plugin 且 plugin: {expected_plugin}（R32/R36）",
                                })
                            if entry.get("transport", "stdio") != "stdio":
                                issues.append({"rule": "R35", "level": "E", "message": f"registry.yaml 的 {name} 必须为 stdio"})
                            if "managed" in entry and entry.get("managed") is not False:
                                issues.append({"rule": "R32", "level": "E", "message": f"registry.yaml 的 {name} 必须声明 managed: false"})

    for name, expected_plugin in PLUGIN_MCP_BINDINGS.items():
        if name not in mcps:
            continue
        cfg_path = root / "plugins" / expected_plugin / "mcp_config.json"
        if not cfg_path.is_file():
            continue
        relative = cfg_path.relative_to(root).as_posix()
        try:
            cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            issues.append({"rule": "R35", "level": "E", "message": f"{relative} 无法解析: {exc}"})
            continue
        _mcp_transport_issues(cfg_data, relative, issues)
        if isinstance(cfg_data, dict) and isinstance(cfg_data.get("mcpServers"), dict):
            servers = cfg_data["mcpServers"]
            if name not in servers:
                issues.append({"rule": "R32", "level": "E", "message": f"{relative} 缺少服务声明: {name}"})
            for server_name, server_cfg in servers.items():
                if not str(server_name).startswith(f"{expected_plugin}-"):
                    issues.append({
                        "rule": "R36", "level": "E",
                        "message": f"{relative} 服务名 {server_name!r} 必须使用 <plugin-id>-<server> 前缀",
                    })
                if isinstance(server_cfg, dict):
                    forbidden = {"headers"} & set(server_cfg)
                    if forbidden:
                        issues.append({
                            "rule": "R36", "level": "E",
                            "message": f"{relative} 服务 {server_name!r} 禁止认证 headers（R36）",
                        })
                    env = server_cfg.get("env")
                    if isinstance(env, dict):
                        for key, value in env.items():
                            if (
                                isinstance(value, str)
                                and SENSITIVE_ENV_KEY_PATTERN.search(str(key))
                                and not SAFE_ENV_VAR_PATTERN.match(value.strip())
                            ):
                                issues.append({
                                    "rule": "R36", "level": "E",
                                    "message": f"{relative} 服务 {server_name!r} 环境变量 {key!r} 必须使用 ${{ENV_VAR}} 引用",
                                })


def _check_naming(root: Path, agent_map: dict, configured_plugins: dict, plugins_root: Path, issues: list[dict[str, str]]) -> None:
    """0012 命名规范（P1/P2/P3）机器校验。"""
    import re

    id_pattern = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
    # P1 词法：插件 ID（L1）
    for plugin_id in sorted(configured_plugins):
        if not id_pattern.match(plugin_id):
            issues.append({
                "rule": "NAM1", "level": "E",
                "message": f"插件 ID 不符合 kebab-case 词法（0012 P1）: {plugin_id}",
            })
    # P2 厂商耦合：插件 ID 不得占用 registry.yaml 的 CLI 冻结清单名
    registry_path = root / "registry.yaml"
    cli_names: set[str] = set()
    try:
        registry = yaml.safe_load(registry_path.read_text(encoding="utf-8")) or {}
        for entry in registry.get("cli") or []:
            if isinstance(entry, dict) and entry.get("name"):
                cli_names.add(str(entry["name"]))
    except (OSError, yaml.YAMLError):
        pass  # registry 读取失败由既有 R 系列规则兜底，不在此重复报错
    # P2 风格：standalone 插件必须域前缀式（含连字符）或品牌词式（必配 displayName）
    for plugin_id in sorted(configured_plugins):
        config = configured_plugins.get(plugin_id)
        if not isinstance(config, dict):
            continue
        if plugin_id in cli_names:
            issues.append({
                "rule": "NAM2", "level": "E",
                "message": f"插件 ID 占用 registry CLI 冻结名，禁止厂商耦合（0012 P2）: {plugin_id}",
            })
        if config.get("category") == "standalone":
            display = str(config.get("displayName") or "").strip()
            if not display or display == plugin_id:
                issues.append({
                    "rule": "NAM2", "level": "E",
                    "message": f"standalone 插件必须声明不等于 ID 的 displayName（0012 P2）: {plugin_id}",
                })
    # P1/P3 词法 + 跨插件占用：技能名（L3）
    plugin_ids = set(configured_plugins)
    skill_sources: list[tuple[str, str]] = []  # (skill_name, plugin_id)
    for plugin_id, config in configured_plugins.items():
        if isinstance(config, dict):
            for skill in config.get("skills") or []:
                skill_sources.append((str(skill), plugin_id))
    for skill_name, owner in skill_sources:
        if not id_pattern.match(skill_name):
            issues.append({
                "rule": "NAM3", "level": "E",
                "message": f"技能名不符合 kebab-case 词法（0012 P1/P3）: {owner}/{skill_name}",
            })
        others = plugin_ids - {owner}
        if skill_name in others:
            issues.append({
                "rule": "NAM3", "level": "E",
                "message": f"技能名占用其他插件 ID，禁止跨插件前缀占用（0012 P3）: {skill_name}",
            })


def validate_plugins(root: Path = ROOT) -> list[dict[str, str]]:
    """Return all contract violations without modifying the repository."""
    root = root.resolve()
    issues: list[dict[str, str]] = []
    try:
        agent_map = load_agent_map(root)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return [{"rule": "R06", "level": "E", "message": f"agent-map.yaml 无法读取: {exc}"}]

    plugins_root = root / "plugins"
    if not plugins_root.is_dir():
        return [{"rule": "R01", "level": "E", "message": "plugins/ 目录不存在"}]
    configured_plugins = agent_map["plugins"]
    if not isinstance(configured_plugins, dict):
        return [{"rule": "R01", "level": "E", "message": "agent-map.yaml 的 plugins 必须为映射字典"}]

    plugin_dirs = {path.name for path in plugins_root.iterdir() if path.is_dir()}
    try:
        for rule, message in farm_model.collect_manifest_issues(agent_map, root=root):
            issues.append({"rule": rule, "level": "E", "message": message})
    except ValueError as exc:
        # 生成器对非法插件 ID 直接抛出（0012 P1 词法），此处降级为门禁违规并继续 NAMING 校验
        issues.append({"rule": "NAM1", "level": "E", "message": f"插件 ID 未通过生成器词法校验: {exc}"})
    for name in sorted(plugin_dirs - set(configured_plugins)):
        issues.append({
            "rule": "R01", "level": "E",
            "message": f"plugins/ 下存在未登记插件目录: {name}",
        })
    for name in sorted(set(configured_plugins) - plugin_dirs):
        issues.append({
            "rule": "R01", "level": "E",
            "message": f"agent-map.yaml 声明的插件目录缺失: plugins/{name}",
        })
    _check_mcp_declarations(root, agent_map, issues)
    _check_naming(root, agent_map, configured_plugins, plugins_root, issues)

    retired = agent_map.get("retired")
    if not isinstance(retired, list) or len(retired) != 27 or set(retired) != RETIRED_SKILLS:
        issues.append({"rule": "R05", "level": "E", "message": "agent-map.yaml 必须冻结精确的 27 个退役技能"})
    configured_helpers = agent_map.get("retired_diagram_helpers")
    if not isinstance(configured_helpers, list) or set(configured_helpers) != RETIRED_DIAGRAM_DIRS - {"drawio-xml"}:
        issues.append({"rule": "R04", "level": "E", "message": "agent-map.yaml 退役图表目录不完整"})

    active_skill_files = sorted(plugins_root.rglob("SKILL.md"))
    actual_skill_names = [path.parent.name for path in active_skill_files]
    duplicate_skills = sorted({name for name in actual_skill_names if actual_skill_names.count(name) > 1})
    if duplicate_skills:
        issues.append({"rule": "R01", "level": "E", "message": f"活跃技能名重复: {duplicate_skills}"})
    for plugin_id in sorted(configured_plugins):
        config = configured_plugins.get(plugin_id)
        if not isinstance(config, dict):
            continue
        expected_skills = set(config.get("skills") or [])
        plugin_skills_root = plugins_root / plugin_id / "skills"
        actual_dirs = {path.name for path in plugin_skills_root.iterdir()
                       if path.is_dir() and path.name != "_shared"} if plugin_skills_root.is_dir() else set()
        if actual_dirs != expected_skills:
            issues.append({
                "rule": "R01", "level": "E",
                "message": f"{plugin_id} 实际技能目录与 agent-map.yaml 归属不一致",
            })

    for path in sorted(plugins_root.rglob("*")):
        if path.is_dir() and path.name in RETIRED_SKILLS | RETIRED_DIAGRAM_DIRS:
            issues.append({"rule": "R05", "level": "E", "message": f"退役目录进入 plugins/: {path.relative_to(root).as_posix()}"})
        if path.is_dir() and path.name == "agents":
            issues.append({"rule": "R09", "level": "E", "message": f"禁止 agents/ 目录: {path.relative_to(root).as_posix()}"})
        if path.is_file() and path.name.lower() == "agents.md":
            issues.append({"rule": "R09", "level": "E", "message": f"禁止自定义代理文件: {path.relative_to(root).as_posix()}"})

    scripts_root = plugins_root / "diagram-drawing" / "skills" / "diagram" / "scripts"
    helper_dirs = {path.name for path in scripts_root.iterdir() if path.is_dir()} if scripts_root.is_dir() else set()
    if helper_dirs != EXPECTED_HELPERS:
        issues.append({"rule": "R03", "level": "E", "message": f"图表辅助目录必须精确为 4 个: {sorted(EXPECTED_HELPERS)}"})
    for helper in sorted(helper_dirs):
        if list((scripts_root / helper).rglob("SKILL.md")):
            issues.append({"rule": "R03", "level": "E", "message": f"辅助目录 {helper} 不得包含 SKILL.md"})
    for shared in sorted(plugins_root.glob("*/skills/_shared")):
        if list(shared.rglob("SKILL.md")):
            issues.append({"rule": "R08", "level": "E", "message": f"{shared.relative_to(root).as_posix()} 不得包含 SKILL.md"})

    for plugin_id in sorted(plugin_dirs & set(configured_plugins)):
        plugin_root = plugins_root / plugin_id
        config = configured_plugins.get(plugin_id, {})
        try:
            antigravity = _load_json(plugin_root / "plugin.json")
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            issues.append({"rule": "R10", "level": "E", "message": f"{plugin_id}/plugin.json 无法读取: {exc}"})
            antigravity = None
        _check_antigravity(antigravity, plugin_id, plugin_root, issues)
        try:
            claude = _load_json(plugin_root / ".claude-plugin" / "plugin.json")
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            issues.append({"rule": "R11", "level": "E", "message": f"{plugin_id}/.claude-plugin/plugin.json 无法读取: {exc}"})
            claude = None
        _check_claude(claude, antigravity, plugin_id, plugin_root, issues)
        _check_forbidden_paths(plugin_root, issues)
        for markdown in _iter_scan_files(plugin_root, "*.md"):
            _check_links(markdown, plugin_root, issues)

    for skill_file in active_skill_files:
        plugin_id = skill_file.relative_to(plugins_root).parts[0]
        config = configured_plugins.get(plugin_id, {})
        visibility = config.get("visibility", "private") if isinstance(config, dict) else "private"
        _check_skill(skill_file, plugin_id, visibility, issues)

    _check_registration(root, agent_map, issues)
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="插件目录与跨端契约校验器")
    parser.add_argument("target", choices=["plugins"], help="校验目标")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--root", type=Path, default=ROOT, help="仓库根目录（默认由脚本位置推导）")
    args = parser.parse_args(argv)

    try:
        issues = validate_plugins(args.root)
    except (OSError, UnicodeError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "errors": [{"rule": "ENV", "message": str(exc)}],
                              "warnings": [], "exit": 2}, ensure_ascii=False, indent=2))
        else:
            print(f"校验环境错误: {exc}", file=sys.stderr)
        return 2
    errors = [issue for issue in issues if issue["level"] == "E"]
    exit_code = 1 if errors else 0
    if args.json:
        print(json.dumps({"ok": not errors, "root": str(args.root.resolve()), "errors": errors,
                          "warnings": [], "exit": exit_code}, ensure_ascii=False, indent=2))
    elif errors:
        print(f"校验失败：{len(errors)} 项违规")
        for issue in errors:
            print(f"  [{issue['rule']}] {issue['message']}")
    else:
        print("校验通过：核心基线与已登记插件、活跃技能、4 个图表辅助目录及双端契约均合规")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
