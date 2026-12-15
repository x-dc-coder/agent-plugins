---
name: dc-skill-creator
description: >
  本仓库专用技能创建工具：新建 SKILL 的脚手架生成 + 13 条规则硬校验（frontmatter 规范、name 唯一、
  description 1024 字符、400 行门禁、agent-map 登记、触发词冲突、输出路径接线）。当用户要求
  创建/新增技能、给主库加 SKILL、或修改技能后需要过检时使用（create a skill / 新建技能 /
  加个 skill）。只用于 ~/projects/agent-plugins。不要用 App 自带的 create-skill 或 skill-creator
  （那些写到客户端技能目录，破坏单一物理副本）。规约见 技能编写规则.md 与 技能管理.md。
metadata:
  version: "0.1"
  role: standalone
  load-mode: auto
---

# dc-skill-creator — 本仓库技能创建工具

## 能力概述

CLI 管**形式正确**（确定性校验与骨架生成），本 SKILL 管**内容正确**（交互流程与写作原则）。
13 条强制点（R1-R13）全部机器化，违规即阻断；创建流程六步，每步有对应子命令。

## 触发场景

用户说"创建/新增一个技能""给 agent-plugins 加个 SKILL""这个流程值得固化成技能"，或修改现有
技能后需要过检时。仅本仓库（`~/projects/agent-plugins`）范围内有效；其他项目的技能创建不走本工具。

## 依赖说明

- Python ≥3.10 + pyyaml（随主库 `.venv`，A 类技能）
- 无外部二进制依赖；规则全文见 [技能编写规则.md](../docs/specs/技能编写规则.md)

## 快速用法

```bash
cd ~/projects/agent-plugins

# 创建前：评估候选 description 与现有技能的重叠（访谈第 3 步用）
uv run python dc-skill-creator/scripts/check_triggers.py "<候选 description>"

# 生成骨架（dry-run 默认；--apply 落盘 + 登记 agent-map.yaml）
uv run python dc-skill-creator/scripts/new_skill.py <name> \
    --family <族群> --env A|B|C --desc "<能力+触发场景>" [--tier base|on_demand] [--agent dsh]

# 成员标记 + Codex openai.yaml（member 必跑）
uv run python scripts/family-apply.py --apply

# 硬校验（退出码 0 过 / 2 有 E 级 / 3 仅 W 级且 --Werror / 4 环境错）
uv run python dc-skill-creator/scripts/validate.py <name> [--Werror] [--json]

# 物化农场 + 全量体检
uv run python scripts/skills-sync && uv run python scripts/skillctl lint
```

## 交互流程（六步；一次一问，可跳过有默认值的）

1. **命名**（唯一硬卡点）：kebab-case，`^[a-z0-9-]+$`，≤64，须等于目录名；当场用
   `validate.py` 的 R2 逻辑验，不合规立即给归一化建议。查重：主库 + `archive/` + App 自管根。
2. **族群**（键必须存在于 `agent-map.yaml` 的 `families`）：thesis / drawing / frontend /
   software / info / dshplugin / agent-infra。
   都不匹配就省略 `--family`，脚本写成 `role: standalone`、`load-mode: auto`。
   不要传 `--family standalone`，也不要传已删除的 coding、infra、repo、db、bridge、lark、meta
   （2026-10-15 单体族解散，这四个已转 standalone）。
   传了 `--family` 就是该族 member（`load-mode: manual`，骨架写上 `disable-model-invocation: true`，不进模型清单，`/name` 显式触发）。`agents/openai.yaml` 仍由随后的 `family-apply --apply` 生成。
   新成员入族后在 `families.<族>.triggers` 声明其触发短语（用户原话），并把短语补进该族入口 description——`test_route_invariants` 完备性锁会拦缺失。
   新的族群入口要改 `families.<族>.entry`，本脚手架不会把新技能写成 entry。
3. **能力 + 触发场景**（自由文本）：CLI 不代写 quality，但先用 `check_triggers.py` 预检重叠；
   description 草稿给用户确认或编辑（关键触发词放最前 80 字符，≤1024，祈使句 Use when…）。
4. **环境分类**：A（轻量 Python，建 `.venv` 软链 + [`scripts/__init__.py`](scripts/__init__.py)）/ B（重型独立
   venvs）/ C（无统一 venv，默认）。
5. **外部依赖**：默认空；填了 → 必须先登记 [`docs/arch/环境依赖.md`](docs/arch/环境依赖.md)，否则 R6 拒绝。
6. **启用范围**：on_demand（默认）/ base / 某 agent extra / dsh preset —— 决定 agent-map 写法。

随后：`new_skill.py` 生成骨架 →（member 跑 `family-apply --apply`）→ 按下方写作原则写正文 →
`validate.py` 循环修到退出 0 → 验收清单（[`references/checklist.md`](references/checklist.md)）→ git 提交模板。

## 写作原则（内容正确）

- **骨架是起点不是终点**：模板只定 heading 与 frontmatter，正文必须写"改变决策的信息"——
  假设使用方已具备通用能力，不写科普，不复述规范全文（引用条款号）。
- **触发词即门面**：description 决定自动调用；写用户会说的原话（中英文都要），不写内部术语。
- **优先引用已有 CLI 而非写自定义脚本**；确需脚本时走 `scripts/` + `--output` 接线
  （docs/specs/输出规范.md C-1/C-3），禁止把产物写进 C-10 明令禁止的 /tmp 日期堆积目录。
- **渐进披露**：SKILL.md ≤400 行（B7a）；长文拆 `references/`，静态资产放 `assets/`，
  文件引用相对 skill 根且只深一层。
- **单一物理副本**：创建器不建农场软链——登记 agent-map 后由 `skills-sync` 物化（P2）。

## 详细规程

- 验收清单全文（提交前逐项打钩，与 `validate.py` R1–R13 一一对应）：[references/checklist.md](references/checklist.md)
- description 写法与 1024 字符预算分配（含 bad/good 对照）：[references/description-guide.md](references/description-guide.md)
- 规则正文（A1–F7 分节）：[技能编写规则.md](../docs/specs/技能编写规则.md)；R 编号是本仓校验器的编号，对照见 checklist
- 与 `skillctl` 的边界：本工具管**创建态**（单技能 + 增量关系），`skillctl lint/inventory`
  管**运行态**（全仓快照）；`skills-sync` 管物化，三者不重叠。

## 已知边界

- 不生成 `agents/openai.yaml`（由 family-apply 统一生成，避免双写）
- 不生成 `evals/`（仅用户显式要求时建空目录 + evals.json 模板，B9）
- 不做打包/发布（`.agent-plugin/` 声明层由 [`scripts/plugin-catalog.py`](scripts/plugin-catalog.py) 生成，见 W3）
