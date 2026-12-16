# agent-plugins

本仓库是 `agent-plugins` 的 Lean v2 形态：以 `plugins/<plugin>/skills/<skill>/SKILL.md` 为唯一活跃技能布局，`agent-map.yaml` 是插件归属、版本、可见性与发布元数据的唯一事实源。双端 Manifest、根 Marketplace 与 `.agents/plugins.json` 由 `scripts/plugin-catalog.py` 生成，禁止手工编辑。

工程规范见 [docs/engineering/spec/0001-plugin-cross-platform-standard.md](docs/engineering/spec/0001-plugin-cross-platform-standard.md)，完整文档地图见 [docs/README.md](docs/README.md)。

## 插件与技能

当前精确包含 **6 个插件、7 个活跃技能、4 个图表辅助目录**：其中 4 个核心插件构成 Lean v2 核心基线（5 个核心技能），另有 2 个私有独立孵化插件（`grok-dispatch`、`wp-formatter`，在 `agent-map.yaml` 中声明为 `category: standalone`、`lifecycle: incubating`）：

| 插件目录 | 可见性 | 活跃技能 | 技能数 | 说明 |
| --- | --- | --- | ---: | --- |
| `plugins/diagram-drawing/` | `public` | `diagram` | 1 | 核心基线；ER、模块、时序、用例四类图表 |
| `plugins/dsh-plugin-dev/` | `private` | `dsh-plugin-troubleshooting`、`dsh-ui-optimization` | 2 | 核心基线；DSH 插件开发、排查与界面优化 |
| `plugins/agent-infra/` | `private` | `agent-infra` | 1 | 核心基线；Agent 基础设施管理 |
| `plugins/task-hub/` | `private` | `task-hub` | 1 | 核心基线；个人任务中心与跨会话任务管理 |
| `plugins/subagent-dispatch/` | `private` | `subagent-dispatch` | 1 | 独立孵化插件（原 `grok-dispatch`）；外部模型子代理派发与协同工作流 |
| `plugins/doc-craft/` | `private` | `wp-formatter` | 1 | 独立孵化插件 DocCraft（原 `wp-formatter`）；docx 格式检查、修复与视觉验收（纯 CLI 运行时） |

`diagram` 的 4 个辅助目录位于 `plugins/diagram-drawing/skills/diagram/scripts/`：

- `diagram-er/`
- `diagram-module/`
- `diagram-sequence/`
- `diagram-usecase/`

4 个辅助目录不是独立技能，不得包含 `SKILL.md`。插件内禁止 `agents/` 目录与 `agents/*.md`（R09）；根治理目录（`docs/`、`scripts/`、`tests/`、`archive/`、`skills-output/` 与 `agent-map.yaml`、`registry.yaml`、`AGENTS.md`）不进入插件或公开导出树（R07）。

## 环境与运行

统一使用 `uv`：

```bash
cd ~/projects/agent-plugins
uv sync                                          # 按 pyproject.toml + uv.lock 建立根 .venv
uv run python scripts/<script>.py ...            # 根治理脚本
uv run --project plugins/diagram-drawing python ...   # 含 Python 的插件
```

根依赖与开发依赖由 `pyproject.toml` 管理；含 Python 的插件提供自己的 `pyproject.toml`，通过 `uv run --project <plugin-root>`（如 `plugins/wp-formatter/runtime`）运行。外部 CLI 与 MCP 冻结清单见 `registry.yaml` 与 `agent-map.yaml`。

## 提交门禁（pre-commit）

首次克隆后启用仓库钩子，每次提交依次运行 5 个检查：

```bash
git config core.hooksPath githooks
```

1. `uv run python scripts/plugin-catalog.py --check`：双端 Manifest、Marketplace 与 `.agents/plugins.json` 零漂移
2. `uv run python scripts/validate.py plugins`：核心基线 4 插件 / 5 技能 + 已登记独立插件（当前 2 个）/ 总计 6 插件 / 7 活跃技能 / 4 辅助目录及跨端契约校验（R01–R18、R55）
3. `uv run python scripts/skills-sync --check`：`agent-map.yaml` 与插件技能布局零漂移
4. `uv run python scripts/mcp-apply.py --check`：仅 `codegraph` 全局临时声明，无 SSE 与 `context7` 自定义包装
5. `uv run python -m pytest`：全量测试通过

完整验收命令见 [docs/engineering/spec/0001-plugin-cross-platform-standard.md](docs/engineering/spec/0001-plugin-cross-platform-standard.md) §9.2。

## 文档

- 文档中心与 13 篇受控工程文档索引：[docs/README.md](docs/README.md)
- 工程文档维护公约：[docs/engineering/MAINTENANCE.md](docs/engineering/MAINTENANCE.md)
- 跨设备搭建手册：[docs/engineering/runbook/0001-ops-cross-device-setup.md](docs/engineering/runbook/0001-ops-cross-device-setup.md)
