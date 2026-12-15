"""契约守卫与通用底层工具：秘密扫描、原子写盘、数值守卫、身份与对账、数字包回查。"""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import re
import struct
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence

# ---------------------------------------------------------------------------
# 异常与退出码约定（0 成功 / 1 内容校验失败 / 2 前置条件、策略或用法失败）
# ---------------------------------------------------------------------------


class ExpContractError(RuntimeError):
    """所有可预期契约错误的基类。"""

    exit_code = 1

    def __init__(self, message: str, *, code: str | None = None, details: Any = None):
        super().__init__(message)
        self.code = code or self.__class__.__name__
        self.details = details


class ValidationError(ExpContractError):
    """内容校验失败，CLI 退出码 1。"""

    exit_code = 1


class PreconditionError(ExpContractError):
    """前置条件、哈希不符、签名缺失、策略拒绝，CLI 退出码 2。"""

    exit_code = 2


class UsageError(PreconditionError):
    """参数或调用用法错误，CLI 退出码 2。"""

    exit_code = 2


class SecretDetectedError(PreconditionError):
    """检测到明文秘密模式，CLI 退出码 2。"""

    exit_code = 2


# ---------------------------------------------------------------------------
# 秘密模式（与仓库门禁同源：核心模式 + 敏感赋值模式 + 安全 ${ENV} 引用豁免）
# ---------------------------------------------------------------------------

SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"), "private-key"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "aws-access-key"),
    (re.compile(r"\bASIA[0-9A-Z]{16}\b"), "aws-access-key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "github-token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "github-pat"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "api-key"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "slack-token"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}\b"), "bearer-token"),
)

ASSIGNMENT_SECRET_PATTERN = re.compile(
    r"(?i)\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key|"
    r"auth[_-]?token|client[_-]?secret)\b[\"']?\s*[:=]\s*"
    r"(?:\"([^\"]{8,})\"|'([^']{8,})'|([A-Za-z0-9_.:/+=-]{12,}))"
)

SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?key|access[_-]?key|secret|token|password|passwd|credential|auth[_-]?token)(?:$|[_-])"
)

SENSITIVE_WORD_PATTERN = re.compile(
    r"(?i)(key|secret|token|password|passwd|credential|auth)"
)

SENSITIVE_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)(?P<key>[A-Za-z_][A-Za-z0-9_-]*)[\"']?\s*[:=]\s*"
    r"(?:\"(?P<dq>[^\"]{8,})\"|'(?P<sq>[^']{8,})'|(?P<bare>[A-Za-z0-9_.:/+=-]{12,}))"
)

SAFE_ENV_REFERENCE_PATTERN = re.compile(r"^(Bearer\s+)?\$\{[A-Za-z0-9_]+\}$")

CANONICALIZATION_NAME = "json-sort-keys-compact-utf8"
HASH_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
HASH_MD5_RE = re.compile(r"^[0-9a-f]{32}$")
DRIVE_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]")


@dataclass(frozen=True)
class SecretFinding:
    """秘密扫描命中结果；只含路径、行号与模式类别，绝不包含秘密值。"""

    path: str
    line: int
    category: str

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "line": self.line, "category": self.category}


def _assignment_has_plain_value(value: str) -> bool:
    return bool(value) and not SAFE_ENV_REFERENCE_PATTERN.match(value.strip())


def find_secret_findings(text: str, *, path: str = "<text>") -> list[SecretFinding]:
    """按行扫描秘密模式，返回去重后的命中类别列表（不含秘密值）。"""
    findings: list[SecretFinding] = []
    if not text:
        return findings
    for line_number, line in enumerate(text.splitlines(), 1):
        seen: set[str] = set()
        for pattern, category in SECRET_PATTERNS:
            if pattern.search(line) and category not in seen:
                findings.append(SecretFinding(path, line_number, category))
                seen.add(category)
        for match in ASSIGNMENT_SECRET_PATTERN.finditer(line):
            value = next((group for group in match.groups() if group), "")
            if _assignment_has_plain_value(value) and "secret-assignment" not in seen:
                findings.append(SecretFinding(path, line_number, "secret-assignment"))
                seen.add("secret-assignment")
        for match in SENSITIVE_ASSIGNMENT_PATTERN.finditer(line):
            key = match.group("key") or ""
            if not SENSITIVE_KEY_PATTERN.search(key):
                continue
            value = match.group("dq") or match.group("sq") or match.group("bare") or ""
            if _assignment_has_plain_value(value) and "secret-assignment" not in seen:
                findings.append(SecretFinding(path, line_number, "secret-assignment"))
                seen.add("secret-assignment")
    return findings


def contains_secret(text: str) -> bool:
    return bool(find_secret_findings(text))


def scan_object_for_secrets(value: Any, *, path: str = "$") -> list[SecretFinding]:
    """递归扫描对象中的所有字符串（用于计划、指标摘要与环境值）。"""
    findings: list[SecretFinding] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            child = f"{path}.{key}"
            findings.extend(scan_object_for_secrets(item, path=child))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            findings.extend(scan_object_for_secrets(item, path=f"{path}[{index}]"))
    elif isinstance(value, str):
        findings.extend(find_secret_findings(value, path=path))
    return findings


def redact_text(text: str) -> str:
    """对文本中的秘密模式做脱敏替换，用于错误消息与回执。"""
    redacted = text or ""
    for pattern, category in SECRET_PATTERNS:
        redacted = pattern.sub(f"[REDACTED:{category}]", redacted)
    redacted = ASSIGNMENT_SECRET_PATTERN.sub(
        lambda match: _redact_assignment_match(match), redacted
    )
    redacted = SENSITIVE_ASSIGNMENT_PATTERN.sub(
        lambda match: _redact_sensitive_assignment(match), redacted
    )
    return redacted


def _redact_assignment_match(match: re.Match[str]) -> str:
    value = next((group for group in match.groups() if group), "")
    if not _assignment_has_plain_value(value):
        return match.group(0)
    return match.group(0).replace(value, "[REDACTED:secret-assignment]")


