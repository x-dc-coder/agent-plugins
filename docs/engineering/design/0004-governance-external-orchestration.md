# 外部编排与模型渠道设计（Lean v2）

> 状态：adr · 日期：2026-12-15 · Scope：governance
> 取代：[0001-governance-model-channels.md](./0001-governance-model-channels.md)（原模型渠道 ADR 已标记 superseded，历史事实保留在该文）

## 目标与边界

本设计约束 Lean v2 仓库中外部模型编排的实现方式：插件不内置自定义子代理；检索、设计、编码与交叉评审通过独立孵化插件 `subagent-dispatch` 调度外部 `grok` 模型完成；角色到模型的绑定集中在插件内单一登记文件，脚本负责安全护栏与过程可观测；本机模型配置与凭据由宿主 `~/.grok/config.toml` 持有。

**不做什么**（每条均带原因）：

- 不在任何插件内创建 `agents/` 目录或 `agents/*.md`：规范 R09/R21 明确禁止自定义子代理组件，宿主内置机制与外部 `/subagent-dispatch` 统一承接并行编排。
- 不在仓库内保存 API Key、Bearer Token 或私有凭据：凭据只存在于 `~/.grok/config.toml`，避免公开导出与提交历史泄密。
- 不管理供应商计费、订阅额度与账号生命周期：这些属于外部服务与用户账户设置，本仓库只做调度和结果验收。
- 不在本设计中新增常驻守护进程或远程调度服务：Mode 1 本地 CLI 加文件侧车即可满足可观测与恢复需求，降低部署和维护成本。
- 不维护仓库级在线模型清单同步器：`references/models.md` 是角色占位符的唯一维护点，具体模型 ID 的可用性由本机 `grok models` 与 `scripts/check_models.py` 现场确认。

| 范畴 | 当前工作树现状 | 本次/后续规划 |
| --- | --- | --- |
| 编排插件 | `plugins/subagent-dispatch/`（`visibility: private`、`category: standalone`、`lifecycle: incubating`，版本 `0.1.0`） | 保持独立孵化；合并或扩展按 [0008](../spec/0008-plugin-skill-management.md) 与 [0001](../spec/0001-plugin-cross-platform-standard.md) 流程执行 |
| 技能 | `plugins/subagent-dispatch/skills/subagent-dispatch/SKILL.md` 与 `references/models.md` | 换模型只改 `models.md`，不改 `SKILL.md` 中的角色占位符 |
| 脚本 | `invoke-grok.ps1`、`grok-tee.ps1`、`check-grok-status.ps1`、`extract-grok-result.ps1` | 维持 PowerShell 7.6+ 护栏与现有状态契约 |
| 连通性核验 | `scripts/check_models.py` 读取本机 `~/.grok/config.toml` 并探测 `grok` CLI | 仅扩充登记模型，不把凭据写入仓库 |

## 工作方式

调用链如下，主会话始终是“战略薄协调者”：

1. 主会话读取 `plugins/subagent-dispatch/skills/subagent-dispatch/SKILL.md` 与 [models.md](../../../plugins/subagent-dispatch/skills/subagent-dispatch/references/models.md)，把 `<WORKHORSE>` 等占位符解析为具体模型 ID、思考档位与轮次上限。
2. 将任务书写入产物目录下的 `scratch/grok-<slug>.prompt.md`，通过 `--prompt-file` 传入；禁止在命令行内联多行提示词。
3. 主会话调用 `scripts/invoke-grok.ps1`，显式传入 `-Mode`、`-Dir`、`-Slug`、`-m` 以及 `-Skill` 或 `-NoSkill`。包装脚本先执行前置检查，再用 `pwsh` 驱动无头 `grok`，并通过 `grok-tee.ps1` 把 stream-json 落盘为 `.jsonl`、调试日志落盘为 `.debug.log`、侧车状态写入 `.jsonl.status.json`。
4. 主会话在后台启动长任务后交给 `watcher` 本机子代理监控；`watcher` 只用一次性定时器调用 `check-grok-status.ps1`，出现异常才唤醒主会话，全部任务到达终态后停止调度并由主会话强制清理。
5. 任务终态后由 `extract-grok-result.ps1` 从 `.jsonl` 提取 `.result.md`，再由 `verifier` 在 Quick-Check Gate 内做只读核验；Mode B2 的合并与 worktree 清理由主会话负责。
6. `invoke-grok.ps1` 退出时向 `~/.grok/dispatch-history.jsonl` 追加摘要行，供事后审计。

