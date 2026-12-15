# 预注册、冻结、CANONICAL 与判定书数字包 Schema

## 1. 规范化序列化

固定规则：对象键按字典序排序、分隔符 `(",", ":")`、UTF-8 无 BOM、`ensure_ascii=False`、
无缩进。对结果字节串计算 SHA-256 小写十六进制；`canonicalization` 字段名为
`json-sort-keys-compact-utf8`。`prereg.json`、快照文件、计划、审批、画像哈希均使用该规则
（快照/归档文件哈希按文件原始字节计算）。

`schema_version` 高于当前支持主版本（当前仅 `1`）时拒绝猜测：CLI 退出 2，不写任何状态。

## 2. `prereg.json` 字段

| 字段 | 类型 | 必填 | 约束 |
|---|---|---|---|
| `schema_version` | integer | 是 | 当前为 `1` |
| `exp_slug` / `prereg_version` | string | 是 | 与目录 `prereg/<exp_slug>/v<N>/` 一致；版本形如 `v1`、`v2` |
| `title` / `hypothesis` | string | 是 | 非空 |
| `primary_metric` / `metrics` | string / array | 是 | 每项含 `name`、`direction`、`aggregation`、`metric_spec_version`，名称唯一，主指标在列表中 |
| `params` | object | 是 | 参数 SSOT；命令行覆盖冻结键被拒绝 |
| `datasets` | array | 是 | 每项含 `id`、`original_md5`（32 hex）、`sha256`（64 hex）、`split`（`entity`/`time`/`group` 或声明对象）、路径标识 `path` |
| `admission` | object | 是 | 含 `comparability`、`power` 与 `result: pass|fail` |
| `gates` | array | 是 | 每项含 `id`、条件（`when`/`condition`/`expr`）、`on_fail: stop|void|continue`（缺省 `stop`） |
| `stop_loss` | object | 是 | 支持 `max_hours`、`max_seconds`、`max_attempts`、`max_failed_gates` |
| `row_identity` | object | 是 | `column` 非空；`unique` 缺省 `true`；非空校验缺省开启 |
| `expected_artifacts` | array | 是 | 每项含实验内相对路径 `path`，可选 `rows`、`sha256`；路径不重复、不越界 |
| `guards` | object | 否 | `anchors`/`anchor_runs` 数组，每项为锚点声明 |
| `author_alias` / `created_at_utc` | string | 是 | 别名与 UTC 时间，不保存真实姓名或邮箱 |
| `split_manifest` / `dedup_report` | string 或 object | 否 | 路径或 `{path, sha256}`，预检与校验时核对哈希与双向查重结果 |

`admission` 校验规则：

- `result` 必须为 `pass`；为 `fail` 则预检失败。
- `comparability`：对象或数组；值为 `false`、`"fail"`/`"mismatch"`/`"incomparable"` 或
  嵌套 `comparable: false` 时失败。
- `power`：`sesoi > 0`、`0 < alpha < 1`、`0 < power < 1`、`n_min` 为正整数；提供 `n` 时须
  `n >= n_min`；提供 `achieved_power` 时不得低于目标 `power`；`power.result=fail` 失败。

## 3. 预检与冻结

`precheck` 输出 `admission_report.json`（与 `prereg.json` 同目录），关键字段：

`schema_version`、`report_type: "precheck"`、`generated_at_utc`、`prereg_path`、
`prereg_version`、`exp_slug`、`prereg_sha256`、`precheck_input_sha256`、`passed`、
`admission`、`checks[]`、`issues[]`、`git_commit`、`git_dirty`、`git_untracked_count`、
`details`、`report_sha256`。

`precheck_input_sha256` 等于当前 `prereg.json` 规范化哈希。`prereg freeze` 重算当前哈希并与之
比对，不一致退出 2；冻结前置条件还包括：

- `precheck.passed=true`；
- Git 仓库存在提交、`git_dirty=false`、`git_untracked_count=0`；
- `prereg.json` 已提交到当前 HEAD 且 Git blob 内容 SHA-256 与工作区一致；
- `--level official`（或显式提供 `--tag`）要求 `prereg/<exp_slug>/v<N>` 为 annotated/signed
  Tag，`git tag -v` 验证通过且 Tag 指向提交等于 `git_commit`；
- `smoke`/`quick` 可省略 Tag，冻结记录 `tag_signature_verified=false` 且不可用于正式运行。

`prereg.frozen.json` 字段：

```json
{
  "schema_version": 1,
  "level": "official",
  "prereg_version": "v1",
  "prereg_path": "prereg/<exp_slug>/v1/prereg.json",
  "prereg_sha256": "<64hex>",
  "canonicalization": "json-sort-keys-compact-utf8",
  "frozen_at_utc": "2026-12-15T09:00:00Z",
  "frozen_by": "<alias>",
  "git_commit": "<40hex>",
  "git_dirty": false,
  "git_untracked_count": 0,
  "anchor_tag": "prereg/<exp_slug>/v1",
  "anchor_commit": "<40hex>",
  "prereg_blob_sha256": "<64hex>",
  "tag_signature_verified": true
}
```

