"""L3 执行、后置复验与 escape.jsonl 审计。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from lxml import etree

from formatter.engines.standalone_xml import STORY_PART_RE, W14_NS, W_NS, run_s0a_preflight
from formatter.errors import FormatterError
from formatter.escape.ast_guard import validate_escape_script
from formatter.escape.request import EscapeRequest, L3Config, assert_request_approved
from formatter.escape.sandbox import WindowsEscapeSandbox, _append_audit

_HEX8 = re.compile(r"^[0-9A-Fa-f]{8}$")
_RESERVED = {"00000000", "FFFFFFFF"}
_W = f"{{{W_NS}}}"
_W14 = f"{{{W14_NS}}}"


@dataclass(frozen=True)
class EscapeResult:
    request_id: str
    script_sha256: str
    output_sha256: str
    reuse_count: int
    promote_to_l2_hint: bool
    request: EscapeRequest


def _parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=False)


def _zip_payloads(path: Path) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise FormatterError("ESCAPE_POSTCHECK_FAILED", "DOCX 存在重复 ZIP 条目")
            return {name: archive.read(name) for name in names}
    except (OSError, zipfile.BadZipFile) as exc:
        raise FormatterError("ESCAPE_POSTCHECK_FAILED", "DOCX ZIP 损坏", details={"cause": str(exc)}) from exc


def _validate_xml(path: Path) -> dict[str, bytes]:
    run_s0a_preflight(path)
    payloads = _zip_payloads(path)
    for name, data in payloads.items():
        if name.endswith((".xml", ".rels")):
            try:
                etree.fromstring(data, parser=_parser())
            except etree.XMLSyntaxError as exc:
                raise FormatterError("ESCAPE_POSTCHECK_FAILED", f"OOXML XML 损坏: {name}", details={"cause": str(exc)}) from exc
    return payloads


def _para_ids(payloads: Mapping[str, bytes]) -> tuple[dict[str, str], dict[str, str]]:
    ids: dict[str, str] = {}
    texts: dict[str, str] = {}
    for name, data in sorted(payloads.items()):
        if not STORY_PART_RE.match(name):
            continue
        root = etree.fromstring(data, parser=_parser())
        paragraphs = list(root.iter(_W + "p"))
        texts[name] = "".join("".join(paragraph.itertext()) for paragraph in paragraphs)
        for index, paragraph in enumerate(paragraphs):
            value = paragraph.get(_W14 + "paraId")
            if value is None:
                continue
            if not _HEX8.fullmatch(value) or value.upper() in _RESERVED or value.upper() in ids:
                raise FormatterError("ESCAPE_POSTCHECK_FAILED", "paraId 非法或重复", details={"part": name, "paraId": value})
            ids[f"{name}:{index}"] = value.upper()
    return ids, texts


def _check_para_ids(before: Mapping[str, str], after_payloads: Mapping[str, bytes]) -> None:
    after, _ = _para_ids(after_payloads)
    for key, value in before.items():
        if key not in after:
            raise FormatterError("ESCAPE_POSTCHECK_FAILED", "原有段落丢失", details={"paragraph": key})
        if after[key] != value:
            raise FormatterError("ESCAPE_POSTCHECK_FAILED", "原有 paraId 未守恒", details={"paragraph": key, "before": value, "after": after[key]})


def _check_content(before: Mapping[str, str], after_payloads: Mapping[str, bytes]) -> None:
    _, after = _para_ids(after_payloads)
    if before != after:
        raise FormatterError("ESCAPE_POSTCHECK_FAILED", "文本指纹发生变化，但申请未授权内容修改")


def _postcheck(path: Path, before_ids: Mapping[str, str], before_text: Mapping[str, str], allow_content_change: bool) -> dict[str, bytes]:
    try:
        payloads = _validate_xml(path)
    except FormatterError as exc:
        raise FormatterError("ESCAPE_POSTCHECK_FAILED", "L3 产物 S0a 复验失败", details={"cause": exc.to_dict()}) from exc
    _check_para_ids(before_ids, payloads)
    if not allow_content_change:
        _check_content(before_text, payloads)
    return payloads


def _audit_records(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                records.append(value)
    except OSError as exc:
        raise FormatterError("AUDIT_WRITE_FAILED", "逃生舱审计读取失败", details={"cause": str(exc)}) from exc
    return records


def _record(path: Path, payload: Mapping[str, object]) -> None:
    try:
        _append_audit(path, payload)
    except OSError as exc:
        raise FormatterError("AUDIT_WRITE_FAILED", "逃生舱审计写入失败", details={"cause": str(exc)}) from exc


def execute_escape_request(
    *,
    request: EscapeRequest | None,
    partial_docx: Path | str,
    config: L3Config | None = None,
    spec: Mapping[str, object] | bytes | str | None = None,
    sandbox: WindowsEscapeSandbox | None = None,
    audit_path: Path | str | None = None,
    plan_hash: str | None = None,
    timeout_seconds: float = 30.0,
    total_timeout_seconds: float = 120.0,
    protected_roots: tuple[Path, ...] = (),
) -> EscapeResult:
    """六道前置门禁 + 两趟沙箱执行 + 后置复验；失败保持原 staging 不变。"""
    path = Path(partial_docx).resolve()
    audit_file = Path(audit_path).resolve() if audit_path else path.parent.parent / "audit" / "escape.jsonl"
    started = time.monotonic()
    if config is None:
        config = L3Config()
    outputs: list[Path] = []
    previous_deadline = None
    sandbox_instance = sandbox
    try:
        if not config.enabled:
            raise FormatterError("ESCAPE_DISABLED", "L3 出厂关闭，需显式配置 enabled=True")
        assert_request_approved(
            request,
            script_sha256=request.script_sha256 if request else "",
            plan_hash=plan_hash if plan_hash is not None else request.plan_hash if request else "",
        )
        current_script_hash = validate_escape_script(request.script_source).script_sha256
        assert_request_approved(request, script_sha256=current_script_hash, plan_hash=plan_hash if plan_hash is not None else request.plan_hash)
        guard = validate_escape_script(request.script_source)
        if guard.violations:
            raise FormatterError("ESCAPE_AST_VIOLATION", "L3 脚本静态白名单校验失败", details={"violations": guard.violations})
        if not path.is_file():
            raise FormatterError("APPROVAL_MISMATCH", "staging/partial.docx 不存在")
        before_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if before_sha != request.before_sha256:
            raise FormatterError("APPROVAL_MISMATCH", "staging/partial.docx 在审批后发生变化", details={"before_sha256": request.before_sha256, "actual_sha256": before_sha})
        if sandbox_instance is None:
            sandbox_instance = WindowsEscapeSandbox(
                timeout_seconds=timeout_seconds,
                total_timeout_seconds=total_timeout_seconds,
                protected_roots=protected_roots,
            )
        # 探针失败直接抛 SANDBOX_UNAVAILABLE；无任何普通子进程回退。
        sandbox_instance._require()
        previous_deadline = sandbox_instance._deadline
        sandbox_instance._deadline = time.monotonic() + total_timeout_seconds
        before_payloads = _validate_xml(path)
        before_ids, before_text = _para_ids(before_payloads)
        first = sandbox_instance.execute(path, spec if spec is not None else {}, guard.normalized_source, timeout_seconds=timeout_seconds)
        outputs.append(first)
        _postcheck(first, before_ids, before_text, request.allow_content_change)
        first_sha = hashlib.sha256(first.read_bytes()).hexdigest()
        second = sandbox_instance.execute(first, spec if spec is not None else {}, guard.normalized_source, timeout_seconds=timeout_seconds)
        outputs.append(second)
        _postcheck(second, before_ids, before_text, request.allow_content_change)
        if hashlib.sha256(second.read_bytes()).hexdigest() != first_sha:
            raise FormatterError("ESCAPE_POSTCHECK_FAILED", "L3 二次幂等复跑结果不一致")
        records = _audit_records(audit_file)
        reuse_count = 1 + sum(
            1 for item in records
            if item.get("status") == "executed" and item.get("script_sha256") == request.script_sha256
        )
        fd, temporary_name = tempfile.mkstemp(prefix=".escape-", suffix=".docx", dir=path.parent)
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            temporary.write_bytes(first.read_bytes())
            if hashlib.sha256(temporary.read_bytes()).hexdigest() != first_sha:
                raise FormatterError("ESCAPE_POSTCHECK_FAILED", "封存副本哈希不一致")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        updated = request.model_copy(update={"status": "executed"})
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "request_id": request.request_id,
            "status": "executed",
            "declarative_attempt": request.declarative_attempt,
            "script_sha256": request.script_sha256,
            "plan_hash": request.plan_hash,
            "before_sha256": request.before_sha256,
            "output_sha256": first_sha,
            "approved_by": request.approved_by,
            "allow_content_change": request.allow_content_change,
            "reuse_count": reuse_count,
            "promote_to_l2_hint": reuse_count >= 3,
            "duration_seconds": round(time.monotonic() - started, 6),
        }
        _record(audit_file, record)
        return EscapeResult(
            request.request_id, request.script_sha256, first_sha, reuse_count,
            reuse_count >= 3, updated,
        )
    except Exception as exc:
        if request is not None:
            code = exc.code if isinstance(exc, FormatterError) else "INTERNAL_ERROR"
            try:
                _record(audit_file, {
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "request_id": request.request_id,
                    "status": "failed",
                    "error_code": code,
                    "script_sha256": request.script_sha256,
                    "plan_hash": request.plan_hash,
                    "message": str(exc),
                    "duration_seconds": round(time.monotonic() - started, 6),
                })
            except FormatterError:
                pass
        raise
    finally:
        if sandbox_instance is not None and previous_deadline is not None:
            sandbox_instance._deadline = previous_deadline
        for output in outputs:
            if hasattr(sandbox_instance, "cleanup_output"):
                sandbox_instance.cleanup_output(output)
