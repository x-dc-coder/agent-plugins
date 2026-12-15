# 插件技能上下文预算设计（Lean v2）

> 状态：adr · 日期：2026-12-15 · Scope：plugin
> 取代：[0003-skill-context-budget-optimization.md](./0003-skill-context-budget-optimization.md)（原文已标记 superseded，历史测量与方案保留在该文）

## 目标与边界

本设计约束 Lean v2 仓库对宿主启动上下文中技能清单占用的控制方式：活跃插件与技能清单由 `agent-map.yaml` 唯一决定，当前基线为 6 个插件、7 个活跃技能（4 个核心插件与 5 个核心技能，加 2 个私有独立孵化插件及其 2 个技能）；技能进入宿主启动清单的元数据只来自 `SKILL.md` frontmatter 的 `name` 与 `description`，正文与 `references/` 按需读取；description 长度、frontmatter 白名单、`SKILL.md` 行数与退役集合由校验器硬性拦截。

**不做什么**（每条均带原因）：

- 不测量或保证宿主系统提示的总 token 数：MCP 工具 schema、宿主内置技能与系统规则由宿主控制，本仓库只能约束自己发布的技能元数据；实际 token 数随宿主版本与模型分词变化。
- 不恢复按客户端分叉的人工触发标记或分组元数据：Lean v2 的 frontmatter 白名单只有 6 个规范字段，旧式分组与加载控制字段会被 `skills-sync`、`validate.py` 与 `assets-doctor` 拒绝。
- 不把宿主内置或第三方插件技能纳入本仓库统计：它们不由本仓库分发，只读参考，不参与 `agent-map.yaml` 计数。
- 不通过批量删除核心能力降低数量：核心基线 4 插件 / 5 技能固定存在；仅已冻结的 27 个退役技能不进入活跃统计与导出。

| 范畴 | 当前工作树现状 | 本次/后续规划 |
| --- | --- | --- |
| 活跃清单 | `agent-map.yaml` 声明 6 个插件、7 个活跃技能（4 核心 + 2 私有孵化） | 新增技能必须走私有独立孵化或登记到既有插件，并在评审中同步更新数量与描述预算 |
| 启动期元数据 | 宿主按 `plugins/<plugin>/skills/<skill>/SKILL.md` 直接发现；frontmatter 限制由 `validate.py` 与 `skills-sync` 执行 | 不新增仓库侧摘要索引或运行时探针 |
| 正文体量 | `SKILL.md` 超过 400 行由 `validate.py` 报错、`assets-doctor` 报 warn | 超长内容继续拆入 `references/` 按需读取 |
| 退役资产 | `agent-map.yaml` 冻结 27 个退役技能与 2 个退役辅助目录 | 不回流到 `plugins/`、清单、健康统计或公开导出 |

## 工作方式

上下文占用由以下层级共同决定，仓库只负责其中可控的清单与元数据边界：

1. **活跃集合固定入口**：`farm_model.py` 从 `agent-map.yaml` 的 `plugins:` 解析活跃插件与技能；核心基线 4 插件 / 5 技能始终存在，额外插件只能是 `visibility: private` 的独立/孵化插件且至少包含 1 个技能，避免无主技能或僵尸目录进入发现链。
2. **启动期只读 frontmatter**：宿主技能发现读取 `SKILL.md` 的 `name` 与 `description`；正文、`references/`、脚本与 `assets/` 不进入启动清单，命中后再按需读取，形成渐进披露。
3. **description 长度硬上限**：`validate.py` 按可见性校验，公开插件技能 `description` 不超过 500 个 Unicode 字符，私有插件技能不超过 1024 个；`assets-doctor` 同步核查。description 的写作结构固定为“核心能力 → 英文触发句 → 中文触发句 → 必要边界”，既保留触发信息又约束体积。
4. **正文行数上限**：`SKILL.md` 不超过 400 行；超出的语法、模板与示例必须移入 `references/`，减少命中后的单次上下文占用。
5. **插件闭合复用**：同插件共享文档放 `skills/_shared/`，共享运行库放插件 `lib/`；技能之间只相对引用名称或声明，避免在多个 `SKILL.md` 中复制大段说明。
6. **不定义自定义子代理**：插件内禁止 `agents/` 目录与 `agents/*.md`；并行编排由外部 `/grok-dispatch` 或宿主内置机制承担，避免额外的常驻代理定义进入宿主上下文。
7. **退役隔离**：27 个退役技能与 2 个退役图表辅助目录从插件树、清单、健康统计与公开导出中排除，不产生启动清单条目。

