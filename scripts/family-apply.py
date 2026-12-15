#!/usr/bin/env python3
"""family-apply — Lean v2 历史族群标记清理与契约检查助手。

Lean v2 已取消 families / entry / member / standalone 与 manual 三标记模型：
- 不再生成 `agents/openai.yaml`（R09 禁止插件内出现 `agents/`）；
- 不再写入 `metadata.family` / `metadata.role` / `metadata.load-mode` 或
  `disable-model-invocation`（R14 顶层字段白名单）；
- 默认 dry-run 检查历史残留；`--apply` 仅清理上述遗留标记与 `agents/openai.yaml`，
  不新增任何文件。

用法：
  uv run python scripts/family-apply.py           # dry-run 检查
  uv run python scripts/family-apply.py --apply   # 清理遗留标记
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from farm_model import FarmModelError, SkillLoadSpec, iter_skills, load_manifest

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "agent-map.yaml"

LEGACY_METADATA_KEYS = ("family", "role", "load-mode")
LEGACY_TOP_KEYS = ("disable-model-invocation",)


def split_frontmatter(txt: str) -> tuple[str, str, str]:
    """返回 (frontmatter 文本, 正文, 标记)。无 frontmatter 时 fm 为 ""。"""
    m = re.match(r"^---\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)", txt)
    if not m:
        return "", txt, ""
    return m.group(1), txt[m.end():], "ok"


def _strip_legacy(fm: str) -> tuple[str, list[str]]:
    """从 frontmatter 文本中移除 Lean v2 禁止的遗留标记。"""
    changes: list[str] = []
    lines = fm.split("\n")
    out: list[str] = []
    in_metadata = False
    metadata_indent = 0
    for line in lines:
        if re.match(r"^metadata:\s*", line):
            in_metadata = True
            metadata_indent = 0
            out.append(line)
            continue
        if in_metadata:
            if line.strip() == "":
                out.append(line)
                continue
            indent = len(line) - len(line.lstrip(" "))
            if indent == 0:
                in_metadata = False
            else:
                m = re.match(r"^\s+([A-Za-z0-9_-]+):", line)
                if m and m.group(1) in LEGACY_METADATA_KEYS:
                    changes.append(f"移除 metadata.{m.group(1)}")
                    continue
                metadata_indent = max(metadata_indent, indent)
                out.append(line)
                continue
        stripped = line.strip()
        if any(re.match(rf"^{re.escape(key)}\s*:", stripped) for key in LEGACY_TOP_KEYS):
            changes.append(f"移除顶层 {stripped.split(':', 1)[0]}")
            continue
        out.append(line)
    return "\n".join(out), changes


def apply_skill(spec: SkillLoadSpec, *, apply: bool) -> tuple[int, list[str]]:
    """清理单个技能的历史族群/manual 标记，永不生成 agents/openai.yaml。"""
    d = spec.skill_path
    skill_md = d / "SKILL.md"
    logs: list[str] = []
    if not skill_md.is_file():
        logs.append(f"[{spec.plugin}] {spec.name}: SKILL.md 缺失")
        return 0, logs

    txt = skill_md.read_text(encoding="utf-8")
    fm, body, marker = split_frontmatter(txt)
    if not marker:
        logs.append(f"[{spec.plugin}] {spec.name}: 无 frontmatter")
        return 0, logs

    new_fm, changes = _strip_legacy(fm)
    if changes:
        action = "清理" if apply else "待清理"
        logs.append(f"[{action}] {spec.name}（{spec.plugin}）")
        for change in changes:
            logs.append(f"    - {change}")
        if apply:
            skill_md.write_text(f"---\n{new_fm}\n---\n{body}", encoding="utf-8")

    agents_dir = d / "agents"
    openai_yaml = agents_dir / "openai.yaml"
    artifact_removed = False
    if openai_yaml.exists() or agents_dir.is_dir():
        artifact_removed = True
        action = "删除" if apply else "将删除"
        logs.append(f"[{action}] {spec.name}: agents/openai.yaml（Lean v2 R09 禁止 agents/）")
        if apply:
            if openai_yaml.exists():
                openai_yaml.unlink()
            try:
                if agents_dir.is_dir() and not any(agents_dir.iterdir()):
                    agents_dir.rmdir()
            except OSError:
                pass

    if changes or artifact_removed:
        return 1, logs
    logs.append(f"[一致] {spec.name}（{spec.plugin}，无 legacy 标记）")
    return 0, logs


def main() -> None:
    ap = argparse.ArgumentParser(description="Lean v2 遗留族群标记检查/清理助手（不生成 agents/openai.yaml）")
    ap.add_argument("--apply", action="store_true", help="实际清理遗留标记（默认 dry-run）")
    args = ap.parse_args()

    try:
        manifest_data = load_manifest(ROOT)
        specs = list(iter_skills(manifest_data, root=ROOT))
    except FarmModelError as err:
        sys.exit(f"插件模型校验失败: {err}")

    if not specs:
        sys.exit("agent-map.yaml 无活跃插件技能")

    n_changed = 0
    for spec in specs:
        changed, logs = apply_skill(spec, apply=args.apply)
        n_changed += changed
        for line in logs:
            print(line)

    suffix = "" if args.apply else "（加 --apply 执行清理）"
    print(f"\n{'已清理' if args.apply else 'dry-run 计划'}: {n_changed} 个技能需要变更{suffix}")


if __name__ == "__main__":
    main()
