# 插件技能管理规范（Lean v2）

> 状态：adr · 日期：2026-12-15 · Scope：skill
> 取代：[0003-skill-management.md](./0003-skill-management.md)（原文已标记 superseded，历史管理方案与演进记录保留在该文）

## 适用范围与背景

本规范约束 Lean v2 仓库中活跃插件与技能的登记、生成、生命周期演进与分发校验，核心文件为 `agent-map.yaml`、`registry.yaml`、`scripts/plugin-catalog.py`、`scripts/skills-sync`、`scripts/new_skill.py` 与根 `scripts/`。技能编写语法见 [0007-plugin-skill-authoring.md](./0007-plugin-skill-authoring.md)；插件跨端 Manifest 与 Hook 约束见 [0001-plugin-cross-platform-standard.md](./0001-plugin-cross-platform-standard.md)；资产巡检与公开导出见 [0009-governance-plugin-assets.md](./0009-governance-plugin-assets.md)。

当前工作树事实：`agent-map.yaml` 登记 6 个插件（4 个核心插件 + `grok-dispatch`、`wp-formatter` 两个私有独立孵化插件）与 7 个活跃技能；`retired` 冻结 27 个退役技能，`retired_diagram_helpers` 冻结 2 个退役辅助目录；当前清单没有 `agents:` 分发矩阵，`skills-sync` 默认只做只读布局校验；`plugin-catalog.py` 为全部已登记插件生成双端 Manifest、根 Marketplace 与 `.agents/plugins.json`。

## 规范条款

**M-01 单一事实源。** 插件归属、版本、可见性、生命周期、描述、作者、主页、仓库地址、技能列表与辅助目录必须只在 `agent-map.yaml` 的 `plugins:` 中声明；禁止在 `registry.yaml`、Manifest 或脚本中复制插件归属事实。`plugins/` 下每个子目录必须与 `agent-map.yaml` 登记一致，每个已登记插件至少包含 1 个技能目录，技能名全局唯一，且技能 `SKILL.md` 的 `metadata.plugin` 必须等于所属插件 ID。原因：R01/R06/R15/R56 要求磁盘、声明与生成物同源。

**M-02 核心基线固定。** 以下 4 个核心插件与 5 个核心技能必须始终存在且归属正确：`diagram-drawing`（`diagram`，并含 4 个图表辅助目录）、`dsh-plugin-dev`（`dsh-plugin-troubleshooting`、`dsh-ui-optimization`）、`agent-infra`（`agent-infra`）、`task-hub`（`task-hub`）。`agent-map.yaml` 可额外声明私有独立/孵化插件，但必须满足 R01：`lifecycle` 缺省为 `active`，`incubating` 与 `retiring` 只能为 `private`，每个插件至少 1 个技能。原因：核心基线是公开导出与双端兼容的最小不变量。

**M-03 可见性约束。** `visibility` 仅取 `public` 或 `private`，缺省为 `private`；`visibility: public` 的插件集合必须精确为 `diagram-drawing`。所有额外独立/孵化插件必须为 `private`，禁止将 `incubating` 或 `retiring` 插件设为 `public`。原因：R47/R48 要求公开导出集合精确且可审计。

**M-04 生命周期取值。** 插件可声明 `lifecycle`，合法值为 `incubating`、`active`、`retiring`，缺省为 `active`。`incubating` 表示独立孵化中的单技能或多技能插件；`retiring` 表示停用中、待归档或待合并；变更为 `retiring` 或删除插件前必须先确认其技能已迁移或不再需要。原因：生命周期只表达插件维护状态，且被 `farm_model.py`、`validate.py` 与 `assets-doctor` 强制校验。

**M-05 命名约束。** 插件 ID 与技能名必须匹配 `^[a-z0-9]+(?:-[a-z0-9]+)*$`，插件 ID 不得使用 `dc-` 前缀；插件目录名、`plugin.json` 的 `name`、根 Marketplace 条目的 `name` 与 `agent-map.yaml` 中的插件 ID 必须一致；技能名不得与 27 个退役技能或 2 个退役辅助目录重名。原因：R02/R05 消除命名歧义并防止与宿主或退役资产冲突。

