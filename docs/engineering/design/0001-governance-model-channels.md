# 模型登记

> 状态：superseded · 日期：2026-10-04 · Scope：governance
> 被取代：[0004-governance-external-orchestration.md](./0004-governance-external-orchestration.md)（2026-12-15 定稿）

## 目标与边界

Grok 实际读取 `~/.grok/config.toml`。本文件只记已核实的渠道、协议、窗口、输出上限、思考档位和套餐到期。不记密钥。

改配置里上述字段时，同步改对应行。到期只写 `YYYY-MM-DD`，未知写 `—`。已打开的会话要新开进程才吃到新配置。

当前默认模型 `deepseek-flash`（2026-10-20 由 `deepseek-v4.1-flash` 改名，上游候选与协议不变），`default_reasoning_effort = max`（该模型菜单含 `max`）。Chat Completions 只有显式选档才发送 `reasoning_effort`（2026-09 测量，本次未重测）。

核实日期：2026-10-04。全机配置模型（gemini-3.8-flash、deepseek-v4.1-flash、Atria-Dawn-Preview、step-5-preview、glm-5.3、glm-5.3-flash、grok-4.7）已全量完成端到端无头连通性验证（返回 PONG 且无序列化报错）。Gemini 档位结论仍是 2026-09-30 的测量。DeepSeek 改回 Chat Completions。Step 改回本地 shim 的 Chat Completions。Gemini、Atria、GLM 仍是 Responses。套餐到期日沿用原登记。

2026-10-13 复核：deepseek-v4.1-flash 经 8320 网关实测 PASS；grok-4.7 的 8320 覆盖段已删除（中转 2026-10-12 到期停服，实测 TIMEOUT），slug 回落官方 SpaceXAI 渠道；commandcode 分析档 2026-11-07 起改用 `z-ai/glm-5.3-flash`（`meta/muse-spark-1.3` 区域 403）。多 Agent 路由见文末「Agent 渠道」节。

2026-10-20 复核：`deepseek-flash`（原 `deepseek-v4.1-flash` 改名）与 `Atria-Dawn`（正式版 512K，端砚 P0 / 国际站 P1，`Atria-Dawn-Preview` 已从网关删除）经 8320 网关在册可用；Atria 并发能力实测见档位节 Atria 条。

## 工作方式

### grok-官方模型

协议 `responses`，渠道 SpaceXAI（`grok login`）。`grok-4.7-build-fast` 为同代快速档，价格更高。


| 模型                  | 上下文    | 最大输出 | 思考档位                        | 套餐  | 到期  |
| ------------------- | ------: | ----: | --------------------------- | --- | --- |
| grok-4.7            | 500000 | —    | low / medium / high / xhigh | —   | —   |
| grok-4.7-build-fast | 500000 | —    | low / medium / high / xhigh | —   | —   |
| grok-4.6            | 500000 | —    | low / medium / high / xhigh | —   | —   |
| grok-4.5            | 500000 | —    | low / medium / high         | —   | —   |


### 自定义模型


| 模型                  | 渠道                                                  | 协议                | 上下文     | 最大输出   | 思考档位                | 套餐              | 到期         |
| ------------------- | --------------------------------------------------- | ----------------- | -------: | ------: | ------------------- | --------------- | ---------- |
| grok-4.7            | `127.0.0.1:8320/v1` · `xlf_free` (中转)             | responses         | 500000  | 65536   | low / medium / high / xhigh | 限时免费   | 2026-10-12（已停） |
| gemini-3.8-flash    | `ai.x-lf.com/v1` · `GEMINI_API_KEY`                 | responses         | 1000000 | 65536  | low / medium / high | —               | —          |
| deepseek-flash      | `127.0.0.1:8320/v1` · `local-gateway`（AgentRouter 主用，CommandCode 兜底） | chat_completions | 1000000 | 393216 | low / high / max    | GOAT Provider（长期有效，自动续订） | — |
| Atria-Dawn          | `127.0.0.1:8320/v1` · `local-gateway`（端砚 P0 主用，国际站 P1 兜底） | chat_completions  | 524288  | 32768  | low / medium / high | 端砚 TokenPlan（墨点制） | —          |
| step-5-preview      | `127.0.0.1:8321/v1` · `STEPFUN_API_KEY`             | chat_completions  | 1000000 | 65536  | low / medium / high | Plus Plan       | 2026-11-19 |
| glm-5.3             | `open.bigmodel.cn/api/v1` · `ZHIPU_API_KEY`         | responses（网关上游协议） | 1048576 | 131072 | low / high / max    | Coding Plan（团队） | 2026-12-20 |
| glm-5.3-flash       | 同上                                                  | responses         | 1048576 | 131072 | low / high / max    | Coding Plan（团队） | 2026-12-20 |


