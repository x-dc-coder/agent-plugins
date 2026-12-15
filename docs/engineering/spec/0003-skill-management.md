# SKILL 统一管理方案（全机唯一事实源）

> 状态：superseded · 日期：2026-09-23 · Scope：skill
> 被取代：[0008-plugin-skill-management.md](./0008-plugin-skill-management.md)（2026-12-15 定稿）
>
> 2026-09-23 建立。本文件是技能管理架构的**唯一事实源**：主库位置、农场模式、各 Agent 自注册机制、管理规约与运维命令。
> 格式规范见 `技能编写规则.md`（对齐 agentskills.io 开放标准）；启用清单见 `agent-map.yaml`。

---

## 适用范围与背景

### 1. 架构总览：三层 + 一类

```
┌─ 项目级（第三层）── 各项目仓库内的 .agents/skills、.claude/skills、.dsh/skills
│   例：Lumina/.agents/skills（9 个项目专属技能）。随项目走，不进主库。
│
├─ 主库（第一层）──── ~/projects/dc-skills（git 仓库）
│   全机唯一物理技能目录。31 个注册技能 + diagram-* 脚本目录 + archive/ 归档区。
│   所有跨项目通用的技能都必须物理位于此处。
│
├─ 农场（第二层）──── 各 Agent 技能目录里的软链接，指向主库
│   农场软链（skills-sync 物化，链数以 find 为准）：dsh/codex 各 31 条（纯主库）；
│   grok/claude/zcode 各 62 条（31 主库 + 28 lark 官方 + 3 orca 官方）。
│   base 已含全部 7 个入口。dsh 预设：thesis-agent/skills(5)  plugin-specialist/skills(2)
│   链数以 `find <farm> -maxdepth 1 -type l | wc -l` 为准，由 skills-sync 物化。
│   加载分 auto/manual 两档：11 个 auto（7 个族群入口 + 3 个 standalone + 1 个成员 auto orca-orchestration）进模型启动清单；
│   21 个 manual（17 个族内成员 + 4 个 standalone）不进清单、经 /name 或 $name 显式触发——见 §4.8。
│
└─ App 自管根（只读参考，不进主库）
    ~/.grok/bundled/skills(28)   ~/.codex/skills/.system(6)
    ~/.codex/plugins/cache(1)    ~/.claude/plugins/cache(1)
    ~/.agents/skills（社区 skills CLI 着陆区，官方通道常驻 37：orca 3 + lark 28 + lumina 6）
```

**核心不变式**：一个技能在全机只有一份物理副本（项目级技能除外，它们属于各自项目）。
任何 Agent 看到的技能，要么来自主库软链，要么来自项目仓库，要么来自 App 自带——三者不重叠、不分叉。

## 规范条款

### 2. 事实源与工具链

| 文件/工具 | 职责 |
|---|---|
| `agent-map.yaml` | 唯一事实源：base / on_demand / 各 agent 农场与 extra / dsh 预设挂载 |
| `scripts/skills-sync` | 物化农场（补齐缺失软链、回收失联软链、不动真实目录与非主库链接） |
| `scripts/skillctl`（根级） | 生命周期管理：`lint`（契约+死链体检）、`inventory`（全机清单+自注册漂移）、`inspect`、`remove`（5 阶段隔离移除）、`restore` |
| `技能编写规则.md` | 技能创作/修改规则（agentskills.io 基线 + 内部更严标准） |
| `scripts/family-apply.py` | 族群标记物化（member ⇔ manual + openai.yaml，幂等；dry-run 默认，`--apply` 写入） |
| `技能管理.md` | 本文件：架构与规约 |

日常运维：

```bash
cd ~/projects/dc-skills
uv run python scripts/skills-sync            # 改完 agent-map.yaml 后物化
uv run python scripts/skills-sync --check    # 漂移检查（零输出动作=健康）
uv run python scripts/skillctl lint          # 契约/死链/环境体检
uv run python scripts/skillctl inventory     # 全机清单：主库 vs App 自管根
```

### 3. 各 Agent 自注册机制与风险（2026-09-23 实测）

