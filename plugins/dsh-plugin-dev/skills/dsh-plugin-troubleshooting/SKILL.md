---
name: dsh-plugin-troubleshooting
description: >-
  DSH 插件问题排查：安装失败、配置冲突、服务注册冲突、挂载失败、插件不生效、版本不匹配，
  以及"安装插件遇到未知问题"类请求。当用户报告 DSH 插件报错、插件不生效、配置 invalid、
  peer-deps 缺失或需要诊断 DSH 插件体系时使用。含 plugin-doctor 只读自动检测、标准排障
  流程与修复红线（不自行重启 DSH、不改 shipped 预设）。当用户要美化 DSH 插件界面、
  conversation.view 或 lab-monitor 面板时，读 dsh-ui-optimization。
license: MIT
compatibility: Requires the external dsh CLI and its plugin-doctor tools; diagnostics are read-only by default.
metadata:
  plugin: dsh-plugin-dev
  version: "1.0.0"
  requires-bins: "dsh"
  related-skills: "dsh-ui-optimization"
---

# DSH 插件问题排查（dsh-plugin-troubleshooting）

## 族群路由

本技能是 DSH 插件相关问题的主入口。命中界面优化场景时，跳转到同插件成员技能：

| 技能 | 用途 | 何时选它 |
|---|---|---|
| [`dsh-ui-optimization`](../dsh-ui-optimization/SKILL.md) | DSH 插件前端优化（薄壳编排） | 优化 DSH client 插件注入的界面或 settings 卡片 |

公共环境约定、标准流程与修复红线详见
[`../_shared/dsh-plugin-conventions.md`](../_shared/dsh-plugin-conventions.md)。

## 0. 先读什么（按顺序）

1. 工作区规则与历史经验记录（若存在则先读，注意文档是否过期）。
2. 当前版本命令事实源：优先以 `dsh --version`、`dsh --help` 与当前运行版本安装包中的 README/源码为准。
3. 本地速查文档：引用前先判断新鲜度；过期时以本机实测与安装包源码为准。
4. 公共约定：[`../_shared/dsh-plugin-conventions.md`](../_shared/dsh-plugin-conventions.md)。

## 1. 环境事实

- DSH 版本以 `dsh --version` 实测为准。
- DSH 主目录由环境变量 `DSH_HOME` 指定，用户预设位于 `$DSH_HOME/.agent-presets/`。
- shipped 预设为只读，由 `@deepseek-ai/dsh-agent-preset` 系列包承载。
- 配置层叠：空根 → `dsh.profile.bundles` → profile `cordis.patch.yml` → `$DSH_HOME/cordis.patch.yml` → `--patch`。
- 排查命令：`dsh --profile <name> --dump-config` 与 `dsh --profile <name> --dump-default-config` 对比定位问题层（必须带 `--profile`；dump 会幂等重写 profile 根 `cordis.yml`）。
- 代理与网络地址由用户环境决定，不在文档或命令中写死固定地址。

## 2. 标准排障流程

0. **先跑自动检测**（全部只读，双前提：宿主版本新鲜度与文档新鲜度）：
   - `plugin_doctor_health`：自动发现 peer-deps 缺失、版本不满足、核心包物理副本、版本漂移、patch 行问题、runtime 兼容性、宿主与文档新鲜度、settings 体检。
   - 装新插件前调用 `plugin_doctor_predict` 做冲突预测。
   - 用户问更新时调用 `plugin_update_scan`；问是否升级时调用 `plugin_update_brief`。
   - 宿主或文档快照过期时，在回答中显式标注结论可能受版本漂移影响。
1. 收集事实：完整报错、`dsh --version`、插件安装方式与位置、涉及 profile。
2. 归类错误：
   - `Cannot find package …` → 包未安装 → `dsh plugin --profile <name> add <pkg>`
   - `invalid config` → 核对当前版本配置目录与包 README 补齐 config
   - `N row(s) did not activate: waiting for <service>` → 服务平面错误
   - `service "x" has been registered` / `published process-global service(s)` → 预设发布服务未隔离
   - 插件不生效 → 检查 disabled、上层配置覆盖、实例遮蔽、物理重复副本
3. `dsh --profile <name> --dump-config` 与 `--dump-default-config` 做 diff 定位配置层。
4. 按平面规则修复（区分 host 组合与预设隔离）。
5. 修改配置后验证：
   - 备份目标配置文件，文件名带时间戳后缀。
   - 只改包外平面（settings、`cordis.patch.yml`、`package.json` 的 `dsh.profile`），不改包内文件，不写 `!!js` 内联凭据。
   - `dsh --profile <name> --dump-config` 退出码为 0 且目标行在位；高风险改动先在临时 profile 试跑。
   - dsh CLI 校验失败或进程不可用时，使用独立脚本做配置 YAML 语法检查与回滚指引。
   - 交用户重启 DSH，重启后以 `dsh --version` 与新会话工具在位情况验证。
   - boot 失败时恢复最近备份并重新验证。
6. 预设改动用挂载验证；插件代码用动态插件机制验证。
7. 修改前备份；破坏性操作先说明影响面；不自行重启 DSH。

## 3. 工具与机制

- 动态插件：插件 ID 由 Host 分配；Package 不可变（改代码即追加新 Package）；`run` 首次/重启/回滚，`update` 切换版本。
- 动态工具：`harness.registerTool(ctx, harness.defineTool({...}))`，注册后下一个模型步骤可调用；参数 `required` 只能为 true；输出用 `{ schema: { type: 'string' }, render: (_a, v) => [{ type: 'text', text: v }] }`。
- 服务访问：可选用 `ctx.get(name)` 加 undefined 检查；硬依赖才 `inject`；副作用必须属于当前 Fiber。

## 4. 红线

1. 禁止自行重启 DSH 进程；需要重启时由用户手动执行，Agent 只做准备与验证。
2. 禁止修改或删除 shipped 预设；改副本到用户预设目录。
3. 不编造文档或配置：引用文档前先判新鲜度；过期时以本机安装包源码与实测为准；命令签名一律实测。
4. 用 `dsh plugin --profile <name> <pnpm args>` 管理插件，不在 profile 外裸跑 pnpm。
5. 破坏性操作先备份并说明影响面。

## 5. 交付

- 中文回答；先结论（根因与修复），再证据链（错误原文、配置 diff、文档出处）。
- 修复后给出用户待办（如手动重启 DSH、新会话验证）与验证清单。
- 新经验追加到工作区规则或文档，并标注日期。
