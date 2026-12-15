# exp-contract 科研实验契约与跨机治理插件设计

> 状态：adr · 日期：2026-12-15 · Scope：plugin
> 承接：GitHub Issue #29 · 参考来源：M-PCA & Audit-Conclusion 调研基线

## 目标与边界

本设计定义私有独立孵化插件 `exp-contract`（`category: standalone`、`lifecycle: incubating`、`visibility: private`）。插件把 GitHub Issue #29 的一期单库实验底座与二期跨课题多机统一管理收敛为可执行的契约层：SKILL 负责流程编排，MCP 提供只读实验台账查询，Hook 在宿主工具调用层拦截高风险写入与直接同步，目标实验仓库中的 `run_ctx` CLI 承担权威状态变更与硬校验。

设计基线对齐 [插件跨平台标准](../spec/0001-plugin-cross-platform-standard.md)（R01–R60）、[插件产物输出规范](../spec/0011-plugin-output-convention.md)（P-01–P-11）、[环境依赖总览](./0002-governance-env-dependencies.md) 与 [插件技能上下文预算设计](./0005-plugin-context-budget.md)。本阶段只产出设计稿，审批通过后再进入插件代码与仓库治理变更实施。

**不做什么**（每条均带原因）：

- 不建立常驻服务、中心数据库或远程调度器：实验台账以文件侧车（`runs/`、`canonical/`、`env/`、`sync/`）与本地 CLI 管理，离线节点可完整执行并事后合并，避免新增部署与单点故障。
- 不把 API Key、Token、私钥或口令写入实验仓库、台账、环境画像、`CANONICAL`、日志或 MCP 输出：密钥只按需注入子进程环境变量，由 OS Keychain 或本机独立 secrets 文件承载。
- 不在插件内创建 `agents/` 目录或 `agents/*.md`：遵守 R09/R21，并行编排继续交给外部 `/grok-dispatch` 或宿主内置机制。
- 不恢复、安装或调用 `mdlineage`：当前仓库全文检索零匹配，且其链路检查与插件闭合、自建数据守卫重叠；本设计全面弃用，门禁与校验全部由自建脚本承担。
- 不让 Agent 自动批准 SwanLab 同步或自动创建人工签名 Tag：同步审批与预注册签名锚定依赖人类控制的外部动作，Hook 拒绝 Agent 直接调用审批命令与裸 `swanlab sync`；`run_ctx sync execute` 在审批记录硬校验通过后放行。
- 不修改其他插件的产品行为、不改变公开导出集合（R47 仍精确为 `diagram-drawing`），不把 `exp-contract` 标记为 `public`。
- 本阶段不创建 `plugins/exp-contract/`、不修改 `agent-map.yaml`、`scripts/`、`registry.yaml` 与 `githooks/pre-commit`：这些仓库变更统一放在「规范变更与注册审批申请」中等待批准。

| 范畴 | 当前工作树现状 | 本次/后续规划 |
| --- | --- | --- |
| 活跃插件与技能 | `agent-map.yaml` 登记 6 个插件、7 个活跃技能，含 2 个私有独立孵化插件（`grok-dispatch`、`wp-formatter`）；尚无 `exp-contract` | 本次只新增设计文档；审批通过后登记 `exp-contract`（单技能 `exp-contract`，版本 `0.1.0`）并生成双端 Manifest |
| 实验契约资产 | 仓库内不存在 `run_ctx`、`prereg`、`runs/index.jsonl`、`CANONICAL`、`env.schema.yaml` 或 SwanLab 调用 | 一期在目标实验仓库落地单库底座与全部 18 项能力契约；二期扩展跨课题多机归因与合并流程 |
| Hook 基座 | `diagram-drawing` 已有 Node `.mjs` Core + `agy.mjs`/`claude.mjs` 双端薄适配器与 `test_hooks.mjs` 四路径测试；`agent-plugins` 尚无实验契约 Hook | 新建 `exp-contract` 插件 Hook，沿用同一 Core/Adapter 结构与 R22–R31 约束，完成双端实测后启用 |
| MCP 注册 | `agent-map.yaml` 与 `mcp-apply.py` 将 MCP 冻结为 `codegraph`、`context7`；第三个 MCP 会被策略直接拒绝 | 审批通过后新增只读插件级 MCP `exp-contract-ledger`，同步修订 R32/R57 与校验器；未获批前 SKILL 使用 CLI 只读子命令回退 |
| CLI 与 Python 依赖 | `registry.yaml` 与 `doctor` 精确覆盖 10 个全局 CLI；插件通过自有 `pyproject.toml` 与 `uv run --project` 隔离运行 | 推荐 SwanLab 进入插件/实验仓库 Python 依赖并由 `uv run python -m swanlab` 调用；是否增加全局 `swanlab` CLI 列为待确认审批项 |
| 输出位置 | 0011 规定默认产物落 `<cwd>/skills-output/<分组>/<技能>/<时间戳>/`，尚无输出位置例外 | 申请登记 `exp-contract` 实验树例外：`<exp_root>/env.schema.yaml` 与 `<exp_root>/{prereg,runs,outputs,env,canonical,sync,guards}` |
| 提交门禁 | `githooks/pre-commit` 依次执行 5 步：`plugin-catalog --check`、`validate plugins`、`skills-sync --check`、`mcp-apply --check`、`pytest` | 审批通过后新增第 6 步：暂存区明文 Key 扫描与 `prereg`/`prereg.frozen.json` 哈希同步校验；同步更新 `AGENTS.md` 与规范 R59 |
| `mdlineage` | 仓库内无任何引用或依赖 | 保持零引入，所有断链、数字包与血缘一致性检查由本设计定义的脚本完成 |

### 一期与二期边界

| 阶段 | 范围 | 交付判据 |
| --- | --- | --- |
| 本次（设计阶段） | 本设计稿定为 `rfc`、同步 `docs/README.md` 设计分表 | 无代码与配置改动；评审通过后升级 `adr` |
| 一期：单库底座 | 在目标实验仓库实现 `run_ctx` 与 18 项能力契约；在 `agent-plugins` 新建 `exp-contract` 私有孵化插件（SKILL、references、Python 库/CLI、Hook、只读 MCP、门禁脚本）；按审批项扩展注册与输出例外 | 单机单仓库可完成预注册、准入、运行、续跑、对账、离线评测、权威索引与离线 SwanLab 审批同步；仓库门禁与插件测试全绿 |
| 二期：跨课题多机统一管理 | 多机 `node_id` 注册/去重、`runs/inbox/<node_id>.jsonl` 回流合并、跨机环境画像同步与归因报告、远端保护分支与人工签名 Tag 强制、候选共享密钥提供者、多课题台账汇总查询 | 两台以上节点并发运行无 `run_id` 冲突，轻台账可合并且可回溯，正式实验与投稿快照均可验证签名锚点 |

### 18 项能力基线映射（全部纳入）

| 序号 | 分组 | 能力 | 承载组件与关键动作 | 关键证据/产物 |
| --- | --- | --- | --- | --- |
| 1 | 进度掌控 | 不可变 `run_id` 与 `run_ctx` | `run_ctx run` 生成并固化 `run_id`；创建后禁止改名或复用 | `runs/<run_kind>/<run_id>/run_record.json`、`runs/index.jsonl` |
| 2 | 进度掌控 | 轻量 `runs/` 与重产物 `outputs/` 分离；文件锁 `runs/index.jsonl` 与安全轮转 | `run_ctx` 在 `runs/index.lock` 下追加事件；超过阈值时归档并写校验和 | `runs/index.jsonl`、`runs/archive/index-*.jsonl` 与清单 |
| 3 | 进度掌控 | 干净树权威门槛（`git_dirty` + `git_untracked_count`） | `run_ctx precheck/run` 采集 Git 状态；正式实验要求干净树 | `git_dirty`、`git_untracked_count`、`git_commit` 入台账与冻结清单 |
| 4 | 进度掌控 | 逐行落盘与复合键分段续跑 | 数据行带换行增量写入并记录偏移；续跑校验复合键与配置哈希一致 | `checkpoints/<stage>/<segment>.json`、`resume_key` |
| 5 | 进度掌控 | 预期产物与行数对账 | `run_ctx verify` 比对预期清单、文件哈希、字节数与行数 | `expected_artifacts`、`artifacts`、`row_counts`、校验报告 |
| 6 | 减少废弃实验 | Smoke/Quick 先行与目录隔离 | `run_kind` 分流到 `runs/<kind>/`、`outputs/<kind>/`；仅正式运行可进入权威索引 | `run_kind`、`tags`、目录隔离规则 |
| 7 | 减少废弃实验 | 预求解准入闸门（可比性/功效 SESOI 预检） | `run_ctx precheck` 在重运行前校验可比性矩阵、最小样本量与效应量门槛 | `prereg.admission`、`admission_report.json` |
| 8 | 减少废弃实验 | 预注册冻结清单 | `run_ctx prereg freeze` 生成规范化哈希与冻结记录；正式实验/投稿前强制 Git 提交与人工签名 Tag | `prereg.json`、`prereg.frozen.json`、签名 Tag |
| 9 | 减少废弃实验 | 多阶段布尔门禁与机械止损 | 每个阶段结束后按声明条件机械求值；失败直接停止或作废，不接受口头覆盖 | `gates`、`stop_loss`、`gate_results`、`run_stopped` 事件 |
| 10 | 减少废弃实验 | 显式作废（`*.voided-*`） | `run_ctx void` 写不可变作废标记与台账事件；作废运行默认排除出晋升与同步 | `RUN.voided-<UTC>.json`、`run_voided` 事件 |
| 11 | 减少报废数据 | 锚点复现守卫（位级/容差）与历史守卫钉 | 固定锚点运行与预期指标/哈希；校验支持位级相等与绝对/相对容差；历史钉追加后不可改写 | `guards/guard_pins.jsonl`、`guard_report.json` |
| 12 | 减少报废数据 | 禁追加与行级身份列校验 | 产物完成后写入不可变清单，后续追加被检测并拒绝；数据行身份列检查空值/重复 | `artifacts` 哈希、`row_identity`、`row_count` 报告 |
| 13 | 减少报废数据 | 无泄漏切分与双向查重 | 预注册声明按实体/时间/分组切分；训练到测试与测试到训练双向查重 | `split_manifest.json`、`dedup_report.json` |
| 14 | 减少报废数据 | 参数 SSOT 与原件 MD5 守卫 | 冻结参数只在预注册清单单点维护；命令行覆盖冻结字段被拒绝；原始数据记录 MD5 与 SHA-256 | `params`、`datasets[].original_md5`、`precheck` 报告 |
| 15 | 减少报废数据 | 统一评测与离线复算（`--replay` + 原子落盘） | `run_ctx eval` 按预注册指标规范统一求值；`--replay` 从落盘产物离线复算并原子写结果 | `evaluation_sha256`、`replay_result.json` |
| 16 | 交付与治理 | 权威索引（`CANONICAL`）与显式绑定 | 不可变快照链、当前指针、只追加事件流；`bindings` 显式绑定 `run_id` 与论文/判定书声明、数字与图表 | `canonical/CANONICAL.json`、`snapshots/v*-*.json`、`events.jsonl` |
| 17 | 交付与治理 | 判定书数字包一致性回查 | `run_ctx verify --decision-pack` 比对判定书数字包、快照条目与 `--replay` 结果；任一不符失败 | `canonical/decision_pack.json` 或指定路径、校验报告 |
| 18 | 交付与治理 | `pre-commit` 门禁（全面弃用 `mdlineage`） | 在现有 5 步门禁后追加明文 Key 扫描与 `prereg`/`prereg.frozen.json` 同步校验；不引入 `mdlineage` | `githooks/pre-commit` 第 6 步与守卫脚本输出 |

## 工作方式

### 插件形态与组件职责

审批通过后新增的插件目录如下。插件保持闭合：只通过相对路径与插件内 `lib/` 共享代码，Python 依赖由插件自己的 `pyproject.toml` 与 `uv.lock` 固定，不导入仓库根 `scripts/`（R17/R19）。`SKILL.md` 控制在 400 行内，详细 Schema 与流程模板放入 `references/`；`metadata.plugin` 为 `exp-contract`，`metadata.version` 随插件版本同步；不创建 `agents/`。

