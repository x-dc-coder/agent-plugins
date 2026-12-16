# 插件技能编写规范（Lean v2）

> 状态：adr · 日期：2026-12-15 · Scope：skill
> 取代：[0002-skill-authoring-rules.md](./0002-skill-authoring-rules.md)（原文已标记 superseded，历史规则与审查背景保留在该文）

## 适用范围与背景

本规范约束 `plugins/<plugin>/skills/<skill>/` 下所有活跃技能的创建与修改，包括 `SKILL.md` frontmatter、目录布局、插件内链接、脚本环境、依赖声明、测试与退役边界。总标准见 [0001-plugin-cross-platform-standard.md](./0001-plugin-cross-platform-standard.md)（R03/R04/R05/R08/R09/R14–R20）；插件与技能的生命周期管理见 [0008-plugin-skill-management.md](./0008-plugin-skill-management.md)；产物输出路径见 [0011-plugin-output-convention.md](./0011-plugin-output-convention.md)。本规范不管辖插件 Manifest 字段与 Hook 协议细节，也不管辖资产巡检与公开导出命令。

背景：Lean v2 将活跃技能统一收拢到插件目录，宿主仅从 `SKILL.md` frontmatter 读取元数据；跨客户端可移植、公开导出可隔离与插件自包含都依赖同一套硬性编写约束。以下条款均以当前仓库的 `scripts/validate.py`、`scripts/skills-sync`、`scripts/assets-doctor` 与 `scripts/export-public.py` 校验口径为准。

## 规范条款

**A-01 目录归属。** 每个活跃技能必须且只能有一个 `SKILL.md`，路径固定为 `plugins/<plugin>/skills/<skill>/SKILL.md`，且 `<skill>` 必须等于 frontmatter `name` 并登记在 `agent-map.yaml` 的 `plugins.<plugin>.skills` 中。禁止在仓库根、其他子目录或 `plugins/` 之外创建技能目录，禁止同一技能在多个插件中保留副本。原因：`skills-sync`、`validate.py` 与 `plugin-catalog.py` 只按该路径解析唯一事实源。

**A-02 frontmatter 白名单。** `SKILL.md` 必须以 YAML frontmatter 开头，顶层只允许 `name`、`description`、`license`、`compatibility`、`metadata`、`allowed-tools` 六个字段。禁止添加 `when_to_use`、`whenToUse`、`model`、`context`、`paths`、`hooks`、`argument-hint`、`argumentHint`、`disableModelInvocation`、`userInvocable` 等额外顶层字段；`name` 必须匹配 `^[a-z0-9]+(?:-[a-z0-9]+)*$`、长度不超过 64 且等于父目录名。原因：这些额外字段不在 agentskills 开放标准内，跨宿主失效且会被 R14 拦截。

**A-03 metadata 契约。** `metadata` 必须是 string→string 映射：`metadata.plugin` 必须等于技能所属插件 ID，`metadata.version` 必须为非空版本字符串；`metadata.requires-bins` 与 `metadata.related-skills` 使用逗号分隔字符串；跨插件相关能力只写技能名，不写路径。禁止写入旧式分组或加载控制元数据键，`skills-sync` 与 `assets-doctor` 会按 Lean v2 规则拒绝。原因：元数据只表达插件归属与能力声明，避免第二套控制面漂移。

**A-04 description 约束。** `description` 必填且非空；`visibility: public` 的插件技能不超过 500 个 Unicode 字符，其他插件技能不超过 1024 个字符。内容按“核心能力 → 英文触发句 → 中文触发句 → 必要边界”组织，并必须写明触发场景。禁止只写能力描述而省略触发条件，禁止用无关关键词堆叠。原因：宿主清单预算有限且公开导出直接暴露 description，触发信息与体积必须同时受控。

**A-05 主文档精简。** `SKILL.md` 不超过 400 行；详细语法、模板、样例与背景材料必须放入同级 `references/` 子目录，并在正文用相对链接指向。原因：正文按需读取，超过行数门禁会被 `validate.py` 判错，过长正文还会放大命中后的上下文成本。

