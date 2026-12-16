# 插件化标准与多端兼容规范（Lean v2）

> 状态：adr · 日期：2026-12-14 · Scope：plugin
>
> 本文是 `agent-plugins` 插件化迁移、双端 Manifest、跨端 Hooks、依赖声明、更新巡检与选择性公开导出的唯一工程规范。实现、测试与验收以本文为准。

## 适用范围与背景

### 一、最终范围

Lean v2 的**核心基线不变量**为 **4 个核心插件、5 个核心技能与 4 个图表辅助目录**；在此基础上允许在 `agent-map.yaml` 中声明额外的 `visibility: private` 独立/孵化插件（`category: standalone`，`lifecycle: incubating`），用于承接临时 SKILL 并支持后续合并或扩展。所有插件名称使用小写 kebab-case 且不带 `dc-` 前缀。

### 1.1 核心插件基线与可选独立插件

核心基线精确保留 **4 个核心插件、5 个核心技能、4 个图表辅助目录**。插件名称使用小写 kebab-case，不使用 `dc-` 前缀。

| 插件目录 | `visibility` | 活跃技能 | 技能数 | 范围 |
|---|---|---|---:|---|
| `plugins/diagram-drawing/` | `public` | `diagram` | 1 | 仅保留 ER、模块、序列、用例四类图表辅助目录 |
| `plugins/dsh-plugin-dev/` | `private` | `dsh-plugin-troubleshooting`、`dsh-ui-optimization` | 2 | DSH 插件开发、故障排查与界面优化 |
| `plugins/agent-infra/` | `private` | `agent-infra` | 1 | Agent 基础设施管理 |
| `plugins/task-hub/` | `private` | `task-hub` | 1 | 个人任务中心与跨会话任务管理 |

> **当前快照（2026-12-15）**：`agent-map.yaml` 在核心基线之外登记了 3 个私有独立孵化插件（`category: standalone`、`lifecycle: incubating`）：`subagent-dispatch`（原 `grok-dispatch`；技能 `subagent-dispatch`）、`doc-craft`（displayName `DocCraft`，原 `wp-formatter`；技能 `wp-formatter`）与 `exp-contract`（技能 `exp-contract`、`swanlab-sync`）。全仓当前为 **7 个插件 / 9 个活跃技能**（4 个核心插件 / 5 个核心技能 + 3 个独立孵化插件 / 4 个技能）；核心基线、退役集合与公开导出集合（仅 `diagram-drawing`）保持不变。

核心基线之外，允许在 `agent-map.yaml` 的 `plugins:` 中声明额外的独立/孵化插件。每个插件可声明 `lifecycle` 字段，缺省为 `active`：

| `lifecycle` | 含义 | 允许的 `visibility` |
|---|---|---|
| `incubating` | 独立孵化中的单技能或多技能插件 | 仅 `private` |
| `active` | 正常维护中的插件（缺省值） | `private` 或 `public`（由 `agent-map.yaml` 的 `visibility` 声明） |
| `retiring` | 停用中、待归档或待合并的插件 | 仅 `private` |

独立孵化插件在 `agent-map.yaml` 中的典型声明：

```yaml
plugins:
  my-adhoc-skill:
    visibility: private
    version: "0.1.0"
    category: standalone
    lifecycle: incubating
    description: "Temporary single-skill plugin."
    author:
      name: x-dc
    skills: [my-adhoc-skill]
```

**规则 R01：核心基线与动态插件不变量。** 4 个核心插件与 5 个核心技能必须始终存在且归属正确；`agent-map.yaml` 可额外声明私有独立/孵化插件，每个已登记插件必须满足：磁盘目录 `plugins/<plugin>/` 存在且至少包含 1 个技能；技能名全局唯一；技能目录 `plugins/<plugin>/skills/<skill>/SKILL.md` 的 `metadata.plugin` 等于插件 ID；插件 ID 与技能名不使用 `dc-` 前缀；`plugins/` 下不得存在未登记的插件目录（磁盘与 `agent-map.yaml` 一致）。`lifecycle` 若出现必须属于 `{"incubating", "active", "retiring"}`，缺省为 `active`；`lifecycle` 为 `incubating` 或 `retiring` 时，`visibility` 必须为 `private`。

**规则 R02：命名约束。** 插件目录名、双 Manifest 的 `name`、Marketplace 条目的 `name` 与 `agent-map.yaml` 中的插件 ID 必须一致。插件 ID 不得使用 `dc-` 前缀。

### 1.2 `diagram` 的四个辅助目录

`diagram` 仅保留以下四个辅助目录，它们位于 `skills/diagram/scripts/`：

```text
plugins/diagram-drawing/skills/diagram/scripts/
├── diagram-er/
├── diagram-module/
├── diagram-sequence/
└── diagram-usecase/
```

**规则 R03：辅助目录不是技能。** 四个目录不得包含 `SKILL.md`，不得登记为独立技能，不计入 5 个核心技能。导出 `diagram` 时必须包含四个目录的完整脚本、模板、示例与测试。

**规则 R04：显式退役图表能力。** `diagram-ers`、`diagram-draft` 与 `drawio-xml` 已退役，不得迁移、生成、导出或作为 `diagram` 的依赖继续引用。

