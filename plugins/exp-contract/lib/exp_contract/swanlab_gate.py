"""SwanLab 默认离线与人工审批同步链路。

默认所有运行以 ``mode="offline"`` 记录，离线目录位于
``outputs/<run_kind>/<run_id>/swanlab_offline/``。同步严格分为
``prepare``（无网络、不读密钥）→ ``approve``（仅用户手工）→ ``execute``（校验审批后调用 SwanLab）。
同步状态与回执与 ``CANONICAL`` 完全解耦。
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .env_profile import SecretProvider
from .guards import (
    PreconditionError,
    UsageError,
    ValidationError,
    atomic_write_json,
    atomic_write_text,
    canonical_json_bytes,
    canonical_json_sha256,
    find_secret_findings,
    fsync_directory,
    redact_absolute_paths,
    redact_text,
    scan_object_for_secrets,
    sha256_bytes,
    sha256_file,
)
from . import run_ctx

SYNC_DIRNAME = "sync"
PLANS_DIRNAME = "plans"
APPROVALS_DIRNAME = "approvals"
RECEIPTS_FILENAME = "receipts.jsonl"
RECEIPTS_MIRROR_FILENAME = "sync_receipts.jsonl"
OFFLINE_DIRNAME = "swanlab_offline"
OFFLINE_CONFIG_FILENAME = "offline_config.json"
PLAN_ID_RE = re.compile(r"^syncplan-\d{8}T\d{6}Z-[0-9a-f]{8}$")
DEFAULT_PLAN_TTL_HOURS = 24.0
DEFAULT_SWANLAB_TIMEOUT = 600.0
TEXT_SCAN_SUFFIXES = {".json", ".jsonl", ".txt", ".log", ".yaml", ".yml", ".md", ".csv"}
MAX_SCAN_FILE_BYTES = 2 * 1024 * 1024
DEFAULT_MODE = "offline"


def _now(moment: datetime | None = None) -> datetime:
    moment = moment or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _iso(moment: datetime | None = None) -> str:
    return _now(moment).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: Any) -> datetime | None:
    if not isinstance(text, str) or not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
        except ValueError:
            return None


def sync_dir(exp_root: Path) -> Path:
    return Path(exp_root) / SYNC_DIRNAME


def plans_dir(exp_root: Path) -> Path:
    return sync_dir(exp_root) / PLANS_DIRNAME


def approvals_dir(exp_root: Path) -> Path:
    return sync_dir(exp_root) / APPROVALS_DIRNAME


def receipts_path(exp_root: Path) -> Path:
    return sync_dir(exp_root) / RECEIPTS_FILENAME


def receipts_mirror_path(exp_root: Path) -> Path:
    return sync_dir(exp_root) / RECEIPTS_MIRROR_FILENAME


def default_mode() -> str:
    """SwanLab 运行时固定默认离线模式。"""
    return DEFAULT_MODE


def prepare_offline_dir(output_dir: Path) -> Path:
    """创建离线日志目录并写入 mode=offline 元数据；不读取任何密钥。"""
    offline_dir = Path(output_dir) / OFFLINE_DIRNAME
    offline_dir.mkdir(parents=True, exist_ok=True)
    config_path = offline_dir / OFFLINE_CONFIG_FILENAME
    if not config_path.exists():
        atomic_write_json(
            config_path,
            {
                "schema_version": 1,
                "mode": DEFAULT_MODE,
                "api_key_required": False,
                "created_at_utc": _iso(),
            },
        )
    return offline_dir


def offline_dir_for_run(exp_root: Path, run_id: str) -> Path:
    _, output_dir, _ = run_ctx.find_run_dir(exp_root, run_id)
    return output_dir / OFFLINE_DIRNAME


def _offline_stats(offline_dir: Path) -> dict[str, Any]:
    if not offline_dir.is_dir():
        return {"exists": False, "size_bytes": 0, "checksum": None, "files": []}
    files: list[dict[str, Any]] = []
    total = 0
    for path in sorted(offline_dir.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(offline_dir).as_posix()
        size = path.stat().st_size
        total += size
        files.append({"path": relative, "size": size, "sha256": sha256_file(path)})
    checksum = canonical_json_sha256({"files": files})
    return {"exists": True, "size_bytes": total, "checksum": checksum, "files": files}


def _scan_offline_dir(offline_dir: Path) -> dict[str, Any]:
    """扫描离线目录中的文本文件与计划元数据中的明文秘密；只记录类别计数。"""
    categories: dict[str, int] = {}
    scanned = 0
    if offline_dir.is_dir():
        for path in sorted(offline_dir.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in TEXT_SCAN_SUFFIXES:
                continue
            try:
                if path.stat().st_size > MAX_SCAN_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            scanned += 1
            for finding in find_secret_findings(text, path=path.name):
                categories[finding.category] = categories.get(finding.category, 0) + 1
    return {"files_scanned": scanned, "categories": categories, "hits": sum(categories.values())}


def _evaluate_eligibility(
    projection: Mapping[str, Any],
    run_record: Mapping[str, Any],
    *,
    offline_exists: bool,
    secret_hits: int,
) -> list[str]:
    reasons: list[str] = []
    status = projection.get("status") or run_record.get("status")
    run_kind = projection.get("run_kind") or run_record.get("run_kind")
    if status == "voided" or projection.get("void_marker"):
        reasons.append("voided")
    if run_kind in {"smoke", "quick", "deprecated"}:
        reasons.append(f"run_kind:{run_kind}")
    if projection.get("git_dirty") is True or run_record.get("git_dirty") is True:
        reasons.append("git_dirty")
    if projection.get("git_untracked_count") not in (0, None):
        reasons.append("git_untracked")
    if not offline_exists:
        reasons.append("offline_dir_missing")
    if secret_hits > 0:
        reasons.append("secret_pattern_detected")
    return reasons


def prepare_sync(
    exp_root: Path,
    *,
    run_ids: list[str] | None = None,
    include_ineligible: bool = False,
    expires_hours: float | None = None,
    now: datetime | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """生成待同步计划（无网络、不读取密钥）；默认排除不合格运行。"""
    exp_root = Path(exp_root)
    moment = _now(now)
    cfg = dict(config or run_ctx.load_contract_config(exp_root))
    ttl_hours = (
        float(expires_hours)
        if expires_hours is not None
        else float(cfg.get("sync_plan_ttl_hours") or DEFAULT_PLAN_TTL_HOURS)
    )
    index_data = run_ctx.read_index_events(exp_root)
    projections = run_ctx.project_runs(index_data["events"])
    if run_ids:
        selected_ids = list(run_ids)
        for run_id in selected_ids:
            if run_id not in projections:
                # 尝试加载 run_record 兜底。
                state = run_ctx.load_run_state(exp_root, run_id)
                projections[run_id] = state["projection"]
    else:
        selected_ids = sorted(projections.keys())

    plan_runs: list[dict[str, Any]] = []
    warnings: list[str] = []
    secret_summary: dict[str, int] = {}
    total_scanned = 0
    for run_id in selected_ids:
        projection = projections.get(run_id)
        if projection is None:
            continue
        if projection.get("sync_status") == "synced":
            continue
        try:
            run_dir, output_dir, run_kind = run_ctx.find_run_dir(exp_root, run_id)
            record_path = run_dir / "run_record.json"
            run_record = (
                json.loads(record_path.read_text(encoding="utf-8-sig"))
                if record_path.is_file()
                else {}
            )
        except (PreconditionError, OSError, json.JSONDecodeError):
            warnings.append(f"运行 {run_id} 无法读取运行记录，跳过")
            continue
        offline_dir = output_dir / OFFLINE_DIRNAME
        stats = _offline_stats(offline_dir)
        scan = _scan_offline_dir(offline_dir)
        total_scanned += scan["files_scanned"]
        for category, count in scan["categories"].items():
            secret_summary[category] = secret_summary.get(category, 0) + count
        meta_findings = scan_object_for_secrets(
            {
                "metrics_summary": projection.get("metrics_summary"),
                "tags": projection.get("tags"),
                "exp_slug": projection.get("exp_slug"),
                "node_id": projection.get("node_id"),
            }
        )
        if meta_findings:
            categories = sorted({finding.category for finding in meta_findings})
            for category in categories:
                secret_summary[category] = secret_summary.get(category, 0) + 1
        total_hits = scan["hits"] + len(meta_findings)
        eligibility_reasons = _evaluate_eligibility(
            projection,
            run_record,
            offline_exists=bool(stats["exists"]),
            secret_hits=total_hits,
        )
        eligible = not eligibility_reasons
        if not eligible and not include_ineligible:
            continue
        plan_runs.append(
            {
                "run_id": run_id,
                "node_id": projection.get("node_id") or run_record.get("node_id"),
                "exp_slug": projection.get("exp_slug") or run_record.get("exp_slug"),
                "run_kind": projection.get("run_kind") or run_record.get("run_kind") or run_kind,
                "status": projection.get("status") or run_record.get("status"),
                "git_dirty": projection.get("git_dirty", run_record.get("git_dirty")),
                "git_untracked_count": projection.get(
                    "git_untracked_count", run_record.get("git_untracked_count")
                ),
                "metrics_summary": projection.get("metrics_summary") or {},
                "tags": projection.get("tags") or run_record.get("tags") or [],
                "offline_dir": offline_dir.relative_to(exp_root).as_posix(),
                "size_bytes": stats["size_bytes"],
                "checksum": stats["checksum"],
                "eligible": eligible,
                "reasons": eligibility_reasons,
            }
        )

    if not plan_runs:
        plan_runs = []
    now_dt = moment
    expires_dt = now_dt + timedelta(hours=max(0.01, ttl_hours))
    plan_id = f"syncplan-{now_dt.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"
    project_name = cfg.get("project")
    if not project_name:
        for item in plan_runs:
            run_id = item["run_id"]
            proj = projections.get(run_id, {}).get("project")
            if proj:
                project_name = proj
                break
    plan_payload: dict[str, Any] = {
        "schema_version": 1,
        "plan_id": plan_id,
        "created_at_utc": _iso(now_dt),
        "expires_at_utc": _iso(expires_dt),
        "project": project_name,
        "workspace": cfg.get("project"),
        "runs": plan_runs,
        "scan_summary": {
            "secret_pattern_hits": sum(secret_summary.values()),
            "secret_categories": secret_summary,
            "offline_files_scanned": total_scanned,
        },
        "include_ineligible": bool(include_ineligible),
    }
    plan_sha = canonical_json_sha256(
        {key: value for key, value in plan_payload.items() if key != "plan_sha256"}
    )
    plan = {**plan_payload, "plan_sha256": plan_sha}
    plans_dir(exp_root).mkdir(parents=True, exist_ok=True)
    plan_path = plans_dir(exp_root) / f"{plan_id}.json"
    atomic_write_json(plan_path, plan)
    # 兼容简短指针镜像：sync/sync_plan.json 总是指向最近一次生成的计划。
    atomic_write_json(sync_dir(exp_root) / "sync_plan.json", plan)
    if os.name == "posix":
        try:
            os.chmod(plan_path, 0o600)
            os.chmod(sync_dir(exp_root) / "sync_plan.json", 0o600)
        except OSError:
            pass

    node_id = run_ctx.run_id_mod.resolve_node_id()
    for item in plan_runs:
        if not item.get("eligible"):
            continue
        current = projections.get(item["run_id"], {})
        event = run_ctx.new_event("sync_requested", node_id=str(current.get("node_id") or node_id))
        event.update(
            {
                "run_id": item["run_id"],
                "node_id": current.get("node_id"),
                "exp_slug": item.get("exp_slug"),
                "run_kind": item.get("run_kind"),
                "status": current.get("status"),
                "sync_status": "prepared",
                "plan_id": plan_id,
                "plan_sha256": plan_sha,
            }
        )
        run_ctx.append_index_event(exp_root, event, config=cfg)
    return {
        "ok": True,
        "plan_id": plan_id,
        "plan_path": plan_path.relative_to(exp_root).as_posix(),
        "plan": plan,
        "plan_sha256": plan_sha,
        "warnings": warnings,
        "eligible_count": sum(1 for item in plan_runs if item.get("eligible")),
        "ineligible_count": sum(1 for item in plan_runs if not item.get("eligible")),
    }


def _compute_plan_sha(plan: Mapping[str, Any]) -> str:
    return canonical_json_sha256(
        {key: value for key, value in plan.items() if key != "plan_sha256"}
    )


def _load_plan(exp_root: Path, plan_id: str) -> tuple[dict[str, Any], Path]:
    if not isinstance(plan_id, str) or not PLAN_ID_RE.fullmatch(plan_id):
        raise PreconditionError(f"非法 plan_id: {plan_id}", code="PLAN_ID_INVALID")
    path = plans_dir(exp_root) / f"{plan_id}.json"
    if not path.is_file():
        raise PreconditionError(f"同步计划不存在: {plan_id}", code="PLAN_MISSING")
    try:
        plan = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("同步计划无法解析") from exc
    if not isinstance(plan, dict):
        raise ValidationError("同步计划顶层必须为对象")
    return plan, path


def _compute_approval_sha(approval: Mapping[str, Any]) -> str:
    return canonical_json_sha256(
        {key: value for key, value in approval.items() if key != "approval_sha256"}
    )


def _check_plan_integrity(plan: Mapping[str, Any]) -> None:
    declared = plan.get("plan_sha256")
    computed = _compute_plan_sha(plan)
    if not isinstance(declared, str) or declared.lower() != computed:
        raise ValidationError(
            "同步计划 plan_sha256 不一致（计划文件被篡改）", code="PLAN_HASH_MISMATCH"
        )


def _check_plan_permissions(plan_path: Path) -> None:
    if plan_path.is_symlink():
        raise ValidationError("同步计划不得为符号链接", code="PLAN_PERMISSIONS")
    if os.name == "posix":
        mode = plan_path.stat().st_mode & 0o777
        if mode & 0o022:
            raise ValidationError(
                "同步计划文件权限过宽（组/其他用户可写）", code="PLAN_PERMISSIONS"
            )


def approve_sync(
    exp_root: Path,
    plan_id: str,
    *,
    approver_alias: str = "x-dc",
    now: datetime | None = None,
) -> dict[str, Any]:
    """用户手工审批：校验 plan_sha256、文件权限与过期时间，写一次性审批记录。"""
    exp_root = Path(exp_root)
    moment = _now(now)
    if not isinstance(approver_alias, str) or not approver_alias.strip():
        raise UsageError("必须提供审批人别名")
    plan, plan_path = _load_plan(exp_root, plan_id)
    _check_plan_integrity(plan)
    _check_plan_permissions(plan_path)
    plan_expires = _parse_iso(plan.get("expires_at_utc"))
    if plan_expires is not None and plan_expires <= moment:
        raise ValidationError("同步计划已过期，请重新 prepare", code="PLAN_EXPIRED")
    approval_path = approvals_dir(exp_root) / f"{plan_id}.json"
    if approval_path.exists():
        raise PreconditionError("该计划已存在审批记录（一次性审批）", code="ALREADY_APPROVED")
    ttl_hours = float(plan.get("expires_hours") or DEFAULT_PLAN_TTL_HOURS)
    expires_at = plan_expires or (moment + timedelta(hours=ttl_hours))
    if expires_at <= moment:
        raise ValidationError("同步计划已过期，无法审批", code="PLAN_EXPIRED")
    approval_payload: dict[str, Any] = {
        "schema_version": 1,
        "plan_id": plan_id,
        "plan_sha256": plan["plan_sha256"],
        "approver_alias": approver_alias.strip(),
        "approved_at_utc": _iso(moment),
        "expires_at_utc": _iso(expires_at),
        "approval_nonce": secrets.token_hex(16),
    }
    approval_sha = _compute_approval_sha(approval_payload)
    approval = {**approval_payload, "approval_sha256": approval_sha}
    approvals_dir(exp_root).mkdir(parents=True, exist_ok=True)
    atomic_write_json(approval_path, approval)
    if os.name == "posix":
        try:
            os.chmod(approval_path, 0o600)
        except OSError:
            pass
    cfg = run_ctx.load_contract_config(exp_root)
    for item in plan.get("runs") or []:
        if not isinstance(item, Mapping) or not item.get("eligible"):
            continue
        run_id = str(item.get("run_id"))
        try:
            state = run_ctx.load_run_state(exp_root, run_id)
            projection = state["projection"]
            node_id = str(projection.get("node_id") or "local")
            event = run_ctx.new_event("sync_approved", node_id=node_id)
            event.update(
                {
                    "run_id": run_id,
                    "node_id": projection.get("node_id"),
                    "exp_slug": projection.get("exp_slug"),
                    "run_kind": projection.get("run_kind"),
                    "status": projection.get("status"),
                    "sync_status": "approved",
                    "plan_id": plan_id,
                    "plan_sha256": plan["plan_sha256"],
                }
            )
            run_ctx.append_index_event(exp_root, event, config=cfg)
        except PreconditionError:
            continue
    return {
        "ok": True,
        "plan_id": plan_id,
        "approval_path": approval_path.relative_to(exp_root).as_posix(),
        "approval": approval,
        "approval_sha256": approval_sha,
    }


def _load_approval(exp_root: Path, plan_id: str) -> tuple[dict[str, Any], Path]:
    path = approvals_dir(exp_root) / f"{plan_id}.json"
    if not path.is_file():
        raise PreconditionError(
            "缺少人工审批记录，请由用户在本机终端执行 sync approve", code="APPROVAL_MISSING"
        )
    try:
        approval = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("审批记录无法解析") from exc
    if not isinstance(approval, dict):
        raise ValidationError("审批记录顶层必须为对象")
    return approval, path


def verify_sync_approval(
    plan: Mapping[str, Any], approval: Mapping[str, Any], *, now: datetime | None = None
) -> None:
    moment = _now(now)
    if approval.get("plan_id") != plan.get("plan_id"):
        raise ValidationError("审批记录的 plan_id 与计划不一致", code="APPROVAL_MISMATCH")
    if str(approval.get("plan_sha256") or "").lower() != str(plan.get("plan_sha256") or "").lower():
        raise ValidationError("审批记录的 plan_sha256 与计划不一致", code="APPROVAL_MISMATCH")
    if approval.get("approval_sha256") != _compute_approval_sha(approval):
        raise ValidationError("审批记录 approval_sha256 被篡改", code="APPROVAL_TAMPERED")
    expires_at = _parse_iso(approval.get("expires_at_utc"))
    if expires_at is None or expires_at <= moment:
        raise ValidationError("同步审批已过期", code="APPROVAL_EXPIRED")
    plan_expires = _parse_iso(plan.get("expires_at_utc"))
    if plan_expires is not None and plan_expires <= moment:
        raise ValidationError("同步计划已过期", code="PLAN_EXPIRED")


def _append_receipt(exp_root: Path, receipt: Mapping[str, Any]) -> None:
    sync_dir(exp_root).mkdir(parents=True, exist_ok=True)
    line = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    with run_ctx.file_lock(
        sync_dir(exp_root) / ".receipts.lock",
        purpose="sync_receipt",
        node_id=str(receipt.get("node_id") or "local"),
    ):
        for path in (receipts_path(exp_root), receipts_mirror_path(exp_root)):
            with path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line + "\n")
                stream.flush()
                os.fsync(stream.fileno())
    fsync_directory(sync_dir(exp_root))


def read_receipts(exp_root: Path) -> list[dict[str, Any]]:
    path = receipts_path(exp_root)
    if not path.is_file():
        return []
    receipts: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        if not raw.strip():
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            receipts.append(payload)
    return receipts


def _redacted_error(stderr: str, stdout: str, extra: str = "") -> str:
    text = "\n".join(part for part in (extra, stderr, stdout) if part).strip()
    text = redact_text(text)
    text = redact_absolute_paths(text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines)[:800]


def _extract_remote_url(stdout: str) -> str | None:
    match = re.search(r"https?://[^\s\"'<>]+", stdout or "")
    if not match:
        return None
    raw = match.group(0)
    try:
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(raw)
        host = parts.hostname or ""
        if not host:
            return None
        netloc = host + (f":{parts.port}" if parts.port else "")
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    except ValueError:
        return None


def _classify_failure(returncode: int, stderr: str, stdout: str) -> str:
    combined = f"{stderr}\n{stdout}".lower()
    policy_markers = (
        "auth",
        "401",
        "403",
        "forbidden",
        "unauthorized",
        "permission",
        "policy",
        "invalid",
        "rejected",
        "quota",
        "too many",
    )
    if any(marker in combined for marker in policy_markers):
        return "failed_policy"
    return "failed_network"


def _build_swanlab_command(
    exp_root: Path, offline_dir: Path, config: Mapping[str, Any]
) -> list[str]:
    configured = config.get("swanlab_command")
    if isinstance(configured, str) and configured.strip():
        parts = shlex.split(configured, posix=(os.name != "nt"))
        return [*parts, str(offline_dir)]
    if (Path(exp_root) / "pyproject.toml").is_file() and shutil.which("uv"):
        return [
            shutil.which("uv") or "uv",
            "run",
            "--project",
            str(exp_root),
            "python",
            "-m",
            "swanlab",
            "sync",
            str(offline_dir),
        ]
    return [sys.executable, "-m", "swanlab", "sync", str(offline_dir)]


def _default_runner(
    command: list[str],
    env: Mapping[str, str],
    cwd: Path,
    timeout: float,
) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            command,
            env=dict(env),
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        return 124, "", f"timeout after {timeout}s: {exc.__class__.__name__}"
    except OSError as exc:
        return 127, "", f"exec error: {exc.__class__.__name__}"
    stdout = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else str(proc.stdout or "")
    stderr = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else str(proc.stderr or "")
    return proc.returncode, stdout, stderr


def execute_sync(
    exp_root: Path,
    plan_id: str,
    *,
    now: datetime | None = None,
    runner: Callable[[list[str], Mapping[str, str], Path, float], tuple[int, str, str]] | None = None,
    secret_provider: SecretProvider | None = None,
    config: Mapping[str, Any] | None = None,
    timeout_seconds: float = DEFAULT_SWANLAB_TIMEOUT,
) -> dict[str, Any]:
    """校验审批后逐运行调用 SwanLab 同步，追加回执并更新台账投影。"""
    exp_root = Path(exp_root)
    cfg = dict(config or run_ctx.load_contract_config(exp_root))
    plan, plan_path = _load_plan(exp_root, plan_id)
    _check_plan_integrity(plan)
    approval, approval_path = _load_approval(exp_root, plan_id)
    verify_sync_approval(plan, approval, now=now)
    approval_sha = str(approval.get("approval_sha256"))
    receipts = read_receipts(exp_root)
    synced_by_plan = {
        str(item.get("run_id"))
        for item in receipts
        if item.get("plan_id") == plan_id and item.get("status") == "synced"
    }
    pending_runs = [
        item
        for item in plan.get("runs") or []
        if isinstance(item, Mapping) and str(item.get("run_id")) not in synced_by_plan
    ]
    if not pending_runs:
        if synced_by_plan:
            raise PreconditionError(
                "该同步计划已全部执行完成，拒绝重复执行", code="ALREADY_EXECUTED"
            )
        return {
            "ok": True,
            "plan_id": plan_id,
            "plan_sha256": plan["plan_sha256"],
            "approval_sha256": approval_sha,
            "already_synced": True,
            "receipts": [],
            "synced_count": 0,
            "failed_count": 0,
            "exit_code": 0,
        }
    needs_secret = any(bool(item.get("eligible")) for item in pending_runs)
    provider = secret_provider or SecretProvider()
    api_key = provider.get("SWANLAB_API_KEY") if needs_secret else None
    if needs_secret and not api_key:
        raise PreconditionError(
            "SWANLAB_API_KEY 不可用（Keychain 与本机独立 secrets 文件均不可用），同步失败关闭",
            code="SECRET_UNAVAILABLE",
        )
    base_env = dict(os.environ)
    if api_key:
        base_env["SWANLAB_API_KEY"] = api_key
    run_func = runner or _default_runner
    new_receipts: list[dict[str, Any]] = []
    synced_count = 0
    failed_count = 0
    for item in pending_runs:
        run_id = str(item.get("run_id"))
        started = _now(now)
        receipt_id = f"rcpt-{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"
        receipt: dict[str, Any] = {
            "schema_version": 1,
            "receipt_id": receipt_id,
            "plan_id": plan_id,
            "approval_sha256": approval_sha,
            "run_id": run_id,
            "node_id": item.get("node_id"),
            "status": "synced",
            "started_at_utc": _iso(started),
            "finished_at_utc": _iso(started),
            "remote_url": None,
            "error_redacted": None,
        }
        if not item.get("eligible"):
            receipt["status"] = "failed_policy"
            receipt["error_redacted"] = "ineligible: " + ",".join(item.get("reasons") or [])
            receipt["finished_at_utc"] = _iso()
        else:
            offline_rel = item.get("offline_dir")
            offline_dir = exp_root / str(offline_rel) if offline_rel else offline_dir_for_run(exp_root, run_id)
            if not offline_dir.is_dir():
                receipt["status"] = "failed_policy"
                receipt["error_redacted"] = "offline_dir_missing"
                receipt["finished_at_utc"] = _iso()
            else:
                command = _build_swanlab_command(exp_root, offline_dir, cfg)
                try:
                    returncode, stdout, stderr = run_func(
                        command, base_env, exp_root, float(timeout_seconds)
                    )
                except Exception as exc:  # noqa: BLE001 - 单条失败不阻断其余条目
                    returncode, stdout, stderr = 1, "", f"runner_error: {exc.__class__.__name__}"
                finished = _now(now)
                receipt["finished_at_utc"] = _iso(finished)
                if int(returncode) == 0:
                    receipt["status"] = "synced"
                    receipt["remote_url"] = _extract_remote_url(stdout)
                else:
                    receipt["status"] = _classify_failure(int(returncode), stderr, stdout)
                    receipt["error_redacted"] = _redacted_error(
                        stderr, stdout, extra=f"exit={returncode}"
                    )
        _append_receipt(exp_root, receipt)
        new_receipts.append(receipt)
        if receipt["status"] == "synced":
            synced_count += 1
            event_type = "sync_completed"
        else:
            failed_count += 1
            event_type = "sync_failed"
        try:
            state = run_ctx.load_run_state(exp_root, run_id)
            projection = state["projection"]
            node_id = str(projection.get("node_id") or item.get("node_id") or "local")
            event = run_ctx.new_event(event_type, node_id=node_id)
            event.update(
                {
                    "run_id": run_id,
                    "node_id": projection.get("node_id"),
                    "exp_slug": projection.get("exp_slug"),
                    "run_kind": projection.get("run_kind"),
                    "status": projection.get("status"),
                    "sync_status": receipt["status"],
                    "sync_receipt_id": receipt_id,
                    "plan_id": plan_id,
                    "plan_sha256": plan["plan_sha256"],
                    "error_redacted": receipt.get("error_redacted"),
                }
            )
            run_ctx.append_index_event(exp_root, event, config=cfg)
        except PreconditionError:
            pass
    exit_code = 0 if failed_count == 0 else 1
    return {
        "ok": failed_count == 0,
        "plan_id": plan_id,
        "plan_sha256": plan["plan_sha256"],
        "approval_sha256": approval_sha,
        "approval_path": approval_path.relative_to(exp_root).as_posix(),
        "plan_path": plan_path.relative_to(exp_root).as_posix(),
        "receipts": new_receipts,
        "synced_count": synced_count,
        "failed_count": failed_count,
        "exit_code": exit_code,
    }


def pending_plan_count(exp_root: Path) -> int:
    """待人工审批的计划数量（供 SessionStart/Stop Hook 只读探测）。"""
    directory = plans_dir(exp_root)
    if not directory.is_dir():
        return 0
    count = 0
    for plan_path in sorted(directory.glob("syncplan-*.json")):
        approval_path = approvals_dir(exp_root) / plan_path.name
        if not approval_path.exists():
            count += 1
    return count


# 常用别名，与 CLI 子命令语义一致。
sync_prepare = prepare_sync
sync_approve = approve_sync
sync_execute = execute_sync
