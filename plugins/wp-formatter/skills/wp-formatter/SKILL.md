---
name: wp-formatter
description: >-
  Words-Production formatter CLI for inspecting, linting, extracting and confirming DOCX template specs, plan_hash-approved transactional DOCX fixes, verification, visual checks, and review resolution. Use when asked to check, repair, verify, or visually validate a Word DOCX with wp-formatter. 当用户要求使用 wp-formatter 对 Word/docx 文档进行格式检查、排版修复、模板规范提取确认、审批式写入、幂等复验或逐页视觉验收时使用。纯 XML 模式不能证明 Word 渲染结果。
license: MIT
compatibility: Requires Python >= 3.12 and uv (optional Windows Word COM / Pandoc / Poppler for full mode).
metadata:
  plugin: wp-formatter
  version: "0.2.0"
  requires-bins: "uv"
  related-skills: ""
---

# WP Formatter

## 1. 运行入口与统一约定

- `<PLUGIN_ROOT>` 指本插件根目录（包含 `runtime/pyproject.toml` 与 `vendor/`）。
- 统一调用形式：`uv run --project <PLUGIN_ROOT>/runtime wp-formatter <subcommand> ...`。本插件为纯 CLI 模式，不依赖 MCP 服务，也不提供 `mcp_config.json`。
- 子命令必须放在参数最前，`--project-root` 等选项放在子命令之后：
  - `--project-root <PROJECT_ROOT>`：项目根目录，状态写入 `<PROJECT_ROOT>/.wp-formatter`。
  - 环境变量：`WP_FORMATTER_PROJECT_DIR`（直接指定状态目录）、`WP_FORMATTER_GLOBAL_DIR`（全局目录，默认用户目录下 `.wp-formatter`）、`WP_FORMATTER_PANDOC_PATH`（Pandoc 可执行文件）。
- 独立子命令默认输出 JSON 信封 `{request_id, status, data, error}`，并接受 `--json`。退出码：`0` 成功；`2` 输入/审批错误；`3` 封存/规范链/策略错误；`4` 决策过期/快照漂移/超时；`5` 外部依赖或内部错误。非零退出时保留 `error.code`、`message`、`details`，不得把失败当作成功。
- `FormatSpec` 规则字段、来源通道与推荐默认值见 [references/format-spec-reference.md](references/format-spec-reference.md)。

## 2. 启动前自检与能力路由

每次任务先执行环境与目录预检并保存报告：

```powershell
uv run --project <PLUGIN_ROOT>/runtime wp-formatter doctor --project-root <PROJECT_ROOT>
```

- 读取 `data.word.available`、`data.pandoc.available`、`data.dependencies`、`data.features`、`data.directories`，向用户说明当前能力与缺失项。
- 完整模式（`word.available=true`）：可使用本机 Windows Word COM 会话执行默认的 `bootstrap`、`fix-apply`、`template-extract`（不带 `--no-com`）与 `visual-verify`。
- 纯 XML 降级模式（`word.available=false`，或显式传入 `--no-word` / `--no-com`）：仅执行 XML/OOXML 层面的命令，例如 `init`、`inspect`、`lint`、`fix-preview`、`verify`、`bootstrap --no-word`、`fix-apply --no-word`、`template-extract --no-com`，以及规范与版本文本命令。XML 结果不能证明 Word 实际分页、页码、域更新或渲染结果；禁止在该模式声称已完成 Word 渲染验证。
- Pandoc 不可用：Markdown `bootstrap` 会返回 `PANDOC_NOT_FOUND`（退出码 `5`）；需安装 Pandoc 或设置 `WP_FORMATTER_PANDOC_PATH`。
- Word COM 不可用：默认的 `.doc`/`.dot` 模板提取或需要 Word 会话的步骤会返回 `COM_REQUIRED_FOR_DOC`（退出码 `5`）；`visual-verify` 可能返回 `blocked`、`skipped` 或 `rasterizer_unavailable`，必须如实报告 `status`、`gate` 与 `reason`。