def _redact_sensitive_assignment(match: re.Match[str]) -> str:
    key = match.group("key") or ""
    if not SENSITIVE_KEY_PATTERN.search(key):
        return match.group(0)
    value = match.group("dq") or match.group("sq") or match.group("bare") or ""
    if not _assignment_has_plain_value(value):
        return match.group(0)
    return match.group(0).replace(value, "[REDACTED:secret-assignment]")


def redact_absolute_paths(text: str, *, home: Path | None = None) -> str:
    """移除错误消息中的用户主目录与盘符绝对路径。"""
    result = text or ""
    home_candidates = {str(home) if home else None, str(Path.home())}
    for candidate in sorted((item for item in home_candidates if item), key=len, reverse=True):
        result = result.replace(candidate, "<HOME>")
        result = result.replace(candidate.replace("\\", "/"), "<HOME>")
    result = re.sub(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"']*", "<PATH>", result)
    return result


# ---------------------------------------------------------------------------
# 规范化 JSON 与哈希
# ---------------------------------------------------------------------------


def canonical_json_text(obj: Any) -> str:
    """对象键字典序、紧凑分隔符、UTF-8 无 BOM、ensure_ascii=False、无缩进。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_json_bytes(obj: Any) -> bytes:
    return canonical_json_text(obj).encode("utf-8")


def canonical_json_sha256(obj: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(obj)).hexdigest()


def canonical_bytes_sha256(data: bytes) -> str:
    """对 JSON 字节串按规范化规则解析后计算 SHA-256。"""
    parsed = json.loads(data.decode("utf-8-sig"))
    return canonical_json_sha256(parsed)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def md5_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.md5()
    with Path(path).open("rb") as stream:
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def hash_file_stats(path: Path) -> dict[str, Any]:
    """流式计算文件 SHA-256、字节数与行数（完整换行行数）。"""
    path = Path(path)
    sha = hashlib.sha256()
    size = 0
    lines = 0
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            lines += chunk.count(b"\n")
            sha.update(chunk)
    if size and not _ends_with_newline(path):
        lines += 1
    return {"sha256": sha.hexdigest(), "bytes": size, "rows": lines, "line_count": lines}


def _ends_with_newline(path: Path) -> bool:
    with path.open("rb") as stream:
        stream.seek(-1, os.SEEK_END)
        return stream.read(1) == b"\n"


# ---------------------------------------------------------------------------
# .tmp 原子写盘
# ---------------------------------------------------------------------------


def fsync_directory(directory: Path) -> None:
    """尽力对目录执行 fsync；Windows 上忽略不支持的场景。"""
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(path: Path, data: bytes, *, tmp_path: Path | None = None) -> Path:
    """先写同目录 ``.tmp`` 临时文件、fsync，再 ``os.replace`` 原子替换。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tmp_path) if tmp_path is not None else path.with_name(path.name + ".tmp")
    try:
        with temp.open("wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
        fsync_directory(path.parent)
    except BaseException:
        try:
            if temp.exists():
                temp.unlink()
        except OSError:
            pass
        raise
    return path


def atomic_write_text(path: Path, text: str, *, encoding: str = "utf-8") -> Path:
    return atomic_write_bytes(path, text.encode(encoding))


def atomic_write_json(
    path: Path,
    obj: Any,
    *,
    indent: int | None = None,
    newline: bool = False,
) -> Path:
    if indent is None:
        text = canonical_json_text(obj)
    else:
        text = json.dumps(obj, sort_keys=True, ensure_ascii=False, indent=indent)
    if newline:
        text += "\n"
    return atomic_write_text(path, text)


def read_json(path: Path) -> Any:
    return json.loads(Path(path).read_bytes().decode("utf-8-sig"))


# ---------------------------------------------------------------------------
# IEEE-754 位级与容差比较
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GuardResult:
    """守卫比较结果，可直接作为布尔值使用。"""

    passed: bool
    mode: str
    expected: Any
    actual: Any
    abs_tol: float = 0.0
    rel_tol: float = 0.0
    delta: float | None = None
    reason: str = ""

    def __bool__(self) -> bool:
        return self.passed

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "mode": self.mode,
            "expected": self.expected,
            "actual": self.actual,
            "abs_tol": self.abs_tol,
            "rel_tol": self.rel_tol,
            "delta": self.delta,
            "reason": self.reason,
        }


def parse_tolerance(tolerance: Mapping[str, Any] | None) -> dict[str, Any]:
    if tolerance is None:
        return {"mode": "bitwise", "abs_tol": 0.0, "rel_tol": 0.0}
    if not isinstance(tolerance, Mapping):
        raise ValidationError("tolerance 必须为对象")
    mode = str(tolerance.get("mode", "bitwise"))
    if mode not in {"bitwise", "abs_rel"}:
        raise ValidationError(f"不支持的容差模式: {mode}")
    abs_tol = float(tolerance.get("abs_tol", 0.0) or 0.0)
    rel_tol = float(tolerance.get("rel_tol", 0.0) or 0.0)
    if abs_tol < 0 or rel_tol < 0:
        raise ValidationError("abs_tol 与 rel_tol 必须为非负值")
    return {"mode": mode, "abs_tol": abs_tol, "rel_tol": rel_tol}