### 1.3 退役技能清单

其余 **27 个此前活跃技能**全部退役并排除在本次迁移之外：

| 原分组 | 退役技能 | 数量 |
|---|---|---:|
| 论文技能 | `thesis-writing`、`thesis-ref-check`、`md-to-thesis-latex`、`paper-metrics`、`paper-reader` | 5 |
| 前端技能 | `design-ui`、`design-diagram`、`design-dataviz` | 3 |
| 软件技能 | `programming`、`debugging`、`git-master`、`remove-ai-slops`、`test-guardian`、`codegraph-explore`、`orca-orchestration` | 7 |
| 信息技能 | `unified-search`、`kimi-webbridge`、`vision-workflow` | 3 |
| 已拆分或退役能力 | `drawio-xml`、`unified-gateway`、`agent-balances` | 3 |
| 独立技能 | `db-skill`、`word-extractor`、`wsl-windows-bridge`、`proxy-ops`、`cloudreve-storage`、`dc-skill-creator` | 6 |
| **合计** |  | **27** |

**规则 R05：退役集合冻结。** `agent-map.yaml` 应显式记录退役技能（27 个退役技能与 2 个退役图表辅助目录 `diagram-ers`、`diagram-draft`），校验器必须拒绝将退役集合中的任何名称重新加入活跃插件或作为插件 ID；活跃技能名与已登记插件技能集合必须与退役集合零重叠。历史目录可以归档，但不得进入插件迁移、市场清单、健康统计或公开导出。

### 1.4 独立/孵化插件的演进路径

独立孵化插件按以下两条受支持路径演进，任何变更后均以 `agent-map.yaml` 为唯一事实源并重新生成 Manifest：

a) **将独立技能合并进另一个插件**：
1. 将 `plugins/<standalone>/skills/<skill>/` 整体移动到目标插件 `plugins/<target>/skills/<skill>/`；
2. 更新该技能 `SKILL.md` 的 `metadata.plugin` 为目标插件 ID；
3. 更新 `agent-map.yaml`：从原 standalone 插件移除该技能、若原插件已无技能则删除该插件条目，并将技能追加到目标插件的 `skills` 列表；
4. 删除已空的 `plugins/<standalone>/` 目录；
5. 运行 `uv run python scripts/plugin-catalog.py --apply`，再运行 `validate.py plugins` 与 `skills-sync --check`。

b) **扩展现有独立插件以吸收更多技能**：
1. 在 `plugins/<plugin>/skills/` 下新增 `skills/<new-skill>/SKILL.md`（或使用 `scripts/new_skill.py <new-skill> --plugin <plugin> --apply`）；
2. 更新 `agent-map.yaml` 中该插件的 `category`、`lifecycle`（例如从 `incubating` 调整为 `active`）与 `skills` 列表；
3. 运行 `uv run python scripts/plugin-catalog.py --apply`，再运行 `validate.py plugins` 与 `skills-sync --check`。

`uv run python scripts/new_skill.py <skill> --standalone --apply` 可直接生成 `plugins/<skill>/` 独立孵化插件骨架并登记到 `agent-map.yaml`。

## 规范条款

### 二、仓库与插件结构

### 2.1 根布局

```text
agent-plugins/
├── .agents/
│   └── plugins.json
├── .claude-plugin/
│   └── marketplace.json
├── plugins/
│   ├── diagram-drawing/
│   ├── dsh-plugin-dev/
│   ├── agent-infra/
│   ├── task-hub/
│   └── <standalone-plugin>/          # 可选：agent-map.yaml 声明的私有独立/孵化插件
├── scripts/
├── tests/
├── docs/
├── agent-map.yaml
├── registry.yaml
├── pyproject.toml
├── uv.lock
└── AGENTS.md
```

**规则 R06：事实源与生成物分离。** `agent-map.yaml` 是插件归属、版本、可见性、描述与发布元数据的唯一事实源。双 Manifest、根 Marketplace 与 `.agents/plugins.json` 均由工具生成，不得手工编辑。

**规则 R07：治理文件私有。** 根 `AGENTS.md`、`agent-map.yaml`、`registry.yaml`、根 `scripts/`、根 `tests/`、`docs/`、`archive/` 与 `skills-output/` 不整体复制进插件或公开导出树。

### 2.2 单插件布局

```text
plugins/<plugin-name>/
├── plugin.json                         # Antigravity Manifest
├── .claude-plugin/
│   └── plugin.json                     # Claude Code Manifest
├── hooks.json                          # Antigravity Hook 入口；按需存在
├── mcp_config.json                     # 插件级 MCP；按需存在
├── hooks/
│   ├── hooks.json                      # Claude Code Hook 入口；按需存在
│   ├── core/                           # 平台无关 Hook 逻辑
│   └── adapters/
│       ├── agy.mjs
│       └── claude.mjs
├── rules/
│   └── AGENTS.md                       # 按需存在
├── skills/
│   ├── _shared/                        # 插件内共享文档与模板
│   └── <skill-name>/
│       ├── SKILL.md
│       ├── scripts/
│       ├── references/
│       ├── assets/
│       └── evals/
├── lib/                                # 插件共享运行库；按需存在
├── tests/
├── README.md
├── CHANGELOG.md
├── LICENSE
└── THIRD_PARTY_NOTICES.md              # 含第三方内容时必需
```