执行模式：

| 模式 | 权限与工作区 | 用途 |
| --- | --- | --- |
| `A1` | `bypassPermissions`、只读工具白名单、`--disable-web-search` | 静态评审、只读调研、文献深搜 |
| `A2` | 临时 `verify-<slug>` worktree、执行工具白名单 | 需要跑测试或临时复现的评审；结束后由主会话丢弃 worktree |
| `B1` | 原地执行，默认 `--max-turns 45` | 工作区干净且串行执行的修改任务 |
| `B2` | 隔离 `-w <slug>` worktree，默认 `--max-turns 50` | 并行、跨包或高风险修改 |
| `ResumeA1` / `ResumeB` | 恢复已有 `SessionId` | `MAX_TURNS_REACHED` 或 `NEEDS_CAPABILITY` 后的续跑 |

读写与并发边界：

- **写者**：仅在产物目录写入 prompt、`.jsonl`、`.debug.log`、`.status.json`、`.result.md`；`invoke-grok.ps1` 追加 `~/.grok/dispatch-history.jsonl`；`grok` 自身按模式创建 worktree。插件目录与 `~/.grok/config.toml` 在调度期间只读。
- **读者**：`watcher` 只读取状态文件与日志尾部；`verifier` 只读提取报告、diff 与测试结果；主会话读取最终结论。
- **并发**：每次派发使用唯一 `-Slug`；B2 在独立 worktree 中运行；B1 同一时间只允许一个任务修改目标文件；worktree 的合并与删除只由主会话执行，禁止 `verifier` 合并或执行 `grok worktree rm`。

## 数据与接口

### 模型占位符与角色职责

`references/models.md` 是角色到模型绑定的唯一事实源；`SKILL.md` 只引用以下占位符：

| 占位符 | 角色 | 默认约束 |
| --- | --- | --- |
| `<WORKHORSE>` | 主力编码、复现、长文档草稿 | `medium`（B1）/ `high`（B2、A1-A2） |
| `<SCI_EXPERIMENTER>` | 实验设计、数据分析、实验章节评审 | 常规 `high`；复杂实验设计才升档 |
| `<WEB_DEEP_SEARCHER>` | 开放网页深搜与新颖性检索 | 独立异步轨道，`--max-turns 35`–`45` |
| `<THEORY_REVIEWER>` | 数学证明、形式化规格与理论评审 | 严格 `--max-turns 25`–`30` |
| `<PRECISION_SURGEON>` | 缺陷扫雷、终端/浏览器工程、快速交叉分析 | `high` 默认，困难缺陷可升 `xhigh` |
| `<CN_WRITER_SCOUT>` | 中英文写作与大上下文日志/语料预扫 | `medium` |

本机子代理仅限 3 个硬门控角色：`watcher`（`Model: "flash_lite"`，429 时回退 `"flash"`）、`verifier`（`Model: "flash"`，只读、≤3 分钟、≤5 个文件或单条快速命令，禁止改业务代码/合并/删除 worktree）、`arbiter`（`Model: "inherit"`，仅在用户批准后调用）。`models.md` 使用 `[Permanent]` / `[Seasonal]` 生命周期标签描述配额与偏好，不写日期。

### 脚本接口

