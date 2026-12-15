"""Shared utilities for Lean v2 plugin diagram skills + 统一产物树（输出规范）。"""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

#: 主库根（本文件位于 <repo>/scripts/）。输出路径判定与审计副本的唯一基准。
#: 经插件相对路径或任意 cwd 进入时，resolve() 回到仓库，判定依然成立。
MASTER_ROOT = Path(__file__).resolve().parent.parent

#: 统一产物树根目录名（输出规范 C-1）
OUTPUT_ROOT_NAME = "skills-output"

#: 时间戳格式（输出规范 C-2：进程级单次，无冒号保证 Windows 安全）
TIMESTAMP_FMT = "%Y%m%d-%H%M%S"

_RUN_TS: Optional[str] = None


def is_under(path: Path, root: Path) -> bool:
    """path（解析后）是否位于 root 之下。"""
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def is_under_master(path: Path) -> bool:
    """path（解析后）是否位于主库根之下。"""
    return is_under(path, MASTER_ROOT)


def run_timestamp() -> str:
    """进程级单次时间戳（一个 CLI 进程的所有落盘共享）。"""
    global _RUN_TS
    if _RUN_TS is None:
        _RUN_TS = datetime.now().strftime(TIMESTAMP_FMT)
    return _RUN_TS


def _locate_skill_dir(skill_name: str) -> Optional[Path]:
    """在 plugins/<plugin>/skills/<skill> 中定位技能目录。"""
    base = MASTER_ROOT / "plugins"
    if not base.is_dir():
        return None
    for candidate in sorted(base.glob(f"*/skills/{skill_name}")):
        if candidate.is_dir():
            return candidate
    return None


def skill_family(skill_name: str) -> str:
    """推导技能产物族群（输出规范 C-3）。

    Lean v2 不再使用 metadata.family：优先沿用遗留 frontmatter 的 family（如有），
    否则按插件归属推导（diagram-drawing -> drawing），最后回落 standalone。
    """
    skill_dir = _locate_skill_dir(skill_name)
    if skill_dir is not None:
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_file():
            m = re.match(r"^---\r?\n([\s\S]*?)\r?\n---", skill_md.read_text(encoding="utf-8"))
            if m:
                fm_line = re.search(r"^\s+family:\s*(\S+)", m.group(1), re.M)
                if fm_line:
                    return fm_line.group(1).strip().strip("\"'")
        plugin_id = skill_dir.parents[1].name
        if plugin_id == "diagram-drawing":
            return "drawing"
        if plugin_id:
            return plugin_id
    if skill_name.startswith("diagram-"):
        return "drawing"
    return "standalone"


def output_root(cwd: Optional[Path] = None) -> Path:
    """统一产物树根：<cwd>/skills-output（输出规范 C-1）。"""
    return (Path(cwd) if cwd else Path.cwd()).resolve() / OUTPUT_ROOT_NAME


def run_dir(family: str, skill_name: str, ts: Optional[str] = None,
            cwd: Optional[Path] = None) -> Path:
    """本次运行目录：<cwd>/skills-output/<family>/<skill_name>/<ts>/（自动创建）。"""
    d = output_root(cwd) / family / skill_name / (ts or run_timestamp())
    d.mkdir(parents=True, exist_ok=True)
    return d


def audit_dir(family: str, skill_name: str, ts: Optional[str] = None) -> Path:
    """主库审计副本目录：<master>/skills-output/<family>/<skill_name>/<ts>/（C-4）。"""
    d = MASTER_ROOT / OUTPUT_ROOT_NAME / family / skill_name / (ts or run_timestamp())
    d.mkdir(parents=True, exist_ok=True)
    return d


class OutputPlan:
    """一次运行的产物计划（输出规范 C-1/C-4）。

    primary：主产物路径（显式 --output 或统一树）；audit：主库审计副本路径
    （主产物已在主库统一树内时为 None，不重复拷贝）。commit() 在落盘后调用。
    """

    def __init__(self, primary: Path, audit: Optional[Path]) -> None:
        self.primary = primary
        self.audit = audit

    def commit(self) -> Path:
        """最终产物落盘后调用：按需复制审计副本到主库统一树，返回主路径。"""
        if self.audit and self.primary.is_file():
            self.audit.parent.mkdir(parents=True, exist_ok=True)
            if self.audit.resolve() != self.primary.resolve():
                shutil.copy2(self.primary, self.audit)
        return self.primary


def plan_output(family: str, skill_name: str, default_name: str,
                explicit: Optional[str] = None,
                cwd: Optional[Path] = None) -> OutputPlan:
    """规划一次产物落点（输出规范 C-1/C-4）。

    - explicit（--output）为文件路径时主产物=该路径；为目录时主产物=该目录/default_name
    - 默认主产物 = <cwd>/skills-output/<family>/<skill_name>/<ts>/default_name
    - 主产物不在主库统一树内时，audit = <master>/skills-output/<family>/<skill_name>/<ts>/
    """
    ts = run_timestamp()
    if explicit:
        p = Path(explicit).expanduser()
        primary = p if p.suffix else p / default_name
        primary.parent.mkdir(parents=True, exist_ok=True)
        audit = audit_dir(family, skill_name, ts) / primary.name
        return OutputPlan(primary, audit)
    primary = run_dir(family, skill_name, ts, cwd) / default_name
    primary.parent.mkdir(parents=True, exist_ok=True)
    audit = None if is_under(primary, MASTER_ROOT / OUTPUT_ROOT_NAME) \
        else audit_dir(family, skill_name, ts) / default_name
    return OutputPlan(primary, audit)


# 兼容旧引用：commit_final 等价于 plan.commit 的便捷包装
def commit_final(plan: OutputPlan) -> Path:
    return plan.commit()