| Agent | 自注册能力 | 与我方农场的冲突风险 | 现有防线 |
|---|---|---|---|
| **Claude Code** 2.1.269 | 插件市场（`claude plugin install`，技能随插件缓存于 `~/.claude/plugins/cache/`，以 `plugin:name` 命名空间隔离）；claude.ai 账号技能同步（落 `~/.claude/skills/synced/`，**位于农场根内**） | 🟡 中：当前 2 个插件技能无重名；账号同步若开启会在农场根内长裸名目录 | 账号同步当前未开启；`inventory` 监控插件缓存重名 |
| **Codex** 0.154.0 | `.system` 技能随 CLI 更新；**`skill-installer` 系统技能可被模型自行触发**，copytree 到 `$CODEX_HOME/skills`；`codex plugin add`（21 个插件技能已缓存）；外部 agent 配置迁移导入 | 🔴 高（机制）：安装器遇已存在目标报 `Destination already exists`，不静默覆盖但会阻塞/诱发删除 | 农场软链被 Codex 正常发现（已验证 `$CODEX_HOME/skills` 为用户级根）；`inventory` 监控 `.system`/插件缓存重名 |
| **dsh** 0.1.5-rc.1 | **不装技能，只装插件**（`dsh plugin add` 装 cordis/npm bundle）；bundle 可携带技能（出厂 `cordis` 预设自带 2 个，rank 300） | 🟡 中：出厂预设技能 rank 300 > 农场 rank 400，同名被静默覆盖（当前无重名）；`~/.agents/skills` rank 500 被扫描 | 农场 rank 400 在默认预设 ptc 下生效（ptc 注册 skill-filesystem，已验证）；`inventory` 监控 |
| **Orca** | 自带 8 个指南编译进 `orca-ide` 二进制（`orca skills list/get`，本地读取不联网）；**`orca skills install` 转发社区 skills CLI**（`npx skills add --global`），分发到检测到的各 agent 目录 + `~/.agents/skills` | 🔴🔴 最高：唯一会往农场目录写**真实目录**的机制。上次运行 `lastSelectedAgents` 不含我方四家（运气，非设计） | `~/.agents/skills` 当前为空；Grok 已 ignore 该路径；`inventory` 非空即告警 |
| **lark-cli** 1.0.94 | 28 个域技能**编译进二进制**（`lark-cli skills list/read`），随 `lark-cli update` 走；历史 well-known 端点安装路径已废弃 | 🟢 低：已聚合为主库单一 `lark-cli` 技能（路由表 + `resources/` 补齐二进制不嵌入的脚本/资产） | 着陆区为空即无重建 |
| **Keenable** 0.2.3 | **无技能自注册**。仅注册 MCP server（2 个搜索/抓取工具）+ 向客户端写 `managed_deny_tools: ["WebSearch","WebFetch"]` 让自家工具胜出 | 🟢 无。用户此前的担心不存在，排查结论存档于此避免反复排查 | — |

**dsh 技能发现根与优先级**（`dsh-skill-filesystem` 实测，rank 小者胜）：

| Rank | 根 | 说明 |
|---|---|---|
| 100 | `<project>/.dsh/skills` | 项目级 |
| 200 | `<project>/.agents/skills` | 项目级（Lumina 在用） |
| 300 | `customSkillDirs` | 预设经此接入自己的 skills/（见规约 P6） |
| 400 | `~/.dsh/skills` | **我方 dsh 农场** |
| 500 | `~/.agents/skills` | 社区安装器着陆区——农场模型最大结构性漏洞，靠监控+规约 P1 防线 |
| 600 | `bundledSkillDir` | 环境变量 `DSH_BUNDLED_SKILL_DIR` |

### 4. 管理规约（Policies）

**P1 着陆区官方通道常驻（2026-10-15 定策，推翻早期「保持为空」）。** `~/.agents/skills` 是社区 skills CLI 的默认落点，官方通道常驻居民 37：orca 系 3（orca-cli/orchestration/computer-use）+ lark 官方 28 + lumina 官方 6（2026-10-21 自建 Lumina 服务经 `npx skills add http://localhost:8080` 进驻，源 = `/.well-known/skills/index.json`），经 `npx skills add/update` 自管，不收编主库；`registry.yaml` 以 `count_baseline: 37` 白名单监控（非名单居民才告警）。Grok 对 28 个 lark 技能逐条 `[skills] ignore` 控制可视面；dsh/Codex 原生扫该目录（Codex 可用 `[[skills.config]]` 逐条关闭）。其他来源的新技能仍按 P2 收编。

**P2 新技能进主库流程。** 任何来源（安装器着陆区、vendor、预设、手建）的技能要全机可用，必须：`mv` 进主库 → `agent-map.yaml` 登记（base/on_demand/extra/preset 四选一或组合）→ `skills-sync` 物化 → `skillctl lint` 过检 → 提交 git。禁止在农场目录里留真实目录（skills-sync 会跳过并告警）。

**P3 App 自带技能不收编。** `~/.grok/bundled/skills`、`~/.codex/skills/.system`、各插件市场缓存由 App 自行更新。同名用户技能会覆盖 App 本体（Grok/Codex/dsh 均如此），收编等于制造一个随 App 更新而静默过期的分叉。它们在 `inventory` 中作为只读参考清单监控重名。

**P4 项目级技能留在项目里。** 项目专属技能（如 Lumina 的 9 个）放项目仓库内的 `.agents/skills/`，随项目版本走，不进主库、不进农场。主库只收跨项目通用技能。

**P5 命名全局唯一。** `name` 必须全仓库唯一（Codex 同名不合并、Grok 按 name 去重、dsh 出厂预设 rank 更高会静默覆盖）。新增前 `ls ~/projects/dc-skills | grep <name>` + `skillctl inventory` 看重名报告。

**P6 dsh 预设技能必须经 customSkillDirs 接入。** dsh 运行时不扫描 `<preset>/skills/`——未接线的预设 skills 目录对 dsh 不可见（2026-09-23 已为 thesis-agent / plugin-specialist 接入，镜像出厂 cordis 预设做法，rank 300）。预设技能仅在该预设的会话中可见（预设作用域）；需要全会话可见的技能进 dsh `extra`（rank 400 农场）。

**P7 格式走 agentskills.io 基线。** frontmatter 只用规范 6 字段 + metadata 扩展；触发信息写进 description；详见 `技能编写规则.md`（2026-09-23 已按规范修订 B1/B2/B3/B3a/A5/B7/B9）。

