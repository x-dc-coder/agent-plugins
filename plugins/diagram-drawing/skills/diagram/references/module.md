> **说明：** `--downsample` 参数默认关闭，默认输出高分辨率（4x 渲染，不下采样）。如需标准分辨率，请显式添加 `--downsample`。

# 功能模块图生成 Skill

## 工作流程

1. **获取模块结构**
   - 基于用户提供的系统功能模块信息
   - 整理为树形层次结构

2. **创建 JSON 文件**
   - 在用户工作目录下创建，例如 `module/json/<module_name>.json`
   - 使用树形结构描述功能模块层次

3. **生成模块图**
   - 使用 `diagram-module` 辅助目录的 CLI 生成 PNG
   - 默认输出路径：`<cwd>/skills-output/drawing/<timestamp>/diagram-module/module-diagram.png`
   - 完整路径约定见 [产物输出规范](output-convention.md)

## JSON 文件规范

### 基本结构

```json
{
  "tree": {
    "name": "系统名称",
    "children": [
      {
        "name": "模块A",
        "children": [
          {"name": "子模块A1"},
          {"name": "子模块A2"}
        ]
      },
      {"name": "模块B"}
    ]
  }
}
```

### 字段说明

- `name`: 模块名称（简洁明了）
- `children`: 子模块数组（可选）
- 支持多级嵌套，建议不超过 3 层

## 样式说明

- **根节点（第一层）**：水平文字
- **子节点（第二层及以下）**：竖直文字（从上到下排列）
- **学术紧凑风格**：纯黑色边框，白色背景

## 模块图生成命令

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-module
uv run --project <plugin-root> python -m scripts.cli \
  --json-file module/json/ecommerce.json
```

产物默认落 `<cwd>/skills-output/drawing/<timestamp>/diagram-module/module-diagram.png`。如需自定义路径：

```bash
uv run --project <plugin-root> python -m scripts.cli \
  --json-file module/json/ecommerce.json \
  --output <自定义路径>.png
```

`--out` 与 `--output` 等价；不带扩展名的路径会被视为目录并追加默认文件名。

## 示例

### 电商系统功能模块

```json
{
  "tree": {
    "name": "电商系统",
    "children": [
      {
        "name": "用户管理",
        "children": [
          {"name": "用户注册"},
          {"name": "用户登录"},
          {"name": "个人信息"}
        ]
      },
      {
        "name": "商品管理",
        "children": [
          {"name": "商品浏览"},
          {"name": "商品搜索"},
          {"name": "商品详情"}
        ]
      },
      {
        "name": "订单管理",
        "children": [
          {"name": "购物车"},
          {"name": "订单创建"},
          {"name": "订单查询"}
        ]
      }
    ]
  }
}
```

生成命令：

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-module
uv run --project <plugin-root> python -m scripts.cli \
  --json-file module/json/ecommerce.json
```

## 分辨率说明

默认输出高分辨率图片（推荐用于论文），渲染后不下采样。如需标准分辨率输出，可添加 `--downsample` 参数：

```bash
uv run --project <plugin-root> python -m scripts.cli --json-file module.json --downsample
```

## 依赖安装

```bash
uv sync --project <plugin-root>
```