读写与并发边界：

- `validate.py`、`skills-sync --check`、`assets-doctor --check`、`snapshot.py` 对技能元数据只读；修改 `SKILL.md` 或 `agent-map.yaml` 后需要重新运行校验与 `plugin-catalog.py --apply`。
- 启动时宿主并行扫描各插件技能目录，技能之间不共享运行期状态、没有加载顺序依赖；仓库脚本不在启动期注入额外文本。
- 公开导出仅包含 `diagram-drawing` 的 1 个技能与 4 个辅助目录，因此公开技能的 description 额外受 500 字符上限约束。

## 数据与接口

### 约束与执行点

| 对象 / 字段 | 约束 | 当前值 / 来源 | 执行点 |
| --- | --- | --- | --- |
| 活跃插件数 | 精确保留 4 个核心插件，可增加私有独立/孵化插件 | 6（4 核心 + 2 私有孵化） | `farm_model.py`、`validate.py`、`assets-doctor` |
| 活跃技能数 | 5 个核心技能固定存在；技能名全局唯一 | 7 | `farm_model.py`、`validate.py`、`assets-doctor` |
| `name` | 1–64 字符，小写 kebab-case，等于父目录名 | 每个活跃技能 | `validate.py` R14、`skills-sync` |
| `description` | 非空；公开插件 ≤500 字符，私有插件 ≤1024 字符 | 每个活跃技能 | `validate.py` R14、`assets-doctor` |
| frontmatter 顶层字段 | 仅允许 `name`、`description`、`license`、`compatibility`、`metadata`、`allowed-tools` | 全部活跃技能 | `validate.py` R14、`skills-sync`、`assets-doctor` |
| `metadata` | string→string 映射；必须含 `plugin`（等于归属插件 ID）与 `version`；`requires-bins`、`related-skills` 为逗号分隔字符串 | 全部活跃技能 | `validate.py` R15、`skills-sync`、`assets-doctor` |
| `SKILL.md` 行数 | ≤400 行 | 全部活跃技能 | `validate.py` R16（error）、`assets-doctor`（warn） |
| 图表辅助目录 | 精确为 4 个，且不得包含 `SKILL.md` | `diagram-drawing/skills/diagram/scripts/` 下 4 个目录 | `validate.py` R03/R04、`skills-sync`、`assets-doctor` |
| 退役集合 | 27 个退役技能 + 2 个退役辅助目录，活跃集合零重叠 | `agent-map.yaml` 的 `retired` 与 `retired_diagram_helpers` | `validate.py` R05、`assets-doctor` |
| 公开插件集合 | 精确为 `diagram-drawing` | 1 个公开插件 / 1 个公开技能 | `validate.py`、`assets-doctor`、`export-public.py` R47 |

### 当前活跃清单

| 插件 | visibility | lifecycle | 活跃技能 |
| --- | --- | --- | --- |
| `diagram-drawing` | `public` | `active`（缺省） | `diagram`（另含 4 个图表辅助目录） |
| `dsh-plugin-dev` | `private` | `active`（缺省） | `dsh-plugin-troubleshooting`、`dsh-ui-optimization` |
| `agent-infra` | `private` | `active`（缺省） | `agent-infra` |
| `task-hub` | `private` | `active`（缺省） | `task-hub` |
| `grok-dispatch` | `private` | `incubating` | `grok-dispatch` |
| `wp-formatter` | `private` | `incubating` | `wp-formatter` |

## 异常与兼容

| 失效情形 | 表现 | 修复口径 |
| --- | --- | --- |
| `description` 超过上限（公开 >500 / 私有 >1024） | `validate.py` 输出规则 R14 错误并退出 1；`assets-doctor` 记 crit | 压缩 description 到限制内，保留触发词与边界；不得把超长内容整体塞回 frontmatter |
| 出现非白名单 frontmatter 字段或旧式分组/加载控制字段 | `validate.py` R14、`skills-sync`、`assets-doctor` 返错（旧式元数据字段直接 crit） | 删除非法字段；技能归属统一由所在插件目录与 `metadata.plugin` 表达 |
| `SKILL.md` 超过 400 行 | `validate.py` 报 E；`assets-doctor` 报 warn | 将语法、模板与样例拆分到 `references/` 并在正文保留链接 |
| 复用退役技能名或放置退役辅助目录 | `validate.py` / `assets-doctor` 以 R04/R05 阻断 | 从 `plugins/` 移除退役目录；需要新能力时使用全新技能名并按生命周期登记 |
| 新增未登记插件目录或插件缺少技能 | R01 阻断；`skills-sync` 报未登记或目录缺失 | 在 `agent-map.yaml` 登记并运行 `plugin-catalog.py --apply`；补足至少 1 个技能 |
| 宿主截断技能清单或不同宿主对中文 description 的分词差异 | 仓库校验无法感知，启动后表现为部分技能触发不到 | 需要在新宿主版本上人工抽查会话技能清单；描述按“核心触发词前置”的固定顺序书写 |

