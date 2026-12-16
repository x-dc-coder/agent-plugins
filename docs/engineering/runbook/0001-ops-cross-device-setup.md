# 跨设备环境搭建手册

> 状态：active · 日期：2026-12-15 · Scope：ops
>
> 本手册回答：在一台**新设备**（Linux/WSL 或 Windows）上，如何从零搭起 `agent-plugins`（Lean v2）的运行环境。
> 仓库结构与规范见 [AGENTS.md](../../../AGENTS.md) 与 [插件跨平台标准](../spec/0001-plugin-cross-platform-standard.md)；
> 日常同步与依赖管理入口见 [README.md](../../../README.md)。

---

## 触发条件与现象

### 一、从零搭建总览（4 步）

```
① 前置工具（git + uv + node + 10 个保留 CLI）
② 克隆仓库到目标位置并启用提交门禁
③ 安装依赖（根 uv sync + 插件 uv sync + 外部工具）
④ 全量验证（5 步 pre-commit + doctor + assets-doctor）
```

---

## 前置检查

### 二、① 前置工具

Lean v2 冻结保留 **10 个 CLI**（`registry.yaml` 为健康断言事实源）：

| 工具 | 用途 | Linux / WSL | Windows |
|------|------|-------------|---------|
| **git** | 克隆/同步与提交门禁基座 | `sudo apt install git` | Git for Windows / `winget install Git.Git` |
| **uv** | Python 环境与依赖管理 | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | `irm https://astral.sh/uv/install.ps1 \| iex` |
| **node** | mmdc 等 npm CLI 运行时 | `sudo apt install nodejs npm` 或 nvm | `winget install OpenJS.NodeJS` |
| **gh** | GitHub 认证与远端操作 | 官方安装（`~/.local/bin/gh`） | `winget install GitHub.cli` |
| **mmdc** | `diagram` 时序图渲染 | `npm install -g @mermaid-js/mermaid-cli` | 同左（需 node） |
| **graph-easy** | `diagram` ASCII 草稿渲染 | `sudo apt install libgraph-easy-perl graphviz` | 按 graphviz/graph-easy 发行包安装 |
| **codegraph** | 代码知识图谱与 `serve --mcp` | 官方 installer（`~/.codegraph/versions/`） | 同左或按官方说明安装 |
| **grok** | 宿主 CLI / 消费端 | Grok Build CLI | 同左 |
| **codex** | 宿主 CLI / 消费端 | pnpm 全局（`~/.local/share/pnpm`） | 同左 |
| **claude** | 宿主 CLI / 消费端 | Claude Code CLI | 同左 |

> WSL 侧安装后记得 `source ~/.bashrc` 使 uv/node 进入 PATH。CLI 版本与可用性通过 `uv run python scripts/doctor --check --format json` 复核。

---

## 执行步骤

### 三、② 克隆仓库

仓库地址以远端配置为准，以下示例将仓库放在 `~/projects/agent-plugins`：

```bash
# Linux / WSL
git clone <repository-url> ~/projects/agent-plugins

# Windows（PowerShell）
git clone <repository-url> "$env:USERPROFILE\projects\agent-plugins"
```

克隆后立即启用提交门禁（WSL 与 Windows 各执行一次）：

```bash
cd ~/projects/agent-plugins && git config core.hooksPath githooks
```

> 仓库自带 `.gitattributes`，所有文本文件统一 LF，Windows checkout 不会产生 CRLF 问题。
> 仓库根目录当前为 **6 个插件、7 个活跃技能、4 个图表辅助目录**（4 个核心插件 / 5 个核心技能 + 2 个独立孵化插件 / 2 个技能），禁止在仓库根平铺技能目录。

- **预期结果**：`git clone` 退出码为 `0`；`git config --get core.hooksPath` 输出 `githooks`；仓库根包含 `plugins/`、`scripts/`、`agent-map.yaml` 与 `registry.yaml`。
- **失败判据**：克隆非零退出、钩子路径为空或不是 `githooks` 时停止后续步骤；重新克隆或在仓库根补执行 `git config core.hooksPath githooks` 后再继续。

---

### 四、③ 安装依赖与提交门禁

#### 根环境与插件环境

```bash
cd ~/projects/agent-plugins
uv sync                                            # 按 pyproject.toml + uv.lock 建立根 .venv
uv sync --project plugins/diagram-drawing          # 含 Python 的核心插件独立环境
uv sync --project plugins/doc-craft                  # 独立孵化插件 docraft（DocCraft）的纯 CLI 源码包
```