上游模型名与目录名不同的只有 DeepSeek：AgentRouter 用 `deepseek-v4-flash`，commandcode 兜底用 `deepseek/deepseek-v4.1-flash-fast`。GLM 的 `reasoning_summary` 为 `none`。Gemini、GLM 用 Responses 默认的 `concise`，网关接受。DeepSeek、Step 与 Atria 走 Chat Completions。

grok-4.7 中转行已停用：`xlf_free` 2026-10-12 到期，实测 TIMEOUT；config.toml 覆盖段已于 2026-10-13 删除，slug 回落官方 SpaceXAI 渠道。GOAT Provider 长期有效（自动续订）；其额度池与 commandcode 会话共享（滚动窗 $14/5h、$35/周），commandcode 内的 DeepSeek 省用，执行任务走 8320 网关的 AgentRouter 主路。

muse-spark-1.3 已退役：`meta/muse-spark-1.3` 2026-11-07 实测区域 403（commandcode 分析档同日改 `z-ai/glm-5.3-flash`）；grok config.toml 定义块已于 2026-11-10 删除，Grok 内不再可选。GPT 系（`gpt-6.1-sol`、`gpt-6-luna`）的 config.toml 定义块同日删除，见上面 codex 渠道节。

### codex 渠道（已下线，2026-11-10）

GPT 系模型 `gpt-6.1-sol`、`gpt-6-sol`、`gpt-6-luna`、`gpt-5.6-sol`（`gpt-6-astra` 的外部专家定位此前已于 2026-10-20 移除）经用户指令于 2026-11-10 全部下线，本渠道不再派发，技能与配置草案不得再引用；grok config.toml 定义块（`gpt-6.1-sol`、`gpt-6-luna`）同日删除。CLI 本体（`codex exec`，codex-cli 0.162.1，ChatGPT 订阅 OAuth，Responses 协议，不经 8320 网关，agent-balances 的额度对账仍走该账号）与订阅保留；模型恢复由用户另行通知。历史核实：2026-10-10 两档经 codex exec 实测跑通；网络经 mihomo→Taishan 出口时 OpenAI 方向间歇超时（2026-10-10 实测失败率 30–90%）。

## 数据与接口

### 派发类别

编程任务只分五类。`programming/SKILL.md` 按类别派发，不写代号；具体档位见下面「Agent 模型定义」与「Agent 渠道」各节。类别到具体模型的完整清单待统一模型清单软链接入后在本节填列（软链由用户提供）；接入前按「Agent 模型定义」的当前默认派发。

| 类别 | 何时用 | 派法 |
|---|---|---|
| 架构设计 | 模块边界、接口取舍、方案终审 | 主会话自己做，不派子代理。不用快档或 commandcode 分析档做终审 |
| 分析推理 | 交叉分析、缺陷与边界、根因、读代码下结论 | 该类模型各出一份分析，主会话综合。两轮不收敛才用非日常加难档（commandcode 在册的 `kimi-k3`、`claude-sonnet-5-5`） |
| 主力执行 | 按已定方案改代码、机械重构、长上下文施工 | 走该类默认档；重型施工走 orca-orchestration 的 tianshu 路径；Step 系只走 step CLI |
| 验收测试 | 失败测试、回归、对拍、重复跑 | 用该类快档重复跑；假绿判定走 test-guardian，不靠换模型 |
| 科学研究 | 实验设计、公式推导、数据结论 | 用该类默认档；论文文本的 AI 腔走 paper-metrics |

