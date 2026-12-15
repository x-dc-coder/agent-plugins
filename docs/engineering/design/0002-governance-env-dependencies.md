# 环境依赖总览

> 状态：adr · 日期：2026-08-29 · Scope：governance
> 更新：2026-12-15（同步 Lean v2 工具链边界与 R40–R45 更新聚合通道）
>
> **定位**：本仓库 Lean v2 插件与技能运行所需的**外部工具统一登记表**与验证入口。
> 新增/修改技能引入新工具依赖时：① 登记到下表 → ② 技能 frontmatter 声明
> `metadata.requires-bins` → ③ 正文引用本文件（勿在技能内自写安装段，避免散落）。
> 工具清单以 `registry.yaml` 为健康断言事实源，冻结边界见 [插件跨平台标准](../spec/0001-plugin-cross-platform-standard.md) R32–R39；
> 与 [技能编写规则](../spec/0002-skill-authoring-rules.md) §5.3（依赖说明）配套使用。

## 目标与边界

### 验证命令速查（一条命令核对核心依赖）

```bash
for t in uv node git gh mmdc graph-easy codegraph grok codex claude; do
  printf '%-12s' "$t:"; "$t" --version 2>/dev/null | head -1 || echo "缺失"
done
```

> **更省事的替代**：`uv run python scripts/doctor --check --format json`（安装与版本断言）与
> `uv run python scripts/assets-doctor --check --offline`（资产健康巡检）覆盖本节手工命令的核心能力。

## 工作方式

### 依赖登记表（Lean v2 保留的 10 个 CLI，版本以 `doctor` 实测为准）

| 工具 | 本机版本 | 依赖技能 / 用途 | 安装方式 | 验证 |
|---|---|---|---|---|
| uv | 0.11.28 | 根治理脚本与含 Python 插件（仓库根 `uv run python scripts/...`；插件 `uv run --project plugins/<plugin> ...`） | 官方安装脚本（~/.local/bin/uv） | `uv --version` |
| node | v24.22.2（npx 11.19.1 随附） | mmdc 等 npm CLI 运行时；图表渲染链 | nvm / 系统包 | `node --version` |
| git | 2.55.0 | 全部（版本控制与提交门禁基座） | 系统包 | `git --version` |
| gh | 2.97.0 | GitHub 认证、远端、Issue/PR/Actions | 官方安装（~/.local/bin/gh） | `gh --version`；`gh auth status` |
| mmdc | 11.17.0 | `diagram`（sequence 类 Mermaid 渲染） | npm（`@mermaid-js/mermaid-cli`） | `mmdc --version` |
| graph-easy | v0.76 | 保留 CLI（历史 ASCII 图表草稿辅助；当前 4 类图表不依赖） | `sudo apt install libgraph-easy-perl graphviz` | `graph-easy --version`（退出码 2 属正常） |
| codegraph | 1.6.0 | 代码知识图谱（符号检索/调用图/MCP 工具） | 官方 installer（`~/.codegraph/versions/`）；升级 `codegraph upgrade` | `codegraph --version`；`codegraph serve --mcp` 可启动 |
| grok | 本机构建（~/.local/bin/grok） | 宿主 CLI / 消费端 | Grok Build CLI | `grok --version` |
| codex | 0.154.0 | 宿主 CLI / 消费端 | pnpm 全局（~/.local/share/pnpm） | `codex --version` |
| claude | 2.1.269 | 宿主 CLI / 消费端 | Claude Code CLI | `claude --version` |

> 旧工具（`lark-cli`、`keenable`、`dsh`、`orca-ide`、`zcode`、`xelatex`、`officecli`、`mysql`）已从活跃注册表移除（R38），不得作为迁移或验收依赖。

## 数据与接口

### MCP 工具清单（Lean v2 仅保留 2 个）

| Server | 管理方式 | 状态 | 依赖技能 / 用途 |
|---|---|---|---|
| `codegraph` | 全局临时声明（`agent-map.yaml` + `scripts/mcp-apply.py`，stdio：`codegraph serve --mcp`） | ✔ | 代码仓库 `.codegraph` 项目索引（代码检索） |
| `context7` | 官方 Marketplace 插件 | ✔ | 无技能引用（保留，不自定义包装） |

> 其余 MCP（`keenable`、`vision`、`browser`、`zai-web-search`、`zai-vision`、会话级 `github` 与 `tasks`）均已退役（R32），不得写入事实源或生成配置。

### 环境分类（与 ../spec/0002-skill-authoring-rules.md §1.1 一致）

- **A 类（仓库自含）**：`uv` + `pyproject.toml` 声明，克隆即用，无需额外安装。
- **B 类（本机工具）**：上表所列，每台机器安装一次即可。
- **C 类（按需拉取）**：运行时下载，如 Chromium（`playwright install`）。