## 3. CLI 子命令映射表

| 能力 / 操作 | CLI 子命令 | 关键参数与说明 |
|---|---|---|
| 环境与依赖自检 | `doctor` | `--project-root`；返回 Word、Pandoc、PyMuPDF 等能力 |
| 初始化状态目录 | `init` | 创建项目/全局目录骨架与 `config.toml` |
| 恢复中断事务 | `recover` | 恢复未完成事务状态 |
| 规范列表 | `spec-list` / `schema-list` | `spec-list` 支持 `--scope all\|project\|global` |
| 读取/校验/导出规范 | `spec-get` / `schema-validate` / `spec-export` | `<spec_id>`；导出需 `--dest <DIR>` 且目标不存在 |
| 模板提取草稿规范 | `template-extract` | `<template_path> [--no-com]`；支持 docx/doc/dotx/dot，发布不可变草稿包 |
| 确认并签发规范 | `template-confirm` | `<spec_id> --decisions '<JSON_OBJECT>' --confirmed-by <NAME>` |
| 冷启动封存 v001 | `bootstrap` | `<source_path> [--spec-id ID] [--no-word]`；`.md` 必须带已确认 `spec_id` 且依赖 Pandoc |
| 只读文档检查 | `inspect` | `[--version-id ID] [--docx FILE]`；返回段落锚点、样式统计 |
| 版本账本操作 | `version-list` / `version-show` / `version-fork` / `version-restore` | `version-fork <parent_version_id> [--staging FILE] [--reason fix] [--resolved-review-item ID]... [--spec-sha256 HASH]`；`version-restore <version_id>` 前向恢复 |
| 规范差异检查 | `lint` | `[--version-id ID] [--spec-id ID]`；返回 `findings`、`repair_hints`、`confirmation_status` |
| 生成审批计划 | `fix-preview` | `[--version-id ID] [--spec-id ID]`；只读返回 `plan_hash`、`before_sha256`、`operation_count`、`phases` |
| 审批后执行修复 | `fix-apply` | `<plan_hash> <approve_hash> [--version-id ID] [--spec-id ID] [--no-word]`；两哈希必须逐字一致 |
| 复验封存与规范 | `verify` | `[--version-id ID] [--spec-id ID]`；返回 `pass`、`findings`、`para_ids_valid`、`ooxml_valid` |
| 审阅副本挂载与提取 | `review-attach` / `review-extract` | `review-attach <version_id> <review_docx_path> [--review-id ID]`；`review-extract --version-id ID [--review-id ID] [--review-docx FILE]` |
| 审阅裁决 | `review-resolve` | `--version-id ID --decisions <JSON_FILE> [--decided-by NAME]` |
| 视觉验收与逐页渲染 | `visual-verify` | `[--version-id ID] [--docx FILE] --spec-id ID [--path A\|B] [--benchmark p0]` |
| L3 申请与状态 | `escape-request` / `escape-status` | `escape-request <request_id> --declarative-attempt TEXT --script FILE --plan-hash HASH --before-sha256 HASH`；`escape-status <request_id>` |

所有版本/文档类子命令均可追加 `--project-root <PROJECT_ROOT>`。

## 4. 强制操作状态机

每次任务先完成 `doctor`、`init`（首次/目录缺失时）、冷启动 `bootstrap` 与 `inspect`，并在需要规范时执行模板提取或读取已有规范。随后严格按以下四步推进，不得跳步或合并审批。

### 第 1 步：准备文档版本与完整排版规范说明表

1. 冷启动文档版本：
   - 原始 `.docx`：`bootstrap <source.docx> --project-root <PROJECT_ROOT> [--spec-id <SPEC_ID>] [--no-word]`，返回封存版本 `version_id` 与 `base_sha256`。
   - Markdown：先准备已确认规范，再执行 `bootstrap <source.md> --spec-id <SPEC_ID> --project-root <PROJECT_ROOT> [--no-word]`。
   - 冷启动前对 Markdown 做内容预检：裸写行内数学式改为 `$...$` LaTeX；中文伪代码行首序号按用户意愿处理；核对原生题注与说明性注释行（`注：...` / `资料来源：...`）是否完整。