**P8 命名去厂商品牌化（2026-09-24 用户决策）。** 本仓库自有产物使用 Agent 中立命名：
- 根目录规则文件为 `AGENT.md`（唯一实体）；`CLAUDE.md`、`AGENTS.md` 是指向它的**兼容软链**
  （分别供 Claude Code/Grok 与 Codex/opencode 自动加载），改内容只改 AGENT.md。
- W3 的插件声明层用 `.agent-plugin/`（`marketplace.json`/`plugin.json`）而非 `.claude-plugin/`；
  因 Codex/Grok 当前只识别 `.claude-plugin/`，以 `.claude-plugin/ -> .agent-plugin/` 软链兼容，
  待两端支持中立名后移除。插件名一律 `dc-<族群>` 前缀。
- 客户端产品名（Claude Code、Codex、Grok）在文档中如实出现不属于品牌化问题；禁止的是把
  厂商名写进本仓库的文件名/目录名/manifest 键。

### 4.8 族群与加载模式（2026-09-24 族群化）

**问题**：33 个技能全量进模型启动清单 ≈ 9,700 字符（Codex 预算 8,000 字符会整体省略技能并告警；CC listing 预算约上下文 1%）。**方案**：技能按族群组织，只有入口进清单，成员按需显式加载。

**7 个族群**（`agent-map.yaml` `families:` 段为唯一事实源；2026-09-24 按用户定调重分类：**不硬凑**——同源/同工作流的聚族；2026-10-15 二次定调：不设族群的单体技能一律 standalone，单体族 db/bridge/lark/meta 解散转为 standalone auto；同日三次调整：新建 agent-infra 族，unified-gateway/agent-balances 出 standalone 转成员）：

| 族群 | 入口（auto） | 成员（manual） |
|---|---|---|
| thesis 学术论文 | thesis-writing | thesis-ref-check、md-to-thesis-latex、paper-metrics、paper-reader |
| drawing 图表生成 | diagram | drawio-xml |
| frontend 前端设计 | design-ui | design-diagram、design-dataviz（2026-08-29 同批创建设计规范三件套） |
| software 软件工程 | programming | debugging、git-master（git 与 GitHub 全流程，2026-10-19 并入 github-workflow）、remove-ai-slops（omo 4.17.1 vendored 核心）、test-guardian、codegraph-explore、orca-orchestration（Orca 多 Agent 协作派发，member auto，2026-11-07） |
| info 信息与视觉 | unified-search | kimi-webbridge、vision-workflow |
| dshplugin DSH 插件 | dsh-plugin-troubleshooting | dsh-ui-optimization |
| agent-infra Agent 基础设施 | agent-infra（纯路由壳） | unified-gateway、agent-balances |

**standalone 单体技能（不设族群，2026-10-15 起为缺省形态）**：auto 3（`db-skill`、`wsl-windows-bridge`、`dc-skill-creator`，原单体族入口转来，自动触发不变）；manual 4（`proxy-ops`、`word-extractor`、`task-hub`、`cloudreve-storage`）。`lark-cli` 聚合壳已退役（见变更日志）；`agent-balances`、`unified-gateway` 已于同日转入 agent-infra 族为成员。

**加载模式语义**：

| 模式 | 进模型启动清单 | 调用方式 | 实现 |
|---|---|---|---|
| `load: auto`（入口） | ✅ | 模型按 description 自动触发；`/<name>` 亦可 | 默认行为 |
| `load: manual`（成员） | ❌ | `/<name>`（CC/Grok/dsh）、`$name`（Codex）、`skill({name})`（opencode） | SKILL.md `disable-model-invocation: true`（CC/Grok/dsh 同键 kebab）+ `agents/openai.yaml` `policy.allow_implicit_invocation: false`（Codex） |

**显式触发整族**：入口技能即触发点——`/drawing`、`/thesis` 等；入口正文含族内路由表（用途/何时选它/规程路径），命中场景直接 Read 对应成员 SKILL.md；Claude Code 还支持 `/drawing /drawing-drawio-xml` 堆叠加载（上限 6 个）。

**维护规则**：
- 新技能进主库时必须登记族群（`agent-map.yaml` families 段）+ 跑 `scripts/family-apply.py` 补标记；
- `skills-sync --check` 校验成员标记一致性（member ⇔ manual + openai.yaml，违规即报）；
- 成员 description 变更后重跑 family-apply 刷新 openai.yaml 短描述；
- 个别成员要提回 auto：`families.<族>.members: {name: auto}` 映射形式覆写。
- 触发短语声明层（2026-10-16 C+ 定调）：`families.<族>.triggers: {成员: [用户原话短语]}`（standalone auto 技能在 standalone 段加 `triggers:`）是路由触发短语的**唯一事实源**；`test_route_invariants` 完备性锁校验每个 auto 入口 description ⊇ 全族声明短语、声明键 = 成员全集。新增成员或调整触发词 = 改 map 段 + 同步补入口 description，缺一即测试红；跨族反路由句（如「论文的 AI 腔不在这里，走 paper-metrics」）是实测误触发抑制器，保留且有专项锁。
- 入口形态判据（2026-10-16 定调，glm-5.3 + Atria-Dawn 交叉分析裁决）：族内有支配核心成员 → 核心兼任入口（主流场景 1 次 Read）；无支配核心的并列能力 → 纯路由壳（agent-infra 先例）或解散为 standalone（单体族解散先例）。全量壳化否决：7 入口 description 共 4.9KB，壳化仅省 ~0.6KB（13%）而 6 族主流场景各 +1 Read，且 dsh 预设 / dsh-win 存在触发面静默丢失陷阱。
- 注意：manual 成员在 dsh 预设作用域内同样不进模型 catalog（预设无法覆写 frontmatter 级 load-mode）——预设内按需显式调用，属已知取舍。