| 脚本 | 输入 | 输出与退出语义 |
| --- | --- | --- |
| `invoke-grok.ps1` | `-Mode`、`-Dir`、`-Slug`、`-Skill`/`-NoSkill`、`-ListSkills`、`-DryRun`、`-m`、`--reasoning-effort`、`--prompt-file`、`--max-turns`、`--tools`、兼容 `-JsonlPath` 直通 | 预检失败退出码 2（父目录存在时写入错误状态侧车）；成功透传 `grok` 真实退出码；`-DryRun` 只打印计划 |
| `grok-tee.ps1` | `-JsonlPath`、`-DebugPath` | 写 `.jsonl`、`.debug.log` 与 `.jsonl.status.json` |
| `check-grok-status.ps1` | `-Dir`、`-Names`、`-StallSeconds`（默认 180）、`-Json` | 输出 `Name`、`State`、`IdleSec`、`PermErr`、`NumTurns`、`SessionId`、`JsonlKB`、`DebugKB`、`LastError` |
| `extract-grok-result.ps1` | `-JsonlPath`、可选 `-OutPath` | 默认写 `<slug>.result.md`，带模型、会话、状态与耗时头部；输入不存在退出码 2 |

状态侧车（`.jsonl.status.json`）字段：`schema_version`（当前为 2）、`session_id`、`model`、`pid`、`wrapper_pid`、`exited`、`has_result`、`is_error`、`max_turns_reached`、`prompt_ack_timeout`、`permission_error`、`aborted_without_result`、`num_turns`、`wall_duration_ms`、`last_progress_at`、`last_error`。`last_error` 中的 Bearer token、敏感查询参数等会脱敏为 `***`。

`check-grok-status.ps1` 的状态枚举：`STARTING`、`RUNNING`、`DONE_OK`、`DONE_ERR`、`MAX_TURNS_REACHED`、`PROMPT_ACK_TIMEOUT`、`ABORTED_NO_RESULT`、`MISSING`、`STALLED`。其中 `DONE_OK` 才代表有结果且非错误；`MAX_TURNS_REACHED` / `PROMPT_ACK_TIMEOUT` 即使进程已退出也不能当作成功。

### 本机连通性核验接口

`uv run python scripts/check_models.py [-m <slug>] [--json] [--skip-official] [-t <timeout>]` 读取 `~/.grok/config.toml` 解析官方与自定义模型，逐项调用 `grok -m <slug> -p "Respond with only the single word: PONG"` 验证端到端连通与反序列化；有任一模型失败时退出码为 1，未知 slug 退出码为 1 并列出可用模型。脚本不修改配置、不打印密钥。

## 异常与兼容

| 失效情形 | 实际表现 | 处理与恢复 |
| --- | --- | --- |
| PowerShell 版本低于 7.6 或缺少 `pwsh` | 脚本头部 `#Requires -Version 7.6` 直接失败 | 升级 PowerShell；测试在无 `pwsh` 时自动跳过而非假绿 |
| 调用未声明 `-Skill` / `-NoSkill` | `invoke-grok.ps1` 快速失败并退出 2；父目录存在时写错误状态 | 重新调用并显式声明技能策略 |
| 传入了被禁止的参数（无头 `--permission-mode plan`、`--add-dir`、无 `--always-approve` 的交互模式） | 前置检查拒绝 | 改用 `--cwd`、A1/A2/B1/B2 预设；交互式需求回到人工会话 |
| `MAX_TURNS_REACHED`、`PROMPT_ACK_TIMEOUT`、`STALLED`（`IdleSec >= 180`）、`ABORTED_NO_RESULT`、`MISSING` | 状态侧车或调试日志判为异常；无有效 result | 优先用 `-r <SessionId>` 配合 `ResumeA1`/`ResumeB` 续跑；不足则切分任务重派；同一问题连续失败 2 次进入升级链：更换模型交叉诊断 → 用户批准 `arbiter` → L3 人工升级 |
| 进程被杀或 PID 已不存在但状态未更新 | `check-grok-status.ps1` 通过 PID 存活校验判为 `ABORTED_NO_RESULT` | 清理残留 worktree 后重新派发，或从已有产物续跑 |
| 模型配额 429 或临时不可用 | `watcher` 回退 `flash`；`check_models.py` / `grok models` 报告失败 | 切换 `models.md` 中备选模型或等待配额恢复；不得在 `SKILL.md` 临时写入模型 ID |
| 日志或错误消息包含敏感信息 | 侧车 `last_error` 脱敏为 `***` | 分享日志前仍需人工复核；插件与仓库禁止保存凭据 |
| `models.md` 缺少占位符或模型 ID 不可用 | 依赖解析失败 | 立即停止派发并报告 `NEEDS_CAPABILITY` 或更新 `models.md`，不得编造模型 ID |