```text
plugins/exp-contract/
├── plugin.json                         # 由 scripts/plugin-catalog.py 生成
├── .claude-plugin/plugin.json          # 由 scripts/plugin-catalog.py 生成，声明 hooks/mcpServers
├── hooks.json                          # Antigravity 根入口，4 个通用事件
├── hooks/
│   ├── hooks.json                      # Claude Code 入口
│   ├── core/
│   │   ├── normalize.mjs
│   │   └── policy.mjs
│   └── adapters/
│       ├── agy.mjs
│       └── claude.mjs
├── mcp_config.json                     # 审批获批后存在：exp-contract-ledger（只读 stdio）
├── skills/
│   └── exp-contract/
│       ├── SKILL.md
│       └── references/
│           ├── run-id-and-ledger.md
│           ├── prereg-and-tags.md
│           ├── canonical-schema.md
│           ├── env-and-secrets.md
│           ├── swanlab-sync.md
│           └── capability-baseline.md
├── lib/exp_contract/                   # 插件共享运行库：schema 校验、只读 MCP、审批计划核对、guard 辅助
├── pyproject.toml
├── uv.lock
├── tests/                              # Python 单测与 Node Hook 四路径测试
├── README.md
├── CHANGELOG.md
└── LICENSE
```

| 组件 | 职责 | 边界与读写约束 |
| --- | --- | --- |
| `SKILL.md`（`exp-contract`） | 触发实验契约工作流：预注册、准入、运行、续跑、对账、作废、离线评测、权威索引、环境采集、同步准备与审批指引 | 只描述流程和调用 `run_ctx` / 只读 MCP；不绕过 `run_ctx` 直接改台账；不写死本机路径 |
| MCP `exp-contract-ledger` | 向 Agent 提供只读台账查询、`CANONICAL` 查询/差分、环境画像查询、只读校验报告 | 零写工具、零网络、零密钥读取；输出统一截断与脱敏；仅读取解析出的 `exp_root` |
| Hook（Node `.mjs`） | `SessionStart` 注入状态；`PreToolUse` 拦截明文密钥、受保护文件直写与危险命令；`PostToolUse` 做只读语法/哈希校验；`Stop` 提醒未完成校验 | 默认只读、轻量、fail-open、不打印秘密；只使用 R22 四个事件；异常不覆盖策略层 `deny` |
| 外部 `run_ctx` CLI | 目标实验仓库中的权威执行与状态机：`prereg`、`run`、`resume`、`verify`、`void`、`eval`、`canonical`、`sync`、`merge`、`env capture`、`guard check` | 唯一允许写入 `runs/`、`outputs/`、`canonical/`、`sync/`、`prereg.frozen.json` 的入口；在文件锁下原子写入 |
| Git 提交与签名 Tag | 正式实验和投稿前的可信锚点 | 由用户使用自己的 GPG/SSH 签名密钥提交并打 Tag；Agent 不持有签名私钥、不自动审批 |
| 仓库 `pre-commit` 门禁 | 阻止明文密钥进入暂存区、阻止预注册与冻结哈希漂移 | 只扫描暂存区文本文件；失败只报告路径与行号，不回显秘密值 |

### 主链路：SKILL + MCP + Hook + 外部 `run_ctx` 协同

1. **会话启动探测**：宿主加载 `exp-contract` 插件后触发 `SessionStart` Hook。Core 只读探测当前工作区是否存在 `.exp-contract.yaml`、当前 `node_id` 别名、`uv`/`git` 是否可用、预注册冻结状态、`CANONICAL` 当前版本和待审批同步计划数量，以短上下文注入；不存在实验契约标记时直接 `allow`，不干扰普通仓库。
2. **只读查询与计划**：用户提出实验任务后加载 `exp-contract` SKILL。Agent 通过 MCP `exp-contract-ledger` 的只读工具查看既有台账、冻结版本、`CANONICAL` 快照与环境画像；需要写入或状态变更时，必须调用目标实验仓库的 `run_ctx` CLI。
3. **预注册与准入**：
   ```powershell
   uv run --project <exp-repo> python -m run_ctx prereg validate --path prereg/<exp_slug>/v1/prereg.json
   uv run --project <exp-repo> python -m run_ctx precheck --prereg prereg/<exp_slug>/v1/prereg.json
   uv run --project <exp-repo> python -m run_ctx prereg freeze --prereg prereg/<exp_slug>/v1/prereg.json
   ```
   `precheck` 执行可比性矩阵与 SESOI 功效预检、原始数据 MD5 守卫、切分/查重检查与参数 SSOT 检查，并在报告记录 `precheck_input_sha256`；任一不通过时退出 1 并拒绝正式运行。`official` 级别操作时序固定为：提交 `prereg.json` → 用户使用自身签名密钥创建 Tag `prereg/<exp_slug>/v<N>` → 执行 `run_ctx prereg freeze --level official` → 提交 `prereg.frozen.json`；`smoke`/`quick` 可省略签名 Tag，但冻结记录 `tag_signature_verified=false` 且不能用于正式运行。
4. **运行与冻结**：
   ```powershell
   uv run --project <exp-repo> python -m run_ctx run --prereg prereg/<exp_slug>/v1/prereg.frozen.json --kind official
   ```
   `run_ctx` 复核冻结哈希与签名 Tag，采集 `git_dirty`/`git_untracked_count`，以排他创建方式落盘 `run_id` 目录，在 `runs/index.lock` 下追加 `run_created` 事件，按白名单采集环境画像并写入 `env_profile_sha256`，以 SwanLab `mode="offline"` 启动本地记录。
5. **运行期守卫**：Agent 的工具调用先经过 `PreToolUse` Hook。Hook 检查工具参数中的明文密钥、受保护路径直写、重定向写入与直接 `swanlab sync`/`sync approve` 命令；`PostToolUse` 对刚写入的契约 JSON/YAML 做只读解析与哈希一致性提示。Hook 给出的 `deny` 会阻断当前宿主工具调用；物理边界见「异常与兼容」。
6. **续跑、门禁与止损**：运行过程逐行落盘，checkpoint 记录复合键 `(run_id, stage, segment_key, spec_sha256)`；异常中断后 `run_ctx resume` 校验预注册哈希、环境画像哈希与代码提交一致后从最后一条完整记录继续。每个阶段结束机械求值 `gates` 布尔条件；触发 `on_fail: stop` 时写入 `gate_results` 与 `run_stopped`，触发作废时写入 `RUN.voided-<UTC>.json` 与 `run_voided` 事件。
7. **对账与统一评测**：
   ```powershell
   uv run --project <exp-repo> python -m run_ctx verify --run-id <run_id>
   uv run --project <exp-repo> python -m run_ctx eval --run-id <run_id>
   uv run --project <exp-repo> python -m run_ctx eval --replay <run_id> --atomic
   ```
   `verify` 检查预期产物、行数、哈希、禁追加、行级身份列、无泄漏切分、双向查重、锚点复现守卫与历史守卫钉；`eval` 按预注册统一指标规范求值；`--replay` 离线复算并以临时文件加原子替换写入，结果哈希写入 `evaluation_sha256`。
8. **权威索引与判定书回查**：
   ```powershell
   uv run --project <exp-repo> python -m run_ctx canonical promote --stage submission --bindings bindings/v1.json
   uv run --project <exp-repo> python -m run_ctx verify --decision-pack canonical/decision_pack.json
   ```
   `promote` 在 `canonical/.lock` 下校验全部待纳入运行满足冻结、干净树、守卫与验证条件，写入不可变快照并原子推进 `CANONICAL.json` 指针，同时在 `events.jsonl` 追加事件。`verify --decision-pack` 回查判定书数字包与快照条目、`--replay` 结果是否一致。
9. **SwanLab 审批同步**：离线记录完成后，Agent 调用 `run_ctx sync prepare` 生成待同步清单与计划文件；用户审阅后在自己的终端执行 `run_ctx sync approve <plan_id>`；Agent 再执行 `run_ctx sync execute <plan_id>`。同步结果写入独立回执流，不改变 `CANONICAL`。
10. **提交与回流**：轻量台账、`env/profiles/<node_id>/`、`canonical/` 与 `prereg/` 以 Git 提交；多机离线节点先写本地 `runs/inbox/<node_id>.jsonl`，由 `run_ctx merge` 在锁内合并。重产物留在 `outputs/<run_kind>/<run_id>/`，通过清单与校验和引用，不进入插件目录。

读写与并发边界：

- **写者**：仅 `run_ctx`（实验仓库）、用户手工 Git 提交/签名 Tag 与用户手工 `sync approve` 写实验仓库；`exp-contract` 插件目录在运行期只读；Hook 与 MCP 只读工作区与实验仓库。
- **读者**：SKILL 中的 Agent、MCP 工具、Hook Core、`verify` 命令；MCP 不读取 `outputs/` 大文件，只读 `runs/index.jsonl`、`canonical/`、`env/profiles/` 中的轻量 JSON。
- **并发**：`run_id` 创建用排他目录；台账写入用 `runs/index.lock`；权威索引推进用 `canonical/.lock` 加事件序号 CAS；快照写后不可变；多机通过本地 inbox 合并避免直接改同一 JSONL 产生冲突。

### 多机派发与回流

1. **节点身份**：`node_id` 优先取 `--node-id` 或环境变量 `EXP_NODE_ID`；未配置时使用 `node-<sha256(hostname)[:8]>` 作为稳定脱敏别名，原始主机名只保存哈希前缀到环境画像。每台机器在 `env/nodes.yaml` 登记别名与所属课题（可选，二期强制），同一 `node_id` 被两台机器误用时，`run_id` 仍因 32 位随机十六进制保持唯一，环境归因会报告画像冲突。
2. **派发**：协调端确定预注册版本与签名 Tag，节点拉取对应提交后执行 `run_ctx precheck` 与 `run_ctx run`。节点本地生成 `run_id`、`run_record.json`、环境画像与离线 SwanLab 目录。预注册哈希、代码提交哈希和 `env_profile_sha256` 一起决定运行可比性。
3. **回流**：节点提交轻量台账、环境画像、`canonical` 变更请求与本地 `runs/inbox/<node_id>.jsonl`。协调端运行 `run_ctx merge --inbox runs/inbox/<node_id>.jsonl`，按 `event_id` 去重、按 `(ts_utc, event_id)` 顺序追加到 `runs/index.jsonl`，重复事件幂等跳过，冲突记录写入合并报告且不覆盖已有事件；合并报告同时记录各节点时钟偏移估计。重产物不通过 Git 回流，保留在节点 `outputs/` 或由外部归档方式转移，台账中记录校验和与路径。
4. **跨机归因**：按 `node_id` 与 `env_profile_sha256` 对比环境画像，识别驱动、CUDA、Python 依赖、`uv.lock` 哈希与公开环境变量差异；`run_ctx eval --replay` 可在另一节点离线复算，结果哈希不一致时标记为环境/产物异常并阻断晋升。
5. **冲突与续跑**：同一复合键的续跑必须在同一 `run_id` 且 `spec_sha256`、`prereg_sha256`、`env_profile_sha256` 一致时执行；跨机迁移续跑前先校验 checkpoint 与已有输出前缀哈希，不一致则新建运行，不复用旧 `run_id`。

### SwanLab 默认离线 + 人工审批同步链路

所有运行（`official`、`smoke`、`quick`、`deprecated`、失败运行与作废运行）默认以 SwanLab `mode="offline"` 初始化，离线目录固定落到 `<exp_root>/outputs/<run_kind>/<run_id>/swanlab_offline/`，本地台账记录 `sync_status: "not_synced"`。离线运行不读取 `SWANLAB_API_KEY`。

同步状态机位于 `runs/index.jsonl` 的投影字段与独立 `sync/receipts.jsonl`，与 `CANONICAL` 完全解耦：

```text
not_synced -> prepared -> approved -> syncing -> synced
                                      └──────-> failed_network / failed_policy（可重试或重新 prepare）
```