**可选声明层 `.agent-plugin/`（2026-09-24 W3）**：`scripts/plugin-catalog.py` 从 agent-map 生成 `.agent-plugin/marketplace.json`（7 个 `dc-<族群>` 插件，skill-bundle 模式指向平铺技能目录），`.claude-plugin/` 为指向它的兼容软链（Codex/Grok 当前只认该名）。本机五农场**不走插件安装**（那会复制文件进 App 缓存，破坏 P3 唯一物理副本）；声明层仅用于原生 `/plugins` 浏览器发现与外发。验证方式：`grok plugin marketplace add ~/projects/dc-skills`（add 成功即 manifest 被接受；本机验证后已 remove）。改族群后重跑 `plugin-catalog.py --apply`，CI 用 `--check`。

**全资产自检（2026-09-24 W3）**：`registry.yaml`（断言式登记：模型渠道可检字段/MCP 期望矩阵/CLI/App 根基线/本地服务；不复制 模型渠道.md、环境依赖.md、agent-map.yaml 的事实）+ `scripts/assets-doctor`（七组检查 a-g，退出码 0/1/2，`--json/--offline/--only/--deep`，只读、不打印密钥）。当前状态：🚨 0 / ⚠️ 0 / ✅ 27。

**调度落地命令**（2026-09-24 实测定稿；WSL 无 systemd，timer 方案不可用）：

```bash
# ── 1. 每日全量巡检（cron；WSL 需先起 cron 服务）──
sudo service cron start
mkdir -p ~/.local/state/dc-skills/assets-doctor
(crontab -l 2>/dev/null; echo '0 9 * * * cd ~/projects/dc-skills && /home/dc/.local/bin/uv run python scripts/assets-doctor --check --json >> ~/.local/state/dc-skills/assets-doctor/daily.jsonl 2>&1') | crontab -

# ── 2. Windows 侧兜底（覆盖 WSL 未开机时段；使用 wscript 避免控制台弹窗闪现）──
# 包装脚本：C:\Users\32841\scripts\dc-skills-doctor.vbs（SW_HIDE 启动 wsl.exe）
schtasks /Create /TN "dc-skills-doctor" /SC DAILY /ST 09:00 /F ^
  /TR "wscript.exe \"C:\Users\32841\scripts\dc-skills-doctor.vbs\""

# ── 3. SessionStart 钩子（快速本地子集，0.2s，仅在有问题时输出）──
# Grok：~/.grok/config.toml 追加
[[hooks.SessionStart]]
hooks = [{ type = "command", command = "cd ~/projects/dc-skills && out=$(/home/dc/.local/bin/uv run python scripts/assets-doctor --offline --only contract,farm,landing,app_roots --check 2>&1); [ $? -eq 0 ] || echo "$out" | grep -E '🚨|⚠️|摘要' | tail -6; exit 0", timeout = 15 }]

# Claude：~/.claude/settings.json 的 hooks.SessionStart 数组追加一个元素（与 Orca 既有钩子并存）
#   { "type": "command", "command": "cd ~/projects/dc-skills && out=$(/home/dc/.local/bin/uv run python scripts/assets-doctor --offline --only contract,farm,landing,app_roots --check 2>&1); [ $? -eq 0 ] || echo "$out" | grep -E '🚨|⚠️|摘要' | tail -6; exit 0" }
```

## 正反例与边界

- 正例：新技能先登记 `agent-map.yaml` 事实源，再由脚本物化并通过 `skills-sync --check` 与 `assets-doctor` 巡检。
- 反例：在农场目录留下真实目录、绕过事实源手工修改客户端配置，或让多个技能共用同一名称。
- 边界：项目级技能随项目仓库管理；App 自带技能与第三方插件技能只读索引，不收编主库。

## 合规与后果

- 违反 P1–P8 或破坏“一个技能全机唯一物理副本”原则时，`skills-sync --check`、`skillctl lint` 与 `assets-doctor` 阻断变更并回滚。
- 本文状态为 `adr`；核心架构变更须经人工确认并同步事实源与测试。

### 5. 已知风险与缓解（按优先级）

