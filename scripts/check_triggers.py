#!/usr/bin/env python3
"""check_triggers — 创建前触发词冲突预检（活跃插件技能）。

扫描 `plugins/<plugin>/skills/<skill>/SKILL.md`（排除退役技能与图表辅助目录），
评估候选 description 与现有活跃 5 技能的重叠，返回 Top-5 相似技能与重叠词。

用法：
  uv run python scripts/check_triggers.py "候选 description 文本"
退出码：0 无显著重叠；1 有 ≥0.30 的相似（建议改写）；2 用法/环境错误。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "agent-map.yaml"

WORD_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{2,}|[一-龥]{2,4}")
STOPWORDS = {
    "skill", "SKILL", "use", "the", "and", "for", "when", "user",
    "使用", "技能", "用户", "当用户",
}


def words_of(text: str) -> set[str]:
    return {w for w in WORD_RE.findall(text) if w not in STOPWORDS}


def active_skill_files() -> list[Path]:
    """枚举插件活跃技能的 SKILL.md，排除退役技能。"""
    retired: set[str] = set()
    if MANIFEST.is_file():
        try:
            data = yaml.safe_load(MANIFEST.read_text(encoding="utf-8")) or {}
            retired = set(data.get("retired") or []) | set(data.get("retired_diagram_helpers") or [])
        except yaml.YAMLError:
            retired = set()
    files: list[Path] = []
    plugins_root = ROOT / "plugins"
    if not plugins_root.is_dir():
        return files
    for skill_md in sorted(plugins_root.glob("*/skills/*/SKILL.md")):
        if skill_md.parent.name in retired:
            continue
        files.append(skill_md)
    return files


def main() -> None:
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    cand = sys.argv[1]
    cw = words_of(cand)
    if not cw:
        print("候选 description 无可提取关键词")
        sys.exit(2)

    rows = []
    for other in active_skill_files():
        txt = other.read_text(encoding="utf-8", errors="replace")
        m = re.match(r"^---\r?\n([\s\S]*?)\r?\n---", txt)
        if not m:
            continue
        try:
            fm = yaml.safe_load(m.group(1)) or {}
        except yaml.YAMLError:
            continue
        if not isinstance(fm, dict):
            continue
        ow = words_of(str(fm.get("description") or ""))
        if not ow:
            continue
        inter = cw & ow
        j = len(inter) / len(cw | ow)
        if inter:
            rows.append((j, str(fm.get("name") or other.parent.name), sorted(inter)[:8]))

    rows.sort(reverse=True)
    print(f"候选关键词 {len(cw)} 个；与现有 {len(active_skill_files())} 个活跃技能重叠 Top-5：")
    worst = 0.0
    for j, name, inter in rows[:5]:
        worst = max(worst, j)
        flag = "HIGH" if j >= 0.30 else ("WARN" if j >= 0.18 else "info")
        print(f"  [{flag}] {name:<28} J={j:.2f}  重叠: {' '.join(inter)}")
    if not rows:
        print("  （无重叠）")
    if worst >= 0.30:
        print("\n存在高重叠技能：请差异化 description，或在正文写明分工与边界。")
        sys.exit(1)
    print("\n无高重叠（≥0.18 的请人工确认分工）。")
    sys.exit(0)


if __name__ == "__main__":
    main()