- 备选（不是第六类）：`gemini-3.8-flash` 保留为执行、前端、验收的备选档；非 8320 渠道（x-lf 直连，1M ctx），用户点名或日常档不可用时才派，派发前 `check_models.py -m gemini-3.8-flash` 探活。
- OCR 三件套（`qwen-vl-ocr`、`deepseek-ocr`、`qwen3-vl-plus`）归 vision-workflow，不进五类。
- 未列入「派发类别」「Agent 模型定义」或在册说明的在线模型一律不派（含新上线未登记模型）。

### Agent 模型定义

派发 Agent 时的模型纪律（2026-11-10 与用户对齐；grok 的当前默认值待统一模型清单软链接入后随清单更新）：

| 派发 Agent | 模型定义 | 纪律 |
|---|---|---|
| grok（Orca worker / spawn_subagent） | 派发时必须显式指定模型；当前取 `deepseek-flash`（8320 主力执行默认，同为 grok CLI config 默认） | **禁止省略 `--model` 回落官方 grok 档**；grok 系档不做批量执行 |
| command-code（`worker-start` / 裸 CLI） | 自身 `~/.commandcode/config.json` 的 `model` = `z-ai/glm-5.3-flash`（2026-11-07 起，effort max） | `worker-start` 不传 `--model`（会报 agent_model_unsupported）；改模型只改 config |
| tianshu | 全局绑定 8320，默认 `deepseek-flash` | 改模型改 tianshu 自身配置；`dispatch_tianshu.py` 不带模型参数 |
| step | 仅 `step-5-preview`，走 step CLI | Grok 内不派该 slug |

连通性：Grok 登记模型用 `cd ~/projects/dc-skills && uv run python scripts/check_models.py -m <表内 slug>`（不带 `-m` 会探遍 `~/.grok/config.toml` 在册模型，仅全量复核时跑）。commandcode 派发前先看 config 的 `model` 是否仍等于本表，不一致先改配置。退役 slug 不测。step 用 `step --list-models`。

## 异常与兼容

### Agent 渠道（多 Agent 路由，2026-10-13 起）

编程派发只按上面「派发类别」与「Agent 模型定义」选模型。`programming/SKILL.md` 只引用类别与 Agent 名，不写模型代号。下面各小节仍是渠道事实（协议、窗口、CLI 用法）。备位模型（登记在册、暂不进角色表）：`glm-5.3-flash`（glm 低成本快档）。

### commandcode（v1.88.5；CLI `commandcode`/`command-code`，Orca agent id `command-code`）

- 双重身份：Provider API（承载 8320 网关 deepseek 兜底路）+ 独立 Agent CLI（分析档）。
- 分析档模型：`z-ai/glm-5.3-flash`（2026-11-07 起默认；`~/.commandcode/config.json` 的 `model` 字段，effort `max`）。`meta/muse-spark-1.3` 在 2026-11-07 实测区域 403，仅保留历史记录；`kimi-k3`（bug 深挖，难题启用）、`claude-sonnet-5-5`（设计仲裁，难题启用；ID 无点号）在册。
- 计费：GOAT 订阅长期有效（自动续订）；额度池与 Provider API 共享（$14/5h、$35/周滚动窗）。会话默认 `deepseek-v4-flash` 省用，执行任务回 Grok 的 8320 网关。
- 派发：`commandcode -m z-ai/glm-5.3-flash "<任务>"`；Orca `worktree create --name <t> --no-parent --agent command-code --setup skip --json`。`~/.local/bin/cmd` 已移除（避免遮蔽 Windows `cmd.exe`），Windows cmd 用 `cmd.exe`。切换模型键序（2026-10-13 实测）：发 `/model <id>` + Enter 打开选择器，再发裸 Enter 确认选中，然后发任务正文；一次注入多行会卡在选择器待确认。更省事的做法是预先设好用户级默认（`~/.commandcode/config.json` 的 `model` 字段，当前已设 `z-ai/glm-5.3-flash`）。产物按 输出规范.md 落 skills-output 产物树。

### step CLI（`~/.stepcode/bin/step`，Orca 目录外，两步式派发）

