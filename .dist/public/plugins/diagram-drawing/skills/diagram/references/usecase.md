> **说明：** `--downsample` 参数在 `diagram-er`、`diagram-module`、`diagram-usecase` 中语义一致：默认输出高分辨率，`--downsample` 为 opt-in 降至 1x。

# 用例图

## 工作流程

1. **获取用例信息**
   - 确定系统的参与者（Actor）
   - 收集该参与者的所有用例（UseCase）

2. **创建 JSON 文件**
   - 在用户工作目录下创建，例如 `usecase/json/<usecase_name>.json`
   - 使用简洁格式（单参与者）

3. **生成用例图**
   - 使用 `diagram-usecase` 辅助目录的 CLI 生成 PNG
   - 默认输出路径：`<cwd>/skills-output/drawing/<timestamp>/diagram-usecase/usecase-diagram.png`
   - 完整路径约定见 [产物输出规范](output-convention.md)

## JSON 文件规范

### 简洁格式（推荐，单参与者）

```json
{
  "actor": "用户",
  "usecases": ["登录系统", "重置密码", "商品下单", "退出系统"]
}
```

### 字段说明

- `actor`: 参与者名称（单数，如"用户"、"管理员"）
- `usecases`: 用例名称数组，**限制 3-6 个用例**（不得低于 3 个，不得超过 6 个）

## 样式说明

- **参与者（Actor）**：火柴人图标 + 下方名称
- **用例（UseCase）**：水平椭圆 + 内部居中文字
- **关联**：带箭头的直线（从参与者指向用例）
- **学术风格**：黑白配色，清晰简洁

## 学术规范

本科论文中，**一个用例图只展示一个参与者**（Actor）及其相关用例：

- 保持图表简洁清晰
- 每图聚焦一个用户角色
- 多个角色分多个图展示
- **用例数量限制**：每个参与者的用例数量应控制在 **3-6 个** 之间，不得少于 3 个，也不宜超过 6 个

## 输出质量

- 默认输出**高分辨率** PNG（8x 渲染，不下采样），嵌入 150 DPI 元数据
- Word 导入后自动缩放至页面宽度，等效 ~400 DPI，确保打印清晰
- 如需低分辨率输出（1x 下采样），可加 `--downsample` 参数

## 用例图生成命令

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-usecase
uv run --project <plugin-root> python -m scripts.cli \
  --json-file usecase/json/user.json
```

产物默认落 `<cwd>/skills-output/drawing/<timestamp>/diagram-usecase/usecase-diagram.png`。如需自定义路径：

```bash
uv run --project <plugin-root> python -m scripts.cli \
  --json-file usecase/json/user.json \
  --output <自定义路径>.png
```

`--out` 与 `--output` 等价；不带扩展名的路径会被视为目录并追加默认文件名。

## 示例

### 用户用例

```json
{
  "actor": "用户",
  "usecases": ["登录系统", "重置密码", "商品下单", "退出系统"]
}
```

生成命令：

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-usecase
uv run --project <plugin-root> python -m scripts.cli \
  --json-file usecase/json/user.json
```

### 管理员用例（另一个图）

```json
{
  "actor": "管理员",
  "usecases": ["用户管理", "订单审核", "数据统计", "系统配置"]
}
```

生成命令：

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-usecase
uv run --project <plugin-root> python -m scripts.cli \
  --json-file usecase/json/admin.json
```

## 多参与者格式（向后兼容）

如需多参与者，使用完整格式：

```json
{
  "actors": ["用户", "管理员"],
  "usecases": ["登录系统", "重置密码", "商品下单", "退出系统"],
  "relations": [
    ["用户", "登录系统"],
    ["用户", "重置密码"],
    ["管理员", "商品下单"]
  ]
}
```

## 依赖安装

```bash
uv sync --project <plugin-root>
```
