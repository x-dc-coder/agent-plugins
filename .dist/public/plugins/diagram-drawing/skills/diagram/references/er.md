> **说明：** `--downsample` 参数默认关闭，默认输出高分辨率（4x 渲染，不下采样）。如需标准分辨率，请显式添加 `--downsample`。

# ER 图生成 Skill（单表）

## 工作流程

1. **获取表结构**
   - 优先使用数据库元数据工具读取准确表结构
   - 如无工具，可基于用户提供的表结构信息或 SQL DDL

2. **创建 SQL 文件**
   - 在用户工作目录下创建，例如 `sql/<table_name>.sql`
   - 为每个字段添加简短注释（`COMMENT`），说明字段用途
   - 使用标准 MySQL DDL 语法

3. **生成 ER 图**
   - 使用 `diagram-er` 辅助目录的 CLI 生成 PNG
   - 默认输出路径：`<cwd>/skills-output/drawing/<timestamp>/diagram-er/er-diagram.png`
   - 完整路径约定见 [产物输出规范](output-convention.md)

## SQL 文件规范

### 基本结构

```sql
CREATE TABLE users (
    id INT PRIMARY KEY COMMENT '用户ID',
    username VARCHAR(50) NOT NULL COMMENT '用户名',
    email VARCHAR(100) COMMENT '邮箱地址',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP COMMENT '创建时间'
);
```

### 字段注释原则

- 简短清晰（2-10 个字符为佳）
- 说明字段的业务含义

### 支持的语法

- `CREATE TABLE` 语句
- 列级约束：`PRIMARY KEY` / `UNIQUE` / `NOT NULL` / `DEFAULT`
- 列注释：`COMMENT '...'`
- 表级约束：`PRIMARY KEY (...)`

## ER 图生成命令

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-er
uv run --project <plugin-root> python -m scripts.cli \
  --sql-file sql/users.sql
```

产物默认落 `<cwd>/skills-output/drawing/<timestamp>/diagram-er/er-diagram.png`。如需自定义路径：

```bash
uv run --project <plugin-root> python -m scripts.cli \
  --sql-file sql/users.sql \
  --output <自定义路径>.png
```

`--out` 与 `--output` 等价；不带扩展名的路径会被视为目录并追加默认文件名。

## 主键显示规则

- 列级主键：`id INT PRIMARY KEY`，属性名自动加下划线
- 表级主键：`PRIMARY KEY (id)`，同样会加下划线
- 有 `COMMENT` 的字段优先显示注释内容

## 示例

### 用户表

```sql
CREATE TABLE users (
    id INT PRIMARY KEY COMMENT '用户ID',
    name VARCHAR(50) COMMENT '姓名',
    email VARCHAR(100) COMMENT '邮箱',
    created_at TIMESTAMP COMMENT '创建时间'
);
```

生成命令：

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-er
uv run --project <plugin-root> python -m scripts.cli --sql-file users.sql
```

## 分辨率说明

默认输出高分辨率图片（推荐用于论文），渲染后不下采样。如需标准分辨率输出，可添加 `--downsample` 参数：

```bash
uv run --project <plugin-root> python -m scripts.cli --sql-file users.sql --downsample
```

## 依赖安装

```bash
uv sync --project <plugin-root>
```
