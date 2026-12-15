# Agent 插件 Lean v2 迁移记录

> 状态：done · 日期：2026-12-15 · Scope：plugin
>
> 依据：[插件跨平台标准（Lean v2）](../../engineering/spec/0001-plugin-cross-platform-standard.md)
> 本计划记录已完成的 B1–B6 Lean v2 迁移批次、验收门禁与回滚说明。

## 目标与范围

将技能仓库收敛为 Lean v2 插件形态：**4 个插件、5 个活跃技能、4 个图表辅助目录**。插件名称统一使用小写 kebab-case 且不带 `dc-` 前缀；27 个历史技能与 `diagram-ers`、`diagram-draft` 退役并在 `agent-map.yaml` 中冻结；外部工具冻结为 10 个 CLI 与 2 个 MCP（`codegraph`、`context7`）。

## 迁移批次（B1–B6，已完成）

| 批次 | 迁移内容 | 主要产物 |
| --- | --- | --- |
| B1 插件布局与 Manifest 契约 | 建立 `plugins/<plugin>/skills/<skill>/SKILL.md` 布局；固定 4 插件 / 5 技能 / 4 辅助目录；实现双端 Manifest、根 Marketplace 与 `.agents/plugins.json` 生成 | `plugins/`、`scripts/plugin-catalog.py`、`tests/test_plugin_layout.py` |
| B2 技能裁剪与图表辅助目录 | 退役 27 个历史技能与 `diagram-ers`、`diagram-draft`、`drawio-xml`；`diagram` 仅保留 4 个辅助目录且不含 `SKILL.md` | `plugins/diagram-drawing/`、`agent-map.yaml` `retired` |
| B3 Hooks 与技能 frontmatter | Hooks 统一为平台无关 Core 与双端薄适配器（`agy.mjs` / `claude.mjs`），只启用 4 个通用事件；技能 frontmatter 收敛为 6 个规范字段并移除 `agents/` 与历史手动加载标记 | `plugins/diagram-drawing/hooks/`、`hooks.json`、`hooks/hooks.json`、`scripts/family-apply.py` |
| B4 MCP/CLI 治理与校验器 | MCP 冻结为 `codegraph`（全局临时 stdio）与 `context7`（官方 Marketplace）；CLI 冻结为 10 个；治理工具路径解析切换到插件布局 | `agent-map.yaml`、`registry.yaml`、`scripts/mcp-apply.py`、`scripts/validate.py`、`scripts/skills-sync` |
| B5 更新聚合、快照与巡检 | 更新聚合器扩展为五类来源与 `state.json` 账本；资产巡检与快照按插件模型输出，排除退役资产 | `scripts/skill-update-check.py`、`scripts/assets-doctor`、`scripts/snapshot.py` |
| B6 公开导出与仓库收口 | 选择性公开导出仅包含 `diagram-drawing`（1 插件 / 1 技能 / 4 辅助目录），产出确定性文件清单与隔离验证树；清理旧配置、归档与输出残留 | `scripts/export-public.py`、`tests/test_export_public.py`、公开导出树 |

## 验收门禁

提交门禁 `githooks/pre-commit` 的 5 步全部通过：

1. `uv run python scripts/plugin-catalog.py --check`
2. `uv run python scripts/validate.py plugins`
3. `uv run python scripts/skills-sync --check`
4. `uv run python scripts/mcp-apply.py --check`
5. `uv run python -m pytest`

补充验收命令同样通过：

- `uv run python scripts/assets-doctor --check --offline`
- `uv run python scripts/doctor --check --format json`
- `uv run python scripts/skill-update-check.py --no-network`
- `uv run python scripts/export-public.py --check`

验收结论：4 个插件及 5 个活跃技能布局零漂移；4 个 Hook 事件完成双端验证；公开导出仅包含 `diagram-drawing` 且通过隔离验证；退役技能与辅助目录未进入活跃布局、市场清单、健康统计或公开导出树。

## 回滚说明

- 每批保留独立 Git 提交作为回滚点；单批异常使用 `git revert` / `git restore` 回退到上一批，不在工作区直接覆盖生成物。
- 双端 Manifest、Marketplace 与 `.agents/plugins.json` 以 `agent-map.yaml` 为唯一事实源；回滚事实源后执行 `uv run python scripts/plugin-catalog.py --apply` 重新生成并核对 `--check`。
- MCP 配置由 `scripts/mcp-apply.py` 的受控标记块管理；异常时从 `.bak-<timestamp>` 备份恢复或移除受控块，不手工修改用户全局配置。
- 公开导出树按确定性清单生成；需要撤回发布时从上一批准入提交重新运行 `export-public.py --output` 生成导出树并经用户批准后再发布。
- 退役技能与归档目录保持排除状态，不回流活跃布局（R05）。
