# SwanLab 离线模式与人工审批同步

## 1. 默认离线

- 所有运行（`official`、`smoke`、`quick`、`deprecated`、失败运行、作废运行）默认
  `mode="offline"`。
- 离线目录固定：`outputs/<run_kind>/<run_id>/swanlab_offline/`。
- `run` 创建运行时创建该目录并写入 `offline_config.json`：
  `{"schema_version":1,"mode":"offline","api_key_required":false,"created_at_utc":"..."}`。
- 离线运行不读取 `SWANLAB_API_KEY`；台账初始 `sync_status: "not_synced"`。

## 2. 状态机

```text
not_synced -> prepared -> approved -> syncing -> synced
                                      ├──────> failed_network
                                      └──────> failed_policy
```

- 状态投影写入 `runs/index.jsonl`，回执写入 `sync/receipts.jsonl`（同时镜像到
  `sync/sync_receipts.jsonl`）。
- 同步链路与 `canonical/` 完全解耦：不修改任何快照/指针/事件，不增加 `CANONICAL` 版本号。

## 3. `sync prepare [--run-id ...] [--include-ineligible] [--expires-hours N]`

执行者：Agent 可调用。无网络、不读取密钥。

1. 读取台账投影与运行记录；跳过已 `synced` 的运行。
2. 对每个候选运行收集：
   - `run_id`、`node_id`、`exp_slug`、`run_kind`、`status`；
   - `git_dirty`、`git_untracked_count`；
   - `metrics_summary`、`tags`；
   - `offline_dir` 相对路径、`size_bytes`（递归文件总大小）、`checksum`
     （按路径/大小/文件 SHA-256 列表计算规范化 SHA-256）；
   - 资格 `eligible` 与原因 `reasons[]`。
3. 资格判定（任一命中即不合格）：
   - `voided`：状态 voided 或存在作废标记；
   - `run_kind:smoke` / `run_kind:quick` / `run_kind:deprecated`；
   - `git_dirty`：工作树存在修改；
   - `git_untracked`：存在未跟踪文件（`git_untracked_count != 0`）；
   - `offline_dir_missing`：离线目录不存在；
   - `secret_pattern_detected`：离线目录文本文件或计划元数据命中秘密模式。
4. 默认只把合格运行纳入计划；`--include-ineligible` 时不合格运行也纳入并标
   `eligible=false` 与 `reasons`。
5. 秘密扫描：扫描离线目录中的文本后缀文件（≤2 MiB）与元数据字符串；只记录
   `scan_summary.secret_pattern_hits` 与 `secret_categories` 计数，不记录值。

计划文件 `sync/plans/<plan_id>.json`：

```json
{
  "schema_version": 1,
  "plan_id": "syncplan-20261215T100000Z-1a2b3c4d",
  "created_at_utc": "2026-12-15T10:00:00Z",
  "expires_at_utc": "2026-12-16T10:00:00Z",
  "project": "<project>",
  "workspace": "<workspace>",
  "runs": [
    {
      "run_id": "<run_id>",
      "node_id": "gpu03",
      "exp_slug": "sft-lr1e4",
      "run_kind": "official",
      "status": "running",
      "git_dirty": false,
      "git_untracked_count": 0,
      "metrics_summary": {"accuracy": 0.912},
      "tags": ["baseline"],
      "offline_dir": "outputs/official/<run_id>/swanlab_offline",
      "size_bytes": 12345,
      "checksum": "<64hex>",
      "eligible": true,
      "reasons": []
    }
  ],
  "scan_summary": {"secret_pattern_hits": 0, "secret_categories": {}, "offline_files_scanned": 3},
  "include_ineligible": false,
  "plan_sha256": "<64hex>"
}
```

- `plan_id = syncplan-<UTC 紧凑>-<8hex>`；`plan_sha256` 为去除 `plan_sha256` 字段后的规范化哈希。
- 同时写入 `sync/sync_plan.json` 作为最近一次计划的镜像指针，便于外部只读展示。
- 计划默认有效期 24 小时（可由 `.exp-contract.yaml` 的 `sync_plan_ttl_hours` 或
  `--expires-hours` 覆盖）。
- 对纳入的合格运行追加 `sync_requested` 台账事件，投影 `sync_status="prepared"`。

## 4. `sync approve <plan_id> --approver <alias>`

执行者：仅用户在本机终端手工执行；宿主 Hook 拦截 Agent 调用该命令。

校验：

1. `plan_id` 格式合法且计划文件存在；
2. 重算 `plan_sha256` 与计划中字段一致（否则退出 1 `PLAN_HASH_MISMATCH`）；
3. 文件权限：不得为符号链接；POSIX 下组/其他用户不可写；
4. 计划未过期（否则退出 1 `PLAN_EXPIRED`）；
5. 同计划不得已有审批记录（一次审批，重复退出 2 `ALREADY_APPROVED`）。

写入 `sync/approvals/<plan_id>.json`：

```json
{
  "schema_version": 1,
  "plan_id": "<plan_id>",
  "plan_sha256": "<64hex>",
  "approver_alias": "<alias>",
  "approved_at_utc": "2026-12-15T10:05:00Z",
  "expires_at_utc": "2026-12-16T10:00:00Z",
  "approval_nonce": "<32hex>",
  "approval_sha256": "<64hex>"
}
```

