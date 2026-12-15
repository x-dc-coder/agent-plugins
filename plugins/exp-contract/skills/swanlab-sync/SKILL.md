---
name: swanlab-sync
description: >-
  经人工审批的 SwanLab 离线记录与同步子流程：默认 mode=offline 写入本地离线目录，按
  prepare → 用户手工 approve → execute 三阶段推进，校验 plan_sha256、审批过期与重复执行，
  通过 Keychain 或本机独立 secrets 文件按需注入 SWANLAB_API_KEY 并写入独立回执流。Use when
  preparing, approving, executing, or troubleshooting SwanLab offline sync for experiment runs.
  当用户需要准备 SwanLab 同步计划、审阅待同步清单、执行已审批同步、检查同步回执或排查离线
  同步状态时使用。同步状态与 CANONICAL 完全解耦；Agent 不得调用 approve 或直接运行裸
  swanlab sync 命令。
license: MIT
compatibility: Requires Python >= 3.10, uv and network access only during sync execute. Default runs are offline and never read SWANLAB_API_KEY; sync requires manual approval by the user in a local terminal and OS Keychain or a local secrets file for the API key.
metadata:
  plugin: exp-contract
  version: "0.1.0"
  requires-bins: "uv"
  related-skills: "exp-contract"
---

# swanlab-sync — 经人工审批的 SwanLab 离线同步

本技能负责实验运行的 SwanLab 离线记录与受控同步。所有运行默认 `mode="offline"`：离线目录
固定在 `outputs/<run_kind>/<run_id>/swanlab_offline/`，本地台账记录
`sync_status: "not_synced"`，离线阶段不读取 `SWANLAB_API_KEY`。

入口同主技能：`uv run --project <PLUGIN_ROOT> exp-contract sync ...`。完整字段与状态机见
[swanlab-gate.md](../exp-contract/references/swanlab-gate.md)，环境与密钥提供者见
[env-fingerprint.md](../exp-contract/references/env-fingerprint.md)，主流程见
[`exp-contract`](../exp-contract/SKILL.md)。

## 1. 同步红线

1. 默认离线：任何运行都先写本地离线目录与台账，不自动在线上传。
2. 审批归人：`sync approve` 只能由用户在本机终端手工执行；Agent 只可执行 `sync prepare` 与
   审批通过后的 `sync execute`。宿主 Hook 会拦截 Agent 调用 `sync approve` 与裸
   `swanlab sync`。
3. 密钥不落盘：`SWANLAB_API_KEY` 只在 `sync execute` 阶段从 OS Keychain 或本机独立 secrets
   文件按需读取并注入子进程环境，禁止写入仓库、计划、审批、回执、日志或命令行参数。
4. 不写权威索引：同步状态与回执只影响 `runs/index.jsonl` 投影与 `sync/` 目录，绝不修改
   `canonical/`，也不递增 `CANONICAL` 版本号。
5. 失败不伪装成功：连接失败、超时、鉴权拒绝或资格不符必须写入对应回执状态并在最终退出码体现。

## 2. 状态机

```text
not_synced -> prepared -> approved -> syncing -> synced
                                      |-----> failed_network（可重试或重新 prepare）
                                      |-----> failed_policy（修正后重新 prepare/approve）
```

- `prepared` 由 `sync prepare` 写入台账投影。
- `approved` 由用户在本地执行 `sync approve` 写入。
- `synced` / `failed_network` / `failed_policy` 由 `sync execute` 按每条运行写入
  `sync/receipts.jsonl`（镜像 `sync/sync_receipts.jsonl`）并更新台账 `sync_status` 与
  `sync_receipt_id`。

## 3. 阶段 1：准备同步计划（Agent 可调用）

```powershell
uv run --project <PLUGIN_ROOT> exp-contract sync prepare --run-id <run_id>
```

- 无网络、不读取密钥；读取台账与离线目录，生成
  `sync/plans/<plan_id>.json`，`plan_id` 形如 `syncplan-<UTC>-<8hex>`。
- 计划包含：`plan_id`、`created_at_utc`、`expires_at_utc`、项目/工作区、`runs[]`
  （`run_id`、`node_id`、`exp_slug`、`run_kind`、`status`、`git_dirty`、
  `git_untracked_count`、`metrics_summary`、`tags`、`offline_dir`、`size_bytes`、`checksum`、
  `eligible`、`reasons`）、`scan_summary` 与 `plan_sha256`。
- 默认不合格条件：`voided`、`smoke`、`quick`、`deprecated`、`git_dirty=true`、存在未跟踪改动、
  离线目录缺失、秘密模式扫描命中。`--include-ineligible` 才会把不合格条目纳入计划并标注
  `eligible=false` 与原因。
