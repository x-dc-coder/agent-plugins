---
name: task-hub
description: >-
  本地快捷任务管理与全局任务中心调度：跨会话管理任务、新建任务、编辑任务全字段、智能识别依赖关系、
  查询待办与就绪任务、更新进度、导出报表及生成看板。当用户在任意会话需要新建任务、编辑任务
  （标题/截止日/优先级/排期/依赖）、查看任务、推进任务状态（start/done/wait）、推断或调整依赖
  关系、或询问任务安排/计划时使用本技能。
license: MIT
compatibility: Requires python3 and git; taskctl lives in the user's external task hub directory configured by TASKHUB_DIR.
metadata:
  plugin: task-hub
  version: "1.0.0"
  requires-bins: "python3, git"
  related-skills: ""
---

# task-hub · 跨会话快捷任务管理技能

本技能为所有会话提供对本地统一任务中心（`task-hub`）的安全、快捷调用。无论当前会话位于哪个工作目录，均可通过统一入口、确定性拓扑规则与语义理解进行任务全生命周期管理（创建、编辑、依赖推断、状态流转、看板呈现）。

## 核心设计与执行约定

1. **零服务 / 零数据库**：任务存储于 Markdown（一行一任务），由本地 Git 自动原子提交追踪变更与事件流。
2. **唯一写入口**：所有写操作一律经由 `taskctl`，严禁 Agent 自行直接编辑 `tasks/*.md`，以确保事件流、时间推导与 Git 提交的完整性。
3. **全局调用路径**：
   - Hub 位置由环境变量 `TASKHUB_DIR` 指定（在用户环境中配置为实际任务库目录）。
   - 任务数据属于外部资产库，不写入图表产物树。
   - 任意目录下的统一调用方式：

     ```bash
     python3 "$TASKHUB_DIR/taskctl" <子命令> [参数...]
     ```

   - PowerShell 环境可使用 `python "$env:TASKHUB_DIR/taskctl" <子命令> [参数...]`。
   - 若 `TASKHUB_DIR` 未设置，先向用户确认任务库目录，不猜测个人路径。

## 核心工作流

详细命令与参数示例见 [references/taskctl-commands.md](references/taskctl-commands.md)。

### 1. 新建任务（支持智能识别前置依赖）

- 快速新建并自动挂前置：`taskctl add "<标题>" --project <项目名> --auto-dep`
- 先看依赖建议再确认创建：`taskctl deps-suggest "<标题>" --project <项目名>`，确认后用 `--dep` 指定或 `--auto-dep` 创建。
- 支持带时间组件创建：`--due <日期>` 为承诺截止日（唯一能产生逾期的组件）；`--schedule "<开始> ~ <结束>"` 为排期区间。

### 2. 任务编辑（全字段修改与依赖重设）

- `taskctl set <ID> --title ... --pri ... --due ... --schedule ... --tag ... --note ...`
- 链接管理：`taskctl link <ID> <URL>` 自动识别平台归属；`taskctl link <ID>` 只读查看；`taskctl link <ID> --rm` 清除。
- 依赖全量覆盖：`taskctl set <ID> --dep "PRJ-02, PRJ-03(soft)"`；智能补充：`taskctl set <ID> --auto-dep`。
- 依赖增量微调：`taskctl dep <ID> --add <UPSTREAM_ID> [--soft]` / `taskctl dep <ID> --rm <UPSTREAM_ID>`。
- 跨领域移动：`taskctl move <ID> <new_track>`。
- 看板内可视化编辑：运行 `taskctl serve` 启动本地写回桥后，在浏览器看板中点击任务节点即可在右侧表单修改并实时回写。

### 3. 智能依赖识别机制

1. **引擎规则与拓扑智能（确定性、可解释、防死锁）**：
   - **项目未完成链尾推断**：遍历项目任务拓扑，定位入度为 0 的未完成叶子任务作为新任务的自然前置。
   - **显式 ID / 项目引用扫描**：识别标题与备注中出现的已有任务 ID 或已知项目，优先关联。
   - **三色标记 DFS 环路防范**：绑定前在拓扑沙箱中模拟，检测到环依赖时告警并跳过，保持图结构无环。
   - **级联推导（`derive`）**：推导最早开始时间（`est`）、预计完成时间（`eta`）、挂起状态（`suspended`）与逾期风险（`ovd`）。
2. **语义认知智能（Agent 会话层理解因果）**：
   - 当用户用自然语言描述任务依赖时（如"我准备做登录页面，需要先等用户表结构迁移好"），理解业务因果后调用 `taskctl add --dep ...` 或 `--auto-dep` 落地，形成语义因果加拓扑校验的双保险。

### 4. 查询与行动推进

- 查看就绪任务：`taskctl ready`
- 查看任务清单：`taskctl ls [--project <项目>] [--status doing]`
- 查看详情与上下游血缘：`taskctl show <TASK_ID>`
- 按平台归属查询链接任务：`taskctl links [--platform github]`
- 状态推进：`start` / `done` / `wait` / `progress` / `comment`
- 全系统依赖体检：`taskctl verify`
- 生成看板与周报：`taskctl board`、`taskctl export --format advisor --days 7`

## 领域（Track）与标识规则

| Track 代号 | 领域名称 | ID 前缀 | 存储文件 |
|---|---|---|---|
| `projects` | 项目任务 | `PRJ-` | `tasks/projects.md` |
| `dsh` | DSH 生态 | `DSH-` | `tasks/dsh.md` |
| `paper` | 论文科研 | `PAPER-` | `tasks/paper.md` |
| `infra` | 基础设施 | `INFRA-` | `tasks/infra.md` |
| `skills` | 技能工具 | `SKILL-` | `tasks/skills.md` |
| `inbox` | 收集箱 | `INBOX-` | `tasks/inbox.md` |

## 安全边界

- 默认只读查询；写入操作通过 `taskctl` 原子提交。
- 破坏性操作（删除、批量重置依赖）前先说明影响面并取得用户确认。
- 不在命令或回复中写死个人目录路径，统一使用 `TASKHUB_DIR`。
