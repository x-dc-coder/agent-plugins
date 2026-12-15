# 上下文预算与技能农场优化方案

> 状态：superseded · 日期：2026-10-14 · Scope：skill
> 被取代：[0005-plugin-context-budget.md](./0005-plugin-context-budget.md)（2026-12-15 定稿）
>
> 逻辑 ID：`docs.specs.context-budget`（manifest 登记，重命名不影响血缘）
> 建立 2026-10-14 · 事实基线日 2026-10-14
> 结论产生方式：glm-5.3 / muse-spark-1.3 / grok-4.7 三路独立交叉分析 + GPT-6-astra（codex exec）终审仲裁。
> 本文件所有带数字的"实测"均来自 2026-10-14 工具输出（`grok inspect --json`、会话系统提示、`usage.json`、`assets-doctor`、源码阅读），可按 §9 命令复现。
> 审查入口：§8 列出全部待决策问题；其余章节为现状事实与既定方向。

---

## 目标与边界

### 1. 背景与问题定义

用户观察：启动一个 Grok 新会话的固定上下文开销约 15k tokens，认为偏多。由此引出四个问题：

| # | 问题 | 本文件回答 |
|---|---|---|
| Q1 | 15k 由什么构成？是否过多？ | §3：大头是 MCP 工具 schema，不是 SKILL |
| Q2 | 2026-09-24 的族群化是否失效（manual 成员仍被注入）？ | §3.2：**未失效**，23 条 manual 均不在会话技能清单 |
| Q3 | 元数据与关系校验能否降低 SKILL 上下文占用？ | §7：不能降启动 token；价值在创作期治理 |
| Q4 | 不属任何族群的独立技能能否标记为"全 Agent 可见但不进启动清单"？ | §4/§6-P2：当前是**写入路径缺口**，方案为 `manual_standalone` 机制 |

**管理口径澄清**（2026-10-14 与用户对齐）：本农场管理的资产不只是 SKILL——`registry.yaml` 登记了模型渠道、MCP server、外部 CLI、App 自管根、本地服务共七类（§3.6）。上下文优化是其中的一个维度，不是全部；治理面（版本漂移、计数基线、死链）由既有 `assets-doctor` 循环覆盖。

**约束**（用户定调）：
- 农场不挑 Agent：所有 Agent 平等接入（软链农场语义保持）。
- 优化目标对象是"进系统提示的量"，不是"技能总数"。

---

## 工作方式

### 2. 运行机制：启动上下文如何被拼装（以 Grok CLI 为例）

### 2.1 技能发现与注入

**发现路径与优先级**（`~/.grok/docs/user-guide/08-skills.md` L19-31，实测验证）：

| 位置 | 作用域 | 优先级 |
|---|---|---|
| `./.grok/skills/`（CWD） | Local | 最高 |
| `<repo_root>/.grok/skills/` | Repo | 中 |
| `~/.grok/skills/`（**软链农场挂载点**） | User | 低 |
| `~/.grok/bundled/skills/` | App 自带 | 被同名的 local/repo/user 覆盖 |

另有兼容扫描：每层级同时扫 `.agents/skills/`、`.claude/skills/`、`.cursor/skills/`，并沿 CWD→repo root 逐级上溯。同名去重，高优先级覆盖低优先级。

**信任门禁**：不受信任目录里的项目级技能在启动发现时被**跳过**（08-skills.md L3；实测 `/tmp/skillprobe` 建的探针技能因 `Project trusted: no` 未被发现）。信任清单在 `~/.grok/trusted_folders.toml`（现 4 个目录，含本仓库）。

**注入的是什么**：启动清单只含 `name + description`（description 驱动自动触发）。SKILL.md **正文不进启动清单**——命中后按需 Read（单次读取上限 25k tokens）。这是 Q3 论证的前提。

**控制注入的三个开关**：
- frontmatter `disable-model-invocation: true`：模型不能自动触发，仅 `/name` 显式调用（挡的是"自动触发"，不挡"可见性"）。
- `metadata.load-mode: manual/auto`：农场自描述标记，**客户端不消费**（纯声明、零 token）；与 dmi 双写并由校验链保证一致。
- `~/.grok/config.toml [skills]` 三键：`ignore`（按路径前缀彻底隐藏）、`disabled`（列出但排除出系统提示与调用）、`paths`（追加扫描目录，来源标 `config`）。
- 注意：技能发现**不读 .gitignore**；想隐藏技能只能用 `[skills] ignore`。

