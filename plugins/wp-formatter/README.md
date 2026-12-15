# wp-formatter

Words-Production docx 格式检查、模板规范提取确认、审批式事务修复、复验与视觉验收工具包。本插件采用纯 CLI 运行时，不提供 MCP 配置。

- 可见性 / Visibility：`private`
- 版本 / Version：`0.2.0`
- 分类 / Category：`standalone`
- 生命周期 / Lifecycle：`incubating`
- 技能 / Skills：[wp-formatter](skills/wp-formatter/SKILL.md)

## 运行时

运行时依赖 Python >= 3.12 与 `uv`，隔离环境声明在 `runtime/pyproject.toml`，依赖 `vendor/wp_formatter-0.2.0-py3-none-any.whl`。统一调用形式：

```powershell
uv run --project plugins/wp-formatter/runtime wp-formatter <subcommand> ...
```

常用示例：

```powershell
uv run --project plugins/wp-formatter/runtime wp-formatter doctor
uv run --project plugins/wp-formatter/runtime wp-formatter inspect --docx <FILE>
uv run --project plugins/wp-formatter/runtime wp-formatter template-extract <TEMPLATE.docx> --no-com
```

在技能内将 `plugins/wp-formatter` 替换为 `<PLUGIN_ROOT>` 即可保持路径与当前工作目录无关。全部子命令、参数与强制工作流见 [skills/wp-formatter/SKILL.md](skills/wp-formatter/SKILL.md)。

## 可选能力

- Windows Word COM：完整模式下的默认 `bootstrap`、`fix-apply`、`template-extract` 与 `visual-verify` PDF 导出。
- Pandoc：Markdown 冷启动与公式预处理。
- 页面渲染：`visual-verify` 输出逐页 PNG 证据用于视觉验收。

缺少 Word 或 Pandoc 时，可使用 `--no-word` / `--no-com` 走纯 XML 路径；纯 XML 结果不能证明 Word 分页、域更新或渲染结果。

## 测试

```powershell
uv run python -m pytest plugins/wp-formatter/tests
```
