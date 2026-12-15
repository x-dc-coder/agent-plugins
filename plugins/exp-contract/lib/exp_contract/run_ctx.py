"""实验运行上下文（run_ctx）：目录布局、台账锁与轮转、续跑、对账、作废与生命周期 Hook。"""

from __future__ import annotations

import json
import os
import posixpath
import re
import secrets
import shutil
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from . import run_id as run_id_mod
from .guards import (
    PreconditionError,
    UsageError,
    ValidationError,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    canonical_json_bytes,
    canonical_json_sha256,
    canonical_json_text,
    collect_git_state,
    find_secret_findings,
    fsync_directory,
    hash_file_stats,
    iter_data_rows,
    redact_text,
    sha256_bytes,
    sha256_file,
    validate_row_identity,
    verify_guard_pins,
    verify_manifest,
    verify_signed_tag,
)

MARKER_FILENAME = ".exp-contract.yaml"
RUN_KINDS = ("official", "smoke", "quick", "deprecated")
RUN_INDEX_FILENAME = "index.jsonl"
RUN_LOCK_FILENAME = "index.lock"
RESUME_ROWS_FILENAME = "resume.rows.jsonl"
DEFAULT_MAX_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_LINES = 50_000
DEFAULT_LOCK_TIMEOUT = 10.0
DEFAULT_LOCK_STALE_SECONDS = 300.0
DEFAULT_POLL_INTERVAL = 0.1
MAX_RUN_DIR_BYTES = 200 * 1024
CHECKPOINT_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
ARCHIVE_NAME_RE = re.compile(r"^index-(\d{8}T\d{6}Z)-(\d+)\.jsonl$")
TERMINAL_STATUSES = {"succeeded", "failed", "stopped", "voided"}

HOOK_EVENTS = ("on_enter", "on_stage", "on_exit", "on_void")
_HOOKS: dict[str, list[Callable[[dict[str, Any]], Any]]] = {name: [] for name in HOOK_EVENTS}


# ---------------------------------------------------------------------------
# 生命周期 Hook（默认纯标准库、零外部依赖）
# ---------------------------------------------------------------------------


def register_hook(event: str, callback: Callable[[dict[str, Any]], Any]) -> None:
    if event not in HOOK_EVENTS:
        raise UsageError(f"未知生命周期 Hook 事件: {event}")
    if not callable(callback):
        raise UsageError("Hook 回调必须可调用")
    _HOOKS[event].append(callback)


def unregister_hook(event: str, callback: Callable[[dict[str, Any]], Any]) -> None:
    if event in _HOOKS and callback in _HOOKS[event]:
        _HOOKS[event].remove(callback)


def clear_hooks() -> None:
    for name in HOOK_EVENTS:
        _HOOKS[name].clear()


def list_hooks() -> dict[str, int]:
    return {name: len(callbacks) for name, callbacks in _HOOKS.items()}


def emit_hook(event: str, payload: Mapping[str, Any]) -> list[str]:
    """触发生命周期 Hook；未注册任何 Hook 时为空操作，异常只记录不破坏主流程。"""
    if event not in _HOOKS:
        raise UsageError(f"未知生命周期 Hook 事件: {event}")
    errors: list[str] = []
    for callback in list(_HOOKS[event]):
        try:
            callback(dict(payload))
        except Exception as exc:  # noqa: BLE001 - Hook 失败不掩盖契约状态
            errors.append(redact_text(f"{exc.__class__.__name__}: {exc}"))
    return errors


# ---------------------------------------------------------------------------
# 实验根解析与配置
# ---------------------------------------------------------------------------


def resolve_exp_root(
    explicit: str | Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
) -> Path:
    """按 ``--exp-root`` > ``EXP_CONTRACT_ROOT`` > 向上查找标记文件解析实验根。"""
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ if environ is None else environ
    env_root = env.get("EXP_CONTRACT_ROOT")
    if env_root:
        return Path(env_root).expanduser().resolve()
    start = Path(cwd or Path.cwd()).resolve()
    for candidate in (start, *start.parents):
        if (candidate / MARKER_FILENAME).is_file():
            return candidate
    raise PreconditionError(
        f"未找到实验契约根目录：请提供 --exp-root、设置 EXP_CONTRACT_ROOT 或创建 {MARKER_FILENAME}",
        code="EXP_ROOT_NOT_FOUND",
    )


def _naive_yaml_scalar(text: str) -> Any:
    lowered = text.strip().lower()
    if lowered in {"true", "yes"}:
        return True
    if lowered in {"false", "no"}:
        return False
    if lowered in {"null", "none", "~", ""}:
        return None
    if re.fullmatch(r"-?\d+", text.strip()):
        return int(text.strip())
    return text.strip().strip('"').strip("'")


def load_contract_config(exp_root: Path) -> dict[str, Any]:
    exp_root = Path(exp_root)
    config: dict[str, Any] = {
        "schema_version": 1,
        "project": None,
        "marker_path": None,
        "ledger": {"max_bytes": DEFAULT_MAX_BYTES, "max_lines": DEFAULT_MAX_LINES},
        "swanlab_command": None,
        "sync_plan_ttl_hours": 24,
    }
    marker = exp_root / MARKER_FILENAME
    if not marker.is_file():
        return config
    text = marker.read_text(encoding="utf-8-sig")
    data: Any = None
    try:
        import yaml  # type: ignore

        data = yaml.safe_load(text)
    except ImportError:
        data = {}
        for raw in text.splitlines():
            if ":" in raw and not raw.lstrip().startswith("#"):
                key, _, value = raw.partition(":")
                data[key.strip()] = _naive_yaml_scalar(value)
    except Exception:  # noqa: BLE001
        raise PreconditionError(f"{MARKER_FILENAME} 无法解析", code="CONTRACT_CONFIG_INVALID")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise PreconditionError(f"{MARKER_FILENAME} 顶层必须为映射", code="CONTRACT_CONFIG_INVALID")
    version = data.get("schema_version", 1)
    if version != 1:
        raise PreconditionError(
            f"不支持的 {MARKER_FILENAME} schema_version: {version!r}",
            code="SCHEMA_VERSION_UNSUPPORTED",
        )
    config["marker_path"] = MARKER_FILENAME
    if isinstance(data.get("project"), str):
        config["project"] = data["project"]
    if isinstance(data.get("swanlab_command"), str):
        config["swanlab_command"] = data["swanlab_command"]
    if isinstance(data.get("sync_plan_ttl_hours"), (int, float)):
        config["sync_plan_ttl_hours"] = max(1.0, float(data["sync_plan_ttl_hours"]))
    ledger = data.get("ledger")
    if isinstance(ledger, dict):
        max_bytes = ledger.get("max_bytes")
        max_lines = ledger.get("max_lines")
        if isinstance(max_bytes, int) and max_bytes > 0:
            config["ledger"]["max_bytes"] = max_bytes
        if isinstance(max_lines, int) and max_lines > 0:
            config["ledger"]["max_lines"] = max_lines
    return config


# ---------------------------------------------------------------------------
# 排他文件锁（runs/index.lock 与 canonical/.lock 共用）
# ---------------------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            process_query_limited = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(process_query_limited, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)) == 0:
                    return True
                return exit_code.value == 259  # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _utc_iso(moment: datetime | None = None) -> str:
    moment = moment or datetime.now(timezone.utc)
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(text: str | None) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