| 命令 | 执行者 | 读写与网络 | 行为与输出 |
| --- | --- | --- | --- |
| `run_ctx sync prepare [--run-id ...] [--include-ineligible]` | Agent 可调用 | 无网络、不读取密钥；写 `sync/plans/<plan_id>.json` | 读取台账与产物清单，列出待同步项：`run_id`、`node_id`、`exp_slug`、`run_kind`、`git_dirty`、`git_untracked_count`、关键指标摘要、`tags`、离线目录大小与校验和、资格判定与原因；同时执行秘密模式扫描；默认将 `voided`、`smoke`、`quick`、`deprecated`、`git_dirty=true` 标为不合格，需显式 `--include-ineligible` 才纳入计划 |
| `run_ctx sync approve <plan_id> --approver <alias>` | 仅用户在本机终端手工执行 | 写 `sync/approvals/<plan_id>.json` | 校验 `plan_sha256`、文件权限与过期时间，生成一次性审批记录（含 `plan_id`、`plan_sha256`、`approved_at_utc`、`expires_at_utc`、`approver_alias`、`approval_nonce`）；Agent 调用该命令会被 Hook `PreToolUse` 拒绝 |
| `run_ctx sync execute <plan_id>` | Agent 在审批通过后执行 | 需要网络；只在执行阶段从 Keychain 或本机独立 secrets 文件读取 `SWANLAB_API_KEY` 并注入子进程环境 | 先校验审批存在、`plan_sha256` 一致、未过期、未重复执行；逐运行调用 `uv run --project <exp-repo> python -m swanlab sync <offline_dir>`；每条结果追加 `sync/receipts.jsonl`（`receipt_id`、`plan_id`、`approval_sha256`、`run_id`、`status`、`started_at_utc`、`finished_at_utc`、`remote_url` 可选、`error_redacted`），并更新台账 `sync_status`/`sync_receipt_id`；单条失败不阻断其余条目，但最终退出码非 0 |

同步链路不写入 `canonical/` 的任何文件；`CANONICAL` 只记录科学结果、验证状态与绑定关系。直接执行 `swanlab sync` 的命令会被 Hook 拦截并提示使用 `sync prepare` 与审批流程。

### 防 Agent 篡改预注册清单链路（三层防御）

| 层级 | 机制 | 实现点 | 能防住什么 | 物理边界 |
| --- | --- | --- | --- | --- |
| 第一层：规范化哈希 | 对 `prereg.json` 按确定规则规范化后计算 SHA-256，写入同目录 `prereg.frozen.json`；运行、续跑、验证与提交门禁每次重算比对 | `run_ctx prereg freeze`、`run_ctx precheck/run/verify`、`scripts/exp-contract-gate.py --staged` | 发现预注册内容被改动、JSON 字段增删、空格/键序被重排导致的漂移 | Agent 同时能改写 `prereg.json` 与 `prereg.frozen.json` 并重算哈希时，单靠本层只能做到可发现性 |
| 第二层：Git 提交与人工签名 Tag | 正式实验与投稿前要求预注册文件已提交且工作树干净；由用户创建签名 Tag `prereg/<exp_slug>/v<N>`，`run_ctx` 校验 Tag 类型、签名有效、Tag 指向提交与 `git_commit` 一致，并把锚点信息写入冻结清单与运行记录；预注册修订必须新建版本目录与新 Tag | 用户 Git 操作 + `run_ctx verify/anchor`；受保护远端分支阻止强推改写历史 | 让改写预注册需要新的签名事件与提交历史，形成 Agent 工作区外的信任根 | 如果 Agent 能直接调用用户签名密钥，签名不能证明人类参与；签名私钥必须保存在硬件令牌或 Agent 不可访问的钥匙串中 |
| 第三层：Hook `PreToolUse` 拦截 | 对 `write_file`/`edit_file` 直接写 `prereg.frozen.json`、`canonical/` 受保护文件、`runs/index.jsonl` 返回 `deny`；当同版本 `prereg.frozen.json` 存在时拒绝直接修改 `prereg.json`，提示通过 `run_ctx` 创建新版本；对 `run_command` 中明显重定向/`sed -i`/`tee`/`cp`/`mv`/`rm` 写入受保护路径的命令返回 `deny` | 插件 `hooks/core/policy.mjs`，只读检查路径与命令字符串 | 在宿主工具调用层提前阻断 Agent 的常见误操作与直接改写 | Hook 只能看到宿主暴露的工具调用；任意脚本内部的文件写入、非 Hook 客户端与 `--no-verify` 不受其控制；解析失败或异常按 R25 fail-open 返回 `continue` |

强制口径：

- `run_ctx run --kind official`、`run_ctx canonical promote` 与 `run_ctx verify --level submission` 要求第二层锚点存在且有效；`smoke`/`quick` 允许未签名冻结，但永远不能进入 `CANONICAL`。
- 预注册修订采用新版本目录：`prereg/<exp_slug>/v1/`、`v2/` 各自拥有 `prereg.json` 与 `prereg.frozen.json`；旧版本保留不删，运行记录引用实际使用的版本与哈希。
- 用户签名的 Tag 命名：`prereg/<exp_slug>/v<N>`；Tag 消息建议包含预注册哈希与冻结时间。`run_ctx` 不自动创建、移动或删除签名 Tag。

## 数据与接口

### 目标实验仓库目录布局（输出目录例外）

`exp-contract` 的长期产物写入目标实验仓库根 `exp_root`，不写入插件目录。`exp_root` 解析顺序：命令行 `--exp-root` > 环境变量 `EXP_CONTRACT_ROOT` > 从当前目录向上查找包含 `.exp-contract.yaml` 的目录；三者都不存在时命令失败并提示创建标记文件，不静默写入当前目录。

```text
<exp_root>/
├── .exp-contract.yaml                 # 标记文件：schema_version、exp_root、ledger 配置
├── env.schema.yaml                    # 仅变量名、分级与提供者声明，不含任何密钥值
├── prereg/
│   └── <exp_slug>/
│       └── v<N>/
│           ├── prereg.json            # 预注册清单（参数 SSOT）
│           └── prereg.frozen.json     # 冻结记录（规范化哈希、提交与签名锚点）
├── runs/
│   ├── index.jsonl                    # 轻量事件台账
│   ├── index.lock                     # 排他锁文件
│   ├── archive/                       # 轮转归档与校验清单
│   ├── inbox/<node_id>.jsonl          # 多机离线节点回流
│   └── <run_kind>/<run_id>/
│       ├── run_record.json
│       ├── events.jsonl
│       ├── checkpoints/<stage>/<segment>.json
│       └── RUN.voided-<YYYYMMDDTHHMMSSZ>.json  # 仅在显式作废时创建
├── outputs/
│   └── <run_kind>/<run_id>/
│       ├── manifest.json              # 最终产物哈希、字节数、行数、禁追加清单
│       ├── swanlab_offline/           # SwanLab 离线日志目录
│       └── ...                        # 预测、日志、检查点等重产物
├── env/
│   ├── nodes.yaml                     # 节点别名登记（二期强化）
│   └── profiles/<node_id>/<YYYYMMDDTHHMMSSZ>.json
├── guards/
│   ├── guard_pins.jsonl               # 历史守卫钉（只追加）
│   └── reports/<run_id>-guard.json
├── canonical/
│   ├── CANONICAL.json                 # 当前生效版本指针
│   ├── snapshots/
│   │   ├── v1-submission.json
│   │   ├── v2-revision.json
│   │   └── v3-camera-ready.json
│   ├── events.jsonl                   # 只追加审计事件流
│   └── decision_pack.json             # 判定书数字包（可由 --path 指定）
└── sync/
    ├── plans/<plan_id>.json
    ├── approvals/<plan_id>.json
    └── receipts.jsonl
```

轻量文件（`prereg/`、`runs/`、`env/`、`canonical/`、`sync/`、`guards/`）可进入实验仓库 Git；`outputs/` 由实验仓库 `.gitignore` 忽略，通过清单与校验和引用。该布局作为 0011 输出目录例外申请登记，详见「规范变更与注册审批申请」。

### `run_id` 契约

```text
{UTC时间戳}-{node_id}-{exp_slug}-{32位随机hex}
示例：20261215T093012Z-gpu03-sft-lr1e4-9f86d081884c7d659a2feaa0c55ad015
```

| 段 | 规则 | 说明 |
| --- | --- | --- |
| UTC 时间戳 | `^\d{8}T\d{6}Z$`，格式 `YYYYMMDDTHHMMSSZ` | 使用 UTC 与紧凑格式，避免 Windows 非法字符 `:`；只用于排序与展示，唯一性由节点与随机熵保障 |
| `node_id` | `^[a-z0-9][a-z0-9-]{1,23}$` | 来自 `--node-id`、`EXP_NODE_ID` 或 `node-<sha256(hostname)[:8]>`；用于跨机溯源与设备归因；正则下界为 2 字符，用于排除单字符误配置 |
| `exp_slug` | `^[a-z0-9][a-z0-9-]{0,31}$` | 实验短名；由实验名做 ASCII 小写化、非字母数字转 `-`，生成时截断至 24 字符预留后缀空间，人工指定最长 32 字符，空值回落 `exp` |
| 随机 hex | `^[0-9a-f]{32}$`，由 `secrets.token_hex(16)` 生成 | 128 位随机熵，解决同节点同秒同实验并发碰撞 |
| 完整校验 | `^\d{8}T\d{6}Z-[a-z0-9][a-z0-9-]{1,23}-[a-z0-9][a-z0-9-]{0,31}-[0-9a-f]{32}$` | 总长度上限 107 字符（16 + 1 + 24 + 1 + 32 + 1 + 32）；校验失败立即退出 2，不创建任何文件 |

创建与防撞流程：

1. 生成候选 `run_id` 后，对 `runs/<run_kind>/<run_id>/` 执行排他创建（Python `Path.mkdir(parents=True, exist_ok=False)`；内部使用 `mkdir`/`CreateDirectory` 原子语义），成功即预留。
2. 若目录已存在或创建竞争失败，重新生成随机 hex 重试，最多 3 次；仍失败则退出 2 并返回不含敏感信息的冲突原因，不覆盖已有目录。
3. 目录预留成功后写入 `run_record.json` 并在 `runs/index.lock` 下追加 `run_created` 事件；`run_id` 从此不可变、不可复用。共享文件系统排他语义不可靠时，追加索引时再次按 `run_id` 检查重复并拒绝重复登记（以索引去重兜底）。
4. 相关字段：`parent_run_id` 用于重跑/补跑溯源；`spec_sha256` 独立记录在运行记录，不混入 `run_id`；`run_record.json` 写入 `created_at_utc`、`node_id`、`exp_slug`、`prereg_version`、`prereg_sha256`、`git_commit`、`git_dirty`、`git_untracked_count`、`env_profile_sha256`、`run_dir`、`output_dir`。

### `prereg.json` 与 `prereg.frozen.json`

`prereg.json` 是实验参数、阈值、指标定义、数据与守卫声明的 SSOT。关键字段：

| 字段 | 类型 | 必填 | 约束与用途 |
| --- | --- | --- | --- |
| `schema_version` | integer | 是 | 当前为 `1`；未知 major 版本拒绝运行 |
| `exp_slug` / `prereg_version` | string | 是 | 与目录名一致；`prereg_version` 形如 `v1`、`v2` |
| `title` / `hypothesis` | string | 是 | 实验标题与可证伪假设 |
| `primary_metric` / `metrics` | string / array | 是 | 主指标名与指标定义（名称、方向、聚合方式、`metric_spec_version`） |
| `params` | object | 是 | 参数 SSOT；`run_ctx` 拒绝命令行覆盖其中冻结字段 |
| `datasets` | array | 是 | 每项包含 `id`、`original_md5`、`sha256`、`split` 策略与路径标识 |
| `admission` | object | 是 | 预求解准入：`comparability`（数据集/版本/指标规范/协议哈希/预算一致项）与 `power`（`sesoi`、`alpha`、`power`、`n_min`、依据）；`result` 为 `pass` 或 `fail` |
| `gates` / `stop_loss` | array / object | 是 | 多阶段布尔条件（受限表达式：`all`、`any`、比较运算、指标/守卫引用，不执行任意代码）与止损上限（时间、尝试次数、失败门禁数） |
| `row_identity` | object | 是 | 行级身份列声明：`column`、`unique: true`、是否要求非空 |
| `expected_artifacts` | array | 是 | 预期产物相对路径、预期行数、是否要求哈希 |
| `guards` | object | 否 | 锚点运行列表与容差设置（位级相等或 `abs_tol`/`rel_tol`） |
| `author_alias` / `created_at_utc` | string | 是 | 作者别名与 UTC 时间；不保存真实姓名或邮箱等敏感信息 |