- Step Plan（Plus）到期 2026-11-19。仅使用 `step-5-preview`（1M ctx）；`step-3.7-flash`、`step-3.5-flash`、`step-router-v1` 在册不启用。
- 权限：v0.1.4 三档 `ask / approve-for-me / full-access`。全机已持久化 Full Access（`~/.stepcode/config.toml`：`permissionPreset = "full-access"` + `fullAccessAcknowledged = true`，另 `approvalMode = "auto"`、`nonInteractiveApproval = "allow"` 使无头 `-p` 同样放行）——裸 `step` 启动即 Full Access，无需环境变量。会话内 Shift+Tab 循环或 `/permissions` 选择；首次进 full-access 有确认对话框（本会话 / 记住选择）。
- 派发：无头 `step -p "<任务>"`；Orca 两步式（`terminal create --command "step"` → `wait tui-idle` → `send`），任务默认含「完成后写产物文件」契约；`/exit` 是客户端命令、agent 无法代发（2026-10-13 实测确认），由派发方确认产物后发送关闭；监督场景加 `orca orchestration check` 上报 worker_done。
- Grok 内 `step-5-preview` slug 停止派发；8321 shim 保留为基础设施，仅交互式会话应急。

### tianshu CLI（天枢，CLI `tianshu`/`rivet`，Orca 终端派发执行 Worker，2026-11-03 接入）

- 身份：独立终端 Coding Agent 运行时（原代号 Rivet，Node 24.22.2+），专职负责深水区代码重构、单测修复与真实工程交付（内置 CVM 双环监督、Sensorium 状态度量、`deliver_task` 真实单测证据门禁与 AST 重构）。
- 模型接入：全局绑定本机统一模型网关 `http://127.0.0.1:8320/v1`，默认模型 `deepseek-flash`（GOAT / AgentRouter），可选 `gemini-3.8-flash`、`glm-5.3`（GPT 系已下线，2026-11-10）。长会话前缀缓存命中率稳定在 95%–99%。
- 权限与安全：全机已持久化 `dangerously-skip-permissions`（YOLO / 全免审批，放行复杂脚本与跨目录读取），底层配置 `permissions.bash.denylist`（物理阻断 `rm -rf /`、`git push --force`、`mkfs`、`dd if=` 等毁灭性操作），兼顾极致流畅与物理安全底线。
- 派发方式：Orca 终端挂载（非 catalog 终端通道，2026-11-03 实测跑通）：
  1. 创建工位：`orca-ide terminal create --worktree active --title "Tianshu-Worker" --command "tianshu" --json`。
  2. 任务派发：`orca-ide terminal send --terminal <handle> --text "<明确的任务要求与验收单测>" --enter --json`。
  3. 全自动闭环：常规扫描、构建与复杂测试脚本自动放行执行，无需人肉点批准。
  4. 监控与验收：`orca-ide terminal read --terminal <handle> --screen --json` 读屏，收尾后直接审查工作区 `git diff`，亦可用 `orca-ide terminal switch --terminal <handle>` 切桌面视口。
- 会话接续：意外关闭终端可随时通过 `tianshu -c` 或指定 ID `tianshu -r <id>` 无缝恢复。
- 无头单次运行：`tianshu --goal "<目标>" --budget 30` 或 `tianshu -p "<提示>"`。


## 备选与取舍

### 档位

