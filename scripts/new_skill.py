#!/usr/bin/env python3
"""new_skill — Lean v2 插件技能脚手架生成器（R14/R15 最小合规骨架）。

生成目标：`plugins/<plugin>/skills/<name>/SKILL.md`，frontmatter 严格使用
agentskills 六字段白名单中的 `name`、`description`、`license`、`compatibility`、
`metadata`（包含 plugin/version/requires-bins/related-skills），不创建 `agents/`，
不写入任何 family/role/load-mode/disable-model-invocation 遗留字段。

支持两种模式：
  - `--plugin <existing>`：向已有插件追加技能（包括扩展原 standalone 插件）；
  - `--standalone`：创建独立孵化插件 `plugins/<name>/`（`visibility: private`、
    `category: standalone`、`lifecycle: incubating`），生成 README/CHANGELOG/LICENSE
    与 `skills/<name>/SKILL.md`，并登记到 `agent-map.yaml`。

用法：
  uv run python scripts/new_skill.py my-skill --plugin task-hub --desc "做 X。当用户需要 Y 时使用。"
  uv run python scripts/new_skill.py my-skill --plugin task-hub --desc "..." --apply
  uv run python scripts/new_skill.py my-idea --standalone --desc "..." --apply
生成后必须：plugin-catalog.py --apply（如 manifest 变更）→ validate.py plugins → skills-sync --check。
"""

from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "agent-map.yaml"
PLUGIN_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

SKILL_TEMPLATE = """---
name: {name}
description: >-
  {desc}
license: MIT
compatibility: Fill in runtime and external binary requirements, or remove when unnecessary.
metadata:
  plugin: {plugin}
  version: "0.1.0"
  requires-bins: "{bins}"
  related-skills: ""
---

# {title}

## 能力概述

{desc}

## 触发场景

<!-- 补触发词：核心能力 -> 英文触发句 -> 中文触发句 -> 必要边界（R16） -->

## 依赖说明

<!-- 外部二进制请登记到 docs/engineering/design/0002-governance-env-dependencies.md，
     并在 metadata.requires-bins 使用逗号分隔字符串声明（R15/R18）。 -->

## 使用流程

1. 说明输入与前置条件。
2. 说明执行步骤与验收标准。

## 参考文档

<!-- 超过 400 行前拆分到 references/；插件内链接必须相对当前文件且不得越出插件根（R17/R16）。 -->
"""

STANDALONE_README_TEMPLATE = """# {name}

{desc}

- 可见性 / Visibility：`private`
- 版本 / Version：`0.1.0`
- 分类 / Category：`standalone`
- 生命周期 / Lifecycle：`incubating`
- 技能 / Skills：`{name}`
"""

STANDALONE_CHANGELOG_TEMPLATE = """# Changelog

## [0.1.0] - {today}

### Added

- 初始创建独立孵化插件 `{name}`（`category: standalone`，`lifecycle: incubating`）。
- 收录 `{name}` 技能。
"""

MIT_LICENSE_TEMPLATE = """MIT License

Copyright (c) 2026 x-dc

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

CLI_TEMPLATE = '''#!/usr/bin/env python3
"""{name} CLI 桩（由 scripts/new_skill.py 生成，自包含插件路径推导）。"""

from __future__ import annotations

import argparse
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser(description="{desc}")
    ap.add_argument("input", nargs="?", help="输入文件")
    ap.add_argument("--output", help="显式输出路径/目录")
    args = ap.parse_args()
    plugin_root = Path(__file__).resolve().parents[5]
    print(f"plugin_root={plugin_root} input={{args.input}} output={{args.output}}")
    raise SystemExit("未实现：替换为真实逻辑")


if __name__ == "__main__":
    main()
'''

TEST_TEMPLATE = '''"""Tests for {name} CLI（由 scripts/new_skill.py 生成）。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

CLI = Path(__file__).resolve().parent / "cli.py"


def test_help_exits_zero() -> None:
    result = subprocess.run([sys.executable, str(CLI), "--help"], capture_output=True)
    assert result.returncode == 0, result.stderr.decode()