**M-06 Manifest 与根登记生成。** 修改 `agent-map.yaml` 后必须运行 `uv run python scripts/plugin-catalog.py --apply`；该命令按插件生成 Antigravity `plugin.json`（严格 10 个顶层字段，过滤 `visibility`、`category`、`lifecycle`、`skills`、`helper_dirs` 等声明侧字段）、`.claude-plugin/plugin.json`（共享字段加实际存在的 `hooks`/`mcpServers` 引用）、根 `.claude-plugin/marketplace.json`（包含全部已登记插件，`source` 为 `./plugins/<name>`，`strict: true`）与 `.agents/plugins.json`（`entries[].path: "./plugins"`）。`--check` 逐字节比较，禁止手工修改生成物。原因：R06/R10/R11/R12/R56。

**M-07 新技能与独立插件创建。** 向既有插件新增技能必须使用 `uv run python scripts/new_skill.py <skill> --plugin <plugin> --desc "<描述>"`（可加 `--apply`），或按手工流程创建目录并登记 `agent-map.yaml`；新建独立孵化插件必须使用 `uv run python scripts/new_skill.py <skill> --standalone --desc "<描述>" --apply`，它生成 `plugins/<skill>/` 下的 README、CHANGELOG、LICENSE、`skills/<skill>/SKILL.md` 并登记 `visibility: private`、`category: standalone`、`lifecycle: incubating`。生成后必须依次运行 `plugin-catalog.py --apply`、`validate.py plugins` 与 `skills-sync --check`。原因：脚手架确保最小合规骨架并减少手工遗漏。

**M-08 独立插件演进路径。** 合并独立技能到另一插件时，必须将 `plugins/<standalone>/skills/<skill>/` 整体移动到 `plugins/<target>/skills/<skill>/`，更新其 `metadata.plugin` 为目标插件 ID，从 `agent-map.yaml` 移除原插件条目（若已无技能）并追加到目标插件 `skills` 列表，删除已空的 `plugins/<standalone>/` 目录，最后运行 `plugin-catalog.py --apply` 与校验。扩展现有独立插件时，在 `plugins/<plugin>/skills/` 下新增技能（或使用 `new_skill.py --plugin`），同步更新该插件的 `category`、`lifecycle` 与 `skills` 列表后重新生成并校验。移除活跃技能时必须先从 `agent-map.yaml` 与目录树同步移除，再运行校验。原因：避免残留空插件目录、悬挂登记或旧 `metadata.plugin`。

**M-09 `skills-sync` 分发与校验。** `skills-sync` 以 `agent-map.yaml` 解析活跃技能路径 `plugins/<plugin>/skills/<skill>`，校验 `plugins/` 未登记目录、退役目录、技能目录缺失、`SKILL.md` frontmatter 白名单、`metadata.plugin`/`metadata.version`、旧式元数据与顶层调用字段、`agents/` 目录与 `agents/openai.yaml`、辅助目录声明及 `SKILL.md` 存在性。清单若显式声明 `agents:` 分发矩阵，脚本按平台为对应宿主目录物化软链接：仅移除指向本仓库但不在启用清单中的旧链接，真实目录只跳过并告警不删除；`--check` 不写入任何文件；当前 Lean v2 仓库没有 `agents:` 段，因此默认行为是只读校验。原因：分发逻辑必须由唯一事实源驱动且可安全预检。

**M-10 健康断言分工。** `registry.yaml` 只保存 MCP 与 CLI 的私有健康断言，不复制插件归属、技能清单或版本事实；`scripts/doctor` 只读探测 10 个保留 CLI 是否可用并校验声明，不自动安装、升级或修改全局环境。原因：R39/R57 要求声明层与健康断言职责分离。