**规则 R08：组件按需存在。** Manifest 只能声明实际存在的组件路径。`skills/_shared/` 只放共享 Markdown、模板与静态资产，不得放置 `SKILL.md`；Python 共享运行库放 `lib/`，由插件自己的 `pyproject.toml` 管理。

**规则 R09：禁止自定义子代理组件。** 插件不得创建 `agents/` 目录或 `agents/*.md`。并行编排统一使用外部 `/subagent-dispatch` 或宿主内置机制，不在插件内定义自定义 subagent。

### 三、双 Manifest 与根登记

### 3.1 Antigravity `plugin.json`

Antigravity 插件根 `plugin.json` 严格允许以下 **10 个顶层字段**：

| 字段 | 必填 | 类型与约束 |
|---|---|---|
| `name` | 是 | 字符串；等于插件目录名；小写 kebab-case；全局唯一 |
| `description` | 是 | 字符串；1–2 句；说明能力与适用对象 |
| `logo` |否 | 插件相对路径；仅 `.png`、`.svg`、`.jpg`、`.jpeg`、`.webp`；目标必须存在 |
| `suggestedPrompts` | 否 | 非空字符串数组；最多 3 条 |
| `displayName` | 否 | 字符串；用于展示 |
| `version` | 是 | 语义化版本字符串 |
| `author` | 否 | 字符串，或仅含 `name`、`url` 的对象 |
| `homepage` | 否 | HTTPS URL |
| `repository` | 否 | HTTPS URL 字符串，或 `{ "type": "git", "url": "https://github.com/example/agent-plugins-public.git" }` |
| `disabled` | 否 | 布尔值；默认 `false` |

**规则 R10：字段白名单硬失败。** 校验器必须拒绝上述 10 个字段之外的任何字段，包括 `visibility`、`category`、`license`、`skills`、`hooks`、`mcpServers` 与自定义生成标记。生成器输出确定性严格 JSON，同时保证结果是合法 JSONC。

### 3.2 Claude Code `.claude-plugin/plugin.json`

Claude Code Manifest 使用最小字段集，并与 Antigravity Manifest 保持 `name`、`version`、`description`、`author`、`homepage`、`repository` 一致。

```json
{
  "name": "diagram-drawing",
  "version": "1.0.0",
  "description": "Generate and validate ER, module, sequence, and use case diagrams.",
  "author": { "name": "x-dc" },
  "homepage": "https://github.com/example/agent-plugins-public",
  "repository": "https://github.com/example/agent-plugins-public.git"
}
```

可选组件字段只能使用以下路径：

| 字段 | 允许值 | 条件 |
|---|---|---|
| `skills` | `./skills` | 通常省略，依赖原生发现 |
| `hooks` | `./hooks/hooks.json` | 仅当 Claude Hook 入口存在 |
| `mcpServers` | `./mcp_config.json` | 仅当插件级 MCP 配置存在 |

**规则 R11：依赖原生发现。** Claude Code 自动发现 `skills/<skill>/SKILL.md`。禁止逐技能 `skills` 数组、`strict: false` 与 `source: "."`。

### 3.3 根市场与 Antigravity 登记

私有完整仓库的 `.claude-plugin/marketplace.json` 包含 `agent-map.yaml` 声明的全部插件（4 个核心基线插件及已登记的私有独立/孵化插件），每个条目必须包含 `name`、`source`、`description`、`version`、`category`、`strict`。`source` 精确为 `./plugins/<name>`，`strict` 固定为 `true`。

```json
{
  "name": "agent-plugins",
  "owner": { "name": "x-dc" },
  "plugins": [
    {
      "name": "diagram-drawing",
      "source": "./plugins/diagram-drawing",
      "description": "Generate and validate ER, module, sequence, and use case diagrams.",
      "version": "1.0.0",
      "category": "drawing",
      "strict": true
    }
  ]
}
```

根 `.agents/plugins.json` 使用 Antigravity 原生结构：

```json
{
  "entries": [
    { "path": "./plugins" }
  ]
}
```

**规则 R12：根登记保持原生。** `.agents/plugins.json` 只使用 `entries` 与相对路径 `./plugins`，不得添加 `schemaVersion`、`generatedBy`、`plugins` 或 `enabled` 等自定义字段。

**规则 R13：启用状态归客户端。** 仓库不直接修改用户 `config.json`。插件启用、停用与市场安装由客户端管理，安装目录名与 Manifest `name` 的解析必须区分。

### 四、技能与图表辅助目录契约

### 4.1 `SKILL.md` Frontmatter

技能 frontmatter 以 agentskills.io 六个核心字段为准：

| 字段 | 必填 | 约束 |
|---|---|---|
| `name` | 是 | 1–64 字符；匹配 `^[a-z0-9]+(-[a-z0-9]+)*$`；等于父目录名；全仓库唯一 |
| `description` | 是 | 不超过 1024 个 Unicode 字符；公开技能不超过 500 字符 |
| `license` | 否 | SPDX 标识；公开技能必须与插件许可证一致 |
| `compatibility` | 否 | 不超过 500 字符；说明运行时、外部二进制与平台限制 |
| `metadata` | 否 | string 到 string 的映射 |
| `allowed-tools` | 否 | 实验性字段；默认不写；使用时记录宿主支持情况 |

