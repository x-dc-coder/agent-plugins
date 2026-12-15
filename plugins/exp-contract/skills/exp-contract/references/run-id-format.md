# run_id、运行目录、台账、锁与续跑格式

## 1. `run_id` 契约

```text
{UTC时间戳}-{node_id}-{exp_slug}-{32位随机hex}
示例：20261215T093012Z-gpu03-sft-lr1e4-9f86d081884c7d659a2feaa0c55ad015
```

| 段 | 正则/规则 | 说明 |
|---|---|---|
| UTC 时间戳 | `^\d{8}T\d{6}Z$` | 紧凑 UTC，避免路径非法字符 `:`；只用于排序展示 |
| `node_id` | `^[a-z0-9][a-z0-9-]{1,23}$` | 2–24 字符；解析顺序 `--node-id` > `EXP_NODE_ID` > `node-<sha256(hostname)[:8]>` |
| `exp_slug` | `^[a-z0-9][a-z0-9-]{0,31}$` | 生成式自动 ASCII 小写化、非字母数字转 `-`、截断 24 字符；空值回落 `exp`；人工指定最长 32 字符 |
| 随机 hex | `^[0-9a-f]{32}$` | `secrets.token_hex(16)`，128 位熵 |
| 完整校验 | `^\d{8}T\d{6}Z-[a-z0-9][a-z0-9-]{1,23}-[a-z0-9][a-z0-9-]{0,31}-[0-9a-f]{32}$` | 总长上限 107 字符（16+1+24+1+32+1+32）；非法在写盘前退出 2 |

创建流程：

1. 生成候选 `run_id` 后对 `runs/<run_kind>/<run_id>/` 执行排他创建
   `Path.mkdir(parents=True, exist_ok=False)`；父目录 `runs/<run_kind>/` 可预创建。
2. 目录已存在或竞争失败时重生成 32 位随机 hex，最多重试 3 次；耗尽退出 2，不覆盖已有目录。
3. 预留成功后写 `run_record.json`，在 `runs/index.lock` 下追加 `run_created` 与 `run_started`；
   追加时再次按 `run_id` 查重，重复登记退出 2（`RUN_ID_DUPLICATE`）。

`run_record.json` 字段：`schema_version`、`run_id`、`parent_run_id`、`created_at_utc`、
`node_id`、`exp_slug`、`project`、`run_kind`、`tags`、`seed`、`prereg_version`、
`prereg_path`、`frozen_path`、`prereg_sha256`、`precheck_input_sha256`、`spec_sha256`、
`git_commit`、`git_dirty`、`git_untracked_count`、`env_profile_sha256`、`env_profile_path`、
`run_dir`、`output_dir`、`status`、`sync_status`、`admission_result`、`param_overrides`、
`effective_params_sha256`、`expected_artifacts`、`row_identity`、`anchor_tag`、
`anchor_commit`、`tag_signature_verified`。

`spec_sha256` 为规范化哈希，覆盖 `prereg_sha256`、`params`、`metrics`、`row_identity`、
`expected_artifacts`、`gates` 与 `stop_loss`；不混入 `run_id`。

## 2. 实验树布局（输出目录例外）

```text
<exp_root>/
├── .exp-contract.yaml
├── env.schema.yaml
├── prereg/<exp_slug>/v<N>/{prereg.json,prereg.frozen.json,admission_report.json}
├── runs/
│   ├── index.jsonl
│   ├── index.lock
│   ├── archive/index-<YYYYMMDDTHHMMSSZ>-<seq>.jsonl(.sha256)
│   ├── inbox/<node_id>.jsonl 与 merge-<UTC>.json
│   └── <run_kind>/<run_id>/
│       ├── run_record.json
│       ├── events.jsonl
│       ├── gate_results.json
│       ├── verify_report.json
│       ├── checkpoints/<stage>/<safe_segment>-<hash8>.json
│       └── RUN.voided-<YYYYMMDDTHHMMSSZ>.json
├── outputs/<run_kind>/<run_id>/
│   ├── manifest.json
│   ├── evaluation.json
│   ├── replay_result.json
│   ├── resume.rows.jsonl
│   ├── swanlab_offline/
│   └── ...重产物
├── env/profiles/<node_id>/<YYYYMMDDTHHMMSSZ>.json(.sha256)
├── guards/{guard_pins.jsonl,reports/<run_id>-guard.json}
├── canonical/{CANONICAL.json,snapshots/vN-<stage>.json,events.jsonl,decision_pack.json}
└── sync/{plans/<plan_id>.json,approvals/<plan_id>.json,receipts.jsonl}
```

`<exp_root>` 解析顺序：`--exp-root` > `EXP_CONTRACT_ROOT` > 从当前目录向上查找
`.exp-contract.yaml`；三者皆无时退出 2。`.exp-contract.yaml` 支持字段：`schema_version: 1`、
`project`、`ledger.max_bytes`（默认 16 MiB）、`ledger.max_lines`（默认 50,000）、
`sync_plan_ttl_hours`（默认 24）、`swanlab_command`（可选命令前缀）。

轻量目录（`prereg/`、`runs/`、`env/`、`canonical/`、`sync/`、`guards/`）可随 Git 追踪；
`outputs/` 建议忽略并通过 manifest 校验和引用。插件目录运行期只读。

## 3. `runs/index.jsonl` 事件字段

事件为单行 JSON 对象，核心字段：

