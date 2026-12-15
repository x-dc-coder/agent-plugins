"""exp-contract-ledger — 只读实验台账 stdio MCP Server（纯 Python 标准库）。

协议：MCP stdio（每行一个 JSON-RPC 2.0 对象，兼容 Content-Length 帧）。
方法：``initialize``、``tools/list``、``tools/call``（另支持 ``ping``）。
只读工具：
- ``ledger_list_runs``：读取 runs/index.jsonl 与归档投影，筛选分页；
- ``ledger_get_run``：读取单次运行记录、投影、产物元数据与作废标记；
- ``ledger_get_canonical``：读取 CANONICAL 指针与指定/当前快照并校验哈希；
- ``ledger_list_sync_pending``：列出待人工审批或已审批未完成的同步计划。

安全边界：零写工具、零网络、零密钥读取；不读取 outputs/ 大文件；
所有输出统一脱敏与截断，错误不包含秘密值或本机绝对路径。
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import __version__
from . import canonical as canonical_mod
from . import run_ctx as run_ctx_mod
from .guards import (
    ExpContractError,
    PreconditionError,
    redact_absolute_paths,
    redact_text,
)
from .run_id import RunIdConflictError, RunIdError

SERVER_NAME = "exp-contract-ledger"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
)
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_STRING_LENGTH = 4000
MAX_LIST_ITEMS = 500
MAX_EVENT_SUMMARY = 20


class ToolError(RuntimeError):
    """MCP 工具层可预期错误（返回结构化 {ok: false, error}）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 脱敏与截断
# ---------------------------------------------------------------------------