**A-06 插件内闭合。** `SKILL.md` 与插件内 Markdown 中提及插件内文件或目录时，必须写成相对当前文件解析的 Markdown 链接，目标必须真实存在并位于当前插件根内。同插件共享文档统一放在 `skills/_shared/`（该目录不得包含 `SKILL.md`）；同插件技能可相对引用，跨插件只允许写技能名与依赖声明；Python 共享运行库放在插件 `lib/`，由插件自己的 `pyproject.toml` 管理。原因：R17 强制插件闭合，保证导出与复制插件树后链接不断裂。

**A-07 禁止个人与仓库路径。** 插件内 Markdown、配置与脚本禁止出现固定盘符、个人用户名、`/home/<user>/`、WSL UNC 路径、写死的本机服务地址，以及指向仓库根 `docs/`、`scripts/`、`AGENTS.md` 的引用。原因：R18 扫描与公开导出 R50/R51 会阻断这些内容，且它们在其他机器与公开树中不可用。

**A-08 脚本自定位与运行环境。** 插件脚本必须用 `Path(__file__)` 推导技能根与插件根，不依赖调用者当前工作目录；Python 依赖由插件根 `pyproject.toml`（与 `uv.lock`）声明，统一通过 `uv run --project <plugin-root>` 运行；禁止在技能目录内单独安装依赖或创建虚拟环境，禁止导入仓库根私有脚本。原因：插件必须可独立导出与运行，且符合 R19。

**A-09 禁止自定义子代理。** 插件内禁止创建 `agents/` 目录、`agents/*.md` 或 `agents/openai.yaml`。需要并行子任务时使用外部 `/subagent-dispatch` 或宿主内置机制，技能只描述流程与验收条件。原因：R09/R21 禁止自定义子代理组件，避免跨宿主加载差异与隐藏的常驻上下文。

**A-10 退役集合冻结。** 禁止创建、登记或复用 27 个退役技能名、2 个退役图表辅助目录名以及任何已退役图表能力；`plugins/` 树中不得出现任何退役目录。原因：R04/R05 冻结退役集合，防止回潮进入清单、健康统计与公开导出。

**A-11 图表辅助目录。** `diagram-drawing` 的 `skills/diagram/scripts/` 下只允许 `diagram-er`、`diagram-module`、`diagram-sequence`、`diagram-usecase` 四个辅助目录；这些目录不得包含 `SKILL.md`，不得登记为独立技能；导出 `diagram` 时必须完整包含四个目录。原因：R03/R20/R49 将辅助脚本目录与技能身份分离。

**A-12 生成物禁手改。** 禁止手工编辑 `plugins/<plugin>/plugin.json`、`plugins/<plugin>/.claude-plugin/plugin.json`、根 `.claude-plugin/marketplace.json` 与 `.agents/plugins.json`；修改 `agent-map.yaml` 后必须运行 `uv run python scripts/plugin-catalog.py --apply` 重新生成，提交前用 `--check` 验证零漂移。原因：R06/R56 规定事实源与生成物分离。

**A-13 测试与外部依赖。** 含 Python 的插件必须维护可运行的 pytest 测试，新增或修改行为必须同时新增或更新测试；CLI 至少覆盖 `--help` 退出 0 以及正常与边界输入。外部二进制依赖必须在 `metadata.requires-bins` 声明并在 `compatibility` 或正文说明运行条件；二进制缺失时必须给出可读错误与安装提示，不得只抛出未处理的 `FileNotFoundError`。原因：当前仓库以 `uv run pytest` 与插件测试作为回归门禁，外部依赖由 `doctor`、`assets-doctor` 与插件自身共同约束。

**A-14 许可证一致性。** 公开插件（`diagram-drawing`）的技能必须声明 `license` 且与插件根 `LICENSE` 一致；私有插件技能使用 `license` 时不得与所属插件许可证冲突。原因：公开导出会携带技能文件，许可证信息必须一致可审计。

## 正反例与边界