- Gemini（Responses，2026-09-30）：菜单只放 `low` / `medium` / `high`。上游有效档位就是这三档。`none` 返回 200、推理 token 为 0，未进菜单。`minimal` 与 `xhigh` 返回 500。`max` 被网关改写成 `xhigh` 后同样 500。`previous_response_id` 续写返回 200 但不保留上文；Grok 不发这个字段，把上一轮 output 放回 input，两轮回忆可用。选 Responses 是因为推理和 `function_call` 是独立项。Chat Completions 也能完成同样调用，响应里另有 Grok 不认识的 `thinking_signature`。DSH 里同名渠道 `xlf-responses` 仍是 `openai-completions`，本次只改了 Grok。请求走代理 `http://127.0.0.1:7890`：2026-10-01 直连 TLS 收不到字节，约 50 秒超时；经代理的握手约 50ms。客户端里几十秒的回合是模型和上下文时间。本次未改 Gemini 配置。
- DeepSeek（Chat Completions，2026-10-01）：菜单 `low` / `high` / `max`。`base_url` 为 `https://api.commandcode.ai/provider/v1`，`api_backend = chat_completions`，上游模型 ID 保持 `deepseek/deepseek-v4.1-flash`。Command Code 官方 Provider 文档把开放模型放在 `POST /provider/v1/chat/completions`（示例为 `deepseek/deepseek-v4-flash`）；Claude 只用 `POST /provider/v1/messages`。Grok 1.0.44 读不了该网关的 Responses 流：会出现不认识的 `response.reasoning.delta`，同一次响应里 `annotations` 或 `text` 也会缺字段。`deepseek/deepseek-v4-flash-fast` 与 `Qwen/Qwen3.8-Flash` 打 `/responses` 会 400，网关要求改走 `/chat/completions`。流量走 `http://127.0.0.1:7890`。`api.commandcode.ai` 放进 `no_proxy` 后会改走 TUN 直连并超时。代理上的 TLS 仍可能一次 EOF，重试可以通。改成 Chat Completions 后，两次无头 `grok -p`（只要单词 pong，effort low）都返回了 pong，墙钟 17.8s 与 8.6s，没有序列化错误。同句下 `max` 推理 token 高于 `low` / `high`、`xhigh` 与 `high` 同级，是改协议前在 Responses 上测的，Chat Completions 本次未重测档位差。
- GLM 套餐 Key 只走 Responses，直连 `open.bigmodel.cn`。`low` / `high` / `max` 可用；`xhigh` 在套餐侧折成 `max`。
- Step（Chat Completions，2026-10-01）：`base_url` 为 `http://127.0.0.1:8321/v1`，`api_backend = chat_completions`，模型 ID `step-5-preview`。shim 在 `~/.local/share/stepfun-shim/server.py`，由 `~/.bashrc` 在 8321 空闲时拉起，转发到 `https://api.stepfun.com/step_plan`（Step Plan 的 Chat Completions / Messages）。公网 `https://api.stepfun.com/v1/responses` 的流含 `response.reasoning_part.added` 与 `response.reasoning_part.done`，Grok 1.0.44 不认识，整条流失败。直连 Messages 发出 thinking 的 `content_block_start` 时没有 `signature`，客户端报 missing field `signature`。shim 会补上空的 `signature`，并去掉空的 tool_call `id` / `type` / `name` 以及 `thinking=adaptive`；同一条会触发思考的提示经 shim 可以返回。保存的条目停在 Chat Completions。流式工具增量里的空 `id` 仍由 shim 清掉。
- Atria（Chat Completions，2026-10-04）：官方 `https://api.atria-asi.ai/v1`，`api_backend = chat_completions`。此前配置为 Responses 协议时，在执行复杂推理任务的上游流中会下发 `response.reasoning_part.added` 与 `response.reasoning_part.done` 事件，Grok 客户端 Responses 解析器（1.0.44）不包含该 variant，导致抛出 `serialization error: unknown variant response.reasoning_part.added` 崩溃。改走官方原生支持的 `POST /v1/chat/completions` 后，流式下发标准的 `chat.completion.chunk`（`delta` 中携带 `reasoning_content`），Grok 端到端推理与工具流完全正常，彻底消除序列化崩溃。
- Atria（并发与限额，2026-10-20 实测，正式版 `Atria-Dawn` 经 8320 网关）：并行工具调用原生支持，单回复可返回多个 tool_calls（实测 4/4），`parallel_tool_calls` 参数带不带行为一致。多流并发近线性伸缩：4 路并发单流速度零衰减；8 路全部 200，首字从 ~2s 升至 ~9.7s（预填充排队），单流解码不衰减，甜点 ≤5–6 并发/渠道。解码 ~20–30 tps 偏慢，效率手段是砍轮数（并行工具调用）与按模块并行 lane。限额为端砚账户级：RPM≈50 / TPM 2M，所有 API Key 共享、三协议合并计；拥塞时段有集群级 RPM 429，网关 ~20s 冷却自愈并回落 official。
- 菜单以外的档位，CLI 直接拒绝。

## 验证

- 每次改配置或模型登记后，按「Agent 模型定义」节的连通性命令逐项复核并更新核实日期；退役 slug 不再探测。

## 待确认

- 派发类别到具体模型的完整清单待统一模型清单软链接入后补列；`codex` 渠道模型恢复等待用户另行通知。