| # | 风险 | 缓解 | 状态 |
|---|---|---|---|
| 1 | Orca/社区 skills CLI 误装进我方农场目录（写真实目录） | P1 规约 + `inventory` 着陆区监控 + 安装时 `--agent universal` | ✅ 监控已上线 |
| 2 | Codex `skill-installer` 被模型自行触发，遇农场软链报错/诱发删除 | 监控 `~/.codex/skills` 非软链条目；重名即 `inventory` 可见 | ✅ 监控已上线 |
| 3 | Claude 账号技能同步开启后在农场根内长裸名目录 | 保持 `CLAUDE_CODE_SYNC_SKILLS` 关闭；如开启，把 `synced` 加入 skills-sync 跳过清单 | ⚠️ 潜伏（当前关闭） |
| 4 | dsh 出厂 cordis 预设技能 rank 300 覆盖同名农场技能 | `inventory` 重名检查；当前无重名 | ✅ 监控已上线 |
| 5 | `~/.agents/skills` rank 500 被 dsh 扫描 | P1 + 监控。激进方案（`includeDefaultRoots:false` + customSkillDirs 重建农场根）会连带禁用项目级根，不采用 | ✅ 规约+监控 |
| 6 | 第三方 vendored 技能（omo 4 个）随上游演进而过期 | vendor 审计源留 `~/.dsh/vendor/omo-skills/`（SOURCE.txt 记录 omo 4.17.1）；更新时重跑清洗流程并比对 | 📌 人工周期任务 |
| 7 | **加固动作本身写坏客户端配置**（2026-09-24 实例：Codex `[skills] bundled = false` 写成 bool，而 schema 是 table `BundledSkillsConfig { enabled: bool }`，导致 Codex 全量不可用；正确写法 `bundled = { enabled = false }`，`codex doctor` 显示 `✓ config loaded` 为判据） | 任何跨客户端配置改动后必须跑该客户端的 doctor/自检；W3 的 `assets-doctor` 将 `config_loads` 列为固定检查项（CLI 版本通过≠配置可加载） | ✅ 已修复+入库 |
| 8 | 文档声明与实机漂移（本文件曾写 74 条软链，实机 90 条） | `assets-doctor`（W3）加"文档声明数 vs 实机数"断言；链数以 `find <farm> -maxdepth 1 -type l \| wc -l` 实测为准 | ✅ 本条已修正 |
| 9 | 族群重分类后，入口 description / 正文仍指向已删除的 infra、repo，或把 manual 成员的触发词留在模型看不见的地方 | 入口 description 写用户原话；成员正文不再自称入口。dshplugin 入口与成员同在 base。Grok 上 `[skills] disabled` 去掉与主库撞车的自带技能 create-skill、docx、pptx；论文 PDF 仍留自带 pdf，由 thesis-writing 声明优先走 paper-reader | ✅ 2026-09-29 |

## 否决项

- 否决多份物理副本、双写事实源、在农场目录存放真实技能目录，以及未经客户端自检即批量改写全局配置。

## 待确认

- 无；风险台账中仍为潜伏或人工周期的条目按 §5 持续跟踪。

### 6. 变更日志