根治理脚本使用仓库根环境：

```bash
cd ~/projects/agent-plugins && uv run python scripts/<script>.py ...
```

含 Python 的插件使用插件自己的 `pyproject.toml`，不依赖调用者当前目录，也不要求各辅助目录单独建 `.venv`：

```bash
uv run --project plugins/diagram-drawing python ...
uv run --project plugins/doc-craft wp-formatter --help
```

#### 6 个插件与 7 个活跃技能（4 核心基线 + 2 独立孵化）

| 插件 | 可见性 | 生命周期 | 活跃技能 | 说明 |
|------|--------|----------|----------|------|
| `plugins/diagram-drawing/` | `public` | active | `diagram` | 核心基线；ER、模块、时序、用例四类图表；`skills/diagram/scripts/` 下有 4 个辅助目录 |
| `plugins/dsh-plugin-dev/` | `private` | active | `dsh-plugin-troubleshooting`、`dsh-ui-optimization` | 核心基线；DSH 插件开发与界面优化 |
| `plugins/agent-infra/` | `private` | active | `agent-infra` | 核心基线；Agent 基础设施管理 |
| `plugins/task-hub/` | `private` | active | `task-hub` | 核心基线；个人任务中心与跨会话任务管理 |
| `plugins/subagent-dispatch/` | `private` | incubating | `subagent-dispatch` | 独立孵化插件（原 `grok-dispatch`，`category: standalone`）；外部模型子代理派发与协同工作流 |
| `plugins/doc-craft/` | `private` | incubating | `wp-formatter` | 独立孵化插件 DocCraft（原 `wp-formatter`，`category: standalone`）；docx 格式检查、修复与视觉验收，纯 CLI 源码包 `src/formatter/` |

前 4 个插件与 5 个技能构成核心基线；后 2 个插件为私有独立孵化插件（`category: standalone`、`lifecycle: incubating`），各带 1 个活跃技能。全仓合计 6 个插件 / 7 个活跃技能 / 4 个图表辅助目录。

`diagram` 的 4 个辅助目录 `diagram-er`、`diagram-module`、`diagram-sequence`、`diagram-usecase` 不是独立技能，不得包含 `SKILL.md`。双端 Manifest、根 Marketplace 与 `.agents/plugins.json` 由 `scripts/plugin-catalog.py` 生成，禁止手工编辑。

#### 提交门禁（5 步）

`githooks/pre-commit` 每次提交依次运行：

1. `uv run python scripts/plugin-catalog.py --check`：双端 Manifest、Marketplace 与 `.agents/plugins.json` 零漂移
2. `uv run python scripts/validate.py plugins`：核心基线 4 插件 / 5 技能 + 已登记独立插件（当前 2 个）/ 总计 6 插件 / 7 活跃技能 / 4 辅助目录及跨端契约（R01–R18、R55）
3. `uv run python scripts/skills-sync --check`：插件技能布局与 `agent-map.yaml` 零漂移
4. `uv run python scripts/mcp-apply.py --check`：仅 `codegraph` 全局临时声明，无 SSE 与 `context7` 自定义包装
5. `uv run python -m pytest`：全量测试通过

可手动一次跑全五项：

```bash
cd ~/projects/agent-plugins
uv run python scripts/plugin-catalog.py --check
uv run python scripts/validate.py plugins
uv run python scripts/skills-sync --check
uv run python scripts/mcp-apply.py --check
uv run python -m pytest
```

- **预期结果**：三次 `uv sync`（根、`plugins/diagram-drawing`、`plugins/doc-craft`）均退出码 `0`；上述五项门禁全部退出码 `0`，无漂移、契约错误或测试失败；`skills-sync --check` 输出包含 `[plugins] 6 个插件 / 7 个活跃技能` 且核心基线契约一致。
- **失败判据**：任一 `uv sync` 失败或任一提交门禁退出码非 `0`（生成物漂移、契约违规、清单不一致、测试失败）即停止后续步骤；按「止血与回滚」恢复环境并修复首个失败项，禁止跳过门禁继续。

#### MCP 与外部工具

- 仅保留 2 个 MCP：`codegraph`（全局临时 stdio，`codegraph serve --mcp`，由 `scripts/mcp-apply.py` 声明式管理）与 `context7`（官方 Marketplace 插件）。
- 外部工具按上表安装实际用到的 CLI；`mmdc`、`graph-easy` 为图表能力按需依赖，`codegraph` 为代码检索依赖。

