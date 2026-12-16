# Changelog

## [0.2.0] - 2026-12-16

### Added

- 将 `wp-formatter` 独立源码闭包迁入 `src/formatter/`，并在插件根目录 `pyproject.toml` 直接声明纯 CLI 入口（`wp-formatter = "formatter.cli:main"`），通过 `uv run --project <PLUGIN_ROOT> wp-formatter ...` 调用，移除 `mcp.py` 与 `mcp_config.json` 依赖。
- 迁入 `tests/unit/` 完整独立单元测试套件（154 项用例），覆盖规范链、事务 I/O、版本账本、模板提取、审阅、视觉验收与 Word 运行时。
- `SKILL.md` 补齐 R14/R15 frontmatter，并包含完整 CLI 子命令映射、规范确认、审批修复、复验与视觉验收流程。
- 离线契约测试 `tests/test_wp_formatter_plugin.py` 校验本地源码包 CLI 入口点、全部子命令声明、frontmatter、行数限制、无 MCP 与无禁用路径。

### Changed

- 移除冗余的 `runtime/` 目录与 `vendor/*.whl` 二进制依赖，简化为根目录源码包布局。
- `README.md` 与 `SKILL.md` 统一更新为 `uv run --project <PLUGIN_ROOT> wp-formatter ...` 调用说明。
- `references/format-spec-reference.md` 更新 CLI 运行说明并移除固定盘符示例。

## [0.1.0] - 2026-12-15

### Added

- 初始创建独立孵化插件 `wp-formatter`（`category: standalone`，`lifecycle: incubating`）。
- 收录 `wp-formatter` 技能。
## 0.3.0（插件更名 DocCraft）

- 插件 ID 由 `wp-formatter` 更名为 `docraft`（displayName: `DocCraft`），技能 `wp-formatter` 与 CLI 命令名、`wp-formatter` Python 包名、`.wp-formatter` 状态目录保持不变。
- 后续将插件 ID 由 `docraft` 调整为 `doc-craft`（目录名与 ID 保持小写连字符一致），`DocCraft` displayName 不变。
- 同步 `agent-map.yaml`、双端 `plugin.json` 与 `SKILL.md` 的 `metadata.plugin` 声明。