冻结记录写入后不可变；已存在且内容不同则退出 2（`FROZEN_IMMUTABLE`）。修订通过
`prereg upgrade` 在 `prereg/<exp_slug>/v<N+1>/prereg.json` 生成新版本（保留旧版本并记录
`supersedes_version` 与 `supersedes_sha256`），随后重新预检、提交、签名与冻结。

## 4. 守卫与历史守卫钉

锚点声明（`prereg.guards.anchors[]`）：

```json
{
  "anchor_run_id": "<run_id>",
  "artifact_sha256": "<64hex | null>",
  "metric": "<metric_name | null>",
  "expected": 0.912,
  "tolerance": {"mode": "bitwise", "abs_tol": 0.0, "rel_tol": 0.0},
  "split_manifest_sha256": "<64hex | null>",
  "dedup_report_sha256": "<64hex | null>",
  "pin_id": "<optional>"
}
```

- `mode="bitwise"`：数值按 IEEE-754 双精度 64 位大端位模式逐位比较；非数值严格相等。
- `mode="abs_rel"`：`|actual - expected| <= abs_tol + rel_tol * |expected|`；NaN 失败，无穷仅同号相等。
- 锚点可分别校验产物哈希、指标值、切分清单哈希与查重报告哈希。

`guards/guard_pins.jsonl` 只追加，每行字段：`schema_version`、`pin_id`、
`created_at_utc`、`anchor_run_id`、`artifact_sha256`、`metric`、`expected`、
`tolerance`、`split_manifest_sha256`、`dedup_report_sha256`、`prev_pin_sha256`、
`pin_sha256`。

- 首行 `prev_pin_sha256` 为 64 个 `0`；后续行链接上一行 `pin_sha256`。
- `pin_sha256 = canonical_sha256(记录去除 pin_sha256 字段)`。
- 修改或删除旧行会破坏内容哈希或链，`verify` 与 `guard check` 报告失败退出 1。

## 5. `CANONICAL` 指针与不可变快照

`canonical/CANONICAL.json`：

```json
{
  "schema_version": 1,
  "current_version": "v2-revision",
  "snapshot_path": "snapshots/v2-revision.json",
  "snapshot_sha256": "<快照文件字节 SHA-256>",
  "previous_version": "v1-submission",
  "event_seq": 12,
  "updated_at_utc": "2026-12-15T12:00:00Z",
  "approved_by_alias": "<alias>"
}
```

快照 `canonical/snapshots/vN-<stage>.json`：

```json
{
  "schema_version": 1,
  "version": "v1-submission",
  "stage": "submission",
  "parent_version": null,
  "supersedes": [],
  "created_at_utc": "2026-12-15T12:00:00Z",
  "paper_anchor": {"venue": "<venue>", "submission_id": "<id>", "anchor_tag": "<tag>"},
  "bindings": [
    {
      "claim_id": "C1",
      "figure": "fig2",
      "table": "tab1",
      "run_id": "<run_id>",
      "metric": "accuracy",
      "value": 0.912,
      "n": 10000,
      "prereg_sha256": "<64hex>",
      "env_profile_sha256": "<64hex>",
      "evaluation_sha256": "<64hex>"
    }
  ],
  "entries": [
    {
      "run_id": "<run_id>",
      "exp_slug": "sft-lr1e4",
      "status": "active",
      "prereg_version": "v1",
      "prereg_sha256": "<64hex>",
      "env_profile_sha256": "<64hex>",
      "evaluation_sha256": "<64hex>",
      "guard_report_sha256": "<64hex | null>",
      "retraction": null
    }
  ]
}
```

快照内部不包含自身哈希；`snapshot_sha256` 为快照文件原始字节的 SHA-256，同时写入指针与事件。
`stage` 为短横线小写标识；`N` 单调递增且永不复用。已存在快照文件视为不可变：同名不同内容拒绝
（退出 2 `SNAPSHOT_IMMUTABLE`）；重复晋升同一版本且内容一致且已是当前版本时幂等返回。

`canonical/events.jsonl` 每行字段：`schema_version`、`seq`、`ts_utc`、`event_type`
（`init`、`promote`、`bind`、`retract`、`verify_fail`）、`from_version`、`to_version`、
`snapshot_sha256`、`actor_alias`、`reason`、`anchor_tag`、`prev_event_sha256`。

- `seq` 从 1 开始单调递增；`prev_event_sha256` 为上一事件规范化 JSON 行哈希，首事件为 64 个 `0`。
- 事件只追加，不修改历史行。

### 晋升（CAS）流程

1. 读取当前指针与 `event_seq`（无指针时为 0），确定下一版本 `v{next}-{stage}`。
2. 校验全部待纳入运行：未被作废、`run_kind=official`、`git_dirty=false` 且
   `git_untracked_count=0`、冻结记录 `tag_signature_verified=true`、`verify` 全部通过、具有
   `evaluation_sha256`。
3. 继承此前条目与绑定；新绑定引用的运行必须在条目中存在且未撤回；绑定缺省的
   `prereg_sha256`/`env_profile_sha256`/`evaluation_sha256` 从条目补齐。
