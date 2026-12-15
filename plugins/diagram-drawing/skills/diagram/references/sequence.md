# UML 时序图生成 Skill

## 核心目标

根据用户描述的系统交互流程，生成 **Mermaid sequenceDiagram** 代码，并渲染为符合论文要求的 PNG 图片。

## 设计风格

- **背景**：白色
- **线条**：黑色
- **文本**：黑色
- **风格**：学术论文用，简洁清晰

## 输出格式

**输出 Mermaid sequenceDiagram 代码**，并可选择渲染为 PNG。

### 基础语法

```mermaid
%%{init: {'themeVariables': { 'fontFamily': 'SimSun, Noto Serif CJK SC, serif', 'fontSize': '12px'}}}%%
sequenceDiagram
    actor 用户
    participant 前端
    participant 后端
    participant 数据库

    用户->>前端: 打开页面
    前端->>后端: GET /api/data
    后端->>数据库: SELECT * FROM ...
    数据库-->>后端: 返回结果
    后端-->>前端: JSON 响应
    前端-->>用户: 展示数据
```

### 箭头类型

| 语法 | 含义 |
|------|------|
| `->>` | 实线箭头（同步调用） |
| `-->>` | 虚线箭头（返回/异步） |
| `->>+` | 实线箭头 + 激活（开始执行） |
| `-->>-` | 虚线箭头 + 去激活（执行完毕） |

## 生成 PNG

### 方式一：直接渲染 .mmd 文件

```bash
mmdc -i sequence.mmd -o sequence.png -b white -s 2
```

### 方式二：使用 `diagram-sequence` 辅助目录的 CLI（推荐）

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-sequence
uv run --project <plugin-root> python -m scripts.cli \
  --json-file sequence/json/login.json
```

产物默认落 `<cwd>/skills-output/drawing/<timestamp>/diagram-sequence/sequence-diagram.png`，中间 `.mmd` 与 PNG 同目录。完整路径约定见 [产物输出规范](output-convention.md)。

如需自定义路径：

```bash
uv run --project <plugin-root> python -m scripts.cli \
  --json-file sequence/json/login.json \
  --output <自定义路径>.png
```

`--out` 与 `--output` 等价；不带扩展名的路径会被视为目录并追加默认文件名。

## JSON 文件规范

### 基本结构

所有生成的时序图均包含统一的字体配置（宋体 12px），确保与论文风格一致。

```json
{
  "title": "用户登录时序图",
  "participants": [
    {"name": "用户", "type": "actor"},
    {"name": "前端组件", "type": "participant"},
    {"name": "后端服务", "type": "participant"},
    {"name": "数据库", "type": "database"}
  ],
  "messages": [
    {"from": "用户", "to": "前端组件", "text": "输入账号密码"},
    {"from": "前端组件", "to": "后端服务", "text": "POST /login"},
    {"from": "后端服务", "to": "数据库", "text": "查询用户信息"},
    {"from": "数据库", "to": "后端服务", "text": "返回用户记录", "dashed": true},
    {"from": "后端服务", "to": "后端服务", "text": "验证密码", "activate": true},
    {"from": "后端服务", "to": "前端组件", "text": "返回Token", "dashed": true, "deactivate": true},
    {"from": "前端组件", "to": "用户", "text": "登录成功", "dashed": true}
  ]
}
```

### 字段说明

- `title`: 时序图标题（可选）
- `participants`: 参与者列表
  - `name`: 参与者名称
  - `type`: 类型，可选 `actor`（人形）、`participant`（矩形）、`database`（圆柱）
- `messages`: 消息列表
  - `from`: 发送方
  - `to`: 接收方
  - `text`: 消息内容（简洁，不超过15字）
  - `dashed`: 是否虚线（返回消息设为 true）
  - `activate`: 是否激活接收方生命周期
  - `deactivate`: 是否去激活发送方生命周期
  - `note`: 备注文字（可选，显示在消息旁）

## 示例

### 用户在线选座时序图

```json
{
  "title": "用户在线选座时序图",
  "participants": [
    {"name": "用户", "type": "actor"},
    {"name": "前端组件", "type": "participant"},
    {"name": "后端服务", "type": "participant"},
    {"name": "数据库", "type": "database"}
  ],
  "messages": [
    {"from": "用户", "to": "前端组件", "text": "打开购票页面"},
    {"from": "前端组件", "to": "后端服务", "text": "请求排片信息和座位布局"},
    {"from": "后端服务", "to": "数据库", "text": "findById获取排片详情"},
    {"from": "数据库", "to": "后端服务", "text": "返回排片详情", "dashed": true},
    {"from": "后端服务", "to": "前端组件", "text": "返回座位预订列表", "dashed": true},
    {"from": "用户", "to": "前端组件", "text": "选择座位"},
    {"from": "前端组件", "to": "前端组件", "text": "触发handleSelect"},
    {"from": "前端组件", "to": "后端服务", "text": "提交购物车"},
    {"from": "后端服务", "to": "数据库", "text": "创建购物车记录"},
    {"from": "数据库", "to": "后端服务", "text": "创建成功", "dashed": true},
    {"from": "后端服务", "to": "前端组件", "text": "返回成功响应", "dashed": true},
    {"from": "前端组件", "to": "用户", "text": "显示加入购物车成功", "dashed": true}
  ]
}
```

生成命令：

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-sequence
uv run --project <plugin-root> python -m scripts.cli \
  --json-file sequence/json/seat-select.json
```

## 环境管理

```bash
uv sync --project <plugin-root>
```

- Python 依赖由插件根目录的 `pyproject.toml` 管理
- 渲染 PNG/SVG 需要外部命令 `mmdc`（Mermaid CLI）
- 支持 `--format png|svg`，SVG 可直接嵌入 Word 无损缩放

## 自检清单

输出前检查：

- [ ] 参与者名称简洁清晰
- [ ] 消息方向正确（请求→实线，返回→虚线）
- [ ] 生命周期激活/去激活配对正确
- [ ] 消息文字不超过15字
- [ ] 背景为白色（`-b white`）
- [ ] 图片导出为 PNG 或 SVG 格式