物理极限：外部模型单次运行可能持续 8–12 分钟以上（深推理或网页深搜更长）；本设计不承诺外部模型一定完成、返回正确结果或及时响应取消。任务正确性以状态侧车的 `DONE_OK` 加上 `verifier` 实测为准；长任务必须由 `watcher` 监控，不得只凭退出码 0 判定成功。

兼容性：`invoke-grok.ps1` 保留 `-JsonlPath` 直通调用方式；历史 [0001-governance-model-channels.md](./0001-governance-model-channels.md) 仅作历史参考，模型角色绑定以 `references/models.md` 与宿主配置为准。本设计不修改宿主全局配置，也不改变其他插件的目录契约。

## 备选与取舍

| 备选方案 | 否决原因（对应目标与边界） |
| --- | --- |
| 在各插件内创建 `agents/` 子代理 | 违反 R09/R21；会把编排策略分散到多个插件并增加宿主兼容面，外部 `/subagent-dispatch` 已可集中调度 |
| 在 `SKILL.md` 中直接硬编码模型 ID 与档位 | 每次模型轮换都要改技能正文并重新评审；占位符加 `references/models.md` 单点维护即可完成切换，也便于按 `[Seasonal]` 轮换 |
| 脚本直接调用各供应商 REST API | 需要自行处理鉴权、流式解析、重试与密钥托管；`grok` CLI 已统一配置与 stream-json，包装脚本只负责护栏与观测 |
| 常驻监控服务或定时轮询进程 | 增加部署、状态清理与崩溃恢复成本；当前用主会话后台任务加 `watcher` 一次性定时器已满足监控需求 |
| 全部任务由单一模型完成 | 非平凡设计与评审需要异构交叉分析以降低盲点；但对简单例行任务允许只派 `<WORKHORSE>` 控制成本 |

**重新评估与退出条件**：当出现以下任一情况时，应重新评估本设计或改用宿主原生替代品——`grok` CLI 移除无头/stream-json 或 PowerShell 7.6+ 基线不可用；宿主原生子代理提供等价的安全门控、观测与结果提取能力；`references/models.md` 的角色集合与现有工作流明显失配；或维护四个 PowerShell 脚本与测试的成本持续高于外部调度收益。推翻本设计须新建 design 文档并将本文标记 `superseded`。

## 验证

```powershell
# 插件目录与契约
uv run python scripts/validate.py plugins
uv run python scripts/skills-sync --check

# 插件脚本故障注入与回归（无 pwsh 时自动 skip）
uv run python -m pytest plugins/subagent-dispatch/tests/test_subagent_dispatch_scripts.py

# 包装脚本干跑（不真正调用模型）
pwsh -NoProfile -File plugins/subagent-dispatch/skills/subagent-dispatch/scripts/invoke-grok.ps1 `
  -Mode A1 -Dir <SCRATCH_DIR> -Slug dry-test -NoSkill -m <model> --prompt-file <prompt.md> -DryRun

# 本机模型连通性探测（仅对已登记 slug）
uv run python scripts/check_models.py -m <model-slug>
```

关键边界用例与预期：

- `invoke-grok` 缺少 `-Skill`/`-NoSkill`：退出码 2，父目录存在时状态侧车标记错误。
- `-DryRun`：退出码 0，输出包含 `[invoke-grok] DRY-RUN`。
- `MAX_TURNS_REACHED`、`PROMPT_ACK_TIMEOUT`、死 PID 与 `STARTING`：`check-grok-status.ps1 -Json` 返回对应状态（由 `test_subagent_dispatch_scripts.py` 覆盖）。
- `last_error` 注入 Bearer token 与敏感查询参数后：输出中不含原值且出现 `***`。
- `check_models.py -m <未登记 slug>`：退出码 1 并列出可用模型；任一模型探测失败时整体退出码 1。
- 人工边界检查：插件内不存在 `agents/` 或 `agents/*.md`；`SKILL.md` 只含角色占位符，不硬编码模型 ID；`references/models.md` 与日志中无凭据。

## 待确认

- 无（已于 2026-12-15 定稿冻结）。