2. 执行只读检查：`inspect --version-id <VERSION_ID>`（或对原始文件 `inspect --docx <FILE>`），记录段落数、story 数量、样式统计与锚点信息。
3. 构造或提取 `FormatSpec` 前必须先阅读 [references/format-spec-reference.md](references/format-spec-reference.md)。
4. 若用户提供模板 DOCX/文档，执行：
   `template-extract <template_path> --project-root <PROJECT_ROOT> [--no-com]`
   读取返回的草稿 `spec_id`、`source_table`、`extract_report`、`unresolved` 与 `conflicts`。
5. 向用户展示完整的排版规范说明表，逐项覆盖模板提取出的全部规则行以及推荐默认值、待确认缺口和用户显式要求。每行写明「排版项目 / rule_id 或 FormatSpec 字段 / 来源（模板提取 / 用户指定 / 推荐默认值 / Agent 推导）/ 推荐默认值 / 用户要求 / 最终采用值 / 说明」。用户未指定的项目采用推荐默认值并在来源列标注；需要覆盖的常规项目至少包括：正文与各级标题字体/西文字体/字号/加粗/行距/段前段后/首行缩进/对齐/与下段同页，图题与表题样式及间距，表格与表内字号，页面尺寸与页边距，页眉页脚与分节页码，参考文献与引用格式，代码块与数学公式，中英文及标点混排，图片缩放与题注规则。不得只列三五个样式。

### 第 2 步：取得用户确认并签发规范

1. 展示第 1 步完整说明表，明确标出用户指定值、推荐默认值与最终采用值，等待用户明确确认；沉默不等于同意。
2. 对 `template-extract` 产出的草稿规范，将用户确认结果写成 JSON 对象：键为 `rule_id`，值为最终值，或 `{"value": 最终值, "decision": "user_confirmed" | "user_selected_default"}`。
   - 所有 `unresolved` 规则必须逐项给出决策；`value` 不得为 `null`；`user_selected_default` 的值必须与 `recommended_default` 逐字一致。
   - 执行确认并签发新规范包：
     ```powershell
     uv run --project <PLUGIN_ROOT>/runtime wp-formatter template-confirm <DRAFT_SPEC_ID> --project-root <PROJECT_ROOT> --decisions '<JSON_OBJECT>' --confirmed-by <NAME>
     ```
   - 记录签发后的新 `spec_id` 与 `spec_sha256`，并用 `schema-validate <SPEC_ID>` 校验规范链。
3. 已有已确认规范时可用 `spec-list` / `spec-get <SPEC_ID>` 核对 `spec_sha256`；不得把未确认草稿或跨文档不匹配的规范用于修复。

### 第 3 步：修复、复验并确认幂等

严格按以下顺序执行，不得跳步：

```text
lint -> fix-preview -> 展示计划并取得用户批准 -> fix-apply -> verify（必须 pass=true） -> 再次 fix-preview（operation_count 必须为 0）
```

- `lint --version-id <V> --spec-id <S>`：检查差异与 `repair_hints`，确认 `confirmation_status` 为已确认。
- `fix-preview --version-id <V> --spec-id <S>`：必须执行；向用户展示 `operation_count`、受影响规则、`before_sha256`、`plan_hash` 与 `phases`，取得明确批准。
- `fix-apply <plan_hash> <approve_hash> --version-id <V> --spec-id <S> [--no-word]`：`approve_hash` 必须逐字等于已批准的 `plan_hash`。成功后在版本账本中 fork 新版本；相同计划重试是幂等的，返回已有版本并标记 `idempotent=true`。
- 遇到 `APPROVAL_HASH_MISMATCH`（退出码 `2`）停止并重新展示、重新审批；遇到 `STALE_SNAPSHOT`（退出码 `4`）重新 `inspect` 与 `fix-preview`，旧审批作废。
- `verify --version-id <NEW_VERSION_ID> --spec-id <S>` 必须返回 `pass=true`、`ooxml_valid=true`、`para_ids_valid=true` 且无失败项。
- 再次执行 `fix-preview --version-id <NEW_VERSION_ID> --spec-id <S>`；仅当无失败项且 `operation_count == 0` 时才能报告语义幂等。任何失败项都必须报告，禁止宣称完成。
- Agent 不得自行开启或修改 L3/运维配置门控；`escape-request` 仅由运维在 `config.toml` 显式启用 `escape.enabled=true` 后使用。