规范化序列化固定为：对象键按字典序排序、分隔符 `(",", ":")`、UTF-8 无 BOM、`ensure_ascii=False`，不使用缩进；对结果字节串计算 SHA-256 小写十六进制。`prereg.frozen.json` 结构：

```json
{
  "schema_version": 1,
  "prereg_version": "v1",
  "prereg_path": "prereg/sft-lr1e4/v1/prereg.json",
  "prereg_sha256": "3f7c...",
  "canonicalization": "json-sort-keys-compact-utf8",
  "frozen_at_utc": "2026-12-15T09:00:00Z",
  "frozen_by": "x-dc",
  "git_commit": "a1b2c3d...",
  "git_dirty": false,
  "git_untracked_count": 0,
  "anchor_tag": "prereg/sft-lr1e4/v1",
  "anchor_commit": "a1b2c3d...",
  "prereg_blob_sha256": "7d1e...",
  "tag_signature_verified": true
}
```

冻结与校验口径：

- `prereg freeze` 在写入前要求 `precheck` 通过、`git_dirty=false`、`git_untracked_count=0`、Git 提交存在；`precheck` 报告记录 `precheck_input_sha256`，`prereg freeze` 重算当前 `prereg.json` 规范化哈希并与该值比对，不一致时退出码 2；`--level official` 还要求 `anchor_tag` 为 annotated/signed Tag，`git tag -v` 验证通过，且 Tag 指向的提交与 `git_commit` 一致。`smoke`/`quick` 可省略签名 Tag，但冻结记录中 `tag_signature_verified=false`，且该预注册不能用于正式运行。
- `prereg.frozen.json` 写入后视为不可变；修订必须在新版本目录创建全新预注册并重新冻结、提交与签名。
- `run_ctx precheck/run/verify`、MCP 只读查询、Hook `PostToolUse` 与 `pre-commit` 校验均按同一规范化规则重算 `prereg_sha256`；`precheck`/`verify` 内容校验失败退出 1，`run`/`promote`/`freeze` 因前置条件或哈希不符拒绝启动退出 2，Hook 返回 `continue` 诊断，`pre-commit` 退出 1。

### `runs/index.jsonl` 扩展字段、锁与安全轮转

`runs/index.jsonl` 每行是一个只追加的轻量事件对象，保存进度与治理摘要，不嵌入大段指标或数据。核心字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `schema_version` | integer | 当前 `1` |
| `event_id` | string | `evt-<YYYYMMDDTHHMMSSZ>-<node_id>-<8hex>`，采用 UTC 紧凑格式，全局去重键 |
| `event_type` | string | `index_header`、`run_created`、`run_started`、`run_checkpoint`、`gate_evaluated`、`run_finished`、`run_stopped`、`run_voided`、`run_verified`、`sync_requested`、`sync_approved`、`sync_completed`、`sync_failed` |
| `ts_utc` | string | ISO-8601 UTC 秒级时间 |
| `run_id` / `parent_run_id` | string/null | 运行标识与重跑父运行 |
| `node_id` / `exp_slug` / `project` | string | 跨机溯源与课题归属 |
| `run_kind` | string | `official`、`smoke`、`quick`、`deprecated` |
| `status` | string | `created`、`running`、`succeeded`、`failed`、`stopped`、`voided` |
| `stage` / `segment_key` / `resume_key` | string/null | 分段续跑复合键；`resume_key` 为 `(run_id, stage, segment_key, spec_sha256)` 的规范化哈希 |
| `prereg_version` / `prereg_sha256` | string | 冻结预注册引用 |
| `git_commit` / `git_dirty` / `git_untracked_count` | string/boolean/integer | 干净树权威门槛；正式实验与晋升要求 `git_dirty=false` 且 `git_untracked_count=0` |
| `env_profile_sha256` | string | 环境画像规范化哈希，用于跨机归因 |
| `seed` / `tags` | integer/array | 随机种子与标签（`tags` 用于同步清单展示） |
| `metrics_summary` | object | 少量标量关键指标，禁止大数组与原始样本 |
| `expected_artifacts` / `artifacts` | array | 预期与已落盘产物摘要：`path`、`sha256`、`bytes`、`rows`、`finalized` |
| `row_counts` | object | `expected`、`actual` 与差异说明 |
| `evaluation_sha256` / `guard_report_sha256` | string/null | 统一评测与守卫报告哈希 |
| `sync_status` / `sync_receipt_id` | string/null | 同步状态投影：`not_synced`、`prepared`、`approved`、`syncing`、`synced`、`failed_network`、`failed_policy`；同步状态不回写 `CANONICAL` |
| `void_marker` / `voided_reason` | string/null | 显式作废标记文件名与原因（如 `RUN.voided-20261215T103000Z.json`） |
| `run_dir` / `output_dir` | string | 轻量运行目录与重产物目录的相对路径 |
| `error_redacted` | string/null | 已脱敏错误摘要，禁止包含密钥、令牌或完整命令行环境 |

示例（单行 JSON）：

```json
{"schema_version":1,"event_id":"evt-20261215T093012Z-gpu03-9f86d081","event_type":"run_created","ts_utc":"2026-12-15T09:30:12Z","run_id":"20261215T093012Z-gpu03-sft-lr1e4-9f86d081884c7d659a2feaa0c55ad015","parent_run_id":null,"node_id":"gpu03","exp_slug":"sft-lr1e4","project":"paper-x","run_kind":"official","status":"running","stage":"train","segment_key":"shard-000:0-4999","resume_key":null,"prereg_version":"v1","prereg_sha256":"3f7c...","git_commit":"a1b2c3d...","git_dirty":false,"git_untracked_count":0,"env_profile_sha256":"b9e2...","seed":42,"tags":["baseline"],"metrics_summary":{"val_loss":1.12},"expected_artifacts":[{"path":"predictions.jsonl","rows":10000}],"artifacts":[],"row_counts":{"expected":10000,"actual":0},"evaluation_sha256":null,"guard_report_sha256":null,"sync_status":"not_synced","sync_receipt_id":null,"void_marker":null,"voided_reason":null,"run_dir":"runs/official/20261215T093012Z-gpu03-sft-lr1e4-9f86d081884c7d659a2feaa0c55ad015","output_dir":"outputs/official/20261215T093012Z-gpu03-sft-lr1e4-9f86d081884c7d659a2feaa0c55ad015","error_redacted":null}
```

锁与轮转协议：

- 锁文件 `runs/index.lock` 使用排他创建，内容记录 `{pid, node_id, acquired_at_utc, purpose}`；获取失败时以 100ms 间隔重试，默认超时 10 秒。锁持有超过 5 分钟且同节点进程不存在时允许 `run_ctx` 在输出告警后清理陈旧锁；存活进程的锁禁止自动删除。
- 追加时以 `open("a", encoding="utf-8")` 写入完整单行并 flush/fsync，单行内不得跨行；写入前校验 `event_id` 不存在。读取端忽略并报告无法解析的尾部半行，不修改历史行。
- 轮转阈值由 `.exp-contract.yaml` 配置，默认大小 16 MiB 或 50,000 行。达到阈值时在锁内将 `runs/index.jsonl` 原子重命名为 `runs/archive/index-<YYYYMMDDTHHMMSSZ>-<seq>.jsonl`（紧凑 UTC，避免非法路径字符），在同目录写 `<name>.sha256`，随后创建新的 `runs/index.jsonl` 并写入 `index_header` 事件（含 `previous_archive` 与 `archive_sha256`）。读取时按归档序号与活动索引顺序重组；轮转中途崩溃时保留临时文件与旧索引，`run_ctx verify --index` 报告并恢复。

复合键续跑与行级约束：

- checkpoint 位于 `runs/<run_kind>/<run_id>/checkpoints/<stage>/<segment>.json`，记录 `resume_key`、`last_row_identity`、`line_count`、`byte_offset`、`prereg_sha256`、`spec_sha256`、`env_profile_sha256`、`git_commit`。续跑前校验这些值全部一致，并检查输出文件前 `byte_offset` 行与身份列无重复、无空值；不一致时拒绝续跑并要求新建运行。
- 数据行增量写入，每行以换行结束并 flush，按批次 fsync 与更新 checkpoint；崩溃可能留下不完整尾行，恢复模式只允许截断到最后已确认 checkpoint 偏移并记录恢复事件，正常模式直接失败。
- 最终产物完成后写入 `outputs/<run_kind>/<run_id>/manifest.json`，包含每个文件的 `sha256`、`bytes`、`rows`、`finalized: true`；后续检测到文件增大、哈希变化或行数变化时标记为追加违规，`verify` 失败并阻断晋升。

### `CANONICAL` 多版本演进结构

`canonical/CANONICAL.json` 是唯一稳定读取入口，指向不可变快照；快照按论文阶段命名并单调递增；`events.jsonl` 只追加审计记录。版本号 `vN-<stage>` 中的 `<stage>` 取 `submission`、`revision`、`camera-ready` 等短横线小写标识，`N` 单调递增且永不复用。

```json
{
  "schema_version": 1,
  "current_version": "v2-revision",
  "snapshot_path": "snapshots/v2-revision.json",
  "snapshot_sha256": "9f86d081...",
  "previous_version": "v1-submission",
  "event_seq": 12,
  "updated_at_utc": "2026-12-15T12:00:00Z",
  "approved_by_alias": "x-dc"
}
```

快照 `canonical/snapshots/v1-submission.json`（结构同样适用于 `v2-revision.json`、`v3-camera-ready.json`）：

```json
{
  "schema_version": 1,
  "version": "v1-submission",
  "stage": "submission",
  "parent_version": null,
  "supersedes": [],
  "created_at_utc": "2026-12-15T12:00:00Z",
  "paper_anchor": {
    "venue": "target-venue",
    "submission_id": "sub-001",
    "anchor_tag": "canonical/v1-submission"
  },
  "bindings": [
    {
      "claim_id": "C1",
      "figure": "fig2",
      "table": "tab1",
      "run_id": "20261215T093012Z-gpu03-sft-lr1e4-9f86d081884c7d659a2feaa0c55ad015",
      "metric": "accuracy",
      "value": 0.912,
      "n": 10000,
      "prereg_sha256": "3f7c...",
      "env_profile_sha256": "b9e2...",
      "evaluation_sha256": "c4a1..."
    }
  ],
  "entries": [
    {
      "run_id": "20261215T093012Z-gpu03-sft-lr1e4-9f86d081884c7d659a2feaa0c55ad015",
      "exp_slug": "sft-lr1e4",
      "status": "active",
      "prereg_version": "v1",
      "prereg_sha256": "3f7c...",
      "env_profile_sha256": "b9e2...",
      "evaluation_sha256": "c4a1...",
      "guard_report_sha256": "d7e3...",
      "retraction": null
    }
  ]
}
```

不可变快照规则与事件模型：