- `approval_sha256` 为去除该字段后的规范化哈希；POSIX 下审批文件权限设为 0600。
- 对合格运行追加 `sync_approved` 台账事件，投影 `sync_status="approved"`。

## 5. `sync execute <plan_id>`

执行者：Agent 在审批通过后执行；需要网络与密钥。

前置硬校验（任一失败即停止，不发起网络请求）：

| 检查 | 失败行为 |
|---|---|
| 计划存在且 `plan_sha256` 一致 | 校验失败退出 1（`PLAN_HASH_MISMATCH`） |
| 审批记录存在 | 退出 2（`APPROVAL_MISSING`） |
| `plan_id`、`plan_sha256` 匹配且 `approval_sha256` 可重算 | 校验失败退出 1（`APPROVAL_MISMATCH`/`APPROVAL_TAMPERED`） |
| 审批与计划均未过期 | 校验失败退出 1（`APPROVAL_EXPIRED`/`PLAN_EXPIRED`） |
| `SWANLAB_API_KEY` 可从提供者读取 | 失败关闭退出 2（`SECRET_UNAVAILABLE`） |

密钥读取：`SecretProvider` 按 OS Keychain > 本机独立 secrets 文件顺序读取，仅写入子进程
`env` 副本，不进入命令行参数、日志或回执。

重复执行处理：读取 `sync/receipts.jsonl`，同一 `plan_id + run_id` 已有 `synced` 回执的运行
幂等跳过；仅重试其余待同步或失败条目；若全部已同步则返回成功且 `already_synced=true`。

逐运行执行顺序：

1. `eligible=false`：写入 `failed_policy` 回执（`error_redacted="ineligible: ..."`），不联网。
2. 离线目录缺失：写入 `failed_policy` 回执（`offline_dir_missing`）。
3. 调用 SwanLab 同步命令：
   - 若 `.exp-contract.yaml` 配置 `swanlab_command`：使用该命令前缀追加 `<offline_dir>`；
   - 否则若实验仓库存在 `pyproject.toml` 且 `uv` 可用：
     `uv run --project <exp_root> python -m swanlab sync <offline_dir>`；
   - 否则：`<current_python> -m swanlab sync <offline_dir>`。
4. 返回码 0：状态 `synced`；从 stdout 提取首个 HTTP(S) URL 作为 `remote_url`（去除查询串/
   片段与用户信息，无法安全解析时为 `null`）。
5. 超时或连接错误：状态 `failed_network`；鉴权/策略/参数类错误（输出含
   auth/401/403/forbidden/unauthorized/permission/policy/invalid/rejected/quota/too many）
   状态 `failed_policy`；其他非零按 `failed_network`。
6. 错误摘要经秘密模式与绝对路径脱敏，截断至 800 字符；绝不回显密钥。
7. 单条失败不阻断其余条目。

回执 `sync/receipts.jsonl` 每行字段：

`schema_version`、`receipt_id`（`rcpt-<UTC>-<8hex>`）、`plan_id`、`approval_sha256`、
`run_id`、`node_id`、`status`（`synced`/`failed_network`/`failed_policy`）、
`started_at_utc`、`finished_at_utc`、`remote_url`、`error_redacted`。

每条回执同时追加到 `sync/sync_receipts.jsonl` 镜像；并被投影到台账：

- 成功：追加 `sync_completed` 事件，`sync_status="synced"`、`sync_receipt_id=receipt_id`；
- 失败：追加 `sync_failed` 事件，`sync_status=failed_network|failed_policy`、
  `sync_receipt_id=receipt_id`、`error_redacted`。

最终退出码：全部 `synced` 为 `0`；任一失败为 `1`。

## 6. 故障恢复

| 情形 | 处理 |
|---|---|
| 断网/超时/远端故障 | 离线日志与台账完整；写入 `failed_network`；审批有效期内可重试 `sync execute`，过期后重新 `prepare` 并重新审批 |
| 部分运行成功、部分失败 | 再次执行仅处理未成功条目；已成功条目不重复上传 |
| 计划或审批过期 | 重新 `sync prepare` 获取新计划，由用户重新执行 `sync approve` |
| 无 keyring 的节点 | 回落到 `EXP_CONTRACT_SECRETS_FILE` 指定（或默认）的独立 secrets 文件并校验权限 |
| keyring 与 secrets 文件均不可用 | `sync execute` 退出 2，不写虚假成功回执；离线记录与只读查询继续可用 |
| 计划被篡改 | 审批或执行时 `plan_sha256` 不一致退出 1；重新生成计划 |
| 直接调用 `swanlab sync` 或 `sync approve` | 宿主 Hook `PreToolUse` 拒绝并提示使用受控流程；`sync execute` 放行并由 CLI 对审批做硬校验 |

## 7. 与权威索引解耦

- 快照、指针、`canonical/events.jsonl` 中不出现 `sync_status`、`sync_receipt_id`、`remote_url`
  或同步时间；`canonical verify` 会扫描并报告任何同步字段泄漏。
- 同步状态变化只写 `runs/index.jsonl` 投影与 `sync/` 回执流，不触发 `CANONICAL` 版本递增。
