# 插件资产治理规范（Lean v2）

> 状态：adr · 日期：2026-12-15 · Scope：governance
> 取代：[0004-governance-asset-audit.md](./0004-governance-asset-audit.md)（原文已标记 superseded，历史治理方案保留在该文）

## 适用范围与背景

本规范约束仓库内全部受治理资产的声明、生成、巡检与公开导出：6 个活跃插件（4 个核心插件 + 2 个私有独立孵化插件）、7 个活跃技能、4 个图表辅助目录、2 个保留 MCP、10 个保留 CLI、27 个冻结退役技能与 2 个退役图表辅助目录。管辖区包括 `agent-map.yaml`、`registry.yaml`、`scripts/plugin-catalog.py`、`scripts/skills-sync`、`scripts/mcp-apply.py`、`scripts/export-public.py`、`scripts/assets-doctor`、`scripts/doctor` 与 `scripts/snapshot.py`。宿主应用自带的出厂技能与第三方市场插件不由本仓库分发，本规范不管理其内容；若未来 `registry.yaml` 声明 `app_roots` 或 `landing` 等可选组，巡检器按登记基线只读核对。总标准见 [0001-plugin-cross-platform-standard.md](./0001-plugin-cross-platform-standard.md)，其中 R01–R05、R32–R39、R47–R57 是本规范的上位约束。

当前稳定事实：

| 资产类别 | 当前值 | 事实来源 |
| --- | --- | --- |
| 核心插件 / 核心技能 / 图表辅助目录 | 4 / 5 / 4 | `scripts/farm_model.py`、`agent-map.yaml` |
| 全部活跃插件 / 全部活跃技能 | 6 / 7 | `agent-map.yaml`（含 `grok-dispatch`、`wp-formatter` 两个私有孵化插件） |
| 公开插件 | 1（`diagram-drawing`） | `agent-map.yaml`、`export-public.py` |
| 退役技能 / 退役辅助目录 | 27 / 2 | `agent-map.yaml` 的 `retired`、`retired_diagram_helpers` |
| 保留 MCP | 2（`codegraph`、`context7`） | `agent-map.yaml`、`registry.yaml` |
| 保留 CLI | 10：`uv`、`node`、`git`、`gh`、`mmdc`、`graph-easy`、`codegraph`、`grok`、`codex`、`claude` | `registry.yaml`、`scripts/doctor` |

## 规范条款

**G-01 声明层职责分立。** `agent-map.yaml` 是插件归属、技能清单、可见性、生命周期与 MCP 分发声明的唯一事实源；`registry.yaml` 只保存 MCP 与 CLI 的私有健康断言（检查命令、断言项、说明），不得复制插件归属、技能清单或版本事实。原因：消除双写事实源，R06/R57 要求声明与健康断言各归其位。

**G-02 资产清单冻结与变更同步。** 4 个核心插件、5 个核心技能、4 个图表辅助目录必须保持；允许额外声明私有独立/孵化插件，但当前总数以 `agent-map.yaml` 实际登记为准；27 个退役技能与 2 个退役辅助目录冻结且禁止回流；MCP 必须精确为 `codegraph` 与 `context7`；`registry.yaml` 与 `doctor` 必须精确覆盖上述 10 个保留 CLI，禁止出现退役 CLI。修改任一数量或清单时，必须同步更新 `docs/engineering/spec/0001-plugin-cross-platform-standard.md`、`agent-map.yaml`、`registry.yaml`、生成器与测试。原因：R32/R37/R38/R59 要求资产集合可机械对账。

**G-03 MCP 策略。** `agent-map.yaml` 中的 `codegraph` 必须保持 `scope: global_temporary`、`transport: stdio`、`command: codegraph`、`args: ["serve", "--mcp"]`、`plugin: null`；`context7` 必须保持 `managed_by: official_marketplace`、`plugin: null`，禁止为其生成 `command`、`args`、`transport`、`type`、`url`、`serverUrl`、`env`、`headers` 等自定义包装字段。禁止任何已退役 MCP 回流；禁止 SSE 传输（`type`/`transport: sse`）、`serverUrl` 字段与 `/sse` 端点进入 `agent-map.yaml`、`registry.yaml` 或插件级 MCP 配置。插件级 MCP 只允许 `stdio` 与 `streamable-http`，禁止明文凭据，秘密值只允许 `${ENV_VAR}` 引用，服务名使用 `<plugin-id>-<server>` 前缀。原因：R32–R36/R57。