- 已存在的快照文件按内容哈希视为不可变；`promote`/`retract` 发现目标文件已存在且哈希不同直接拒绝，要求使用下一个版本号。快照自身不包含自身的哈希；其哈希保存在 `CANONICAL.json` 与事件记录中。
- 指针推进使用 `canonical/.lock` 排他锁并读取当前 `event_seq` 做 CAS：写入新快照临时文件、fsync、原子替换，再原子替换 `CANONICAL.json`，最后追加事件。并发晋升只有一个成功，另一个返回当前版本与事件序号并提示重新基于新版本生成快照。
- `canonical/events.jsonl` 每行包含 `seq`、`ts_utc`、`event_type`（`init`、`promote`、`bind`、`retract`、`verify_fail`）、`from_version`、`to_version`、`snapshot_sha256`、`actor_alias`、`reason`、`anchor_tag`、`prev_event_sha256`；`seq` 单调递增，`prev_event_sha256` 串联审计链。事件只追加，不修改历史行。
- 撤回（`retracted`）：在新快照的条目中写入 `"status": "retracted"` 与 `retraction: {"retracted_in": "v2-revision", "reason": "原因", "actor_alias": "x-dc", "retracted_at_utc": "..."}`，同时在 `events.jsonl` 追加 `retract` 事件；旧快照保留原状态不变，下游统计与判定书回查排除 `retracted` 条目，但历史查询仍可看到条目与撤回原因。
- 显式绑定：`bindings` 将论文/判定书声明（`claim_id`、图、表、数字）绑定到 `run_id`、指标与验证哈希；未在 `bindings` 中显式绑定或被标记 `retracted` 的运行不参与论文数字统计。
- 与 SwanLab 解耦：快照与事件中不出现 `sync_status`、远端 URL 或同步时间；同步状态变化只写 `runs/index.jsonl` 投影与 `sync/receipts.jsonl`，不会触发行号或 `CANONICAL` 版本递增。
- 判定书数字包 `canonical/decision_pack.json` 字段：`schema_version`、`snapshot_version`、`numbers[]`（每项含 `number_id`、`claim_id`、`run_id`、`metric`、`value`、`n`、`unit`、来源 `figure`/`table`）、`generated_at_utc`；`run_ctx verify --decision-pack` 对照当前或指定快照、`bindings` 与 `--replay` 结果回查数值与样本量，任一不一致退出 1 并输出差异项。

### `env.schema.yaml` 与脱敏指纹 Schema

实验仓库只保存变量清单与分级声明，不保存任何密钥值。`env.schema.yaml` 示例：

```yaml
schema_version: 1
node_id:
  env: EXP_NODE_ID
  pattern: "^[a-z0-9][a-z0-9-]{1,23}$"
  fallback: "node-<sha256(hostname)[:8]>"
variables:
  - name: CUDA_VISIBLE_DEVICES
    tier: public
    required: false
    normalize: string
  - name: OMP_NUM_THREADS
    tier: public
    required: false
  - name: PYTHONHASHSEED
    tier: public
    required: false
  - name: EXP_NODE_ID
    tier: public
    required: false
  - name: SWANLAB_API_KEY
    tier: secret
    provider: keyring
    required_for: [sync]
    record: presence_only
  - name: HF_TOKEN
    tier: secret
    provider: keyring
    required_for: []
    record: presence_only
  - name: USER_ALIAS_SOURCE
    tier: fingerprint
    method: "sha256_hex[:8]"
    record: hash_only
fingerprints:
  - id: host_alias
    source: hostname
    method: "sha256_hex[:8]"
  - id: user_alias
    source: username
    method: "sha256_hex[:8]"
hardware:
  - gpu_model
  - gpu_count
  - driver_version
  - cuda_version
  - cpu_model
  - cpu_count
  - ram_gb
  - os_name
  - os_arch
dependencies:
  - python_version
  - uv_version
  - uv_lock_sha256
  - packages_summary
```

分级与脱敏规则：

| 分级 | 采集方式 | 落盘内容 | 禁止项 |
| --- | --- | --- | --- |
| `public` | 仅采集白名单列出的变量名；变量名匹配敏感词（key、secret、token、password、passwd、credential、auth）时强制降级为 `secret`；对 `public` 变量的值也执行 `SECRET_PATTERNS` 扫描，命中即降级为 `secret` 并剔除该值 | 归一化后的值；路径中的用户主目录与工作区替换为 `<HOME>`、`<WORKSPACE>`，盘符与个人绝对路径剔除 | 拒绝全量 `os.environ` 快照；不在 profile 中保存用户账号名或真实主机名 |
| `fingerprint` | 仅对白名单字段计算哈希前缀 | 例如 `sha256_hex[:8]`，不含原值 | 不保存可逆值；不在日志或 MCP 中展开 |
| `secret` | 只检查是否存在及提供者可用性；绝不读取值写入任何文件 | `secret_presence: {SWANLAB_API_KEY: true, HF_TOKEN: false}` | 禁止写入仓库、台账、`CANONICAL`、环境画像、错误消息、Hook 诊断与 MCP 输出；禁止作为命令行参数传递 |

密钥注入与扫描：

- 提供者优先级：`OS Keychain`（`keyring` 适配 Windows Credential Manager、macOS Keychain、Linux Secret Service）> 本机独立 secrets 文件（环境变量 `EXP_CONTRACT_SECRETS_FILE` 指定，默认 `~/.config/exp-contract/secrets.env`，要求权限 `0600` 或等价 Windows ACL）。两者都不可用时，需要密钥的操作失败关闭并输出脱敏错误；离线运行不依赖密钥。
- 运行时仅在构造子进程环境时读取所需 Key 并注入 `env`，不写入父进程持久环境、不写入仓库 `.env`、不通过命令行参数传递。SwanLab 同步只在 `sync execute` 阶段注入 `SWANLAB_API_KEY`。
- 插件内自带 `SECRET_PATTERNS` 与 `ASSIGNMENT_SECRET_PATTERN` 模式副本（Node Hook 与 Python 采集/门禁共用同一份声明），由测试锁定其与现有 `plugins/diagram-drawing/hooks/core/policy.mjs`、`scripts/mcp-apply.py` 的敏感键及 `${ENV_VAR}` 引用校验集合一致；插件运行时不导入仓库根 `scripts/`。`env` 采集时对 `public` 变量的值同样执行 `SECRET_PATTERNS` 扫描，命中即降级为 `secret` 并剔除该值。Hook `PreToolUse`、`scripts/exp-contract-gate.py --staged`（审批后新增）与日志脱敏统一使用同一组模式，命中时只报告文件路径、行号与模式类别，不输出秘密值。

环境画像结构 `env/profiles/<node_id>/<YYYYMMDDTHHMMSSZ>.json`（文件名使用紧凑 UTC，避免 Windows 路径非法字符 `:`；JSON 内 `captured_at_utc` 保留 ISO-8601 时间）：

```json
{
  "schema_version": 1,
  "node_id": "gpu03",
  "captured_at_utc": "2026-12-15T09:30:05Z",
  "public": {
    "CUDA_VISIBLE_DEVICES": "0,1",
    "OMP_NUM_THREADS": "8",
    "PYTHONHASHSEED": "0",
    "EXP_NODE_ID": "gpu03"
  },
  "fingerprints": {
    "host_alias": "a1b2c3d4",
    "user_alias": "e5f6a7b8"
  },
  "hardware": {
    "gpu_model": "gpu-model-string",
    "gpu_count": 2,
    "driver_version": "xxx.xx",
    "cuda_version": "xx.x",
    "cpu_model": "cpu-model-string",
    "cpu_count": 32,
    "ram_gb": 128,
    "os_name": "Linux",
    "os_arch": "x86_64"
  },
  "dependencies": {
    "python_version": "3.12.x",
    "uv_version": "0.x.x",
    "uv_lock_sha256": "...",
    "packages_summary": "sha256:..."
  },
  "secret_presence": {
    "SWANLAB_API_KEY": true,
    "HF_TOKEN": false
  }
}
```

画像文件自身不写入 `env_profile_sha256`（避免自引用）；`env_profile_sha256` 由 `run_ctx` 对画像规范化 JSON 计算后写入 `run_record.json` 与 `runs/index.jsonl`，可选在画像同目录写 `<YYYYMMDDTHHMMSSZ>.sha256` 侧车。跨机归因通过 `node_id` 定位目录并比对 `env_profile_sha256` 与字段差异。

### 其余核心数据结构与接口

- **`outputs/<run_kind>/<run_id>/manifest.json`**：`schema_version`、`run_id`、`run_kind`、`finalized`、`finalized_at_utc`、`files[]`（`path`、`sha256`、`bytes`、`rows`、`line_count`、`identity_column`）、`expected_totals`、`actual_totals`、`evaluation_sha256`、`guard_report_sha256`；用于禁追加检测与行数对账。
- **`guards/guard_pins.jsonl`**：每行一个历史守卫钉，字段为 `pin_id`、`created_at_utc`、`anchor_run_id`、`artifact_sha256`、`metric`、`expected`、`tolerance`（`{"mode": "bitwise" | "abs_rel", "abs_tol": 0, "rel_tol": 0}`）、`split_manifest_sha256`、`dedup_report_sha256`；只追加，修改或删除旧行会被 `run_ctx verify` 报告。
- **切分与查重报告**：`split_manifest.json` 记录策略、种子、分组键与文件哈希；`dedup_report.json` 记录 `train->test` 与 `test->train` 双向检查结果、命中键与处理结果；两者哈希进入预注册校验与守卫报告。
- **`sync/plans/<plan_id>.json`**：`plan_id`（`syncplan-<YYYYMMDDTHHMMSSZ>-<8hex>`）、`created_at_utc`、`expires_at_utc`、目标项目/工作区、`runs[]`（`run_id`、`node_id`、`exp_slug`、`run_kind`、`status`、`git_dirty`、`git_untracked_count`、`metrics_summary`、`tags`、`offline_dir`、`size_bytes`、`checksum`、`eligible`、`reasons`）、`plan_sha256` 与扫描摘要；不含密钥值。
- **`sync/approvals/<plan_id>.json`**：`plan_id`、`plan_sha256`、`approver_alias`、`approved_at_utc`、`expires_at_utc`、`approval_nonce`、`approval_sha256`；由用户手工命令生成，Agent 不写入。
- **`sync/receipts.jsonl`**：只追加每条同步回执，包含 `receipt_id`、`plan_id`、`approval_sha256`、`run_id`、`status`（`synced`、`failed_network`、`failed_policy`）、`started_at_utc`、`finished_at_utc`、`remote_url`（可选）、`error_redacted`；不回写 `CANONICAL`。
- **退出码约定**（`run_ctx` 与辅助 CLI）：`0` 成功；`1` 内容校验失败（`precheck`/`verify` 的产物、门禁、守卫、对账、数字包回查，以及提交门禁与审批过期）；`2` `run`/`promote`/`freeze` 因前置条件或哈希不符拒绝启动，以及用法错误、策略拒绝、签名缺失/无效、明文密钥命中或 `run_id` 冲突耗尽重试；`3` 可选网络类失败（或统一归入 1 并在回执中标明 `failed_network`，实现时固定一种并在测试覆盖）。

### MCP 只读工具接口（`exp-contract-ledger`）

审批通过后作为插件级 stdio MCP 提供，服务名使用 `<plugin-id>-<server>` 前缀 `exp-contract-ledger`。配置只含 `command`、`args`、`env`，禁止明文凭据、认证头、SSE 与远程 URL；`env` 只接受非敏感路径引用（如 `EXP_CONTRACT_ROOT`）。MCP 只读打开文件，不启动子进程写入、不访问网络、不读取密钥存储或 `secret` 变量值。

| 工具 | 输入 | 输出 | 说明 |
| --- | --- | --- | --- |
| `exp_list_runs` | `project?`、`exp_slug?`、`node_id?`、`run_kind?`、`status?`、`tag?`、`since?`、`until?`、`cursor?`、`limit?`（默认 50，最大 200） | `{items, next_cursor, total_estimated}`；条目含 `run_id`、`node_id`、`exp_slug`、`run_kind`、`status`、`git_dirty`、`git_untracked_count`、`tags`、`metrics_summary`、`sync_status` | 读取 `runs/index.jsonl` 与归档，按 `event_id` 去重投影；不读取 `outputs/` 大文件 |
| `exp_get_run` | `run_id` | `run_record`、最新事件摘要、`artifacts` 元数据、`row_counts`、`guard_report_sha256`、`evaluation_sha256`、`void_marker` | 只读查询单次运行 |
| `exp_get_canonical` | `version?`（缺省当前指针） | 指针信息、快照 `version`/`stage`/`bindings`/`entries`（含 `retracted` 标记）、快照哈希校验结果 | 读取 `CANONICAL.json` 与指定快照 |
| `exp_diff_canonical` | `from_version`、`to_version` | `added`、`removed`、`changed`、`retracted`、`binding_changes` | 仅读两个快照，不修改事件流 |
| `exp_get_env_profile` | `node_id`、`captured_at_utc?` 或 `sha256?` | 脱敏环境画像与计算出的 `profile_sha256` | 只返回公开字段、哈希前缀与 `secret_presence` 布尔值 |
| `exp_verify_report` | `run_id?`、`decision_pack?`、`version?` | 只读复核结果：哈希一致项、漂移项、缺失项、`retracted` 排除项 | 执行与 `run_ctx verify` 同口径的只读检查，不写报告文件到仓库 |

