"""权威索引（CANONICAL）：指针、不可变快照、事件流与 CAS 晋升。

快照自身不包含自身哈希；``CANONICAL.json`` 与事件记录保存快照文件字节的 SHA-256。
版本号 ``vN-<stage>`` 中的 N 单调递增且永不复用；与 SwanLab 同步状态完全解耦。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from .guards import (
    PIN_EMPTY_HASH,
    PreconditionError,
    UsageError,
    ValidationError,
    atomic_write_bytes,
    atomic_write_json,
    canonical_json_bytes,
    canonical_json_sha256,
    canonical_json_text,
    fsync_directory,
    sha256_bytes,
)

POINTER_FILENAME = "CANONICAL.json"
EVENTS_FILENAME = "events.jsonl"
SNAPSHOTS_DIRNAME = "snapshots"
LOCK_FILENAME = ".lock"
STAGE_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
VERSION_RE = re.compile(r"^v([1-9]\d*)-([a-z0-9][a-z0-9-]*)$")
EVENT_EMPTY_HASH = "0" * 64
FORBIDDEN_SYNC_KEYS = {"sync_status", "sync_receipt_id", "remote_url", "sync_receipts"}


def _now_iso(moment: datetime | None = None) -> str:
    moment = moment or datetime.now(timezone.utc)
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_dir(exp_root: Path) -> Path:
    return Path(exp_root) / "canonical"


def pointer_path(exp_root: Path) -> Path:
    return canonical_dir(exp_root) / POINTER_FILENAME


def snapshots_dir(exp_root: Path) -> Path:
    return canonical_dir(exp_root) / SNAPSHOTS_DIRNAME


def events_path(exp_root: Path) -> Path:
    return canonical_dir(exp_root) / EVENTS_FILENAME


def lock_path(exp_root: Path) -> Path:
    return canonical_dir(exp_root) / LOCK_FILENAME


def snapshot_relative_path(version: str) -> str:
    return f"{SNAPSHOTS_DIRNAME}/{version}.json"


def _canonical_lock(exp_root: Path, *, actor_alias: str = "system", timeout: float = 10.0):
    from .run_ctx import file_lock

    canonical_dir(exp_root).mkdir(parents=True, exist_ok=True)
    return file_lock(
        lock_path(exp_root),
        purpose="canonical",
        node_id=actor_alias,
        timeout=timeout,
    )


# ---------------------------------------------------------------------------
# 指针、快照与事件读取
# ---------------------------------------------------------------------------


def load_pointer(exp_root: Path) -> dict[str, Any] | None:
    path = pointer_path(exp_root)
    if not path.is_file():
        return None
    try:
        pointer = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError(f"CANONICAL.json 无法解析: {exc.__class__.__name__}") from exc
    if not isinstance(pointer, dict):
        raise ValidationError("CANONICAL.json 顶层必须为对象")
    if pointer.get("schema_version") != 1:
        raise PreconditionError(
            f"不支持的 CANONICAL schema_version: {pointer.get('schema_version')!r}",
            code="SCHEMA_VERSION_UNSUPPORTED",
        )
    return pointer


def _resolve_snapshot_file(exp_root: Path, snapshot_path: str) -> Path:
    if not isinstance(snapshot_path, str) or not snapshot_path.strip():
        raise ValidationError("snapshot_path 为空")
    relative = Path(snapshot_path)
    if relative.is_absolute() or re.match(r"^[A-Za-z]:", snapshot_path):
        raise ValidationError("snapshot_path 必须为 canonical 内相对路径")
    target = (canonical_dir(exp_root) / relative).resolve()
    try:
        target.relative_to(canonical_dir(exp_root).resolve())
    except ValueError as exc:
        raise ValidationError("snapshot_path 越出 canonical 目录") from exc
    return target


def load_snapshot_by_version(exp_root: Path, version: str) -> tuple[dict[str, Any], str, Path]:
    if not VERSION_RE.fullmatch(version or ""):
        raise PreconditionError(f"非法快照版本名: {version}", code="VERSION_INVALID")
    target = snapshots_dir(exp_root) / f"{version}.json"
    if not target.is_file():
        raise PreconditionError(f"快照不存在: {version}", code="SNAPSHOT_MISSING")
    raw = target.read_bytes()
    digest = sha256_bytes(raw)
    try:
        snapshot = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError("快照不是合法 JSON") from exc
    if not isinstance(snapshot, dict):
        raise ValidationError("快照顶层必须为对象")
    if snapshot.get("schema_version") != 1:
        raise PreconditionError(
            f"不支持的快照 schema_version: {snapshot.get('schema_version')!r}",
            code="SCHEMA_VERSION_UNSUPPORTED",
        )
    if snapshot.get("version") != version:
        raise ValidationError("快照 version 字段与文件名不一致")
    return snapshot, digest, target


def get_canonical(exp_root: Path, version: str | None = None) -> dict[str, Any]:
    """读取当前指针或指定版本快照，并校验其 SHA-256 完整性。"""
    exp_root = Path(exp_root)
    pointer = load_pointer(exp_root)
    if version is None:
        if pointer is None:
            raise PreconditionError("CANONICAL 尚未初始化", code="CANONICAL_MISSING")
        version = str(pointer.get("current_version") or "")
        if not version:
            raise ValidationError("CANONICAL.json 缺少 current_version")
    snapshot, digest, target = load_snapshot_by_version(exp_root, version)
    declared = None
    if pointer is not None and pointer.get("current_version") == version:
        declared = pointer.get("snapshot_sha256")
        expected_path = pointer.get("snapshot_path")
        if isinstance(expected_path, str):
            resolved = _resolve_snapshot_file(exp_root, expected_path)
            if resolved != target.resolve():
                raise ValidationError("CANONICAL.json 指针路径与快照文件不一致")
    if isinstance(declared, str) and digest.lower() != declared.lower():
        raise ValidationError(
            "快照文件哈希与 CANONICAL.json 的 snapshot_sha256 不一致（快照被篡改）",
            code="SNAPSHOT_HASH_MISMATCH",
        )
    return {
        "pointer": pointer,
        "snapshot": snapshot,
        "version": version,
        "snapshot_sha256": digest,
        "snapshot_path": snapshot_relative_path(version),
        "path": target,
        "verified": True,
    }


def event_line_sha256(event: Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json_bytes(dict(event)))


def read_events(exp_root: Path) -> tuple[list[dict[str, Any]], list[str]]:
    path = events_path(exp_root)
    if not path.is_file():
        return [], []
    events: list[dict[str, Any]] = []
    errors: list[str] = []
    previous_hash = EVENT_EMPTY_HASH
    expected_seq = 1
    for line_number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            errors.append(f"canonical/events.jsonl 第 {line_number} 行不是合法 JSON")
            continue
        if not isinstance(event, dict):
            errors.append(f"canonical/events.jsonl 第 {line_number} 行必须为对象")
            continue
        if event.get("seq") != expected_seq:
            errors.append(
                f"canonical/events.jsonl 第 {line_number} 行 seq 不连续（期望 {expected_seq}）"
            )
        if event.get("prev_event_sha256") != previous_hash:
            errors.append(
                f"canonical/events.jsonl 第 {line_number} 行 prev_event_sha256 链断裂"
            )
        previous_hash = event_line_sha256(event)
        expected_seq = int(event.get("seq") or expected_seq) + 1
        events.append(event)
    return events, errors


def _scan_forbidden_sync_keys(value: Any, path: str = "$") -> list[str]:
    hits: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            if str(key) in FORBIDDEN_SYNC_KEYS:
                hits.append(f"{path}.{key}")
            hits.extend(_scan_forbidden_sync_keys(item, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            hits.extend(_scan_forbidden_sync_keys(item, f"{path}[{index}]"))
    return hits


# ---------------------------------------------------------------------------
# 版本号与快照构造
# ---------------------------------------------------------------------------


def next_version_number(exp_root: Path) -> int:
    """基于指针与事件流计算下一个单调递增版本号（N 永不复用）。"""
    maximum = 0
    pointer = load_pointer(exp_root)
    if pointer:
        current = str(pointer.get("current_version") or "")
        match = VERSION_RE.fullmatch(current)
        if match:
            maximum = max(maximum, int(match.group(1)))
    events, _ = read_events(exp_root)
    for event in events:
        for key in ("from_version", "to_version"):
            value = event.get(key)
            if isinstance(value, str):
                match = VERSION_RE.fullmatch(value)
                if match:
                    maximum = max(maximum, int(match.group(1)))
    return maximum + 1


def _load_bindings_input(
    bindings_path: Path | None, bindings: Any
) -> dict[str, Any]:
    payload: Any = bindings
    if bindings_path is not None:
        path = Path(bindings_path)
        if not path.is_file():
            raise PreconditionError("bindings 文件不存在", code="BINDINGS_MISSING")
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationError("bindings 文件不是合法 JSON") from exc
    if payload is None:
        return {"bindings": [], "entries": [], "retract": [], "paper_anchor": None}
    if isinstance(payload, list):
        return {"bindings": payload, "entries": [], "retract": [], "paper_anchor": None}
    if not isinstance(payload, dict):
        raise ValidationError("bindings 顶层必须为对象或数组")
    return {
        "bindings": list(payload.get("bindings") or []),
        "entries": list(payload.get("entries") or []),
        "retract": list(payload.get("retract") or []),
        "paper_anchor": payload.get("paper_anchor"),
        "replace_bindings": bool(payload.get("replace_bindings")),
    }


def _normalize_retract_requests(raw: Any) -> list[dict[str, str]]:
    requests: list[dict[str, str]] = []
    if raw is None:
        return requests
    if isinstance(raw, Mapping):
        raw = [raw]
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise ValidationError("retract 必须为数组、对象或字符串")
    for item in raw:
        if isinstance(item, str):
            if ":" not in item:
                raise UsageError("retract 字符串格式应为 run_id:reason")
            run_id, _, reason = item.partition(":")
            requests.append({"run_id": run_id.strip(), "reason": reason.strip()})
        elif isinstance(item, Mapping):
            run_id = str(item.get("run_id") or "").strip()
            reason = str(item.get("reason") or "").strip()
            if not run_id or not reason:
                raise ValidationError("retract 条目必须包含 run_id 与 reason")
            requests.append({"run_id": run_id, "reason": reason})
        else:
            raise ValidationError("retract 条目类型非法")
    return requests


def _binding_key(binding: Mapping[str, Any]) -> tuple[str, str, str]:
    return (
        str(binding.get("claim_id") or ""),
        str(binding.get("run_id") or ""),
        str(binding.get("metric") or ""),
    )


def _normalize_bindings(
    raw_bindings: Sequence[Any],
    entries_by_run: Mapping[str, Mapping[str, Any]],
    previous_bindings: Sequence[Mapping[str, Any]],
    *,
    replace: bool,
) -> list[dict[str, Any]]:
    combined: dict[tuple[str, str, str], dict[str, Any]] = {}
    if not replace:
        for binding in previous_bindings:
            if isinstance(binding, Mapping):
                combined[_binding_key(binding)] = dict(binding)
    for item in raw_bindings:
        if not isinstance(item, Mapping):
            raise ValidationError("binding 条目必须为对象")
        claim_id = str(item.get("claim_id") or "").strip()
        run_id = str(item.get("run_id") or "").strip()
        metric = str(item.get("metric") or "").strip()
        if not claim_id or not run_id or not metric:
            raise ValidationError("binding 必须包含 claim_id、run_id 与 metric")
        if "value" not in item:
            raise ValidationError(f"binding {claim_id}/{metric} 缺少 value")
        entry = entries_by_run.get(run_id)
        if entry is None:
            raise PreconditionError(
                f"binding 引用的运行不在快照条目中: {run_id}", code="BINDING_RUN_MISSING"
            )
        if entry.get("status") == "retracted":
            raise PreconditionError(
                f"binding 引用的运行已撤回: {run_id}", code="BINDING_RUN_RETRACTED"
            )
        normalized = dict(item)
        normalized.setdefault("prereg_sha256", entry.get("prereg_sha256"))
        normalized.setdefault("env_profile_sha256", entry.get("env_profile_sha256"))
        normalized.setdefault("evaluation_sha256", entry.get("evaluation_sha256"))
        combined[_binding_key(normalized)] = normalized
    return list(combined.values())


# ---------------------------------------------------------------------------
# CAS 晋升
# ---------------------------------------------------------------------------


def promote(
    exp_root: Path,
    *,
    stage: str,
    bindings_path: Path | None = None,
    bindings: Any = None,
    actor_alias: str = "x-dc",
    paper_anchor: Mapping[str, Any] | None = None,
    retract: Any = None,
    expected_event_seq: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """在 canonical/.lock 下校验运行、写不可变快照、CAS 推进指针并追加事件。"""
    from . import run_ctx

    exp_root = Path(exp_root)
    if not isinstance(stage, str) or not STAGE_RE.fullmatch(stage):
        raise PreconditionError("stage 必须为短横线小写标识（如 submission/revision）", code="STAGE_INVALID")
    input_data = _load_bindings_input(
        Path(bindings_path) if bindings_path is not None else None, bindings
    )
    retract_requests = _normalize_retract_requests(input_data.get("retract")) + _normalize_retract_requests(
        retract
    )

    base_pointer = load_pointer(exp_root)
    base_seq = int((base_pointer or {}).get("event_seq") or 0)
    if expected_event_seq is not None and int(expected_event_seq) != base_seq:
        raise PreconditionError(
            f"CAS 冲突：当前 event_seq={base_seq}，期望 {expected_event_seq}；请基于最新版本重新生成快照",
            code="CANONICAL_CAS_CONFLICT",
            details={"current_version": (base_pointer or {}).get("current_version"), "event_seq": base_seq},
        )
    current_version = (base_pointer or {}).get("current_version")
    previous_snapshot: dict[str, Any] | None = None
    previous_sha: str | None = None
    if current_version:
        previous_snapshot, previous_sha, _ = load_snapshot_by_version(exp_root, str(current_version))
        pointer_sha = (base_pointer or {}).get("snapshot_sha256")
        if isinstance(pointer_sha, str) and previous_sha.lower() != pointer_sha.lower():
            raise ValidationError(
                "当前快照哈希与 CANONICAL.json 指针不一致（快照被篡改）",
                code="SNAPSHOT_HASH_MISMATCH",
            )

    previous_entries: list[dict[str, Any]] = []
    previous_bindings: list[dict[str, Any]] = []
    if previous_snapshot:
        for entry in previous_snapshot.get("entries") or []:
            if isinstance(entry, Mapping):
                previous_entries.append(dict(entry))
        for binding in previous_snapshot.get("bindings") or []:
            if isinstance(binding, Mapping):
                previous_bindings.append(dict(binding))

    entries_by_run: dict[str, dict[str, Any]] = {
        str(entry.get("run_id")): dict(entry) for entry in previous_entries
    }

    requested_run_ids: list[str] = []
    for raw_entry in input_data.get("entries") or []:
        if isinstance(raw_entry, str):
            requested_run_ids.append(raw_entry)
        elif isinstance(raw_entry, Mapping) and raw_entry.get("run_id"):
            requested_run_ids.append(str(raw_entry["run_id"]))
    for binding in input_data.get("bindings") or []:
        if isinstance(binding, Mapping) and binding.get("run_id"):
            requested_run_ids.append(str(binding["run_id"]))

    for run_id in dict.fromkeys(requested_run_ids):
        existing_entry = entries_by_run.get(run_id)
        if isinstance(existing_entry, Mapping) and existing_entry.get("status") == "retracted":
            # 已撤回条目保持撤回状态；新绑定引用它会在 _normalize_bindings 中被拒绝。
            continue
        state = run_ctx.load_run_state(exp_root, run_id)
        projection = state["projection"]
        run_record = state["run_record"]
        if state.get("void_marker"):
            raise PreconditionError(
                f"运行已作废，拒绝晋升: {run_id}", code="PROMOTE_REJECTED_VOIDED"
            )
        if projection.get("run_kind") != "official" or run_record.get("run_kind") != "official":
            raise PreconditionError(
                f"仅 official 运行可进入 CANONICAL: {run_id}", code="PROMOTE_REJECTED_KIND"
            )
        if projection.get("git_dirty") is not False or projection.get("git_untracked_count") not in (0, None):
            raise PreconditionError(
                f"运行未满足干净树门槛: {run_id}", code="PROMOTE_REJECTED_DIRTY"
            )
        bundle = run_ctx.load_run_bundle(exp_root, run_id)
        if bundle["frozen"].get("tag_signature_verified") is not True:
            raise PreconditionError(
                f"运行未绑定有效签名 Tag（smoke/quick 冻结不可晋升）: {run_id}",
                code="PROMOTE_REJECTED_SIGNATURE",
            )
        verification = run_ctx.verify_run(
            exp_root, run_id, write_report=False, update_ledger=False
        )
        if not verification.get("ok"):
            raise PreconditionError(
                f"运行验证未通过，拒绝晋升: {run_id}",
                code="PROMOTE_REJECTED_VERIFY",
                details={"errors": verification.get("errors", [])[:10]},
            )
        artifact_summary = verification.get("artifacts") or []
        evaluation_sha = projection.get("evaluation_sha256") or verification.get(
            "evaluation_sha256"
        )
        guard_report_sha = projection.get("guard_report_sha256") or verification.get(
            "guard_report_sha256"
        )
        entries_by_run[run_id] = {
            "run_id": run_id,
            "exp_slug": projection.get("exp_slug") or run_record.get("exp_slug"),
            "status": "active",
            "prereg_version": projection.get("prereg_version") or run_record.get("prereg_version"),
            "prereg_sha256": projection.get("prereg_sha256") or bundle["prereg_sha256"],
            "env_profile_sha256": projection.get("env_profile_sha256")
            or run_record.get("env_profile_sha256"),
            "evaluation_sha256": evaluation_sha,
            "guard_report_sha256": guard_report_sha,
            "retraction": None,
        }
        if not entries_by_run[run_id].get("evaluation_sha256"):
            raise PreconditionError(
                f"运行缺少统一评测哈希，拒绝晋升: {run_id}",
                code="PROMOTE_REJECTED_EVALUATION",
            )

    next_number = next_version_number(exp_root)
    new_version = f"v{next_number}-{stage}"
    created_at = _now_iso(now)

    retract_events: list[dict[str, Any]] = []
    for request in retract_requests:
        run_id = request["run_id"]
        reason = request["reason"]
        entry = entries_by_run.get(run_id)
        if entry is None:
            raise PreconditionError(
                f"撤回目标不在快照条目中: {run_id}", code="RETRACT_TARGET_MISSING"
            )
        if entry.get("status") == "retracted":
            continue
        entry["status"] = "retracted"
        entry["retraction"] = {
            "retracted_in": new_version,
            "reason": reason,
            "actor_alias": actor_alias,
            "retracted_at_utc": created_at,
        }
        retract_events.append(
            {
                "schema_version": 1,
                "ts_utc": created_at,
                "event_type": "retract",
                "from_version": current_version,
                "to_version": new_version,
                "snapshot_sha256": None,
                "actor_alias": actor_alias,
                "reason": f"{run_id}: {reason}",
                "anchor_tag": None,
            }
        )

    normalized_bindings = _normalize_bindings(
        input_data.get("bindings") or [],
        entries_by_run,
        previous_bindings,
        replace=bool(input_data.get("replace_bindings")),
    )
    snapshot_entries = [entries_by_run[run_id] for run_id in sorted(entries_by_run)]
    effective_paper_anchor = (
        dict(paper_anchor)
        if paper_anchor is not None
        else input_data.get("paper_anchor")
        if input_data.get("paper_anchor") is not None
        else (previous_snapshot or {}).get("paper_anchor")
    )
    snapshot: dict[str, Any] = {
        "schema_version": 1,
        "version": new_version,
        "stage": stage,
        "parent_version": current_version,
        "supersedes": [current_version] if current_version else [],
        "created_at_utc": created_at,
        "paper_anchor": effective_paper_anchor,
        "bindings": normalized_bindings,
        "entries": snapshot_entries,
    }
    forbidden = _scan_forbidden_sync_keys(snapshot)
    if forbidden:
        raise ValidationError(f"快照不得包含 SwanLab 同步字段: {forbidden[:5]}")
    snapshot_bytes = canonical_json_bytes(snapshot)
    snapshot_sha = sha256_bytes(snapshot_bytes)
    for event in retract_events:
        event["snapshot_sha256"] = snapshot_sha
    stage_event: dict[str, Any] = {
        "schema_version": 1,
        "ts_utc": created_at,
        "event_type": "promote",
        "from_version": current_version,
        "to_version": new_version,
        "snapshot_sha256": snapshot_sha,
        "actor_alias": actor_alias,
        "reason": f"promote {new_version}",
        "anchor_tag": (effective_paper_anchor or {}).get("anchor_tag")
        if isinstance(effective_paper_anchor, Mapping)
        else None,
    }
    new_events = retract_events + [stage_event]

    with _canonical_lock(exp_root, actor_alias=actor_alias):
        live_pointer = load_pointer(exp_root)
        live_seq = int((live_pointer or {}).get("event_seq") or 0)
        if live_seq != base_seq:
            raise PreconditionError(
                f"CAS 冲突：event_seq 已从 {base_seq} 变为 {live_seq}；请基于当前版本 {live_pointer.get('current_version') if live_pointer else None} 重新生成快照",
                code="CANONICAL_CAS_CONFLICT",
                details={
                    "current_version": (live_pointer or {}).get("current_version"),
                    "event_seq": live_seq,
                },
            )
        target = snapshots_dir(exp_root) / f"{new_version}.json"
        if target.exists():
            existing_bytes = target.read_bytes()
            existing_sha = sha256_bytes(existing_bytes)
            if existing_sha == snapshot_sha and (live_pointer or {}).get("current_version") == new_version:
                return {
                    "version": new_version,
                    "snapshot_path": snapshot_relative_path(new_version),
                    "snapshot_sha256": snapshot_sha,
                    "pointer": live_pointer,
                    "snapshot": snapshot,
                    "idempotent": True,
                }
            raise PreconditionError(
                f"快照已存在且不可变: {new_version}；请在下一次晋升使用新版本号",
                code="SNAPSHOT_IMMUTABLE",
            )
        snapshots_dir(exp_root).mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(target, snapshot_bytes)
        # 计算事件链并先更新指针，再追加事件（与设计顺序一致）。
        existing_events, event_errors = read_events(exp_root)
        if event_errors:
            raise ValidationError("canonical/events.jsonl 事件链损坏: " + "; ".join(event_errors[:3]))
        previous_hash = (
            event_line_sha256(existing_events[-1]) if existing_events else EVENT_EMPTY_HASH
        )
        next_seq = (existing_events[-1]["seq"] if existing_events else 0) + 1
        final_events: list[dict[str, Any]] = []
        previous_hash = (
            event_line_sha256(existing_events[-1]) if existing_events else EVENT_EMPTY_HASH
        )
        for offset, event in enumerate(new_events):
            item = dict(event)
            item["seq"] = next_seq + offset
            item["prev_event_sha256"] = previous_hash
            previous_hash = event_line_sha256(item)
            final_events.append(item)
        final_seq = final_events[-1]["seq"]
        pointer = {
            "schema_version": 1,
            "current_version": new_version,
            "snapshot_path": snapshot_relative_path(new_version),
            "snapshot_sha256": snapshot_sha,
            "previous_version": current_version,
            "event_seq": final_seq,
            "updated_at_utc": created_at,
            "approved_by_alias": actor_alias,
        }
        atomic_write_json(pointer_path(exp_root), pointer)
        events_file = events_path(exp_root)
        events_file.parent.mkdir(parents=True, exist_ok=True)
        with events_file.open("a", encoding="utf-8", newline="\n") as stream:
            for event in final_events:
                stream.write(canonical_json_text(event))
                stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        fsync_directory(events_file.parent)
        return {
            "version": new_version,
            "snapshot_path": snapshot_relative_path(new_version),
            "snapshot_sha256": snapshot_sha,
            "pointer": pointer,
            "snapshot": snapshot,
            "events": final_events,
            "idempotent": False,
        }


def retract_run(
    exp_root: Path,
    *,
    run_id: str,
    reason: str,
    stage: str = "revision",
    actor_alias: str = "x-dc",
    now: datetime | None = None,
) -> dict[str, Any]:
    return promote(
        exp_root,
        stage=stage,
        retract=[{"run_id": run_id, "reason": reason}],
        actor_alias=actor_alias,
        now=now,
    )


# ---------------------------------------------------------------------------
# 差分与完整性校验
# ---------------------------------------------------------------------------


def diff_snapshots(from_snapshot: Mapping[str, Any], to_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    from_entries = {
        str(entry.get("run_id")): entry
        for entry in (from_snapshot.get("entries") or [])
        if isinstance(entry, Mapping)
    }
    to_entries = {
        str(entry.get("run_id")): entry
        for entry in (to_snapshot.get("entries") or [])
        if isinstance(entry, Mapping)
    }
    added = sorted(set(to_entries) - set(from_entries))
    removed = sorted(set(from_entries) - set(to_entries))
    changed: list[dict[str, Any]] = []
    retracted: list[str] = []
    for run_id in sorted(set(from_entries) & set(to_entries)):
        before = from_entries[run_id]
        after = to_entries[run_id]
        if after.get("status") == "retracted" and before.get("status") != "retracted":
            retracted.append(run_id)
        fields = sorted(
            key
            for key in set(before) | set(after)
            if key not in {"retraction"} and before.get(key) != after.get(key)
        )
        if fields:
            changed.append({"run_id": run_id, "fields": fields})
    from_bindings = {
        _binding_key(binding): binding
        for binding in (from_snapshot.get("bindings") or [])
        if isinstance(binding, Mapping)
    }
    to_bindings = {
        _binding_key(binding): binding
        for binding in (to_snapshot.get("bindings") or [])
        if isinstance(binding, Mapping)
    }
    binding_changes = {
        "added": [list(key) for key in sorted(set(to_bindings) - set(from_bindings))],
        "removed": [list(key) for key in sorted(set(from_bindings) - set(to_bindings))],
        "changed": [
            {"binding": list(key), "fields": sorted(
                field
                for field in set(from_bindings[key]) | set(to_bindings[key])
                if from_bindings[key].get(field) != to_bindings[key].get(field)
            )}
            for key in sorted(set(from_bindings) & set(to_bindings))
            if from_bindings[key] != to_bindings[key]
        ],
    }
    return {
        "from_version": from_snapshot.get("version"),
        "to_version": to_snapshot.get("version"),
        "added": added,
        "removed": removed,
        "changed": changed,
        "retracted": retracted,
        "binding_changes": binding_changes,
    }


def diff_canonical(exp_root: Path, from_version: str, to_version: str) -> dict[str, Any]:
    from_snapshot, _, _ = load_snapshot_by_version(Path(exp_root), from_version)
    to_snapshot, _, _ = load_snapshot_by_version(Path(exp_root), to_version)
    return diff_snapshots(from_snapshot, to_snapshot)


def verify_canonical(exp_root: Path) -> dict[str, Any]:
    exp_root = Path(exp_root)
    errors: list[str] = []
    warnings: list[str] = []
    pointer = load_pointer(exp_root)
    if pointer is None:
        return {
            "ok": True,
            "exists": False,
            "errors": [],
            "warnings": ["CANONICAL 尚未初始化"],
        }
    current_version = str(pointer.get("current_version") or "")
    snapshot: dict[str, Any] | None = None
    try:
        snapshot, digest, _ = load_snapshot_by_version(exp_root, current_version)
        declared = pointer.get("snapshot_sha256")
        if not isinstance(declared, str) or digest.lower() != declared.lower():
            errors.append("CANONICAL.json snapshot_sha256 与快照文件不一致")
        expected_path = pointer.get("snapshot_path")
        if isinstance(expected_path, str):
            resolved = _resolve_snapshot_file(exp_root, expected_path)
            if resolved != (snapshots_dir(exp_root) / f"{current_version}.json").resolve():
                errors.append("CANONICAL.json snapshot_path 与 current_version 不一致")
    except (ValidationError, PreconditionError) as exc:
        errors.append(str(exc))
        snapshot = None
    if snapshot is not None:
        forbidden = _scan_forbidden_sync_keys(snapshot)
        if forbidden:
            errors.append(f"快照包含 SwanLab 同步字段: {forbidden[:3]}")
        if snapshot.get("version") != current_version:
            errors.append("快照 version 与指针 current_version 不一致")
        for entry in snapshot.get("entries") or []:
            if isinstance(entry, Mapping):
                retraction = entry.get("retraction")
                if entry.get("status") == "retracted" and not isinstance(retraction, Mapping):
                    errors.append(f"已撤回条目缺少 retraction 详情: {entry.get('run_id')}")
    events, event_errors = read_events(exp_root)
    errors.extend(event_errors)
    for event in events:
        hits = _scan_forbidden_sync_keys(event)
        if hits:
            errors.append(f"事件流包含 SwanLab 同步字段: {hits[:3]}")
    if events:
        last_seq = events[-1].get("seq")
        if int(pointer.get("event_seq") or 0) != int(last_seq or 0):
            errors.append(
                f"CANONICAL.json event_seq={pointer.get('event_seq')} 与事件流最后 seq={last_seq} 不一致"
            )
    elif int(pointer.get("event_seq") or 0) != 0:
        errors.append("CANONICAL.json event_seq 非零但事件流为空")
    return {
        "ok": not errors,
        "exists": True,
        "version": current_version,
        "snapshot_sha256": pointer.get("snapshot_sha256"),
        "event_seq": pointer.get("event_seq"),
        "events_count": len(events),
        "errors": errors,
        "warnings": warnings,
    }


# 常用别名，方便库调用方使用。
verify = verify_canonical
diff = diff_canonical