**G-04 `mcp-apply.py` 配置保护。** `mcp-apply.py` 只管理 `codegraph` 的全局临时配置，绝不包装 `context7`；写入 Grok 配置时只能修改受 BEGIN/END 注释标记包住的受控块，检测到单侧标记缺失必须拒绝写入；写入 Claude 配置时只受控合并 `mcpServers` 中的 `codegraph` 键并保留其他顶层字段与未受控服务。`--apply` 必须先创建时间戳备份、写入同目录临时文件、通过 TOML/JSON 解析自检后原子替换；支持 `--rollback` 回滚到最近备份；`--check` 默认只读，`--strict` 在目标配置漂移时退出 1。原因：保护宿主私有配置并支持可恢复分发。

**G-05 退役隔离与禁止项扫描。** `plugins/` 不得包含 27 个退役技能目录、2 个退役辅助目录或任何退役技能名；不得包含 `agents/` 目录、`agents/*.md` 或 `agents/openai.yaml`。插件内文本文件禁止出现 `/home/`、`~/projects/`、WSL UNC、`docs/specs/`、`docs/arch/`、`AGENTS.md` 等仓库/个人路径与固定盘符；`validate.py` 与 `assets-doctor` 必须按 R18 阻断。原因：R05/R09/R18 保证插件树可公开导出且不携带宿主私有信息。

**G-06 选择性公开导出。** `visibility: public` 集合精确为 `diagram-drawing`（1 个公开插件、1 个公开技能、4 个辅助目录）。`export-public.py` 必须以插件为最小单位构建确定性导出树，包含 `plugin.json`、`.claude-plugin/plugin.json`、Hooks、共享库、测试、静态资产、许可证、第三方声明、`diagram` 技能与 4 个辅助目录，并重新生成只含 `diagram-drawing` 的公开 `.claude-plugin/marketplace.json` 与 `.agents/plugins.json`。导出前必须扫描并阻断：私有插件/技能/退役名称、根治理文件（`AGENTS.md`、`agent-map.yaml`、`registry.yaml`、`scripts/`、`tests/`、`docs/`、`archive/`、`skills-output/`、`.git`）、API key/私钥/Bearer/Cookie/密码赋值/高熵字符串、个人路径/固定盘符/私有 IP/内部域名/私有 Git 远端、符号链接与 junction、缓存/权重/本地数据库。导出输出 `EXPORT_MANIFEST.json`（`schema_version: 1`、`generator`、按路径排序的 `sha256`/`size`）与树哈希；`--check`、`--dry-run`、`--output`、`--commit` 均不得推送、打标签或发布 Release，推送与发布必须单独获得用户批准。原因：R47–R54。

**G-07 只读巡检与退出码契约。** `assets-doctor` 必须保持只读，默认覆盖契约、布局一致性、CLI 声明、MCP 策略、模型渠道、App 根与着陆区七组检查；输出支持文本与 `--json`，支持 `--offline`、`--only`、`--deep`、`--export-snapshot` 与 `--html`。退出码语义固定：0 表示无 crit 且（非 `--check` 或 0 warn）；1 表示存在 warn 且运行在 `--check` 或 `--strict`；2 表示存在 crit；3 表示巡检自身读取配置或运行期致命异常。`doctor --check` 只读探测 10 个保留 CLI 的可用性与版本，输出支持 `--format json`/`--json`，存在缺失、探测错误或声明契约问题退出 1；不得自动安装、升级或修改全局环境。原因：R39/R57 与当前脚本实现一致，为 CI 门禁提供稳定语义。