安全与错误语义：所有工具返回 `{ok: boolean, data?: object, error?: {code, message}}`；错误消息统一脱敏，不包含秘密、绝对用户路径或不必要的本机信息；`exp_root` 未配置或不存在时返回 `{ok: false, error: {code: "EXP_ROOT_NOT_FOUND"}}`；快照文件被篡改时返回哈希不一致项并拒绝返回被篡改内容作为可信数据。MCP 不提供任何写工具、审批工具或同步执行工具。

### Hook 事件契约

插件 Hook 严格遵循 R22–R31：仅使用 `SessionStart`、`PreToolUse`、`PostToolUse`、`Stop` 四个事件；Core 只处理 R24 规范化输入 `{event, tool_name, tool_args, file_path, workspace_root}`，不读取宿主私有字段；Adapter 采用 Node `.mjs` 薄适配器，Antigravity 恒退出码 0 且输出单个 camelCase protojson，Claude Code `deny` 退出码 2 并将原因写入 stderr，`continue` 通过 `additionalContext` 注入；解析失败或策略异常返回 `continue` 诊断，不覆盖策略层 `deny`（R25）。

| 事件 | Matcher | 策略与触发条件 | 决策 |
| --- | --- | --- | --- |
| `SessionStart` | 无 | 只读探测当前工作区是否为实验仓库（存在 `.exp-contract.yaml` 或 `prereg/`/`canonical/` 标记）；探测 `node_id` 别名、`uv`/`git` 可用性、当前预注册冻结状态、`CANONICAL` 当前版本、待审批同步计划数量；耗时目标小于 1 秒 | 正常 `allow`；存在缺失或待处理项返回 `continue` 注入简短提示；不打印绝对用户路径或秘密 |
| `PreToolUse` | `write_file\|edit_file\|run_command` | 1）工具参数字符串命中 `SECRET_PATTERNS` 或敏感赋值模式；2）`write_file`/`edit_file` 目标为 `prereg.frozen.json`、已冻结版本目录内的 `prereg.json`、`canonical/CANONICAL.json`、`canonical/snapshots/*.json`、`canonical/events.jsonl`、`runs/index.jsonl`、`runs/archive/*` 或已最终化 `outputs/**/manifest.json` 指向的受保护产物；3）`run_command` 出现对上述路径的重定向/`sed -i`/`tee`/`cp`/`mv`/`rm`，或直接调用 `swanlab sync`、`run_ctx sync approve`（Hook 直接拒绝；`run_ctx sync execute` 放行并由 `run_ctx` 对审批文件做硬校验） | 命中任一规则返回 `deny` 并给出不含秘密的原因；受保护路径提示改用 `run_ctx` 受控命令；非实验仓库或普通路径 `allow` |
| `PostToolUse` | `write_file\|edit_file\|run_command` | 对刚写入的 `prereg*.json`、`prereg.frozen.json`、`canonical/*.json`、`runs/index.jsonl`、`env.schema.yaml`、`sync/plans/*.json` 做只读解析与结构检查；`prereg.frozen.json` 比对同目录 `prereg.json` 规范化哈希；`CANONICAL.json` 校验指针指向的 `snapshot_sha256` 是否存在一致；发现解析失败、哈希漂移或行数异常 | `allow` 或 `continue` 附诊断提示；不修改文件、不输出秘密或完整字段值 |
| `Stop` | 无 | 只读检查是否存在未收尾状态：最新 `runs/index.jsonl` 中运行处于 `created`/`running` 且无终态事件、存在未验证的最终产物、存在 `prepared` 待人工审批的同步计划、存在冻结哈希漂移 | 存在未收尾项返回 `continue` 提示先完成 `run_ctx verify`/审批/修复；否则 `allow`；不阻断宿主退出循环 |

Hook 实现约束：

- 仅使用 Node 内置模块与 `hooks/core` 共享逻辑；不安装依赖、不修改用户全局配置、不写实验仓库或插件目录（R29）。
- `hooks.json`（Antigravity 根入口）域名为 `exp-contract-session-start` 等；`hooks/hooks.json`（Claude Code）通过 `${CLAUDE_PLUGIN_ROOT}` 调用 `hooks/adapters/claude.mjs`。两入口共享 `hooks/core/normalize.mjs` 与 `hooks/core/policy.mjs`。
- `PreToolUse` 的 `run_command` 匹配为启发式护栏，无法分析任意解释器脚本内部的文件操作；所有 `deny` 仅阻止宿主当前工具调用，强约束仍由 `run_ctx`、文件锁、签名 Tag 与 `pre-commit` 承担。
- Hook 测试使用 `node --test plugins/exp-contract/tests/test_hooks.mjs` 覆盖两个 Adapter × 四个事件 × 四类路径（允许、阻断、上下文注入/继续、非法 JSON 与异常输入 fail-open），并额外覆盖秘密不落诊断、受保护路径拒绝、非白名单事件忽略。

## 异常与兼容

| 失效情形 | 表现 | 处理与恢复口径 |
| --- | --- | --- |
| 并发 `run_id` 冲突 | 同一节点/秒/实验生成相同候选或目录已存在 | 排他创建目录失败后重生成 32 位随机 hex，最多重试 3 次；仍失败退出 2，不覆盖已有目录、不写半条索引；索引追加时按 `run_id` 再查重 |
| 并发写 `runs/index.jsonl` 或推进 `CANONICAL` | 锁竞争超时或指针 CAS 冲突 | 索引锁 10 秒重试；锁超时退出 2 且不写入；`CANONICAL` 指针 CAS 冲突返回当前 `event_seq`，要求基于最新版本重新生成快照；陈旧锁仅在超时且同节点进程不存在时告警清理 |
| 索引轮转中途崩溃 | 归档文件存在但新索引未建立，或临时文件残留 | 轮转在同一锁内完成重命名与 `index_header` 写入；恢复时校验归档 `.sha256`，缺失或损坏则保留现场并报告 `run_ctx verify --index` 失败，不静默丢弃历史 |
| Hook fail-open 物理边界 | JSON 解析失败、Core 抛异常、宿主未暴露工具调用或工具调用内部脚本写文件 | Adapter 按 R25 返回 `continue` 诊断且退出码 0（Claude 在非 deny 情况）；策略层 `deny` 不被异常兜底覆盖；无法覆盖任意脚本内部 I/O、非 Hook 客户端、`git commit --no-verify` 与宿主未实现的事件；这些路径由 `run_ctx` 硬校验、干净树门槛、签名 Tag 与实验仓库门禁兜底 |
| 网络断连或 SwanLab 远端异常 | `sync execute` 连接超时、DNS 失败、部分运行上传失败 | 离线日志与本地台账保持完整；单条运行在 `sync/receipts.jsonl` 写入 `failed_network` 与脱敏错误，不宣称成功；保留审批的可在有效期内重试，过期则重新 `sync prepare` 并取得新审批；`CANONICAL` 不发生任何变化 |
| 无 keyring 的集群节点 | `keyring` 无后端或 Secret Service 不可用 | 回落到 `EXP_CONTRACT_SECRETS_FILE` 指定的本机独立 secrets 文件，并校验文件权限；两者都不可用时需要密钥的 `sync execute` 失败关闭并输出脱敏错误，离线运行与只读查询继续工作；禁止回落到仓库 `.env` 或明文配置文件 |
| 签名 Tag 缺失、未签名或指向不同提交 | `prereg validate/anchor` 或正式运行门禁报错 | `run_ctx` 以退出码 2 拒绝创建正式运行；提示用户完成提交并使用自身签名密钥创建 `prereg/<exp_slug>/v<N>`；若远端历史被改写，通过受保护分支与重新签名的新版本处理 |
| 预注册或受保护文件已被改动 | 规范化哈希不一致、Hook 拦截失败或 `pre-commit` 拦截 | `precheck`/`verify` 内容校验失败退出 1，`run`/`promote`/`freeze` 拒绝启动退出 2 并记录脱敏事件；若已进入暂存区，阻断提交；若已进入历史且涉及秘密，按密钥泄露事件处理：撤销并轮换密钥、清理历史、重新建立签名锚点；本设计不承诺绝对不可绕过 |
| 磁盘写满或原子替换失败 | 临时文件残留、`manifest.json` 未标记 `finalized`、指针未推进 | 保留既有完整文件；写入流程先临时文件后 fsync/rename，失败清理临时文件并返回非零；`verify` 将未完成状态标为可重试，不把部分结果当作成功 |
| 环境画像漂移或节点别名重复 | 同 `node_id` 多机画像不同、`env_profile_sha256` 与运行记录不一致 | 跨机归因报告列出差异；运行记录以实际画像哈希为准；同一 `node_id` 被复用时在 `env/nodes.yaml` 与报告中提示冲突，修正别名后新运行使用新别名，历史 `run_id` 仍可溯源 |
| 历史项目与旧台账兼容 | 旧版 M-PCA/Audit-Conclusion 目录缺少新字段、旧格式行或旧时间戳目录 | 只读适配：缺失字段按 `null`/`legacy: true` 处理，旧记录可被 MCP 与 `exp_import` 只读展示；旧记录不自动进入 `CANONICAL`，需补跑验证或显式迁移；不删除、不改写旧目录；未包含 `.exp-contract.yaml` 的仓库不触发写操作与 Hook 拦截 |
| `mdlineage` 残留引用 | 文档或脚本引用 `mdlineage` 命令 | 仓库范围检索为零引用；后续评审与模板新增内容禁止引入 `mdlineage`，链接与数字一致性由本设计的自建守卫脚本与 `--replay` 回查承担 |
| 插件 Schema 版本不兼容 | `schema_version` 高于当前支持的主版本 | `run_ctx`、MCP 与 Hook 均拒绝猜测未知主版本：`run_ctx` 退出 2，MCP 返回明确错误，Hook 返回 `continue` 诊断；次版本新增可选字段保持向前兼容 |

兼容性说明：

- 现有 6 个插件、公开导出集合与钩子行为不受影响；`exp-contract` 为 `private`、`incubating` 插件，不进入公开导出树（R47/R49）。
- 输出目录例外只适用于声明 `.exp-contract.yaml` 的实验仓库；未声明时 `exp-contract` 命令失败并提示创建标记或传 `--exp-root`，避免静默改写其他项目。
- 旧实验项目可保留原有目录，先用只读 MCP/导入检查评估，再逐步迁移到 `prereg/<exp_slug>/v<N>/` 与 `canonical/` 结构；迁移过程不自动修改历史快照。

## 备选与取舍