**M-11 变更同步。** 修改插件数量、技能归属、公开集合、生命周期或 MCP/CLI 清单时，必须同步更新 [0001-plugin-cross-platform-standard.md](./0001-plugin-cross-platform-standard.md)、`agent-map.yaml`、`registry.yaml`（如涉及健康断言）、生成器与验收测试。原因：R59 规定契约变更必须全链路同步。

## 正反例与边界

```yaml
# ✅ 合规：新增私有独立孵化插件，由 agent-map 声明并被生成器识别
plugins:
  my-skill:
    visibility: private
    version: "0.1.0"
    category: standalone
    lifecycle: incubating
    description: "Temporary single-skill plugin."
    author:
      name: x-dc
    skills: [my-skill]
```

```text
# ❌ 违规：磁盘存在未登记插件目录
plugins/ghost-plugin/skills/ghost/SKILL.md

# ❌ 违规：手改生成 Manifest；正确做法是改 agent-map.yaml 后运行 plugin-catalog.py --apply
plugins/task-hub/plugin.json  # 手工添加 "visibility": "private"

# ❌ 违规：公开孵化插件；incubating/retiring 必须为 private
plugins/my-skill  visibility: public, lifecycle: incubating
```

```powershell
# ✅ 新增技能并重生成校验
uv run python scripts/new_skill.py my-skill --plugin task-hub --desc "..." --apply
uv run python scripts/plugin-catalog.py --apply
uv run python scripts/validate.py plugins
uv run python scripts/skills-sync --check
```

合法边界：

- 在 4 个核心插件之外继续声明私有独立/孵化插件是合法的，但必须磁盘目录存在、至少 1 个技能、`metadata.plugin` 一致且不可公开导出。
- 生命周期缺省 `active` 不需要在 `agent-map.yaml` 显式书写；写成 `active` 同样合法。
- 当前没有 `agents:` 分发矩阵是 Lean v2 的默认形态；`skills-sync --check` 只读校验通过即可，不应为了校验而虚构宿主路径。
- 退役技能的磁盘归档可以保留在仓库归档区，但不得进入 `plugins/`、Manifest、Marketplace、健康统计与公开导出。

## 合规与后果

- **收益与代价**：获得单一事实源、确定性生成物、可回滚的生命周期与安全的只读预检；代价是每次增删技能都必须同步 `agent-map.yaml` 并重新生成 Manifest，不能直接修改生成物。
- **校验与暴露方式**：`uv run python scripts/plugin-catalog.py --check` 对生成物漂移退出 1；`uv run python scripts/validate.py plugins` 对契约违规退出 1、环境配置错误退出 2；`uv run python scripts/skills-sync --check` 对布局与元数据问题退出 1；`uv run python scripts/assets-doctor --check --offline` 对 crit 退出 2；`uv run pytest` 覆盖注册、生命周期与生成契约；`githooks/pre-commit` 聚合上述门禁。
- **重评条件**：当宿主支持直接消费 `agent-map.yaml` 或原生插件市场而不再需要生成双端 Manifest、仓库重新启用多宿主分发矩阵、核心插件基线或公开集合发生变化、或独立孵化插件数量增长导致手工同步成本过高时，重新评估本规范并同步脚本与测试；条款变更须遵循 ADR 冻结纪律。

## 否决项

- 维护多份物理技能副本或双写事实源 | 破坏唯一事实源，校验与导出必漂移
- 手工编辑生成的 `plugin.json`、Marketplace 或 `.agents/plugins.json` | 违反 R06/R56，`--check` 立即失败
- 保留未登记的插件目录或空插件目录 | 违反 R01，磁盘与清单不一致
- 将 `incubating` / `retiring` 插件设为 `public` 或新增第二个公开插件 | 违反 R01/R47/R48
- 插件 ID 或技能名使用 `dc-` 前缀 | 违反 R02 命名约束
- 复用退役技能名或复活退役辅助目录 | 违反 R04/R05 冻结集合
- 自动化脚本未经备份直接改写宿主全局配置 | 破坏用户配置且偏离声明式管理

## 待确认

- 无（已于 2026-12-15 定稿冻结）。