`schema_version`、`event_id`、`event_type`、`ts_utc`、`run_id`、`parent_run_id`、
`node_id`、`exp_slug`、`project`、`run_kind`、`status`、`stage`、`segment_key`、
`resume_key`、`prereg_version`、`prereg_sha256`、`git_commit`、`git_dirty`、
`git_untracked_count`、`env_profile_sha256`、`seed`、`tags`、`metrics_summary`、
`expected_artifacts`、`artifacts`、`row_counts`、`evaluation_sha256`、
`guard_report_sha256`、`sync_status`、`sync_receipt_id`、`void_marker`、
`voided_reason`、`run_dir`、`output_dir`、`error_redacted`。

- `event_id`：`evt-<YYYYMMDDTHHMMSSZ>-<node_id>-<8hex>`，全局去重键。
- `event_type`：`index_header`、`run_created`、`run_started`、`run_checkpoint`、
  `gate_evaluated`、`run_finished`、`run_stopped`、`run_voided`、`run_verified`、
  `sync_requested`、`sync_approved`、`sync_completed`、`sync_failed`。
- `status`：`created`、`running`、`succeeded`、`failed`、`stopped`、`voided`。
- `run_kind`：`official`、`smoke`、`quick`、`deprecated`。
- `sync_status`：`not_synced`、`prepared`、`approved`、`syncing`、`synced`、
  `failed_network`、`failed_policy`。
- 投影规则：按 `(ts_utc, event_id)` 排序，按 `event_id` 去重，同一 `run_id` 非空字段后写覆盖前写。

## 4. 锁、轮转与恢复

- 锁文件 `runs/index.lock`（与 `canonical/.lock` 共用实现）使用 `O_CREAT|O_EXCL` 排他创建，
  内容为 `{pid, node_id, acquired_at_utc, purpose}`。
- 获取失败每 100ms 重试，默认超时 10 秒；超时退出 2（`LOCK_TIMEOUT`），不写入。
- 陈旧锁：持有超过 5 分钟、节点相同且进程不存在（跨平台检测）时清理并告警；存活进程的锁不删除。
- 追加：在锁内校验 `event_id` 与 `run_created` 的 `run_id` 唯一，单行写入、flush、fsync。
- 轮转阈值：活动索引大小 ≥ `max_bytes` 或行数 ≥ `max_lines` 时在锁内：
  1. `os.replace(runs/index.jsonl, runs/archive/index-<UTC>-<seq>.jsonl)`；
  2. 写 `<archive>.sha256`（文件字节 SHA-256 十六进制 + 换行）；
  3. 创建新 `runs/index.jsonl` 并写入 `index_header`（含 `previous_archive`、`archive_sha256`）；
  4. 再追加新事件。
- 读取：按归档序号（文件名 seq）排序后接活动索引；无法解析的尾部半行被忽略并报告
  `partial_tail`，不修改历史行。
- `ledger verify-index [--repair]`：校验每个归档 `.sha256`；`--repair` 可在活动索引缺失且最后
  归档校验通过时重建带 `index_header` 的活动索引，并截断活动索引尾部半行；归档校验缺失或
  损坏保留现场并报告失败。

## 5. 复合键续跑与 `resume.rows.jsonl`

检查点位于 `checkpoints/<stage>/<safe_segment>-<hash8>.json`（`segment_key` 中 Windows 非法
字符替换为 `_` 并附加 SHA-256 前 8 位避免碰撞），字段：

`schema_version`、`run_id`、`stage`、`segment_key`、`resume_key`、`last_row_identity`、
`line_count`、`byte_offset`、`rows_file`、`identity_column`、`prereg_sha256`、
`spec_sha256`、`env_profile_sha256`、`git_commit`、`updated_at_utc`。

- `resume_key = canonical_sha256({run_id, stage, segment_key, spec_sha256})`。
- 数据行逐行写入（默认 `outputs/<run_kind>/<run_id>/resume.rows.jsonl`），每行 JSON + 换行并
  flush；批次结束 `checkpoint` 扫描完整换行行，记录 `line_count`、`byte_offset`、
  `last_row_identity`，并追加 `run_checkpoint` 事件。
- `resume` 校验：
  1. 冻结预注册哈希、环境画像文件及其 `env_profile_sha256`、当前 Git 提交与运行记录一致；
  2. 检查点四项复合键（`prereg_sha256`、`spec_sha256`、`env_profile_sha256`、`git_commit`）
     与 `resume_key` 一致；
  3. 数据文件前 `byte_offset` 字节行数等于 `line_count`、完整行可解析、身份列无空值/重复、
     最后一行身份等于 `last_row_identity`；
  4. 若数据文件超过 `byte_offset`（多余完整行或尾部半行）：正常模式退出 2；`--recover` 截断
     到 `byte_offset` 并追加带 `recovered: true` 的 `run_checkpoint` 事件。
- 任一不一致拒绝续跑并要求新建运行，不复用旧 `run_id`。

## 6. 多机 inbox 合并

`runs/inbox/<node_id>.jsonl` 每行一个台账事件。`merge --inbox <path>`：

1. 在 `runs/index.lock` 内读取现有事件与 `event_id` 映射；
2. 相同 `event_id` 且规范化内容一致：幂等跳过计数；内容不同：冲突记录，不覆盖；
3. `run_created` 的 `run_id` 已存在：冲突记录；
4. 其余新事件按 `(ts_utc, event_id)` 排序后追加；
5. 写合并报告 `runs/inbox/merge-<UTC>.json`：`incoming_count`、`merged_count`、
   `duplicate_count`、`conflict_count`、`invalid_lines`、`conflicts`、
   `clock_offset_estimate_seconds`。

重产物不通过 Git 回流，保留在节点 `outputs/` 或外部归档，台账记录校验和与路径。
