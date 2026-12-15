---
name: dsh-ui-optimization
description: >-
  DSH 插件前端优化（薄壳编排技能）：优化 DSH client 插件注入的界面（conversation.view 面板、
  settings.plugin.item 设置卡片、第三方 section），遵循 --dsw-* token 与 slots 契约、
  lazy-CJS bundle 格式与验收闭环（锚定当前页面地址并逐项核验）。当用户要求优化 DSH 插件界面、
  改 client 插件 UI、美化 lab-monitor 面板、调整插件样式时使用。详细机制与契约见插件内共享速查。
license: MIT
compatibility: Requires the external dsh CLI and a target DSH client plugin workspace with its Node build toolchain.
metadata:
  plugin: dsh-plugin-dev
  version: "1.0.0"
  requires-bins: "dsh, node, npm"
  related-skills: "dsh-plugin-troubleshooting"
---

# DSH 插件前端优化

## 0. 先读什么（顺序）

1. **共享速查**：[`../_shared/ui-optimization-quickref.md`](../_shared/ui-optimization-quickref.md) 汇总机制、slots 契约、token 约定与验收流程，本技能只做编排。
2. **公共约定**：[`../_shared/dsh-plugin-conventions.md`](../_shared/dsh-plugin-conventions.md) 说明只读诊断与修复红线。
3. **新鲜度前置**：调用 `plugin_doctor_health` 确认宿主与文档快照新鲜度；涉及上游细节时先仲裁。
4. **项目上下文**：目标插件工程的 `package.json`（`dsh.client`、`exports["./client"]`）、构建配置与 `src/client` 入口。

## 1. 触发与边界

- 触发词：优化 DSH 插件界面、改 client 插件 UI、lab-monitor 面板、插件前端不美观、调整插件样式。
- 不接的活：重建内置前端壳属于重路径，先给 token 覆盖方案，用户明确接受成本后再动手；与 DSH 无关的通用前端页面不适用本技能。
- 全程红线：不自行重启 DSH（刷新或重启交用户）；不修改部署自带预设；不引入组件库；验收锚定用户当前提供的页面地址。

## 2. 工作流（改 → 建 → 刷 → 验 → 迭代）

1. **读现状**：目标界面截图（使用可用的浏览器工具访问当前地址，截图保存到工作区临时目录）+ 源码定位（确认由 `conversation.view`、设置卡片还是第三方 section 渲染）。
2. **问题清单**：基于截图整理具体缺陷，checklist 至少覆盖状态色语义、对齐、间距、控件反馈、可读性。
3. **小步改**：单点改动优先处理对齐、间距与状态色语义；遵守共享速查中的 token 规则；记录改动便于回滚。
4. **构建**：在目标插件工程执行 `npm run build`（如 tsc + tsdown）。
5. **刷新**：请用户刷新当前 GUI 页面，不自行重启服务；未实证前不承诺热更新。
6. **验收**：重新截图并逐项核验 checklist，不满意回到第 3 步。
7. **交付**：改动清单（文件、行、slot、样式）+ 核验证据（前后截图对照）+ 是否保留建议；提交或回滚由用户确认。

## 3. 速查卡

| 主题 | 要点 |
|---|---|
| 双层架构 | 内置壳只做引导；实际 UI 多由插件 client-modules 注入，改插件页是轻路径 |
| slots 契约 | `ctx.get('slots')` 后调用 `inject('conversation.view', () => register(...))`；裸 `register` 抛错 |
| token | 只用 `--dsw-alias-*` 语义别名；禁组件库与 Tailwind |
| bundle | client 产物须为 `window.__ModuleLoader__.load({id, factory})` lazy-CJS；构建后检查产物头部 |
| 验收 | 锚定用户当前页面地址；避免裸开发服务器白屏；每一步核验 |

## 4. 交付物形态

- 改动 diff 摘要 + 前后截图 + 核验 checklist 结果。
- 若用户要规范化：把调整沉淀进共享速查，保持知识单源。