**规则 R14：Frontmatter 白名单。** 禁止添加 `version`、`when_to_use`、`whenToUse`、`model`、`context`、`paths`、`hooks`、`argument-hint`、`argumentHint`、`disableModelInvocation` 或 `userInvocable` 等额外顶层字段。

**规则 R15：元数据归属一致。** `metadata.version` 保存技能版本，`metadata.plugin` 必须等于实际插件 ID，`metadata.requires-bins` 与 `metadata.related-skills` 使用逗号分隔字符串。跨插件相关能力只写技能名，不写路径。

**规则 R16：主文档保持精简。** `SKILL.md` 不超过 400 行。详细语法、模板、样例与背景材料放 `references/`。description 按“核心能力 → 英文触发句 → 中文触发句 → 必要边界”组织。

### 4.2 路径与共享内容

**规则 R17：插件内闭合。** Markdown 链接相对当前文件解析，目标必须位于当前插件根内且真实存在。同插件共享文档统一放 `skills/_shared/`；同插件技能可以相对引用，跨插件只允许技能名与依赖声明。

**规则 R18：禁止个人与仓库路径。** 插件内不得出现固定盘符、个人用户名、`/home/<user>/`、WSL UNC 路径、写死的本机服务地址或指向仓库根 `docs/`、`scripts/`、`AGENTS.md` 的引用。

**规则 R19：脚本自行定位。** 脚本使用 `Path(__file__)` 推导技能根与插件根，不依赖调用者当前工作目录。Python 环境统一使用 `uv`，含 Python 的插件提供自己的 `pyproject.toml`，通过 `uv run --project <plugin-root>` 运行。

**规则 R20：图表产物契约稳定。** `diagram` 的现有产物路径保持兼容，默认继续使用 `<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>`。四个辅助目录共享插件内运行库，不得导入私有仓库根脚本。

### 五、组件策略：Hooks 与子代理

### 5.1 自定义子代理

**规则 R21：编排外部化。** 插件不包含 `agents/` 组件。需要并行子任务时，由外部 `/grok-dispatch` 或宿主内置 subagent 机制承担；技能只描述任务流程与验收条件。

### 5.2 跨平台 Hooks：Core + Thin Adapters

Hook 架构固定为平台无关核心加双端薄适配器：

```text
hooks/core/       # 规范化输入、策略判断、规范化输出
hooks/adapters/agy.mjs
hooks/adapters/claude.mjs
hooks.json                    # Antigravity 根入口
hooks/hooks.json              # Claude Code 入口
```

**规则 R22：通用事件白名单。** Hook 只允许以下 4 个跨平台通用生命周期事件：

| 事件 | Matcher | 典型用途 |
|---|---|---|
| `SessionStart` | 无 | 注入 CLI、MCP 与工作区状态 |
| `PreToolUse` | 工具名 | 危险操作、路径、参数与凭据守卫 |
| `PostToolUse` | 工具名 | 图表语法、格式与产物校验 |
| `Stop` | 无 | 检查任务完成条件，必要时要求继续 |

**规则 R23：禁用单平台事件。** `PreInvocation`、`PostInvocation`、`PreCompact`、`SubagentStop` 以及任何未列入白名单的事件均不得写入插件 Hook 配置。

### 5.3 规范化 Core 契约

Core 接收规范化 JSON：

```json
{
  "event": "PreToolUse",
  "tool_name": "write_file",
  "tool_args": { "path": "diagrams/example.mmd" },
  "file_path": "diagrams/example.mmd",
  "workspace_root": "E:/workspace"
}
```

Core 返回规范化决策：

```json
{
  "action": "deny",
  "message": "输出目录不符合图表产物规范。"
}
```

`action` 仅允许 `allow`、`deny`、`continue`：

- `allow`：允许执行，不附加消息。
- `deny`：阻断当前工具调用或结束条件。
- `continue`：允许继续，并携带提示、校验结果或补充上下文。

**规则 R24：Core 保持平台无关。** Core 不得读取 Antigravity 或 Claude Code 私有字段，不得直接输出宿主专用 JSON。宿主事件、工具参数与上下文由 Adapter 归一化；Core 只处理统一 Schema。

**规则 R25：Core 失败策略明确。** 输入解析失败或 Core 异常时，Adapter 必须返回 `continue` 与一条不含秘密的诊断消息，避免 Hook 自身使主流程失效。策略层产生的 `deny` 不得被异常兜底覆盖。

### 5.4 Antigravity Adapter

Antigravity 根 `hooks.json` 调用 `hooks/adapters/agy.mjs`。Adapter 将 Core 决策转换为 Antigravity protojson，并始终以退出码 `0` 结束。

| Core 决策 | Antigravity 输出 |
|---|---|
| `allow` | `{}` |
| `deny` | `{"decision":"deny","reason":"输出目录不符合图表产物规范。"}` |
| `continue` | 按事件使用 `{"decision":"continue","reason":"继续完成图表校验。"}` 或 `{"injectSteps":[{"systemMessage":"CLI 检查完成。"}]}` |