- **2026-11-10（programming 族群修复：派发类别化 + orca-orchestration 升 auto + debugging map 重建）**：三问题修复（grok-4.7 + glm-5.3 交叉分析定案，用户裁决落地）。① 派发表去代号：`programming/SKILL.md` 派发节重写为五类（架构设计/分析推理/主力执行/验收测试/科学研究），模型代号只留 `docs/engineering/design/0001-governance-model-channels.md`——新增「派发类别」（类别→具体模型清单待统一模型清单软链接入后填列）与「Agent 模型定义」（grok worker 必须显式 `--model` 禁默认官方 grok 档、command-code 用自身 config 默认 `z-ai/glm-5.3-flash`、tianshu 网关默认 `deepseek-flash`；2026-11-10 与用户对齐）两节；muse-spark-1.3（403）等退役 slug 全部出清（`02-investigate.md` Path B 一并清理），route_invariants 新增 `test_programming_dispatch_uses_categories_not_retired_slugs` 防回潮；unified-gateway/agent-infra 加指针防第三份名单。② orca-orchestration 升 **member auto**（software 族首个 auto 成员）：description 重写（361 字符，dc 专属词句首 + 反路由句），新增「与官方技能的分工」决策矩阵，§4.1/§9 去 grok-4.5 烟测参数，family-apply 删 openai.yaml 与 dmi——修复「manual description 不进启动清单、受监督 worker 请求一跳被官方 orchestration 截走」的机制缺陷；着陆区白名单（2026-11-09 三 Agent 约定）保留，调用通道改为与 dc §4 对齐（tianshu 裸终端改 `dispatch_tianshu.py`、`command-code` 承认 catalog id）。③ debugging 失效修复：正文重建为中文 map（18→110 行：8 步阅读顺序、阶段一览、症状表、运行时判别、工具表、三条陷阱；明确 01/03/07 编号从未存在）。④ 存量破损修复：snapshot 契约计数 31→32（orca-orchestration 建族时漏更，测试已红）。计数：32 技能 / 7 族 / entry 7 / member 18 / standalone 7 / auto 11 / manual 21；快照契约 32/11/21/18。遗留：类别→模型清单待用户软链；debugging 三文件 SOURCE.txt 假注释（仓库无此文件）未清。
- **2026-10-19（github-workflow 并入 git-master：七模式重写）**：用户定策——git 与 GitHub 是一个连续心智，两技能切缝制造了提交双规范对峙与「提交并推送」跨技能缝。github-workflow 整目录归档（磁盘副本进 `archive/github-workflow/`，旧路径删除提交；bootstrap preview/publish 管线与 github_issues.py 薄封装一并退役，dc-skills 自身发布改走 git-master M3/M4 手工流程），全部有效内容收拢进 git-master 七模式：M0 盘点·初始化（非 git 目录直接初始化本地仓库、建远端须确认）、M1 考古、M2 提交（中文优先提交信息）、M3 推送、M4 重写历史（新增远程改写协议：fetch 先行、backup 分支、--force-with-lease、master 默认拒绝）、M5 GitHub 指令库（纯 gh 两列表统一格式）、M6 CI/CD·Actions（CI 门禁、tag 自动发 Release、PyPI Trusted Publishing、矩阵构建、pip 缓存默认接线、自建站点 SSH 部署 A 路线、失败 webhook 通知；模板在 git-master/references/actions-recipes.md）。提交规范融合为单轨：新仓库 Conventional Commits 中文起步，已有仓库沿用既有风格。同步：agent-map（software 6→5 成员、git-master 触发短语 7→17）、programming description 与路由表、route_invariants 两条断言（合并句 + 单轨规范锁）、snapshot 契约（31 技能 / member 17 / manual 21）、AGENTS.md 例外收窄、README/环境依赖/跨设备搭建/全资产治理/输出规范/驾驶舱规格/skill-update-check 治理清单、codegraph-explore 反例引文。计数：31 技能 / 7 族 / entry 7 / member 17 / standalone 7；农场 dsh·codex 31、grok·claude·zcode 62。
- **2026-10-16（C+②：programming 重型正文下沉）**：七公理 + TDD 纪律（~8KB）从 `programming/SKILL.md` 原文迁移至 `programming/references/philosophy.md`（内容无损），正文保留族群路由表、语言门禁表（PHASE 0）、子代理派发表与 philosophy 指针（第 3 步改为读指针，读序不变：语言 references → philosophy）。效果：commit/PR/调试等成员型会话只载路由负载（SKILL.md 12.7KB→7.8KB，净省 ~4.8KB）；主流写码场景读文件次序与总量不变（新增 philosophy.md 5.3KB 属按需读取）。SKILL.md 137→82 行；路由不变量新增指针断言。
- **2026-10-16（C+①：触发短语声明层 + 完备性锁）**：族群入口形态定调（glm-5.3 + Atria-Dawn 交叉分析，全量壳化否决，判据入 §4.8 维护规则）。agent-map families 段新增 `triggers: {成员: [用户原话短语]}` 声明层（7 族 + 3 个 standalone auto 同步声明）；test_route_invariants 的入口短语采样锁（10 短语 presence 检查）升级为完备性锁——每个 auto 入口 description ⊇ 全族声明短语、声明键 = 成员全集；跨族反路由句（programming→paper-metrics、thesis-writing→paper-metrics、design-ui→dshplugin）加专项保留锁。此后改触发词只碰 agent-map + 入口 description，不再改测试代码。
- **2026-10-15（文档同步：补齐 agent-infra 建族后的漂移）**：6bb27eb 更新了 agent-map/README/dc-skill-creator/snapshot 契约，本文件与全资产治理漏更，本轮补齐——顶部摘要框（32 技能 / 7 入口 / 农场链数 dsh·codex 各 32 + grok·claude·zcode 各 63 / dsh 预设 thesis-agent 5 / bundled 28 / 着陆区 31 常驻）、§4.8（7 族 + agent-infra 表行、standalone manual 6→4、插件层 11→7 个 dc-<族群>）、P1 政策条由「着陆区保持为空」改为「官方通道常驻 31」（对齐 ed3e697 lark 与 9b0c0e6 agentops 定策）；全资产治理三桶框（32/7/18、bundled 28、外部 1+1+7）、2.1 分类统计与 6.3 着陆区免死金牌白名单语义同步。纯文档轮，门禁与计数断言不受影响。
- **2026-10-15（lark 聚合壳退役，官方 28 域技能进着陆区）**：用户定策——lark 官方技能与 orca 同规范。`npx skills add larksuite/cli -g`（skill '*'，agent claude-code/grok/zcode/universal）把 28 个官方 `lark-*` 技能装入着陆区 `~/.agents/skills` 并自动链接各 agent（codex/dsh 原生扫描该目录天然可见）；主库 `lark-cli` 聚合壳（SKILL.md + resources/ 1.2MB）磁盘移 `archive/`、旧路径删除提交。二进制 `@larksuite/cli`（npm 全局）保留：官方技能的权威规程仍可 `lark-cli skills read` 取，`lark-cli update` 更新二进制后 `npx skills update lark-* --global` 同步着陆区副本。此前调研结论支撑该决策：着陆区可见性矩阵（codex/dsh/opencode/gemini/cursor 原生扫描；claude/zcode 靠链接隔离）与 Codex 分析模式（`-p analysis` + `skills.max_context_tokens=1` 不注入技能目录）。登记同步：agent-map、技能管理本表、全资产治理 2.1、README（树/venv 分层/依赖表/着陆区政策）、治理清单（46 条 lark-cli 条目移除）、assets-doctor 着陆区预期居民（+lark-*）、registry 基线（3→31）、archive/README、snapshot 契约断言（31 技能 / auto 9 / manual 22 / standalone 9）。同日并行会话新增 `unified-gateway`（standalone manual，已合规登记），计数恰持平。
- **2026-10-15（单体族解散：不设族群的一律 standalone）**：用户定策——单体技能不再作为族群。`db`、`bridge`、`lark`、`meta` 四族解散，`db-skill`、`wsl-windows-bridge`、`lark-cli`、`dc-skill-creator` 转 `role: standalone, load-mode: auto`（首次启用 standalone auto 形态，resolve_load 缺省即支持；保持原入口自动触发不变，无 disable-model-invocation / openai.yaml）。族群 10→6（thesis/drawing/frontend/software/info/dshplugin），standalone 5→9（auto 4 + manual 5）。产物树沿用既有层级（`skills-output/db/` 等，输出规范 C-3 已注明）；marketplace 插件层随之收缩（dc-db/dc-bridge/dc-lark/dc-meta 撤下，plugin-catalog 只打包 6 族）。同步：agent-map（base 分组与 standalone 段）、技能管理本表与 L106 计数、全资产治理 2.1 节分类统计、输出规范 C-3、dc-skill-creator 族清单与已删除族说明、snapshot.py FAMILY_TITLES、snapshot 契约与 route_invariants 断言（31 技能 / 6 族 / entry 6 / member 16 / standalone 9 / auto 10 / manual 21）。
- **2026-10-15（agentops 族解散，Orca 官方技能走官方通道）**：用户定策——Orca 软件自带技能不再收编主库。`orca-cli`/`orchestration`/`computer-use` 退出主库（磁盘移 `archive/`，历史随旧路径删除提交保留），改由官方通道管理：2026-09-21 本就经社区 skills CLI 从 `stablyai/orca` 装过（账本 `~/.agents/.skill-lock.json`），重新 `npx skills add stablyai/orca -g` 安装到着陆区 `~/.agents/skills`，后续 `npx skills update <名> --global`（即 `orca skills update` 的封装）更新，各 Agent 软链由 CLI 自维护（skills-sync 只清理指向 master 的链接，不碰着陆区链接，两套系统共存）；上游 orchestration 指南已 199 行（农场 vendored 副本 68 行 stub 落后，实证手抄必腐化）。`task-hub`、`cloudreve-storage` 出族转 standalone manual（双登记 base+standalone 段）；同日并行会话新建的 `agent-balances` 原登记为 agentops 成员，随族解散一并转 standalone manual（补 agents/openai.yaml）。着陆区政策翻转：原「出现新技能即 mv 收编」改为「Orca 官方技能常驻着陆区自更新，其他来源仍收编」；skillctl inventory 的着陆区监控同步改语义。产物树不受影响：task-hub/cloudreve-storage 沿用原族群层（`skills-output/agentops/<技能>/`，与 word-extractor→docs 同先例），存量审计轨迹不分裂。agent-map、技能管理本表、README、全资产治理、dc-skill-creator 族清单、snapshot.py FAMILY_TITLES、snapshot 契约与 route_invariants 断言同步（31 技能 / 10 族 / standalone 5）。锁文件清理：27 条 lark-* 陈旧登记（2026-08-25 装、已被主库 lark-cli 聚合取代）移除。注意：Orca 托管终端内 `orca` 命令桥接 Windows 宿主，装/更新须在 WSL 直接跑 `npx skills` 或非托管终端跑 `orca skills`。
- **2026-10-15（代码围栏路径校验）**：历史 Markdown 校验工具升级并开启代码围栏内路径检查；全量检查命中项均为教学/否定示例噪声，已纳入基线债务管理；test-guardian 教学围栏补框架说明注释；技能编写规则 B10 与 AGENTS.md 门禁说明同步更新。