def _is_real_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def guard(
    actual: Any,
    expected: Any,
    tolerance: Mapping[str, Any] | None = None,
    *,
    mode: str | None = None,
    abs_tol: float | None = None,
    rel_tol: float | None = None,
) -> GuardResult:
    """锚点复现守卫：支持 IEEE-754 位级相等与绝对/相对容差比较。

    - ``mode="bitwise"``：数值按 64 位 IEEE-754 大端位模式逐位比较；非数值按严格相等。
    - ``mode="abs_rel"``：``|actual - expected| <= abs_tol + rel_tol * |expected|``。
    """
    if tolerance is None:
        tolerance = {"mode": "bitwise", "abs_tol": 0.0, "rel_tol": 0.0}
    parsed = parse_tolerance(tolerance)
    if mode is not None:
        parsed["mode"] = mode
    if abs_tol is not None:
        parsed["abs_tol"] = float(abs_tol)
    if rel_tol is not None:
        parsed["rel_tol"] = float(rel_tol)
    if parsed["mode"] not in {"bitwise", "abs_rel"}:
        raise ValidationError(f"不支持的守卫模式: {parsed['mode']}")
    if parsed["abs_tol"] < 0 or parsed["rel_tol"] < 0:
        raise ValidationError("容差不得为负")

    mode_value = parsed["mode"]
    if _is_real_number(actual) and _is_real_number(expected):
        a = float(actual)
        e = float(expected)
        if mode_value == "bitwise":
            same_bits = struct.pack(">d", a) == struct.pack(">d", e)
            delta = None if (math.isnan(a) or math.isnan(e)) else abs(a - e)
            reason = "" if same_bits else "IEEE-754 位模式不一致"
            return GuardResult(
                same_bits, mode_value, expected, actual, delta=delta, reason=reason
            )
        if math.isnan(a) or math.isnan(e):
            return GuardResult(False, mode_value, expected, actual, reason="NaN 不满足容差比较")
        if math.isinf(a) or math.isinf(e):
            same = a == e
            return GuardResult(
                same,
                mode_value,
                expected,
                actual,
                abs_tol=parsed["abs_tol"],
                rel_tol=parsed["rel_tol"],
                reason="" if same else "无穷值不相等",
            )
        delta = abs(a - e)
        allowed = parsed["abs_tol"] + parsed["rel_tol"] * abs(e)
        passed = delta <= allowed
        reason = "" if passed else f"超出容差: |Δ|={delta!r} > {allowed!r}"
        return GuardResult(
            passed,
            mode_value,
            expected,
            actual,
            abs_tol=parsed["abs_tol"],
            rel_tol=parsed["rel_tol"],
            delta=delta,
            reason=reason,
        )

    if mode_value != "bitwise":
        return GuardResult(
            False,
            mode_value,
            expected,
            actual,
            abs_tol=parsed["abs_tol"],
            rel_tol=parsed["rel_tol"],
            reason="非数值不支持容差比较",
        )
    passed = type(actual) is type(expected) and actual == expected
    return GuardResult(
        passed, mode_value, expected, actual, reason="" if passed else "严格相等比较失败"
    )


# ---------------------------------------------------------------------------
# AnchorSource 锚点来源声明
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AnchorSource:
    """锚点运行与预期指标/产物哈希，用于复现守卫与历史守卫钉。"""

    anchor_run_id: str
    artifact_sha256: str | None = None
    metric: str | None = None
    expected: Any = None
    tolerance: dict[str, Any] = field(
        default_factory=lambda: {"mode": "bitwise", "abs_tol": 0.0, "rel_tol": 0.0}
    )
    split_manifest_sha256: str | None = None
    dedup_report_sha256: str | None = None
    pin_id: str | None = None

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AnchorSource":
        if not isinstance(data, Mapping):
            raise ValidationError("锚点声明必须为对象")
        anchor_run_id = str(data.get("anchor_run_id") or data.get("run_id") or "").strip()
        if not anchor_run_id:
            raise ValidationError("锚点声明缺少 anchor_run_id")
        tolerance = parse_tolerance(data.get("tolerance"))
        return cls(
            anchor_run_id=anchor_run_id,
            artifact_sha256=data.get("artifact_sha256"),
            metric=data.get("metric"),
            expected=data.get("expected"),
            tolerance=tolerance,
            split_manifest_sha256=data.get("split_manifest_sha256"),
            dedup_report_sha256=data.get("dedup_report_sha256"),
            pin_id=data.get("pin_id"),
        )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "anchor_run_id": self.anchor_run_id,
            "artifact_sha256": self.artifact_sha256,
            "metric": self.metric,
            "expected": self.expected,
            "tolerance": self.tolerance,
            "split_manifest_sha256": self.split_manifest_sha256,
            "dedup_report_sha256": self.dedup_report_sha256,
        }
        if self.pin_id:
            payload["pin_id"] = self.pin_id
        return payload

    def check(
        self,
        *,
        artifact_sha256: str | None = None,
        metric_value: Any = None,
        split_manifest_sha256: str | None = None,
        dedup_report_sha256: str | None = None,
    ) -> list[GuardResult]:
        """逐项校验锚点声明；未声明的项不参与比较。"""
        results: list[GuardResult] = []
        if self.artifact_sha256 is not None:
            actual = artifact_sha256 or ""
            passed = actual.lower() == str(self.artifact_sha256).lower()
            results.append(
                GuardResult(
                    passed,
                    "bitwise",
                    self.artifact_sha256,
                    actual,
                    reason="" if passed else "锚点产物哈希不一致",
                )
            )
        if self.metric is not None:
            results.append(guard(metric_value, self.expected, self.tolerance))
        if self.split_manifest_sha256 is not None:
            actual = split_manifest_sha256 or ""
            passed = actual.lower() == str(self.split_manifest_sha256).lower()
            results.append(
                GuardResult(
                    passed,
                    "bitwise",
                    self.split_manifest_sha256,
                    actual,
                    reason="" if passed else "切分清单哈希不一致",
                )
            )
        if self.dedup_report_sha256 is not None:
            actual = dedup_report_sha256 or ""
            passed = actual.lower() == str(self.dedup_report_sha256).lower()
            results.append(
                GuardResult(
                    passed,
                    "bitwise",
                    self.dedup_report_sha256,
                    actual,
                    reason="" if passed else "查重报告哈希不一致",
                )
            )
        return results


def load_anchor_sources(prereg: Mapping[str, Any]) -> list[AnchorSource]:
    guards_section = prereg.get("guards") or {}
    if not isinstance(guards_section, Mapping):
        raise ValidationError("prereg.guards 必须为对象")
    anchors = guards_section.get("anchors") or guards_section.get("anchor_runs") or []
    if isinstance(anchors, Mapping):
        anchors = [anchors]
    if not isinstance(anchors, list):
        raise ValidationError("prereg.guards.anchors 必须为数组")
    sources: list[AnchorSource] = []
    for item in anchors:
        if isinstance(item, AnchorSource):
            sources.append(item)
        else:
            sources.append(AnchorSource.from_dict(item))
    return sources