| 备选方案 | 优点与最强反驳 | 否决或采纳原因（对应目标与边界） |
| --- | --- | --- |
| `run_id` 采用纯 UUIDv7 / ULID | UUIDv7 全球唯一、时间有序、生态成熟，不依赖节点配置与实验短名，是通用分布式系统的稳妥选择 | 本设计采用 `{UTC}-{node_id}-{exp_slug}-{32hex}`：在保留 128 位随机唯一性的同时，让实验目录、台账、跨机归因和排障人眼可读，`node_id` 与 `exp_slug` 直接嵌入 ID；代价是长度增加与需要校验 slug 规则。中心发号器或数据库自增 ID 需要常驻服务，与无服务边界冲突 |
| `run_id` 仅用 `UTC + node_id + 秒级序号` | 更短、可读、可用节点内计数器保证同节点唯一 | 多机各自维护序号在离线/重装/共享盘场景下难以可靠协调，且序号分配需要锁或注册中心；随机 32 位 hex 以极小碰撞概率换取零协调，由排他目录创建与索引查重兜底 |
| 预注册防篡改只用本地规范化哈希 | 实现最简单、无 Git 流程负担，能发现误改与漂移，适合草稿和小型个人实验 | 采纳为第一层；同时叠加 Git 提交与人工签名 Tag 作为第二层，因为 Agent 若拥有相同文件写权限可以同步重算本地哈希。外部时间戳/公证服务能提供更强第三方证明，但引入网络依赖、成本与常驻集成，当前阶段不采用；若未来需要跨机构投稿认证，可评估接入外部公证或硬件签名 |
| 预注册防篡改只靠 Hook 拦截 | 在宿主工具调用层即时反馈，开发量小于 Git 流程，适合作为体验层护栏 | Hook 只看宿主暴露的工具调用，无法阻断脚本内部文件写，且按 R25 必须 fail-open；采纳为第三层提醒与拦截，不作为唯一信任根 |
| `CANONICAL` 只保留单文件并用 Git Tag 锚定 | Git Tag 零新机制、天然版本历史、可签名审计，适合提交频率低的小项目 | 本设计采用「当前指针 + 不可变快照 + 只追加事件流」：同一工作树可并存 `v1-submission`、`v2-revision`、`v3-camera-ready` 并直接 diff，支持 `retracted` 标记、显式绑定与并发 CAS，且可叠加 Git Tag 作为投稿锚点；代价是多文件维护与指针一致性校验。内容寻址存储（CAS）完整性高但增加实现复杂度且人类不可读；SQLite 查询方便但二进制文件不适合 Git 审计，均不采用 |
| 环境与 Key 采用外部 Secret Manager（Vault/1Password/云 KMS） | 多机共享体验最佳，支持轮换、审计与细粒度权限，团队协作场景明显优于本机方案 | 当前为个人/小规模多机研究场景，引入外部服务会增加登录态、网络依赖、CLI 与运维成本；先采用 OS Keychain 为主、本机独立 secrets 文件为无 keyring 节点回退。若二期机器数量、协作人数或合规要求显著增长，按退出条件评估接入外部 Secret Manager，并评估其 CLI 是否触及 R37 冻结 |
| 在仓库内用 sops/age 加密保存 secrets | 密文可随 Git 分发，部署轻量，适合共享非高风险配置 | 解密密钥仍需落在本机；Agent 与用户同权限时可读取解密后的值，且配置错误风险高；本设计以「仓库只存 `env.schema.yaml`、密钥不落盘」为硬要求，故将其排除；若未来需要跨机分发非核心配置，可单独评估 |
| 明文 `.env` 或仓库内配置文件保存 Key | 使用简单、无需额外工具 | 直接违反「Key 严禁明文落盘」与 R36/R50 要求，且会被 Hook 与提交门禁拦截，明确否决 |
| SwanLab 默认在线实时上传 | 无需二次操作，实验与云端面板同步延迟最低，适合实时监控场景 | 需求明确要求默认 `mode="offline"` 与人工审批门禁：冒烟、废弃、脏树或尚未通过验证的运行可能误入云端；离线模式先把所有运行记入本地台账，再由 `sync prepare/approve/execute` 控制上传，代价是多一次人工审批。若未来 SwanLab 原生提供可配置审批队列与离线策略，可重新评估精简封装 |
| 由人在外部手工执行全部 `swanlab sync` | 审批边界最直观，Agent 完全不接触同步执行 | 缺少统一计划、资格判定、回执与台账状态更新，容易遗漏或重复同步；本设计保留 `sync prepare` 自动生成清单与 `sync execute` 受控执行，同时把审批动作限定为人类手工命令 |
| 直接扩展既有核心插件承载实验契约 | 无需新建插件目录与 Manifest 生成 | 核心插件基线固定且归属清晰（diagram/dsh/infra/task-hub）；实验契约是独立孵化能力，按 R01 私有 standalone/incubating 插件落地，后续可按 0001 演进路径合并或扩展；代价是新增插件计数与文档同步，由 R59 流程处理 |
| 一期不新增 MCP，仅提供 CLI | 不触发 R32/R57 修订，减少 MCP 工具 schema 上下文占用，部署更薄 | 本设计申请新增只读 `exp-contract-ledger` MCP 以便 Agent 在多轮实验治理中以结构化只读方式查台账、快照与画像；若审批不通过，SKILL 保留只读 CLI 子命令回退。该选择需与上下文预算平衡：只暴露少量只读工具并截断输出，避免把大台账塞入会话 |
| 保留 `mdlineage` 作为链接/血缘检查 | 成熟工具可能提供现成的文档链接与血缘追踪，减少自研检查代码 | 当前仓库对 `mdlineage` 零引用，其能力与本设计的 `prereg`/`CANONICAL`/数字包回查并不重合，引入还会增加外部依赖与维护面；明确全面弃用，由自建门禁脚本与 `run_ctx verify` 承担 |

**重新评估与退出条件**：

- 当 `exp-contract` 与外部 `run_ctx` 的维护成本持续高于减少废弃实验与报废数据的收益（例如连续两个迭代周期主要用于修补契约兼容问题、核心功能无法稳定跑通）时，停止扩张并评估收敛为单一维护者工具或复用成熟实验跟踪平台。
- 当 SwanLab 官方提供默认离线队列、审批门禁与稳定离线同步接口，且覆盖本设计的三态审批与资格判定时，评估移除自建 `sync prepare/approve/execute` 封装，仅保留台账与密钥边界。
- 当所有目标节点均具备可用 OS Keychain 且不再需要本机 secrets 文件回退，或当机器/协作规模增长导致本机密钥无法满足轮换与审计要求时，重新评估密钥提供者方案，接入外部 Secret Manager 或硬件密钥；同时复核 `swanlab` 是否应进入全局 CLI 清单。
- 当多机台账合并冲突或性能需求超过文件锁 + JSONL 的物理边界（例如单索引超过配置上限且轮转读取明显影响查询、多机并发合并频繁冲突），评估引入中心化元数据服务或内容寻址台账，并重新评审「无常驻服务」边界。
- 当 `exp-contract-ledger` MCP 的工具 schema 占用或维护成本超过只读查询收益，或宿主不支持插件级 MCP / R60 复验不稳定时，退回 SKILL + 只读 CLI 方案并删除 MCP 注册申请。
- 当 `prereg` 签名锚定的用户体验阻碍正式实验执行且无法通过流程改进解决（例如签名密钥不可用、签名 Tag 校验频繁误报），重新评估签名方式（GPG/SSH/硬件令牌）或是否只在投稿前强制签名；不降低哈希与干净树门槛。
- 当仓库引入宿主原生实验台账、原生审计事件或插件标准发生导致 R32/R37/R22–R31 边界变化时，新建 design 文档重新评估本设计与 0001/0011 的衔接。

## 规范变更与注册审批申请

**审批申请表（本阶段仅申请，不执行）**：以下变更均属于后续实施项，需用户批准后按 R59 同步规范、事实源、脚本与测试；未获批项保持现状或使用回退方案。

| 序号 | 申请事项 | 目标文件 | 具体变更 | 未获批回退 |
| --- | --- | --- | --- | --- |
| 1 | 插件登记与生成物 | `agent-map.yaml`、`plugins/exp-contract/`（新建）、双端 Manifest 与 Marketplace（生成物） | 登记 `exp-contract`：`visibility: private`、`version: "0.1.0"`、`category: standalone`、`lifecycle: incubating`、`author.name: x-dc`、`skills: [exp-contract]`、描述不超过私有技能约束；创建插件目录与 `SKILL.md` 后运行 `plugin-catalog.py --apply`。同步更新 `AGENTS.md` 插件/技能计数、`docs/engineering/spec/0001` 快照说明、`docs/engineering/design/0005-plugin-context-budget.md` 活跃清单快照及 `tests/test_plugin_layout.py`、`tests/test_standalone_lifecycle.py` 等计数断言（按 R59） | 不新增插件，实验契约仅停留在文档，无宿主能力 |
| 2 | 只读实验台账 MCP 注册 | `plugins/exp-contract/mcp_config.json`、`agent-map.yaml`（`mcps.exp-contract-ledger`）、`scripts/mcp-apply.py`、`scripts/validate.py`（新增插件级 MCP 声明校验）、`scripts/assets-doctor`（`EXPECTED_MCPS` 与 R32 数量断言文案）、`scripts/doctor`（`EXPECTED_MCPS`）、`registry.yaml`（`mcp` 列表）、`docs/engineering/spec/0001`（R32/R35/R36/R57）及对应测试 `tests/test_plugin_layout.py`、`tests/test_mcp_apply.py` | 新增插件级 stdio MCP `exp-contract-ledger`，服务名为 `<plugin-id>-<server>`；`mcp-apply.py` 仅对该服务做声明校验：允许声明并校验 `scope: plugin`、`plugin: exp-contract`、`transport: stdio`、配置与 `plugins/exp-contract/mcp_config.json` 一致、无 SSE/`serverUrl`/认证头/明文凭据、秘密仅 `${ENV_VAR}`；`exp-contract-ledger` 不进入 `mcp-apply.py` 的 Grok/Claude 全局配置分发集合；`scripts/validate.py` 新增插件级 MCP 声明校验；`scripts/assets-doctor` 更新 `EXPECTED_MCPS` 与 R32 数量断言文案，`scripts/doctor` 更新 `EXPECTED_MCPS`；`registry.yaml` 增加该 MCP 健康断言（配置存在、`self-check` 可启动、只读契约可启动）；`.claude-plugin/plugin.json` 由生成器声明 `mcpServers: "./mcp_config.json"`；更新 `mcp-apply.py --check` 与 `plugin-catalog.py --check` 门禁通过。插件级 MCP 的宿主加载方式与根变量展开按 R60（未知点见待确认）实测后再宣称双端兼容 | 一期只提供 SKILL + 只读 CLI 子命令（`exp-contract ledger ...`），`agent-map.yaml` 与 `mcp_config.json` 不新增 MCP；保持 2 个 MCP 冻结现状 |
| 3 | CLI 与 Python 依赖方案 | `plugins/exp-contract/pyproject.toml`、`plugins/exp-contract/uv.lock`；条件性修改 `registry.yaml`、`docs/engineering/spec/0001`（R37/R57）、`docs/engineering/design/0002-governance-env-dependencies.md`、`AGENTS.md`、`tests/test_plugin_layout.py` | **推荐方案 A**：`swanlab`、`mcp`、`PyYAML`、`keyring` 作为插件自有 Python 依赖由 `uv` 锁定；SwanLab 通过 `uv run --project <exp-repo> python -m swanlab sync ...` 或 `uv run --project plugins/exp-contract python -m swanlab ...` 调用，不在 `registry.yaml` 增加全局 CLI，不修改 10 个全局 CLI 冻结清单；插件入口通过 `uv run --project plugins/exp-contract python -m exp_contract ...` 调用，不注册为全局 CLI。**可选方案 B**：若用户要求全局 `swanlab` 命令，则在 `registry.yaml` 的 `cli` 新增 `swanlab`（`check_cmd: "swanlab --version"`，断言 `bin_present`/`version_probe`/按需认证检查），同步修订 R37/R57、`AGENTS.md` 计数 10→11、0002 依赖表与测试 `EXPECTED_CLIS` | 采用方案 A 时无需修改 `registry.yaml` 与 CLI 冻结条款；若选择方案 B 单独审批，未获批时坚持方案 A |
| 4 | `pre-commit` 扩展 | `githooks/pre-commit`、新增 `scripts/exp-contract-gate.py`（或插件内等价门禁模块）、`AGENTS.md`、`docs/engineering/spec/0001` §9.2 与 R59、相关新增测试 | 将现有 5 步门禁扩展为 6 步：第 6 步执行 `uv run python scripts/exp-contract-gate.py --staged`，对暂存区文本文件执行：a）复用 `SECRET_PATTERNS` / `ASSIGNMENT_SECRET_PATTERN` 与 `mcp-apply.py` 敏感键模式扫描明文 Key、私钥、Bearer Token、密码赋值，命中时退出 1 且只打印路径与行号；b）若暂存区包含 `prereg.json`、`prereg.frozen.json` 或 `canonical/` 文件，按规范化规则校验 `prereg_sha256` 一致性、冻结文件 JSON 结构、快照哈希与指针一致性（无相关文件时明确跳过）；其中 `canonical/` 快照哈希校验仅在 `CANONICAL.json` 与其引用的快照文件同时处于暂存区时执行，否则输出 `skip: partial canonical staging` 并放行；c）不引入 `mdlineage`。同步更新 `AGENTS.md` 门禁说明、规范 §9.2 验收命令与测试；实验仓库复用同一规则并在其门禁中调用 `run_ctx verify` | 保持现有 5 步门禁；密钥与预注册漂移仅由 Hook 与 `run_ctx` 本地校验承担，提交层少一道防线 |
| 5 | 0011 输出目录例外登记 | `docs/engineering/spec/0011-plugin-output-convention.md`（P-01/P-03/P-11 例外登记）、`plugins/exp-contract/skills/exp-contract/references/` 内说明（插件闭合，不链接根文档） | 登记例外名称 `exp-contract-experiment-tree`：位置 `<exp_root>/env.schema.yaml` 与 `<exp_root>/{prereg,runs,outputs,env,canonical,sync,guards}`；`exp_root` 由 `--exp-root` > `EXP_CONTRACT_ROOT` > `.exp-contract.yaml` 解析，缺省失败而非静默落盘；理由：实验契约需要稳定 `run_id` 目录、预注册与权威索引可随实验仓库审计，重产物与轻台账分离；清理策略：轻量台账随 Git 追踪与保留，`outputs/` 加入实验仓库 `.gitignore` 并通过 `manifest.json` 校验和引用，作废用 `*.voided-*` 标记，重产物由用户显式归档或清理；`run_ctx` 原子写入与目录规划遵守该例外，插件不写自身目录 | 不登记例外时仍可使用 `skills-output/` 作为短期产物目录，但长期实验台账、跨机同步与 Git 审计无法按设计落地；保持 `exp-contract` 仅输出到临时 `skills-output` 并删除长期布局承诺 |
| 6 | 规范条款同步（R59） | `docs/engineering/spec/0001-plugin-cross-platform-standard.md`、`AGENTS.md`、相关测试 | 将新增插件计数、MCP 名单（若批准）、CLI 名单（若批准方案 B）、`pre-commit` 第 6 步、输出例外（若批准）与 `mdlineage` 弃用口径同步进规范与门禁说明；不修改公开集合（R47）与退役集合（R05） | 仅按已批准子项最小同步，未批准项保持原规范 |

