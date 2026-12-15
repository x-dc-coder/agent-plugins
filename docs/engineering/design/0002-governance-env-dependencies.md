# SKILL 环境依赖总览（环境依赖.md）

> 状态：adr · 日期：2026-08-29 · Scope：governance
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

正文声明：依赖段写“依赖见 `环境依赖.md` 依赖登记表”并指明所需工具即可，不重复安装步骤。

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
| `skill-doctor` | `scripts/skill-doctor.mjs` | **有效性 + 注册完整性**：扫描 `plugins/*/skills/*/SKILL.md` 与各 Agent 技能根，按 realpath 去重；检查缺失 `SKILL.md`/断链注册、二进制、守护进程、venv 与依赖 → READY·DEGRADED·UNAVAILABLE | 零网络 | 通常 <250ms |
| `skill-update-check` | `scripts/skill-update-check.py` | **版本**：npm / pypi / github / self / baseline 五类通道扫更新 + 环境依赖.md 登记漂移 | 只读 | ~1-3s |
| `skillctl` | `scripts/skillctl` | **生命周期**：契约 lint / 死链清理 / 5 阶段安全移除 / 秒级回滚 | 零网络 | 毫秒级 |

`doctor` 与 `assets-doctor` 提供声明式健康断言与插件资产巡检；`skill-update-check` 负责多源更新聚合。

**新增外部依赖时**：① 本表登记版本 → ② 技能 frontmatter 声明 `metadata.requires-bins`
→ ③ 在 `registry.yaml` 与 `scripts/skill-update-check.py` 的 `TRACKED_DEPS` 登记断言与升级命令，即可纳入自动检查。

> **登记漂移**：本表版本会被 `skill-update-check` 作为基线比对；发现漂移时同步更新本表即可。

## 待确认

- 无；未在 `registry.yaml` 登记的工具不得作为运行依赖，退役工具不得回流。