'''


def title_of(name: str) -> str:
    return " ".join(word.capitalize() for word in name.split("-"))


def _load_manifest() -> dict:
    data = yaml.safe_load(MANIFEST.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        raise SystemExit("agent-map.yaml 缺少 plugins 映射")
    return data


def _retired_names(manifest_data: dict) -> set[str]:
    retired = set(manifest_data.get("retired") or [])
    retired.update(manifest_data.get("retired_diagram_helpers") or [])
    return retired


def insert_plugin_skill(yaml_text: str, plugin: str, skill: str) -> str:
    """将技能名追加到 plugins.<plugin>.skills 列表（优先保持行内列表形式）。"""
    lines = yaml_text.split("\n")
    start = None
    for idx, line in enumerate(lines):
        if re.match(rf"^  {re.escape(plugin)}:\s*$", line):
            start = idx
            break
    if start is None:
        raise SystemExit(f"agent-map.yaml 找不到插件: {plugin}")
    end = start + 1
    while end < len(lines):
        if lines[end].startswith("  ") and not lines[end].startswith("    ") and lines[end].strip():
            break
        if lines[end].strip() and not lines[end].startswith(" "):
            break
        end += 1
    for idx in range(start + 1, end):
        line = lines[idx]
        if re.match(r"^    skills:\s*\[(.*)\]\s*$", line):
            inner = re.match(r"^    skills:\s*\[(.*)\]\s*$", line).group(1).strip()  # type: ignore[union-attr]
            if skill in [item.strip() for item in inner.split(",") if item.strip()]:
                return yaml_text
            new_inner = f"{inner}, {skill}" if inner else skill
            lines[idx] = f"    skills: [{new_inner}]"
            return "\n".join(lines)
        if re.match(r"^    skills:\s*$", line):
            insert_at = idx + 1
            while insert_at < end and lines[insert_at].startswith("      "):
                insert_at += 1
            lines.insert(insert_at, f"      - {skill}")
            return "\n".join(lines)
    raise SystemExit(f"插件 {plugin} 缺少 skills 列表，请手工检查 agent-map.yaml")


def insert_standalone_plugin(yaml_text: str, plugin: str, skill: str, description: str) -> str:
    """在 plugins: 段末尾追加独立孵化插件条目（保持 YAML 结构清晰）。"""
    if re.search(rf"^  {re.escape(plugin)}:\s*$", yaml_text, re.M):
        raise SystemExit(f"agent-map.yaml 已存在插件: {plugin}")
    desc_literal = json.dumps(description, ensure_ascii=False)
    # 0012 P2：standalone 插件必须声明不等于 ID 的 displayName（由 ID 派生 PascalCase 初值）
    display_name = " ".join(part.capitalize() for part in plugin.split("-"))
    entry = "\n".join([
        f"  {plugin}:",
        "    visibility: private",
        '    version: "0.1.0"',
        "    category: standalone",
        "    lifecycle: incubating",
        f"    displayName: {json.dumps(display_name, ensure_ascii=False)}",
        f"    description: {desc_literal}",
        "    author:",
        "      name: x-dc",
        f"    skills: [{skill}]",
    ])
    lines = yaml_text.split("\n")
    insert_at = None
    for idx, line in enumerate(lines):
        if re.match(r"^retired:\s*$", line):
            insert_at = idx
            break
    if insert_at is None:
        return f"{yaml_text.rstrip()}\n\n{entry}\n"
    before = lines[:insert_at]
    while before and before[-1].strip() == "":
        before.pop()
    after = lines[insert_at:]
    return "\n".join(before + ["", entry, ""] + after)


def _apply_plugin_catalog() -> int:
    """调用同目录 plugin-catalog.py 生成双端 Manifest 与根登记。"""
    script_path = Path(__file__).resolve().parent / "plugin-catalog.py"
    spec = importlib.util.spec_from_file_location("plugin_catalog_new_skill", script_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"无法加载 plugin-catalog.py: {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return len(module.apply_outputs(ROOT))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Lean v2 插件技能骨架生成器")
    ap.add_argument("name", help="技能名（kebab-case，将同时作为目录名与 frontmatter name）")
    target = ap.add_mutually_exclusive_group(required=True)
    target.add_argument("--plugin", help="归属现有插件 ID（agent-map.yaml plugins 的键）")
    target.add_argument("--standalone", action="store_true",
                        help="创建独立孵化插件 plugins/<name>/（private / standalone / incubating）")
    ap.add_argument("--desc", required=True, help="技能描述（public 插件 ≤500 字符，private ≤1024）")
    ap.add_argument("--env", choices=["A", "B", "C"], default="C", help="可选脚本骨架环境分类（默认 C 纯文档）")
    ap.add_argument("--bins", default="", help="metadata.requires-bins 逗号分隔字符串")
    ap.add_argument("--apply", action="store_true", help="实际写入（默认 dry-run）")
    args = ap.parse_args(argv)

    name = args.name
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or len(name) > 64:
        raise SystemExit(f"name 不合规（R14）: {name}")
    manifest_data = _load_manifest()
    plugins = manifest_data["plugins"]
    retired = _retired_names(manifest_data)
    if name in retired:
        raise SystemExit(f"退役技能不得重新加入活跃插件（R05）: {name}")

    manifest_text = MANIFEST.read_text(encoding="utf-8")
    if args.standalone:
        if name in plugins:
            raise SystemExit(f"插件已存在: {name}（如需扩展该插件请使用 --plugin {name}）")
        plugin_id = name
        visibility = "private"
        if len(args.desc) > 1024:
            raise SystemExit(f"description 超过 1024 字符（private 插件）: {len(args.desc)}")
        plugin_root = ROOT / "plugins" / plugin_id
        if plugin_root.exists():
            raise SystemExit(f"目录已存在: {plugin_root}")
        d = plugin_root / "skills" / name
        files: dict[Path, str] = {
            plugin_root / "README.md": STANDALONE_README_TEMPLATE.format(name=name, desc=args.desc),
            plugin_root / "CHANGELOG.md": STANDALONE_CHANGELOG_TEMPLATE.format(
                name=name, today=dt.date.today().isoformat()
            ),
            plugin_root / "LICENSE": MIT_LICENSE_TEMPLATE,
            d / "SKILL.md": SKILL_TEMPLATE.format(
                name=name,
                plugin=plugin_id,
                desc=args.desc,
                bins=args.bins,
                title=title_of(name),
            ),
        }
        created_scripts = args.env in ("A", "B")
        if created_scripts:
            files[d / "scripts" / "__init__.py"] = ""
            files[d / "scripts" / "cli.py"] = CLI_TEMPLATE.format(name=name, desc=args.desc)
            files[d / "scripts" / f"test_{name.replace('-', '_')}.py"] = TEST_TEMPLATE.format(name=name)

        new_manifest_text = insert_standalone_plugin(manifest_text, plugin_id, name, args.desc)
        print(f"新建独立孵化插件计划: {plugin_id}（visibility={visibility}, category=standalone, lifecycle=incubating）")
        print(f"  - {plugin_root / 'README.md'}")
        print(f"  - {plugin_root / 'CHANGELOG.md'}")
        print(f"  - {plugin_root / 'LICENSE'}")
        print(f"  - {d / 'SKILL.md'}")
        if created_scripts:
            print("  - scripts/__init__.py + cli.py + test 桩")
        print(f"  - agent-map.yaml: plugins.{plugin_id} += standalone/incubating")
        print("  - 不生成 agents/ 或 agents/openai.yaml（R09）")

        if not args.apply:
            print("\n后续必须执行：")
            print("  1) uv run python scripts/plugin-catalog.py --apply")
            print("  2) uv run python scripts/validate.py plugins")
            print("  3) uv run python scripts/skills-sync --check")
            print("\n（dry-run，加 --apply 写入）")
            return

        for path, content in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        MANIFEST.write_text(new_manifest_text, encoding="utf-8")
        written = _apply_plugin_catalog()
        print(f"\n已生成 {plugin_root}（{len(files)} 个文件）、更新 agent-map.yaml，"
              f"并生成 {written} 个双端 Manifest/根登记文件")
        print("后续必须执行：uv run python scripts/validate.py plugins && uv run python scripts/skills-sync --check")
        return

    plugin = args.plugin
    assert plugin is not None
    if plugin not in plugins:
        raise SystemExit(f"插件不存在: {plugin}（可选: {', '.join(sorted(str(key) for key in plugins))}）")
    if plugin.startswith("dc-"):
        raise SystemExit("插件 ID 不得使用 dc- 前缀（R02）")
    plugin_cfg = plugins[plugin] or {}
    existing_skills = plugin_cfg.get("skills") or []
    if name in existing_skills:
        raise SystemExit(f"agent-map.yaml 中插件 {plugin} 已登记技能: {name}")
    for other_plugin, other_cfg in plugins.items():
        if other_plugin == plugin or not isinstance(other_cfg, dict):
            continue
        if name in (other_cfg.get("skills") or []):
            raise SystemExit(f"技能名已归属插件 {other_plugin}: {name}")

    visibility = str(plugin_cfg.get("visibility") or "private")
    limit = 500 if visibility == "public" else 1024
    if len(args.desc) > limit:
        raise SystemExit(f"description 超过 {limit} 字符（{visibility} 插件）: {len(args.desc)}")

    d = ROOT / "plugins" / plugin / "skills" / name
    if d.exists():
        raise SystemExit(f"目录已存在: {d}")

    files = {
        d / "SKILL.md": SKILL_TEMPLATE.format(
            name=name,
            plugin=plugin,
            desc=args.desc,
            bins=args.bins,
            title=title_of(name),
        )
    }
    created_scripts = args.env in ("A", "B")
    if created_scripts:
        files[d / "scripts" / "__init__.py"] = ""
        files[d / "scripts" / "cli.py"] = CLI_TEMPLATE.format(name=name, desc=args.desc)
        files[d / "scripts" / f"test_{name.replace('-', '_')}.py"] = TEST_TEMPLATE.format(name=name)

    new_manifest_text = insert_plugin_skill(manifest_text, plugin, name)

    print(f"新建技能计划: {name}（plugin={plugin}, visibility={visibility}）")
    print(f"  - {d / 'SKILL.md'}")
    if created_scripts:
        print("  - scripts/__init__.py + cli.py + test 桩")
    print(f"  - agent-map.yaml: plugins.{plugin}.skills += {name}")
    print("  - 不生成 agents/ 或 agents/openai.yaml（R09）")
    print("\n后续必须执行：")
    print("  1) uv run python scripts/plugin-catalog.py --apply")
    print("  2) uv run python scripts/validate.py plugins")
    print("  3) uv run python scripts/skills-sync --check")
    if not args.apply:
        print("\n（dry-run，加 --apply 写入）")
        return

    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    MANIFEST.write_text(new_manifest_text, encoding="utf-8")
    print(f"\n已生成 {d}（{len(files)} 个文件）并更新 agent-map.yaml")


if __name__ == "__main__":
    main()