---

### 五、④ 配置密钥/凭据与全局忽略

- 仓库与插件内禁止提交明文凭据；MCP 与工具配置中的秘密只使用环境变量引用，不写入插件 Manifest。
- 机器级全局忽略（产物兜底，规则见 [技能输出规范](../spec/0006-skill-output-convention.md) C-14）：

```bash
grep -q 'agent-plugins 运行产物' ~/.gitignore_global 2>/dev/null || cat >> ~/.gitignore_global <<'EOF'

# ── agent-plugins 运行产物（勿提交；规则见 docs/engineering/spec/0006-skill-output-convention.md C-14）──
skills-output/*
paper-conversion/*
paper-merged/*
EOF

git config --global core.excludesFile ~/.gitignore_global
```

- **预期结果**：`git config --get core.excludesFile` 返回 `~/.gitignore_global`（或展开后的绝对路径），且该文件包含 `skills-output/*`、`paper-conversion/*`、`paper-merged/*` 三条规则。
- **失败判据**：`core.excludesFile` 未设置或忽略文件缺少上述规则时，重新执行本步追加规则与 `git config --global core.excludesFile ~/.gitignore_global`；不得以 `git add -f` 绕过产物忽略。

> 指定产物转正的方法（`git add -f` / `!` 反选 / 审计命令）见 [技能输出规范](../spec/0006-skill-output-convention.md) C-14。

---

## 止血与回滚

- 依赖或门禁异常时，先保留现场并回退本批改动：用 `git restore` / `git revert` 恢复工作树，删除异常 `.venv` 后重新执行 `uv sync` 与 `uv sync --project plugins/diagram-drawing`。
- MCP 配置异常时由 `scripts/mcp-apply.py` 从 `.bak-<timestamp>` 备份或受控标记块恢复，禁止手工改写受控块。
- 任一提交门禁失败即停止后续提交，修复后重新执行完整 5 步门禁。

---

## 恢复验证

### 六、全量验证

```bash
cd ~/projects/agent-plugins
uv sync
uv run python scripts/plugin-catalog.py --check
uv run python scripts/validate.py plugins
uv run python scripts/skills-sync --check
uv run python scripts/mcp-apply.py --check
uv run python -m pytest
uv run python scripts/doctor --check --format json
uv run python scripts/assets-doctor --check --offline
```

按需复核核心 CLI：

```bash
for t in uv node git gh mmdc graph-easy codegraph grok codex claude; do
  printf '%-12s' "$t:"; "$t" --version 2>/dev/null | head -1 || echo "缺失"
done
```

---

### 七、平台差异注意点

| 主题 | Linux / WSL | Windows |
|------|-------------|---------|
| **行尾** | 无感 | `.gitattributes` 已统一 LF；不要用 `core.autocrlf true` |
| **Python 环境** | 仓库根 `uv run` + 插件 `uv run --project <plugin-root>` | 同左；不依赖辅助目录独立 `.venv` 符号链接 |
| **插件发现** | 宿主原生发现 `plugins/<plugin>/skills/<skill>/SKILL.md` | 同左；生成物以 `plugin-catalog.py --check` 校验 |
| **符号链接** | 公开导出树禁止符号链接与 junction | 同左；导出前确认无重解析点 |
| **同步方式** | `git pull` | 同左；同机 WSL→Windows 可用 rsync 落盘 |

---

### 八、常见问题

- **`uv run` 报找不到包** → 未在仓库根或插件根执行；先 `cd ~/projects/agent-plugins`，插件命令加 `--project plugins/<plugin>`。
- **提交被拦截** → 按 5 步 pre-commit 逐项执行并修复首个失败项；确认已启用 `git config core.hooksPath githooks`。
- **`doctor` 报告 CLI 缺失** → 按前置工具表安装对应 CLI；`doctor` 只读检查，不会自动安装或升级。
- **插件未被宿主发现** → 运行 `uv run python scripts/plugin-catalog.py --check` 与 `validate.py plugins`，确认 Manifest、Marketplace 与 `.agents/plugins.json` 已由生成器产出。
- **图表辅助目录被误当成技能** → 4 个辅助目录不得包含 `SKILL.md`；当前活跃技能共 7 个（4 个核心插件 5 个 + 2 个独立孵化插件 2 个）。
