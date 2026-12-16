# 0012 — 插件与技能命名规范

> 状态：受控规范（Active）
> 创建：2026-12-17
> 上位规范：[0001-plugin-cross-platform-standard.md](0001-plugin-cross-platform-standard.md)
> 机器校验：本规范 P1/P2/P3 由 `scripts/validate.py` 强制执行（规则集 `NAMING`），违反即门禁失败。

## 1. 目的与范围

统一本仓库全部命名对象的词法、风格与绑定关系，使命名可预测、可检索、可机器校验，并降低外部工具厂商与插件身份的耦合。

本规范覆盖六层命名对象：

| 层 | 对象 | 词法 | 示例 |
| --- | --- | --- | --- |
| L1 | 插件 ID（`agent-map.yaml` 键） | 小写 kebab-case | `doc-craft` |
| L2 | `displayName`（人读品牌名） | PascalCase / 含空格品牌名 | `DocCraft` |
| L3 | 技能 `name`（全仓唯一） | 小写 kebab-case | `wp-formatter` |
| L4 | 图表辅助目录等插件内目录 | 小写 kebab-case，插件内唯一 | `diagram-er` |
| L5 | 发行层：CLI 命令、Python 包名 | kebab-case / snake_case | `wp-formatter`、`wp_formatter` |
| L6 | 状态层：状态目录、环境变量 | 点前缀目录 / 全大写 snake_case | `.wp-formatter/`、`WP_FORMATTER_GLOBAL_DIR` |

## 2. 规则

### P1 词法铁律（机器校验）

- L1/L3/L4：必须匹配 `^[a-z0-9]+(-[a-z0-9]+)*$`，长度 1–64 字符。仅小写字母、数字与连字符；禁止下划线、驼峰、中文与空格。
- L2 `displayName`：自由品牌词，但**禁止**与 L1 插件 ID 逐字相同（display 层必须提供 ID 之外的读名）。
- L5：CLI 命令用 kebab-case，Python 包/模块用 snake_case，二者不得与 L1 插件 ID 混用词法。
- L6：环境变量必须为全大写 snake_case 且带品牌语义前缀（如 `WP_FORMATTER_*`）；状态目录以点前缀开头。

### P2 插件命名风格（机器校验）

插件 ID 只允许以下三种风格之一：

1. **域前缀式**：`<域>-<语义>`，如 `agent-infra`、`exp-contract`、`subagent-dispatch`（推荐用于工具与治理类）。
2. **功能描述式**：名词短语，如 `diagram-drawing`、`task-hub`（仅限核心基线存量，新增插件不采用）。
3. **品牌词式**：单一品牌 ID + **必配** `displayName`，如 `doc-craft` + `DocCraft`（推荐用于对外发行的独立插件）。

约束：

- `category: standalone` 的孵化插件**必须**采用域前缀式或品牌词式；两种风格均**必须**声明 `displayName` 且不得与插件 ID 逐字相同（P2 机器校验口径：displayName 必填 + 非 ID 等值）。
- **禁止以单一外部 CLI 名直接作插件 ID**（避免厂商耦合）：插件 ID 不得出现在 `registry.yaml` 的 `cli:` 冻结清单中。存量豁免见 §4。
- 核心基线（`farm_model.CORE_PLUGINS`）四插件为存量冻结，不受 P2 新增约束追溯。

### P3 技能命名（机器校验）

- 技能 `name` 全仓唯一（收编 0002 规则 B 系列既有约束）。
- 语义为名词短语或动宾短语，反映单一职责。
- 技能名与所属插件 ID 同名允许（如 `exp-contract` 插件 + `exp-contract` 技能），但**禁止**出现"技能名以无关插件 ID 为前缀"的跨插件占用。

### P4 绑定一致性

以下四处必须逐字相等（既有 R 系列已校验，此处汇总为命名语义的一部分）：

```
agent-map.yaml 的 plugins 键
= plugins/<id>/ 目录名
= 双端 plugin.json 的 name
= skills/*/SKILL.md 的 metadata.plugin
```

### P5 重命名协议

插件或技能改名必须满足：

1. 单独 commit，目录移动只用 `git mv`，禁止与内容修改混切片；
2. `agent-map.yaml` 版本 minor bump，插件 `CHANGELOG.md` 记录新旧名；
3. `uv run python scripts/plugin-catalog.py --apply` 重生成全部生成物；
4. L5 发行层（CLI 命令、Python 包名、状态目录）默认**不**随插件改名；确需改名时，旧名必须作为 alias 保留至少一个大版本（呼应 0002 规则 F2）；
5. 同步四处文档口径：根 `README.md`、`AGENTS.md`、`docs/engineering/runbook/`、含"当前快照"声明的 spec 文档。

### P6 触发词与发现性

`SKILL.md` 的 `description` 首句必须包含：可触发动词、操作对象，并提供中英双语关键词；斜杠调用名（`/<技能名>`）随技能改名同步更新于 description、双端 plugin.json description 与全部引用文档。

## 3. 现状符合性审计（2026-12-17）

| 插件 ID | 风格 | 判定 |
| --- | --- | --- |
| `diagram-drawing` | 功能描述式 | 合规（核心基线冻结） |
| `dsh-plugin-dev` | 域前缀式 | 合规（核心基线冻结） |
| `agent-infra` | 域前缀式 | 合规（核心基线冻结） |
| `task-hub` | 功能描述式 | 合规（核心基线冻结） |
| `subagent-dispatch` | 域前缀式 | 合规（原 `grok-dispatch`，0.2.0 改名） |
| `doc-craft` + `DocCraft` | 品牌词式 | 合规（displayName 必配的范本） |
| `exp-contract` | 域前缀式 | 合规 |

技能侧 9 个活跃技能均为小写 kebab-case 且全仓唯一，存量全合规。本规范为增量约束 + 流程固化，不产生迁移工作量。

## 4. 存量豁免

- 2026-12-17 前：`grok-dispatch` 曾以外部 CLI 名派生插件 ID；已于 0.2.0 改名为 `subagent-dispatch`，豁免清空。
- 内部正文对 `grok` CLI（L5 发行层）的引用不受本规范约束——规范约束的是**插件身份层（L1–L4）**，不约束运行时依赖的工具名。

## 5. 门禁接线

`scripts/validate.py` 新增 `NAMING` 规则集（`NAM1` 词法 / `NAM2` 厂商耦合与 displayName / `NAM3` 技能词法与跨插件占用），随既有 `validate plugins` 门禁执行；`registry.yaml` 的 `cli:` 清单作为 P2 厂商耦合检查的数据源。非法插件 ID 会令生成器直接抛出异常，校验器将其降级为 `NAM1` 违规并继续完成其余规则，保证门禁输出完整。
