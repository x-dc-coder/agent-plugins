#!/usr/bin/env python3
"""Generate cross-platform plugin manifests from agent-map.yaml (R02, R06, R56)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "agent-map.yaml"

ANTIGRAVITY_FIELDS = (
    "name",
    "description",
    "logo",
    "suggestedPrompts",
    "displayName",
    "version",
    "author",
    "homepage",
    "repository",
    "disabled",
)
SHARED_FIELDS = ("name", "version", "description", "author", "homepage", "repository")
MAP_ONLY_FIELDS = {"visibility", "category", "lifecycle", "skills", "helper_dirs"}


def load_agent_map(root: Path = ROOT) -> dict[str, Any]:
    """Load the single source of truth without accepting YAML silently."""
    with (root / "agent-map.yaml").open(encoding="utf-8") as stream:
        data = yaml.safe_load(stream)
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        raise ValueError("agent-map.yaml 必须包含 plugins 映射")
    if not data["plugins"]:
        raise ValueError("agent-map.yaml 的 plugins 映射不得为空")
    for plugin_id, config in data["plugins"].items():
        if not isinstance(plugin_id, str) or not isinstance(config, dict):
            raise ValueError("agent-map.yaml 的每个插件必须使用字符串 ID 和映射配置")
    return data


def _validate_plugin_id(plugin_id: str) -> None:
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", plugin_id):
        raise ValueError(f"插件 ID 违反 kebab-case 约束: {plugin_id!r}")
    if plugin_id.startswith("dc-"):
        raise ValueError(f"插件 ID 不得使用 dc- 前缀: {plugin_id!r}")


def _manifest_config(plugin_id: str, config: dict[str, Any]) -> dict[str, Any]:
    """Validate agent-map keys and project only Antigravity manifest fields."""
    unknown = set(config) - set(ANTIGRAVITY_FIELDS) - MAP_ONLY_FIELDS
    if unknown:
        raise ValueError(f"{plugin_id}: agent-map 含未知字段: {sorted(unknown)}")
    return {key: config[key] for key in ANTIGRAVITY_FIELDS if key in config}


def build_antigravity_manifest(plugin_id: str, config: dict[str, Any]) -> dict[str, Any]:
    """Project source metadata onto the strict ten-field host schema."""
    _validate_plugin_id(plugin_id)
    unknown = set(config) - set(ANTIGRAVITY_FIELDS)
    if unknown:
        raise ValueError(f"{plugin_id}: Antigravity Manifest 含非法字段: {sorted(unknown)}")
    manifest = {key: config[key] for key in ANTIGRAVITY_FIELDS if key in config}
    manifest["name"] = plugin_id
    for required in ("description", "version"):
        if required not in manifest:
            raise ValueError(f"{plugin_id}: 缺少必填字段 {required}")
    return manifest


def build_claude_manifest(
    plugin_id: str, config: dict[str, Any], plugin_root: Path
) -> dict[str, Any]:
    """Use native skill discovery and declare only existing optional components."""
    antigravity = build_antigravity_manifest(plugin_id, _manifest_config(plugin_id, config))
    manifest = {key: antigravity[key] for key in SHARED_FIELDS if key in antigravity}
    if (plugin_root / "hooks" / "hooks.json").is_file():
        manifest["hooks"] = "./hooks/hooks.json"
    if (plugin_root / "mcp_config.json").is_file():
        manifest["mcpServers"] = "./mcp_config.json"
    return manifest


def build_marketplace(agent_map: dict[str, Any], public_only: bool = False) -> dict[str, Any]:
    """Build the private or public marketplace from visibility in agent-map."""
    plugins = []
    for plugin_id, config in sorted(agent_map["plugins"].items()):
        _validate_plugin_id(plugin_id)
        if public_only and config.get("visibility") != "public":
            continue
        try:
            plugins.append({
                "name": plugin_id,
                "source": f"./plugins/{plugin_id}",
                "description": config["description"],
                "version": config["version"],
                "category": config["category"],
                "strict": True,
            })
        except KeyError as exc:
            raise ValueError(f"{plugin_id}: Marketplace 缺少字段 {exc.args[0]}") from exc
    return {"name": "agent-plugins", "owner": {"name": "x-dc"}, "plugins": plugins}


def canonical_json(data: dict[str, Any]) -> bytes:
    """Fixed key order, two-space indentation, UTF-8 and exactly one final LF."""
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def build_outputs(root: Path = ROOT, public_only: bool = False) -> dict[Path, bytes]:
    """Return all generated paths and bytes; callers may check or apply them."""
    root = root.resolve()
    agent_map = load_agent_map(root)
    outputs: dict[Path, bytes] = {}
    for plugin_id, config in sorted(agent_map["plugins"].items()):
        if public_only and config.get("visibility") != "public":
            continue
        plugin_root = root / "plugins" / plugin_id
        outputs[plugin_root / "plugin.json"] = canonical_json(
            build_antigravity_manifest(plugin_id, _manifest_config(plugin_id, config))
        )
        outputs[plugin_root / ".claude-plugin" / "plugin.json"] = canonical_json(
            build_claude_manifest(plugin_id, config, plugin_root)
        )
    outputs[root / ".claude-plugin" / "marketplace.json"] = canonical_json(
        build_marketplace(agent_map, public_only=public_only)
    )
    outputs[root / ".agents" / "plugins.json"] = canonical_json(
        {"entries": [{"path": "./plugins"}]}
    )
    return outputs


def apply_outputs(root: Path = ROOT, public_only: bool = False) -> list[Path]:
    """Write only generated files, leaving identical files untouched."""
    changed = []
    for path, content in build_outputs(root, public_only=public_only).items():
        if path.is_file() and path.read_bytes() == content:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        changed.append(path)
    return sorted(changed)


def check_outputs(root: Path = ROOT, public_only: bool = False) -> list[Path]:
    """Return missing or byte-different generated files."""
    return sorted(
        path for path, content in build_outputs(root, public_only=public_only).items()
        if not path.is_file() or path.read_bytes() != content
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 agent-map.yaml 生成双端 Manifest 与根登记")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="写入生成物")
    mode.add_argument("--check", action="store_true", help="逐字节校验，漂移时退出码为 1")
    parser.add_argument("--public-only", action="store_true", help="仅生成公开插件与过滤后的 Marketplace")
    parser.add_argument("--root", type=Path, default=ROOT, help="仓库根目录（默认由脚本位置推导）")
    args = parser.parse_args(argv)

    try:
        outputs = build_outputs(args.root, public_only=args.public_only)
        drift = check_outputs(args.root, public_only=args.public_only)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"生成失败: {exc}", file=sys.stderr)
        return 2

    if args.check:
        if drift:
            for path in drift:
                print(f"漂移: {path}")
            print(f"共 {len(drift)} 个生成物与 agent-map.yaml 不一致；运行 --apply 修复", file=sys.stderr)
            return 1
        print(f"校验通过：{len(outputs)} 个生成物逐字节一致")
        return 0

    if args.apply:
        changed = apply_outputs(args.root, public_only=args.public_only)
        print(f"已写入 {len(changed)} 个生成物；共 {len(outputs)} 个")
        return 0

    print(f"生成计划：{len(outputs)} 个文件（未写入）")
    for path in outputs:
        print(f"  {path.relative_to(args.root.resolve()).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
