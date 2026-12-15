# DSH 插件排障公共约定

本文件为 `dsh-plugin-dev` 插件内共享文档，供 `dsh-plugin-troubleshooting` 与 `dsh-ui-optimization` 共同引用。

## 1. 环境与路径

- DSH 版本：以 `dsh --version` 实测为准。
- DSH 主目录：由环境变量 `DSH_HOME` 指定；未设置时按 DSH 默认规则解析，不在文档中写死本机路径。
- shipped 预设（只读）：由 `@deepseek-ai/dsh-agent-preset` 系列 npm 包承载，可在全局 `node_modules` 或当前运行版本安装目录中定位。
- 用户预设：位于 `$DSH_HOME/.agent-presets/`，每个预设独立目录。
- 配置层叠：空根 → `dsh.profile.bundles` → profile 的 `cordis.patch.yml` → `$DSH_HOME/cordis.patch.yml` → `--patch`。

## 2. 文档优先级

1. 当前版本 `dsh --help` 与 `dsh --dump-config` 的实测输出。
2. 当前安装包自带的 README 与源码（与运行版本严格匹配）。
3. 本地沉淀的速查文档与历史经验（引用前先确认是否过期）。
4. 上游/社区文档（仅作参考，命令签名必须实测）。

## 3. 标准排障流程

1. **先跑自动检测**（只读）：
   - `plugin_doctor_health`：发现 peer-deps 缺失、版本漂移、核心包重复副本、patch 行问题、runtime 兼容性。
   - 装新插件前：`plugin_doctor_predict` 做冲突预测。
   - 更新巡检：`plugin_update_scan` / `plugin_update_brief`。
2. **收集事实**：完整报错、`dsh --version`、插件安装方式与位置、涉及 profile。
3. **归类错误**：
   - `Cannot find package ...`：包未安装，使用 `dsh plugin --profile <name> add <pkg>`。
   - `invalid config`：对照当前版本配置目录与包 README 补齐 config。
   - `N row(s) did not activate: waiting for <service>`：服务平面配置错误。
   - `service "x" has been registered` / `published process-global service(s)`：预设发布服务未隔离。
   - 插件不生效：检查 disabled 状态、上层配置覆盖、实例遮蔽与物理重复副本。
4. **定位配置层**：对比 `dsh --profile <name> --dump-config` 与 `--dump-default-config`。
5. **按平面规则修复**：区分 host 组合与预设隔离，修改包外平面文件。
6. **验证**：
   - 修改前备份配置文件。
   - 只改包外平面（settings、`cordis.patch.yml`、`package.json` 的 `dsh.profile`），不修改包内文件，不写内联凭据。
   - 运行 `dsh --profile <name> --dump-config`，确认退出码为 0 且目标配置行在位。
   - 高风险改动先在临时 profile 验证。
   - 交用户重启 DSH 并在新会话确认工具在位。
7. **回滚**：恢复最近备份文件，重新验证配置导出。

## 4. 修复红线

1. 禁止自行重启 DSH 进程；需要重启时由用户手动执行。
2. 禁止修改或删除 shipped 预设；需要改动时复制到用户预设目录。
3. 命令签名一律实测，不凭记忆编造。
4. 使用 `dsh plugin --profile <name> <pnpm args>` 管理插件，不在 profile 外裸跑包管理器。
5. 破坏性操作先备份并说明影响面。

## 5. 交付要求

- 中文回答，先给结论（根因与修复），再给证据链（错误原文、配置 diff、文档来源）。
- 给出用户待办（如需手动重启）与验证清单。
- 新经验追加到工作区规则或文档并按日期记录。