- 秘密扫描只记录类别计数，不在计划中回显任何秘密值。
- 计划默认有效期由 `.exp-contract.yaml` 的 `sync_plan_ttl_hours` 控制（缺省 24 小时）。

## 4. 阶段 2：人工审批（仅用户在本机终端执行）

向用户展示计划摘要后，请用户在自己的终端手工执行：

```powershell
uv run --project <PLUGIN_ROOT> exp-contract sync approve <plan_id> --approver <alias>
```

审批命令校验：

- 计划存在且 `plan_sha256` 重算一致（防篡改）；
- 计划文件权限（不得为符号链接，POSIX 下组/其他用户不可写）；
- 计划未过期；
- 同一计划不得重复审批（一次性审批记录）。

通过后写入 `sync/approvals/<plan_id>.json`，包含 `plan_id`、`plan_sha256`、
`approver_alias`、`approved_at_utc`、`expires_at_utc`、`approval_nonce` 与
`approval_sha256`，并把合格运行的台账投影推进为 `approved`。Agent 不得代填审批人或伪造
审批记录，也不得修改已生成计划后重算哈希。

## 5. 阶段 3：执行同步（审批后由 Agent 执行）

```powershell
uv run --project <PLUGIN_ROOT> exp-contract sync execute <plan_id>
```

执行前置硬校验：

1. 计划存在且 `plan_sha256` 一致；
2. 审批记录存在，`approval_sha256` 可重算，`plan_id` 与 `plan_sha256` 匹配；
3. 审批与计划均未过期；
4. 已成功的运行按 `plan_id + run_id` 幂等跳过，仅处理待同步/失败重试条目；
5. 从密钥提供者读取 `SWANLAB_API_KEY`：OS Keychain 优先，其次
   `EXP_CONTRACT_SECRETS_FILE` 指定或默认的本机独立 secrets 文件；均不可用时失败关闭并退出 2，
   不产生虚假成功回执。

逐运行执行：

- 合格条目调用 SwanLab 离线同步：优先在实验仓库有 `pyproject.toml` 且 `uv` 可用时使用
  `uv run --project <exp_root> python -m swanlab sync <offline_dir>`，否则使用当前解释器
  `python -m swanlab sync <offline_dir>`；可通过 `.exp-contract.yaml` 的
  `swanlab_command` 覆盖命令前缀。
- 密钥只注入子进程环境变量，不进入命令行参数。
- 不合格条目写入 `failed_policy` 回执，不发起网络请求。
- 单条失败不阻断其余条目；成功解析可选 `remote_url`（去除查询串与用户信息）。
- 每条结果追加到 `sync/receipts.jsonl`（并镜像到 `sync/sync_receipts.jsonl`），字段为
  `receipt_id`、`plan_id`、`approval_sha256`、`run_id`、`status`、`started_at_utc`、
  `finished_at_utc`、`remote_url`、`error_redacted`；错误消息统一脱敏。
- 最终退出码：全部 `synced` 为 0；任一 `failed_network` 或 `failed_policy` 为 1。

## 6. 状态查看与排查

```powershell
uv run --project <PLUGIN_ROOT> exp-contract sync status
uv run --project <PLUGIN_ROOT> exp-contract ledger show --run-id <run_id>
```

| 现象 | 原因与处置 |
|---|---|
| `PLAN_HASH_MISMATCH` | 计划文件在审批/执行前被改；重新 `sync prepare` 并重新审批 |
| `APPROVAL_MISSING` | 尚未由用户执行 `sync approve`；请用户在本机终端审批 |
| `APPROVAL_EXPIRED` / `PLAN_EXPIRED` | 重新 `prepare` 获取新计划，并由用户重新审批 |
| `APPROVAL_TAMPERED` / `APPROVAL_MISMATCH` | 审批记录与计划不匹配或被改写；停止执行并重新生成计划与审批 |
| `SECRET_UNAVAILABLE` | 配置 OS Keychain 或本机独立 secrets 文件（权限 0600 或等价 ACL）；不使用仓库内明文配置 |
| 回执 `failed_network` | 离线日志与台账保持完整；审批有效期内可重试 `sync execute`，过期后重新准备与审批 |
| 回执 `failed_policy` | 条目不合格或远端策略/鉴权拒绝；修正后重新 `prepare` 并审批，不修改旧回执 |
| 想直接运行 `swanlab sync` | 禁止；所有上传必须经 `sync prepare`、人工审批与 `sync execute` |

## 7. 不可变性与回执留存

- `sync/plans/<plan_id>.json`、`sync/approvals/<plan_id>.json` 写入后不原地修改；需要变更时新建
  计划与审批。
- `sync/receipts.jsonl`（及 `sync/sync_receipts.jsonl` 镜像）只追加，不重写旧行。
- 同步过程不写入 `canonical/`；`CANONICAL` 只记录科学结果、验证状态与绑定关系。
