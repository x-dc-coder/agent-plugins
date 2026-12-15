# DSH 插件前端优化速查

本文件为 `dsh-plugin-dev` 插件内共享文档，供 `dsh-ui-optimization` 引用。

## 1. 双层架构

- 内置前端壳只做基础引导；具体界面通常由插件 client-modules 注入。
- 修改插件页面属于轻路径；重建内置壳属于重路径，需用户明确确认成本后再动手。

## 2. slots 契约

- 通过 `ctx.get('slots')` 获取插槽注册器。
- 使用 `inject('conversation.view', () => register({name, id, order, label}, Component))` 注册视图。
- 直接裸调用 `register` 会抛错。

## 3. 样式 token 约定

- 只使用 `--dsw-alias-*` 语义别名。
- 不引入组件库或 Tailwind。
- 需要全局观感调整时，优先注册第三方面板覆盖 alias，而非修改内置壳。
- 状态色需保持语义一致，间距与对齐遵循 4px/8px 基准。

## 4. bundle 格式

- client 入口产物须为 lazy-CJS，形如：
  `window.__ModuleLoader__.load({ id, factory })`
- 构建配置需复刻宿主约定的 banner/footer；构建后检查产物头部以确认包装格式。

## 5. 验收闭环

1. 锚定用户当前提供的开发环境 GUI 地址，不假设固定端口。
2. 截图前确认页面已完成加载，避免裸开发服务器白屏。
3. 按状态色语义、对齐、间距、控件反馈、可读性逐项核验。
4. 构建通过后请用户刷新页面，再完成前后截图对照。

## 6. 交付物

- 改动 diff 摘要（文件、slot、样式）。
- 前后截图与核验 checklist 结果。
- 是否保留改动的建议；提交或回滚由用户确认。