- **2026-10-15（方案B：全库写作链接规范化）**：96 处 SKILL.md 正文仓库路径引用升级为真 Markdown 链接（代码围栏/frontmatter 豁免），转换后当场暴露并修复 3 处失效目标（lark-cli xml_lint.py 真实路径、vision-workflow 的 config.json 与 sync_zai_prompts.mjs 实为 Vision-MCP 侧机器路径）。修复审计 P0/P1：unified-search 状态目录改指 `~/.local/state/` 并移除已删 probe_sources2、git-master 附件上传规程落位 references/、thesis-ref-check 补 `--md` 参数并统一 `.state/` 命名、assets-doctor/skillctl/skill-update-check/环境依赖 旧英文文档名与 23 域口径清零、remove-ai-slops 十类计数与分组、paper-reader venv 布局改 E:\venvs 桥接、design-diagram artifact-design→design-ui、dsh-plugin-troubleshooting 预设清单/版本/克隆提示、vision-workflow .env 路径与 7 工具计数、db-skill 命令路径与驱动口径、wsl-windows-bridge/test-guardian/drawio-xml 执行方式对齐铁律（github-workflow 例外已登记 AGENTS.md）、md-to-thesis-latex latexmk 标注、paper-metrics audit_corpus 默认落统一产物树（接入 plan_output）、README AGENT.md 行与计数、programming description 补论文 AI 腔分流、thesis-writing 路由表清理、unified-search @@BT@@ 占位符污染 28 处修复。新增 `githooks/pre-commit` 门禁（路由不变量 + skills-sync --check；`git config core.hooksPath githooks` 启用）；技能编写规则.md 新增 2.4 引用写法（规则 B10）与检查清单项；AGENTS.md 登记执行例外与门禁说明；跨设备搭建.md 补 hooksPath 启用步骤。