**G-08 提交门禁。** 启用 `githooks/pre-commit` 后，提交前必须依次通过：`plugin-catalog.py --check`、`validate.py plugins`、`skills-sync --check`、`mcp-apply.py --check` 与 `uv run python -m pytest`；任一命令非零退出即阻断提交。原因：把声明、生成物、MCP 安全与回归测试集中到同一可重复门禁。

## 正反例与边界

```powershell
# ✅ 合规：声明变更走完整门禁链
uv run python scripts/plugin-catalog.py --apply
uv run python scripts/validate.py plugins
uv run python scripts/skills-sync --check
uv run python scripts/assets-doctor --check --offline
uv run python scripts/export-public.py --check
```

```yaml
# ❌ 违规：向 registry.yaml 复制插件/技能归属
plugins:
  task-hub:
    skills: [task-hub]

# ❌ 违规：为 context7 生成自定义包装
mcps:
  context7:
    managed_by: official_marketplace
    command: npx
    args: ["-y", "@upstash/context7-mcp"]

# ❌ 违规：SSE 或 serverUrl
transport: sse
serverUrl: "http://127.0.0.1:9000/mcp"
```

合法边界：

- 私有独立孵化插件（`lifecycle: incubating`）是合法资产，会被巡检与双端 Manifest 生成覆盖，但必须排除在公开导出之外。
- 当前 `registry.yaml` 仅声明 `mcp` 与 `cli`；`assets-doctor` 的模型渠道、App 根与着陆区组在没有登记条目时输出空操作或跳过结果，不视为缺陷。
- 宿主应用自带技能与第三方市场插件不在本规范管辖范围内；如将其纳入基线，必须先在 `registry.yaml` 声明并同步测试。
- 归档历史资料可保留在仓库归档区，但不得进入 `plugins/`、Manifest、Marketplace、健康统计或公开导出。
- 当前没有插件级 MCP 配置文件；未来启用时必须满足 G-03 与 [0001-plugin-cross-platform-standard.md](./0001-plugin-cross-platform-standard.md) 的传输与秘密约束。

## 合规与后果

- **收益与代价**：获得单一事实源、可机器验证的资产数量、宿主配置保护与可重复的公开导出；代价是任何清单变化都需要同步规范、声明、生成器与测试，且不能手工修改生成物或宿主配置。
- **校验与暴露方式**：`plugin-catalog.py --check`（漂移退出 1）；`validate.py plugins`（违规退出 1，环境错误退出 2）；`skills-sync --check`（违规退出 1）；`mcp-apply.py --check --strict`（目标配置漂移退出 1，策略错误退出 2）；`assets-doctor --check --offline`（warn 退出 1、crit 退出 2、致命异常退出 3）；`doctor --check --format json`（缺失/异常退出 1）；`export-public.py --check`（违规退出 1）；`pytest` 覆盖巡检、生成、导出与快照契约。
- **重评条件**：当保留 MCP/CLI 数量或身份变化、宿主改为原生市场管理插件 Manifest、公开导出范围或发布流程变化、插件级 MCP 启用、或 `assets-doctor`/`doctor` 检查组与退出码语义调整时，重新评估本规范并同步 [0001-plugin-cross-platform-standard.md](./0001-plugin-cross-platform-standard.md)、声明文件、脚本与测试；推翻须新建 spec 文档并互标 `superseded`。

## 否决项

- 在 `agent-map.yaml` 与 `registry.yaml` 双写插件归属或技能清单 | 事实源分裂，无法审计
- 手工编辑生成的 Manifest、Marketplace 或 `.agents/plugins.json` | 违反 R06/R56，生成物立即漂移
- 保留或回流退役技能、退役辅助目录、退役 MCP 或退役 CLI | 违反 R05/R32/R38
- 为 `context7` 生成自定义包装或写入 SSE/serverUrl | 违反 R32–R36，且会破坏宿主连接
- 未经备份、解析自检与原子替换直接改写宿主配置 | 可能导致宿主配置损坏
- 自动安装或升级 CLI、修改全局环境 | 违反 R39，且超出只读巡检边界
- 在公开导出树中包含私有插件、治理文件、秘密、个人路径或符号链接 | 违反 R47–R51

## 待确认

- 无（已于 2026-12-15 定稿冻结）。