### 2.2 MCP 工具注入（本机版行为）

MCP server 的来源五类（本机全部出现）：

| 来源 | 实例 | 可静态治理 |
|---|---|---|
| `~/.grok/config.toml [mcp_servers]` | zai-web-search、zai-vision（enabled=false）、thesis-exp | ✅ |
| `~/.claude.json` 兼容读取 | codegraph、keenable、vision | ✅ |
| Claude 插件 | context7 | ✅（插件开关） |
| 项目 `.mcp.json` | （当前无） | ✅ |
| **会话注入（无本地配置源）** | **github(98 工具)、tasks(10 工具)** | ❌ `registry.yaml` L134 已登记为 `session_injected_mcp`，doctor 只做"出现即提示" |

工具 schema 注入系统提示。当前版本无延迟加载/分页证据（是否截断待 P0 实测，见 §8-Q1）。

### 2.3 其它注入面

- 项目指令：`AGENTS.md`（agent-plugins，信任目录内自动加载；`CLAUDE.md` 为兼容软链）。
- 全局指令：`~/.claude/CLAUDE.md`（1,752B ≈ 438 tokens，vendor=claude 兼容启用）。
- memory 索引：`MEMORY.md`（891B）。
- SessionStart hooks：Orca 条件钩子（`grok-hook.sh`，输出型，注入量取决于告警内容）。

### 2.4 农场在注入链中的角色

软链农场只决定"**哪些技能目录出现在 user 层**"（`agent-map.yaml` → `skills-sync` 物化）。注入量由三层杠杆决定：
1. **挂不挂**：base/on_demand/extra/preset 清单（可见性）。
2. **描述多长**：入口 description 的字符量（唯一进启动清单的 SKILL 内容）。
3. **auto 还是 manual**：族群标记三件套（`metadata.load-mode` + `disable-model-invocation` + Codex `agents/openai.yaml`）。

---

## 数据与接口

### 3. 现状实测（2026-10-14）

### 3.1 注入量构成

| 构成项 | 实测 | 估算 tokens | 备注 |
|---|---|---|---|
| MCP 工具 schema | 会话启动时 127 个（github 98 + vision 15 + tasks 10 + keenable 2 + codegraph 1 + zai-web-search 1）；context7 后接入 +2；thesis-exp 间歇接入 +22 | **主导项** | github 类大 schema 工具 250-500t/个 vs 简单工具 80-150t；是否全量注入待实测 |
| 农场技能（12 入口 description） | 4,561 字符 | ≈1.1k-1.8k | 中文为主，系数取 2.5-4 |
| bundled 技能（16 个在注入） | ≈5,300 字符（22 个共 7,416，已禁 3 个） | ≈1.3k-2.1k | 已禁 create-skill/docx/pptx |
| 指令文件 | CLAUDE.md 438t + AGENT.md + MEMORY.md | <2k | |
| 系统提示固定部分（工具定义、规则等） | 未测 | 待 P0 | 15k 的确切拆分需一次真实测量 |

**结论**：15k 的构成以 MCP 为主；SKILL 侧（农场+bundled）合计约 2.4k-3.9k tokens。真实记账旁证：本会长会话 `usage.json` 显示 inputTokens 35.5M 中 cachedReadTokens 32.2M（91%），说明固定前缀被缓存命中——压缩固定前缀的收益同时体现在缓存维护成本上。

### 3.2 技能侧明细（族群化生效证据）

- 仓库技能：34 个（`agent-map.yaml` base 全量 = 12 entry + 22 member；`on_demand` 为空）。**12 个入口 description 合计 4,561 字符**。
- 会话技能清单实测：**12 个入口全部在场；22 个 manual 成员全部不在场**（对照 `grok inspect` 的 56 计数：34 farm + 22 bundled——inspect 是"列出"口径，≠ 启动注入）。
- 12 入口 description 字符数：orca-cli 758 / lark-cli 547 / diagram 469 / unified-search 431 / programming 430 / thesis-writing 363 / design-ui 377 / dc-skill-creator 333 / dsh-plugin-troubleshooting 273 / wsl-windows-bridge 240 / officecli 222 / db-skill 118。

### 3.3 MCP 侧明细

