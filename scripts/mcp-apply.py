#!/usr/bin/env python3
"""mcp-apply — Lean v2 全机 MCP 编译器与配置分发工具。

按规范 R32/R33/R34/R35/R57：
- 仅从 `agent-map.yaml`（mcps）与 `registry.yaml`（mcp）读取声明，且只为 `codegraph`
  生成全局临时配置（`stdio` + `codegraph serve --mcp`）。
- `context7` 由官方 Marketplace 管理，永不生成自定义包装（R34）。
- `exp-contract-ledger` 为 `exp-contract` 插件级只读 stdio MCP：仅做声明与安全性校验
  （`scope: plugin`、`plugin: exp-contract`、`transport: stdio`、`managed: false`、无 SSE、
  无明文凭据），永不进入 Grok/Claude 全局配置分发集合。
- 明确禁止 SSE：`type: "sse"`、`transport: "sse"`、`serverUrl` 与 `/sse` 端点。
- 分发目标：
  - Grok: `~/.grok/config.toml`（受安全标记块 BEGIN/END 保护，绝不触碰块外配置）
  - Claude Code: `~/.claude.json`（受控合并 mcpServers 键，保留其他顶层字段与未受控服务）
- `--check` 校验仓库声明与目标配置（默认只读，仓库声明合规即通过；`--strict` 可在存在
  目标配置漂移时返回 1）；`--apply` 原子写入并保留带时间戳备份；`--rollback` 回滚最新备份。
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Mapping

import tomli
import yaml

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "agent-map.yaml"
REGISTRY = ROOT / "registry.yaml"

GROK_CONFIG_PATH = Path.home() / ".grok" / "config.toml"
CLAUDE_CONFIG_PATH = Path.home() / ".claude.json"

BEGIN_MARKER = "# BEGIN dc-farm mcp"
HEADER_COMMENT = "# Managed by agent-plugins mcp-apply. DO NOT EDIT THIS BLOCK MANUALLY."
END_MARKER = "# END dc-farm mcp"

MANAGED_MCP_NAMES = frozenset({"codegraph"})
OFFICIAL_MCP_NAMES = frozenset({"context7"})
PLUGIN_MCP_PLUGINS = {"exp-contract-ledger": "exp-contract"}
PLUGIN_MCP_NAMES = frozenset(PLUGIN_MCP_PLUGINS)
ALLOWED_MCP_NAMES = MANAGED_MCP_NAMES | OFFICIAL_MCP_NAMES | PLUGIN_MCP_NAMES
NON_MANAGED_MCP_NAMES = OFFICIAL_MCP_NAMES | PLUGIN_MCP_NAMES
PLUGIN_MCP_ALLOWED_KEYS = frozenset({"scope", "plugin", "transport", "managed", "command", "args", "env"})
PLUGIN_MCP_FORBIDDEN_KEYS = frozenset({"headers", "url", "serverUrl", "type"})
RETIRED_MCP_NAMES = frozenset({
    "keenable", "vision", "browser", "zai-web-search", "zai-vision", "github", "tasks",
})
EXPECTED_CODEGRAPH = {
    "scope": "global_temporary",
    "transport": "stdio",
    "command": "codegraph",
    "args": ["serve", "--mcp"],
}

SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(key|secret|token|password|auth|credential|api_key|access_token)"
)
SAFE_ENV_VAR_PATTERN = re.compile(r"^(Bearer\s+)?\$\{[A-Za-z0-9_]+\}$")


class McpPolicyError(ValueError):
    """MCP 策略违规（SSE、context7 自定义包装、退役服务等）。"""


def _contains_sse_endpoint(value: str) -> bool:
    lowered = value.lower()
    return "/sse" in lowered


def assert_no_forbidden_transport(node: Any, where: str = "mcp") -> None:
    """递归拒绝 SSE 相关字段（R35）：type/transport=sse、serverUrl、/sse 端点。"""
    if isinstance(node, Mapping):
        for key, value in node.items():
            key_l = str(key).lower()
            if key_l == "serverurl":
                raise McpPolicyError(f"{where}: 禁止使用 serverUrl 字段（R35）")
            if key_l in ("type", "transport") and isinstance(value, str) and value.lower() == "sse":
                raise McpPolicyError(f"{where}: 禁止使用 SSE 传输（type/transport: sse，R35）")
            if isinstance(value, str) and _contains_sse_endpoint(value):
                raise McpPolicyError(f"{where}: 禁止使用 /sse 端点: {value!r}（R35）")
            assert_no_forbidden_transport(value, f"{where}.{key}")
    elif isinstance(node, (list, tuple)):
        for index, item in enumerate(node):
            assert_no_forbidden_transport(item, f"{where}[{index}]")
    elif isinstance(node, str) and _contains_sse_endpoint(node):
        raise McpPolicyError(f"{where}: 禁止使用 /sse 端点: {node!r}（R35）")


def validate_credential_safety(mcp_name: str, config: Mapping[str, Any]) -> None:
    """检查 MCP 配置中的敏感字段，发现明文凭据直接以退出码 2 退出。"""
    headers = config.get("headers") or {}
    if isinstance(headers, dict):
        for k, v in headers.items():
            if isinstance(v, str):
                if SENSITIVE_KEY_PATTERN.search(k) or k.lower() in ("authorization", "x-api-key"):
                    if not SAFE_ENV_VAR_PATTERN.match(v.strip()):
                        print(
                            f"🚨 安全拦截 [MCP {mcp_name}]: header {k!r} 包含非环境引用明文凭据: {v!r}\n"
                            f"   只允许形如 '${{VAR}}' 或 'Bearer ${{VAR}}' 的环境变量引用形式。",
                            file=sys.stderr,
                        )
                        sys.exit(2)

    env = config.get("env") or {}
    if isinstance(env, dict):
        for k, v in env.items():
            if isinstance(v, str):
                if SENSITIVE_KEY_PATTERN.search(k):
                    if not SAFE_ENV_VAR_PATTERN.match(v.strip()):
                        print(
                            f"🚨 安全拦截 [MCP {mcp_name}]: 环境变量 {k!r} 包含非环境引用明文凭据: {v!r}\n"
                            f"   只允许形如 '${{VAR}}' 或 'Bearer ${{VAR}}' 的环境变量引用形式。",
                            file=sys.stderr,
                        )
                        sys.exit(2)


def _validate_plugin_mcp(name: str, cfg: Any, expected_plugin: str, where: str) -> None:
    """校验插件级 MCP 声明与安全性；该服务不进入全局受控分发集合。"""
    if not isinstance(cfg, Mapping):
        raise McpPolicyError(f"{where} 必须为映射")
    assert_no_forbidden_transport(cfg, where)
    if cfg.get("scope") != "plugin":
        raise McpPolicyError(f"{name} 必须声明 scope: plugin（R32/R36）")
    if cfg.get("plugin") != expected_plugin:
        raise McpPolicyError(f"{name} 必须绑定 plugin: {expected_plugin}（R36）")
    if not name.startswith(f"{expected_plugin}-") or len(name) <= len(expected_plugin) + 1:
        raise McpPolicyError(f"{name} 服务名必须使用 <plugin-id>-<server> 前缀（R36）")
    if cfg.get("transport") != "stdio":
        raise McpPolicyError(f"{name} 必须使用 transport: stdio（R35）")
    if cfg.get("managed") is not False:
        raise McpPolicyError(f"{name} 必须声明 managed: false，不得进入全局分发（R32/R57）")

    forbidden = PLUGIN_MCP_FORBIDDEN_KEYS & set(cfg)
    if forbidden:
        raise McpPolicyError(f"{name} 禁止字段: {sorted(forbidden)}（R35/R36）")
    extra = set(cfg) - PLUGIN_MCP_ALLOWED_KEYS
    if extra:
        raise McpPolicyError(f"{name} 含非法声明字段: {sorted(extra)}（R36）")

    command = cfg.get("command")
    if command is not None and (not isinstance(command, str) or not command.strip()):
        raise McpPolicyError(f"{name} 的 command 必须为非空字符串")
    args = cfg.get("args")
    if args is not None and (
        not isinstance(args, list) or any(not isinstance(item, str) for item in args)
    ):
        raise McpPolicyError(f"{name} 的 args 必须为字符串列表")
    env = cfg.get("env")
    if env is not None:
        if not isinstance(env, Mapping):
            raise McpPolicyError(f"{name} 的 env 必须为映射")
        for key, value in env.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise McpPolicyError(f"{name} 的 env 键值必须为字符串")
            if SENSITIVE_KEY_PATTERN.search(key) and not SAFE_ENV_VAR_PATTERN.match(value.strip()):
                raise McpPolicyError(
                    f"{name}: 环境变量 {key!r} 必须使用 ${{ENV_VAR}} 引用（R36）"
                )


def _validate_plugin_registry_entry(entry: Any, name: str, expected_plugin: str) -> None:
    if not isinstance(entry, Mapping):
        raise McpPolicyError(f"registry.yaml 的 {name} 必须为映射")
    if entry.get("scope") != "plugin" or entry.get("plugin") != expected_plugin:
        raise McpPolicyError(
            f"registry.yaml 的 {name} 必须声明 scope: plugin 且 plugin: {expected_plugin}（R32/R36）"
        )
    if entry.get("transport", "stdio") != "stdio":
        raise McpPolicyError(f"registry.yaml 的 {name} 必须使用 stdio（R35）")
    if "managed" in entry and entry.get("managed") is not False:
        raise McpPolicyError(f"registry.yaml 的 {name} 必须声明 managed: false（R32/R57）")


def validate_mcp_policy(
    manifest_data: Mapping[str, Any],
    registry_data: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """校验 agent-map.yaml / registry.yaml 的 MCP 声明，返回唯一受控的 codegraph 配置。"""
    mcps = manifest_data.get("mcps")
    if not isinstance(mcps, Mapping):
        raise McpPolicyError("agent-map.yaml 缺少 mcps 映射")

    unknown = set(mcps) - ALLOWED_MCP_NAMES
    if unknown:
        retired = sorted(set(mcps) & RETIRED_MCP_NAMES)
        detail = f"（含退役 MCP: {retired}）" if retired else ""
        raise McpPolicyError(f"agent-map.yaml 含未保留 MCP: {sorted(unknown)}{detail}（R32）")
    if "codegraph" not in mcps:
        raise McpPolicyError("agent-map.yaml 必须保留 codegraph 全局临时声明（R33）")

    assert_no_forbidden_transport(dict(mcps), "agent-map.mcps")

    codegraph = mcps.get("codegraph")
    if not isinstance(codegraph, Mapping):
        raise McpPolicyError("agent-map.yaml 的 mcps.codegraph 必须为映射")
    for key, expected in EXPECTED_CODEGRAPH.items():
        if codegraph.get(key) != expected:
            raise McpPolicyError(
                f"codegraph 声明不符合全局临时 stdio 契约: {key}={codegraph.get(key)!r}，期望 {expected!r}"
            )
    if codegraph.get("plugin") is not None:
        raise McpPolicyError("codegraph 必须保持全局临时保留，不得绑定插件（plugin: null，R33）")
    forbidden_codegraph_keys = {"type", "url", "serverUrl", "headers", "plugin"}
    extra = (set(codegraph) - set(EXPECTED_CODEGRAPH) - {"plugin"}) & forbidden_codegraph_keys
    if extra:
        raise McpPolicyError(f"codegraph 声明含非法字段: {sorted(extra)}")
    if codegraph.get("type") == "sse":
        raise McpPolicyError("codegraph 禁止 SSE（R35）")

    context7 = mcps.get("context7")
    if context7 is not None:
        if not isinstance(context7, Mapping):
            raise McpPolicyError("agent-map.yaml 的 mcps.context7 必须为映射")
        if context7.get("managed_by") != "official_marketplace":
            raise McpPolicyError("context7 必须由官方 Marketplace 管理（managed_by: official_marketplace，R34）")
        if context7.get("plugin") is not None:
            raise McpPolicyError("context7 不属于任何本地插件（plugin: null，R34）")
        wrapper_keys = {
            "command", "args", "transport", "type", "url", "serverUrl", "env", "headers", "clients",
        } & set(context7)
        if wrapper_keys:
            raise McpPolicyError(
                f"不得为 context7 生成自定义包装或本地配置: {sorted(wrapper_keys)}（R34）"
            )

    for plugin_mcp_name, expected_plugin in PLUGIN_MCP_PLUGINS.items():
        if plugin_mcp_name in mcps:
            _validate_plugin_mcp(
                plugin_mcp_name,
                mcps[plugin_mcp_name],
                expected_plugin,
                f"agent-map.mcps.{plugin_mcp_name}",
            )

    if registry_data is not None:
        reg_mcp = registry_data.get("mcp") or []
        if not isinstance(reg_mcp, list):
            raise McpPolicyError("registry.yaml 的 mcp 必须为列表")
        reg_names = [entry.get("name") for entry in reg_mcp if isinstance(entry, Mapping)]
        bad = set(reg_names) - ALLOWED_MCP_NAMES
        if bad:
            raise McpPolicyError(f"registry.yaml 含未保留 MCP: {sorted(bad)}（R32）")
        if len(reg_names) != len(set(reg_names)):
            raise McpPolicyError("registry.yaml 的 mcp 存在重复条目")
        assert_no_forbidden_transport(reg_mcp, "registry.mcp")
        if "codegraph" not in reg_names:
            raise McpPolicyError("registry.yaml 必须保留 codegraph 健康断言（R57）")
        reg_by_name = {
            str(entry.get("name")): entry
            for entry in reg_mcp
            if isinstance(entry, Mapping)
        }
        for plugin_mcp_name, expected_plugin in PLUGIN_MCP_PLUGINS.items():
            in_manifest = plugin_mcp_name in mcps
            in_registry = plugin_mcp_name in reg_names
            if in_manifest != in_registry:
                raise McpPolicyError(
                    f"agent-map.yaml 与 registry.yaml 的 {plugin_mcp_name} 声明必须成对出现（R32/R57）"
                )
            if in_registry:
                _validate_plugin_registry_entry(
                    reg_by_name.get(plugin_mcp_name), plugin_mcp_name, expected_plugin
                )

    managed = {
        "codegraph": {
            "transport": "stdio",
            "command": str(codegraph["command"]),
            "args": list(codegraph["args"]),
            "enabled": True,
        }
    }
    return managed


def _filter_managed(mcps: Mapping[str, Any]) -> dict[str, Any]:
    """context7 与插件级 MCP 永远不进入受控生成集合；其他声明透传供底层渲染函数单测使用。"""
    return {name: cfg for name, cfg in mcps.items() if name not in NON_MANAGED_MCP_NAMES}


def render_grok_toml_block(grok_mcps: Mapping[str, Any]) -> str:
    """根据目标 MCP 生成 Grok config.toml 中的安全标记块。"""
    lines: list[str] = [BEGIN_MARKER, HEADER_COMMENT]
    filtered = _filter_managed(grok_mcps)
    assert_no_forbidden_transport(filtered, "grok.mcp")
    for name, cfg in sorted(filtered.items()):
        if name in NON_MANAGED_MCP_NAMES:
            continue
        lines.append(f"[mcp_servers.{name}]")
        transport = str(cfg.get("transport", "stdio"))
        if transport == "sse":
            raise ValueError(f"MCP {name}: 禁止 SSE 传输（R35）")
        emit = cfg.get("emit", "full")
        enabled = False if emit == "disabled" else bool(cfg.get("enabled", True))

        if transport in ("http", "streamable-http"):
            url = cfg.get("url", "")
            if isinstance(url, str) and _contains_sse_endpoint(url):
                raise ValueError(f"MCP {name}: 禁止 /sse 端点（R35）")
            lines.append(f'url = "{url}"')
        else:
            command = cfg.get("command", "")
            lines.append(f'command = "{command}"')
            args = cfg.get("args") or []
            if args:
                args_repr = ", ".join(f'"{a}"' for a in args)
                lines.append(f"args = [{args_repr}]")

        lines.append(f"enabled = {'true' if enabled else 'false'}")
        if "startup_timeout_sec" in cfg:
            lines.append(f"startup_timeout_sec = {cfg['startup_timeout_sec']}")

        headers = cfg.get("headers") or {}
        if headers:
            lines.append(f"[mcp_servers.{name}.headers]")
            for hk, hv in sorted(headers.items()):
                lines.append(f'{hk} = "{hv}"')

        env = cfg.get("env") or {}
        if env:
            lines.append(f"[mcp_servers.{name}.env]")
            for ek, ev in sorted(env.items()):
                lines.append(f'{ek} = "{ev}"')

        lines.append("")  # 空行分隔段落

    if lines[-1] == "":
        lines.pop()

    lines.append(END_MARKER)
    return "\n".join(lines)


def update_grok_config(current_content: str, grok_mcps: Mapping[str, Any]) -> tuple[str, bool]:
    """更新 Grok config.toml 内容。返回 (新内容, 是否发生变更)。"""
    has_begin = BEGIN_MARKER in current_content
    has_end = END_MARKER in current_content

    if has_begin != has_end:
        raise ValueError(
            "Grok 配置文件标记块损坏：检测到 BEGIN 或 END 单侧缺失，拒绝继续操作以防配置损毁！"
        )

    managed_mcps = _filter_managed(grok_mcps)
    # 如果没有需要管理的 grok mcp，且原来没有标记块，则无变动
    if not managed_mcps and not has_begin:
        return current_content, False

    expected_block = render_grok_toml_block(managed_mcps) if managed_mcps else ""

    if has_begin:
        pattern = re.compile(
            rf"{re.escape(BEGIN_MARKER)}[\s\S]*?{re.escape(END_MARKER)}\r?\n?",
            re.MULTILINE,
        )
        if expected_block:
            new_content = pattern.sub(expected_block + "\n", current_content)
        else:
            new_content = pattern.sub("", current_content)
    else:
        prefix = current_content
        if prefix and not prefix.endswith("\n"):
            prefix += "\n"
        if prefix and not prefix.endswith("\n\n"):
            prefix += "\n"
        new_content = prefix + expected_block + "\n"

    return new_content, (new_content != current_content)


def build_claude_server_entry(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """为 Claude .claude.json 构建单一 MCP 服务条目（禁止 SSE / serverUrl）。"""
    assert_no_forbidden_transport(dict(cfg), "claude.mcp")
    transport = str(cfg.get("transport", "stdio"))
    if transport == "sse":
        raise ValueError("禁止 SSE 传输（R35）")
    entry: dict[str, Any] = {}
    if transport in ("http", "streamable-http"):
        entry["type"] = transport
        entry["url"] = cfg.get("url", "")
        headers = cfg.get("headers")
        if headers:
            entry["headers"] = dict(headers)
    else:
        entry["type"] = "stdio"
        entry["command"] = cfg.get("command", "")
        args = cfg.get("args") or []
        entry["args"] = list(args)
        env = cfg.get("env")
        if env:
            entry["env"] = dict(env)
    return entry


def update_claude_config(
    current_data: dict[str, Any],
    claude_mcps: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    """更新 Claude .claude.json 字典。返回 (新数据字典, 是否发生变更)。"""
    new_data = dict(current_data)
    servers = dict(new_data.get("mcpServers") or {})
    changed = False

    for name, cfg in claude_mcps.items():
        if name in NON_MANAGED_MCP_NAMES:
            continue  # context7 官方托管；插件级 MCP 仅声明校验，不进入全局分发（R32/R34/R36）
        emit = cfg.get("emit", "full")
        enabled = False if emit == "disabled" else bool(cfg.get("enabled", True))
        if not enabled:
            if name in servers:
                del servers[name]
                changed = True
            continue

        target_entry = build_claude_server_entry(cfg)
        if servers.get(name) != target_entry:
            servers[name] = target_entry
            changed = True

    if changed:
        new_data["mcpServers"] = servers

    return new_data, changed


def backup_file(file_path: Path) -> Path:
    """创建时间戳备份文件。"""
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    bak_path = file_path.with_name(f"{file_path.name}.bak-{ts}")
    bak_path.write_bytes(file_path.read_bytes())
    return bak_path


def atomic_write(file_path: Path, content: str | bytes) -> None:
    """带临时文件与静态语法校验的原子写入。"""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = file_path.with_name(f"{file_path.name}.tmp.{os.getpid()}")
    try:
        if isinstance(content, str):
            tmp_path.write_text(content, encoding="utf-8")
        else:
            tmp_path.write_bytes(content)

        if file_path.suffix == ".toml" or file_path.name.endswith(".toml"):
            with open(tmp_path, "rb") as f:
                tomli.load(f)
        elif file_path.suffix == ".json" or file_path.name.endswith(".json"):
            with open(tmp_path, "r", encoding="utf-8") as f:
                json.load(f)

        tmp_path.replace(file_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def find_latest_backup(file_path: Path) -> Path | None:
    """查找最近的一个备份文件。"""
    parent = file_path.parent
    if not parent.exists():
        return None
    prefix = f"{file_path.name}.bak-"
    baks = [p for p in parent.iterdir() if p.name.startswith(prefix)]
    if not baks:
        return None
    baks.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return baks[0]


def rollback_file(file_path: Path) -> bool:
    """将文件回滚至最新备份。"""
    bak = find_latest_backup(file_path)
    if not bak:
        print(f"未找到可用备份: {file_path}")
        return False
    print(f"回滚: {file_path} <- {bak.name}")
    content = bak.read_bytes()
    atomic_write(file_path, content)
    return True


def load_declarations() -> tuple[dict[str, Any], dict[str, Any]]:
    manifest = yaml.safe_load(MANIFEST.read_text(encoding="utf-8")) or {}
    registry = yaml.safe_load(REGISTRY.read_text(encoding="utf-8")) or {}
    if not isinstance(manifest, dict) or not isinstance(registry, dict):
        raise McpPolicyError("agent-map.yaml / registry.yaml 顶层必须为映射")
    return manifest, registry


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Lean v2 全机 MCP 编译器与配置分发工具")
    parser.add_argument("--check", action="store_true", help="只读校验仓库声明与目标配置（默认）")
    parser.add_argument("--apply", action="store_true", help="原子写入 codegraph 目标配置并保留时间戳备份")
    parser.add_argument("--rollback", action="store_true", help="将目标配置回滚至最近一份备份")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="与 --check 联用：目标配置存在漂移时返回退出码 1",
    )
    args = parser.parse_args(argv)

    if args.rollback:
        rb_grok = rollback_file(GROK_CONFIG_PATH) if GROK_CONFIG_PATH.exists() else False
        rb_claude = rollback_file(CLAUDE_CONFIG_PATH) if CLAUDE_CONFIG_PATH.exists() else False
        print("回滚完成" if (rb_grok or rb_claude) else "未执行任何回滚")
        sys.exit(0)

    is_apply = bool(args.apply)

    try:
        manifest_data, registry_data = load_declarations()
        managed_mcps = validate_mcp_policy(manifest_data, registry_data)
    except (OSError, yaml.YAMLError, McpPolicyError) as err:
        print(f"🚨 MCP 策略/声明校验失败: {err}", file=sys.stderr)
        sys.exit(2)

    # 安全凭据检测（覆盖全部声明，包括 context7 元数据）
    for name, cfg in (manifest_data.get("mcps") or {}).items():
        if isinstance(cfg, Mapping):
            validate_credential_safety(str(name), cfg)

    # 只管理 codegraph；Grok 与 Claude 均受控
    grok_mcps = dict(managed_mcps)
    claude_mcps = dict(managed_mcps)
    drift_found = False

    if GROK_CONFIG_PATH.exists():
        grok_raw = GROK_CONFIG_PATH.read_text(encoding="utf-8")
        try:
            new_grok_raw, grok_changed = update_grok_config(grok_raw, grok_mcps)
        except ValueError as err:
            sys.exit(f"🚨 Grok 配置处理失败: {err}")

        if grok_changed:
            drift_found = True
            if is_apply:
                bak = backup_file(GROK_CONFIG_PATH)
                atomic_write(GROK_CONFIG_PATH, new_grok_raw)
                print(f"[写入] Grok 配置更新成功（已备份至 {bak.name}）")
            else:
                print(f"[漂移] Grok 配置（{GROK_CONFIG_PATH}）存在漂移，需要同步")
        else:
            print(f"[一致] Grok 配置（{GROK_CONFIG_PATH}）与 codegraph 声明一致")
    else:
        print(f"[跳过] Grok 配置文件不存在: {GROK_CONFIG_PATH}")

    if CLAUDE_CONFIG_PATH.exists():
        claude_raw = CLAUDE_CONFIG_PATH.read_text(encoding="utf-8")
        try:
            claude_data = json.loads(claude_raw)
        except json.JSONDecodeError as err:
            sys.exit(f"🚨 Claude 配置文件 JSON 损坏: {err}")

        new_claude_data, claude_changed = update_claude_config(claude_data, claude_mcps)

        if claude_changed:
            drift_found = True
            if is_apply:
                bak = backup_file(CLAUDE_CONFIG_PATH)
                formatted = json.dumps(new_claude_data, indent=2, ensure_ascii=False) + "\n"
                atomic_write(CLAUDE_CONFIG_PATH, formatted)
                print(f"[写入] Claude 配置更新成功（已备份至 {bak.name}）")
            else:
                print(f"[漂移] Claude 配置（{CLAUDE_CONFIG_PATH}）存在漂移，需要同步")
        else:
            print(f"[一致] Claude 配置（{CLAUDE_CONFIG_PATH}）与 codegraph 声明一致")
    else:
        print(f"[跳过] Claude 配置文件不存在: {CLAUDE_CONFIG_PATH}")

    if not is_apply:
        if drift_found:
            print("\n发现目标配置漂移（加 --apply 执行写入同步）")
            sys.exit(1 if args.strict else 0)
        print("\nMCP 声明校验通过（codegraph 全局管理 / context7 官方托管 / exp-contract-ledger 插件声明校验），全机 codegraph 配置一致")
        sys.exit(0)
    print("\n全机 MCP 编译与分发完成")
    sys.exit(0)


if __name__ == "__main__":
    main()