审批边界说明：

- 第 2、3、4、5 项是用户在本任务中明确授权申请审批的事项；第 1、6 项是插件落地必需的登记与规范同步，仍单独列出等待确认。
- 第 2、3、4、5 项均以第 1 项（新增插件）获批为前置；第 1 项未获批时第 2 项自动回落到只读 CLI 方案。
- 所有变更完成后的验收必须包含 `plugin-catalog.py --check`、`validate.py plugins`、`skills-sync --check`、`mcp-apply.py --check`、`pytest` 与 `assets-doctor`；插件 Hook 必须完成双端四路径实测（R31）后才声明兼容。
- `exp-contract` 不进入公开导出，且 `export-public.py --check` 必须保持公开集合精确为 `diagram-drawing`。

## 验证

### 当前设计阶段（本次可执行）

```powershell
uv run python scripts/plugin-catalog.py --check
uv run python scripts/validate.py plugins
uv run python scripts/skills-sync --check
uv run python scripts/mcp-apply.py --check
uv run python -m pytest
git status --short
```

预期：前五条命令全部通过且无现有文件漂移；`git status --short` 仅显示 `docs/engineering/design/0006-plugin-exp-contract.md` 新增与 `docs/README.md` 修改；`docs/README.md` 的设计模式分表出现 0006 行，状态为 `rfc`。

### 插件实现后（审批通过后的验收命令）

```powershell
# 仓库治理门禁（含新增插件、MCP 与 pre-commit 第 6 步）
uv run python scripts/plugin-catalog.py --check
uv run python scripts/validate.py plugins
uv run python scripts/skills-sync --check
uv run python scripts/mcp-apply.py --check
uv run python scripts/assets-doctor --check --offline
uv run python scripts/export-public.py --check
uv run python scripts/doctor --check --format json

# 全仓测试与插件测试
uv run python -m pytest
uv run --project plugins/exp-contract python -m pytest plugins/exp-contract/tests

# Hook 双端四路径测试（Antigravity / Claude Code × 4 事件 × 允许/阻断/继续/异常输入）
node --test plugins/exp-contract/tests/test_hooks.mjs

# 目标实验仓库 run_ctx 契约最小闭环（示例路径按实验仓库实际根目录）
uv run --project <exp-repo> python -m run_ctx prereg freeze --help
uv run --project <exp-repo> python -m run_ctx precheck --prereg prereg/<exp_slug>/v1/prereg.json
uv run --project <exp-repo> python -m run_ctx verify --decision-pack canonical/decision_pack.json
uv run --project <exp-repo> python -m run_ctx eval --replay <run_id> --atomic
```

### 关键边界用例与预期

| 编号 | 类别 | 边界用例 | 预期结果 |
| --- | --- | --- | --- |
| V1 | `run_id` | 同一秒、同一 `node_id`、同一 `exp_slug` 连续创建两个运行；或预先占用候选目录；人工指定 32 字符 `exp_slug` 与 24 字符 `node_id` 构造 107 字符最大长度 `run_id`；构造 108 字符超长 `run_id` 或单字符 `node_id` | 两次生成不同 32 位 hex；占用时触发重试且不覆盖已有目录；重试耗尽退出 2；107 字符最大长度通过校验；108 字符超长与非法/单字符 `node_id`/`exp_slug` 在任何写盘前退出 2 |
| V2 | 干净树门槛 | 工作区存在已修改文件或未跟踪非忽略文件时执行 `--kind official`；随后执行 `--kind smoke` | 正式运行被拒绝并记录原因；冒烟运行可执行但 `git_dirty`/`git_untracked_count` 如实写入台账，且永不被 `canonical promote` 接纳 |
| V3 | 预注册冻结与签名 | 冻结后修改 `prereg.json` 一个数值；修改 `prereg.frozen.json`；正式运行使用未签名 Tag；Tag 指向不同提交；未提交改动后尝试正式运行 | `precheck`/`verify` 内容校验失败退出 1，`freeze`/`run` 因哈希不符拒绝启动退出 2；未签名/错指/脏树被拒绝；修改必须创建 `v2` 新版本目录；Hook 对直接改写返回 `deny`，`pre-commit` 对暂存区哈希漂移退出 1 |
| V4 | 准入与门禁止损 | `admission.result=fail` 或 `sesoi`/功效不满足时开启正式运行；阶段门禁布尔条件为假；达到止损上限 | 准入失败不创建正式运行；门禁失败写入 `gate_evaluated`/`run_stopped`，不生成可晋升结果；已产出结果通过 `run_ctx void` 写 `RUN.voided-<UTC>.json`，晋升与默认同步排除该运行 |
| V5 | 产物对账与禁追加 | 删除预期产物、改动行数、在 `manifest.json` 标记 `finalized` 后追加一行、行身份列出现重复/空值 | `run_ctx verify` 退出 1，报告缺失/行数/哈希/追加违规；身份列违规拒绝通过；阻断 `canonical promote` |
| V6 | 守卫、切分与参数 | 锚点复现超出容差或位级哈希不一致；修改历史 `guard_pins.jsonl` 旧行；训练/测试交叉出现同一实体（任一方向）；命令行覆盖冻结参数；原始数据 MD5 被篡改 | 守卫失败/违规均退出 1 并写入守卫报告；历史守卫钉不可改写检测；双向查重报告非空时阻断；参数覆盖被拒绝；MD5 不一致在任何重计算前失败 |
| V7 | 离线复算原子写 | 断网执行 `eval --replay`；在写结果前注入中断或只读目录 | 离线复算成功且结果哈希与记录比对；中断不留下半写最终文件，原产物与指针保持完整，重试后得到一致结果；哈希不一致退出 1 |
| V8 | 索引锁与轮转 | 两个进程并发追加事件；轮转阈值触发；锁文件残留但进程已死；索引尾部存在半行 | 并发追加串行化且无丢行；轮转后归档 `.sha256` 正确、活动索引含 `index_header`；陈旧锁告警清理后可恢复；半行不被静默当作有效记录 |
| V9 | `CANONICAL` 与回查 | 重复写入已存在的 `v1-submission.json`；两个进程同时 `promote` 到 `v2-revision`；在 `v2-revision` 撤回条目；仅执行 `sync execute` 改变同步状态；判定书数字包数值与快照/复算不一致 | 重复文件名不同内容被拒绝；并发晋升一个成功一个 CAS 冲突；撤回条目在新快照为 `retracted` 且旧快照不变，统计排除但历史可查；同步状态变化不递增 `CANONICAL` 版本号；数字包不一致退出 1 并列出差异项 |
| V10 | 环境与密钥 | 写入含 `sk-...`、`ghp_...`、私钥或 `password=...` 的 `write_file`/`run_command`/暂存文件；采集含敏感名变量的环境；无 keyring 但有 secrets 文件；两者均不可用；检查画像与 MCP 输出 | Hook 返回 `deny` 且诊断不含密钥值；`pre-commit` 退出 1 且只报路径/行号；画像含白名单公共值、哈希前缀与 `secret_presence` 布尔值，无原密钥；无 keyring 时 secrets 文件注入子进程成功；均不可用时需密钥操作失败关闭，离线运行正常；MCP 与日志中无明文密钥 |
| V11 | SwanLab 离线与审批 | 默认运行后检查 `sync_status`；`sync prepare` 在断网下执行；未审批执行 `sync execute`；审批后篡改计划或过期；Hook 收到直接 `swanlab sync` 命令；同步中断网 | 默认全部记入本地台账且 `sync_status=not_synced`；`prepare` 无网络输出 `run_id`/节点/脏树/指标/`tags` 且生成计划哈希；未审批/哈希不符/过期执行失败；直接 `swanlab sync` 被 Hook `deny`；断连写 `failed_network` 回执，离线目录完整，重试可行；`CANONICAL` 不变 |
| V12 | Hook 双端四路径 | 对 `agy.mjs` 与 `claude.mjs` 分别输入四个通用事件：允许输入、触发 `deny` 的输入、触发 `continue` 的输入、非法 JSON/异常输入；输入非白名单事件 | 两套适配器各路径输出符合 R26/R27；Antigravity 恒退出码 0、stdout 为单个合法 camelCase JSON；Claude deny 退出码 2 且原因在 stderr，其余退出码 0；非法输入 fail-open 为 `continue` 诊断；`deny` 不被兜底覆盖；非白名单事件被忽略；诊断不泄露密钥 |
| V13 | 格式与治理 | 新建插件后运行 `validate.py plugins`、`skills-sync --check`、`plugin-catalog.py --check`、`mcp-apply.py --check`；尝试把 `exp-contract` 设为 `public`；在插件内放 `agents/` 或引用根 `AGENTS.md`/固定盘符 | 全部校验通过（除刻意注入的负例外）；`public` 触发 R47；`agents/` 触发 R09；越界引用触发 R17/R18；`mcp_config.json` 含 SSE 或明文凭据被 `mcp-apply.py` 拒绝；公开导出树不出现 `exp-contract` |
| V14 | 历史兼容 | 读取缺少新字段的旧台账行、旧时间戳目录与未声明 `.exp-contract.yaml` 的项目；执行 Hook 与 MCP 查询 | 旧数据只读展示并标注缺失字段，不自动改动、不自动纳入 `CANONICAL`；未声明实验标记的项目 Hook 放行、命令拒绝静默写入并提示配置 `exp_root`；现有 6 个插件测试与公开导出保持不变 |

## 待确认

- 无（已于 2026-12-15 经用户审批定稿冻结）。
