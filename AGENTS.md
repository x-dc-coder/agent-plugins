# Agent 插件仓库（agent-plugins）

本仓库按 `docs/engineering/spec/0001-plugin-cross-platform-standard.md`（Lean v2）组织：
4 个核心插件（5 个核心技能）与 4 个图表辅助目录构成核心基线，另有 3 个私有独立孵化插件
（`subagent-dispatch`、`doc-craft`、`exp-contract`），全仓共 7 个插件、11 个活跃技能。`agent-map.yaml` 是插件归属、版本、可见性与
发布元数据的唯一事实源；双端 Manifest、根 Marketplace 与 `.agents/plugins.json` 由
`scripts/plugin-catalog.py` 生成，禁止手工编辑。

## 目录结构

- `plugins/<plugin>/skills/<skill>/SKILL.md`：唯一活跃技能布局，禁止顶层平铺技能目录。
- 私有独立孵化插件（`category: standalone`、`lifecycle: incubating`）沿用同一插件技能布局，当前登记为 `subagent-dispatch`、`doc-craft` 与 `exp-contract`（`exp-contract` 含 `exp-contract`、`swanlab-sync` 两个技能，插件目录与生成物由后续切片落盘）。
- `plugins/diagram-drawing/skills/diagram/scripts/diagram-{er,module,sequence,usecase}/`：四个图表辅助目录，不是独立技能，不得包含 `SKILL.md`。
- 插件内禁止 `agents/` 目录、`agents/*.md` 与 `agents/openai.yaml`（R09）。
- `scripts/`、`tests/`、`docs/`、`agent-map.yaml`、`registry.yaml`、`AGENTS.md`、`archive/`、`skills-output/` 为根治理文件，不进入插件与公开导出树（R07）。

## 核心约束

1. **Python 执行环境**：优先使用 `uv`。根治理脚本在仓库根执行：
   ```bash
   uv run python scripts/<script>.py ...
   ```
   含 Python 的插件使用插件自己的 `pyproject.toml`：
   ```bash
   uv run --project plugins/<plugin> python ...
   ```
   不依赖调用者所在用户项目的 `pyproject.toml`，不在文档中写死个人路径或固定盘符（R18/R19）。
2. **技能 frontmatter**：仅允许 `name`、`description`、`license`、`compatibility`、`metadata`、`allowed-tools` 顶层字段（R14）。`metadata.plugin` 必须等于实际插件 ID，`metadata.version` 必填，`metadata.requires-bins` 与 `metadata.related-skills` 使用逗号分隔字符串（R15）。
3. **退役集合冻结**：`agent-map.yaml` 的 `retired:` 冻结 27 个退役技能，不得重新加入活跃插件、市场清单、健康统计或公开导出（R05）。
4. **MCP 与 CLI**：只保留 `codegraph`（全局临时 stdio，`codegraph serve --mcp`）、`context7`（官方 Marketplace）与 `exp-contract-ledger`（`exp-contract` 插件级只读 stdio，`managed: false`，仅做声明与安全性校验，不进入全局分发）；只保留 `uv`、`node`、`git`、`gh`、`mmdc`、`graph-easy`、`codegraph`、`grok`、`codex`、`claude` 10 个 CLI（R32–R39）。
5. **输出目录**：遵循 `docs/engineering/spec/0011-plugin-output-convention.md`，默认 `<cwd>/skills-output/<分组>/<技能名>/<时间戳>/`；CLI 使用 `scripts/common.py` 的 `plan_output` / `commit_final`。实验契约使用已登记的 `exp-contract-experiment-tree` 例外（`<project>/experiments/runs/<run_id>/` 与 `canonical/`，完整位置与清理策略见规范 P-11）。
6. **真实产物验证**：向用户汇报路径与体积必须以真实工具执行回执为依据，严禁在未落盘时断言“文件已生成”。

## 提交门禁（pre-commit）

仓库启用 `githooks/pre-commit`（首次克隆后执行 `git config core.hooksPath githooks`）。每次提交依次运行：

1. `uv run python scripts/plugin-catalog.py --check`：生成物逐字节一致（R56）
2. `uv run python scripts/validate.py plugins`：核心基线 4 插件 / 5 技能 + 已登记独立插件（当前 3 个）/ 总计 7 插件 / 11 活跃技能 / 4 辅助目录及跨端契约（R01–R18、R55）
3. `uv run python scripts/skills-sync --check`：插件技能布局与 `agent-map.yaml` 零漂移（R55）
4. `uv run python scripts/mcp-apply.py --check`：仅 `codegraph` 受控声明、`exp-contract-ledger` 仅声明与安全校验，且无 SSE / `context7` 包装（R32–R35/R57）
5. `uv run python -m pytest`：全部测试通过（R58）
6. `uv run python scripts/exp-contract-gate.py --staged`：暂存区明文密钥扫描、`prereg`/`prereg.frozen.json` 哈希同步与 `canonical` 快照校验（无相关文件时明确跳过）

完整验收命令见 `docs/engineering/spec/0001-plugin-cross-platform-standard.md` §9.2。