| Server | 工具数 | 来源 | registry 断言 |
|---|---|---|---|
| github | 98 | 会话注入 | session_injected_mcp（不可静态治理） |
| tasks | 10 | 会话注入 | 同上 |
| vision | 15 | ~/.claude.json | registered |
| thesis-exp | 22 | config.toml | （见 services 侧）间歇连接 |
| context7 | 2 | 插件 | registered |
| keenable | 2 | ~/.claude.json | registered + http_reachable |
| codegraph | 1 | ~/.claude.json | registered + index_fresh |
| zai-web-search | 1 | config.toml | registered + enabled + http |
| zai-vision | — | config.toml | enabled=false 已登记关闭 |

### 3.4 全资产治理现状（补充口径）

`registry.yaml`（286 行）七类登记：models（7 渠道）、mcp（7 server）、session_injected_mcp（2）、cli（17：uv/gh/lark-cli/keenable/mmdc/graph-easy/officecli/codegraph/mysql/node/xelatex/grok/codex/claude/dsh/orca-ide/zcode）、app_roots（5）、services（3：model-gateway 8320 / stepfun-shim 8321 / codegraph-daemon）。

`assets-doctor --offline --check` 今日结果：🚨0 / ⚠️5 / ✅22（4.9s）。真实漂移：`codex-plugins` skill_md 25≠基线 21（App 更新未同步 registry）；officecli/codex 版本漂移；claude-default `ANTHROPIC_AUTH_TOKEN` UNSET。

**CLI 工具的上下文成本为零**（shell 按需调用，不进系统提示）；其成本经由描述它们的技能 description 间接产生。故 15k 优化对象与 CLI 治理解耦。

---

## 异常与兼容

### 4. 机制缺口与既有漂移（源码定位，grok-4.7 复核）

| # | 位置 | 问题 |
|---|---|---|
| G1 | `scripts/family-apply.py` L117 | `load-mode` 由 role 硬推导（entry→auto / member→manual）；main（L201-203）只遍历 `families` → **不属族群的技能无法经官方路径标 manual** |
| G2 | `scripts/skills-sync` `check_families` L132-166 | 只正向扫 families 内名字，无反向扫描；manual ⇔ member 强绑定 |
| G3 | `dc-skill-creator/scripts/new_skill.py` L171-178 | 无 `--family` 时写 `role: standalone, load-mode: auto` 且不写 dmi，`family-apply` 永不回访 → standalone 恒为 auto |
| D1 | `agent-map.yaml` L151 + `docs/engineering/spec/0003-skill-management.md` L136 | 文档声称的 `members: {name: auto}` 映射覆写**未实现**（代码 `list(members)` 后一律 manual） |
| D2 | `scripts/plugin-catalog.py` L55-59 | 硬编码"11 族群/34 技能"，实为 12 族 |

注：R1（validate.py L145-155）只要求 manual ⟺ dmi 双写，不要求 family 归属——所以 G1-G3 是**写入路径缺口**而非运行时禁令（手改 SKILL.md 可过 `--check`，但没有清单位与生成器回访）。

---

## 备选与取舍

### 5. 方案总纲（GPT-6 仲裁 + 修正）

**总方针：先测量，再裁剪 MCP；族群架构保留；机制补全（P2）与 token 优化（P0/P1）分开推进。**

| 候选动作 | 裁决 | 理由（一句话） |
|---|---|---|
| A. MCP 排查与裁剪 | **采纳**（范围修正） | 最大潜在收益；但 github/tasks 已确认是会话注入（registry L134），若 Grok 不提供开关则该 108 工具进入"不可优化"清单，P0 上限受制 |
| B. bundled 扩大禁用 | **采纳，分批** | 16 个在注入；先禁确认无流程依赖的，按使用记录定名单，不预设"只留 3-5 个" |
| C. `manual_standalone` 机制 | **采纳** | 补机制债（即期 token≈0），顺带修复 D1/D2 两处漂移 |
| D. 元数据关系校验结合 | **拆分** | 创作期治理采纳；会话期按需检索层搁置（常驻 schema 开销 vs 命中率未证）；"manifest 替正文省启动 token"**否决**（正文本就不进启动清单） |
| E. 入口 description 瘦身 | **采纳** | 每条 <300 字符为目标，保留触发条件/边界/路由信息；不为达标损害辨识度 |