# ---------------------------------------------------------------------------
# 历史守卫钉（只追加哈希链）
# ---------------------------------------------------------------------------

PIN_EMPTY_HASH = "0" * 64


def guard_pins_path(exp_root: Path) -> Path:
    return Path(exp_root) / "guards" / "guard_pins.jsonl"


def _pin_payload(pin: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in pin.items() if key != "pin_sha256"}


def compute_pin_sha256(pin: Mapping[str, Any]) -> str:
    return canonical_json_sha256(_pin_payload(pin))


def append_guard_pin(exp_root: Path, pin: Mapping[str, Any]) -> dict[str, Any]:
    """向 ``guards/guard_pins.jsonl`` 追加不可变守卫钉（哈希链）。"""
    path = guard_pins_path(exp_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = load_guard_pins(exp_root)
    prev_hash = existing[-1]["pin_sha256"] if existing else PIN_EMPTY_HASH
    record = dict(pin)
    record.setdefault("schema_version", 1)
    record.setdefault("created_at_utc", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    record.setdefault("tolerance", {"mode": "bitwise", "abs_tol": 0.0, "rel_tol": 0.0})
    if not record.get("pin_id"):
        record["pin_id"] = "pin-" + hashlib.sha256(
            canonical_json_bytes(record) + prev_hash.encode("ascii")
        ).hexdigest()[:16]
    record["prev_pin_sha256"] = prev_hash
    record["pin_sha256"] = compute_pin_sha256(record)
    line = canonical_json_text(record)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(line + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    return record


def load_guard_pins(exp_root: Path) -> list[dict[str, Any]]:
    path = guard_pins_path(exp_root)
    if not path.is_file():
        return []
    pins: list[dict[str, Any]] = []
    for line_number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValidationError(f"guard_pins.jsonl 第 {line_number} 行不是合法 JSON") from exc
        if not isinstance(record, dict):
            raise ValidationError(f"guard_pins.jsonl 第 {line_number} 行必须为对象")
        pins.append(record)
    return pins


def verify_guard_pins(exp_root: Path) -> dict[str, Any]:
    """校验历史守卫钉哈希链；旧行被修改或删除会破坏链。"""
    errors: list[str] = []
    path = guard_pins_path(exp_root)
    if not path.is_file():
        return {"ok": True, "count": 0, "head_sha256": PIN_EMPTY_HASH, "errors": []}
    pins = load_guard_pins(exp_root)
    expected_prev = PIN_EMPTY_HASH
    for index, pin in enumerate(pins, 1):
        if pin.get("prev_pin_sha256") != expected_prev:
            errors.append(f"guard_pins 第 {index} 行 prev_pin_sha256 链断裂")
        computed = compute_pin_sha256(pin)
        if pin.get("pin_sha256") != computed:
            errors.append(f"guard_pins 第 {index} 行内容哈希不匹配（历史行被改写）")
        expected_prev = str(pin.get("pin_sha256") or "")
    return {
        "ok": not errors,
        "count": len(pins),
        "head_sha256": expected_prev,
        "errors": errors,
    }


# ---------------------------------------------------------------------------
# 禁追加与 manifest 不可变性
# ---------------------------------------------------------------------------


def verify_manifest(
    output_dir: Path,
    manifest: Mapping[str, Any],
    *,
    require_finalized: bool = True,
) -> dict[str, Any]:
    """校验 manifest 中已最终化产物：缺失、哈希、字节数、行数、追加违规。"""
    output_dir = Path(output_dir)
    violations: list[dict[str, Any]] = []
    checked: list[dict[str, Any]] = []
    if not isinstance(manifest, Mapping):
        return {
            "ok": False,
            "violations": [{"code": "invalid_manifest", "path": "manifest.json"}],
            "checked": [],
        }
    if require_finalized and manifest.get("finalized") is not True:
        violations.append({"code": "not_finalized", "path": "manifest.json"})
    files = manifest.get("files")
    if not isinstance(files, list):
        violations.append({"code": "invalid_files", "path": "manifest.json"})
        files = []
    for entry in files:
        if not isinstance(entry, Mapping) or not isinstance(entry.get("path"), str):
            violations.append({"code": "invalid_file_entry", "path": "manifest.json"})
            continue
        relative = str(entry["path"]).replace("\\", "/")
        target = (output_dir / relative).resolve()
        try:
            target.relative_to(output_dir.resolve())
        except ValueError:
            violations.append({"code": "path_escape", "path": relative})
            continue
        if not target.is_file():
            violations.append({"code": "missing", "path": relative})
            continue
        stats = hash_file_stats(target)
        expected_sha = entry.get("sha256")
        if isinstance(expected_sha, str) and stats["sha256"] != expected_sha.lower():
            recorded_bytes = entry.get("bytes")
            appended = isinstance(recorded_bytes, int) and stats["bytes"] > recorded_bytes
            violations.append(
                {
                    "code": "appended" if appended else "hash_changed",
                    "path": relative,
                    "expected_sha256": expected_sha,
                    "actual_sha256": stats["sha256"],
                }
            )
        if isinstance(entry.get("bytes"), int) and stats["bytes"] != entry["bytes"]:
            if not any(v["path"] == relative and v["code"] in {"appended", "hash_changed"} for v in violations):
                violations.append(
                    {
                        "code": "bytes_changed",
                        "path": relative,
                        "expected_bytes": entry["bytes"],
                        "actual_bytes": stats["bytes"],
                    }
                )
        for key in ("rows", "line_count"):
            if isinstance(entry.get(key), int) and key == "rows" and stats["rows"] != entry[key]:
                if not any(v["path"] == relative and v["code"] in {"appended", "hash_changed"} for v in violations):
                    violations.append(
                        {
                            "code": "rows_changed",
                            "path": relative,
                            "expected_rows": entry[key],
                            "actual_rows": stats["rows"],
                        }
                    )
        checked.append({"path": relative, **stats})
    return {"ok": not violations, "violations": violations, "checked": checked}


def build_manifest(
    output_dir: Path,
    *,
    run_id: str,
    run_kind: str,
    files: Sequence[str],
    expected_totals: Mapping[str, Any] | None = None,
    evaluation_sha256: str | None = None,
    guard_report_sha256: str | None = None,
    now_utc: str | None = None,
    finalized: bool = True,
) -> dict[str, Any]:
    """根据输出目录实际文件生成 manifest 结构（不直接写盘）。"""
    output_dir = Path(output_dir)
    entries: list[dict[str, Any]] = []
    total_bytes = 0
    total_rows = 0
    for relative in files:
        target = output_dir / relative
        if not target.is_file():
            raise ValidationError(f"产物不存在: {relative}")
        stats = hash_file_stats(target)
        entries.append(
            {
                "path": relative.replace("\\", "/"),
                "sha256": stats["sha256"],
                "bytes": stats["bytes"],
                "rows": stats["rows"],
                "line_count": stats["line_count"],
            }
        )
        total_bytes += stats["bytes"]
        total_rows += stats["rows"]
    manifest = {
        "schema_version": 1,
        "run_id": run_id,
        "run_kind": run_kind,
        "finalized": finalized,
        "finalized_at_utc": now_utc
        if now_utc is not None
        else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files": entries,
        "expected_totals": dict(expected_totals or {}),
        "actual_totals": {"bytes": total_bytes, "rows": total_rows, "files": len(entries)},
        "evaluation_sha256": evaluation_sha256,
        "guard_report_sha256": guard_report_sha256,
    }
    return manifest


# ---------------------------------------------------------------------------
# 行级身份列校验（run_id / source_run_id / 声明聚合键）
# ---------------------------------------------------------------------------


def iter_data_rows(path: Path) -> Iterator[dict[str, Any]]:
    """读取 JSONL 或 CSV 数据行。"""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            for row in reader:
                yield dict(row)
        return
    with path.open("r", encoding="utf-8-sig") as stream:
        for line in stream:
            stripped = line.strip()
            if not stripped:
                continue
            value = json.loads(stripped)
            if isinstance(value, dict):
                yield value
            else:
                yield {"value": value}


def _is_empty_value(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def validate_row_identity(
    path: Path,
    row_identity: Mapping[str, Any],
    *,
    expected_run_id: str | None = None,
    run_id_column: str = "run_id",
    source_run_id_column: str = "source_run_id",
) -> dict[str, Any]:
    """校验数据行身份列唯一/非空，以及行级 ``run_id`` 与 ``source_run_id``。"""
    if not isinstance(row_identity, Mapping):
        raise ValidationError("row_identity 必须为对象")
    column = str(row_identity.get("column") or "").strip()
    if not column:
        raise ValidationError("row_identity 缺少 column")
    require_unique = row_identity.get("unique", True) is not False
    require_nonempty = (
        row_identity.get("non_null", True) is not False
        and row_identity.get("require_nonempty", True) is not False
    )
    violations: list[dict[str, Any]] = []
    seen: dict[str, int] = {}
    row_count = 0
    try:
        row_iterator = iter_data_rows(path)
        for index, row in enumerate(row_iterator, 1):
            row_count += 1
            value = row.get(column)
            if require_nonempty and _is_empty_value(value):
                violations.append({"code": "empty_identity", "row": index, "column": column})
            else:
                key = value if isinstance(value, str) else canonical_json_text(value)
                if require_unique and key in seen:
                    violations.append(
                        {
                            "code": "duplicate_identity",
                            "row": index,
                            "column": column,
                            "first_row": seen[key],
                        }
                    )
                else:
                    seen[key] = index

            if run_id_column in row:
                row_run_id = row.get(run_id_column)
                if _is_empty_value(row_run_id):
                    violations.append(
                        {"code": "empty_run_id", "row": index, "column": run_id_column}
                    )
                elif expected_run_id is not None and str(row_run_id) != expected_run_id:
                    violations.append(
                        {"code": "run_id_mismatch", "row": index, "column": run_id_column}
                    )
            if source_run_id_column in row:
                source_value = row.get(source_run_id_column)
                if _is_empty_value(source_value):
                    violations.append(
                        {
                            "code": "empty_source_run_id",
                            "row": index,
                            "column": source_run_id_column,
                        }
                    )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        violations.append({"code": "invalid_data_file", "row": row_count + 1})
    return {
        "ok": not violations,
        "column": column,
        "row_count": row_count,
        "unique_count": len(seen),
        "violations": violations,
        "path": str(path),
    }


# ---------------------------------------------------------------------------
# 无泄漏切分与双向查重
# ---------------------------------------------------------------------------


def _record_keys(record: Mapping[str, Any], fields: Sequence[str]) -> set[str]:
    keys: set[str] = set()
    for name in fields:
        if name in record and not _is_empty_value(record[name]):
            keys.add(f"{name}={record[name]}")
    return keys


def _collect_split_keys(
    rows: Iterable[Mapping[str, Any]], fields: Sequence[str]
) -> set[str]:
    keys: set[str] = set()
    for row in rows:
        keys.update(_record_keys(row, fields))
    return keys


def check_dedup(
    train_rows: Iterable[Mapping[str, Any]],
    test_rows: Iterable[Mapping[str, Any]],
    *,
    key_fields: Sequence[str] = ("entity_id", "source_run_id", "id"),
) -> dict[str, Any]:
    """双向查重：``train->test`` 与 ``test->train`` 命中键与数量。"""
    train_list = list(train_rows)
    test_list = list(test_rows)
    train_keys = _collect_split_keys(train_list, key_fields)
    test_keys = _collect_split_keys(test_list, key_fields)
    overlap = sorted(train_keys & test_keys)
    return {
        "ok": not overlap,
        "train_to_test": {"hit_count": len(overlap), "hits": overlap[:50]},
        "test_to_train": {"hit_count": len(overlap), "hits": overlap[:50]},
        "train_rows": len(train_list),
        "test_rows": len(test_list),
        "key_fields": list(key_fields),
        "report_sha256": canonical_json_sha256(
            {"overlap": overlap, "train_rows": len(train_list), "test_rows": len(test_list)}
        ),
    }


def _resolve_split_rows(
    specification: Any, *, data_dir: Path | None
) -> list[dict[str, Any]]:
    if isinstance(specification, list):
        return [dict(item) for item in specification if isinstance(item, Mapping)]
    if isinstance(specification, str):
        path = Path(specification)
        if not path.is_absolute() and data_dir is not None:
            path = data_dir / path
        if not path.is_file():
            raise ValidationError(f"切分数据文件不存在: {specification}")
        return list(iter_data_rows(path))
    return []


def verify_split_no_leakage(
    split_manifest: Mapping[str, Any],
    *,
    train_rows: Sequence[Mapping[str, Any]] | None = None,
    test_rows: Sequence[Mapping[str, Any]] | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """按声明策略校验切分无泄漏并做双向查重。"""
    if not isinstance(split_manifest, Mapping):
        raise ValidationError("split_manifest 必须为对象")
    strategy = str(
        split_manifest.get("strategy")
        or split_manifest.get("split_strategy")
        or (
            split_manifest.get("split", {}).get("strategy")
            if isinstance(split_manifest.get("split"), Mapping)
            else ""
        )
        or ""
    ).strip()
    errors: list[str] = []
    if strategy not in {"entity", "time", "group"}:
        errors.append("split_manifest.strategy 必须为 entity/time/group")
    if "seed" not in split_manifest:
        errors.append("split_manifest 缺少 seed")
    key_fields: list[str] = []
    for key in (
        split_manifest.get("entity_key"),
        split_manifest.get("group_key"),
        split_manifest.get("id_key"),
    ):
        if isinstance(key, str) and key and key not in key_fields:
            key_fields.append(key)
    for key in split_manifest.get("key_fields") or []:
        if isinstance(key, str) and key and key not in key_fields:
            key_fields.append(key)
    if not key_fields:
        key_fields = ["entity_id", "source_run_id", "id"]

    nested_splits = split_manifest.get("splits") if isinstance(split_manifest.get("splits"), Mapping) else {}
    train_spec = (
        split_manifest.get("train")
        or split_manifest.get("train_file")
        or split_manifest.get("train_path")
        or nested_splits.get("train")
    )
    test_spec = (
        split_manifest.get("test")
        or split_manifest.get("test_file")
        or split_manifest.get("test_path")
        or nested_splits.get("test")
    )
    train = list(train_rows) if train_rows is not None else _resolve_split_rows(train_spec, data_dir=data_dir)
    test = list(test_rows) if test_rows is not None else _resolve_split_rows(test_spec, data_dir=data_dir)
    dedup = check_dedup(train, test, key_fields=key_fields)
    if not train and not test and (split_manifest.get("train_keys") or split_manifest.get("test_keys")):
        train_key_set = {str(item) for item in (split_manifest.get("train_keys") or [])}
        test_key_set = {str(item) for item in (split_manifest.get("test_keys") or [])}
        overlap = sorted(train_key_set & test_key_set)
        dedup = {
            "ok": not overlap,
            "train_to_test": {"hit_count": len(overlap), "hits": overlap[:50]},
            "test_to_train": {"hit_count": len(overlap), "hits": overlap[:50]},
            "train_rows": len(train_key_set),
            "test_rows": len(test_key_set),
            "key_fields": key_fields,
            "report_sha256": canonical_json_sha256(
                {"overlap": overlap, "train_keys": sorted(train_key_set), "test_keys": sorted(test_key_set)}
            ),
        }
        train = [{"key": key} for key in sorted(train_key_set)]
        test = [{"key": key} for key in sorted(test_key_set)]
    if not dedup["ok"]:
        errors.append(
            f"双向查重命中 {dedup['train_to_test']['hit_count']} 个交叉键"
        )
    time_key = split_manifest.get("time_key")
    if strategy == "time" and isinstance(time_key, str) and train and test:
        train_times = [row.get(time_key) for row in train if row.get(time_key) is not None]
        test_times = [row.get(time_key) for row in test if row.get(time_key) is not None]
        if train_times and test_times:
            try:
                if max(train_times) > min(test_times):
                    errors.append("时间切分存在泄漏：训练集最大时间晚于测试集最小时间")
            except TypeError:
                errors.append("时间切分字段类型不可比较")
    return {
        "ok": not errors,
        "strategy": strategy,
        "errors": errors,
        "dedup": dedup,
        "train_rows": len(train),
        "test_rows": len(test),
        "split_manifest_sha256": canonical_json_sha256(dict(split_manifest)),
        "dedup_report_sha256": dedup["report_sha256"],
    }


# ---------------------------------------------------------------------------
# 参数 SSOT 与数据集 MD5 守卫
# ---------------------------------------------------------------------------


def _flatten_keys(mapping: Mapping[str, Any], prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, value in mapping.items():
        full = f"{prefix}.{key}" if prefix else str(key)
        keys.add(str(key))
        keys.add(full)
        if isinstance(value, Mapping):
            keys.update(_flatten_keys(value, full))
    return keys


def validate_param_overrides(
    frozen_params: Mapping[str, Any], overrides: Mapping[str, Any]
) -> list[str]:
    """冻结参数只允许在预注册清单单点维护；命令行覆盖冻结字段一律拒绝。"""
    frozen_keys = _flatten_keys(frozen_params)
    violations: list[str] = []
    for key in overrides:
        key_text = str(key)
        if key_text in frozen_keys:
            violations.append(f"命令行覆盖冻结参数被拒绝: {key_text}")
    return violations


def apply_param_overrides(
    frozen_params: Mapping[str, Any], overrides: Mapping[str, Any] | None
) -> dict[str, Any]:
    overrides = dict(overrides or {})
    violations = validate_param_overrides(frozen_params, overrides)
    if violations:
        raise PreconditionError("; ".join(violations), code="PARAM_OVERRIDE_REJECTED")
    frozen_keys = _flatten_keys(frozen_params)
    effective = dict(frozen_params)
    for key, value in overrides.items():
        if str(key) not in frozen_keys:
            effective[key] = value
    return effective


def verify_dataset_checksums(
    exp_root: Path, datasets: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """原始数据 MD5 与 SHA-256 守卫；MD5 不一致在任何重计算前失败。"""
    exp_root = Path(exp_root)
    results: list[dict[str, Any]] = []
    for entry in datasets:
        if not isinstance(entry, Mapping):
            results.append({"ok": False, "id": None, "errors": ["数据集声明必须为对象"]})
            continue
        dataset_id = entry.get("id")
        errors: list[str] = []
        declared_md5 = entry.get("original_md5")
        declared_sha = entry.get("sha256")
        if not isinstance(declared_md5, str) or not HASH_MD5_RE.fullmatch(declared_md5.lower()):
            errors.append("缺少合法的 original_md5")
        if declared_sha is not None and (
            not isinstance(declared_sha, str) or not HASH_SHA256_RE.fullmatch(declared_sha.lower())
        ):
            errors.append("sha256 格式非法")
        path_value = (
            entry.get("path")
            or entry.get("original_path")
            or entry.get("file")
            or entry.get("local_path")
        )
        if not isinstance(path_value, str) or not path_value.strip():
            errors.append("缺少数据集路径声明")
            results.append({"ok": False, "id": dataset_id, "errors": errors})
            continue
        target = Path(path_value)
        if not target.is_absolute():
            target = exp_root / target
        try:
            target.resolve().relative_to(exp_root.resolve())
        except ValueError:
            errors.append("数据集路径越出实验根")
            results.append({"ok": False, "id": dataset_id, "errors": errors})
            continue
        if not target.is_file():
            errors.append("数据集文件不存在")
            results.append({"ok": False, "id": dataset_id, "errors": errors})
            continue
        actual_md5 = md5_file(target)
        if isinstance(declared_md5, str) and actual_md5 != declared_md5.lower():
            errors.append("原始数据 MD5 不一致")
        actual_sha = None
        if isinstance(declared_sha, str):
            actual_sha = sha256_file(target)
            if actual_sha != declared_sha.lower():
                errors.append("原始数据 SHA-256 不一致")
        results.append(
            {
                "ok": not errors,
                "id": dataset_id,
                "path": path_value,
                "md5": actual_md5,
                "sha256": actual_sha,
                "errors": errors,
            }
        )
    return results


# ---------------------------------------------------------------------------
# 判定书数字包一致性回查
# ---------------------------------------------------------------------------


def _normalize_replay(replay_results: Any) -> dict[str, dict[str, Any]]:
    if replay_results is None:
        return {}
    if not isinstance(replay_results, Mapping):
        return {}
    normalized: dict[str, dict[str, Any]] = {}
    for run_id, payload in replay_results.items():
        if isinstance(payload, Mapping):
            metrics = payload.get("metrics") if isinstance(payload.get("metrics"), Mapping) else payload
            normalized[str(run_id)] = dict(metrics)
    return normalized


def verify_decision_pack(
    decision_pack: Mapping[str, Any],
    snapshot: Mapping[str, Any],
    *,
    replay_results: Any = None,
) -> dict[str, Any]:
    """比对判定书数字包、快照条目/bindings 与可选 ``--replay`` 结果。"""
    if not isinstance(decision_pack, Mapping):
        raise ValidationError("判定书数字包必须为对象")
    if not isinstance(snapshot, Mapping):
        raise ValidationError("快照必须为对象")
    differences: list[dict[str, Any]] = []
    if decision_pack.get("schema_version") != 1:
        differences.append(
            {
                "code": "schema_version",
                "expected": 1,
                "actual": decision_pack.get("schema_version"),
            }
        )
    snapshot_version = snapshot.get("version")
    declared_snapshot = decision_pack.get("snapshot_version")
    if declared_snapshot is not None and declared_snapshot != snapshot_version:
        differences.append(
            {
                "code": "snapshot_version_mismatch",
                "expected": snapshot_version,
                "actual": declared_snapshot,
            }
        )

    entries = snapshot.get("entries") or []
    bindings = snapshot.get("bindings") or []
    active_entries: dict[str, Mapping[str, Any]] = {}
    retracted_entries: set[str] = set()
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, Mapping):
            continue
        run_id = str(entry.get("run_id") or "")
        if not run_id:
            continue
        if entry.get("status") == "retracted" or entry.get("retraction"):
            retracted_entries.add(run_id)
        else:
            active_entries[run_id] = entry

    binding_index: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    binding_by_run_metric: dict[tuple[str, str], Mapping[str, Any]] = {}
    for binding in bindings if isinstance(bindings, list) else []:
        if not isinstance(binding, Mapping):
            continue
        claim_id = str(binding.get("claim_id") or "")
        run_id = str(binding.get("run_id") or "")
        metric = str(binding.get("metric") or "")
        binding_index[(claim_id, run_id, metric)] = binding
        binding_by_run_metric[(run_id, metric)] = binding

    replay = _normalize_replay(replay_results)
    numbers = decision_pack.get("numbers") or []
    checked = 0
    excluded_retracted: list[str] = []
    for number in numbers if isinstance(numbers, list) else []:
        if not isinstance(number, Mapping):
            differences.append({"code": "invalid_number_entry"})
            continue
        checked += 1
        number_id = str(number.get("number_id") or "")
        claim_id = str(number.get("claim_id") or "")
        run_id = str(number.get("run_id") or "")
        metric = str(number.get("metric") or "")
        value = number.get("value")
        n = number.get("n")

        if not number_id or not claim_id or not run_id or not metric:
            differences.append(
                {
                    "code": "missing_fields",
                    "number_id": number_id,
                    "run_id": run_id,
                }
            )
            continue
        if run_id in retracted_entries:
            excluded_retracted.append(run_id)
            differences.append(
                {
                    "code": "retracted_run",
                    "number_id": number_id,
                    "run_id": run_id,
                }
            )
            continue
        if run_id not in active_entries:
            differences.append(
                {
                    "code": "missing_run_entry",
                    "number_id": number_id,
                    "run_id": run_id,
                }
            )
            continue
        binding = binding_index.get((claim_id, run_id, metric)) or binding_by_run_metric.get(
            (run_id, metric)
        )
        if binding is None:
            differences.append(
                {
                    "code": "missing_binding",
                    "number_id": number_id,
                    "claim_id": claim_id,
                    "run_id": run_id,
                    "metric": metric,
                }
            )
        else:
            expected_value = binding.get("value")
            comparison = guard(value, expected_value, {"mode": "bitwise"})
            if not comparison.passed:
                differences.append(
                    {
                        "code": "value_mismatch",
                        "number_id": number_id,
                        "expected": expected_value,
                        "actual": value,
                        "source": "binding",
                    }
                )
            expected_n = binding.get("n")
            if n is not None and expected_n is not None:
                try:
                    n_matches = int(n) == int(expected_n)
                except (TypeError, ValueError):
                    n_matches = False
                if not n_matches:
                    differences.append(
                        {
                            "code": "sample_count_mismatch",
                            "number_id": number_id,
                            "expected": expected_n,
                            "actual": n,
                        }
                    )
        if replay:
            run_replay = replay.get(run_id)
            if run_replay is not None:
                if metric not in run_replay:
                    differences.append(
                        {
                            "code": "missing_replay_metric",
                            "number_id": number_id,
                            "run_id": run_id,
                            "metric": metric,
                        }
                    )
                else:
                    replay_comparison = guard(value, run_replay[metric], {"mode": "bitwise"})
                    if not replay_comparison.passed:
                        differences.append(
                            {
                                "code": "replay_mismatch",
                                "number_id": number_id,
                                "expected": run_replay[metric],
                                "actual": value,
                            }
                        )
    return {
        "ok": not differences,
        "checked": checked,
        "differences": differences,
        "excluded_retracted": sorted(set(excluded_retracted)),
        "snapshot_version": snapshot_version,
    }


# ---------------------------------------------------------------------------
# Git 状态与签名 Tag 辅助
# ---------------------------------------------------------------------------


def _run_git(root: Path, args: Sequence[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def collect_git_state(root: Path) -> dict[str, Any]:
    """采集干净树权威门槛所需的 ``git_commit``/``git_dirty``/``git_untracked_count``。"""
    root = Path(root)
    try:
        top = _run_git(root, ["rev-parse", "--show-toplevel"])
    except OSError as exc:
        raise PreconditionError("git 不可用或仓库根目录无效", code="GIT_UNAVAILABLE") from exc
    if top.returncode != 0:
        raise PreconditionError("当前目录不在 Git 仓库中", code="GIT_REPO_MISSING")
    commit_proc = _run_git(root, ["rev-parse", "HEAD"])
    git_commit = (
        commit_proc.stdout.decode("utf-8", errors="replace").strip()
        if commit_proc.returncode == 0
        else None
    )
    status_proc = _run_git(root, ["status", "--porcelain", "--untracked-files=normal"])
    if status_proc.returncode != 0:
        raise PreconditionError("无法读取 Git 工作树状态", code="GIT_STATUS_FAILED")
    dirty = False
    untracked = 0
    untracked_files: list[str] = []
    for raw_line in status_proc.stdout.decode("utf-8", errors="replace").splitlines():
        if not raw_line.strip():
            continue
        if raw_line.startswith("??"):
            untracked += 1
            untracked_files.append(raw_line[2:].strip())
        else:
            dirty = True
    return {
        "git_root": str(top.stdout.decode("utf-8", errors="replace").strip()),
        "git_commit": git_commit,
        "git_dirty": dirty,
        "git_untracked_count": untracked,
        "untracked_files": untracked_files,
    }


def verify_signed_tag(root: Path, tag: str, *, expected_commit: str | None = None) -> dict[str, Any]:
    """校验 annotated/signed Tag、GPG/SSH 签名有效且指向预期提交。"""
    if not tag:
        raise PreconditionError("缺少签名 Tag 名称", code="TAG_MISSING")
    type_proc = _run_git(root, ["cat-file", "-t", f"refs/tags/{tag}"])
    if type_proc.returncode != 0:
        raise PreconditionError(f"Tag 不存在: {tag}", code="TAG_MISSING")
    tag_type = type_proc.stdout.decode("utf-8", errors="replace").strip()
    if tag_type != "tag":
        raise PreconditionError(
            f"Tag {tag} 不是 annotated/signed Tag", code="TAG_NOT_ANNOTATED"
        )
    verify_proc = _run_git(root, ["tag", "-v", tag])
    if verify_proc.returncode != 0:
        raise PreconditionError(f"Tag {tag} 签名验证失败", code="TAG_SIGNATURE_INVALID")
    commit_proc = _run_git(root, ["rev-list", "-n", "1", tag])
    if commit_proc.returncode != 0:
        raise PreconditionError(f"无法解析 Tag {tag} 指向的提交", code="TAG_INVALID")
    tag_commit = commit_proc.stdout.decode("utf-8", errors="replace").strip()
    if expected_commit and tag_commit != expected_commit:
        raise PreconditionError(
            f"Tag {tag} 指向提交与冻结提交不一致", code="TAG_COMMIT_MISMATCH"
        )
    return {
        "anchor_tag": tag,
        "anchor_commit": tag_commit,
        "tag_type": tag_type,
        "signature_verified": True,
    }


def git_blob_sha256(root: Path, commit: str, relative_path: str) -> str | None:
    proc = _run_git(root, ["show", f"{commit}:{relative_path}"])
    if proc.returncode != 0:
        return None
    return sha256_bytes(proc.stdout)