def sanitize_value(value: Any, *, depth: int = 0) -> Any:
    """递归脱敏（秘密模式 + 绝对路径）并截断超长字符串与超长列表。"""
    if depth > 12:
        return "<truncated>"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        text = redact_text(value)
        text = redact_absolute_paths(text)
        if len(text) > MAX_STRING_LENGTH:
            return text[:MAX_STRING_LENGTH] + "...<truncated>"
        return text
    if isinstance(value, Mapping):
        return {
            str(key): sanitize_value(item, depth=depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        sanitized = [sanitize_value(item, depth=depth + 1) for item in items[:MAX_LIST_ITEMS]]
        if len(items) > MAX_LIST_ITEMS:
            sanitized.append("<truncated>")
        return sanitized
    return sanitize_value(str(value), depth=depth + 1)


def _redacted_message(exc: BaseException) -> str:
    return redact_text(redact_absolute_paths(str(exc)))


# ---------------------------------------------------------------------------
# 实验根解析（只读，不写盘）
# ---------------------------------------------------------------------------


def resolve_exp_root_readonly(
    *, environ: Mapping[str, str] | None = None, cwd: str | Path | None = None
) -> Path:
    try:
        root = run_ctx_mod.resolve_exp_root(None, environ=environ, cwd=cwd)
    except PreconditionError as exc:
        raise ToolError("EXP_ROOT_NOT_FOUND", _redacted_message(exc)) from exc
    if not root.is_dir():
        raise ToolError(
            "EXP_ROOT_NOT_FOUND",
            "实验契约根目录不存在：请设置 EXP_CONTRACT_ROOT 或在实验仓库中运行。",
        )
    return root


# ---------------------------------------------------------------------------
# 只读工具实现
# ---------------------------------------------------------------------------


def _require_string(args: Mapping[str, Any], name: str) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ToolError("INVALID_ARGUMENTS", f"缺少必填字符串参数: {name}")
    return value.strip()


def _optional_string(args: Mapping[str, Any], name: str) -> str | None:
    value = args.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ToolError("INVALID_ARGUMENTS", f"参数 {name} 必须为字符串")
    return value.strip() or None


def tool_ledger_list_runs(
    args: Mapping[str, Any], *, environ: Mapping[str, str] | None, cwd: str | Path | None
) -> dict[str, Any]:
    exp_root = resolve_exp_root_readonly(environ=environ, cwd=cwd)
    index_data = run_ctx_mod.read_index_events(exp_root)
    projections = run_ctx_mod.project_runs(index_data["events"])

    items: list[dict[str, Any]] = []
    project = _optional_string(args, "project")
    exp_slug = _optional_string(args, "exp_slug")
    node_id = _optional_string(args, "node_id")
    run_kind = _optional_string(args, "run_kind")
    status = _optional_string(args, "status")
    tag = _optional_string(args, "tag")
    since = _optional_string(args, "since")
    until = _optional_string(args, "until")

    for run_id, state in projections.items():
        if project is not None and state.get("project") != project:
            continue
        if exp_slug is not None and state.get("exp_slug") != exp_slug:
            continue
        if node_id is not None and state.get("node_id") != node_id:
            continue
        if run_kind is not None and state.get("run_kind") != run_kind:
            continue
        if status is not None and state.get("status") != status:
            continue
        if tag is not None and tag not in (state.get("tags") or []):
            continue
        last_ts = str(state.get("last_event_ts_utc") or "")
        if since is not None and last_ts < since:
            continue
        if until is not None and last_ts > until:
            continue
        items.append(
            {
                "run_id": run_id,
                "project": state.get("project"),
                "node_id": state.get("node_id"),
                "exp_slug": state.get("exp_slug"),
                "run_kind": state.get("run_kind"),
                "status": state.get("status"),
                "git_dirty": state.get("git_dirty"),
                "git_untracked_count": state.get("git_untracked_count"),
                "tags": state.get("tags") or [],
                "metrics_summary": state.get("metrics_summary") or {},
                "sync_status": state.get("sync_status"),
                "prereg_version": state.get("prereg_version"),
                "evaluation_sha256": state.get("evaluation_sha256"),
                "void_marker": state.get("void_marker"),
                "last_event_ts_utc": state.get("last_event_ts_utc"),
            }
        )

    items.sort(key=lambda item: (str(item.get("last_event_ts_utc") or ""), str(item["run_id"])), reverse=True)
    total = len(items)

    cursor_raw = args.get("cursor")
    start = 0
    if cursor_raw is not None and cursor_raw != "":
        try:
            start = int(str(cursor_raw))
        except (TypeError, ValueError) as exc:
            raise ToolError("INVALID_CURSOR", "cursor 必须为非负整数") from exc
        if start < 0:
            raise ToolError("INVALID_CURSOR", "cursor 必须为非负整数")

    limit_raw = args.get("limit")
    limit = DEFAULT_LIMIT
    if limit_raw is not None:
        try:
            limit = int(limit_raw)
        except (TypeError, ValueError) as exc:
            raise ToolError("INVALID_ARGUMENTS", "limit 必须为整数") from exc
    limit = max(1, min(limit, MAX_LIMIT))

    page = items[start : start + limit]
    next_cursor = str(start + limit) if start + limit < total else None
    return {
        "items": page,
        "next_cursor": next_cursor,
        "total_estimated": total,
    }


def tool_ledger_get_run(
    args: Mapping[str, Any], *, environ: Mapping[str, str] | None, cwd: str | Path | None
) -> dict[str, Any]:
    run_id = _require_string(args, "run_id")
    exp_root = resolve_exp_root_readonly(environ=environ, cwd=cwd)
    state = run_ctx_mod.load_run_state(exp_root, run_id)
    projection = state["projection"]
    run_record = state["run_record"]
    events = [
        {
            "event_type": event.get("event_type"),
            "ts_utc": event.get("ts_utc"),
            "status": event.get("status"),
        }
        for event in state["events"]
        if event.get("run_id") == run_id
    ]
    frozen = state.get("frozen") or {}
    void_marker = state.get("void_marker")
    return {
        "run_id": run_id,
        "run_record": run_record,
        "projection": projection,
        "frozen": {
            "level": frozen.get("level"),
            "prereg_version": frozen.get("prereg_version"),
            "prereg_sha256": frozen.get("prereg_sha256"),
            "anchor_tag": frozen.get("anchor_tag"),
            "anchor_commit": frozen.get("anchor_commit"),
            "tag_signature_verified": frozen.get("tag_signature_verified"),
        },
        "recent_events": events[-MAX_EVENT_SUMMARY:],
        "artifacts": projection.get("artifacts") or [],
        "row_counts": projection.get("row_counts"),
        "guard_report_sha256": projection.get("guard_report_sha256"),
        "evaluation_sha256": projection.get("evaluation_sha256"),
        "void_marker": void_marker["name"] if void_marker else None,
        "index_issues": state.get("index_issues") or [],
    }


def tool_ledger_get_canonical(
    args: Mapping[str, Any], *, environ: Mapping[str, str] | None, cwd: str | Path | None
) -> dict[str, Any]:
    version = _optional_string(args, "version")
    exp_root = resolve_exp_root_readonly(environ=environ, cwd=cwd)
    bundle = canonical_mod.get_canonical(exp_root, version)
    snapshot = bundle["snapshot"]
    return {
        "pointer": bundle["pointer"],
        "version": bundle["version"],
        "snapshot_path": bundle["snapshot_path"],
        "snapshot_sha256": bundle["snapshot_sha256"],
        "verified": bundle["verified"],
        "snapshot": {
            "schema_version": snapshot.get("schema_version"),
            "version": snapshot.get("version"),
            "stage": snapshot.get("stage"),
            "parent_version": snapshot.get("parent_version"),
            "supersedes": snapshot.get("supersedes") or [],
            "created_at_utc": snapshot.get("created_at_utc"),
            "paper_anchor": snapshot.get("paper_anchor"),
            "bindings": snapshot.get("bindings") or [],
            "entries": snapshot.get("entries") or [],
        },
    }


def _parse_iso_utc(text: Any) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S.%fZ"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _read_sync_receipts(exp_root: Path) -> dict[str, set[str]]:
    synced: dict[str, set[str]] = {}
    path = exp_root / "sync" / "receipts.jsonl"
    if not path.is_file():
        return synced
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return synced
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        try:
            receipt = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(receipt, Mapping) or receipt.get("status") != "synced":
            continue
        plan_id = str(receipt.get("plan_id") or "")
        run_id = str(receipt.get("run_id") or "")
        if plan_id and run_id:
            synced.setdefault(plan_id, set()).add(run_id)
    return synced


def tool_ledger_list_sync_pending(
    args: Mapping[str, Any], *, environ: Mapping[str, str] | None, cwd: str | Path | None
) -> dict[str, Any]:
    exp_root = resolve_exp_root_readonly(environ=environ, cwd=cwd)
    plans_dir = exp_root / "sync" / "plans"
    approvals_dir = exp_root / "sync" / "approvals"
    items: list[dict[str, Any]] = []
    if plans_dir.is_dir():
        synced_by_plan = _read_sync_receipts(exp_root)
        now = datetime.now(timezone.utc)
        for plan_path in sorted(plans_dir.glob("syncplan-*.json")):
            try:
                plan = json.loads(plan_path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(plan, Mapping):
                continue
            plan_id = str(plan.get("plan_id") or plan_path.stem)
            approval_path = approvals_dir / plan_path.name
            has_approval = approval_path.is_file()
            runs = plan.get("runs") if isinstance(plan.get("runs"), list) else []
            run_ids = [
                str(item.get("run_id"))
                for item in runs
                if isinstance(item, Mapping) and item.get("run_id")
            ]
            eligible_count = sum(
                1 for item in runs if isinstance(item, Mapping) and item.get("eligible")
            )
            synced_runs = synced_by_plan.get(plan_id, set())
            pending_run_ids = [run_id for run_id in run_ids if run_id not in synced_runs]
            if has_approval and run_ids and not pending_run_ids:
                continue
            expires_at = plan.get("expires_at_utc")
            expires_dt = _parse_iso_utc(expires_at)
            items.append(
                {
                    "plan_id": plan_id,
                    "status": "approved" if has_approval else "pending_approval",
                    "created_at_utc": plan.get("created_at_utc"),
                    "expires_at_utc": expires_at,
                    "expired": bool(expires_dt and expires_dt <= now),
                    "project": plan.get("project"),
                    "plan_sha256": plan.get("plan_sha256"),
                    "run_ids": run_ids,
                    "pending_run_ids": pending_run_ids,
                    "eligible_count": eligible_count,
                    "ineligible_count": len(run_ids) - eligible_count,
                    "has_approval": has_approval,
                    "approval_path": (
                        f"sync/approvals/{approval_path.name}" if has_approval else None
                    ),
                }
            )
    pending_approval_count = sum(
        1 for item in items if item.get("status") == "pending_approval"
    )
    return {
        "items": items,
        "pending_approval_count": pending_approval_count,
        "total": len(items),
    }


TOOL_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "name": "ledger_list_runs",
        "description": (
            "只读查询实验运行台账（runs/index.jsonl 与归档按 event_id 去重投影）；"
            "支持按 project/exp_slug/node_id/run_kind/status/tag/时间筛选与游标分页。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "exp_slug": {"type": "string"},
                "node_id": {"type": "string"},
                "run_kind": {"type": "string"},
                "status": {"type": "string"},
                "tag": {"type": "string"},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "cursor": {"type": "string", "description": "分页偏移（整数）"},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "default": DEFAULT_LIMIT},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "ledger_get_run",
        "description": (
            "只读读取单次运行的 run_record、台账投影、近期事件、产物元数据、行数对账、"
            "评测/守卫哈希与作废标记。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"run_id": {"type": "string"}},
            "required": ["run_id"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "ledger_get_canonical",
        "description": (
            "只读读取 CANONICAL 指针与当前或指定版本快照，并校验快照哈希完整性；"
            "被篡改的快照拒绝作为可信数据返回。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"version": {"type": "string", "description": "形如 v1-submission"}},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "ledger_list_sync_pending",
        "description": (
            "只读列出待人工审批或已审批但尚未全部同步完成的 SwanLab 同步计划；"
            "不读取任何密钥，不触发同步。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True},
    },
)

TOOL_HANDLERS = {
    "ledger_list_runs": tool_ledger_list_runs,
    "ledger_get_run": tool_ledger_get_run,
    "ledger_get_canonical": tool_ledger_get_canonical,
    "ledger_list_sync_pending": tool_ledger_list_sync_pending,
}


# ---------------------------------------------------------------------------
# JSON-RPC 分发
# ---------------------------------------------------------------------------


def _error_response(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": redact_text(message)},
    }


def _tool_result(payload: Mapping[str, Any], *, is_error: bool) -> dict[str, Any]:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return {
        "content": [{"type": "text", "text": text}],
        "isError": bool(is_error),
    }


def _failure_payload(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": redact_text(redact_absolute_paths(message))}}


def _call_tool(
    name: str,
    arguments: Mapping[str, Any],
    *,
    environ: Mapping[str, str] | None,
    cwd: str | Path | None,
) -> dict[str, Any]:
    handler = TOOL_HANDLERS.get(name)
    if handler is None:
        return _tool_result(_failure_payload("TOOL_NOT_FOUND", f"未知只读工具: {name}"), is_error=True)
    try:
        data = handler(dict(arguments), environ=environ, cwd=cwd)
        return _tool_result({"ok": True, "data": sanitize_value(data)}, is_error=False)
    except ToolError as exc:
        return _tool_result(_failure_payload(exc.code, exc.message), is_error=True)
    except ExpContractError as exc:
        code = getattr(exc, "code", None) or exc.__class__.__name__
        return _tool_result(_failure_payload(str(code), _redacted_message(exc)), is_error=True)
    except (RunIdError, RunIdConflictError) as exc:
        return _tool_result(_failure_payload("INVALID_RUN_ID", _redacted_message(exc)), is_error=True)
    except (ValueError, TypeError, KeyError) as exc:
        return _tool_result(
            _failure_payload("INVALID_ARGUMENTS", f"参数或数据错误: {exc.__class__.__name__}"),
            is_error=True,
        )
    except Exception as exc:  # noqa: BLE001 - MCP 工具错误统一结构化返回
        return _tool_result(
            _failure_payload("INTERNAL_ERROR", f"只读查询失败: {exc.__class__.__name__}"),
            is_error=True,
        )


def handle_message(
    message: Any,
    *,
    environ: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
) -> dict[str, Any] | None:
    """处理单条 JSON-RPC 消息；通知返回 None。"""
    if not isinstance(message, Mapping):
        return _error_response(None, -32600, "Invalid Request")
    has_id = "id" in message
    request_id = message.get("id")
    method = message.get("method")
    if not isinstance(method, str) or not method:
        return _error_response(request_id if has_id else None, -32600, "Invalid Request")
    if method.startswith("notifications/"):
        return None
    params = message.get("params")
    if params is None:
        params = {}
    if not isinstance(params, Mapping):
        return _error_response(request_id if has_id else None, -32602, "Invalid params")

    if method == "initialize":
        requested = params.get("protocolVersion")
        protocol_version = (
            requested
            if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        result: dict[str, Any] = {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
            "instructions": (
                "exp-contract-ledger 是只读实验台账 MCP：仅提供台账、运行、CANONICAL 与待审批同步计划查询，"
                "无写工具、无网络、不读取密钥。"
            ),
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [dict(tool) for tool in TOOL_DEFINITIONS]}
    elif method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _error_response(request_id if has_id else None, -32602, "tools/call 缺少 name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, Mapping):
            return _error_response(
                request_id if has_id else None, -32602, "tools/call arguments 必须为对象"
            )
        result = _call_tool(name, arguments, environ=environ, cwd=cwd)
    else:
        return _error_response(request_id if has_id else None, -32601, "Method not found")

    if not has_id:
        return None
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def self_check() -> dict[str, Any]:
    """只读自检：声明工具集合与只读契约。"""
    tool_names = [tool["name"] for tool in TOOL_DEFINITIONS]
    all_read_only = all(
        isinstance(tool.get("annotations"), Mapping)
        and tool["annotations"].get("readOnlyHint") is True
        for tool in TOOL_DEFINITIONS
    )
    return {
        "ok": True,
        "server": SERVER_NAME,
        "version": __version__,
        "read_only": True,
        "write_tools": 0,
        "network": False,
        "secrets": False,
        "tools": tool_names,
        "all_tools_read_only": all_read_only,
    }


# ---------------------------------------------------------------------------
# stdio 传输
# ---------------------------------------------------------------------------


def _iter_messages(stream: Any):
    """迭代读取换行分隔或 Content-Length 帧的 JSON 文本。"""
    while True:
        line = stream.readline()
        if not line:
            break
        if line.lower().startswith(b"content-length:"):
            try:
                length = int(line.split(b":", 1)[1].strip())
            except (IndexError, ValueError):
                break
            while True:
                header = stream.readline()
                if not header or header in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            if not body:
                break
            yield body.decode("utf-8", errors="replace")
            continue
        text = line.decode("utf-8", errors="replace").strip()
        if text:
            yield text


def _write_response(stream: Any, payload: Mapping[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    stream.write((line + "\n").encode("utf-8"))
    stream.flush()


def serve_stdio(stdin: Any = None, stdout: Any = None) -> int:
    in_stream = stdin if stdin is not None else sys.stdin.buffer
    out_stream = stdout if stdout is not None else sys.stdout.buffer
    for raw_text in _iter_messages(in_stream):
        try:
            message = json.loads(raw_text)
        except json.JSONDecodeError:
            _write_response(out_stream, _error_response(None, -32700, "Parse error"))
            continue
        try:
            response = handle_message(message, environ=os.environ, cwd=Path.cwd())
        except Exception as exc:  # noqa: BLE001 - 协议层保底，不泄露细节
            _write_response(
                out_stream,
                _error_response(
                    message.get("id") if isinstance(message, Mapping) else None,
                    -32603,
                    f"Internal error: {exc.__class__.__name__}",
                ),
            )
            continue
        if response is not None:
            _write_response(out_stream, response)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if "--self-check" in args or "self-check" in args:
        print(json.dumps(self_check(), ensure_ascii=False, sort_keys=True))
        return 0
    if "--version" in args:
        print(f"{SERVER_NAME} {__version__}")
        return 0
    try:
        return serve_stdio()
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
