# Changelog

## [0.2.0] - 2026-12-15

### Added

- 适配 0.2.0 纯 CLI 运行时：`wp-formatter` 子命令通过 `uv run --project <PLUGIN_ROOT>/runtime wp-formatter ...` 调用，移除 MCP 配置依赖。
- `SKILL.md` 补齐 R14/R15 frontmatter，并新增真实 CLI 子命令映射、规范确认、审批修复、复验与视觉验收流程。
- 新增离线单元测试 `tests/test_wp_formatter_plugin.py`，校验 wheel 入口点、frontmatter、行数限制、无 `mcp_config.json` 与禁用路径。

### Changed

- `README.md` 更新为 0.2.0 CLI 运行时说明。
- `references/format-spec-reference.md` 更新 CLI 运行说明并移除固定盘符示例。

## [0.1.0] - 2026-12-15

### Added

- 初始创建独立孵化插件 `wp-formatter`（`category: standalone`，`lifecycle: incubating`）。
- 收录 `wp-formatter` 技能。