- **2026-10-15**：归档 `officecli` 与 `thesis-export` 至 `archive/`（用户停用）：docs 族解散、thesis 族收缩为 4 成员，`word-extractor` 转 standalone（manual，仍在 base 各农场）；agent-map、治理清单、marketplace、README、跨设备搭建、全资产治理、输出规范 C-9/C-10 同步去登记；thesis-writing 路由表与 description 更新（docx 导出能力随 officecli 退役）；snapshot 契约与 route_invariants 断言同步（33 技能 / 11 族 / standalone 2）。机器侧 officecli CLI 二进制与 registry.yaml cli 登记、环境依赖.md 行保留（二进制仍在本机）。
- **2026-10-10**：移除 `newapi-management` 技能（本地 NewAPI 网关 localhost:3000 全面弃用，由统一模型网关 127.0.0.1:8320 替代）：主库目录删除、agent-map/registry/pyproject/marketplace 同步去登记、db-skill 与 orca-cli 路由表更新、vision-workflow 改为 MCP-only（Bamboo 中继桥随网关退役）、test_route_invariants 断言同步。
- **2026-09-29**：dsh-plugin-troubleshooting 从 on_demand 并入 base（成员 dsh-ui-optimization 已在各农场，入口却不在，Grok 上 DSH 插件 UI 没有自动触发面）。修正 db-skill、programming、codegraph-explore、design-ui、thesis-writing、officecli、kimi-webbridge、dc-skill-creator 的路由与触发描述。本机 Grok 禁用自带 create-skill、docx、pptx。浏览器通道以 kimi-webbridge 为准。
- **2026-09-23**：全机聚合收编 7 技能（omo 4 + thesis-export + dsh 预设 2）；新增 codex 农场；dsh-plugin-troubleshooting 补 frontmatter；本文件建立；`skillctl inventory` 上线；thesis-agent/plugin-specialist 接入 customSkillDirs；技能编写规则.md 对齐 agentskills.io。
- **2026-09-24（族群化 W2）**：agent-map 新增 families 段（10 族）；base 16→32（成员全部进农场但标 manual）、on_demand 收缩为 1（dsh-plugin-troubleshooting）；9 个入口升级（description 补族级路由触发 + 正文族群路由表）；23 成员标 `metadata.load-mode: manual` + `disable-model-invocation: true` + 生成 Codex `agents/openai.yaml`；新增 `scripts/family-apply.py`（幂等标记器）；skills-sync --check 增加族群一致性校验（反向测试通过）；农场 90→168 链。存量违规顺带清理：3 个顶层 version → metadata.version、test-guardian 顶层 whenToUse 删除。
- **2026-09-24（重分类）**：按用户定调重划为 12 族（不硬凑，单体族合法）：拆 drawing（design-* 出走去 frontend 新族，design-ui 升入口）、并 repo 入 software（coding 更名 software，github-workflow/codegraph-explore 转入）、newapi-management 移入 agentops、infra 拆为 db + bridge 两个单体族；同步翻转 3 个角色（design-ui/wsl-windows-bridge member→entry，codegraph-explore entry→member）、更新 4 个入口路由表；修复 family-apply 写入吃换行 bug（13 个 SKILL.md 曾 `---#` 粘连，严格 frontmatter 解析器会丢元数据）并给 validate.py 加粘连检测。
- **2026-09-24（W3 收尾）**：paper-reader SKILL.md 525→378 行（拆 4 个 references/：state-file/textlayer-probe/summary-template/merge-algorithm，内容无损校验通过）；dc-skill-creator/validate.py 修 3 类误报（dmi 双报/B 类 venvs/PIL 等 import 别名与本地模块）+ 全仓回归扫描揪出 7 个存量违规并修复（4 技能补 scripts/__init__.py、3 技能 description 尖括号改花括号、debugging ≥3）；assets-doctor 修 dsh provider 对账口径（agentrouter/deepseek-official 是 cordis 路由级 provider，非悬空——误报，架构说明写入 registry.yaml）；doctor 达 🚨0/⚠️0/✅27；调度命令定稿入本文。
- **2026-09-24（W3）**：新增 `dc-skill-creator` 技能（validate.py 13 规则 E/W 分级 + new_skill.py 脚手架 + check_triggers.py 预检 + 10 项测试，dogfood 自过检；替代被禁用的 Codex .system/skill-creator）；新增 `registry.yaml` + `scripts/assets-doctor`（七组检查，首跑即发现并协助修复：codex 加固事故 schema、环境依赖.md 3 处登记缺失、officecli 版本漂移、context7 路径；剩余 2 个真实 ⚠️：paper-reader 525 行、dsh 悬空 provider）；新增 `.agent-plugin/marketplace.json` 声明层（plugin-catalog.py 生成 + .claude-plugin 兼容软链，Grok add 验证通过后移除）；环境依赖.md 补 7 行 agent CLI + officecli 1.0.152；families 增 meta 族（11 族/34 技能）。
- **2026-09-24（W1）**：`CLAUDE.md`→`AGENT.md` 改名（+两兼容软链，22 处引用修正）；输出规范.md 重写（C-1~C-10）并修复 `resolve_output_path`/db-skill/word-extractor/ai4scholar 的输出基准 P0 bug（6 场景实测通过）；.gitignore 补 db-output/doc-output/unified-search-output/.work；B3 增 manual 例外、B3a 增族群元数据三件套；链数修正 74→90；Codex 加固事故入风险台账；新增 P8 命名去品牌化。
