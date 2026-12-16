# 产物输出规范（R20）

`diagram` 技能的四个辅助脚本共用 `plugins/diagram-drawing/lib/output.py` 解析产物路径，不依赖调用者当前工作目录之外的仓库脚本。

## 默认产物路径

```text
<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>
```

- `<cwd>`：执行 CLI 时的当前工作目录。
- `<timestamp>`：进程级单次时间戳，格式 `%Y%m%d-%H%M%S`（无冒号，兼容 Windows 路径）。
- `<diagram-type>`：辅助目录名，取值为 `diagram-er`、`diagram-module`、`diagram-sequence`、`diagram-usecase`。
- `<default-name>`：各图表类型的默认文件名。

| 辅助目录 | 默认产物文件 |
|---|---|
| `diagram-er` | `er-diagram.png` |
| `diagram-module` | `module-diagram.png` |
| `diagram-sequence` | `sequence-diagram.png`（`--format svg` 时为 `sequence-diagram.svg`） |
| `diagram-usecase` | `usecase-diagram.png` |

## 显式覆盖（`--output` / `--out`）

显式参数优先级最高：

- 带扩展名的路径视为完整文件路径，例如 `--output out/er.png` 写入 `out/er.png`。
- 不带扩展名的路径视为输出目录，文件名为对应类型默认名，例如 `--output out/` 写入 `out/er-diagram.png`。

## 运行方式

每个辅助目录都有独立的 `scripts/` 包。先进入辅助目录，再通过插件根目录的 `pyproject.toml` 运行：

```bash
cd <plugin-root>/skills/diagram/scripts/diagram-er
uv run --project <plugin-root> python -m scripts.cli --sql-file input.sql
```

- Python 依赖由 `<plugin-root>/pyproject.toml` 管理，使用 `uv sync --project <plugin-root>` 安装。
- 时序图渲染额外需要外部命令 `mmdc`。
- 脚本通过 `Path(__file__)` 定位插件根目录并导入 `lib.output`，无需 `cd` 回仓库根。

## 字体查找

Pillow 渲染脚本（ER、模块、用例）通过 `lib/fonts.py` 查找字体：

1. 环境变量 `DIAGRAM_FONT_PATH` 指定的字体文件优先。
2. 其次按运行时操作系统探测系统字体目录（Windows 由 `WINDIR` / `SystemRoot` 推导，macOS 与 Linux 使用标准系统字体目录）。
3. 找不到可用 TrueType 字体时回退到 Pillow 默认字体。
