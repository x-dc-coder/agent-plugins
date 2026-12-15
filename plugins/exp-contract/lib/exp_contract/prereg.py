"""预注册清单：校验、预检、冻结、签名 Tag 锚定与版本升级。"""

from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .guards import (
    CANONICALIZATION_NAME,
    HASH_MD5_RE,
    HASH_SHA256_RE,
    PreconditionError,
    ValidationError,
    atomic_write_json,
    canonical_bytes_sha256,
    canonical_json_sha256,
    collect_git_state,
    git_blob_sha256,
    sha256_file,
    verify_dataset_checksums,
    verify_split_no_leakage,
    verify_signed_tag,
)
from .run_id import EXP_SLUG_RE, validate_exp_slug

SUPPORTED_SCHEMA_MAJOR = 1
PREREG_FROZEN_FILENAME = "prereg.frozen.json"
PRECHECK_REPORT_FILENAME = "admission_report.json"
PREREG_VERSION_RE = re.compile(r"^v([1-9]\d*)$")
LEVELS = {"official", "smoke", "quick"}
SPLIT_STRATEGIES = {"entity", "time", "group"}

REQUIRED_FIELDS = (
    "schema_version",
    "exp_slug",
    "prereg_version",
    "title",
    "hypothesis",
    "primary_metric",
    "metrics",
    "params",
    "datasets",
    "admission",
    "gates",
    "stop_loss",
    "row_identity",
    "expected_artifacts",
    "author_alias",
    "created_at_utc",
)


def _now_iso(moment: datetime | None = None) -> str:
    moment = moment or datetime.now(timezone.utc)
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _resolve_relative(exp_root: Path, relative: str) -> Path:
    target = Path(relative)
    if target.is_absolute():
        return target
    return Path(exp_root) / target


def _relative_display(path: Path, exp_root: Path) -> str:
    try:
        return path.resolve().relative_to(Path(exp_root).resolve()).as_posix()
    except ValueError:
        return path.name


def _layout_context(exp_root: Path, path: Path) -> tuple[str | None, str | None]:
    """推导 prereg/<exp_slug>/<version>/ 目录约束；非标准路径不强制目录名匹配。"""
    try:
        parts = path.resolve().relative_to(Path(exp_root).resolve()).parts
    except ValueError:
        parts = ()
    if len(parts) >= 3 and parts[-3] == "prereg":
        slug_dir = parts[-2]
        version_dir = parts[-1]
        return slug_dir, version_dir
    parent_name = path.parent.name
    if PREREG_VERSION_RE.fullmatch(parent_name):
        return None, parent_name
    return None, None


def check_schema_version(data: Mapping[str, Any]) -> None:
    version = data.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version != SUPPORTED_SCHEMA_MAJOR:
        raise PreconditionError(
            f"不支持的预注册 schema_version: {version!r}（仅支持 {SUPPORTED_SCHEMA_MAJOR}）",
            code="SCHEMA_VERSION_UNSUPPORTED",
        )