**风险红线**：不绕过唯一事实源直接改软链产物；manual 不得变成不可见或不可 `/name` 调用；每批改动留回滚点；`skills-sync --check`、`skillctl lint`、CI、5-Agent 验收任一失败即停。

---

## 验证

### 6. 分期执行计划

### P0 — 测量与 MCP 排查（先行，纯只读 + 可回滚配置）

| 步骤 | 动作 | 产出/验证 |
|---|---|---|
| P0.1 | 基线测量：新会话采集系统提示真实字节与 token（同模型、同目录、对照组），记录 MCP 工具注入是否有截断/延迟行为 | `scripts/context-probe`（建议新增，见 §8-Q8）：输出构成表；差值即后续每步的收益标尺 |
| P0.2 | 查 Grok 内置 github/tasks 是否可禁用：`~/.grok/docs/user-guide/07-mcp-servers.md`、dashboard 设置、`grok mcp doctor` | 可禁 → 裁掉（预期最大单项收益）；不可禁 → 登记"不可优化"，P0 收益上限下调，B/E 权重上调 |
| P0.3 | 可裁 server 的最小工具集裁剪：vision（15 工具，若只用 2-3 个）按 Grok 支持的方式白名单化；thesis-exp 稳定性（间歇 22 工具）评估是否常驻 | 逐批：改配置 → 重启会话 → 对照 P0.1 基线 → 常用工作流回归 |

回滚：全部为配置级改动，逐项恢复即可。

### P1 — bundled 禁用 + description 瘦身

| 步骤 | 动作 | 说明 |
|---|---|---|
| P1.1 | 按使用记录分批禁用 bundled：候选（按字符降序）review 719 / long-running-background-tasks 452 / threejs-frame-conventions 457 / build-with-ai 391 / implement 313 / learn 309 / pr-babysit 299 / execute-plan 291 / game-assets 263 / resume-* 690 / code-review 197 / design 128 / skill-design-principles 111 / statusline 37；pdf/imagine 等高频者保留 | 名单需用户确认（§8-Q2）；写入 `[skills] disabled`（列出但禁用，保留 /name 不可用性语义明确） |
| P1.2 | 12 入口 description 瘦身至 <300 字符/条 | 重写原则：触发短语 + 边界 + 路由指针；瘦身后跑触发回归（各入口原触发用例） |

验证：每批 `grok inspect` 对照 + 新会话技能清单抽查 + 触发用例回归。回滚：git 还原 SKILL.md / config.toml。

### P2 — 农场机制补全（token 收益≈0，还机制债）

**P2.1 `manual_standalone` 机制**（G1-G3 的修复）：

```yaml
# agent-map.yaml 新增段（与 families 正交；空列表时行为不变）
manual_standalone: []        # 语义：进全部农场（等同 base），但不进启动清单；
                             # 仅 /name 显式触发。禁止与 families 内名字重复。
```

- `family-apply.py`：族循环后处理该列表。新标记函数只写 `role: standalone`、`load-mode: manual`（不写 `family` 键），复用现有 dmi 写入（L163-166）与 `gen_openai_yaml`（L176-187）。与 families 交集则报错退出。
- `skills-sync` `check_families`：追加双向断言——名单内必须 standalone+manual+dmi+openai.yaml；`role: standalone` 且 manual 者必须在名单内且不得出现在 families。族内 22 条断言不动。
- `validate.py`：R1 后新增 E 规则——`role==standalone && manual ⇒ 名单登记 + 挂载一致性`。
- `new_skill.py`：新增 `--load {auto,manual}`；无 family 且 manual 时写入名单并补 dmi。
- 兼容性：现有 34 技能标记零改动（不跑 `--apply` 则磁盘不变）。

**P2.2 漂移修复**：D1（要么实现 `members: {name: auto}` 映射并明确优先级，要么从两处文档删除该声明——建议后者，等真有需求再做）；D2（plugin-catalog 族群数改动态统计）。

**P2.3 registry 扩展（建议）**：`mcp:` 条目增加 `tool_count_baseline` 断言（如 github: 98, vision: 15），`assets-doctor` 发现计数漂移即提示——把"启动成本维度"纳入既有治理循环（§8-Q6）。

**P2.4 创作期关系治理（动作 D 采纳部分）**：为 12 入口→成员、SKILL→`references/` 补 relations[]（type/target/reason），校验入口路由表悬空关系；关系清单现无 relations 先例，本项即首个用例（§8-Q5）。