物理边界与兼容性：本设计只能约束仓库自身发布的元数据大小与数量，不承诺宿主一定完整展示所有 description，也不把字符数等同于 token 数（中英文与不同模型分词比例不同）。历史 [0003-skill-context-budget-optimization.md](./0003-skill-context-budget-optimization.md) 中针对旧架构的计数与加载控制机制已失效；如外部脚本仍读取旧元数据字段，需改为读取 `agent-map.yaml` 与 `SKILL.md` 白名单字段。

## 备选与取舍

| 备选方案 | 否决原因（对应目标与边界） |
| --- | --- |
| 保留旧式按技能人工触发分层与客户端专用清单文件 | Lean v2 的 frontmatter 白名单禁止额外顶层字段，客户端专用字段也会在其他宿主失效；宿主直接发现插件技能，减少跨端分叉与校验面 |
| 维护一个汇总所有技能入口的“总索引”技能 | 会复制各技能 description 并产生第二份事实源，新增或改名时容易漂移；宿主已按插件目录发现全部活跃技能 |
| 精简活跃技能数量以压低启动清单 | 核心基线 4 插件 / 5 技能不可删；私有独立孵化插件承接真实能力，减少它们应通过退役冻结流程而不是静默删除 |
| 在仓库内新增启动上下文探针或运行时索引 | 宿主系统提示与 MCP 工具 schema 由宿主生成，探针无法跨宿主稳定复现；人工抽查宿主会话即可验证，避免维护不必要的读取脚本 |
| 放宽公开技能 500 字符上限与私有统一 | 公开导出直接进入外部仓库与公开市场，更严格的上限可降低公开面占用并保持与其他公开插件规范一致 |

**重新评估与退出条件**：当出现以下任一情况时重新评估本设计——活跃技能数因新增孵化插件明显增长而需要更紧的 description 预算；宿主发布确定的技能清单 token 计量接口或延迟加载机制；宿主升级导致现有 description 上限与清单截断行为变化；公开导出范围变化使 500 字符上限不再适用；或仓库合并/拆分插件导致当前基线变更。推翻本设计须新建 design 文档并同步 [0001](../spec/0001-plugin-cross-platform-standard.md)、[0007](../spec/0007-plugin-skill-authoring.md) 与校验脚本。

## 验证

```powershell
# 插件目录、frontmatter 与契约校验
uv run python scripts/validate.py plugins

# 布局与旧式标记拒绝校验
uv run python scripts/skills-sync --check

# 生成物逐字节一致性
uv run python scripts/plugin-catalog.py --check

# 资产健康巡检（离线）
uv run python scripts/assets-doctor --check --offline

# 快照与校验器回归测试
uv run pytest tests/test_validate_plugins.py tests/test_snapshot_contract.py
```

关键边界用例与预期：

- 公开技能 description 为 501 字符：`validate.py` 报 R14 并退出 1（由 `tests/test_validate_plugins.py::test_public_description_limit` 覆盖）。
- 私有技能 description 为 1025 字符：同样报 R14。
- `SKILL.md` 超过 400 行：`validate.py` 报 R16 错误；`assets-doctor` 报 warn。
- 活跃技能中出现退役名称或退役辅助目录：R01/R05 阻断。
- `plugins/` 下出现未登记插件目录：R01 阻断。
- 快照中的活跃技能集合与 `agent-map.yaml` 一致，退役技能不进入健康统计（由 `tests/test_snapshot_contract.py` 覆盖）。
- 人工宿主抽查：新会话技能清单只出现上述 7 个活跃技能，正文未进入启动清单，公开导出树中仅出现 `diagram-drawing` 与其技能。

## 待确认

- 无（已于 2026-12-15 定稿冻结）。