@contextmanager
def file_lock(
    lock_path: Path,
    *,
    purpose: str = "lock",
    node_id: str = "local",
    timeout: float = DEFAULT_LOCK_TIMEOUT,
    stale_after: float = DEFAULT_LOCK_STALE_SECONDS,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    warn: Callable[[str], None] | None = None,
) -> Iterator[Path]:
    """排他创建锁文件；超时退出码 2；仅陈旧且同节点进程不存在时清理陈旧锁。"""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.05, float(timeout))
    acquired_at = _utc_iso()
    payload = {
        "pid": os.getpid(),
        "node_id": node_id,
        "acquired_at_utc": acquired_at,
        "purpose": purpose,
    }
    payload_bytes = canonical_json_bytes(payload)
    acquired = False
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, payload_bytes)
                os.fsync(fd)
            finally:
                os.close(fd)
            acquired = True
            break
        except FileExistsError:
            try:
                raw = lock_path.read_text(encoding="utf-8-sig")
                existing = json.loads(raw)
            except (OSError, json.JSONDecodeError):
                existing = {}
                try:
                    age = time.time() - lock_path.stat().st_mtime
                except OSError:
                    age = 0.0
            else:
                acquired_time = _parse_utc(existing.get("acquired_at_utc"))
                age = (
                    (datetime.now(timezone.utc) - acquired_time).total_seconds()
                    if acquired_time
                    else 0.0
                )
            same_node = existing.get("node_id") in (node_id, "local", None)
            pid = existing.get("pid")
            stale = age >= stale_after
            if stale and same_node and (not isinstance(pid, int) or not _pid_alive(pid)):
                try:
                    lock_path.unlink()
                except OSError:
                    pass
                if warn:
                    warn(f"已清理陈旧锁: {lock_path.name}（pid={pid}）")
                continue
            if time.monotonic() >= deadline:
                raise PreconditionError(
                    f"获取文件锁超时（{timeout:.1f}s）: {lock_path.name}",
                    code="LOCK_TIMEOUT",
                )
            time.sleep(poll_interval)
        except OSError as exc:
            raise PreconditionError(
                f"无法创建锁文件: {exc.__class__.__name__}", code="LOCK_FAILED"
            ) from exc
    try:
        yield lock_path
    finally:
        if acquired:
            try:
                current = json.loads(lock_path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                current = None
            if current == payload:
                try:
                    lock_path.unlink()
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# 台账事件与投影
# ---------------------------------------------------------------------------

STANDARD_EVENT_FIELDS: dict[str, Any] = {
    "parent_run_id": None,
    "node_id": None,
    "exp_slug": None,
    "project": None,
    "run_kind": None,
    "status": None,
    "stage": None,
    "segment_key": None,
    "resume_key": None,
    "prereg_version": None,
    "prereg_sha256": None,
    "git_commit": None,
    "git_dirty": None,
    "git_untracked_count": None,
    "env_profile_sha256": None,
    "seed": None,
    "tags": None,
    "metrics_summary": None,
    "expected_artifacts": None,
    "artifacts": None,
    "row_counts": None,
    "evaluation_sha256": None,
    "guard_report_sha256": None,
    "sync_status": None,
    "sync_receipt_id": None,
    "void_marker": None,
    "voided_reason": None,
    "run_dir": None,
    "output_dir": None,
    "error_redacted": None,
}


def runs_root(exp_root: Path) -> Path:
    return Path(exp_root) / "runs"


def index_path(exp_root: Path) -> Path:
    return runs_root(exp_root) / RUN_INDEX_FILENAME


def index_lock_path(exp_root: Path) -> Path:
    return runs_root(exp_root) / RUN_LOCK_FILENAME


def archive_dir(exp_root: Path) -> Path:
    return runs_root(exp_root) / "archive"


def inbox_dir(exp_root: Path) -> Path:
    return runs_root(exp_root) / "inbox"


def make_event_id(node_id: str, moment: datetime | None = None) -> str:
    stamp = run_id_mod.utc_compact(moment)
    return f"evt-{stamp}-{node_id}-{secrets.token_hex(4)}"


def new_event(
    event_type: str,
    *,
    node_id: str,
    moment: datetime | None = None,
    **fields: Any,
) -> dict[str, Any]:
    moment = moment or datetime.now(timezone.utc)
    event: dict[str, Any] = {
        "schema_version": 1,
        "event_id": make_event_id(node_id, moment),
        "event_type": event_type,
        "ts_utc": _utc_iso(moment),
    }
    event.update(STANDARD_EVENT_FIELDS)
    event["node_id"] = node_id
    for key, value in fields.items():
        event[key] = value
    event["event_type"] = event_type
    event["ts_utc"] = fields.get("ts_utc") or event["ts_utc"]
    return event


def _archive_files(exp_root: Path) -> list[Path]:
    directory = archive_dir(exp_root)
    if not directory.is_dir():
        return []
    archives = [path for path in directory.glob("index-*.jsonl") if ARCHIVE_NAME_RE.fullmatch(path.name)]
    return sorted(archives, key=lambda path: (int(ARCHIVE_NAME_RE.fullmatch(path.name).group(2)), path.name))  # type: ignore[union-attr]


def read_index_events(exp_root: Path) -> dict[str, Any]:
    """按归档顺序 + 活动索引顺序读取台账事件；损坏行只报告不修改。"""
    exp_root = Path(exp_root)
    events: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    archives = _archive_files(exp_root)
    files = list(archives)
    active = index_path(exp_root)
    if active.is_file():
        files.append(active)
    for path in files:
        is_active = path == active
        raw_bytes = path.read_bytes()
        text = raw_bytes.decode("utf-8", errors="replace")
        lines = text.split("\n")
        has_trailing_newline = text.endswith("\n")
        if lines and lines[-1] == "":
            lines = lines[:-1]
        for line_index, raw in enumerate(lines):
            is_last = line_index == len(lines) - 1
            if not raw.strip():
                continue
            try:
                event = json.loads(raw)
            except json.JSONDecodeError:
                kind = "partial_tail" if (is_active and is_last and not has_trailing_newline) else "corrupt_line"
                issues.append(
                    {"path": path.name, "line": line_index + 1, "code": kind}
                )
                continue
            if not isinstance(event, dict):
                issues.append({"path": path.name, "line": line_index + 1, "code": "invalid_event"})
                continue
            events.append(event)
    return {
        "events": events,
        "issues": issues,
        "archives": archives,
        "active_index": active,
    }


def project_runs(events: Iterable[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """按 event_id 去重并按时间顺序投影每个 run 的最新状态。"""
    seen_ids: set[str] = set()
    ordered: list[Mapping[str, Any]] = []
    for event in events:
        event_id = event.get("event_id")
        if isinstance(event_id, str):
            if event_id in seen_ids:
                continue
            seen_ids.add(event_id)
        ordered.append(event)
    # 同一秒内的事件 ts_utc 相同；稳定排序保留台账追加顺序，使后写事件覆盖前写，
    # 避免随机 event_id 次序导致同步状态等投影回退到旧值。
    ordered.sort(key=lambda item: str(item.get("ts_utc") or ""))
    runs: dict[str, dict[str, Any]] = {}
    for event in ordered:
        run_id = event.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            continue
        state = runs.setdefault(run_id, {"run_id": run_id, "events": []})
        state["events"].append(event.get("event_type"))
        for key, value in event.items():
            if key in {"event_type", "event_id", "ts_utc", "schema_version", "events"}:
                continue
            if value is None:
                continue
            state[key] = value
        state["last_event_type"] = event.get("event_type")
        state["last_event_ts_utc"] = event.get("ts_utc")
    return runs


def _rotate_index_locked(exp_root: Path, config: Mapping[str, Any], node_id: str) -> dict[str, Any] | None:
    active = index_path(exp_root)
    if not active.is_file():
        return None
    raw = active.read_bytes()
    archive_root = archive_dir(exp_root)
    archive_root.mkdir(parents=True, exist_ok=True)
    existing = _archive_files(exp_root)
    next_seq = 0
    for path in existing:
        match = ARCHIVE_NAME_RE.fullmatch(path.name)
        if match:
            next_seq = max(next_seq, int(match.group(2)) + 1)
    stamp = run_id_mod.utc_compact()
    name = f"index-{stamp}-{next_seq:04d}.jsonl"
    target = archive_root / name
    while target.exists():
        next_seq += 1
        name = f"index-{stamp}-{next_seq:04d}.jsonl"
        target = archive_root / name
    digest = sha256_bytes(raw)
    os.replace(active, target)
    fsync_directory(archive_root)
    atomic_write_text(archive_root / f"{name}.sha256", digest + "\n")
    header = new_event(
        "index_header",
        node_id=node_id,
        previous_archive=f"runs/archive/{name}",
        archive_sha256=digest,
        status=None,
    )
    atomic_write_bytes(active, (canonical_json_text(header) + "\n").encode("utf-8"))
    fsync_directory(active.parent)
    return {"archive": f"runs/archive/{name}", "archive_sha256": digest}


def _should_rotate(active: Path, config: Mapping[str, Any]) -> bool:
    if not active.is_file():
        return False
    ledger_cfg = config.get("ledger") or {}
    max_bytes = int(ledger_cfg.get("max_bytes") or DEFAULT_MAX_BYTES)
    max_lines = int(ledger_cfg.get("max_lines") or DEFAULT_MAX_LINES)
    try:
        size = active.stat().st_size
        if size >= max_bytes:
            return True
        with active.open("rb") as stream:
            line_count = sum(1 for _ in stream)
        return line_count >= max_lines
    except OSError:
        return False


def _append_events_locked(
    exp_root: Path,
    events: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any],
    node_id: str,
) -> list[dict[str, Any]]:
    active = index_path(exp_root)
    runs_root(exp_root).mkdir(parents=True, exist_ok=True)
    read_result = read_index_events(exp_root)
    existing_ids = {
        str(event.get("event_id")) for event in read_result["events"] if event.get("event_id")
    }
    existing_created_runs = {
        str(event.get("run_id"))
        for event in read_result["events"]
        if event.get("event_type") == "run_created" and event.get("run_id")
    }
    normalized: list[dict[str, Any]] = []
    for raw in events:
        event = dict(raw)
        event.setdefault("schema_version", 1)
        if not event.get("event_id"):
            event["event_id"] = make_event_id(node_id)
        if not event.get("ts_utc"):
            event["ts_utc"] = _utc_iso()
        if not event.get("event_type"):
            raise UsageError("台账事件缺少 event_type")
        event_id = str(event["event_id"])
        if event_id in existing_ids:
            raise PreconditionError(
                f"event_id 已存在，拒绝重复登记: {event_id}", code="EVENT_ID_DUPLICATE"
            )
        if event.get("event_type") == "run_created" and event.get("run_id") in existing_created_runs:
            raise PreconditionError(
                f"run_id 已登记，拒绝重复创建: {event.get('run_id')}",
                code="RUN_ID_DUPLICATE",
            )
        existing_ids.add(event_id)
        if event.get("event_type") == "run_created" and event.get("run_id"):
            existing_created_runs.add(str(event["run_id"]))
        normalized.append(event)

    if normalized and _should_rotate(active, config):
        _rotate_index_locked(exp_root, config, node_id)

    active.parent.mkdir(parents=True, exist_ok=True)
    with active.open("a", encoding="utf-8", newline="\n") as stream:
        for event in normalized:
            line = canonical_json_text(event)
            if "\n" in line or "\r" in line:
                raise ValidationError("台账事件必须是单行 JSON")
            stream.write(line + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    fsync_directory(active.parent)
    return normalized


def append_index_event(
    exp_root: Path,
    event: Mapping[str, Any],
    *,
    config: Mapping[str, Any] | None = None,
    node_id: str | None = None,
    warn: Callable[[str], None] | None = None,
    timeout: float = DEFAULT_LOCK_TIMEOUT,
) -> dict[str, Any]:
    exp_root = Path(exp_root)
    config = dict(config or load_contract_config(exp_root))
    if node_id is None:
        node_id = str(event.get("node_id") or run_id_mod.resolve_node_id())
    with file_lock(
        index_lock_path(exp_root),
        purpose="index_append",
        node_id=node_id,
        timeout=timeout,
        warn=warn,
    ):
        result = _append_events_locked(exp_root, [event], config, node_id)
    return result[0]


def verify_index(exp_root: Path, *, repair: bool = False) -> dict[str, Any]:
    """校验归档校验和、活动索引与尾部半行；可选恢复活动索引与截断半行。"""
    exp_root = Path(exp_root)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    repaired: list[str] = []
    archives = _archive_files(exp_root)
    for archive in archives:
        sidecar = archive.with_name(archive.name + ".sha256")
        if not sidecar.is_file():
            errors.append({"code": "archive_checksum_missing", "path": f"runs/archive/{archive.name}"})
            continue
        expected = sidecar.read_text(encoding="utf-8-sig").strip().split()[0] if sidecar.read_text(encoding="utf-8-sig").strip() else ""
        actual = sha256_file(archive)
        if expected.lower() != actual:
            errors.append({"code": "archive_checksum_mismatch", "path": f"runs/archive/{archive.name}"})
    active = index_path(exp_root)
    read_result = read_index_events(exp_root)
    for issue in read_result["issues"]:
        entry = {"code": issue["code"], "path": f"runs/{issue['path']}", "line": issue.get("line")}
        if issue["code"] == "partial_tail":
            warnings.append(entry)
        else:
            errors.append(entry)
    if not active.is_file() and archives:
        errors.append({"code": "active_index_missing", "path": "runs/index.jsonl"})
        if repair:
            last_archive = archives[-1]
            last_sha = sha256_file(last_archive)
            sidecar = last_archive.with_name(last_archive.name + ".sha256")
            if sidecar.is_file() and sidecar.read_text(encoding="utf-8-sig").strip().split()[0].lower() == last_sha:
                node_id = run_id_mod.resolve_node_id()
                header = new_event(
                    "index_header",
                    node_id=node_id,
                    previous_archive=f"runs/archive/{last_archive.name}",
                    archive_sha256=last_sha,
                )
                atomic_write_bytes(active, (canonical_json_text(header) + "\n").encode("utf-8"))
                repaired.append("recreated_active_index_with_header")
                errors = [item for item in errors if item.get("code") != "active_index_missing"]
    if active.is_file() and repair:
        raw = active.read_bytes()
        if raw and not raw.endswith(b"\n"):
            last_newline = raw.rfind(b"\n")
            kept = raw[: last_newline + 1] if last_newline >= 0 else b""
            atomic_write_bytes(active, kept)
            repaired.append("truncated_partial_tail")
            warnings.append({"code": "partial_tail_removed", "path": "runs/index.jsonl"})
            errors = [item for item in errors if item.get("code") != "partial_tail"]
    # 轮转中途残留的临时文件只报告；repair 时清理 runs 根下的 .tmp。
    for temp in sorted(runs_root(exp_root).glob("*.tmp")) if runs_root(exp_root).is_dir() else []:
        entry = {"code": "residual_temp_file", "path": f"runs/{temp.name}"}
        if repair:
            try:
                temp.unlink()
                repaired.append(f"removed_temp:{temp.name}")
            except OSError:
                warnings.append(entry)
        else:
            warnings.append(entry)
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "repaired": repaired,
        "archives": len(archives),
        "events": len(read_result["events"]),
    }


def merge_inbox(
    exp_root: Path,
    inbox_path: Path,
    *,
    config: Mapping[str, Any] | None = None,
    node_id: str | None = None,
) -> dict[str, Any]:
    """在锁内合并多机离线 inbox：按 event_id 去重、按 (ts_utc, event_id) 排序追加。"""
    exp_root = Path(exp_root)
    path = Path(inbox_path)
    if not path.is_absolute() and not path.is_file():
        path = exp_root / inbox_path
    if not path.is_file():
        raise PreconditionError("inbox 文件不存在", code="INBOX_MISSING")
    config = dict(config or load_contract_config(exp_root))
    if node_id is None:
        node_id = run_id_mod.resolve_node_id()
    incoming: list[dict[str, Any]] = []
    invalid_lines: list[int] = []
    for line_number, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError:
            invalid_lines.append(line_number)
            continue
        if isinstance(event, dict):
            incoming.append(event)
        else:
            invalid_lines.append(line_number)
    conflicts: list[dict[str, Any]] = []
    duplicates = 0
    to_merge: list[dict[str, Any]] = []
    with file_lock(
        index_lock_path(exp_root), purpose="inbox_merge", node_id=node_id
    ):
        current = read_index_events(exp_root)
        existing_by_id: dict[str, dict[str, Any]] = {
            str(event["event_id"]): event
            for event in current["events"]
            if event.get("event_id")
        }
        existing_created = {
            str(event.get("run_id"))
            for event in current["events"]
            if event.get("event_type") == "run_created" and event.get("run_id")
        }
        for event in incoming:
            event_id = event.get("event_id")
            if not event_id:
                conflicts.append({"code": "missing_event_id", "event": event})
                continue
            existing = existing_by_id.get(str(event_id))
            if existing is not None:
                if canonical_json_sha256(existing) == canonical_json_sha256(event):
                    duplicates += 1
                else:
                    conflicts.append(
                        {"code": "event_conflict", "event_id": str(event_id)}
                    )
                continue
            if event.get("event_type") == "run_created" and event.get("run_id") in existing_created:
                conflicts.append(
                    {"code": "run_id_conflict", "run_id": event.get("run_id"), "event_id": event_id}
                )
                continue
            to_merge.append(event)
            existing_by_id[str(event_id)] = event
            if event.get("event_type") == "run_created" and event.get("run_id"):
                existing_created.add(str(event["run_id"]))
        to_merge.sort(key=lambda item: (str(item.get("ts_utc") or ""), str(item.get("event_id") or "")))
        appended: list[dict[str, Any]] = []
        if to_merge:
            appended = _append_events_locked(exp_root, to_merge, config, node_id)
    now = datetime.now(timezone.utc)
    newest_incoming = max(
        (
            parsed
            for parsed in (_parse_utc(event.get("ts_utc")) for event in incoming)
            if parsed is not None
        ),
        default=None,
    )
    clock_offset = (
        round((now - newest_incoming).total_seconds(), 3) if newest_incoming else None
    )
    report = {
        "schema_version": 1,
        "inbox": str(path.name),
        "merged_at_utc": _utc_iso(now),
        "incoming_count": len(incoming),
        "merged_count": len(appended),
        "duplicate_count": duplicates,
        "conflict_count": len(conflicts),
        "invalid_lines": invalid_lines,
        "conflicts": conflicts[:100],
        "clock_offset_estimate_seconds": clock_offset,
    }
    inbox_dir(exp_root).mkdir(parents=True, exist_ok=True)
    report_path = inbox_dir(exp_root) / f"merge-{run_id_mod.utc_compact(now)}.json"
    atomic_write_json(report_path, report)
    report["report_path"] = report_path.relative_to(exp_root).as_posix()
    return report


# ---------------------------------------------------------------------------
# 运行目录与状态加载
# ---------------------------------------------------------------------------


def run_dir_path(exp_root: Path, run_kind: str, run_id: str) -> Path:
    return Path(exp_root) / "runs" / run_kind / run_id


def output_dir_path(exp_root: Path, run_kind: str, run_id: str) -> Path:
    return Path(exp_root) / "outputs" / run_kind / run_id


def find_run_dir(exp_root: Path, run_id: str) -> tuple[Path, Path, str]:
    exp_root = Path(exp_root)
    run_id_mod.validate_run_id(run_id)
    for kind in RUN_KINDS:
        candidate = run_dir_path(exp_root, kind, run_id)
        if candidate.is_dir():
            return candidate, output_dir_path(exp_root, kind, run_id), kind
    for candidate in (runs_root(exp_root)).glob(f"*/{run_id}"):
        if candidate.is_dir() and candidate.name == run_id:
            kind = candidate.parent.name
            return candidate, output_dir_path(exp_root, kind, run_id), kind
    raise PreconditionError(f"运行不存在: {run_id}", code="RUN_NOT_FOUND")


def run_dir_size_bytes(run_dir: Path) -> int:
    """轻量运行目录大小（应 <= 200KB，不含 outputs/ 重产物）。"""
    total = 0
    directory = Path(run_dir)
    if not directory.is_dir():
        return 0
    for path in directory.rglob("*"):
        if path.is_file():
            try:
                total += path.stat().st_size
            except OSError:
                continue
    return total


def find_void_marker(run_dir: Path) -> dict[str, Any] | None:
    candidates = sorted(Path(run_dir).glob("RUN.voided-*.json"))
    if not candidates:
        return None
    marker = candidates[-1]
    try:
        content = json.loads(marker.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        content = {}
    return {"path": marker, "name": marker.name, "content": content}


def load_run_bundle(exp_root: Path, run_id: str) -> dict[str, Any]:
    from .prereg import load_frozen_bundle

    exp_root = Path(exp_root)
    run_dir, output_dir, kind = find_run_dir(exp_root, run_id)
    record_path = run_dir / "run_record.json"
    if not record_path.is_file():
        raise PreconditionError("运行记录 run_record.json 不存在", code="RUN_RECORD_MISSING")
    try:
        run_record = json.loads(record_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreconditionError("run_record.json 无法解析", code="RUN_RECORD_INVALID") from exc
    frozen_rel = run_record.get("frozen_path") or run_record.get("prereg_frozen_path")
    if not isinstance(frozen_rel, str) or not frozen_rel:
        raise PreconditionError("run_record.json 缺少冻结记录路径", code="RUN_RECORD_INVALID")
    bundle = load_frozen_bundle(exp_root, Path(frozen_rel))
    if run_record.get("prereg_sha256") and (
        str(run_record["prereg_sha256"]).lower() != bundle["prereg_sha256"].lower()
    ):
        raise PreconditionError(
            "run_record 记录的 prereg_sha256 与冻结预注册当前哈希不一致",
            code="PREREG_HASH_MISMATCH",
        )
    return {
        "run_record": run_record,
        "run_dir": run_dir,
        "output_dir": output_dir,
        "run_kind": kind,
        **bundle,
    }


def load_run_state(exp_root: Path, run_id: str) -> dict[str, Any]:
    exp_root = Path(exp_root)
    index_data = read_index_events(exp_root)
    projection = project_runs(index_data["events"]).get(run_id)
    try:
        bundle = load_run_bundle(exp_root, run_id)
    except PreconditionError:
        raise
    run_record = bundle["run_record"]
    if projection is None:
        # 允许台账事件缺失时由 run_record 兜底，但标记 ledger_missing。
        projection = {
            "run_id": run_id,
            "run_kind": run_record.get("run_kind"),
            "exp_slug": run_record.get("exp_slug"),
            "status": run_record.get("status", "created"),
            "node_id": run_record.get("node_id"),
            "prereg_version": run_record.get("prereg_version"),
            "prereg_sha256": run_record.get("prereg_sha256"),
            "git_commit": run_record.get("git_commit"),
            "git_dirty": run_record.get("git_dirty"),
            "git_untracked_count": run_record.get("git_untracked_count"),
            "env_profile_sha256": run_record.get("env_profile_sha256"),
            "sync_status": run_record.get("sync_status", "not_synced"),
            "ledger_missing": True,
        }
    void_marker = find_void_marker(bundle["run_dir"])
    if void_marker:
        projection = dict(projection)
        projection["void_marker"] = void_marker["name"]
        projection["voided_reason"] = (void_marker.get("content") or {}).get("reason")
        projection["status"] = "voided"
    return {
        **bundle,
        "projection": projection,
        "void_marker": void_marker,
        "index_issues": index_data["issues"],
        "events": index_data["events"],
    }


def compute_spec_sha256(prereg: Mapping[str, Any]) -> str:
    spec = {
        "prereg_sha256": canonical_json_sha256(dict(prereg)),
        "params": prereg.get("params"),
        "metrics": prereg.get("metrics"),
        "row_identity": prereg.get("row_identity"),
        "expected_artifacts": prereg.get("expected_artifacts"),
        "gates": prereg.get("gates"),
        "stop_loss": prereg.get("stop_loss"),
    }
    return canonical_json_sha256(spec)


def resume_key_for(run_id: str, stage: str, segment_key: str, spec_sha256: str) -> str:
    return canonical_json_sha256(
        {
            "run_id": run_id,
            "stage": stage,
            "segment_key": segment_key,
            "spec_sha256": spec_sha256,
        }
    )


# ---------------------------------------------------------------------------
# 创建运行
# ---------------------------------------------------------------------------


def _parse_param_overrides(overrides: Mapping[str, Any] | Sequence[str] | None) -> dict[str, Any]:
    if overrides is None:
        return {}
    if isinstance(overrides, Mapping):
        return dict(overrides)
    if isinstance(overrides, str):
        overrides = [overrides]
    parsed: dict[str, Any] = {}
    for item in overrides:
        if isinstance(item, Mapping):
            parsed.update(item)
            continue
        text = str(item)
        if "=" not in text:
            raise UsageError(f"参数覆盖必须为 KEY=VALUE: {text}")
        key, _, raw_value = text.partition("=")
        key = key.strip()
        if not key:
            raise UsageError("参数覆盖缺少键名")
        raw_value = raw_value.strip()
        try:
            parsed[key] = json.loads(raw_value)
        except json.JSONDecodeError:
            parsed[key] = raw_value
    return parsed


def create_run(
    exp_root: Path,
    frozen_path: Path,
    *,
    kind: str = "official",
    node_id: str | None = None,
    project: str | None = None,
    tags: Sequence[str] | None = None,
    seed: int | None = None,
    parent_run_id: str | None = None,
    params_override: Mapping[str, Any] | Sequence[str] | None = None,
    schema_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """校验冻结/签名/准入/干净树后，排他创建运行目录并写入台账。"""
    from .env_profile import collect_env_profile, env_profile_sha256, write_env_profile
    from .prereg import PRECHECK_REPORT_FILENAME, load_frozen_bundle, validate_admission, validate_prereg_data
    from .guards import apply_param_overrides, verify_dataset_checksums

    exp_root = Path(exp_root)
    if kind not in RUN_KINDS:
        raise UsageError(f"run_kind 必须为 {', '.join(RUN_KINDS)}")
    config = load_contract_config(exp_root)
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    bundle = load_frozen_bundle(exp_root, Path(frozen_path))
    frozen = bundle["frozen"]
    prereg = bundle["prereg"]
    version_dir = bundle["version_dir"]
    slug_dir = bundle["exp_slug_dir"]
    issues = validate_prereg_data(prereg, exp_slug_dir=slug_dir, version_dir=version_dir)
    if issues:
        raise PreconditionError(
            "预注册内容校验失败，拒绝创建运行: " + "; ".join(issues[:5]),
            code="PREREG_INVALID",
        )
    admission_issues = validate_admission(prereg.get("admission"))
    if admission_issues:
        raise PreconditionError(
            "预求解准入未通过，拒绝创建运行: " + "; ".join(admission_issues[:5]),
            code="ADMISSION_FAILED",
        )
    report_path = bundle["prereg_path"].parent / PRECHECK_REPORT_FILENAME
    if not report_path.is_file():
        raise PreconditionError("缺少 precheck 报告，请先执行 precheck", code="PRECHECK_REQUIRED")
    try:
        report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreconditionError("precheck 报告无法解析", code="PRECHECK_REQUIRED") from exc
    if report.get("passed") is not True:
        raise PreconditionError("precheck 未通过，拒绝创建运行", code="PRECHECK_NOT_PASSED")
    if str(report.get("precheck_input_sha256") or "").lower() != bundle["prereg_sha256"].lower():
        raise PreconditionError(
            "prereg.json 与 precheck_input_sha256 不一致，请重新执行 precheck",
            code="PRECHECK_HASH_MISMATCH",
        )
    datasets = prereg.get("datasets") if isinstance(prereg.get("datasets"), list) else []
    dataset_results = verify_dataset_checksums(exp_root, datasets)
    failed_datasets = [item for item in dataset_results if not item.get("ok")]
    if failed_datasets:
        raise PreconditionError("原始数据 MD5/SHA-256 守卫失败，拒绝创建运行", code="DATASET_CHECKSUM_FAILED")

    git_state = collect_git_state(exp_root)
    if kind == "official":
        git_root = Path(git_state["git_root"])
        try:
            report_rel_git = report_path.resolve().relative_to(git_root.resolve()).as_posix()
        except ValueError:
            report_rel_git = None
        untracked_files = list(git_state.get("untracked_files") or [])
        effective_untracked = [item for item in untracked_files if item != report_rel_git]
        effective_untracked_count = (
            git_state.get("git_untracked_count", 0)
            if not untracked_files
            else len(effective_untracked)
        )
        if git_state.get("git_dirty") or effective_untracked_count > 0:
            raise PreconditionError(
                "正式运行要求干净工作树（git_dirty=false 且 git_untracked_count=0）",
                code="GIT_TREE_DIRTY",
            )
        if frozen.get("tag_signature_verified") is not True or not frozen.get("anchor_tag"):
            raise PreconditionError(
                "正式运行要求有效的官方签名 Tag 冻结记录", code="SIGNATURE_REQUIRED"
            )
        verify_signed_tag(
            git_root,
            str(frozen["anchor_tag"]),
            expected_commit=str(frozen.get("git_commit") or frozen.get("anchor_commit") or ""),
        )
        git_state["git_untracked_count"] = 0
        git_state["untracked_files"] = []
    if parent_run_id:
        run_id_mod.validate_run_id(parent_run_id)

    override_map = _parse_param_overrides(params_override)
    effective_params = apply_param_overrides(prereg.get("params") or {}, override_map)
    frozen_param_keys = set((prereg.get("params") or {}).keys())
    recorded_overrides = {
        key: value for key, value in override_map.items() if key not in frozen_param_keys
    }

    resolved_node = run_id_mod.resolve_node_id(node_id)
    exp_slug = str(prereg.get("exp_slug"))
    run_id_mod.validate_exp_slug(exp_slug)

    schema_file = Path(schema_path) if schema_path else exp_root / "env.schema.yaml"
    if schema_file.is_file():
        profile = collect_env_profile(
            exp_root,
            resolved_node,
            schema_path=schema_file,
            now=moment,
        )
    else:
        from .env_profile import DEFAULT_ENV_SCHEMA

        profile = collect_env_profile(
            exp_root,
            resolved_node,
            schema=DEFAULT_ENV_SCHEMA,
            now=moment,
        )
    profile_payload = dict(profile)
    profile_sha = env_profile_sha256(profile_payload)
    profile_path, profile_sha = write_env_profile(exp_root, profile_payload)
    profile_rel = profile_path.relative_to(exp_root).as_posix()

    kind_root = runs_root(exp_root) / kind
    run_id, run_directory = run_id_mod.reserve_run_dir(
        kind_root,
        node_id=resolved_node,
        exp_slug=exp_slug,
        moment=moment,
        generated_slug=False,
    )
    output_directory = output_dir_path(exp_root, kind, run_id)
    output_directory.mkdir(parents=True, exist_ok=True)
    (run_directory / "checkpoints").mkdir(parents=True, exist_ok=True)
    (run_directory / "events.jsonl").touch(exist_ok=True)
    from .swanlab_gate import prepare_offline_dir

    prepare_offline_dir(output_directory)

    spec_sha = compute_spec_sha256(prereg)
    run_rel = run_directory.relative_to(exp_root).as_posix()
    output_rel = output_directory.relative_to(exp_root).as_posix()
    frozen_rel = bundle["frozen_path"].relative_to(exp_root).as_posix()
    prereg_rel = bundle["prereg_path"].relative_to(exp_root).as_posix()
    run_record: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "parent_run_id": parent_run_id,
        "created_at_utc": _utc_iso(moment),
        "node_id": resolved_node,
        "exp_slug": exp_slug,
        "project": project if project is not None else config.get("project"),
        "run_kind": kind,
        "tags": list(tags or []),
        "seed": seed,
        "prereg_version": prereg.get("prereg_version") or version_dir,
        "prereg_path": prereg_rel,
        "frozen_path": frozen_rel,
        "prereg_sha256": bundle["prereg_sha256"],
        "precheck_input_sha256": bundle["prereg_sha256"],
        "spec_sha256": spec_sha,
        "git_commit": git_state.get("git_commit"),
        "git_dirty": git_state.get("git_dirty"),
        "git_untracked_count": git_state.get("git_untracked_count"),
        "env_profile_sha256": profile_sha,
        "env_profile_path": profile_rel,
        "run_dir": run_rel,
        "output_dir": output_rel,
        "status": "created",
        "sync_status": "not_synced",
        "admission_result": "pass",
        "param_overrides": recorded_overrides,
        "effective_params_sha256": canonical_json_sha256(effective_params),
        "expected_artifacts": prereg.get("expected_artifacts") or [],
        "row_identity": prereg.get("row_identity") or {},
        "anchor_tag": frozen.get("anchor_tag"),
        "anchor_commit": frozen.get("anchor_commit"),
        "tag_signature_verified": frozen.get("tag_signature_verified", False),
    }
    atomic_write_json(run_directory / "run_record.json", run_record)

    common_fields = {
        "run_id": run_id,
        "parent_run_id": parent_run_id,
        "exp_slug": exp_slug,
        "project": run_record["project"],
        "run_kind": kind,
        "prereg_version": run_record["prereg_version"],
        "prereg_sha256": run_record["prereg_sha256"],
        "git_commit": run_record["git_commit"],
        "git_dirty": run_record["git_dirty"],
        "git_untracked_count": run_record["git_untracked_count"],
        "env_profile_sha256": profile_sha,
        "seed": seed,
        "tags": list(tags or []),
        "expected_artifacts": prereg.get("expected_artifacts") or [],
        "row_counts": {
            "expected": sum(
                int(item.get("rows") or 0)
                for item in (prereg.get("expected_artifacts") or [])
                if isinstance(item, Mapping)
            ),
            "actual": 0,
        },
        "sync_status": "not_synced",
        "run_dir": run_rel,
        "output_dir": output_rel,
    }
    created_event = new_event(
        "run_created", node_id=resolved_node, moment=moment, status="created", **common_fields
    )
    started_event = new_event(
        "run_started", node_id=resolved_node, moment=moment, status="running", **common_fields
    )
    with file_lock(index_lock_path(exp_root), purpose="run_create", node_id=resolved_node):
        _append_events_locked(exp_root, [created_event, started_event], config, resolved_node)

    hook_errors = emit_hook(
        "on_enter",
        {
            "run_id": run_id,
            "run_kind": kind,
            "node_id": resolved_node,
            "run_dir": run_rel,
            "output_dir": output_rel,
            "prereg_sha256": bundle["prereg_sha256"],
            "env_profile_sha256": profile_sha,
        },
    )
    return {
        "run_id": run_id,
        "run_kind": kind,
        "run_dir": run_rel,
        "output_dir": output_rel,
        "run_record": run_record,
        "env_profile_sha256": profile_sha,
        "events": [created_event, started_event],
        "hook_errors": hook_errors,
    }


# ---------------------------------------------------------------------------
# 逐行落盘、检查点与续跑
# ---------------------------------------------------------------------------


def default_resume_rows_path(exp_root: Path, run_id: str) -> Path:
    _, output_dir, _ = find_run_dir(exp_root, run_id)
    return output_dir / RESUME_ROWS_FILENAME


def append_rows(
    rows_path: Path,
    rows: Iterable[Mapping[str, Any] | Any],
    *,
    fsync_every: int = 1,
) -> dict[str, Any]:
    """按行追加 JSONL，每行换行结束并 flush，按批次 fsync。"""
    path = Path(rows_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.stat().st_size > 0:
        with path.open("rb") as stream:
            stream.seek(-1, os.SEEK_END)
            if stream.read(1) != b"\n":
                raise PreconditionError(
                    "数据文件尾部存在不完整半行，请先恢复或截断到检查点",
                    code="PARTIAL_TAIL_ROW",
                )
    appended = 0
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        for index, row in enumerate(rows, 1):
            line = canonical_json_text(row) if isinstance(row, Mapping) else canonical_json_text(row)
            stream.write(line + "\n")
            stream.flush()
            appended += 1
            if fsync_every > 0 and index % fsync_every == 0:
                os.fsync(stream.fileno())
        os.fsync(stream.fileno())
    return {
        "path": str(path),
        "rows_appended": appended,
        "line_count": count_complete_lines(path),
        "byte_offset": path.stat().st_size,
    }


def count_complete_lines(path: Path) -> int:
    path = Path(path)
    if not path.is_file():
        return 0
    raw = path.read_bytes()
    return raw.count(b"\n")


def _safe_segment_filename(segment_key: str) -> str:
    base = CHECKPOINT_SAFE_RE.sub("_", segment_key).strip("._") or "segment"
    digest = sha256_bytes(segment_key.encode("utf-8"))[:8]
    return f"{base[:80]}-{digest}"


def checkpoint_path(run_dir: Path, stage: str, segment_key: str) -> Path:
    return Path(run_dir) / "checkpoints" / stage / f"{_safe_segment_filename(segment_key)}.json"


def _scan_rows_prefix(
    rows_path: Path,
    *,
    identity_column: str,
    require_unique: bool,
) -> dict[str, Any]:
    raw = rows_path.read_bytes() if rows_path.is_file() else b""
    last_newline = raw.rfind(b"\n")
    complete_bytes = raw[: last_newline + 1] if last_newline >= 0 else b""
    has_partial_tail = bool(raw) and not raw.endswith(b"\n")
    lines = complete_bytes.decode("utf-8", errors="strict").splitlines() if complete_bytes else []
    seen: dict[str, int] = {}
    last_identity: Any = None
    violations: list[dict[str, Any]] = []
    for index, line in enumerate(lines, 1):
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            violations.append({"code": "invalid_json", "row": index})
            continue
        if not isinstance(row, Mapping):
            violations.append({"code": "invalid_row", "row": index})
            continue
        value = row.get(identity_column)
        if value is None or (isinstance(value, str) and not value.strip()):
            violations.append({"code": "empty_identity", "row": index})
        else:
            key = value if isinstance(value, str) else canonical_json_text(value)
            if require_unique and key in seen:
                violations.append(
                    {"code": "duplicate_identity", "row": index, "first_row": seen[key]}
                )
            else:
                seen[key] = index
            last_identity = value
    return {
        "line_count": len(lines),
        "byte_offset": len(complete_bytes),
        "last_row_identity": last_identity,
        "has_partial_tail": has_partial_tail,
        "violations": violations,
    }


def record_checkpoint(
    exp_root: Path,
    run_id: str,
    *,
    stage: str,
    segment_key: str,
    rows_file: str | Path | None = None,
    identity_column: str | None = None,
    fsync: bool = True,
) -> dict[str, Any]:
    """按复合键 ``(run_id, stage, segment_key, spec_sha256)`` 记录检查点。"""
    exp_root = Path(exp_root)
    state = load_run_state(exp_root, run_id)
    run_record = state["run_record"]
    prereg = state["prereg"]
    output_dir = state["output_dir"]
    row_identity = prereg.get("row_identity") or run_record.get("row_identity") or {}
    if not isinstance(row_identity, Mapping):
        row_identity = {}
    column = identity_column or str(row_identity.get("column") or "")
    if not column:
        raise ValidationError("缺少 row_identity.column，无法记录检查点")
    if rows_file is None:
        target_rows = default_resume_rows_path(exp_root, run_id)
    else:
        candidate = Path(rows_file)
        if candidate.is_absolute():
            target_rows = candidate
        elif (output_dir / candidate).exists():
            target_rows = output_dir / candidate
        elif (exp_root / candidate).exists():
            target_rows = exp_root / candidate
        else:
            target_rows = output_dir / candidate
    if not target_rows.is_file():
        raise ValidationError("待记录检查点的数据文件不存在")
    scan = _scan_rows_prefix(
        target_rows,
        identity_column=column,
        require_unique=row_identity.get("unique", True) is not False,
    )
    if scan["violations"]:
        raise ValidationError(
            f"数据行身份列校验失败（{len(scan['violations'])} 项），拒绝记录检查点"
        )
    if scan["has_partial_tail"]:
        raise ValidationError("数据文件尾部存在不完整半行，拒绝记录检查点")
    try:
        rows_display = target_rows.resolve().relative_to(exp_root.resolve()).as_posix()
    except ValueError:
        rows_display = target_rows.name
    spec_sha = run_record.get("spec_sha256") or compute_spec_sha256(prereg)
    resume_key = resume_key_for(run_id, stage, segment_key, spec_sha)
    checkpoint = {
        "schema_version": 1,
        "run_id": run_id,
        "stage": stage,
        "segment_key": segment_key,
        "resume_key": resume_key,
        "last_row_identity": scan["last_row_identity"],
        "line_count": scan["line_count"],
        "byte_offset": scan["byte_offset"],
        "rows_file": rows_display,
        "identity_column": column,
        "prereg_sha256": state["prereg_sha256"],
        "spec_sha256": spec_sha,
        "env_profile_sha256": run_record.get("env_profile_sha256"),
        "git_commit": run_record.get("git_commit"),
        "updated_at_utc": _utc_iso(),
    }
    target = checkpoint_path(state["run_dir"], stage, segment_key)
    atomic_write_json(target, checkpoint)
    event = new_event(
        "run_checkpoint",
        node_id=str(run_record.get("node_id") or "local"),
    )
    event.update(
        {
            "run_id": run_id,
            "exp_slug": run_record.get("exp_slug"),
            "run_kind": run_record.get("run_kind"),
            "status": "running",
            "stage": stage,
            "segment_key": segment_key,
            "resume_key": resume_key,
            "line_count": scan["line_count"],
            "byte_offset": scan["byte_offset"],
            "row_counts": {"expected": None, "actual": scan["line_count"]},
        }
    )
    append_index_event(exp_root, event, config=load_contract_config(exp_root))
    hook_errors = emit_hook(
        "on_stage",
        {
            "run_id": run_id,
            "stage": stage,
            "segment_key": segment_key,
            "resume_key": resume_key,
            "line_count": scan["line_count"],
            "byte_offset": scan["byte_offset"],
        },
    )
    return {
        "checkpoint_path": target.relative_to(exp_root).as_posix(),
        "checkpoint": checkpoint,
        "hook_errors": hook_errors,
    }


def resolve_resume_rows_file(exp_root: Path, output_dir: Path, checkpoint: Mapping[str, Any]) -> Path:
    raw = checkpoint.get("rows_file")
    if isinstance(raw, str) and raw:
        candidate = Path(raw)
        if candidate.is_absolute():
            return candidate
        in_exp = Path(exp_root) / candidate
        if in_exp.exists() or candidate.parts[0] in {"outputs", "runs"}:
            return in_exp
        return output_dir / candidate
    return output_dir / RESUME_ROWS_FILENAME


def prepare_resume(
    exp_root: Path,
    run_id: str,
    *,
    stage: str | None = None,
    segment_key: str | None = None,
    recover: bool = False,
) -> dict[str, Any]:
    """校验冻结/环境/提交与复合键后，从最后一个完整检查点继续或截断恢复。"""
    exp_root = Path(exp_root)
    state = load_run_state(exp_root, run_id)
    run_record = state["run_record"]
    prereg = state["prereg"]
    if state.get("void_marker"):
        raise PreconditionError("运行已作废，拒绝续跑", code="RUN_VOIDED")
    # 预注册哈希已由 load_run_bundle 复核；再校验环境画像哈希与代码提交一致。
    profile_rel = run_record.get("env_profile_path")
    if isinstance(profile_rel, str) and profile_rel:
        from .env_profile import env_profile_sha256

        profile_path = exp_root / profile_rel
        if not profile_path.is_file():
            raise PreconditionError("环境画像文件缺失，拒绝续跑", code="RESUME_ENV_MISSING")
        try:
            profile_data = json.loads(profile_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PreconditionError("环境画像无法解析", code="RESUME_ENV_INVALID") from exc
        if env_profile_sha256(profile_data) != run_record.get("env_profile_sha256"):
            raise PreconditionError(
                "环境画像哈希与运行记录不一致，拒绝续跑", code="RESUME_ENV_MISMATCH"
            )
    try:
        git_state = collect_git_state(exp_root)
    except PreconditionError:
        git_state = {}
    if git_state.get("git_commit") and run_record.get("git_commit"):
        if git_state["git_commit"] != run_record["git_commit"]:
            raise PreconditionError(
                "当前代码提交与运行记录不一致，拒绝续跑；请新建运行",
                code="RESUME_GIT_MISMATCH",
            )
    checkpoints_dir = state["run_dir"] / "checkpoints"
    checkpoint_files: list[Path] = []
    if checkpoints_dir.is_dir():
        checkpoint_files = sorted(checkpoints_dir.glob("*/*.json"))
    selected: dict[str, Any] | None = None
    selected_path: Path | None = None
    if stage is not None and segment_key is not None:
        candidate = checkpoint_path(state["run_dir"], stage, segment_key)
        if not candidate.is_file():
            raise PreconditionError("指定阶段与分段的检查点不存在", code="CHECKPOINT_MISSING")
        selected_path = candidate
        selected = json.loads(candidate.read_text(encoding="utf-8-sig"))
    else:
        best_mtime = -1.0
        for path in checkpoint_files:
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            if stage is not None and data.get("stage") != stage:
                continue
            if segment_key is not None and data.get("segment_key") != segment_key:
                continue
            mtime = path.stat().st_mtime
            if mtime >= best_mtime:
                best_mtime = mtime
                selected = data
                selected_path = path
        if selected is None or selected_path is None:
            raise PreconditionError("不存在可用检查点", code="CHECKPOINT_MISSING")

    spec_sha = run_record.get("spec_sha256") or compute_spec_sha256(prereg)
    ckpt_stage = str(selected.get("stage") or "")
    ckpt_segment = str(selected.get("segment_key") or "")
    expected_key = resume_key_for(run_id, ckpt_stage, ckpt_segment, spec_sha)
    checks = [
        ("prereg_sha256", selected.get("prereg_sha256"), state["prereg_sha256"]),
        ("spec_sha256", selected.get("spec_sha256"), spec_sha),
        ("env_profile_sha256", selected.get("env_profile_sha256"), run_record.get("env_profile_sha256")),
        ("git_commit", selected.get("git_commit"), run_record.get("git_commit")),
        ("resume_key", selected.get("resume_key"), expected_key),
    ]
    for name, checkpoint_value, expected_value in checks:
        if checkpoint_value != expected_value:
            raise PreconditionError(
                f"续跑复合键校验失败: {name} 不一致", code="RESUME_STATE_MISMATCH"
            )
    rows_path = resolve_resume_rows_file(exp_root, state["output_dir"], selected)
    identity_column = str(
        selected.get("identity_column")
        or (prereg.get("row_identity") or {}).get("column")
        or ""
    )
    if not identity_column:
        raise PreconditionError("检查点缺少身份列声明，拒绝续跑", code="RESUME_STATE_MISMATCH")
    byte_offset = int(selected.get("byte_offset") or 0)
    line_count = int(selected.get("line_count") or 0)
    recovered = False
    recovery_events: list[str] = []
    if rows_path.is_file():
        raw = rows_path.read_bytes()
        if len(raw) > byte_offset:
            if not recover:
                raise PreconditionError(
                    "数据文件超出最后一个已确认检查点偏移，正常模式拒绝续跑（可使用 --recover）",
                    code="RESUME_TAIL_UNCONFIRMED",
                )
            with rows_path.open("r+b") as stream:
                stream.truncate(byte_offset)
                stream.flush()
                os.fsync(stream.fileno())
            recovered = True
            recovery_events.append("truncated_to_checkpoint_offset")
        prefix = rows_path.read_bytes()[:byte_offset]
        prefix_lines = prefix.count(b"\n")
        if prefix_lines != line_count:
            if recover:
                # 前缀本身与检查点不匹配时不允许盲目截断。
                raise PreconditionError(
                    "数据文件前缀行数与检查点不一致，拒绝恢复", code="RESUME_PREFIX_MISMATCH"
                )
            raise PreconditionError(
                "数据文件前缀行数与检查点不一致，拒绝续跑", code="RESUME_PREFIX_MISMATCH"
            )
        scan = _scan_rows_prefix(
            rows_path,
            identity_column=identity_column,
            require_unique=True,
        )
        relevant = [v for v in scan["violations"] if v.get("row", 0) <= line_count]
        if relevant:
            raise PreconditionError(
                "数据文件前缀身份列校验失败，拒绝续跑", code="RESUME_IDENTITY_INVALID"
            )
        if line_count > 0 and scan["last_row_identity"] != selected.get("last_row_identity"):
            raise PreconditionError(
                "数据文件最后一行身份与检查点不一致，拒绝续跑", code="RESUME_IDENTITY_MISMATCH"
            )
    elif line_count > 0:
        raise PreconditionError("检查点对应的数据文件不存在，拒绝续跑", code="RESUME_ROWS_MISSING")
    if recovered:
        event = new_event(
            "run_checkpoint",
            node_id=str(run_record.get("node_id") or "local"),
        )
        event.update(
            {
                "run_id": run_id,
                "node_id": run_record.get("node_id"),
                "exp_slug": run_record.get("exp_slug"),
                "run_kind": run_record.get("run_kind"),
                "status": "running",
                "stage": ckpt_stage,
                "segment_key": ckpt_segment,
                "resume_key": expected_key,
                "recovered": True,
                "recovery_events": recovery_events,
                "line_count": line_count,
                "byte_offset": byte_offset,
            }
        )
        append_index_event(exp_root, event, config=load_contract_config(exp_root))
    hook_errors = emit_hook(
        "on_stage",
        {
            "run_id": run_id,
            "stage": ckpt_stage,
            "segment_key": ckpt_segment,
            "resume_key": expected_key,
            "line_count": line_count,
            "byte_offset": byte_offset,
            "recovered": recovered,
        },
    )
    return {
        "ok": True,
        "run_id": run_id,
        "checkpoint": selected,
        "checkpoint_path": selected_path.relative_to(exp_root).as_posix(),
        "resume_key": expected_key,
        "rows_file": str(rows_path),
        "byte_offset": byte_offset,
        "line_count": line_count,
        "next_line": line_count,
        "recovered": recovered,
        "recovery_events": recovery_events,
        "hook_errors": hook_errors,
    }


# ---------------------------------------------------------------------------
# 阶段门禁与止损
# ---------------------------------------------------------------------------


GATE_TOKEN_RE = re.compile(
    r"\s*(?:"
    r"(?P<op>>=|<=|==|!=|>|<)"
    r"|(?P<number>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"|(?P<string>'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\")"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_.]*)"
    r"|(?P<punct>[(),])"
    r")"
)


def _tokenize_gate(expression: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    position = 0
    text = expression.strip()
    while position < len(text):
        match = GATE_TOKEN_RE.match(text, position)
        if not match:
            raise ValidationError(f"门禁表达式包含非法字符: {text[position:position + 10]!r}")
        position = match.end()
        kind = match.lastgroup or ""
        value = match.group(kind)
        if kind == "ident" and value.lower() in {"and", "or", "not"}:
            tokens.append(("op", value.lower()))
        else:
            tokens.append((kind, value))
    tokens.append(("eof", ""))
    return tokens


def resolve_gate_reference(reference: str, context: Mapping[str, Any]) -> Any:
    ref = reference.strip()
    if ref in {"true", "True"}:
        return True
    if ref in {"false", "False"}:
        return False
    if ref in {"null", "None"}:
        return None
    parts = ref.split(".")
    roots: list[Any] = [context, context.get("metrics"), context.get("guards"), context.get("params"), context.get("gate_results")]
    for root in roots:
        if root is None:
            continue
        current: Any = root
        found = True
        for part in parts:
            if isinstance(current, Mapping) and part in current:
                current = current[part]
            else:
                found = False
                break
        if found:
            return current
    # 兼容 metrics 下的扁平键。
    metrics = context.get("metrics")
    if isinstance(metrics, Mapping) and ref in metrics:
        return metrics[ref]
    raise ValidationError(f"门禁表达式引用了未知字段: {ref}")


def _compare_gate(left: Any, operator: str, right: Any) -> bool:
    if operator in {"==", "!="}:
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            same = float(left) == float(right)
        else:
            same = left == right
        return same if operator == "==" else not same
    for value in (left, right):
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValidationError("门禁顺序比较仅支持数值")
    if operator == ">":
        return left > right
    if operator == ">=":
        return left >= right
    if operator == "<":
        return left < right
    if operator == "<=":
        return left <= right
    raise ValidationError(f"不支持的门禁比较运算符: {operator}")


def _evaluate_expression_tokens(tokens: list[tuple[str, str]], context: Mapping[str, Any]) -> Any:
    index = 0

    def peek() -> tuple[str, str]:
        return tokens[index]

    def take() -> tuple[str, str]:
        nonlocal index
        token = tokens[index]
        index += 1
        return token

    def parse_or() -> Any:
        left = parse_and()
        while peek() == ("op", "or"):
            take()
            right = parse_and()
            left = bool(left) or bool(right)
        return left

    def parse_and() -> Any:
        left = parse_not()
        while peek() == ("op", "and"):
            take()
            right = parse_not()
            left = bool(left) and bool(right)
        return left

    def parse_not() -> Any:
        if peek() == ("op", "not"):
            take()
            return not bool(parse_not())
        return parse_comparison()

    def parse_comparison() -> Any:
        left = parse_primary()
        if peek()[0] == "op" and peek()[1] in {">", ">=", "<", "<=", "==", "!="}:
            operator = take()[1]
            right = parse_primary()
            return _compare_gate(left, operator, right)
        return left

    def parse_primary() -> Any:
        kind, value = take()
        if kind == "number":
            return float(value) if ("." in value or "e" in value.lower()) else int(value)
        if kind == "string":
            return bytes(value[1:-1], "utf-8").decode("unicode_escape")
        if kind == "ident":
            lowered = value.lower()
            if lowered in {"all", "any"} and peek()[0] == "punct" and peek()[1] == "(":
                take()
                values: list[Any] = []
                if not (peek()[0] == "punct" and peek()[1] == ")"):
                    while True:
                        values.append(parse_or())
                        if peek() == ("punct", ","):
                            take()
                            continue
                        break
                if take() != ("punct", ")"):
                    raise ValidationError("门禁函数调用缺少右括号")
                return all(bool(item) for item in values) if lowered == "all" else any(bool(item) for item in values)
            return resolve_gate_reference(value, context)
        if kind == "punct" and value == "(":
            inner = parse_or()
            if take() != ("punct", ")"):
                raise ValidationError("门禁表达式缺少右括号")
            return inner
        raise ValidationError("门禁表达式语法错误")

    result = parse_or()
    if peek()[0] != "eof":
        raise ValidationError("门禁表达式存在多余内容")
    return result


def evaluate_gate_condition(condition: Any, context: Mapping[str, Any]) -> bool:
    """受限门禁求值：支持 JSON 结构式与受限字符串表达式，不执行任意代码。"""
    if isinstance(condition, bool):
        return condition
    if isinstance(condition, str):
        return bool(_evaluate_expression_tokens(_tokenize_gate(condition), context))
    if isinstance(condition, Mapping):
        if "all" in condition:
            items = condition["all"]
            if not isinstance(items, list):
                raise ValidationError("all 必须为数组")
            return all(evaluate_gate_condition(item, context) for item in items)
        if "any" in condition:
            items = condition["any"]
            if not isinstance(items, list):
                raise ValidationError("any 必须为数组")
            return any(evaluate_gate_condition(item, context) for item in items)
        if "not" in condition:
            return not evaluate_gate_condition(condition["not"], context)
        if "ref" in condition:
            return bool(resolve_gate_reference(str(condition["ref"]), context))
        operator = condition.get("op") or condition.get("operator")
        if isinstance(operator, str):
            left_spec = condition.get("left")
            right_spec = condition.get("right")
            left = (
                evaluate_gate_condition(left_spec, context)
                if isinstance(left_spec, Mapping) and ("all" in left_spec or "any" in left_spec)
                else resolve_gate_reference(str(left_spec), context)
                if isinstance(left_spec, str)
                else left_spec
            )
            right = (
                resolve_gate_reference(str(right_spec), context)
                if isinstance(right_spec, str)
                else right_spec
            )
            return _compare_gate(left, operator, right)
        if "value" in condition:
            return bool(condition["value"])
    raise ValidationError("无法识别的门禁条件结构")


def evaluate_stop_loss(
    stop_loss: Mapping[str, Any] | None,
    *,
    elapsed_seconds: float = 0.0,
    attempts: int = 0,
    failed_gate_count: int = 0,
) -> list[str]:
    reasons: list[str] = []
    if not isinstance(stop_loss, Mapping):
        return reasons
    max_hours = stop_loss.get("max_hours")
    max_seconds = stop_loss.get("max_seconds")
    if isinstance(max_hours, (int, float)) and elapsed_seconds > float(max_hours) * 3600:
        reasons.append(f"超过时间上限 {max_hours} 小时")
    if isinstance(max_seconds, (int, float)) and elapsed_seconds > float(max_seconds):
        reasons.append(f"超过时间上限 {max_seconds} 秒")
    max_attempts = stop_loss.get("max_attempts")
    if isinstance(max_attempts, int) and attempts >= max_attempts:
        reasons.append(f"达到尝试次数上限 {max_attempts}")
    max_failed = stop_loss.get("max_failed_gates")
    if isinstance(max_failed, int) and failed_gate_count >= max_failed:
        reasons.append(f"达到失败门禁上限 {max_failed}")
    return reasons


def evaluate_and_apply_gates(
    exp_root: Path,
    run_id: str,
    *,
    stage: str | None = None,
    metrics: Mapping[str, Any] | None = None,
    guard_context: Mapping[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """机械求值阶段门禁并处理 on_fail/止损；写入 Gate 结果与台账事件。"""
    exp_root = Path(exp_root)
    state = load_run_state(exp_root, run_id)
    prereg = state["prereg"]
    run_record = state["run_record"]
    if state.get("void_marker"):
        raise PreconditionError("运行已作废，拒绝门禁求值", code="RUN_VOIDED")
    moment = now or datetime.now(timezone.utc)
    metrics_map = dict(metrics or {})
    context = {
        "metrics": metrics_map,
        "guards": dict(guard_context or {}),
        "params": prereg.get("params") or {},
        "run_id": run_id,
    }
    gates = prereg.get("gates") if isinstance(prereg.get("gates"), list) else []
    results: list[dict[str, Any]] = []
    for gate in gates:
        if not isinstance(gate, Mapping):
            continue
        gate_stage = gate.get("stage")
        if stage is not None and gate_stage not in (None, stage):
            continue
        condition = gate.get("when")
        if condition is None:
            condition = gate.get("condition", gate.get("expr", gate.get("expression")))
        gate_id = str(gate.get("id") or f"gate-{len(results) + 1}")
        entry: dict[str, Any] = {
            "gate_id": gate_id,
            "stage": gate_stage or stage,
            "on_fail": gate.get("on_fail", "stop"),
            "evaluated_at_utc": _utc_iso(moment),
        }
        try:
            passed = evaluate_gate_condition(condition, context)
            entry["passed"] = bool(passed)
        except ValidationError as exc:
            entry["passed"] = False
            entry["error"] = str(exc)
        results.append(entry)

    failed = [item for item in results if not item.get("passed")]
    gate_results_path = state["run_dir"] / "gate_results.json"
    prior_results: list[dict[str, Any]] = []
    if gate_results_path.is_file():
        try:
            prior_payload = json.loads(gate_results_path.read_text(encoding="utf-8-sig"))
            if isinstance(prior_payload, dict):
                prior_results = list(prior_payload.get("results") or [])
        except (OSError, json.JSONDecodeError):
            prior_results = []
    merged_results = prior_results + results
    failed_total = sum(1 for item in merged_results if not item.get("passed"))
    gate_payload = {
        "schema_version": 1,
        "run_id": run_id,
        "stage": stage,
        "evaluated_at_utc": _utc_iso(moment),
        "results": merged_results,
        "failed_count": failed_total,
        "passed": not failed,
    }
    atomic_write_json(gate_results_path, gate_payload)

    actions: list[str] = []
    stopped = False
    voided = False
    void_marker: str | None = None
    node_id = str(run_record.get("node_id") or "local")
    gate_event = new_event("gate_evaluated", node_id=node_id, moment=moment)
    gate_event.update(
        {
            "run_id": run_id,
            "node_id": run_record.get("node_id"),
            "exp_slug": run_record.get("exp_slug"),
            "run_kind": run_record.get("run_kind"),
            "status": "running",
            "stage": stage,
            "metrics_summary": metrics_map or None,
            "gate_results": results,
        }
    )
    append_index_event(exp_root, gate_event, config=load_contract_config(exp_root))

    if failed:
        on_fail_values = {str(item.get("on_fail") or "stop") for item in failed}
        if "void" in on_fail_values:
            voided_result = void_run(
                exp_root,
                run_id,
                reason="门禁失败触发自动作废",
                actor_alias="gate-engine",
                now=moment,
            )
            void_marker = voided_result["void_marker"]
            voided = True
            actions.append("void")
        elif "stop" in on_fail_values:
            stop_reason = "; ".join(item["gate_id"] for item in failed)
            stop_event = new_event("run_stopped", node_id=node_id, moment=moment)
            stop_event.update(
                {
                    "run_id": run_id,
                    "node_id": run_record.get("node_id"),
                    "exp_slug": run_record.get("exp_slug"),
                    "run_kind": run_record.get("run_kind"),
                    "status": "stopped",
                    "stage": stage,
                    "gate_results": results,
                    "error_redacted": f"门禁失败止损: {stop_reason}",
                }
            )
            append_index_event(exp_root, stop_event, config=load_contract_config(exp_root))
            stopped = True
            actions.append("stop")

    stop_loss = prereg.get("stop_loss") if isinstance(prereg.get("stop_loss"), Mapping) else {}
    created_at = _parse_utc(run_record.get("created_at_utc")) or moment
    elapsed = max(0.0, (moment - created_at).total_seconds())
    attempts = len([e for e in state["events"] if e.get("run_id") == run_id and e.get("event_type") == "run_started"])
    stop_reasons = evaluate_stop_loss(
        stop_loss,
        elapsed_seconds=elapsed,
        attempts=max(attempts, 1),
        failed_gate_count=failed_total,
    )
    if stop_reasons and not stopped and not voided:
        stop_event = new_event("run_stopped", node_id=node_id, moment=moment)
        stop_event.update(
            {
                "run_id": run_id,
                "node_id": run_record.get("node_id"),
                "exp_slug": run_record.get("exp_slug"),
                "run_kind": run_record.get("run_kind"),
                "status": "stopped",
                "stage": stage,
                "error_redacted": "; ".join(stop_reasons),
            }
        )
        append_index_event(exp_root, stop_event, config=load_contract_config(exp_root))
        stopped = True
        actions.append("stop_loss")

    hook_errors = emit_hook(
        "on_stage",
        {
            "run_id": run_id,
            "stage": stage,
            "gates": results,
            "failed": bool(failed),
            "stopped": stopped,
            "voided": voided,
        },
    )
    return {
        "ok": not failed,
        "run_id": run_id,
        "stage": stage,
        "results": results,
        "failed_count": failed_total,
        "actions": actions,
        "stopped": stopped,
        "voided": voided,
        "void_marker": void_marker,
        "stop_loss_reasons": stop_reasons,
        "gate_results_path": gate_results_path.relative_to(exp_root).as_posix(),
        "hook_errors": hook_errors,
    }


# ---------------------------------------------------------------------------
# 统一评测与离线复算
# ---------------------------------------------------------------------------


def _metric_spec_sha256(metrics: Any) -> str:
    return canonical_json_sha256(metrics or [])


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _aggregate(values: list[float], mode: str) -> float | None:
    if not values:
        return None
    if mode == "sum":
        return float(sum(values))
    if mode == "min":
        return float(min(values))
    if mode == "max":
        return float(max(values))
    if mode == "count":
        return float(len(values))
    if mode == "first":
        return float(values[0])
    if mode == "last":
        return float(values[-1])
    if mode == "rate":
        return float(sum(1 for value in values if value) / len(values))
    return float(sum(values) / len(values))


def _compute_classification(metric_type: str, rows: list[Mapping[str, Any]], spec: Mapping[str, Any]) -> float | None:
    label_key = str(spec.get("label_key") or spec.get("target_key") or spec.get("y_true_key") or "y_true")
    pred_key = str(spec.get("pred_key") or spec.get("y_pred_key") or "y_pred")
    positive = spec.get("positive_label")
    pairs: list[tuple[Any, Any]] = []
    for row in rows:
        if label_key in row and pred_key in row:
            pairs.append((row.get(label_key), row.get(pred_key)))
    if not pairs:
        return None
    if metric_type == "accuracy":
        return float(sum(1 for label, pred in pairs if label == pred) / len(pairs))
    if metric_type in {"precision", "recall", "f1", "f1_score"}:
        tp = fp = fn = 0
        for label, pred in pairs:
            if positive is not None:
                is_pos_label = label == positive
                is_pos_pred = pred == positive
            else:
                is_pos_label = bool(label)
                is_pos_pred = bool(pred)
            if is_pos_pred and is_pos_label:
                tp += 1
            elif is_pos_pred and not is_pos_label:
                fp += 1
            elif not is_pos_pred and is_pos_label:
                fn += 1
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        if metric_type == "precision":
            return float(precision)
        if metric_type == "recall":
            return float(recall)
        return float(2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    if metric_type in {"mse", "mae", "rmse"}:
        diffs: list[float] = []
        for label, pred in pairs:
            a = _numeric(label)
            b = _numeric(pred)
            if a is None or b is None:
                return None
            diffs.append(b - a)
        if not diffs:
            return None
        if metric_type == "mse":
            return float(sum(item * item for item in diffs) / len(diffs))
        if metric_type == "mae":
            return float(sum(abs(item) for item in diffs) / len(diffs))
        return float((sum(item * item for item in diffs) / len(diffs)) ** 0.5)
    return None


def compute_metrics(
    rows: Sequence[Mapping[str, Any]], metric_specs: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    for spec in metric_specs:
        if not isinstance(spec, Mapping):
            continue
        name = str(spec.get("name") or "").strip()
        if not name:
            continue
        metric_type = str(spec.get("type") or spec.get("metric") or name).lower()
        aliases = {
            "f1_score": "f1",
            "f1-score": "f1",
            "mean_squared_error": "mse",
            "mean_absolute_error": "mae",
            "root_mean_squared_error": "rmse",
        }
        normalized_type = aliases.get(metric_type, metric_type)
        if normalized_type not in {"accuracy", "precision", "recall", "f1", "mse", "mae", "rmse"}:
            for candidate in ("accuracy", "precision", "recall", "f1", "mse", "mae", "rmse"):
                if candidate in normalized_type:
                    normalized_type = candidate
                    break
        if normalized_type in {"accuracy", "precision", "recall", "f1", "mse", "mae", "rmse"}:
            value = _compute_classification(normalized_type, list(rows), spec)
            if value is None:
                # 分类指标缺少标签/预测列时回退到声明字段聚合。
                field = (
                    spec.get("field")
                    or spec.get("field_name")
                    or spec.get("value_field")
                    or spec.get("source")
                    or spec.get("column")
                )
                if field:
                    values: list[float] = []
                    for row in rows:
                        if field in row:
                            number = _numeric(row.get(field))
                            if number is not None:
                                values.append(number)
                    metrics[name] = _aggregate(
                        values, str(spec.get("aggregation") or "mean").lower()
                    )
                else:
                    metrics[name] = None
            else:
                metrics[name] = value
            continue
        field = (
            spec.get("field")
            or spec.get("field_name")
            or spec.get("value_field")
            or spec.get("source")
            or spec.get("column")
        )
        if not field and rows and name in rows[0]:
            field = name
        if field:
            values: list[float] = []
            for row in rows:
                if field not in row:
                    continue
                number = _numeric(row.get(field))
                if number is not None:
                    values.append(number)
                elif normalized_type == "rate":
                    values.append(1.0 if row.get(field) else 0.0)
            aggregation = str(spec.get("aggregation") or "mean").lower()
            metrics[name] = _aggregate(values, aggregation)
            continue
        metrics[name] = None
    return metrics


def _select_eval_artifact(
    exp_root: Path, prereg: Mapping[str, Any], output_dir: Path
) -> tuple[Path | None, str | None]:
    explicit = prereg.get("evaluation_artifact") or prereg.get("eval_artifact")
    if isinstance(explicit, str) and explicit.strip():
        candidate = Path(explicit)
        if not candidate.is_absolute():
            candidate = output_dir / candidate
        return (candidate, explicit.replace("\\", "/")) if candidate.is_file() else (None, None)
    for item in prereg.get("expected_artifacts") or []:
        if not isinstance(item, Mapping):
            continue
        raw_path = item.get("path")
        if not isinstance(raw_path, str):
            continue
        if not raw_path.lower().endswith((".jsonl", ".ndjson", ".csv")):
            continue
        candidate = output_dir / raw_path
        if candidate.is_file():
            return candidate, raw_path.replace("\\", "/")
    for pattern in ("*.jsonl", "*.csv"):
        for candidate in sorted(output_dir.glob(pattern)):
            if candidate.name.startswith(("resume.", "replay.")):
                continue
            return candidate, candidate.name
    return None, None


def run_evaluation(
    exp_root: Path,
    run_id: str,
    *,
    replay: bool = False,
    atomic: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """按预注册指标规范统一评测；``replay=True`` 从落盘产物离线复算并原子写盘。"""
    exp_root = Path(exp_root)
    state = load_run_state(exp_root, run_id)
    prereg = state["prereg"]
    run_record = state["run_record"]
    output_dir = state["output_dir"]
    metric_specs = prereg.get("metrics") if isinstance(prereg.get("metrics"), list) else []
    artifact_path, artifact_rel = _select_eval_artifact(exp_root, prereg, output_dir)
    if artifact_path is None:
        raise ValidationError("未找到可供评测的落盘数据产物", code="EVAL_ARTIFACT_MISSING")
    try:
        rows = list(iter_data_rows(artifact_path))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValidationError(f"评测数据无法解析: {exc.__class__.__name__}") from exc
    metrics = compute_metrics(rows, metric_specs)
    primary_metric = str(prereg.get("primary_metric") or "")
    primary_value = metrics.get(primary_metric)
    if primary_value is None and primary_metric:
        raise ValidationError(f"主指标 {primary_metric} 无法从产物计算")
    core: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "exp_slug": run_record.get("exp_slug"),
        "metrics": metrics,
        "primary_metric": primary_metric,
        "primary_value": primary_value,
        "n": len(rows),
        "source_artifact": artifact_rel,
        "source_artifact_sha256": sha256_file(artifact_path),
        "metric_spec_sha256": _metric_spec_sha256(metric_specs),
    }
    evaluation_sha = canonical_json_sha256(core)
    moment = now or datetime.now(timezone.utc)
    result_payload: dict[str, Any] = {
        **core,
        "evaluation_sha256": evaluation_sha,
        "evaluated_at_utc": _utc_iso(moment),
        "mode": "replay" if replay else "standard",
    }
    if replay:
        recorded_sha = None
        evaluation_file = output_dir / "evaluation.json"
        if evaluation_file.is_file():
            try:
                recorded = json.loads(evaluation_file.read_text(encoding="utf-8-sig"))
                recorded_sha = recorded.get("evaluation_sha256")
            except (OSError, json.JSONDecodeError):
                recorded_sha = None
        if not recorded_sha:
            recorded_sha = state["projection"].get("evaluation_sha256")
        manifest_path = output_dir / "manifest.json"
        if not recorded_sha and manifest_path.is_file():
            try:
                recorded_sha = json.loads(manifest_path.read_text(encoding="utf-8-sig")).get(
                    "evaluation_sha256"
                )
            except (OSError, json.JSONDecodeError):
                recorded_sha = None
        if recorded_sha and str(recorded_sha).lower() != evaluation_sha:
            # 仍然原子写出复算结果，便于差异诊断。
            replay_file = output_dir / "replay_result.json"
            result_payload["matches_recorded"] = False
            result_payload["recorded_evaluation_sha256"] = recorded_sha
            atomic_write_json(replay_file, result_payload)
            raise ValidationError(
                "离线复算哈希与记录的 evaluation_sha256 不一致",
                code="EVAL_REPLAY_MISMATCH",
                details={
                    "expected": recorded_sha,
                    "actual": evaluation_sha,
                    "replay_result": replay_file.relative_to(exp_root).as_posix(),
                },
            )
        result_payload["matches_recorded"] = bool(recorded_sha)
        result_payload["recorded_evaluation_sha256"] = recorded_sha
        target = output_dir / "replay_result.json"
        atomic_write_json(target, result_payload)
        result_rel = target.relative_to(exp_root).as_posix()
    else:
        target = output_dir / "evaluation.json"
        atomic_write_json(target, result_payload)
        result_rel = target.relative_to(exp_root).as_posix()

    manifest_path = output_dir / "manifest.json"
    if manifest_path.is_file() and not replay:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            if isinstance(manifest, dict) and manifest.get("evaluation_sha256") != evaluation_sha:
                manifest["evaluation_sha256"] = evaluation_sha
                atomic_write_json(manifest_path, manifest)
        except (OSError, json.JSONDecodeError):
            pass

    if not replay:
        event = new_event(
            "run_checkpoint",
            node_id=str(run_record.get("node_id") or "local"),
            moment=moment,
        )
        event.update(
            {
                "run_id": run_id,
                "node_id": run_record.get("node_id"),
                "exp_slug": run_record.get("exp_slug"),
                "run_kind": run_record.get("run_kind"),
                "status": state["projection"].get("status") or "running",
                "stage": "eval",
                "evaluation_sha256": evaluation_sha,
                "metrics_summary": {
                    key: value
                    for key, value in metrics.items()
                    if isinstance(value, (int, float)) and not isinstance(value, bool)
                },
            }
        )
        append_index_event(exp_root, event, config=load_contract_config(exp_root))

    return {
        "ok": True,
        "run_id": run_id,
        "replay": replay,
        "metrics": metrics,
        "primary_metric": primary_metric,
        "primary_value": primary_value,
        "n": len(rows),
        "evaluation_sha256": evaluation_sha,
        "result_path": result_rel,
        "metrics_summary": {
            key: value
            for key, value in metrics.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        },
    }


# ---------------------------------------------------------------------------
# 验证与作废
# ---------------------------------------------------------------------------


def _expected_artifact_rows(prereg: Mapping[str, Any]) -> tuple[list[dict[str, Any]], int]:
    expected: list[dict[str, Any]] = []
    total = 0
    for item in prereg.get("expected_artifacts") or []:
        if not isinstance(item, Mapping):
            continue
        normalized = {
            "path": str(item.get("path") or "").replace("\\", "/"),
            "rows": item.get("rows"),
            "sha256": item.get("sha256"),
        }
        expected.append(normalized)
        if isinstance(item.get("rows"), int) and not isinstance(item.get("rows"), bool):
            total += item["rows"]
    return expected, total


def verify_run(
    exp_root: Path,
    run_id: str,
    *,
    decision_pack: Path | str | None = None,
    include_index: bool = False,
    level: str | None = None,
    write_report: bool = True,
    update_ledger: bool = True,
    replay: bool = False,
) -> dict[str, Any]:
    """对账预期产物、哈希、行数、身份列、守卫钉、切分查重、评测与判定书数字包。"""
    exp_root = Path(exp_root)
    errors: list[str] = []
    error_codes: list[str] = []
    warnings: list[str] = []
    checks: list[dict[str, Any]] = []
    state = load_run_state(exp_root, run_id)
    bundle_prereg = state["prereg"]
    run_record = state["run_record"]
    output_dir = state["output_dir"]
    projection = state["projection"]

    def add_check(name: str, ok: bool, messages: Sequence[str] | None = None) -> None:
        messages_list = [str(message) for message in (messages or [])]
        checks.append({"name": name, "ok": ok, "messages": messages_list})
        if not ok:
            errors.extend(messages_list)

    # 1. 冻结与哈希（load_run_bundle 已复核，再次显式记录）
    add_check("frozen_prereg_hash", True)
    if state["frozen"].get("tag_signature_verified") is not True:
        warnings.append("冻结记录未绑定有效签名 Tag（不可用于正式晋升）")
    run_dir_bytes = run_dir_size_bytes(state["run_dir"])
    add_check(
        "run_dir_lightweight",
        run_dir_bytes <= MAX_RUN_DIR_BYTES,
        [] if run_dir_bytes <= MAX_RUN_DIR_BYTES else [
            f"轻量运行目录超过 {MAX_RUN_DIR_BYTES} 字节上限（实际 {run_dir_bytes}），重产物必须写入 outputs/"
        ],
    )

    # 2. 台账一致性
    index_issues = [issue for issue in state["index_issues"] if issue.get("code") not in {"partial_tail"}]
    if projection.get("ledger_missing"):
        errors.append("台账缺少该运行事件（ledger_missing）")
        error_codes.append("LEDGER_MISSING")
    if run_record.get("prereg_sha256") != state["prereg_sha256"]:
        errors.append("run_record.prereg_sha256 与当前冻结哈希不一致")
    add_check("ledger_projection", not projection.get("ledger_missing"), ["台账事件缺失"] if projection.get("ledger_missing") else [])
    if index_issues:
        warnings.append(f"台账存在 {len(index_issues)} 条损坏记录（需 verify --index）")

    # 3. manifest 与预期产物对账
    manifest_path = output_dir / "manifest.json"
    manifest: dict[str, Any] | None = None
    manifest_ok = True
    manifest_messages: list[str] = []
    if not manifest_path.is_file():
        manifest_ok = False
        manifest_messages.append("缺少 outputs manifest.json")
    else:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            manifest = None
            manifest_ok = False
            manifest_messages.append("manifest.json 无法解析")
    if manifest is not None:
        manifest_result = verify_manifest(output_dir, manifest, require_finalized=True)
        if not manifest_result["ok"]:
            manifest_ok = False
            for violation in manifest_result["violations"]:
                manifest_messages.append(
                    f"{violation.get('code')}: {violation.get('path')}"
                )
    add_check("manifest_immutability", manifest_ok, manifest_messages)

    expected_artifacts, expected_total_rows = _expected_artifact_rows(bundle_prereg)
    manifest_files = {}
    if isinstance(manifest, Mapping) and isinstance(manifest.get("files"), list):
        for entry in manifest["files"]:
            if isinstance(entry, Mapping) and entry.get("path"):
                manifest_files[str(entry["path"]).replace("\\", "/")] = entry
    actual_rows = 0
    actual_artifacts: list[dict[str, Any]] = []
    artifact_messages: list[str] = []
    row_identity = bundle_prereg.get("row_identity") or {}
    for expected in expected_artifacts:
        relative = expected["path"]
        target = output_dir / relative
        try:
            target.resolve().relative_to(output_dir.resolve())
        except ValueError:
            artifact_messages.append(f"预期产物路径越界: {relative}")
            continue
        if not target.is_file():
            artifact_messages.append(f"预期产物缺失: {relative}")
            continue
        stats = hash_file_stats(target)
        is_tabular = relative.lower().endswith((".jsonl", ".ndjson", ".csv"))
        track_rows = is_tabular or isinstance(expected.get("rows"), int)
        if track_rows:
            actual_rows += stats["rows"]
        actual_artifacts.append({"path": relative, **stats})
        if isinstance(expected.get("rows"), int) and stats["rows"] != expected["rows"]:
            artifact_messages.append(
                f"预期产物行数不一致: {relative}（期望 {expected['rows']}，实际 {stats['rows']}）"
            )
        if isinstance(expected.get("sha256"), str) and stats["sha256"] != expected["sha256"].lower():
            artifact_messages.append(f"预期产物哈希不一致: {relative}")
        if relative not in manifest_files and manifest is not None:
            artifact_messages.append(f"预期产物未写入 manifest: {relative}")
        if track_rows and isinstance(row_identity, Mapping) and row_identity.get("column"):
            identity_result = validate_row_identity(
                target,
                row_identity,
                expected_run_id=run_id,
            )
            if not identity_result["ok"]:
                first = identity_result["violations"][:3]
                codes = ", ".join(sorted({str(item.get("code")) for item in first}))
                artifact_messages.append(
                    f"行级身份校验失败: {relative}（{codes}）"
                )
    expected_row_counts = {
        "expected": expected_total_rows,
        "actual": actual_rows,
        "delta": actual_rows - expected_total_rows,
    }
    if expected_artifacts and actual_rows != expected_total_rows:
        artifact_messages.append(
            f"总行数对账不一致（期望 {expected_total_rows}，实际 {actual_rows}）"
        )
    if manifest is not None and isinstance(manifest.get("expected_totals"), Mapping):
        declared_expected = manifest["expected_totals"].get("rows")
        if isinstance(declared_expected, int) and declared_expected != expected_total_rows:
            artifact_messages.append("manifest.expected_totals.rows 与预注册不一致")
    add_check("artifact_reconciliation", not artifact_messages, artifact_messages)

    # 4. 守卫钉链与锚点复现
    pins_result = verify_guard_pins(exp_root)
    add_check("guard_pins_chain", pins_result["ok"], pins_result.get("errors") or [])

    guard_messages: list[str] = []
    guard_report: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "checked_at_utc": _utc_iso(),
        "guard_pins": pins_result,
        "anchors": [],
        "ok": True,
    }
    try:
        from .guards import AnchorSource, load_anchor_sources

        anchors = load_anchor_sources(bundle_prereg)
        evaluation_metrics: dict[str, Any] = {}
        evaluation_file = output_dir / "evaluation.json"
        if evaluation_file.is_file():
            try:
                evaluation_metrics = json.loads(evaluation_file.read_text(encoding="utf-8-sig")).get("metrics") or {}
            except (OSError, json.JSONDecodeError):
                evaluation_metrics = {}
        for anchor in anchors:
            if anchor.anchor_run_id != run_id:
                anchor_result = {
                    "anchor_run_id": anchor.anchor_run_id,
                    "checked": False,
                    "reason": "锚点属于其他运行，未在本次 verify 中比较",
                }
                guard_report["anchors"].append(anchor_result)
                continue
            artifact_sha = actual_artifacts[0]["sha256"] if actual_artifacts else None
            metric_value = evaluation_metrics.get(anchor.metric) if anchor.metric else None
            results = anchor.check(artifact_sha256=artifact_sha, metric_value=metric_value)
            passed = all(item.passed for item in results)
            guard_report["anchors"].append(
                {
                    "anchor_run_id": anchor.anchor_run_id,
                    "checked": True,
                    "passed": passed,
                    "results": [item.to_dict() for item in results],
                }
            )
            if not passed:
                guard_messages.append(
                    f"锚点复现守卫失败: {anchor.anchor_run_id}/{anchor.metric or 'artifact'}"
                )
        guard_report["ok"] = not guard_messages and pins_result["ok"]
        guard_report["sha256"] = canonical_json_sha256(
            {key: value for key, value in guard_report.items() if key != "sha256"}
        )
        if guard_messages or not pins_result["ok"]:
            guard_messages = guard_messages + list(pins_result.get("errors") or [])
    except (ValidationError, PreconditionError) as exc:
        guard_messages.append(f"守卫声明非法: {exc}")
        guard_report["ok"] = False
    add_check("anchor_guards", not guard_messages, guard_messages)
    if not projection.get("guard_report_sha256"):
        # 将本次守卫报告哈希写入投影（首次 verify 时）。
        pass
    guard_report_sha = guard_report.get("sha256")
    if projection.get("guard_report_sha256") and guard_report_sha and projection["guard_report_sha256"] != guard_report_sha:
        warnings.append("守卫报告哈希与历史记录不同（可能在 verify 后发生变化）")

    # 5. 切分与查重声明（若存在）
    split_messages: list[str] = []
    for key in ("split_manifest", "dedup_report"):
        ref = bundle_prereg.get(key)
        path_value = None
        declared_sha = None
        if isinstance(ref, str):
            path_value = ref
        elif isinstance(ref, Mapping):
            path_value = ref.get("path")
            declared_sha = ref.get("sha256")
        if isinstance(path_value, str) and path_value:
            target = Path(path_value)
            if not target.is_absolute():
                target = exp_root / target
            if not target.is_file():
                split_messages.append(f"{key} 文件不存在")
            else:
                actual_sha = sha256_file(target)
                if isinstance(declared_sha, str) and actual_sha != declared_sha.lower():
                    split_messages.append(f"{key} 哈希与预注册不一致")
                if key == "dedup_report":
                    try:
                        report = json.loads(target.read_text(encoding="utf-8-sig"))
                        for direction in ("train_to_test", "test_to_train"):
                            section = report.get(direction) if isinstance(report, Mapping) else None
                            if isinstance(section, Mapping) and section.get("hit_count", 0) not in (0, None):
                                split_messages.append(f"双向查重 {direction} 命中交叉键")
                    except (OSError, json.JSONDecodeError):
                        split_messages.append("dedup_report 无法解析")
    add_check("split_dedup", not split_messages, split_messages)

    # 6. 评测一致性
    evaluation_messages: list[str] = []
    evaluation_sha = projection.get("evaluation_sha256")
    evaluation_file = output_dir / "evaluation.json"
    evaluation_result: dict[str, Any] | None = None
    if evaluation_file.is_file():
        try:
            evaluation_result = json.loads(evaluation_file.read_text(encoding="utf-8-sig"))
            core = {
                key: evaluation_result.get(key)
                for key in (
                    "schema_version",
                    "run_id",
                    "exp_slug",
                    "metrics",
                    "primary_metric",
                    "primary_value",
                    "n",
                    "source_artifact",
                    "source_artifact_sha256",
                    "metric_spec_sha256",
                )
            }
            computed_eval_sha = canonical_json_sha256(core)
            if evaluation_result.get("evaluation_sha256") != computed_eval_sha:
                evaluation_messages.append("evaluation.json 自身哈希不一致")
            if evaluation_sha and str(evaluation_sha).lower() != computed_eval_sha:
                evaluation_messages.append("台账 evaluation_sha256 与 evaluation.json 不一致")
            evaluation_sha = computed_eval_sha
        except (OSError, json.JSONDecodeError):
            evaluation_messages.append("evaluation.json 无法解析")
    elif evaluation_sha:
        evaluation_messages.append("台账记录了 evaluation_sha256 但缺少 evaluation.json")
    add_check("evaluation_integrity", not evaluation_messages, evaluation_messages)

    # 7. submission 级别要求签名锚点
    exit_code = 0
    if level == "submission":
        if state["frozen"].get("tag_signature_verified") is not True or not state["frozen"].get("anchor_tag"):
            raise PreconditionError(
                "submission 级别校验要求有效的签名 Tag 锚点", code="SIGNATURE_REQUIRED"
            )
        try:
            git_state = collect_git_state(exp_root)
            verify_signed_tag(
                Path(git_state["git_root"]),
                str(state["frozen"]["anchor_tag"]),
                expected_commit=str(state["frozen"].get("anchor_commit") or ""),
            )
        except PreconditionError as exc:
            raise PreconditionError(f"签名锚点复核失败: {exc}", code=exc.code) from exc
        if not evaluation_result:
            errors.append("submission 级别校验要求已有统一评测结果 evaluation.json")
            error_codes.append("EVALUATION_MISSING")

    # 8. 判定书数字包回查
    decision_pack_result: dict[str, Any] | None = None
    if decision_pack is not None:
        from .canonical import get_canonical
        from .guards import verify_decision_pack

        pack_path = Path(decision_pack)
        if not pack_path.is_absolute():
            candidate = exp_root / decision_pack
            pack_path = candidate if candidate.exists() else pack_path
        try:
            pack = json.loads(pack_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            errors.append("判定书数字包无法解析")
            error_codes.append("DECISION_PACK_INVALID")
            pack = None
        if pack is not None:
            snapshot_version = pack.get("snapshot_version") if isinstance(pack, Mapping) else None
            try:
                canonical_bundle = get_canonical(exp_root, snapshot_version)
                snapshot = canonical_bundle["snapshot"]
            except PreconditionError as exc:
                if str(exc.code) == "CANONICAL_MISSING":
                    errors.append("判定书回查需要先初始化 CANONICAL")
                    error_codes.append("CANONICAL_MISSING")
                    snapshot = None
                else:
                    raise
            if snapshot is None:
                pass
            else:
                replay_results: dict[str, Any] = {}
                for candidate_run in snapshot.get("entries") or []:
                    if not isinstance(candidate_run, Mapping):
                        continue
                    target_run = str(candidate_run.get("run_id") or "")
                    if not target_run:
                        continue
                    try:
                        _, cand_output, _ = find_run_dir(exp_root, target_run)
                    except PreconditionError:
                        continue
                    replay_file = cand_output / "replay_result.json"
                    evaluation_file_candidate = cand_output / "evaluation.json"
                    source_file = replay_file if replay_file.is_file() else evaluation_file_candidate
                    if source_file.is_file():
                        try:
                            payload = json.loads(source_file.read_text(encoding="utf-8-sig"))
                            if isinstance(payload, Mapping) and isinstance(payload.get("metrics"), Mapping):
                                replay_results[target_run] = payload
                        except (OSError, json.JSONDecodeError):
                            continue
                if replay:
                    replay_payload = run_evaluation(exp_root, run_id, replay=True, now=None)
                    replay_results[run_id] = replay_payload
                decision_pack_result = verify_decision_pack(pack, snapshot, replay_results=replay_results)
                if not decision_pack_result["ok"]:
                    for diff in decision_pack_result["differences"]:
                        errors.append(
                            f"判定书数字包不一致: {diff.get('code')} ({diff.get('number_id') or diff.get('run_id') or ''})"
                        )
                    error_codes.append("DECISION_PACK_MISMATCH")
    if decision_pack_result is not None:
        checks.append(
            {
                "name": "decision_pack",
                "ok": decision_pack_result["ok"],
                "messages": [diff.get("code", "") for diff in decision_pack_result["differences"]],
                "checked": decision_pack_result.get("checked", 0),
            }
        )

    if include_index:
        index_result = verify_index(exp_root, repair=False)
        index_messages = [str(item.get("code")) for item in index_result.get("errors", [])]
        add_check("index_integrity", index_result["ok"], index_messages)

    ok = not errors and all(check["ok"] for check in checks)
    moment = _utc_iso()
    report: dict[str, Any] = {
        "schema_version": 1,
        "report_type": "verify",
        "run_id": run_id,
        "checked_at_utc": moment,
        "ok": ok,
        "errors": errors,
        "error_codes": sorted(set(error_codes)),
        "warnings": warnings,
        "checks": checks,
        "expected_artifacts": expected_artifacts,
        "artifacts": actual_artifacts,
        "row_counts": expected_row_counts,
        "evaluation_sha256": evaluation_sha,
        "guard_report_sha256": guard_report_sha,
        "guard_report": guard_report,
        "decision_pack": decision_pack_result,
        "voided": bool(state.get("void_marker")),
        "void_marker": state["void_marker"]["name"] if state.get("void_marker") else None,
    }
    report["report_sha256"] = canonical_json_sha256(
        {key: value for key, value in report.items() if key != "report_sha256"}
    )
    if write_report:
        report_path = state["run_dir"] / "verify_report.json"
        atomic_write_json(report_path, report)
        report["report_path"] = report_path.relative_to(exp_root).as_posix()
    if update_ledger:
        try:
            event = new_event(
                "run_verified",
                node_id=str(run_record.get("node_id") or "local"),
            )
            event.update(
                {
                    "run_id": run_id,
                    "node_id": run_record.get("node_id"),
                    "exp_slug": run_record.get("exp_slug"),
                    "run_kind": run_record.get("run_kind"),
                    "status": state["projection"].get("status") or "running",
                    "verification_ok": ok,
                    "guard_report_sha256": guard_report_sha,
                    "evaluation_sha256": evaluation_sha,
                    "expected_artifacts": expected_artifacts,
                    "artifacts": actual_artifacts,
                    "row_counts": expected_row_counts,
                    "error_redacted": errors[0] if errors else None,
                }
            )
            append_index_event(exp_root, event, config=load_contract_config(exp_root))
            # 若本次 verify 生成了守卫报告，落盘 guards/reports/<run_id>-guard.json。
            if guard_report_sha:
                from .guards import atomic_write_json as _atomic_json

                reports_dir = exp_root / "guards" / "reports"
                reports_dir.mkdir(parents=True, exist_ok=True)
                _atomic_json(reports_dir / f"{run_id}-guard.json", guard_report)
        except PreconditionError:
            pass
    report["exit_code"] = exit_code
    return report


def finish_run(
    exp_root: Path,
    run_id: str,
    *,
    status: str = "succeeded",
    metrics_summary: Mapping[str, Any] | None = None,
    expected_artifacts: Sequence[Mapping[str, Any]] | None = None,
    artifacts: Sequence[Mapping[str, Any]] | None = None,
    row_counts: Mapping[str, Any] | None = None,
    error_redacted: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    exp_root = Path(exp_root)
    if status not in {"succeeded", "failed", "stopped"}:
        raise UsageError("finish status 必须为 succeeded/failed/stopped")
    state = load_run_state(exp_root, run_id)
    run_record = state["run_record"]
    moment = now or datetime.now(timezone.utc)
    event = new_event(
        "run_finished",
        node_id=str(run_record.get("node_id") or "local"),
        moment=moment,
    )
    event.update(
        {
            "run_id": run_id,
            "node_id": run_record.get("node_id"),
            "exp_slug": run_record.get("exp_slug"),
            "run_kind": run_record.get("run_kind"),
            "status": status,
            "metrics_summary": dict(metrics_summary) if metrics_summary else None,
            "expected_artifacts": list(expected_artifacts) if expected_artifacts else None,
            "artifacts": list(artifacts) if artifacts else None,
            "row_counts": dict(row_counts) if row_counts else None,
            "error_redacted": redact_text(error_redacted) if error_redacted else None,
        }
    )
    append_index_event(exp_root, event, config=load_contract_config(exp_root))
    hook_errors = emit_hook(
        "on_exit",
        {
            "run_id": run_id,
            "status": status,
            "metrics_summary": dict(metrics_summary) if metrics_summary else {},
        },
    )
    return {"ok": True, "event": event, "hook_errors": hook_errors}


def void_run(
    exp_root: Path,
    run_id: str,
    *,
    reason: str,
    actor_alias: str = "x-dc",
    now: datetime | None = None,
) -> dict[str, Any]:
    """写入不可变 ``RUN.voided-<UTC>.json`` 与 ``run_voided`` 台账事件。"""
    exp_root = Path(exp_root)
    if not isinstance(reason, str) or not reason.strip():
        raise UsageError("作废必须提供非空原因")
    state = load_run_state(exp_root, run_id)
    if state.get("void_marker"):
        raise PreconditionError(
            f"运行已作废: {state['void_marker']['name']}", code="ALREADY_VOIDED"
        )
    run_record = state["run_record"]
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    stamp = run_id_mod.utc_compact(moment)
    marker_name = f"RUN.voided-{stamp}.json"
    marker_path = state["run_dir"] / marker_name
    if marker_path.exists():
        raise PreconditionError("作废标记已存在", code="ALREADY_VOIDED")
    marker = {
        "schema_version": 1,
        "run_id": run_id,
        "voided_at_utc": _utc_iso(moment),
        "reason": reason,
        "actor_alias": actor_alias,
        "prereg_sha256": state["prereg_sha256"],
        "run_record_sha256": sha256_file(state["run_dir"] / "run_record.json"),
    }
    atomic_write_json(marker_path, marker)
    node_id = str(run_record.get("node_id") or "local")
    event = new_event("run_voided", node_id=node_id, moment=moment)
    event.update(
        {
            "run_id": run_id,
            "node_id": run_record.get("node_id"),
            "exp_slug": run_record.get("exp_slug"),
            "run_kind": run_record.get("run_kind"),
            "status": "voided",
            "void_marker": marker_name,
            "voided_reason": reason,
        }
    )
    append_index_event(exp_root, event, config=load_contract_config(exp_root))
    hook_errors = emit_hook(
        "on_void",
        {"run_id": run_id, "reason": reason, "actor_alias": actor_alias, "void_marker": marker_name},
    )
    return {
        "ok": True,
        "run_id": run_id,
        "void_marker": marker_name,
        "marker_path": marker_path.relative_to(exp_root).as_posix(),
        "marker": marker,
        "hook_errors": hook_errors,
    }


# 常用别名，方便库调用方使用。
append_event = append_index_event
append_ledger_event = append_index_event
reserve_run = create_run