**规则 R26：Antigravity 协议。** Adapter 必须输出 camelCase protojson 字段 `decision`、`reason`、`injectSteps`、`systemMessage`。禁止输出 snake_case、未知键或非零退出码；写入 stdout 的内容必须是单个合法 JSON 对象。

### 5.5 Claude Code Adapter

Claude Code `hooks/hooks.json` 调用 `hooks/adapters/claude.mjs`。阻断使用退出码 `2` 并将原因写入 stderr；上下文注入使用标准 Hook JSON 的 `additionalContext`。

| Core 决策 | Claude Code 行为 |
|---|---|
| `allow` | 退出码 `0`，无附加输出 |
| `deny` | 退出码 `2`，stderr 输出阻断原因 |
| `continue` | 退出码 `0`；需要上下文时输出含 `additionalContext` 的 Hook JSON |

**规则 R27：Claude Code 协议。** Adapter 必须使用 Claude Code 当前事件对应的 `hookSpecificOutput.hookEventName`。`SessionStart` 的上下文放入 `hookSpecificOutput.additionalContext`；阻断原因不得同时伪装成成功上下文。

### 5.6 Hook 执行约束

**规则 R28：入口路径正确。** Antigravity 原生插件只从插件根 `hooks.json` 加载；Claude Code 从 `hooks/hooks.json` 加载。两个入口共享同一 Core，禁止复制策略逻辑。

**规则 R29：轻量且只读。** `SessionStart` 探针目标耗时小于 1 秒，仅报告缺失或异常项。Hook 默认只读，不安装依赖、不修改用户全局配置、不打印秘密值。

**规则 R30：工具匹配最小化。** `PreToolUse` 与 `PostToolUse` 只匹配必要工具，例如 `write_file`、`edit_file`、`run_command`。图表文件校验只针对 `.mmd`、`.puml`、`.d2` 及实际支持的产物类型。

**规则 R31：双端实测。** 每个启用的 Hook 事件必须分别在 Antigravity 与 Claude Code 中验证允许、阻断、上下文注入和异常输入四条路径。未通过验证的 Hook 不得声明为双端兼容。

### 六、MCP 与 CLI 策略

### 6.1 保留的 3 个 MCP

| MCP | 管理方式 | 约束 |
|---|---|---|
| `codegraph` | 暂时保留在全局声明式配置 `mcp-apply.py` | `stdio`；命令固定为 `codegraph serve --mcp`；未来由技能或插件挂载 |
| `context7` | 官方 Marketplace 插件 | 不创建自定义包装、不复制实现、不写入自定义插件 Manifest |
| `exp-contract-ledger` | `exp-contract` 插件级只读 MCP | `scope: plugin`、`plugin: exp-contract`、`transport: stdio`、`managed: false`；仅做声明与安全性校验，不进入 `mcp-apply.py` 的 Grok/Claude 全局配置分发集合 |

**规则 R32：MCP 数量冻结。** 当前只保留 `codegraph`、`context7` 与 `exp-contract-ledger`。`exp-contract-ledger` 为 `exp-contract` 插件级只读 stdio MCP，仅做声明与安全性校验，不进入全机受控分发。`keenable`、`vision`、`browser`、`zai-web-search`、`zai-vision`、会话级 `github` 与 `tasks` 全部退役，不得写入事实源、生成配置或更新监控清单。

**规则 R33：`codegraph` 暂缓插件化。** `codegraph` 在 `agent-map.yaml` 中标记为全局临时保留，不绑定当前 4 个核心插件及独立/孵化插件。未来挂载时必须同时更新事实源、`mcp-apply.py`、插件级配置与健康检查。

**规则 R34：`context7` 官方管理。** `context7` 只通过官方 Marketplace 插件安装和更新。仓库不提供自定义 `mcp_config.json`、`.mcp.json`、镜像包或替代端点。

### 6.2 未来插件级 MCP 规则

插件级 MCP 使用 `mcp_config.json`，Claude Code 使用 `.mcp.json` 或 Manifest 引用该文件。两者必须表达同一服务集合。

**规则 R35：传输与字段。** 未来插件 MCP 只允许 `stdio` 与 `streamable-http`。禁止 SSE、`type: "sse"`、`transport: "sse"`、`serverUrl` 与 `/sse` 端点。stdio 只允许 `command`、`args`、`env`；Streamable HTTP 只允许 `url`。

**规则 R36：秘密与命名。** 插件级配置不得包含明文凭据或认证 `headers`。秘密值只允许 `${ENV_VAR}` 引用。服务名必须使用 `<plugin-id>-<server>` 前缀，例如 `diagram-drawing-renderer`。

### 6.3 保留的 10 个 CLI

CLI 统一由 `registry.yaml` 声明式管理，由 `doctor` 检查安装、版本与最小可用性。

| CLI | 最低检查 |
|---|---|
| `uv` | `uv --version` |
| `node` | `node --version` |
| `git` | `git --version` |
| `gh` | `gh --version` 与认证状态 |
| `mmdc` | `mmdc --version` |
| `graph-easy` | `graph-easy --version` |
| `codegraph` | `codegraph --version` 与 `serve --mcp` 可启动性 |
| `grok` | `grok --version` 或宿主等价命令 |
| `codex` | `codex --version` |
| `claude` | `claude --version` |