```yaml
# ✅ 合规：六字段白名单，metadata 完整
---
name: diagram
description: >-
  图表生成统一入口：根据 SQL DDL 或 JSON 输入生成单表 ER 图、功能模块图、时序图与用例图。
  Use when generating ER, module, sequence, or use case diagrams. 当用户需要 ER 图/模块图/时序图/用例图时使用。
license: MIT
compatibility: Requires Python >= 3.11 via uv; sequence rendering requires mmdc.
metadata:
  plugin: diagram-drawing
  version: "1.0.0"
  requires-bins: "uv, mmdc"
  related-skills: ""
---
```

```yaml
# ❌ 违规：额外顶层字段、缺 metadata.plugin、description 为空
---
name: my-skill
when_to_use: 用户提到图表时触发
description: ""
---

# ❌ 违规：在插件内嵌套 subagent
plugins/task-hub/agents/reviewer.md

# ✅ 合规：同插件内相对链接，目标位于插件根内
[共享约定](../_shared/conventions.md)

# ❌ 违规：越出插件根或指向仓库根治理文件
[agent-map](../../../agent-map.yaml)
```

合法边界：

- 同插件技能之间引用共享文档或另一技能的相对路径是合法的，只要解析后仍在当前插件根内且目标存在；跨插件只写技能名或依赖声明，不写相对路径。
- 机器路径、命令参数、输出规范条款号保持内联代码，不做 Markdown 链接；只有仓库/插件内真实文件与目录写成链接。
- `skills/_shared/` 可放 Markdown、模板与静态资产，但不含 `SKILL.md`；共享 Python 放插件 `lib/`，不放 `skills/_shared/`。
- 私有插件可以省略 `compatibility`；公开插件的技能许可证必须与插件根一致。

## 合规与后果

- **收益与代价**：获得跨宿主可移植的 frontmatter、插件自包含的导出能力与统一的校验门禁；代价是不能使用客户端私有调用字段、不能在插件内定义子代理，且共享文档与脚本必须放在插件自有目录中。
- **校验与暴露方式**：`uv run python scripts/plugin-catalog.py --check`、`uv run python scripts/skills-sync --check`、`uv run python scripts/validate.py plugins`、`uv run python scripts/assets-doctor --check --offline` 与 `uv run pytest` 在提交门禁（`githooks/pre-commit`）中依次执行。R14/R15/R16/R17/R18 违规使 `validate.py plugins` 退出 1；`skills-sync --check` 对布局、frontmatter 与退役目录违规退出 1；`assets-doctor` 对严重契约违规以 crit 退出 2；`export-public.py --check` 在公开树泄露私有内容、秘密或个人路径时退出 1。
- **重评条件**：当 agentskills 开放标准新增或废弃 frontmatter 字段、宿主加载器改变技能发现/字段校验行为、插件需要跨插件共享运行库、或仓库调整核心插件与公开导出集合时，重新评估本规范并同步 `validate.py`、`skills-sync`、`assets-doctor` 与测试；条款变更须遵循 ADR 冻结纪律，推翻须新建文档并互标 `superseded`。

## 否决项

- 在仓库根或其他目录平铺技能目录 | 违反唯一事实源与插件布局，工具链无法解析
- 使用非白名单 frontmatter 字段或客户端私有调用键 | 跨宿主失效且被 R14 拒绝
- 将详细模板与长文全部塞入 `SKILL.md` | 超过 400 行门禁并放大按需读取成本
- 在插件内创建 `agents/` 或 `agents/*.md` | 违反 R09/R21，破坏插件组件最小化
- 在插件内引用仓库根 `docs/`、`scripts/`、个人路径或固定盘符 | 被 R18/R50/R51 阻断且无法公开导出
- 复活 27 个退役技能或退役图表辅助目录 | 违反 R04/R05 冻结集合
- 手工修改生成的双端 Manifest 或根登记 | 违反 R06/R56，`--check` 立即漂移

## 待确认

- 无（已于 2026-12-15 定稿冻结）。
