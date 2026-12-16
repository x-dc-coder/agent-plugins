# DocCraft

DocCraft（原 `wp-formatter`，Words-Production docx 格式检查、模板规范提取确认、审批式事务修复、复验与视觉验收、AIGC 降率与查重降重工具包）。本插件采用纯 CLI 源码运行时，不提供 MCP 配置；CLI 命令名仍为 `wp-formatter`。

- 可见性 / Visibility：`private`
- 版本 / Version：`0.2.0`
- 分类 / Category：`standalone`
- 生命周期 / Lifecycle：`incubating`
- 技能 / Skills：[wp-formatter](skills/wp-formatter/SKILL.md)、[aigc-reduce](skills/aigc-reduce/SKILL.md)、[duplication-reduce](skills/duplication-reduce/SKILL.md)

## 运行时

运行时依赖 Python >= 3.12 与 `uv`，源码位于 `src/formatter/`，环境与 CLI 入口声明在插件根目录 `pyproject.toml`。统一调用形式：

```powershell
uv run --project plugins/doc-craft wp-formatter <subcommand> ...
```

常用示例：

```powershell
uv run --project plugins/doc-craft wp-formatter doctor
uv run --project plugins/doc-craft wp-formatter inspect --docx <FILE>
uv run --project plugins/doc-craft wp-formatter template-extract <TEMPLATE.docx> --no-com
```

在技能内将 `plugins/doc-craft` 替换为 `<PLUGIN_ROOT>` 即可保持路径与当前工作目录无关。全部子命令、参数与强制工作流见 [skills/wp-formatter/SKILL.md](skills/wp-formatter/SKILL.md)。

## 可选能力

- Windows Word COM：完整模式下的默认 `bootstrap`、`fix-apply`、`template-extract` 与 `visual-verify` PDF 导出。
- Pandoc：Markdown 冷启动与公式预处理。
- 页面渲染：`visual-verify` 输出逐页 PNG 证据用于视觉验收。

缺少 Word 或 Pandoc 时，可使用 `--no-word` / `--no-com` 走纯 XML 路径；纯 XML 结果不能证明 Word 分页、域更新或渲染结果。

## 测试

```powershell
uv run --project plugins/doc-craft pytest
```