### 第 4 步：视觉逐页自查、迭代并交付最终 Word

1. 执行视觉验收（需要已确认 `spec_id`；完整模式使用 Word 导出 PDF 并由渲染器逐页生成 PNG 证据）：
   ```powershell
   uv run --project <PLUGIN_ROOT>/runtime wp-formatter visual-verify --version-id <VERSION_ID> --spec-id <SPEC_ID> --project-root <PROJECT_ROOT> [--path B]
   ```
   也可对显式文件使用 `--docx <FILE>`。返回内容包括 `status`、`gate`、`reason`、`page_count`、`png_manifest`、`checks`、`violation_pages` 与 `report_path`。
2. 检查 `png_manifest` 中的全部页面 PNG（不得只抽查首页或抽样页面），逐页肉眼核对页面边界、分页与空白页、标题层级、正文行距与缩进、图表位置与清晰度、题注与双语间距、表格跨页与重复表头、公式编号、参考文献缩进、页码与页眉。
3. 只有 `gate=="open"`、`status=="pass_full"`、`coverage_complete==true` 且 `violation_pages` 为空，并完成全部页面肉眼自查后，才视为视觉验收通过；其他状态必须报告原因。
4. 发现任何问题，记录页码与现象，返回第 1 步修订规范并重新取得用户确认，再完整重走第 3 步与第 4 步，直到最终全部页面通过。
5. 只有最终一轮 `verify=pass`、二次 `fix-preview` 的 `operation_count=0`，且最终 PDF 全部页面 PNG 肉眼自查通过后，才交付最终 Word。纯 XML 模式不得声称完成 Word 渲染验证。

### 审阅、恢复与 L3 补充流程

- 审阅副本：`review-attach <version_id> <review_docx_path>` -> `review-extract --version-id <version_id>` -> 用户给出裁决 JSON 文件 -> `review-resolve --version-id <version_id> --decisions <decisions.json> [--decided-by <NAME>]`，随后重新执行第 3 步复验。
- 版本回滚：使用 `version-show <version_id>` 查看封存字节，再用 `version-restore <version_id>` 前向生成新的 checkout 版本；不得直接修改封存对象。
- 事务恢复：发现未完成事务时执行 `recover --project-root <PROJECT_ROOT>`。
- L3：`escape-request` 默认因 `escape.enabled=false` 被拒绝（`ESCAPE_DISABLED`，退出码 `3`），且 CLI 不提供开启参数；仅运维显式配置后可由 `escape-status <request_id>` 查询状态。

## 5. 防幻觉与审批纪律

- 严禁跳过 `fix-preview` 直接执行 `fix-apply`。
- 严禁伪造、推导改写或复用其他文档的 `plan_hash`、`before_sha256`、`spec_sha256`、`approve_hash`。
- 严禁把 XML 推断表述为 Word 渲染事实；视觉结论必须有 `visual-verify` 返回的证据页与逐页 PNG 检查支撑。
- 严禁把 Word/Pandoc/PyMuPDF 不可用、规范未确认、审批缺失或状态为 blocked/fail/skipped 当作成功。
- 每次写入前说明目标路径、备份/封存依据与回滚方式；写入失败保留原始 `error.code`、`message`、`details` 与能力摘要。
- 所有规范和版本对象均不可变；修改只能通过新规范签发、版本 fork、审批计划或前向 restore 完成。
