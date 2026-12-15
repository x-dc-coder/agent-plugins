---
name: diagram
description: >-
  图表生成统一入口：根据 SQL DDL 或 JSON 输入生成单表 ER 图（Chen 风格）、功能模块图（树形）、
  UML 时序图（Mermaid 渲染）与用例图（Actor-UseCase），产物统一输出到 skills-output/drawing
  产物树。Use when generating ER diagrams, module diagrams, sequence diagrams, or use case
  diagrams for academic papers. 当用户需要生成 ER 图/实体关系图、功能模块图/模块结构图、
  时序图/顺序图、用例图时使用。仅覆盖 ER、模块、时序、用例四类图表。
license: MIT
compatibility: Requires Python >= 3.11 via uv; sequence diagram rendering requires the external mmdc command.
metadata:
  plugin: diagram-drawing
  version: "1.0.0"
  requires-bins: "uv, mmdc"
  related-skills: ""
---

# diagram — 图表生成统一入口

本技能覆盖 ER 图、功能模块图、UML 时序图和用例图四类软件工程图表。四个辅助目录位于
`skills/diagram/scripts/` 下，均不是独立技能，也不包含 `SKILL.md`：

- `diagram-er`
- `diagram-module`
- `diagram-sequence`
- `diagram-usecase`

## 1. 路由表（意图 → 类型 → 执行）

| 类型 | 用户意图 | 辅助目录 | 执行命令（先进入辅助目录） | 分册 |
|---|---|---|---|---|
| `er` | 单表 ER 图、表结构图、Chen 风格 | `scripts/diagram-er/` | `uv run --project <plugin-root> python -m scripts.cli --sql-file <file>.sql` | [references/er.md](references/er.md) |
| `module` | 功能模块图、树形层次、模块结构 | `scripts/diagram-module/` | `uv run --project <plugin-root> python -m scripts.cli --json-file <file>.json` | [references/module.md](references/module.md) |
| `sequence` | 时序图、顺序图、交互流程 | `scripts/diagram-sequence/` | `uv run --project <plugin-root> python -m scripts.cli --json-file <file>.json` | [references/sequence.md](references/sequence.md) |
| `usecase` | 用例图、Actor 与 UseCase 关联 | `scripts/diagram-usecase/` | `uv run --project <plugin-root> python -m scripts.cli --json-file <file>.json` | [references/usecase.md](references/usecase.md) |

## 2. 通用规范

1. **运行环境**：Python 依赖由插件根目录 `pyproject.toml` 管理。先进入对应辅助目录，再执行
   `uv run --project <plugin-root> python -m scripts.cli ...`；各辅助目录无需单独创建虚拟环境。
   时序图渲染需要外部命令 `mmdc`。
2. **产物路径（R20）**：默认输出到
   `<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>`，
   其中 `<diagram-type>` 为四个辅助目录名之一。显式 `--output` / `--out` 参数优先；带扩展名视为
   文件路径，不带扩展名视为目录并追加默认文件名。详见
   [references/output-convention.md](references/output-convention.md)。
3. **共享运行库**：四个辅助目录的 CLI 均通过 `Path(__file__)` 定位插件根目录，并导入插件内
   `lib/output.py` 规划输出路径；Pillow 渲染脚本通过 `lib/fonts.py` 查找字体。
4. **字体配置**：优先读取环境变量 `DIAGRAM_FONT_PATH`，否则按运行时操作系统探测系统字体目录，
   最后回退到 Pillow 默认字体。
5. **论文风格**：所有图表统一白色背景、黑色边框与黑色文字，适合黑白打印与论文插图。
6. **质量自检**：生成后向用户展示产物路径并确认效果；论文场景注意各分册中的分辨率说明。

## 3. 使用流程

1. 按用户意图在路由表识别图表类型。
2. 读取对应分册 `references/<type>.md`，获取输入规范、命令参数与示例。
3. 准备输入（SQL DDL 或 JSON 文件）。
4. 进入对应辅助目录执行 CLI 生成 PNG（时序图同时输出 `.mmd` 源文件）。
5. 按 R20 产物路径写出文件并展示给用户。

## 4. 参考文档

- [references/er.md](references/er.md)：单表 ER 图（SQL DDL 输入）
- [references/module.md](references/module.md)：功能模块图（树形 JSON 输入）
- [references/sequence.md](references/sequence.md)：UML 时序图（JSON → Mermaid → PNG/SVG）
- [references/usecase.md](references/usecase.md)：用例图（Actor-UseCase JSON 输入）
- [references/output-convention.md](references/output-convention.md)：产物输出路径、运行方式与字体查找规范
