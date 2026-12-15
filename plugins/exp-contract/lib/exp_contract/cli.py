"""exp-contract 统一 CLI 入口（退出码严格区分 0/1/2）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import canonical as canonical_mod
from . import env_profile as env_mod
from . import guards as guards_mod
from . import prereg as prereg_mod
from . import run_ctx as run_ctx_mod
from . import run_id as run_id_mod
from . import swanlab_gate as sync_mod
from .guards import (
    ExpContractError,
    PreconditionError,
    UsageError,
    ValidationError,
    atomic_write_json,
    canonical_json_sha256,
    redact_absolute_paths,
    redact_text,
    sha256_file,
)
from .run_ctx import resolve_exp_root


def _emit(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _parse_json_value(text: str, *, label: str) -> Any:
    raw = text.strip()
    if raw.startswith("@"):
        path = Path(raw[1:])
        if not path.is_file():
            raise UsageError(f"{label} 文件不存在: {path.name}")
        raw = path.read_text(encoding="utf-8-sig")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise UsageError(f"{label} 不是合法 JSON: {exc.msg}") from exc


def _add_exp_root(parser: argparse.ArgumentParser, *, top: bool = False) -> None:
    dest = "global_exp_root" if top else "exp_root"
    parser.add_argument("--exp-root", dest=dest, default=None, help="目标实验仓库根目录")


def _resolve_parser_exp_root(args: argparse.Namespace) -> Path:
    explicit = getattr(args, "exp_root", None) or getattr(args, "global_exp_root", None)
    return resolve_exp_root(explicit)


# ---------------------------------------------------------------------------
# 子命令实现
# ---------------------------------------------------------------------------


def _cmd_prereg_validate(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if not path.is_file():
        raise PreconditionError("预注册文件不存在", code="PREREG_MISSING")
    data = prereg_mod.load_prereg(path)
    prereg_mod.check_schema_version(data)
    slug_dir = path.parent.parent.name if path.parent.parent.name else None
    version_dir = path.parent.name
    if not prereg_mod.PREREG_VERSION_RE.fullmatch(version_dir):
        slug_dir = None
        version_dir = ""
    issues = prereg_mod.validate_prereg_data(
        data, exp_slug_dir=slug_dir if slug_dir not in {"", "prereg"} else None, version_dir=version_dir or None
    )
    prereg_sha = prereg_mod.prereg_sha256_data(data)
    _emit(
        {
            "ok": not issues,
            "prereg_sha256": prereg_sha,
            "issues": issues,
        }
    )
    return 0 if not issues else 1


def _cmd_prereg_precheck(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    report, report_path = prereg_mod.run_precheck(
        exp_root,
        Path(args.prereg),
        node_id=args.node_id,
    )
    payload = dict(report)
    if report_path is not None:
        payload["report_path"] = report_path.relative_to(exp_root).as_posix()
    _emit(payload)
    return 0 if report.get("passed") else 1


def _cmd_prereg_freeze(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    record = prereg_mod.freeze_prereg(
        exp_root,
        Path(args.prereg),
        level=args.level,
        frozen_by=args.frozen_by,
        tag=args.tag,
    )
    _emit({"ok": True, "frozen": record})
    return 0


def _cmd_prereg_upgrade(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = prereg_mod.upgrade_prereg(
        exp_root,
        Path(args.prereg),
        new_version=args.to,
        author_alias=args.author_alias,
    )
    _emit({"ok": True, **result})
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = run_ctx_mod.create_run(
        exp_root,
        Path(args.prereg),
        kind=args.kind,
        node_id=args.node_id,
        project=args.project,
        tags=args.tag or [],
        seed=args.seed,
        parent_run_id=args.parent_run_id,
        params_override=args.param or [],
    )
    _emit(result)
    return 0


def _cmd_resume(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = run_ctx_mod.prepare_resume(
        exp_root,
        args.run_id,
        stage=args.stage,
        segment_key=args.segment_key,
        recover=args.recover,
    )
    _emit(result)
    return 0


def _cmd_checkpoint(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = run_ctx_mod.record_checkpoint(
        exp_root,
        args.run_id,
        stage=args.stage,
        segment_key=args.segment_key,
        rows_file=args.rows_file,
        identity_column=args.identity_column,
    )
    _emit(result)
    return 0


def _cmd_gate(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    metrics = _parse_json_value(args.metrics, label="metrics") if args.metrics else {}
    if not isinstance(metrics, dict):
        raise UsageError("metrics 必须为 JSON 对象")
    guard_context = (
        _parse_json_value(args.guard_context, label="guard-context") if args.guard_context else {}
    )
    if not isinstance(guard_context, dict):
        raise UsageError("guard-context 必须为 JSON 对象")
    result = run_ctx_mod.evaluate_and_apply_gates(
        exp_root,
        args.run_id,
        stage=args.stage,
        metrics=metrics,
        guard_context=guard_context,
    )
    _emit(result)
    return 0 if result.get("ok") else 1


def _cmd_finish(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    metrics = _parse_json_value(args.metrics, label="metrics") if args.metrics else None
    result = run_ctx_mod.finish_run(
        exp_root,
        args.run_id,
        status=args.status,
        metrics_summary=metrics if isinstance(metrics, Mapping) else None,
        error_redacted=args.error,
    )
    _emit(result)
    return 0


def _cmd_manifest_finalize(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    state = run_ctx_mod.load_run_state(exp_root, args.run_id)
    output_dir = state["output_dir"]
    prereg = state["prereg"]
    files: list[str] = []
    expected_rows_total = 0
    for item in prereg.get("expected_artifacts") or []:
        if not isinstance(item, Mapping) or not item.get("path"):
            continue
        relative = str(item["path"]).replace("\\", "/")
        if (output_dir / relative).is_file():
            files.append(relative)
        if isinstance(item.get("rows"), int):
            expected_rows_total += item["rows"]
    if not files:
        raise ValidationError("没有可写入 manifest 的预期产物", code="ARTIFACTS_MISSING")
    evaluation_sha = state["projection"].get("evaluation_sha256")
    eval_file = output_dir / "evaluation.json"
    if not evaluation_sha and eval_file.is_file():
        try:
            evaluation_sha = json.loads(eval_file.read_text(encoding="utf-8-sig")).get(
                "evaluation_sha256"
            )
        except (OSError, json.JSONDecodeError):
            evaluation_sha = None
    guard_report = exp_root / "guards" / "reports" / f"{args.run_id}-guard.json"
    guard_sha = None
    if guard_report.is_file():
        try:
            guard_sha = json.loads(guard_report.read_text(encoding="utf-8-sig")).get("sha256")
        except (OSError, json.JSONDecodeError):
            guard_sha = None
    manifest = guards_mod.build_manifest(
        output_dir,
        run_id=args.run_id,
        run_kind=state["run_kind"],
        files=files,
        expected_totals={"rows": expected_rows_total},
        evaluation_sha256=evaluation_sha,
        guard_report_sha256=guard_sha,
        finalized=True,
    )
    target = output_dir / "manifest.json"
    atomic_write_json(target, manifest)
    _emit({"ok": True, "manifest_path": target.relative_to(exp_root).as_posix(), "manifest": manifest})
    return 0


def _cmd_void(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = run_ctx_mod.void_run(
        exp_root,
        args.run_id,
        reason=args.reason,
        actor_alias=args.actor,
    )
    _emit(result)
    return 0


def _collect_replay_results(exp_root: Path, snapshot: Mapping[str, Any]) -> dict[str, Any]:
    replay_results: dict[str, Any] = {}
    for entry in snapshot.get("entries") or []:
        if not isinstance(entry, Mapping):
            continue
        target_run = str(entry.get("run_id") or "")
        if not target_run:
            continue
        try:
            _, cand_output, _ = run_ctx_mod.find_run_dir(exp_root, target_run)
        except PreconditionError:
            continue
        for filename in ("replay_result.json", "evaluation.json"):
            candidate = cand_output / filename
            if candidate.is_file():
                try:
                    payload = json.loads(candidate.read_text(encoding="utf-8-sig"))
                except (OSError, json.JSONDecodeError):
                    continue
                if isinstance(payload, Mapping) and isinstance(payload.get("metrics"), Mapping):
                    replay_results[target_run] = payload
                break
    return replay_results


def _cmd_verify(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    decision_pack = args.decision_pack
    if args.run_id:
        result = run_ctx_mod.verify_run(
            exp_root,
            args.run_id,
            decision_pack=decision_pack,
            include_index=args.index,
            level=args.level,
            write_report=not args.no_report,
            update_ledger=not args.no_ledger,
            replay=args.replay,
        )
        _emit(result)
        return 0 if result.get("ok") else 1
    if decision_pack:
        pack_path = Path(decision_pack)
        if not pack_path.is_absolute() and (exp_root / decision_pack).exists():
            pack_path = exp_root / decision_pack
        if not pack_path.is_file():
            raise PreconditionError("判定书数字包不存在", code="DECISION_PACK_MISSING")
        pack = json.loads(pack_path.read_text(encoding="utf-8-sig"))
        if not isinstance(pack, dict):
            raise ValidationError("判定书数字包顶层必须为对象")
        version = pack.get("snapshot_version")
        try:
            bundle = canonical_mod.get_canonical(exp_root, version if isinstance(version, str) else None)
        except PreconditionError as exc:
            if exc.code == "CANONICAL_MISSING":
                raise
            raise
        replay_results = _collect_replay_results(exp_root, bundle["snapshot"])
        result = guards_mod.verify_decision_pack(pack, bundle["snapshot"], replay_results=replay_results)
        result["snapshot_version"] = bundle["version"]
        result["snapshot_sha256"] = bundle["snapshot_sha256"]
        _emit(result)
        return 0 if result.get("ok") else 1
    if args.index:
        result = run_ctx_mod.verify_index(exp_root, repair=False)
        _emit(result)
        return 0 if result.get("ok") else 1
    raise UsageError("verify 需要 --run-id、--decision-pack 或 --index 之一")


def _cmd_eval(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    replay_value = args.replay
    replay_flag = False
    run_id = args.run_id
    if replay_value is not None:
        replay_flag = True
        if isinstance(replay_value, str) and replay_value:
            run_id = replay_value
    if not run_id:
        raise UsageError("eval 需要 --run-id <run_id> 或 --replay <run_id>")
    if args.atomic and not replay_flag:
        # 普通评测同样使用 .tmp 原子落盘；--atomic 保留为显式声明。
        pass
    result = run_ctx_mod.run_evaluation(
        exp_root,
        run_id,
        replay=replay_flag,
        atomic=bool(args.atomic or replay_flag),
    )
    _emit(result)
    return 0


def _cmd_canonical_promote(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    bindings_path = Path(args.bindings) if args.bindings else None
    if bindings_path is not None and not bindings_path.is_absolute():
        candidate = exp_root / bindings_path
        if candidate.exists():
            bindings_path = candidate
    paper_anchor = None
    if args.paper_anchor:
        parsed = _parse_json_value(args.paper_anchor, label="paper-anchor")
        if not isinstance(parsed, dict):
            raise UsageError("paper-anchor 必须为 JSON 对象")
        paper_anchor = parsed
    result = canonical_mod.promote(
        exp_root,
        stage=args.stage,
        bindings_path=bindings_path,
        actor_alias=args.actor_alias,
        paper_anchor=paper_anchor,
        retract=args.retract or [],
        expected_event_seq=args.expected_event_seq,
    )
    payload = {
        "ok": True,
        "version": result["version"],
        "snapshot_path": result["snapshot_path"],
        "snapshot_sha256": result["snapshot_sha256"],
        "pointer": result["pointer"],
        "idempotent": result.get("idempotent", False),
    }
    _emit(payload)
    return 0


def _cmd_canonical_retract(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = canonical_mod.retract_run(
        exp_root,
        run_id=args.run_id,
        reason=args.reason,
        stage=args.stage,
        actor_alias=args.actor_alias,
    )
    _emit(
        {
            "ok": True,
            "version": result["version"],
            "snapshot_path": result["snapshot_path"],
            "snapshot_sha256": result["snapshot_sha256"],
            "pointer": result["pointer"],
        }
    )
    return 0


def _cmd_canonical_show(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = canonical_mod.get_canonical(exp_root, args.version)
    if args.short:
        _emit(
            {
                "version": result["version"],
                "snapshot_sha256": result["snapshot_sha256"],
                "pointer": result["pointer"],
                "verified": result["verified"],
            }
        )
    else:
        payload = {
            "pointer": result["pointer"],
            "version": result["version"],
            "snapshot_sha256": result["snapshot_sha256"],
            "verified": result["verified"],
            "snapshot": result["snapshot"],
        }
        _emit(payload)
    return 0


def _cmd_canonical_diff(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = canonical_mod.diff_canonical(exp_root, args.from_version, args.to_version)
    _emit(result)
    return 0


def _cmd_canonical_verify(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = canonical_mod.verify_canonical(exp_root)
    _emit(result)
    return 0 if result.get("ok") else 1


def _cmd_sync_prepare(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = sync_mod.prepare_sync(
        exp_root,
        run_ids=args.run_id or None,
        include_ineligible=args.include_ineligible,
        expires_hours=args.expires_hours,
    )
    _emit(result)
    return 0


def _cmd_sync_approve(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = sync_mod.approve_sync(
        exp_root,
        args.plan_id,
        approver_alias=args.approver,
    )
    _emit(result)
    return 0


def _cmd_sync_execute(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = sync_mod.execute_sync(
        exp_root,
        args.plan_id,
        timeout_seconds=args.timeout,
    )
    _emit(result)
    return int(result.get("exit_code", 0 if result.get("ok") else 1))


def _cmd_sync_status(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    plans = sorted(sync_mod.plans_dir(exp_root).glob("syncplan-*.json"))
    approvals = sorted(sync_mod.approvals_dir(exp_root).glob("syncplan-*.json"))
    receipts = sync_mod.read_receipts(exp_root)
    _emit(
        {
            "ok": True,
            "plans": len(plans),
            "approvals": len(approvals),
            "pending_approvals": sync_mod.pending_plan_count(exp_root),
            "receipts": len(receipts),
            "last_receipts": receipts[-5:],
        }
    )
    return 0


def _cmd_env_capture(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    node_id = run_id_mod.resolve_node_id(args.node_id)
    schema_path = Path(args.schema) if args.schema else exp_root / "env.schema.yaml"
    if schema_path.is_file():
        schema = env_mod.load_env_schema(schema_path)
    else:
        schema = env_mod.DEFAULT_ENV_SCHEMA
    profile = env_mod.collect_env_profile(exp_root, node_id, schema=schema)
    path, digest = env_mod.write_env_profile(exp_root, profile, write_sha_sidecar=not args.no_sidecar)
    _emit(
        {
            "ok": True,
            "node_id": node_id,
            "profile_path": path.relative_to(exp_root).as_posix(),
            "env_profile_sha256": digest,
            "profile": profile,
        }
    )
    return 0


def _cmd_env_show(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    profile, digest, path = env_mod.load_env_profile(
        exp_root,
        args.node_id,
        captured_at_utc=args.captured_at,
        sha256=args.sha256,
    )
    _emit(
        {
            "ok": True,
            "node_id": args.node_id,
            "profile_path": path.relative_to(exp_root).as_posix(),
            "env_profile_sha256": digest,
            "profile": profile,
        }
    )
    return 0


def _cmd_guard_pins(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = guards_mod.verify_guard_pins(exp_root)
    _emit(result)
    return 0 if result.get("ok") else 1


def _cmd_guard_check(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    metrics = (
        _parse_json_value(args.metrics, label="metrics") if args.metrics else None
    )
    if metrics is not None and not isinstance(metrics, dict):
        raise UsageError("metrics 必须为 JSON 对象")
    pins = guards_mod.verify_guard_pins(exp_root)
    anchor_results: list[dict[str, Any]] = []
    errors: list[str] = []
    run_id = args.run_id
    if run_id:
        state = run_ctx_mod.load_run_state(exp_root, run_id)
        prereg = state["prereg"]
        output_dir = state["output_dir"]
        anchors = guards_mod.load_anchor_sources(prereg)
        eval_metrics: dict[str, Any] = {}
        evaluation_file = output_dir / "evaluation.json"
        if evaluation_file.is_file():
            try:
                eval_metrics = json.loads(evaluation_file.read_text(encoding="utf-8-sig")).get("metrics") or {}
            except (OSError, json.JSONDecodeError):
                eval_metrics = {}
        effective_metrics = dict(eval_metrics)
        if metrics:
            effective_metrics.update(metrics)
        artifact_sha = args.artifact_sha256
        if not artifact_sha:
            expected = prereg.get("expected_artifacts") or []
            for item in expected:
                if isinstance(item, Mapping) and item.get("path"):
                    candidate = output_dir / str(item["path"])
                    if candidate.is_file():
                        artifact_sha = sha256_file(candidate)
                        break
        for anchor in anchors:
            if anchor.anchor_run_id != run_id:
                anchor_results.append(
                    {
                        "anchor_run_id": anchor.anchor_run_id,
                        "checked": False,
                        "reason": "锚点属于其他运行",
                    }
                )
                continue
            checks = anchor.check(
                artifact_sha256=artifact_sha,
                metric_value=effective_metrics.get(anchor.metric) if anchor.metric else None,
            )
            passed = all(item.passed for item in checks)
            anchor_results.append(
                {
                    "anchor_run_id": anchor.anchor_run_id,
                    "checked": True,
                    "passed": passed,
                    "results": [item.to_dict() for item in checks],
                }
            )
            if not passed:
                errors.append(f"锚点复现守卫失败: {anchor.anchor_run_id}")
    if not pins.get("ok"):
        errors.extend(pins.get("errors") or [])
    report = {
        "schema_version": 1,
        "run_id": run_id,
        "ok": not errors,
        "guard_pins": pins,
        "anchors": anchor_results,
        "errors": errors,
    }
    report["sha256"] = canonical_json_sha256(
        {key: value for key, value in report.items() if key != "sha256"}
    )
    if run_id:
        reports_dir = exp_root / "guards" / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        report_path = reports_dir / f"{run_id}-guard.json"
        atomic_write_json(report_path, report)
        report["report_path"] = report_path.relative_to(exp_root).as_posix()
    _emit(report)
    return 0 if report["ok"] else 1


def _cmd_guard_pin(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    tolerance = None
    if args.tolerance:
        tolerance = _parse_json_value(args.tolerance, label="tolerance")
        if not isinstance(tolerance, dict):
            raise UsageError("tolerance 必须为 JSON 对象")
    expected_value: Any = args.expected
    if args.expected is not None:
        try:
            expected_value = json.loads(args.expected)
        except json.JSONDecodeError:
            expected_value = args.expected
    run_id = args.anchor_run_id or args.run_id
    if not run_id:
        raise UsageError("guard pin 需要 --run-id 或 --anchor-run-id")
    artifact_sha = None
    split_sha = None
    dedup_sha = None
    if args.run_id:
        state = run_ctx_mod.load_run_state(exp_root, args.run_id)
        prereg = state["prereg"]
        if args.artifact:
            target = state["output_dir"] / args.artifact
            if not target.is_file():
                raise PreconditionError("锚点产物不存在", code="ARTIFACT_MISSING")
            artifact_sha = sha256_file(target)
        for binding_key, kind in (("split_manifest", "split"), ("dedup_report", "dedup")):
            ref = prereg.get(binding_key)
            path_value = ref if isinstance(ref, str) else ref.get("path") if isinstance(ref, Mapping) else None
            if isinstance(path_value, str) and path_value:
                candidate = Path(path_value)
                if not candidate.is_absolute():
                    candidate = exp_root / candidate
                if candidate.is_file():
                    if kind == "split":
                        split_sha = sha256_file(candidate)
                    else:
                        dedup_sha = sha256_file(candidate)
    pin = guards_mod.append_guard_pin(
        exp_root,
        {
            "anchor_run_id": run_id,
            "artifact_sha256": artifact_sha,
            "metric": args.metric,
            "expected": expected_value,
            "tolerance": tolerance or {"mode": "bitwise", "abs_tol": 0.0, "rel_tol": 0.0},
            "split_manifest_sha256": split_sha,
            "dedup_report_sha256": dedup_sha,
            "pin_id": args.pin_id,
        },
    )
    _emit({"ok": True, "pin": pin})
    return 0


def _cmd_merge(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = run_ctx_mod.merge_inbox(exp_root, Path(args.inbox))
    _emit(result)
    return 0


def _cmd_ledger_list(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    data = run_ctx_mod.read_index_events(exp_root)
    runs = run_ctx_mod.project_runs(data["events"])
    items: list[dict[str, Any]] = []
    for run_id, state in runs.items():
        clean = {key: value for key, value in state.items() if key not in {"events"}}
        items.append(clean)
    filters = (
        ("project", args.project),
        ("exp_slug", args.exp_slug),
        ("node_id", args.node_id),
        ("run_kind", args.run_kind),
        ("status", args.status),
    )
    for field, expected in filters:
        if expected is not None:
            items = [item for item in items if item.get(field) == expected]
    if args.tag:
        items = [item for item in items if args.tag in (item.get("tags") or [])]
    if args.since:
        items = [item for item in items if str(item.get("last_event_ts_utc") or "") >= args.since]
    if args.until:
        items = [item for item in items if str(item.get("last_event_ts_utc") or "") <= args.until]
    items.sort(key=lambda item: str(item.get("last_event_ts_utc") or ""), reverse=True)
    total = len(items)
    start = 0
    if args.cursor:
        try:
            start = int(args.cursor)
        except ValueError as exc:
            raise UsageError("cursor 必须为整数偏移") from exc
    limit = max(1, min(int(args.limit), 200))
    page = items[start : start + limit]
    next_cursor = str(start + limit) if start + limit < total else None
    _emit({"ok": True, "items": page, "next_cursor": next_cursor, "total_estimated": total})
    return 0


def _cmd_ledger_show(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    state = run_ctx_mod.load_run_state(exp_root, args.run_id)
    payload = {
        "ok": True,
        "run_record": state["run_record"],
        "projection": state["projection"],
        "frozen": state["frozen"],
        "void_marker": state["void_marker"]["name"] if state.get("void_marker") else None,
        "index_issues": state["index_issues"],
    }
    _emit(payload)
    return 0


def _cmd_ledger_verify_index(args: argparse.Namespace) -> int:
    exp_root = _resolve_parser_exp_root(args)
    result = run_ctx_mod.verify_index(exp_root, repair=args.repair)
    _emit(result)
    return 0 if result.get("ok") else 1


# ---------------------------------------------------------------------------
# 解析器构建
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="exp-contract",
        description="科研实验契约、台账、预注册、权威索引与 SwanLab 人工审批同步 CLI",
    )
    _add_exp_root(parser, top=True)
    sub = parser.add_subparsers(dest="command", required=True)

    # prereg -----------------------------------------------------------------
    prereg_parser = sub.add_parser("prereg", help="预注册校验、预检、冻结与版本升级")
    prereg_sub = prereg_parser.add_subparsers(dest="prereg_command", required=True)
    p_validate = prereg_sub.add_parser("validate", help="校验 prereg.json 结构与内容")
    _add_exp_root(p_validate)
    p_validate.add_argument("--path", required=True)
    p_validate.set_defaults(func=_cmd_prereg_validate)

    p_precheck = prereg_sub.add_parser("precheck", help="执行预求解准入、MD5 与切分查重预检")
    _add_exp_root(p_precheck)
    p_precheck.add_argument("--prereg", required=True)
    p_precheck.add_argument("--node-id", default=None)
    p_precheck.set_defaults(func=_cmd_prereg_precheck)

    p_freeze = prereg_sub.add_parser("freeze", help="校验 precheck、干净树与签名 Tag 并冻结")
    _add_exp_root(p_freeze)
    p_freeze.add_argument("--prereg", required=True)
    p_freeze.add_argument("--level", default="official", choices=["official", "smoke", "quick"])
    p_freeze.add_argument("--frozen-by", default="x-dc")
    p_freeze.add_argument("--tag", default=None)
    p_freeze.set_defaults(func=_cmd_prereg_freeze)

    p_upgrade = prereg_sub.add_parser("upgrade", help="创建下一版本预注册（v2 升级）")
    _add_exp_root(p_upgrade)
    p_upgrade.add_argument("--prereg", required=True)
    p_upgrade.add_argument("--to", default=None)
    p_upgrade.add_argument("--author-alias", default=None)
    p_upgrade.set_defaults(func=_cmd_prereg_upgrade)

    # 顶层 precheck 快捷命令 ----------------------------------------------------
    p_pre = sub.add_parser("precheck", help="预注册预检（同 prereg precheck）")
    _add_exp_root(p_pre)
    p_pre.add_argument("--prereg", required=True)
    p_pre.add_argument("--node-id", default=None)
    p_pre.set_defaults(func=_cmd_prereg_precheck)

    # run --------------------------------------------------------------------
    p_run = sub.add_parser("run", help="创建运行（run_created/run_started）")
    _add_exp_root(p_run)
    p_run.add_argument("--prereg", required=True, help="prereg.frozen.json 或版本目录")
    p_run.add_argument("--kind", default="official", choices=list(run_ctx_mod.RUN_KINDS))
    p_run.add_argument("--node-id", default=None)
    p_run.add_argument("--project", default=None)
    p_run.add_argument("--seed", type=int, default=None)
    p_run.add_argument("--tag", action="append", default=[])
    p_run.add_argument("--parent-run-id", default=None)
    p_run.add_argument("--param", action="append", default=[], help="运行时参数 KEY=VALUE；冻结字段禁止覆盖")
    p_run.set_defaults(func=_cmd_run)

    # resume / checkpoint ----------------------------------------------------
    p_resume = sub.add_parser("resume", help="按复合键校验检查点并继续运行")
    _add_exp_root(p_resume)
    p_resume.add_argument("--run-id", required=True)
    p_resume.add_argument("--stage", default=None)
    p_resume.add_argument("--segment-key", default=None)
    p_resume.add_argument("--recover", action="store_true", help="截断到最后一个已确认检查点偏移")
    p_resume.set_defaults(func=_cmd_resume)

    p_ckpt = sub.add_parser("checkpoint", help="记录逐行落盘检查点")
    _add_exp_root(p_ckpt)
    p_ckpt.add_argument("--run-id", required=True)
    p_ckpt.add_argument("--stage", required=True)
    p_ckpt.add_argument("--segment-key", required=True)
    p_ckpt.add_argument("--rows-file", default=None)
    p_ckpt.add_argument("--identity-column", default=None)
    p_ckpt.set_defaults(func=_cmd_checkpoint)

    p_gate = sub.add_parser("gate", help="机械求值阶段门禁与止损")
    _add_exp_root(p_gate)
    p_gate.add_argument("--run-id", required=True)
    p_gate.add_argument("--stage", default=None)
    p_gate.add_argument("--metrics", default=None, help="JSON 对象或 @文件路径")
    p_gate.add_argument("--guard-context", default=None)
    p_gate.set_defaults(func=_cmd_gate)

    p_finish = sub.add_parser("finish", help="写入运行终态事件")
    _add_exp_root(p_finish)
    p_finish.add_argument("--run-id", required=True)
    p_finish.add_argument("--status", default="succeeded", choices=["succeeded", "failed", "stopped"])
    p_finish.add_argument("--metrics", default=None)
    p_finish.add_argument("--error", default=None)
    p_finish.set_defaults(func=_cmd_finish)

    p_manifest = sub.add_parser("manifest", help="产物清单操作")
    manifest_sub = p_manifest.add_subparsers(dest="manifest_command", required=True)
    p_final = manifest_sub.add_parser("finalize", help="生成已最终化的 outputs manifest.json")
    _add_exp_root(p_final)
    p_final.add_argument("--run-id", required=True)
    p_final.set_defaults(func=_cmd_manifest_finalize)

    p_void = sub.add_parser("void", help="显式作废运行（写不可变 RUN.voided-<UTC>.json）")
    _add_exp_root(p_void)
    p_void.add_argument("--run-id", required=True)
    p_void.add_argument("--reason", required=True)
    p_void.add_argument("--actor", default="x-dc")
    p_void.set_defaults(func=_cmd_void)

    # verify -----------------------------------------------------------------
    p_verify = sub.add_parser("verify", help="产物对账、守卫、数字包回查与索引校验")
    _add_exp_root(p_verify)
    p_verify.add_argument("--run-id", default=None)
    p_verify.add_argument("--decision-pack", default=None)
    p_verify.add_argument("--index", action="store_true")
    p_verify.add_argument("--level", default=None, choices=["official", "submission"])
    p_verify.add_argument("--replay", action="store_true")
    p_verify.add_argument("--no-report", action="store_true")
    p_verify.add_argument("--no-ledger", action="store_true")
    p_verify.set_defaults(func=_cmd_verify)

    # eval -------------------------------------------------------------------
    p_eval = sub.add_parser("eval", help="统一评测与离线复算（--replay <run_id> --atomic）")
    _add_exp_root(p_eval)
    p_eval.add_argument("--run-id", default=None)
    p_eval.add_argument("--replay", nargs="?", const="", default=None, help="离线复算，可带 run_id")
    p_eval.add_argument("--atomic", action="store_true")
    p_eval.set_defaults(func=_cmd_eval)

    # canonical --------------------------------------------------------------
    p_canon = sub.add_parser("canonical", help="权威索引 CANONICAL 指针、快照与事件流")
    canon_sub = p_canon.add_subparsers(dest="canonical_command", required=True)
    p_promote = canon_sub.add_parser("promote", help="CAS 晋升不可变快照")
    _add_exp_root(p_promote)
    p_promote.add_argument("--stage", required=True)
    p_promote.add_argument("--bindings", default=None)
    p_promote.add_argument("--actor-alias", default="x-dc")
    p_promote.add_argument("--expected-event-seq", type=int, default=None)
    p_promote.add_argument("--retract", action="append", default=[], help="run_id:reason")
    p_promote.add_argument("--paper-anchor", default=None)
    p_promote.set_defaults(func=_cmd_canonical_promote)

    p_retract = canon_sub.add_parser("retract", help="在新快照中标记 retracted")
    _add_exp_root(p_retract)
    p_retract.add_argument("--run-id", required=True)
    p_retract.add_argument("--reason", required=True)
    p_retract.add_argument("--stage", default="revision")
    p_retract.add_argument("--actor-alias", default="x-dc")
    p_retract.set_defaults(func=_cmd_canonical_retract)

    p_show = canon_sub.add_parser("show", help="读取 CANONICAL 指针与快照")
    _add_exp_root(p_show)
    p_show.add_argument("--version", default=None)
    p_show.add_argument("--short", action="store_true")
    p_show.set_defaults(func=_cmd_canonical_show)

    p_diff = canon_sub.add_parser("diff", help="对比两个快照版本")
    _add_exp_root(p_diff)
    p_diff.add_argument("--from", dest="from_version", required=True)
    p_diff.add_argument("--to", dest="to_version", required=True)
    p_diff.set_defaults(func=_cmd_canonical_diff)

    p_cverify = canon_sub.add_parser("verify", help="校验指针、快照哈希、事件链与同步解耦")
    _add_exp_root(p_cverify)
    p_cverify.set_defaults(func=_cmd_canonical_verify)

    # sync -------------------------------------------------------------------
    p_sync = sub.add_parser("sync", help="SwanLab 离线与人工审批同步")
    sync_sub = p_sync.add_subparsers(dest="sync_command", required=True)
    p_sprepare = sync_sub.add_parser("prepare", help="生成待同步计划（无网络）")
    _add_exp_root(p_sprepare)
    p_sprepare.add_argument("--run-id", action="append", default=[])
    p_sprepare.add_argument("--include-ineligible", action="store_true")
    p_sprepare.add_argument("--expires-hours", type=float, default=None)
    p_sprepare.set_defaults(func=_cmd_sync_prepare)

    p_sapprove = sync_sub.add_parser("approve", help="用户手工审批同步计划（Agent 不得调用）")
    _add_exp_root(p_sapprove)
    p_sapprove.add_argument("plan_id")
    p_sapprove.add_argument("--approver", required=True)
    p_sapprove.set_defaults(func=_cmd_sync_approve)

    p_sexec = sync_sub.add_parser("execute", help="校验审批后调用 SwanLab 同步")
    _add_exp_root(p_sexec)
    p_sexec.add_argument("plan_id")
    p_sexec.add_argument("--timeout", type=float, default=sync_mod.DEFAULT_SWANLAB_TIMEOUT)
    p_sexec.set_defaults(func=_cmd_sync_execute)

    p_sstatus = sync_sub.add_parser("status", help="同步计划/审批/回执汇总")
    _add_exp_root(p_sstatus)
    p_sstatus.set_defaults(func=_cmd_sync_status)

    # env --------------------------------------------------------------------
    p_env = sub.add_parser("env", help="环境画像采集与查询")
    env_sub = p_env.add_subparsers(dest="env_command", required=True)
    p_ecapture = env_sub.add_parser("capture", help="按白名单采集并写入脱敏环境画像")
    _add_exp_root(p_ecapture)
    p_ecapture.add_argument("--node-id", default=None)
    p_ecapture.add_argument("--schema", default=None)
    p_ecapture.add_argument("--no-sidecar", action="store_true")
    p_ecapture.set_defaults(func=_cmd_env_capture)

    p_eshow = env_sub.add_parser("show", help="读取并校验节点环境画像")
    _add_exp_root(p_eshow)
    p_eshow.add_argument("--node-id", required=True)
    p_eshow.add_argument("--captured-at", default=None)
    p_eshow.add_argument("--sha256", default=None)
    p_eshow.set_defaults(func=_cmd_env_show)

    # guard ------------------------------------------------------------------
    p_guard = sub.add_parser("guard", help="锚点复现守卫与历史守卫钉")
    guard_sub = p_guard.add_subparsers(dest="guard_command", required=True)
    p_gcheck = guard_sub.add_parser("check", help="校验守卫钉链与锚点复现")
    _add_exp_root(p_gcheck)
    p_gcheck.add_argument("--run-id", default=None)
    p_gcheck.add_argument("--metrics", default=None)
    p_gcheck.add_argument("--artifact-sha256", default=None)
    p_gcheck.set_defaults(func=_cmd_guard_check)

    p_gpin = guard_sub.add_parser("pin", help="追加不可变历史守卫钉")
    _add_exp_root(p_gpin)
    p_gpin.add_argument("--run-id", default=None)
    p_gpin.add_argument("--anchor-run-id", default=None)
    p_gpin.add_argument("--artifact", default=None)
    p_gpin.add_argument("--metric", default=None)
    p_gpin.add_argument("--expected", default=None)
    p_gpin.add_argument("--tolerance", default=None)
    p_gpin.add_argument("--pin-id", default=None)
    p_gpin.set_defaults(func=_cmd_guard_pin)

    p_gpins = guard_sub.add_parser("pins", help="校验 guard_pins.jsonl 哈希链")
    _add_exp_root(p_gpins)
    p_gpins.set_defaults(func=_cmd_guard_pins)

    # merge ------------------------------------------------------------------
    p_merge = sub.add_parser("merge", help="合并多机离线 inbox")
    _add_exp_root(p_merge)
    p_merge.add_argument("--inbox", required=True)
    p_merge.set_defaults(func=_cmd_merge)

    # ledger -----------------------------------------------------------------
    p_ledger = sub.add_parser("ledger", help="只读台账查询与索引校验（MCP 回退）")
    ledger_sub = p_ledger.add_subparsers(dest="ledger_command", required=True)
    p_lshow = ledger_sub.add_parser("show", help="读取单次运行运行记录与投影")
    _add_exp_root(p_lshow)
    p_lshow.add_argument("--run-id", required=True)
    p_lshow.set_defaults(func=_cmd_ledger_show)

    p_llist = ledger_sub.add_parser("list", help="投影查询运行台账")
    _add_exp_root(p_llist)
    p_llist.add_argument("--project", default=None)
    p_llist.add_argument("--exp-slug", default=None)
    p_llist.add_argument("--node-id", default=None)
    p_llist.add_argument("--run-kind", default=None)
    p_llist.add_argument("--status", default=None)
    p_llist.add_argument("--tag", default=None)
    p_llist.add_argument("--since", default=None)
    p_llist.add_argument("--until", default=None)
    p_llist.add_argument("--cursor", default=None)
    p_llist.add_argument("--limit", type=int, default=50)
    p_llist.set_defaults(func=_cmd_ledger_list)

    p_lverify = ledger_sub.add_parser("verify-index", help="校验/恢复 runs/index.jsonl 与归档")
    _add_exp_root(p_lverify)
    p_lverify.add_argument("--repair", action="store_true")
    p_lverify.set_defaults(func=_cmd_ledger_verify_index)

    return parser


def _error_payload(exc: ExpContractError) -> dict[str, Any]:
    message = redact_text(redact_absolute_paths(str(exc)))
    payload: dict[str, Any] = {
        "ok": False,
        "error": {"code": getattr(exc, "code", exc.__class__.__name__), "message": message},
        "exit_code": exc.exit_code,
    }
    if getattr(exc, "details", None) is not None:
        payload["error"]["details"] = exc.details
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        code = exc.code
        if code in (0, None):
            return 0
        return 2
    try:
        return int(args.func(args))
    except ExpContractError as exc:
        _emit(_error_payload(exc))
        return exc.exit_code
    except SystemExit as exc:
        code = exc.code
        if code in (0, None):
            return 0
        return 2
    except (OSError, ValueError) as exc:
        payload = {
            "ok": False,
            "error": {
                "code": exc.__class__.__name__,
                "message": redact_text(redact_absolute_paths(str(exc))),
            },
            "exit_code": 2,
        }
        _emit(payload)
        return 2
    except Exception as exc:  # noqa: BLE001 - CLI 退出码严格限定为 0/1/2
        code = getattr(exc, "exit_code", 2)
        exit_code = code if code in (1, 2) else 2
        payload = {
            "ok": False,
            "error": {
                "code": getattr(exc, "code", exc.__class__.__name__),
                "message": redact_text(redact_absolute_paths(str(exc))),
            },
            "exit_code": exit_code,
        }
        _emit(payload)
        return exit_code


if __name__ == "__main__":
    sys.exit(main())