**规则 R37：CLI 数量冻结。** 当前只保留 `uv`、`node`、`git`、`gh`、`mmdc`、`graph-easy`、`codegraph`、`grok`、`codex`、`claude` 这 10 个 CLI。

**规则 R38：移除旧 CLI。** `keenable`、`lark-cli`、`dsh`、`orca-ide`、`zcode`、`xelatex`、`officecli` 与 `mysql` 从活跃注册表移除，不得作为迁移验收依赖。

**规则 R39：声明式健康检查。** `registry.yaml` 只保存私有健康断言，不复制插件归属事实。`doctor` 必须支持只读检查、缺失项报告与 JSON 输出，不得自动安装、升级或修改全局环境。

### 七、统一更新聚合器（Mode 1）

### 7.1 形态与边界

扩展现有 `scripts/skill-update-check.py` 为多源只读更新聚合器。除写入本地 `state.json` 外，聚合器不修改被监控仓库、包索引、MCP 服务或网页。

**规则 R40：Mode 1 固定。** 更新聚合采用“本地 CLI + `state.json` 状态账本”模式，不引入常驻服务、Docker 监控栈或自动推送。

### 7.2 五类监控源

| 监控源 | 首选采集方式 | 回退方式 |
|---|---|---|
| GitHub 仓库 | `releases.atom` | `commits/<branch>.atom` |
| MCP Server | npm registry、PyPI JSON、远程 endpoint 健康检查 | 当前已安装版本与本地配置比对 |
| 外部 SKILL | `npx skills check` | `skills-check`、锁定仓库 GitHub Atom |
| 外部 Plugin | 远程 `marketplace.json`、`plugin.json` 条件 GET | `ETag` / `If-None-Match` |
| Web 与期刊通知 | RSS/Atom | 条件 HTTP + CSS selector 规范化文本 SHA-256 diff |

**规则 R41：GitHub 限流绕过。** GitHub 仓库更新优先读取 `releases.atom` 与 `commits/*.atom`，不得把匿名 REST API 作为默认通道，以避开 60 次/小时限制。

**规则 R42：网页监测抗噪。** RSS/Atom 不可用时，使用条件 HTTP 请求与 CSS selector 提取公告区域，对规范化文本计算 SHA-256。不得直接对包含时间戳、广告或导航的全页 HTML 计算哈希。

### 7.3 `state.json` 账本

```json
{
  "schema_version": 1,
  "sources": {
    "github:owner/repo": {
      "version": "1.2.3",
      "etag": "\"example-etag\"",
      "hash": "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
      "checked_at": "2026-12-14T08:00:00+08:00"
    },
    "web:nau-notices": {
      "version": null,
      "etag": "\"example-etag\"",
      "hash": "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
      "checked_at": "2026-12-14T08:00:00+08:00"
    }
  }
}
```

**规则 R43：状态字段完整。** 每个监控源必须持久化 `version`、`etag`、`hash` 与 `checked_at`，不适用字段使用 `null`。状态文件写入采用原子替换，损坏时备份后重建，不得静默丢弃历史状态。

### 7.4 输出契约

```powershell
uv run python scripts/skill-update-check.py --only-changed --format markdown
uv run python scripts/skill-update-check.py --only-changed --format json
uv run python scripts/skill-update-check.py --no-network
```

**规则 R44：只输出变更。** `--only-changed` 仅输出版本、ETag 或规范化内容哈希发生变化的来源，并保留未变化来源的状态更新时间。Markdown 面向人工阅读，JSON 面向自动化消费。

**规则 R45：错误分级。** 单源失败不得中断其他来源；输出必须区分 `updated`、`unchanged`、`error` 与 `skipped`。离线模式不得发起网络请求。

**规则 R46：秘密安全。** 聚合器只输出服务名、版本、状态与公开 URL，不输出 Token、Cookie、认证头、环境变量值或私有 endpoint 凭据。

### 八、选择性公开导出

### 8.1 导出边界

私有完整 Monorepo 保留全部核心插件、已登记的私有独立/孵化插件与治理工具。`scripts/export-public.py` 只导出 `visibility: public` 的插件，并重新生成过滤后的 `.claude-plugin/marketplace.json`，发布到独立公开仓库；私有插件集合从 `agent-map.yaml` 动态推导（`visibility != "public"`）。

当前公开集合精确为：

- 1 个插件：`diagram-drawing`。
- 1 个技能：`diagram`。
- 4 个辅助目录：`diagram-er`、`diagram-module`、`diagram-sequence`、`diagram-usecase`。

**规则 R47：公开集合动态聚合。** `export-public.py` 按 `agent-map.yaml` 中所有 `visibility: public`（且 `lifecycle: active`）的插件动态聚合导出到同一公开市场仓库（当前默认公开插件为 `diagram-drawing`）；全部 `visibility: private` 插件（当前 6 个：3 个核心私有插件 + 3 个独立孵化插件，含 `incubating` / `retiring`）及全部 27 个退役技能不得进入公开树。

**规则 R48：公开 Marketplace 过滤。** 公开仓库的 `.claude-plugin/marketplace.json` 仅包含已导出的 `visibility: public` 插件条目，每个条目 `source` 保持 `./plugins/<name>`，`strict` 保持 `true`。不得复制私有根市场清单。