def load_prereg(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        raise PreconditionError(f"预注册文件不存在: {path.name}", code="PREREG_MISSING")
    try:
        data = json.loads(path.read_bytes().decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError(f"预注册文件不是合法 JSON: {exc.__class__.__name__}") from exc
    if not isinstance(data, dict):
        raise ValidationError("预注册顶层必须为 JSON 对象")
    return data


def prereg_sha256_data(data: Mapping[str, Any]) -> str:
    return canonical_json_sha256(dict(data))


def prereg_sha256_path(path: Path) -> str:
    return canonical_bytes_sha256(Path(path).read_bytes())


def validate_prereg_data(data: Any, *, exp_slug_dir: str | None = None, version_dir: str | None = None) -> list[str]:
    """返回预注册内容违规列表；不包含 schema 版本不兼容（由调用方 exit 2）。"""
    issues: list[str] = []
    if not isinstance(data, dict):
        return ["预注册顶层必须为对象"]
    for field_name in REQUIRED_FIELDS:
        if field_name not in data:
            issues.append(f"缺少必填字段: {field_name}")
    schema_version = data.get("schema_version")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool):
        issues.append("schema_version 必须为整数")

    exp_slug = data.get("exp_slug")
    if not isinstance(exp_slug, str) or not EXP_SLUG_RE.fullmatch(exp_slug):
        issues.append("exp_slug 必须匹配 ^[a-z0-9][a-z0-9-]{0,31}$")
    elif exp_slug_dir is not None and exp_slug != exp_slug_dir:
        issues.append("exp_slug 与目录名不一致")
    prereg_version = data.get("prereg_version")
    if not isinstance(prereg_version, str) or not PREREG_VERSION_RE.fullmatch(prereg_version):
        issues.append("prereg_version 必须形如 v1、v2")
    elif version_dir is not None and prereg_version != version_dir:
        issues.append("prereg_version 与目录名不一致")

    for field_name in ("title", "hypothesis", "primary_metric", "author_alias", "created_at_utc"):
        value = data.get(field_name)
        if field_name in data and (not isinstance(value, str) or not value.strip()):
            issues.append(f"{field_name} 必须为非空字符串")

    metrics = data.get("metrics")
    metric_names: list[str] = []
    if "metrics" in data and (not isinstance(metrics, list) or not metrics):
        issues.append("metrics 必须为非空数组")
    elif isinstance(metrics, list):
        for index, metric in enumerate(metrics):
            if not isinstance(metric, dict):
                issues.append(f"metrics[{index}] 必须为对象")
                continue
            name = metric.get("name")
            if not isinstance(name, str) or not name.strip():
                issues.append(f"metrics[{index}] 缺少 name")
            else:
                metric_names.append(name)
            if len(metric_names) != len(set(metric_names)):
                issues.append("metrics 存在重复名称")
            if "direction" not in metric:
                issues.append(f"metrics[{index}] 缺少 direction")
            if "aggregation" not in metric:
                issues.append(f"metrics[{index}] 缺少 aggregation")
            if "metric_spec_version" not in metric:
                issues.append(f"metrics[{index}] 缺少 metric_spec_version")
    primary_metric = data.get("primary_metric")
    if metric_names and isinstance(primary_metric, str) and primary_metric not in metric_names:
        issues.append("primary_metric 未在 metrics 中声明")

    if "params" in data and not isinstance(data.get("params"), dict):
        issues.append("params 必须为对象")

    datasets = data.get("datasets")
    if "datasets" in data and (not isinstance(datasets, list) or not datasets):
        issues.append("datasets 必须为非空数组")
    elif isinstance(datasets, list):
        seen_ids: set[str] = set()
        for index, dataset in enumerate(datasets):
            if not isinstance(dataset, dict):
                issues.append(f"datasets[{index}] 必须为对象")
                continue
            dataset_id = dataset.get("id")
            if not isinstance(dataset_id, str) or not dataset_id.strip():
                issues.append(f"datasets[{index}] 缺少 id")
            elif dataset_id in seen_ids:
                issues.append(f"datasets 存在重复 id: {dataset_id}")
            else:
                seen_ids.add(dataset_id)
            md5_value = dataset.get("original_md5")
            if not isinstance(md5_value, str) or not HASH_MD5_RE.fullmatch(md5_value.lower()):
                issues.append(f"datasets[{index}] original_md5 必须为 32 位十六进制")
            sha_value = dataset.get("sha256")
            if not isinstance(sha_value, str) or not HASH_SHA256_RE.fullmatch(sha_value.lower()):
                issues.append(f"datasets[{index}] sha256 必须为 64 位十六进制")
            if "split" not in dataset or not dataset.get("split"):
                issues.append(f"datasets[{index}] 缺少 split 策略")
            elif isinstance(dataset.get("split"), dict):
                strategy = dataset["split"].get("strategy")
                if strategy is not None and strategy not in SPLIT_STRATEGIES:
                    issues.append(f"datasets[{index}] split.strategy 必须为 entity/time/group")
            elif isinstance(dataset.get("split"), str):
                if dataset["split"] not in SPLIT_STRATEGIES:
                    issues.append(f"datasets[{index}] split 必须为 entity/time/group")
            path_value = dataset.get("path") or dataset.get("original_path") or dataset.get("file")
            if not isinstance(path_value, str) or not path_value.strip():
                issues.append(f"datasets[{index}] 缺少路径标识")

    admission = data.get("admission")
    if "admission" in data:
        issues.extend(validate_admission(admission))

    gates = data.get("gates")
    if "gates" in data:
        if not isinstance(gates, list):
            issues.append("gates 必须为数组")
        else:
            seen_gate_ids: set[str] = set()
            for index, gate in enumerate(gates):
                if not isinstance(gate, dict):
                    issues.append(f"gates[{index}] 必须为对象")
                    continue
                gate_id = gate.get("id")
                if not isinstance(gate_id, str) or not gate_id.strip():
                    issues.append(f"gates[{index}] 缺少 id")
                elif gate_id in seen_gate_ids:
                    issues.append(f"gates 存在重复 id: {gate_id}")
                else:
                    seen_gate_ids.add(gate_id)
                if not any(key in gate for key in ("when", "condition", "expr", "expression")):
                    issues.append(f"gates[{index}] 缺少条件表达式（when/condition/expr）")
                on_fail = gate.get("on_fail", "stop")
                if on_fail not in {"stop", "void", "continue"}:
                    issues.append(f"gates[{index}] on_fail 必须为 stop/void/continue")

    stop_loss = data.get("stop_loss")
    if "stop_loss" in data and not isinstance(stop_loss, dict):
        issues.append("stop_loss 必须为对象")

    row_identity = data.get("row_identity")
    if "row_identity" in data:
        if not isinstance(row_identity, dict):
            issues.append("row_identity 必须为对象")
        else:
            column = row_identity.get("column")
            if not isinstance(column, str) or not column.strip():
                issues.append("row_identity.column 必须为非空字符串")
            if row_identity.get("unique", True) is not True and row_identity.get("unique") is not False:
                issues.append("row_identity.unique 必须为布尔值")

    expected_artifacts = data.get("expected_artifacts")
    if "expected_artifacts" in data:
        if not isinstance(expected_artifacts, list) or not expected_artifacts:
            issues.append("expected_artifacts 必须为非空数组")
        else:
            seen_paths: set[str] = set()
            for index, artifact in enumerate(expected_artifacts):
                if not isinstance(artifact, dict):
                    issues.append(f"expected_artifacts[{index}] 必须为对象")
                    continue
                artifact_path = artifact.get("path")
                if not isinstance(artifact_path, str) or not artifact_path.strip():
                    issues.append(f"expected_artifacts[{index}] 缺少 path")
                    continue
                normalized = artifact_path.replace("\\", "/")
                if normalized.startswith("/") or re.match(r"^[A-Za-z]:/", normalized) or ".." in normalized.split("/"):
                    issues.append(f"expected_artifacts[{index}] path 必须为实验内相对路径")
                if normalized in seen_paths:
                    issues.append(f"expected_artifacts 存在重复路径: {normalized}")
                seen_paths.add(normalized)
                if "rows" in artifact and (
                    not isinstance(artifact["rows"], int)
                    or isinstance(artifact["rows"], bool)
                    or artifact["rows"] < 0
                ):
                    issues.append(f"expected_artifacts[{index}] rows 必须为非负整数")
    if "guards" in data and data.get("guards") is not None and not isinstance(data.get("guards"), dict):
        issues.append("guards 必须为对象")
    return issues


def validate_admission(admission: Any) -> list[str]:
    issues: list[str] = []
    if not isinstance(admission, dict):
        return ["admission 必须为对象"]
    result = admission.get("result")
    if result not in {"pass", "fail"}:
        issues.append("admission.result 必须为 pass 或 fail")
    elif result == "fail":
        issues.append("预求解准入失败: admission.result=fail")
    comparability = admission.get("comparability")
    if not isinstance(comparability, (dict, list)):
        issues.append("admission.comparability 必须为对象或数组")
    elif isinstance(comparability, dict):
        for key, value in comparability.items():
            if value is False:
                issues.append(f"可比性矩阵不一致: {key}")
            elif isinstance(value, str) and value.lower() in {"fail", "mismatch", "incomparable", "false"}:
                issues.append(f"可比性矩阵不一致: {key}")
            elif isinstance(value, dict) and value.get("comparable") is False:
                issues.append(f"可比性矩阵不一致: {key}")
    elif isinstance(comparability, list):
        for index, item in enumerate(comparability):
            if isinstance(item, dict) and item.get("comparable") is False:
                issues.append(f"可比性矩阵第 {index} 项不可比")
            if isinstance(item, str) and item.lower() in {"fail", "mismatch"}:
                issues.append(f"可比性矩阵第 {index} 项不可比")
    power = admission.get("power")
    if not isinstance(power, dict):
        issues.append("admission.power 必须为对象")
    else:
        sesoi = power.get("sesoi")
        if not _is_number(sesoi) or float(sesoi) <= 0:
            issues.append("admission.power.sesoi 必须为正数")
        alpha = power.get("alpha")
        if not _is_number(alpha) or not (0 < float(alpha) < 1):
            issues.append("admission.power.alpha 必须在 (0, 1) 之间")
        target_power = power.get("power", power.get("target_power"))
        if not _is_number(target_power) or not (0 < float(target_power) < 1):
            issues.append("admission.power.power 必须在 (0, 1) 之间")
        n_min = power.get("n_min")
        if not isinstance(n_min, int) or isinstance(n_min, bool) or n_min < 1:
            issues.append("admission.power.n_min 必须为正整数")
        n_value = power.get("n")
        if n_value is not None and isinstance(n_min, int) and _is_number(n_value) and n_value < n_min:
            issues.append("admission.power.n 小于 n_min，功效样本量不足")
        achieved = power.get("achieved_power")
        if achieved is not None and _is_number(target_power) and _is_number(achieved):
            if float(achieved) < float(target_power):
                issues.append("admission.power.achieved_power 低于目标功效")
        if power.get("result") == "fail":
            issues.append("admission.power.result=fail")
    return issues


def _check_optional_split_and_dedup(
    exp_root: Path, prereg: Mapping[str, Any]
) -> tuple[list[str], dict[str, Any]]:
    issues: list[str] = []
    details: dict[str, Any] = {}
    split_ref = prereg.get("split_manifest")
    dedup_ref = prereg.get("dedup_report")
    for dataset in prereg.get("datasets") or []:
        if not isinstance(dataset, Mapping):
            continue
        split_descriptor = dataset.get("split")
        if isinstance(split_descriptor, Mapping):
            if split_ref is None:
                split_ref = (
                    split_descriptor.get("manifest_path")
                    or split_descriptor.get("manifest")
                    or split_descriptor.get("split_manifest")
                )
            if dedup_ref is None:
                dedup_ref = split_descriptor.get("dedup_report") or split_descriptor.get(
                    "dedup_report_path"
                )
    if split_ref is None and (Path(exp_root) / "split_manifest.json").is_file():
        split_ref = "split_manifest.json"
    if dedup_ref is None and (Path(exp_root) / "dedup_report.json").is_file():
        dedup_ref = "dedup_report.json"
    manifest_path: Path | None = None
    declared_sha: str | None = None
    if isinstance(split_ref, str) and split_ref.strip():
        manifest_path = _resolve_relative(exp_root, split_ref.strip())
    elif isinstance(split_ref, dict):
        raw_path = split_ref.get("path")
        if isinstance(raw_path, str) and raw_path.strip():
            manifest_path = _resolve_relative(exp_root, raw_path.strip())
        if isinstance(split_ref.get("sha256"), str):
            declared_sha = split_ref["sha256"].lower()
    if manifest_path is not None:
        if not manifest_path.is_file():
            issues.append("声明的 split_manifest 文件不存在")
        else:
            actual_sha = sha256_file(manifest_path)
            details["split_manifest_sha256"] = actual_sha
            if declared_sha and actual_sha != declared_sha:
                issues.append("split_manifest 哈希与预注册声明不一致")
            try:
                manifest_data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                issues.append("split_manifest 不是合法 JSON")
                manifest_data = None
            if isinstance(manifest_data, dict):
                try:
                    result = verify_split_no_leakage(manifest_data, data_dir=exp_root)
                except ValidationError as exc:
                    issues.append(f"切分校验失败: {exc}")
                    result = None
                if result is not None:
                    details["split"] = result
                    issues.extend(result.get("errors") or [])
            else:
                issues.append("split_manifest 顶层必须为对象")
    dedup_path: Path | None = None
    dedup_declared_sha: str | None = None
    if isinstance(dedup_ref, str) and dedup_ref.strip():
        dedup_path = _resolve_relative(exp_root, dedup_ref.strip())
    elif isinstance(dedup_ref, dict):
        raw_path = dedup_ref.get("path")
        if isinstance(raw_path, str) and raw_path.strip():
            dedup_path = _resolve_relative(exp_root, raw_path.strip())
        if isinstance(dedup_ref.get("sha256"), str):
            dedup_declared_sha = dedup_ref["sha256"].lower()
    if dedup_path is not None:
        if not dedup_path.is_file():
            issues.append("声明的 dedup_report 文件不存在")
        else:
            actual_sha = sha256_file(dedup_path)
            details["dedup_report_sha256"] = actual_sha
            if dedup_declared_sha and actual_sha != dedup_declared_sha:
                issues.append("dedup_report 哈希与预注册声明不一致")
            try:
                report = json.loads(dedup_path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                issues.append("dedup_report 不是合法 JSON")
                report = None
            if isinstance(report, dict):
                if report.get("ok") is False:
                    issues.append("双向查重报告未通过")
                for direction in ("train_to_test", "test_to_train"):
                    section = report.get(direction)
                    if isinstance(section, dict) and section.get("hit_count", 0) not in (0, None):
                        issues.append(f"双向查重 {direction} 命中交叉键")
    return issues, details


def run_precheck(
    exp_root: Path,
    prereg_path: Path,
    *,
    node_id: str | None = None,
    now: datetime | None = None,
    write_report: bool = True,
) -> tuple[dict[str, Any], Path | None]:
    """执行预求解准入、MD5、切分/查重与 SSOT 预检，写入 admission_report.json。"""
    exp_root = Path(exp_root)
    path = _resolve_relative(exp_root, str(prereg_path))
    data = load_prereg(path)
    check_schema_version(data)
    slug_dir, version_dir = _layout_context(exp_root, path)
    issues = validate_prereg_data(data, exp_slug_dir=slug_dir, version_dir=version_dir)
    checks: list[dict[str, Any]] = []
    details: dict[str, Any] = {}

    def add_check(name: str, ok: bool, messages: list[str] | None = None) -> None:
        checks.append({"name": name, "ok": ok, "messages": list(messages or [])})
        if not ok:
            issues.extend(messages or [])

    issues = list(dict.fromkeys(issues))
    add_check("schema", not issues, issues)

    # 冻结后的 prereg 若同目录存在冻结记录，precheck 重算哈希并报告内容漂移。
    frozen_path = path.parent / PREREG_FROZEN_FILENAME
    current_sha = prereg_sha256_data(data)
    if frozen_path.is_file():
        try:
            frozen = json.loads(frozen_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            frozen = None
        if not isinstance(frozen, dict):
            add_check("frozen_hash", False, ["prereg.frozen.json 不是合法 JSON 对象"])
        else:
            frozen_sha = frozen.get("prereg_sha256")
            if not isinstance(frozen_sha, str) or frozen_sha.lower() != current_sha:
                add_check("frozen_hash", False, ["prereg.json 规范化哈希与 prereg.frozen.json 不一致"])
            else:
                add_check("frozen_hash", True)

    datasets = data.get("datasets") if isinstance(data.get("datasets"), list) else []
    if datasets:
        dataset_results = verify_dataset_checksums(exp_root, datasets)
        details["datasets"] = dataset_results
        dataset_messages = [
            f"数据集 {item.get('id')}: {message}"
            for item in dataset_results
            for message in item.get("errors", [])
        ]
        add_check("dataset_md5", not dataset_messages, dataset_messages)

    split_messages, split_details = _check_optional_split_and_dedup(exp_root, data)
    details.update(split_details)
    add_check("split_dedup", not split_messages, split_messages)

    admission = data.get("admission") if isinstance(data.get("admission"), dict) else {}
    admission_issues = validate_admission(admission)
    add_check("admission", not admission_issues, admission_issues)

    git_state: dict[str, Any]
    try:
        git_state = collect_git_state(exp_root)
    except PreconditionError:
        git_state = {
            "git_commit": None,
            "git_dirty": None,
            "git_untracked_count": None,
            "git_available": False,
        }

    passed = not issues
    report: dict[str, Any] = {
        "schema_version": 1,
        "report_type": "precheck",
        "generated_at_utc": _now_iso(now),
        "prereg_path": _relative_display(path, exp_root),
        "prereg_version": data.get("prereg_version"),
        "exp_slug": data.get("exp_slug"),
        "prereg_sha256": current_sha,
        "precheck_input_sha256": current_sha,
        "passed": passed,
        "admission": admission,
        "checks": checks,
        "issues": issues,
        "git_commit": git_state.get("git_commit"),
        "git_dirty": git_state.get("git_dirty"),
        "git_untracked_count": git_state.get("git_untracked_count"),
        "git_available": git_state.get("git_available", True),
        "details": details,
        "node_id": node_id,
    }
    report["report_sha256"] = canonical_json_sha256(
        {key: value for key, value in report.items() if key != "report_sha256"}
    )
    report_path: Path | None = None
    if write_report:
        report_path = path.parent / PRECHECK_REPORT_FILENAME
        atomic_write_json(report_path, report)
    return report, report_path


def validate_and_precheck(exp_root: Path, prereg_path: Path, **kwargs: Any) -> tuple[dict[str, Any], Path | None]:
    return run_precheck(exp_root, prereg_path, **kwargs)


def freeze_prereg(
    exp_root: Path,
    prereg_path: Path,
    *,
    level: str = "official",
    frozen_by: str = "x-dc",
    tag: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """冻结预注册：重算哈希校验 precheck 输入、校验干净树与签名 Tag 后写冻结记录。"""
    exp_root = Path(exp_root)
    if level not in LEVELS:
        raise PreconditionError(f"不支持的冻结级别: {level}", code="LEVEL_INVALID")
    path = _resolve_relative(exp_root, str(prereg_path))
    data = load_prereg(path)
    check_schema_version(data)
    slug_dir_check, version_dir_check = _layout_context(exp_root, path)
    content_issues = validate_prereg_data(
        data, exp_slug_dir=slug_dir_check, version_dir=version_dir_check
    )
    if content_issues:
        raise PreconditionError(
            "预注册内容校验失败，拒绝冻结: " + "; ".join(content_issues[:5]),
            code="PREREG_INVALID",
        )
    current_sha = prereg_sha256_data(data)
    try:
        prereg_relative_to_exp = path.resolve().relative_to(exp_root.resolve()).as_posix()
    except ValueError:
        prereg_relative_to_exp = path.name

    report_path = path.parent / PRECHECK_REPORT_FILENAME
    if not report_path.is_file():
        raise PreconditionError(
            "缺少 precheck 报告，请先执行 precheck", code="PRECHECK_REPORT_MISSING"
        )
    try:
        report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreconditionError("precheck 报告无法解析", code="PRECHECK_REPORT_INVALID") from exc
    if not isinstance(report, dict) or report.get("passed") is not True:
        raise PreconditionError("precheck 未通过，拒绝冻结", code="PRECHECK_NOT_PASSED")
    recorded_input = report.get("precheck_input_sha256")
    if not isinstance(recorded_input, str) or recorded_input.lower() != current_sha:
        raise PreconditionError(
            "prereg.json 规范化哈希与 precheck_input_sha256 不一致，请重新执行 precheck",
            code="PRECHECK_HASH_MISMATCH",
        )
    recorded_prereg = report.get("prereg_sha256")
    if isinstance(recorded_prereg, str) and recorded_prereg.lower() != current_sha:
        raise PreconditionError(
            "prereg.json 规范化哈希与 precheck 记录不一致",
            code="PRECHECK_HASH_MISMATCH",
        )

    git_state = collect_git_state(exp_root)
    if not git_state.get("git_commit"):
        raise PreconditionError("Git 尚无提交，无法冻结", code="GIT_COMMIT_MISSING")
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
            "工作树不干净（存在已修改或未跟踪文件），拒绝冻结", code="GIT_TREE_DIRTY"
        )
    try:
        rel_to_git = path.resolve().relative_to(git_root.resolve()).as_posix()
    except ValueError as exc:
        raise PreconditionError("预注册文件不在 Git 仓库内", code="PREREG_NOT_TRACKED") from exc
    blob_sha = git_blob_sha256(git_root, git_state["git_commit"], rel_to_git)
    file_sha = sha256_file(path)
    if blob_sha is None or blob_sha != file_sha:
        raise PreconditionError(
            "预注册文件尚未提交到当前 HEAD 或工作区内容与提交不一致",
            code="PREREG_NOT_COMMITTED",
        )

    exp_slug = str(data.get("exp_slug"))
    prereg_version = str(data.get("prereg_version"))
    default_tag = f"prereg/{exp_slug}/{prereg_version}"
    effective_tag = tag if tag is not None else default_tag
    anchor_tag: str | None = None
    anchor_commit: str | None = None
    signature_verified = False
    if level == "official" or tag is not None:
        tag_info = verify_signed_tag(
            git_root, effective_tag, expected_commit=git_state["git_commit"]
        )
        anchor_tag = tag_info["anchor_tag"]
        anchor_commit = tag_info["anchor_commit"]
        signature_verified = True
    frozen_at = _now_iso(now)
    record: dict[str, Any] = {
        "schema_version": 1,
        "level": level,
        "prereg_version": prereg_version,
        "prereg_path": prereg_relative_to_exp,
        "prereg_sha256": current_sha,
        "canonicalization": CANONICALIZATION_NAME,
        "frozen_at_utc": frozen_at,
        "frozen_by": frozen_by,
        "git_commit": git_state["git_commit"],
        "git_dirty": False,
        "git_untracked_count": 0,
        "anchor_tag": anchor_tag,
        "anchor_commit": anchor_commit,
        "prereg_blob_sha256": blob_sha,
        "tag_signature_verified": signature_verified,
    }
    frozen_path = path.parent / PREREG_FROZEN_FILENAME
    if frozen_path.exists():
        try:
            existing = json.loads(frozen_path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            existing = None
        if isinstance(existing, dict) and existing == record:
            return existing
        raise PreconditionError(
            "prereg.frozen.json 已存在且不可变；修订请在新版本目录创建 v2 预注册",
            code="FROZEN_IMMUTABLE",
        )
    atomic_write_json(frozen_path, record)
    return record


def load_frozen_bundle(
    exp_root: Path,
    prereg_or_frozen_path: Path,
) -> dict[str, Any]:
    """加载冻结记录并复核规范化哈希、schema 与签名锚点字段。"""
    exp_root = Path(exp_root)
    path = _resolve_relative(exp_root, str(prereg_or_frozen_path))
    if path.is_dir():
        path = path / PREREG_FROZEN_FILENAME
    if path.name != PREREG_FROZEN_FILENAME:
        candidate = path.parent / PREREG_FROZEN_FILENAME
        if candidate.is_file():
            path = candidate
        else:
            raise PreconditionError("必须使用已冻结的 prereg.frozen.json", code="FROZEN_MISSING")
    if not path.is_file():
        raise PreconditionError("预注册冻结文件不存在", code="FROZEN_MISSING")
    try:
        frozen = json.loads(path.read_bytes().decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PreconditionError("prereg.frozen.json 不是合法 JSON", code="FROZEN_INVALID") from exc
    if not isinstance(frozen, dict) or frozen.get("schema_version") != 1:
        raise PreconditionError("prereg.frozen.json 结构或 schema_version 非法", code="FROZEN_INVALID")
    if frozen.get("canonicalization") != CANONICALIZATION_NAME:
        raise PreconditionError("prereg.frozen.json canonicalization 非法", code="FROZEN_INVALID")
    prereg_rel = frozen.get("prereg_path")
    if not isinstance(prereg_rel, str) or not prereg_rel.strip():
        raise PreconditionError("prereg.frozen.json 缺少 prereg_path", code="FROZEN_INVALID")
    prereg_path = _resolve_relative(exp_root, prereg_rel)
    if not prereg_path.is_file():
        raise PreconditionError("冻结记录指向的 prereg.json 不存在", code="PREREG_MISSING")
    data = load_prereg(prereg_path)
    check_schema_version(data)
    current_sha = prereg_sha256_data(data)
    declared_sha = frozen.get("prereg_sha256")
    if not isinstance(declared_sha, str) or declared_sha.lower() != current_sha:
        raise PreconditionError(
            "prereg.json 规范化哈希与冻结记录不一致", code="PREREG_HASH_MISMATCH"
        )
    if frozen.get("git_dirty") is not False or frozen.get("git_untracked_count") != 0:
        raise PreconditionError("冻结记录本身不满足干净树门槛", code="FROZEN_INVALID")
    return {
        "frozen": frozen,
        "frozen_path": path,
        "prereg": data,
        "prereg_path": prereg_path,
        "prereg_sha256": current_sha,
        "version_dir": prereg_path.parent.name,
        "exp_slug_dir": prereg_path.parent.parent.name,
    }


def upgrade_prereg(
    exp_root: Path,
    prereg_path: Path,
    *,
    new_version: str | None = None,
    author_alias: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """v2 升级：在 ``prereg/<exp_slug>/v<N+1>/`` 创建新版本清单，旧版本保留不删。"""
    exp_root = Path(exp_root)
    source_path = _resolve_relative(exp_root, str(prereg_path))
    source = load_prereg(source_path)
    check_schema_version(source)
    exp_slug = source.get("exp_slug")
    if not isinstance(exp_slug, str):
        raise PreconditionError("源预注册缺少合法 exp_slug", code="PREREG_INVALID")
    validate_exp_slug(exp_slug)
    current_version = str(source.get("prereg_version") or "")
    match = PREREG_VERSION_RE.fullmatch(current_version)
    if not match:
        raise PreconditionError("源预注册 prereg_version 非法", code="PREREG_INVALID")
    current_number = int(match.group(1))
    if new_version is None:
        target_version = f"v{current_number + 1}"
    else:
        target_match = PREREG_VERSION_RE.fullmatch(new_version)
        if not target_match:
            raise PreconditionError("目标版本必须形如 v2", code="VERSION_INVALID")
        if int(target_match.group(1)) <= current_number:
            raise PreconditionError("目标版本号必须高于当前版本", code="VERSION_INVALID")
        target_version = new_version
    slug_root = exp_root / "prereg" / exp_slug
    target_dir = slug_root / target_version
    if target_dir.exists():
        raise PreconditionError(
            f"目标版本目录已存在: {exp_slug}/{target_version}", code="VERSION_EXISTS"
        )
    upgraded = copy.deepcopy(source)
    upgraded["prereg_version"] = target_version
    upgraded["created_at_utc"] = _now_iso(now)
    if author_alias:
        upgraded["author_alias"] = author_alias
    upgraded["supersedes_version"] = current_version
    upgraded["supersedes_sha256"] = prereg_sha256_data(source)
    issues = validate_prereg_data(upgraded, exp_slug_dir=exp_slug, version_dir=target_version)
    if issues:
        raise PreconditionError(
            "升级后的预注册校验失败: " + "; ".join(issues[:5]), code="PREREG_INVALID"
        )
    target_dir.mkdir(parents=True, exist_ok=False)
    target_path = target_dir / "prereg.json"
    atomic_write_json(target_path, upgraded)
    return {
        "prereg_path": target_path.relative_to(exp_root).as_posix(),
        "prereg_version": target_version,
        "prereg_sha256": prereg_sha256_data(upgraded),
        "previous_version": current_version,
        "previous_sha256": prereg_sha256_data(source),
    }


# 常用别名，方便库调用方与 CLI 语义保持一致。
precheck = run_precheck
freeze = freeze_prereg
upgrade = upgrade_prereg
validate_prereg = validate_prereg_data