4. 获取 `canonical/.lock`，重读指针；若 `event_seq` 与开始时不同，返回
   `CANONICAL_CAS_CONFLICT`（退出 2，附当前版本与事件序号），要求基于最新版本重新生成快照。
5. 顺序：原子写快照（先 `.tmp` 后替换并 fsync）→ 原子替换 `CANONICAL.json`（`event_seq` 为
   本次事件链最后序号）→ 追加 `retract`（如有）与 `promote` 事件。
6. 快照与事件中禁止出现 `sync_status`、`sync_receipt_id`、`remote_url` 等同步字段。

### 撤回语义（`retracted`）

- 撤回在新快照的条目中写入 `"status": "retracted"` 与
  `"retraction": {"retracted_in": "<新版本>", "reason": "...", "actor_alias": "...", "retracted_at_utc": "..."}`。
- 同时在 `events.jsonl` 追加 `retract` 事件；旧快照保持原状态不变。
- 下游统计与判定书回查排除 `retracted` 条目；历史查询仍可看到条目与撤回原因。
- 新绑定不得引用已撤回运行（退出 2 `BINDING_RUN_RETRACTED`）。

### 差分

`canonical diff --from <vA> --to <vB>` 返回：`added`、`removed`、`changed`
（`run_id` 与变化字段）、`retracted`（本次新撤回的 `run_id`）、`binding_changes`
（`added`/`removed`/`changed` 的绑定键与字段）。

## 6. 判定书数字包与回查

`canonical/decision_pack.json`：

```json
{
  "schema_version": 1,
  "snapshot_version": "v1-submission",
  "numbers": [
    {
      "number_id": "N1",
      "claim_id": "C1",
      "run_id": "<run_id>",
      "metric": "accuracy",
      "value": 0.912,
      "n": 10000,
      "unit": "<unit>",
      "figure": "fig2",
      "table": "tab1"
    }
  ],
  "generated_at_utc": "2026-12-15T12:30:00Z"
}
```

`verify --decision-pack <path>`（可带 `--run-id` 或独立执行）回查：

1. 数字包 `schema_version` 与 `snapshot_version` 一致；
2. 每项 `run_id` 在当前/指定快照中存在且非 `retracted`；
3. `(claim_id, run_id, metric)` 在 `bindings` 中存在（缺省退回 `(run_id, metric)`）；
4. `value` 按位级相等与绑定值比较，`n` 与绑定样本量比较；
5. 若存在 `replay_result.json` 或 `evaluation.json`，再与离线复算/评测指标按位级比较；
6. 任一差异或引用撤回条目输出差异项并退出 1。

## 7. Manifest、行级身份与评测

`outputs/<run_kind>/<run_id>/manifest.json`：

`schema_version`、`run_id`、`run_kind`、`finalized`、`finalized_at_utc`、`files[]`
（`path`、`sha256`、`bytes`、`rows`、`line_count`）、`expected_totals`、
`actual_totals`、`evaluation_sha256`、`guard_report_sha256`。

- `verify` 校验 `finalized=true`、每个文件存在、SHA-256、字节数、行数；文件增大或内容变化
  报告 `appended`/`hash_changed` 并阻断晋升。
- 预期产物逐项核对存在、可选 `sha256`、`rows` 与总行数；预期产物必须出现在 manifest。
- 行级身份：JSONL/CSV 或声明 `rows` 的产物按 `row_identity.column` 检查非空与唯一；若行含
  `run_id` 列必须非空且等于当前 `run_id`；若含 `source_run_id` 列必须非空。

`evaluation.json`（以及 `replay_result.json`）核心字段：

`schema_version`、`run_id`、`exp_slug`、`metrics`、`primary_metric`、`primary_value`、
`n`、`source_artifact`、`source_artifact_sha256`、`metric_spec_sha256`；
`evaluation_sha256` 为上述核心字段规范化 JSON 的 SHA-256（不含评测时间戳，保证离线复算可
重现）。文件另含 `evaluated_at_utc`、`mode`；复算文件另含 `matches_recorded` 与
`recorded_evaluation_sha256`。

指标计算：支持 `accuracy`、`precision`、`recall`、`f1`、`mse`、`mae`、`rmse`（使用
`label_key`/`pred_key`，缺省 `y_true`/`y_pred`），以及 `field` + `aggregation`
（`mean`/`sum`/`min`/`max`/`count`/`first`/`last`/`rate`）。`eval --replay <run_id> --atomic`
从落盘产物离线复算，以 `.tmp` + `os.replace` 原子写入 `replay_result.json`；与记录哈希不一致
时仍写出诊断文件并退出 1。

## 8. 退出码

- `0` 成功。
- `1` 内容校验失败：`prereg validate`、`precheck`、`verify`、`eval --replay` 不一致、门禁失败、
  审批/计划过期或哈希漂移、同步网络/策略失败、归档校验失败。
- `2` 前置条件/策略/用法失败：`freeze`/`run`/`promote` 拒绝启动、哈希不符、签名缺失/无效、
  参数覆盖冻结字段、秘密命中、锁超时、`run_id` 冲突耗尽、不支持的 `schema_version`。