**P2.5 文档同步**（否则重蹈风险台账 #8）：`技能管理.md` §4.8 表与 L133"必须登记族群"、文首 L22 计数；`技能编写规则.md` B3a 补 standalone+manual 合法性；`agent-map.yaml` L36-40/L145-151 注释；`dc-skill-creator/SKILL.md` L59-64；本文件状态转正。

验证：`skills-sync --check`、`skillctl lint`、`dc-skill-creator validate`、`family-apply --dry-run` 幂等、CI、5-Agent 抽查（manual 不进清单且 `/name` 可用）。

---

### 7. 与元数据关系校验的结合边界（Q3 的完整论证）

1. **不能降启动 token**：关系清单是构建期/校验期元数据，默认不进上下文；且 SKILL.md 正文本就不进启动清单（仅 description 进）——"用关系清单替代正文省 token"优化的是不存在的开销（三方一致，GPT-6 否决）。
2. **创作期治理价值（采纳）**：relations 图与悬空、环、废弃依赖校验恰好覆盖农场最脆弱的面——入口路由表指向的成员被改名/移动时的静默失效；反向依赖索引可答"改这个 SKILL 会影响谁"。
3. **会话期检索层（搁置）**：按需检索层在原理上可行（启动清单只留极简索引，详情按需拉取），但新增 2-5 个常驻工具 schema（≈0.5k-1.5k tokens）且命中率未证——搁置，待有真实"跨技能导航"高频场景再评估。

---

## 待确认

### 8. 待用户决策的问题清单（审查入口）

| # | 问题 | 影响 |
|---|---|---|
| Q1 | P0.1 基线测量是否授权执行（含新增 `scripts/context-probe` 只读脚本）？ | 所有收益数字的标尺 |
| Q2 | bundled 禁用名单：是否接受 §6-P1.1 候选表？`pdf`/`imagine`/`review` 等保留哪些？ | P1 收益（≈1.3k-2.1k tokens） |
| Q3 | github/tasks 若确认无禁用开关，是否接受常驻（P0 上限封顶）？ | 预期管理 |
| Q4 | `manual_standalone` 段名/语义是否认可？首个使用者（如 proxy-ops 类运维技能）何时进来？ | P2.1 设计定稿 |
| Q5 | P2.4 relations 的 reason 字段规范（中文一句话？引用行号？）——关系清单首个用例由本方案定调 | 关系治理用例风格 |
| Q6 | P2.3 registry `tool_count_baseline` 是否要做？ | 治理循环扩展 |
| Q7 | P2.2 对 D1 的处理倾向：删文档声明（推荐）还是实现映射？ | 漂移修复方式 |
| Q8 | description 300 字符硬指标 vs 触发质量的取舍底线 | P1.2 执行标准 |

---

### 9. 附录：测量方法（可复现）

```bash
# 技能清单与来源（口径=列出，非注入）
grok inspect --json | jq '[.skills[] | {name, source: .source.type, disabled}]'

# 启动注入的技能（口径=会话系统提示）：以新会话观察技能列表为准；
# 对照法：临时目录探针验证信任门禁
mkdir -p /tmp/probe/.grok/skills/probe-skill && cd /tmp/probe && grok inspect  # Project trusted: no → 不发现

# MCP server 与工具数：会话系统提示的 "MCP servers connected" 段
# 入口 description 体量
python3 - <<'EOF'
import re,yaml,glob
for f in glob.glob('*/SKILL.md'):
    fm=yaml.safe_load((re.match(r'^---\r?\n([\s\S]*?)\r?\n---',open(f).read()) or type('o',(),{'group':lambda s,i:''})()).group(1) or '{}')
    if (fm.get('metadata') or {}).get('load-mode')=='auto': print(f, len(fm.get('description','')))
EOF

# 会话真实记账（缓存旁证）
cat ~/.grok/sessions/<编码路径>/<会话ID>/usage.json

# 资产健康
cd ~/projects/agent-plugins && uv run python scripts/assets-doctor --offline --check
```

## 变更日志

- 2026-12-15：对齐 Lean v2 术语并清理文档结构。
- 2026-10-14：初版草案（三路交叉分析 + GPT-6 仲裁 + registry 口径修正）。