**规则 R49：完整插件导出。** 导出以插件为最小单位，必须包含 `diagram`、四个辅助目录、共享文档、运行库、测试、静态资产、许可证与第三方声明。不得导出断链的技能子集。

### 8.2 排除与门禁

公开树禁止包含私有插件、退役技能、根治理文件、`archive/`、`skills-output/`、`.git/`、`.env*`、虚拟环境、缓存、模型权重、个人配置、本地数据库、符号链接与 junction。

**规则 R50：秘密与路径扫描。** 导出前必须扫描 API key、私钥、Bearer Token、Cookie、密码赋值、高熵字符串、个人用户名、固定盘符、WSL UNC、私有 IP、内部域名与私有 Git 远端。

**规则 R51：依赖闭包。** 公开插件只能依赖公开技能、公开资产与允许公开分发的运行时。引用私有技能、私有 MCP 或私有仓库路径时立即阻断。

**规则 R52：全新公开历史。** 公开仓库只接受导出树提交，禁止复制私有 `.git` 或从私有历史派生公开仓库。源码修正回私有 Monorepo 后重新导出。

**规则 R53：发布动作分离。** `export-public.py` 默认只生成文件树。推送公开仓库、打标签与发布 Release 必须单独获得用户批准。

### 8.3 导出命令

```powershell
uv run python scripts/export-public.py --check
uv run python scripts/export-public.py --dry-run
uv run python scripts/export-public.py --output .dist/public
uv run python scripts/export-public.py --output .dist/public --commit <approved-commit>
```

**规则 R54：确定性与隔离验证。** 导出必须基于干净工作树与明确 commit，生成确定性文件清单和 SHA-256。隔离目录中必须完成依赖安装、公开测试、四类图表最小样例、链接检查与双端真实加载验证。

### 九、工具链与验收

### 9.1 必要工具改造

**规则 R55：目录与事实源联动。** `plugin-catalog.py`、`skills-sync`、`mcp-apply.py`、`validate.py`、`assets-doctor`、`new_skill.py`、`check_triggers.py`、`snapshot.py`、`skillctl`、`skill-doctor.mjs` 与 `family-apply.py` 必须从 `plugins/<plugin>/skills/<skill>` 解析路径，并以 `agent-map.yaml` 为唯一归属来源。`family-apply.py` 仅保留为 Lean v2 历史族群标记清理与契约检查的遗留助手：默认 dry-run 检查 `metadata.family` / `metadata.role` / `metadata.load-mode` / `disable-model-invocation` 与 `agents/openai.yaml` 残留，`--apply` 仅清理遗留标记，不再生成或维护旧版技能软链农场；技能布局的物化与漂移校验以 `skills-sync` 为准。

**规则 R56：生成范围固定。** `plugin-catalog.py` 按 `agent-map.yaml` 为全部已登记插件生成 Antigravity Manifest、Claude Code Manifest、私有根 Marketplace 与 `.agents/plugins.json`。`--check` 逐字节比较，`--apply` 只写生成物。

**规则 R57：MCP 与 CLI 配置生成。** `mcp-apply.py` 保留 `codegraph` 的全局临时配置，校验但不分发 `exp-contract-ledger` 插件级只读 stdio 声明，不为 `context7` 生成自定义包装。`registry.yaml` 与 `doctor` 覆盖且仅覆盖 10 个保留 CLI。

### 9.2 标准验收命令

```powershell
uv run python scripts/plugin-catalog.py --check
uv run python scripts/skills-sync --check
uv run python scripts/mcp-apply.py --check
uv run python scripts/validate.py plugins
uv run python scripts/assets-doctor --check --offline
uv run python scripts/doctor --check --format json
uv run python scripts/skill-update-check.py --no-network
uv run python scripts/export-public.py --check
uv run python scripts/exp-contract-gate.py --staged
uv run pytest
```

`githooks/pre-commit` 执行 6 步门禁：`plugin-catalog.py --check`、`validate.py plugins`、`skills-sync --check`、`mcp-apply.py --check`、`pytest` 与 `exp-contract-gate.py --staged`（暂存区明文密钥扫描、`prereg`/`prereg.frozen.json` 哈希同步与 `canonical` 快照校验；无相关文件时明确跳过）。

**规则 R58：全绿后交付。** 上述命令全部通过，全部已登记插件（至少包含 4 个核心插件）在 Claude Code 与 Antigravity 中完成真实发现和加载，4 个通用 Hook 事件完成双端验证，公开导出完成隔离验证后，才算完成插件化迁移。

### 十、提交前检查清单

### 10.1 范围与目录