### 技能依赖声明模板

frontmatter 声明（模型目录与检查工具可读）：

```yaml
metadata:
  requires-bins: "uv, mmdc"   # 工具名，多个用逗号分隔；对应用户环境的 B 类工具
```

正文声明：依赖段写明所需工具并引用本文件（环境依赖总览）的登记表即可，不重复安装步骤。

## 异常与兼容

- 外部 CLI 缺失或版本不符时由 `doctor --check` 与 `assets-doctor` 报告，不自动安装或修改全局环境（R39）。
- 插件内依赖声明与引用必须保持插件闭合（R17/R18），使用 `uv run --project <plugin-root>` 解析插件环境。

## 备选与取舍

- CLI 数量与 MCP 清单在 Lean v2 冻结为 **10 CLI / 2 MCP**；新增或替换工具必须先更新 [插件跨平台标准](../spec/0001-plugin-cross-platform-standard.md)、`agent-map.yaml` 与 `registry.yaml`，再同步本表。

## 验证

### 自动化工具链（scripts/，全部只读）

三个工具职责严格分离，互不重叠：

| 命令 | 脚本 | 职责 | 网络 | 耗时 |
|---|---|---|---|---|
| `skill-doctor` | `scripts/skill-doctor.mjs` | **有效性 + 注册完整性**：扫描 `plugins/<plugin>/skills/<skill>/SKILL.md`（排除图表辅助目录与退役技能），按 realpath 去重；检查缺失 `SKILL.md`、断链注册、二进制、守护进程、venv 与依赖 → READY·DEGRADED·UNAVAILABLE | 零网络 | 通常 <250ms |
| `skill-update-check` | `scripts/skill-update-check.py` | **更新聚合（Mode 1，R40–R45）**：本地 CLI + `state.json` 账本，按五类来源只读采集变更并输出 `updated` / `unchanged` / `error` / `skipped` 分级结果 | 只读（除本地 `state.json`） | ~1-3s |
| `skillctl` | `scripts/skillctl` | **生命周期**：契约 lint / 清单巡检 / 5 阶段安全移除 / 归档恢复 | 零网络 | 毫秒级 |

`doctor` 与 `assets-doctor` 提供声明式健康断言与插件资产巡检；`skill-update-check` 负责多源更新聚合。

### 更新聚合通道（Mode 1，R40–R45）

- **形态**：`scripts/skill-update-check.py` 是本地 CLI + `state.json` 状态账本，不引入常驻服务、Docker 监控栈或自动推送（R40）；除写入本地 `state.json` 外，不修改被监控仓库、包索引、MCP 服务或网页。
- **五类监控源**：

| 监控源 | 首选采集方式 | 回退方式 / 约束 |
|---|---|---|
| GitHub 仓库 | `releases.atom` | `commits/<branch>.atom`；不以匿名 REST API 作为默认通道（R41） |
| MCP Server | npm registry、PyPI JSON、远程 endpoint 健康检查 | 与当前已安装版本及本地配置比对 |
| 外部 SKILL | `npx skills check` | `skills-check`、锁定仓库 GitHub Atom |
| 外部 Plugin | 远程 `marketplace.json`、`plugin.json` 条件 GET | `ETag` / `If-None-Match` |
| Web 与期刊通知 | RSS/Atom | 条件 HTTP + CSS selector 提取公告区并计算规范化文本 SHA-256（R42） |

- **账本与输出契约**：`state.json`（`schema_version: 1`）为每个来源持久化 `version`、`etag`、`hash` 与 `checked_at`（不适用字段为 `null`），原子替换写入，损坏时先备份再重建（R43）；`--only-changed --format markdown|json` 仅输出发生变化的来源（R44）；单源失败不中断其他来源并区分 `updated` / `unchanged` / `error` / `skipped`，`--no-network` 不发起任何网络请求（R45）；输出只含服务名、版本、状态与公开 URL，不打印凭据（R46）。

**新增外部依赖时**：① 本表登记版本与用途 → ② 技能 frontmatter 声明 `metadata.requires-bins`
→ ③ 在 `registry.yaml` 登记健康断言（`check_cmd`、`asserts`），并按需在 `scripts/skill-update-check.py` 的源配置（默认源或 `--config`）登记监控，即可纳入自动检查。

> **版本基线**：本表为工具登记说明，实际版本断言以 `registry.yaml` 与 `doctor` / `assets-doctor` 的只读检查结果为准；发现漂移时同步更新本表对应行。

## 待确认

- 无（已于 2026-08-29 定稿冻结；2026-12-15 同步 Lean v2 工具链与 R40–R45 更新聚合描述，无开放阻塞项）。未在 `registry.yaml` 登记的工具不得作为运行依赖，退役工具不得回流。
