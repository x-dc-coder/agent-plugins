#!/usr/bin/env python3
"""farm_model — Lean v2 插件技能模型（唯一事实源：agent-map.yaml）。

解析 `plugins:` 与 `retired:` 段，将技能路径统一解析为
`plugins/<plugin>/skills/<skill>`，并拒绝把退役技能重新加入活跃插件（R01/R05/R55）。

核心基线为 4 个核心插件与 5 个核心技能；在核心基线之上允许声明额外的
`visibility: private` 独立/孵化插件（`category: standalone`，`lifecycle: incubating`），
`lifecycle` 可取 `incubating | active | retiring`（缺省为 `active`），其中
`incubating` 与 `retiring` 必须为 `private`（R01/R47）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

import yaml

PLUGIN_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# 核心基线不变量（R01）：4 个核心插件与归属的 5 个核心技能必须始终存在。
CORE_PLUGINS: dict[str, tuple[str, ...]] = {
    "agent-infra": ("agent-infra",),
    "diagram-drawing": ("diagram",),
    "dsh-plugin-dev": ("dsh-plugin-troubleshooting", "dsh-ui-optimization"),
    "task-hub": ("task-hub",),
}
CORE_SKILLS: frozenset[str] = frozenset(
    skill for skills in CORE_PLUGINS.values() for skill in skills
)

# 公开集合唯一成员（R47）。
PUBLIC_PLUGIN = "diagram-drawing"

VALID_LIFECYCLES = ("incubating", "active", "retiring")
PRIVATE_ONLY_LIFECYCLES = frozenset({"incubating", "retiring"})
DEFAULT_LIFECYCLE = "active"
VALID_VISIBILITIES = ("private", "public")

# 冻结的退役集合（R04/R05）：27 个退役技能 + 2 个退役图表辅助目录。
FROZEN_RETIRED_SKILLS = frozenset({
    "thesis-writing", "thesis-ref-check", "md-to-thesis-latex", "paper-metrics",
    "paper-reader", "design-ui", "design-diagram", "design-dataviz", "programming",
    "debugging", "git-master", "remove-ai-slops", "test-guardian", "codegraph-explore",
    "orca-orchestration", "unified-search", "kimi-webbridge", "vision-workflow",
    "drawio-xml", "unified-gateway", "agent-balances", "db-skill", "word-extractor",
    "wsl-windows-bridge", "proxy-ops", "cloudreve-storage", "dc-skill-creator",
})
FROZEN_RETIRED_DIAGRAM_HELPERS = frozenset({"diagram-ers", "diagram-draft"})

# 兼容旧类型别名（Lean v2 中技能统一归属插件，不再区分 entry/member/standalone）
RoleType = str
LoadMode = str


class FarmModelError(ValueError):
    """插件/技能模型契约异常（配置格式错误、退役技能回流、重名冲突等）。"""


@dataclass(frozen=True)
class PluginSpec:
    """单个活跃插件的声明规格。"""

    plugin_id: str
    visibility: str
    version: str
    description: str
    skills: tuple[str, ...]
    plugin_path: Path
    helper_dirs: tuple[str, ...] = ()
    lifecycle: str = DEFAULT_LIFECYCLE
    category: str = ""

    @property
    def name(self) -> str:
        return self.plugin_id


@dataclass(frozen=True)
class SkillLoadSpec:
    """活跃技能的解析结果（保留 SkillLoadSpec 名称以兼容既有导入）。"""

    name: str
    plugin: str
    visibility: str
    version: str
    skill_path: Path
    role: str = "plugin"
    load_mode: str = "auto"
    family: str | None = None
    lifecycle: str = DEFAULT_LIFECYCLE

    @property
    def plugin_id(self) -> str:
        return self.plugin


def resolve_skill_path(plugin: str, skill: str, root: Path | None = None) -> Path:
    base = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    return base / "plugins" / plugin / "skills" / skill


def retired_skills(manifest_data: Mapping[str, Any]) -> set[str]:
    """返回冻结的退役技能集合（含退役图表目录）。"""
    if not isinstance(manifest_data, Mapping):
        raise FarmModelError("manifest 必须为映射字典")
    raw = manifest_data.get("retired") or []
    if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
        raise FarmModelError("manifest 中 'retired' 必须为字符串列表")
    helpers = manifest_data.get("retired_diagram_helpers") or []
    if not isinstance(helpers, list) or any(not isinstance(item, str) for item in helpers):
        raise FarmModelError("manifest 中 'retired_diagram_helpers' 必须为字符串列表")
    return set(raw) | set(helpers)


def resolve_lifecycle(plugin_id: str, config: Mapping[str, Any]) -> str:
    """解析插件 lifecycle；缺省为 active，出现时必须属于合法枚举。"""
    if "lifecycle" not in config:
        return DEFAULT_LIFECYCLE
    lifecycle = config.get("lifecycle")
    if not isinstance(lifecycle, str) or lifecycle not in VALID_LIFECYCLES:
        raise FarmModelError(
            f"插件 {plugin_id!r} 的 lifecycle 非法: {lifecycle!r}"
            f"（仅允许 incubating / active / retiring）"
        )
    return lifecycle


def resolve_visibility(plugin_id: str, config: Mapping[str, Any]) -> str:
    """解析插件 visibility；缺省为 private，出现时必须为 public/private。"""
    visibility = config.get("visibility")
    if visibility is None:
        return "private"
    if not isinstance(visibility, str) or visibility not in VALID_VISIBILITIES:
        raise FarmModelError(
            f"插件 {plugin_id!r} 的 visibility 非法: {visibility!r}（仅允许 public / private）"
        )
    return visibility


def _validate_plugins_map(manifest_data: Mapping[str, Any]) -> Mapping[str, Any]:
    plugins = manifest_data.get("plugins")
    if not isinstance(plugins, Mapping) or not plugins:
        raise FarmModelError("manifest 中 'plugins' 必须为非空映射字典")
    return plugins


def _plugin_skill_names(plugin_id: str, config: Any) -> list[str]:
    if not isinstance(plugin_id, str) or not PLUGIN_ID_RE.match(plugin_id):
        raise FarmModelError(f"插件 ID 非法（需 kebab-case）: {plugin_id!r}")
    if plugin_id.startswith("dc-"):
        raise FarmModelError(f"插件 ID 不得使用 dc- 前缀: {plugin_id!r}")
    if not isinstance(config, Mapping):
        raise FarmModelError(f"插件 {plugin_id!r} 的配置必须为字典")
    raw_skills = config.get("skills")
    if not isinstance(raw_skills, list) or not raw_skills:
        raise FarmModelError(f"插件 {plugin_id!r} 的 skills 必须为非空列表")
    names: list[str] = []
    for skill in raw_skills:
        if not isinstance(skill, str) or not PLUGIN_ID_RE.match(skill):
            raise FarmModelError(f"插件 {plugin_id!r} 的技能名非法: {skill!r}")
        names.append(skill)
    if len(names) != len(set(names)):
        dup = sorted({name for name in names if names.count(name) > 1})
        raise FarmModelError(f"插件 {plugin_id!r} 内出现重复技能: {dup}")
    return names


def iter_plugins(
    manifest_data: Mapping[str, Any],
    *,
    root: Path | None = None,
) -> Iterator[PluginSpec]:
    """按插件 ID 字母升序遍历活跃插件。"""
    if not isinstance(manifest_data, Mapping):
        raise FarmModelError("manifest 必须为映射字典")
    base_dir = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    plugins = _validate_plugins_map(manifest_data)
    retired = retired_skills(manifest_data)

    seen_skills: dict[str, str] = {}
    for plugin_id in sorted(plugins.keys()):
        if not isinstance(plugin_id, str):
            raise FarmModelError(f"插件 ID 必须为字符串: {plugin_id!r}")
        config = plugins[plugin_id]
        skills = _plugin_skill_names(plugin_id, config)
        if plugin_id in retired:
            raise FarmModelError(
                f"退役技能/辅助目录 {plugin_id!r} 不得作为插件 ID（规则 R05）"
            )
        for skill in skills:
            if skill in retired:
                raise FarmModelError(
                    f"退役技能 {skill!r} 不得加入活跃插件 {plugin_id!r}（规则 R05）"
                )
            if skill in seen_skills:
                raise FarmModelError(
                    f"检测到重复技能 {skill!r}：在 {plugin_id} 重复出现（初次于 {seen_skills[skill]}）"
                )
            seen_skills[skill] = f"plugin {plugin_id}"

        lifecycle = resolve_lifecycle(plugin_id, config)
        visibility = resolve_visibility(plugin_id, config)
        if lifecycle in PRIVATE_ONLY_LIFECYCLES and visibility == "public":
            raise FarmModelError(
                f"插件 {plugin_id!r} 的 lifecycle={lifecycle} 必须为 visibility: private（规则 R01）"
            )

        helper_dirs = config.get("helper_dirs") or []
        if not isinstance(helper_dirs, list) or any(not isinstance(h, str) for h in helper_dirs):
            raise FarmModelError(f"插件 {plugin_id!r} 的 helper_dirs 必须为字符串列表")

        yield PluginSpec(
            plugin_id=plugin_id,
            visibility=visibility,
            version=str(config.get("version") or ""),
            description=str(config.get("description") or ""),
            skills=tuple(skills),
            plugin_path=base_dir / "plugins" / plugin_id,
            helper_dirs=tuple(helper_dirs),
            lifecycle=lifecycle,
            category=str(config.get("category") or ""),
        )


def iter_skills(
    manifest_data: Mapping[str, Any],
    *,
    root: Path | None = None,
) -> Iterator[SkillLoadSpec]:
    """遍历全部活跃技能，路径统一为 plugins/<plugin>/skills/<skill>。"""
    base_dir = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    for plugin in iter_plugins(manifest_data, root=base_dir):
        for skill in plugin.skills:
            yield SkillLoadSpec(
                name=skill,
                plugin=plugin.plugin_id,
                visibility=plugin.visibility,
                version=plugin.version,
                skill_path=resolve_skill_path(plugin.plugin_id, skill, base_dir),
                lifecycle=plugin.lifecycle,
            )


def iter_members(
    manifest_data: Mapping[str, Any],
    *,
    root: Path | None = None,
) -> Iterator[SkillLoadSpec]:
    """向后兼容助手名：等价于 iter_skills。"""
    yield from iter_skills(manifest_data, root=root)


def _read_skill_metadata_plugin(skill_file: Path) -> str | None:
    """读取 SKILL.md frontmatter 中的 metadata.plugin。"""
    try:
        text = skill_file.read_text(encoding="utf-8-sig")
        match = re.match(r"^---\r?\n([\s\S]*?)\r?\n---", text)
        if not match:
            return None
        frontmatter = yaml.safe_load(match.group(1)) or {}
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    if not isinstance(frontmatter, Mapping):
        return None
    metadata = frontmatter.get("metadata")
    if not isinstance(metadata, Mapping):
        return None
    value = metadata.get("plugin")
    return value if isinstance(value, str) else None


def collect_manifest_issues(
    manifest_data: Mapping[str, Any],
    *,
    root: Path | None = None,
) -> list[tuple[str, str]]:
    """收集 agent-map.yaml 契约违规，返回 (rule, message) 列表。

    校验范围：核心基线（4 插件 / 5 技能）、插件与技能命名、技能重名、
    退役集合零重叠、lifecycle/visibility 约束、R47 公开集合唯一性，
    以及在传入 root 时的磁盘存在性、至少 1 个技能与 metadata.plugin 一致性。
    """
    issues: list[tuple[str, str]] = []
    if not isinstance(manifest_data, Mapping):
        return [("R06", "agent-map.yaml 顶层必须为映射字典")]
    plugins = manifest_data.get("plugins")
    if not isinstance(plugins, Mapping) or not plugins:
        return [("R01", "agent-map.yaml 中 'plugins' 必须为非空映射字典")]

    try:
        retired = retired_skills(manifest_data)
    except FarmModelError as exc:
        issues.append(("R05", str(exc)))
        retired = set()

    base_dir = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    seen_skills: dict[str, str] = {}
    configured_skill_sets: dict[str, set[str]] = {}
    public_plugins: set[str] = set()

    for plugin_id in sorted(plugins.keys(), key=lambda item: str(item)):
        config = plugins[plugin_id]
        if not isinstance(plugin_id, str) or not PLUGIN_ID_RE.match(plugin_id):
            issues.append(("R02", f"插件 ID 非法（需 kebab-case）: {plugin_id!r}"))
            continue
        if plugin_id.startswith("dc-"):
            issues.append(("R02", f"插件 ID 不得使用 dc- 前缀: {plugin_id!r}"))
        if plugin_id in retired:
            issues.append(("R05", f"退役技能/辅助目录 {plugin_id!r} 不得作为插件 ID"))
        if not isinstance(config, Mapping):
            issues.append(("R01", f"插件 {plugin_id!r} 的配置必须为字典"))
            continue

        skills: list[str] = []
        raw_skills = config.get("skills")
        if not isinstance(raw_skills, list) or not raw_skills:
            issues.append(("R01", f"插件 {plugin_id!r} 的 skills 必须为非空列表"))
        else:
            for skill in raw_skills:
                if not isinstance(skill, str) or not PLUGIN_ID_RE.match(skill):
                    issues.append(("R01", f"插件 {plugin_id!r} 的技能名非法: {skill!r}"))
                    continue
                if skill in retired:
                    issues.append(("R05", f"退役技能 {skill!r} 不得加入活跃插件 {plugin_id!r}"))
                    continue
                if skill in seen_skills:
                    issues.append((
                        "R01",
                        f"检测到重复技能 {skill!r}：在 {plugin_id} 重复出现（初次于 {seen_skills[skill]}）",
                    ))
                else:
                    seen_skills[skill] = f"plugin {plugin_id}"
                if skill in skills:
                    issues.append(("R01", f"插件 {plugin_id!r} 内出现重复技能: {skill!r}"))
                else:
                    skills.append(skill)
        configured_skill_sets[plugin_id] = set(skills)

        lifecycle: str | None = None
        try:
            lifecycle = resolve_lifecycle(plugin_id, config)
        except FarmModelError as exc:
            issues.append(("R01", str(exc)))
        visibility: str | None = None
        try:
            visibility = resolve_visibility(plugin_id, config)
        except FarmModelError as exc:
            issues.append(("R01", str(exc)))
        if visibility == "public":
            public_plugins.add(plugin_id)
            if lifecycle in PRIVATE_ONLY_LIFECYCLES:
                issues.append((
                    "R01",
                    f"插件 {plugin_id!r} 的 lifecycle={lifecycle} 必须为 visibility: private",
                ))

        helper_dirs = config.get("helper_dirs") or []
        if not isinstance(helper_dirs, list) or any(not isinstance(item, str) for item in helper_dirs):
            issues.append(("R01", f"插件 {plugin_id!r} 的 helper_dirs 必须为字符串列表"))

        plugin_path = base_dir / "plugins" / plugin_id
        if not plugin_path.is_dir():
            issues.append(("R01", f"agent-map.yaml 声明的插件目录缺失: plugins/{plugin_id}"))
            continue
        skills_dir = plugin_path / "skills"
        disk_skill_dirs = {
            child.name for child in skills_dir.iterdir()
            if child.is_dir() and child.name != "_shared"
        } if skills_dir.is_dir() else set()
        if not disk_skill_dirs:
            issues.append(("R01", f"插件 {plugin_id!r} 在磁盘上至少需要 1 个技能目录"))
        for skill in skills:
            skill_dir = skills_dir / skill
            skill_file = skill_dir / "SKILL.md"
            if not skill_dir.is_dir():
                issues.append(("R01", f"插件 {plugin_id!r} 声明的技能目录缺失: skills/{skill}"))
                continue
            if not skill_file.is_file():
                issues.append(("R01", f"插件 {plugin_id!r} 的技能 {skill!r} 缺少 SKILL.md"))
                continue
            if _read_skill_metadata_plugin(skill_file) != plugin_id:
                issues.append((
                    "R15",
                    f"plugins/{plugin_id}/skills/{skill}/SKILL.md 的 metadata.plugin 必须为 {plugin_id}",
                ))

    for core_plugin, core_skills in CORE_PLUGINS.items():
        if core_plugin not in plugins:
            issues.append(("R01", f"缺少核心插件: {core_plugin}"))
            continue
        present = configured_skill_sets.get(core_plugin, set())
        for core_skill in core_skills:
            if core_skill not in present:
                issues.append(("R01", f"核心插件 {core_plugin!r} 缺少核心技能: {core_skill}"))
            elif core_skill not in seen_skills:
                issues.append(("R01", f"缺少核心技能: {core_skill}"))

    if public_plugins != {PUBLIC_PLUGIN}:
        issues.append((
            "R47",
            f"visibility: public 集合必须精确为 {PUBLIC_PLUGIN}，实际为 {sorted(public_plugins)}",
        ))
    return issues


def load_manifest(root: Path | None = None) -> dict[str, Any]:
    base_dir = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    path = base_dir / "agent-map.yaml"
    if not path.is_file():
        raise FarmModelError(f"缺少清单文件: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise FarmModelError("agent-map.yaml 顶层必须为映射字典")
    return data