- [ ] 核心基线精确保留 4 个核心插件、5 个核心技能、4 个图表辅助目录。
- [ ] 额外插件仅允许声明为 `visibility: private` 的独立/孵化插件，并在 `agent-map.yaml` 中登记；`lifecycle` 仅取 `incubating | active | retiring`（缺省 `active`），`incubating` 与 `retiring` 必须为 `private`。
- [ ] 每个已登记插件目录存在且至少含 1 个技能；活跃技能名全局唯一并与退役集合零重叠；`metadata.plugin == plugin_id`；插件 ID 与技能名均无 `dc-` 前缀。
- [ ] `agent-map.yaml` 中所有 `visibility: public` 插件均为 `lifecycle: active` 且通过 R47 公开集合检查。
- [ ] `plugins/` 下不存在未登记插件目录（磁盘与 `agent-map.yaml` 一致）。
- [ ] 插件名称均不使用 `dc-` 前缀。
- [ ] `diagram` 仅包含 `diagram-er`、`diagram-module`、`diagram-sequence`、`diagram-usecase`。
- [ ] `diagram-ers`、`diagram-draft`、`drawio-xml`、`unified-gateway`、`agent-balances` 已退役。
- [ ] 27 个退役技能与 2 个退役图表辅助目录全部排除在迁移、统计、市场与导出之外。
- [ ] 插件内没有 `agents/` 目录或 `agents/*.md`。

### 10.2 Manifest 与 Hooks

- [ ] Antigravity `plugin.json` 仅含 10 个合法字段。
- [ ] Claude Code Manifest 与 Antigravity Manifest 的名称、版本、描述一致。
- [ ] 根 Marketplace 包含 `agent-map.yaml` 声明的全部插件（含 4 个核心插件与已登记的私有独立/孵化插件），`source: "./plugins/<name>"`，`strict: true`。
- [ ] `.agents/plugins.json` 使用 `entries[].path: "./plugins"`。
- [ ] Hook 仅使用 `SessionStart`、`PreToolUse`、`PostToolUse`、`Stop`。
- [ ] Core 只处理规范化 JSON，Adapter 分别输出 Antigravity 与 Claude Code 协议。
- [ ] Antigravity Adapter 退出码为 `0`，Claude Code 阻断退出码为 `2`。

### 10.3 MCP、CLI 与更新聚合

- [ ] 仅保留 `codegraph`、`context7` 与 `exp-contract-ledger` 三个 MCP。
- [ ] `codegraph` 暂由 `mcp-apply.py` 全局声明式管理。
- [ ] `context7` 由官方 Marketplace 插件管理。
- [ ] `exp-contract-ledger` 为 `exp-contract` 插件级只读 stdio MCP，仅做声明与安全性校验，不进入全局分发。
- [ ] 插件级 MCP 无 SSE，秘密仅使用 `${ENV_VAR}`，服务名使用 `<plugin-id>-<server>`。
- [ ] `registry.yaml` 与 `doctor` 精确覆盖 10 个保留 CLI。
- [ ] 更新聚合器覆盖五类来源，使用 `state.json`，支持 `--only-changed` Markdown/JSON。

### 10.4 公开导出

- [ ] 公开集合精确为 1 个插件、1 个技能、4 个辅助目录。
- [ ] 公开 Marketplace 仅包含 `visibility: public` 插件。
- [ ] 导出树无私有插件、退役技能、治理文件、秘密、个人路径、缓存、权重或链接。
- [ ] 公开仓库使用全新历史，发布动作单独审批。

### 十一、规范依据与维护

本文最终范围由用户于 2026-12-14 确认，并参考以下只读资料：

- `research-hooks-subagents-updater.md`：双端 Hook 协议、子代理边界与聚合更新技术方案。
- Antigravity 内置 `plugin/SKILL.md`：插件生命周期、Manifest 字段与组件加载约束。
- Antigravity 内置 `agy-customizations/docs/plugins.md`：插件目录、根 `hooks.json`、`mcp_config.json` 与启用状态规则。

**规则 R59：变更同步。** 修改插件数量、技能归属、公开集合、Hook 事件、MCP 或 CLI 清单时，必须同步更新本文、`agent-map.yaml`、`registry.yaml`、生成器与验收测试。

**规则 R60：宿主 Schema 复验。** Antigravity 或 Claude Code 升级后，必须重新验证 Manifest、Hook 与 MCP 加载行为；本文未完成宿主实测的能力不得宣称为兼容。

## 正反例与边界

- 正例：每个活跃技能唯一归属 `plugins/<plugin>/skills/<skill>/SKILL.md`，Manifest 由生成器产出且 `--check` 零漂移。
- 反例：在仓库根平铺技能、保留已退役的 `diagram-ers`/`diagram-draft`/`drawio-xml`、在插件内创建 `agents/` 或使用 `dc-` 前缀。
- 边界：插件内引用保持闭合；跨插件只写技能名与依赖声明，根治理文件不进入插件或公开导出树。

## 合规与后果

- 违反任一规则时，`plugin-catalog.py --check`、`validate.py plugins`、`skills-sync --check`、`mcp-apply.py --check` 或 `pytest` 在提交门禁阻断。
- 本文状态为 `adr`，核心条款锁定；后续推翻须新建文档并将本文标为 `superseded`（双向互链）。

## 否决项

- 否决自定义子代理组件（`agents/`）、单平台 Hook 事件、SSE MCP、逐技能 `skills` 数组与自定义 `context7` 包装。
- 否决保留退役技能或辅助目录、保留 `dc-` 前缀，以及绕过事实源手工修改生成物。

## 待确认

- 无（已于 2026-12-14 定稿冻结）。宿主升级后的兼容复验与字段清单变更按 R59/R60 执行并同步事实源。
