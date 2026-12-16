"""wp.fmt-spec/2 规范、来源表与 A0--A4 可复现哈希链。"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any, Literal, Mapping

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from formatter.errors import FormatterError
from formatter.io.fs import canonical_json, sha256_bytes

SCHEMA_VERSION = "wp.fmt-spec/2"
SPEC_ID_RE = re.compile(r"^sp_[0-9A-HJKMNP-TV-Z]{26}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

SourceChannel = Literal["template_observed", "user_explicit", "preset_fallback", "agent_derived"]
ConfidenceLevel = Literal["verified_com", "verified_xml", "inferred_low_sample", "missing_gap"]
SourceTemplateFormat = Literal["docx", "doc", "dotx", "dot"]


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, populate_by_name=True)


class UtcContractModel(ContractModel):
    pass


def _sha256(value: str) -> str:
    if not SHA256_RE.fullmatch(value):
        raise ValueError("必须为小写 SHA-256")
    return value


def _utc(value: str | datetime) -> str:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("UTC 时间必须带时区")
    return value.astimezone(timezone.utc).isoformat()


def _json_equal(left: Any, right: Any) -> bool:
    return canonical_json(left) == canonical_json(right)


def _validate_relative_file(name: str) -> str:
    path = PurePosixPath(name)
    if not name or path.is_absolute() or len(path.parts) != 1 or name in {".", ".."} or "\\" in name or ":" in name:
        raise ValueError("manifest 文件必须为包内单层相对路径")
    return name


class SourceTemplateMeta(UtcContractModel):
    source_path_display: str
    byte_size: int = Field(ge=0)
    tpl_sha256: str | None = None
    word_build: str | None = None
    source_format: SourceTemplateFormat | None = None
    converted_from: str | None = None
    doc_conversion: dict[str, Any] | None = None
    doc_conversion_lossy: bool = False
    extracted_at: str | None = None

    @field_validator("tpl_sha256")
    @classmethod
    def validate_hash(cls, value: str | None) -> str | None:
        return _sha256(value) if value is not None else None

    @field_validator("extracted_at")
    @classmethod
    def validate_time(cls, value: str | None) -> str | None:
        return _utc(value) if value is not None else None


class ExtractReport(UtcContractModel):
    tpl_sha256: str | None = None
    report_sha256: str | None = None
    styles: dict[str, Any] = Field(default_factory=dict)
    paragraphs: list[dict[str, Any]] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    evidence: dict[str, Any] = Field(default_factory=dict)
    sample_count: int = Field(default=0, ge=0)
    doc_conversion_lossy: bool = False
    extracted_at: str | None = None

    @field_validator("tpl_sha256", "report_sha256")
    @classmethod
    def validate_hash(cls, value: str | None) -> str | None:
        return _sha256(value) if value is not None else None

    @field_validator("extracted_at")
    @classmethod
    def validate_time(cls, value: str | None) -> str | None:
        return _utc(value) if value is not None else None


class SourceTableRow(UtcContractModel):
    rule_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    attribute: str = Field(min_length=1)
    template_value: Any = None
    recommended_default: Any = None
    source_channel: SourceChannel
    value_origin: str = Field(min_length=1)
    confidence: ConfidenceLevel
    final_value: Any = None
    decision: str = Field(min_length=1)
    confirmed_by: str | None = Field(default=None, min_length=1)
    evidence_refs: list[str] = Field(default_factory=list)


class SourceTable(UtcContractModel):
    report_sha256: str | None = None
    table_sha256: str | None = None
    rows: list[SourceTableRow] = Field(default_factory=list)

    @field_validator("report_sha256", "table_sha256")
    @classmethod
    def validate_hash(cls, value: str | None) -> str | None:
        return _sha256(value) if value is not None else None


class FormatRule(UtcContractModel):
    rule_id: str = Field(min_length=1)
    category: str = Field(min_length=1)
    attribute: str = Field(min_length=1)
    final_value: Any = Field(default=None, validation_alias=AliasChoices("final_value", "value", "expected"))
    source_channel: SourceChannel | None = None
    value_origin: str | None = None
    confidence: ConfidenceLevel | None = None
    decision: str | None = Field(default=None, min_length=1)
    confirmed_by: str | None = Field(default=None, min_length=1)
    evidence_refs: list[str] = Field(default_factory=list)


class SpecDerivations(UtcContractModel):
    tpl_sha256: str | None = None
    report_sha256: str | None = None
    table_sha256: str | None = None

    @field_validator("tpl_sha256", "report_sha256", "table_sha256")
    @classmethod
    def validate_hash(cls, value: str | None) -> str | None:
        return _sha256(value) if value is not None else None


class SpecConfirmation(UtcContractModel):
    spec_sha256: str
    table_sha256: str | None
    confirmed_by: str = Field(min_length=1)
    confirmed_at: str
    mode: str = Field(default="interactive", min_length=1)

    @field_validator("spec_sha256")
    @classmethod
    def validate_spec_hash(cls, value: str) -> str:
        return _sha256(value)

    @field_validator("table_sha256")
    @classmethod
    def validate_table_hash(cls, value: str | None) -> str | None:
        return _sha256(value) if value is not None else None

    @field_validator("confirmed_at")
    @classmethod
    def validate_time(cls, value: str) -> str:
        return _utc(value)


class FormatSpecV2(UtcContractModel):
    schema_version: Literal["wp.fmt-spec/2"] = SCHEMA_VERSION
    spec_id: str = Field(pattern=SPEC_ID_RE)
    parent_spec_id: str | None = Field(default=None, pattern=SPEC_ID_RE)
    rules: list[FormatRule] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    unresolved: list[dict[str, Any]] = Field(default_factory=list)
    derivations: SpecDerivations = Field(default_factory=SpecDerivations)
    confirmation: SpecConfirmation | None = None
    legacy_unverified: bool = False
    spec_sha256: str | None = None

    @field_validator("spec_sha256")
    @classmethod
    def validate_hash(cls, value: str | None) -> str | None:
        return _sha256(value) if value is not None else None

    @field_validator("rules")
    @classmethod
    def unique_rules(cls, rules: list[FormatRule]) -> list[FormatRule]:
        ids = [rule.rule_id for rule in rules]
        if len(ids) != len(set(ids)):
            raise ValueError("规则 rule_id 不得重复")
        return rules


class SpecManifest(UtcContractModel):
    schema_version: Literal["wp.fmt-spec-manifest/1"] = "wp.fmt-spec-manifest/1"
    spec_id: str = Field(pattern=SPEC_ID_RE)
    files: dict[str, str]

    @field_validator("files")
    @classmethod
    def validate_files(cls, files: dict[str, str]) -> dict[str, str]:
        for name, digest in files.items():
            _validate_relative_file(name)
            _sha256(digest)
        return files


class SpecBundle(UtcContractModel):
    """四件套的内存表示；落盘文件由 SpecStore 统一生成。"""
    source_template_meta: SourceTemplateMeta = Field(validation_alias=AliasChoices("source_template_meta", "source_template", "meta"))
    extract_report: ExtractReport = Field(validation_alias=AliasChoices("extract_report", "report"))
    source_table: SourceTable | None = None
    format_spec: FormatSpecV2 = Field(validation_alias=AliasChoices("format_spec", "spec"))


class NeedsConfirmationError(FormatterError):
    def __init__(self, message: str, *, details: dict[str, Any] | None = None):
        super().__init__("DECISION_STALE", message, details=details)
        self.code = "NEEDS_CONFIRMATION"

    @property
    def exit_code(self) -> int:
        return 2


def _broken(message: str, **details: Any) -> FormatterError:
    return FormatterError("SPEC_CHAIN_BROKEN", message, details=details)


def _dump(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json", exclude_none=False)
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError("规范对象必须为 Pydantic 模型或映射")


def _without_self(value: Any, field: str) -> dict[str, Any]:
    payload = _dump(value)
    payload.pop(field, None)
    return payload


def compute_report_sha256(report: ExtractReport | Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json(_without_self(report, "report_sha256")).encode("utf-8"))


def compute_table_sha256(table: SourceTable | Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json(_without_self(table, "table_sha256")).encode("utf-8"))


def compute_spec_sha256(spec: FormatSpecV2 | Mapping[str, Any]) -> str:
    payload = _dump(spec)
    # confirmation 与 spec_sha256 均排除；derivations 必须参与哈希。
    payload.pop("confirmation", None)
    payload.pop("spec_sha256", None)
    return sha256_bytes(canonical_json(payload).encode("utf-8"))


def compute_reference_cache_key(
    spec_sha256: str, compiler_fp: str, pandoc_ver: str, platform_id: str
) -> str:
    _sha256(spec_sha256)
    for value in (compiler_fp, pandoc_ver, platform_id):
        if not value or "\0" in value:
            raise ValueError("缓存键参数必须为非空且不含 NUL 的字符串")
    payload = "wp.fmt-cache/1\0" + spec_sha256 + compiler_fp + pandoc_ver + platform_id
    return sha256_bytes(payload.encode("utf-8"))


def _issue(code: str, message: str, **details: Any) -> None:
    if code == "NEEDS_CONFIRMATION":
        raise NeedsConfirmationError(message, details=details)
    raise FormatterError(code, message, details=details)


def _conflicts_cover(spec: FormatSpecV2, row: SourceTableRow) -> bool:
    for conflict in spec.conflicts:
        if conflict.get("rule_id") != row.rule_id:
            continue
        if "final_value" in conflict:
            selected = conflict["final_value"]
        elif "selected_value" in conflict:
            selected = conflict["selected_value"]
        elif "user_value" in conflict:
            selected = conflict["user_value"]
        else:
            return False
        if not _json_equal(selected, row.final_value):
            continue
        return True
    return False


def validate_source_table(
    table: SourceTable | Mapping[str, Any],
    spec: FormatSpecV2 | Mapping[str, Any],
    has_template: bool = True,
) -> None:
    table = table if isinstance(table, SourceTable) else SourceTable.model_validate(table)
    spec = spec if isinstance(spec, FormatSpecV2) else FormatSpecV2.model_validate(spec)
    ids = [rule.rule_id for rule in spec.rules]
    row_ids = [row.rule_id for row in table.rows]
    if len(row_ids) != len(set(row_ids)) or set(row_ids) != set(ids):
        _issue("SPEC_CHAIN_BROKEN", "T2 来源表必须与规范规则逐行完备且无重复", rule_ids=ids, table_rule_ids=row_ids)
    rules = {rule.rule_id: rule for rule in spec.rules}
    for row in table.rows:
        rule = rules[row.rule_id]
        if row.category != rule.category or row.attribute != rule.attribute:
            _issue("SPEC_CHAIN_BROKEN", "T2 来源表类别或属性与规则不一致", rule_id=row.rule_id)
        if not _json_equal(row.final_value, rule.final_value):
            _issue("SPEC_CHAIN_BROKEN", "T2 来源表最终值与规范不一致", rule_id=row.rule_id)
        if rule.source_channel is not None and rule.source_channel != row.source_channel:
            _issue("SPEC_CHAIN_BROKEN", "T1 规则与来源表通道不一致", rule_id=row.rule_id)
        if rule.confidence is not None and rule.confidence != row.confidence:
            _issue("SPEC_CHAIN_BROKEN", "T1 规则与来源表置信度不一致", rule_id=row.rule_id)
        # T4：用户显式值必须记录确认人，并与规范确认机制一致。
        if row.source_channel == "user_explicit":
            if not row.confirmed_by:
                _issue("NEEDS_CONFIRMATION", "T4 用户显式值必须记录确认人", rule_id=row.rule_id)
            if spec.confirmation is not None and spec.confirmation.confirmed_by != row.confirmed_by:
                _issue("SPEC_CHAIN_BROKEN", "T4 用户显式确认人与规范确认机制不一致", rule_id=row.rule_id)
        # T4：用户覆盖模板值时，冲突必须保留在规范中。
        if row.source_channel == "user_explicit" and not _json_equal(row.template_value, row.final_value):
            if not _conflicts_cover(spec, row):
                _issue("SPEC_CHAIN_BROKEN", "T4 用户覆盖模板值必须记录规范冲突", rule_id=row.rule_id)
        # T3：缺口与推荐默认值并列展示；未决行不得携带确认人。
        if row.decision == "unresolved" and row.confidence in {"missing_gap", "inferred_low_sample"}:
            if row.confirmed_by is not None:
                _issue("SPEC_CHAIN_BROKEN", "T3 未决缺口不得携带确认人", rule_id=row.rule_id)
            if row.confidence == "missing_gap" and row.final_value is not None:
                _issue("SPEC_CHAIN_BROKEN", "T3 未决缺口不得携带最终值", rule_id=row.rule_id)
            if row.source_channel == "preset_fallback" and row.recommended_default is None:
                _issue("SPEC_CHAIN_BROKEN", "T3 预设缺口必须并列推荐默认值", rule_id=row.rule_id)
            if row.source_channel not in {"preset_fallback", "agent_derived"}:
                _issue("SPEC_CHAIN_BROKEN", "T3 未决缺口必须保持预设或推导通道", rule_id=row.rule_id)
            continue
        # T3：有模板且存在缺口时，采用默认值必须显式拍板。
        if has_template and row.confidence == "missing_gap" and row.source_channel == "preset_fallback":
            if row.decision != "user_selected_default" or not row.confirmed_by:
                _issue("NEEDS_CONFIRMATION", "T3 模板缺口采用默认值需要用户显式确认", rule_id=row.rule_id)
        # T5：已决来源行不得以 None 作为最终值；未决缺口走未决/显式确认路径。
        if row.final_value is None and row.confidence != "missing_gap":
            _issue("SPEC_CHAIN_BROKEN", "T5 已决来源行 final_value 不得为空", rule_id=row.rule_id)
        # T5：联合一致性。
        if row.source_channel == "template_observed":
            if row.confidence not in {"verified_com", "verified_xml"}:
                _issue("SPEC_CHAIN_BROKEN", "T5 模板观测必须具有 COM/XML 验证置信度", rule_id=row.rule_id)
            if not _json_equal(row.final_value, row.template_value):
                _issue("SPEC_CHAIN_BROKEN", "T5 模板观测最终值必须等于模板值", rule_id=row.rule_id)
        if row.source_channel == "preset_fallback":
            if row.recommended_default is None or row.final_value is None:
                _issue("SPEC_CHAIN_BROKEN", "T5 预设通道最终值与推荐默认值不得为空", rule_id=row.rule_id)
            if not _json_equal(row.final_value, row.recommended_default):
                _issue("SPEC_CHAIN_BROKEN", "T5 预设通道最终值必须等于推荐默认值", rule_id=row.rule_id)
            if has_template and not row.confirmed_by:
                _issue("NEEDS_CONFIRMATION", "T5 有模板时采用默认值需要用户确认", rule_id=row.rule_id)
        if row.source_channel == "agent_derived" and not row.confirmed_by:
            _issue("NEEDS_CONFIRMATION", "T5 Agent 推导值需要用户确认", rule_id=row.rule_id)


def _markdown_cell(value: Any) -> str:
    if value is None:
        return "null"
    text = value if isinstance(value, str) else canonical_json(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\r", "").replace("\n", "<br>")


def render_source_table_markdown(table: SourceTable | Mapping[str, Any]) -> str:
    table = table if isinstance(table, SourceTable) else SourceTable.model_validate(table)
    columns = [
        "rule_id", "category", "attribute", "template_value", "recommended_default",
        "source_channel", "value_origin", "confidence", "final_value", "decision",
        "confirmed_by", "evidence_refs",
    ]
    lines = ["| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in table.rows:
        values = [_markdown_cell(getattr(row, column)) for column in columns]
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines) + "\n"


def _lookup(document: Any, path: str) -> tuple[bool, Any]:
    if not path:
        return False, None
    current = document
    # 同时支持 JSON Pointer 与点分路径；键名本身含点时优先精确匹配。
    if path in document if isinstance(document, dict) else False:
        return True, document[path]
    if path.startswith("/"):
        parts = [part.replace("~1", "/").replace("~0", "~") for part in path[1:].split("/")]
    else:
        parts = path.split(".")
    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return False, None
    return True, current


def _evidence_value(report: ExtractReport, row: SourceTableRow, ref: str) -> tuple[bool, Any]:
    for document in (report.evidence, report.styles, {"paragraphs": report.paragraphs}):
        found, value = _lookup(document, ref)
        if found:
            return True, value
    # 证据可按 rule_id 索引，值可直接是观测值或带 value 字段的记录。
    for document in (report.evidence, report.styles):
        if isinstance(document, dict) and row.rule_id in document:
            record = document[row.rule_id]
            if isinstance(record, dict) and ref in record:
                return True, record[ref]
            return True, record.get("value", record.get("observed")) if isinstance(record, dict) else record
    return False, None


def _row_provenance_matches(report: ExtractReport, row: SourceTableRow) -> bool:
    if row.source_channel != "template_observed":
        return True
    for ref in row.evidence_refs:
        found, value = _evidence_value(report, row, ref)
        if not found:
            continue
        if isinstance(value, dict) and "value" in value:
            value = value["value"]
        if _json_equal(value, row.template_value):
            return True
    # 无显式引用时，仅接受带 rule_id 且可直接复现的证据，避免猜测样式语义。
    for document in (report.evidence, report.styles):
        if isinstance(document, dict) and row.rule_id in document:
            record = document[row.rule_id]
            if isinstance(record, dict) and "value" in record:
                return _json_equal(record["value"], row.template_value)
    return False


def verify_spec_chain(
    source_template_meta: SourceTemplateMeta | Mapping[str, Any] | None = None,
    extract_report: ExtractReport | Mapping[str, Any] | None = None,
    source_table: SourceTable | Mapping[str, Any] | None = None,
    spec: FormatSpecV2 | Mapping[str, Any] | None = None,
    *,
    source_template_bytes: bytes | None = None,
    expected_tpl_sha256: str | None = None,
    manifest_files: Mapping[str, str] | None = None,
    physical_files: Mapping[str, bytes] | None = None,
    validate_decisions: bool = True,
    bundle: SpecBundle | Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """校验 A0--A3 与可选物理清单；A4 缓存键由独立函数计算。"""
    if bundle is not None:
        bundle = bundle if isinstance(bundle, SpecBundle) else SpecBundle.model_validate(bundle)
        source_template_meta = bundle.source_template_meta
        extract_report = bundle.extract_report
        source_table = bundle.source_table
        spec = bundle.format_spec
    try:
        meta = source_template_meta if isinstance(source_template_meta, SourceTemplateMeta) else SourceTemplateMeta.model_validate(source_template_meta)
        report = extract_report if isinstance(extract_report, ExtractReport) else ExtractReport.model_validate(extract_report)
        table = source_table if isinstance(source_table, SourceTable) else SourceTable.model_validate(source_table)
        format_spec = spec if isinstance(spec, FormatSpecV2) else FormatSpecV2.model_validate(spec)
    except (TypeError, ValueError) as exc:
        raise _broken("规范包 Schema 无效", reason=str(exc)) from exc

    if source_template_bytes is not None:
        actual_tpl = sha256_bytes(source_template_bytes)
        if meta.tpl_sha256 is not None and actual_tpl != meta.tpl_sha256:
            _issue("DECISION_STALE", "源模板字节已变化，旧确认失效", expected=meta.tpl_sha256, actual=actual_tpl)
        if actual_tpl != report.tpl_sha256:
            raise _broken("A0/A1 源模板字节与提取报告不一致")
    if expected_tpl_sha256 is not None:
        _sha256(expected_tpl_sha256)
        if meta.tpl_sha256 != expected_tpl_sha256:
            _issue("DECISION_STALE", "源模板已变化，旧决策失效", expected=expected_tpl_sha256, actual=meta.tpl_sha256)
    if meta.tpl_sha256 != report.tpl_sha256:
        raise _broken("A0/A1 tpl_sha256 不一致")
    if report.report_sha256 != compute_report_sha256(report):
        raise _broken("A1 report_sha256 与提取报告内容不一致")
    if table.report_sha256 != report.report_sha256:
        raise _broken("A1/A2 report_sha256 绑定不一致")
    if table.table_sha256 != compute_table_sha256(table):
        raise _broken("A2 table_sha256 与来源表内容不一致")
    derivations = format_spec.derivations
    if (derivations.tpl_sha256, derivations.report_sha256, derivations.table_sha256) != (
        meta.tpl_sha256, report.report_sha256, table.table_sha256,
    ):
        raise _broken("A2/A3 derivations 与上游哈希不一致")
    if format_spec.spec_sha256 != compute_spec_sha256(format_spec):
        raise _broken("A3 spec_sha256 与规范内容不一致")
    if validate_decisions:
        validate_source_table(table, format_spec, has_template=meta.tpl_sha256 is not None)
        for row in table.rows:
            if not _row_provenance_matches(report, row):
                _issue("PROVENANCE_FORGERY", "模板观测值无法由提取证据复现", rule_id=row.rule_id)
    confirmation = format_spec.confirmation
    if confirmation is not None:
        if confirmation.spec_sha256 != format_spec.spec_sha256 or confirmation.table_sha256 != table.table_sha256:
            _issue("DECISION_STALE", "确认未绑定当前规范与用户所见来源表")
    if physical_files is not None and manifest_files is not None:
        expected_names = set(physical_files)
        manifest_names = set(manifest_files)
        if expected_names != manifest_names:
            raise _broken("manifest 必须覆盖包内全部物理文件", missing=sorted(manifest_names - expected_names), extra=sorted(expected_names - manifest_names))
        for name, content in physical_files.items():
            if sha256_bytes(content) != manifest_files[name]:
                raise _broken("manifest 文件哈希不匹配", path=name)
    return {
        "tpl_sha256": meta.tpl_sha256 or "",
        "report_sha256": report.report_sha256 or "",
        "table_sha256": table.table_sha256 or "",
        "spec_sha256": format_spec.spec_sha256 or "",
    }


def _legacy_spec_id(payload: Mapping[str, Any]) -> str:
    digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).digest()
    number = int.from_bytes(digest, "big")
    alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
    encoded = ""
    for _ in range(26):
        number, remainder = divmod(number, 32)
        encoded = alphabet[remainder] + encoded
    return "sp_" + encoded


def import_spec_v1(v1_payload: Mapping[str, Any], evidence: Mapping[str, Any] | None = None) -> FormatSpecV2:
    """只读迁移 /1；不生成或推测缺失的上游证据哈希。"""
    evidence = dict(evidence or {})
    evidence.setdefault("spec_id", _legacy_spec_id(v1_payload))
    if v1_payload.get("schema_version") != "wp.fmt-spec/1":
        raise _broken("仅支持导入 wp.fmt-spec/1")
    raw_rules = v1_payload.get("rules", [])
    if not isinstance(raw_rules, list):
        raise _broken("/1 rules 必须为列表")
    mapped_rows: list[dict[str, Any]] = []
    table_by_id: dict[str, Any] = {}
    table_payload = evidence.get("source_table")
    if table_payload is not None:
        candidate = table_payload if isinstance(table_payload, SourceTable) else SourceTable.model_validate(table_payload)
        table_by_id = {row.rule_id: row for row in candidate.rows}
    for raw in raw_rules:
        if not isinstance(raw, dict) or not raw.get("rule_id"):
            raise _broken("/1 规则必须包含 rule_id")
        source = raw.get("source") or {}
        old_channel = source.get("channel", "agent_inline") if isinstance(source, dict) else "agent_inline"
        row = table_by_id.get(raw["rule_id"])
        if old_channel in {"reference_a", "reference_b"}:
            channel: SourceChannel = "template_observed"
            origin = "legacy:" + old_channel
        elif old_channel == "school_config":
            channel = "user_explicit"
            origin = "legacy:school_config"
        else:
            channel = row.source_channel if row is not None and row.source_channel in {"preset_fallback", "agent_derived"} else "agent_derived"
            origin = "legacy:agent_inline"
        confidence = row.confidence if row is not None else (
            "inferred_low_sample" if channel == "template_observed" else "missing_gap"
        )
        mapped_rows.append({
            "rule_id": raw["rule_id"], "category": raw.get("category", "legacy"),
            "attribute": raw.get("attribute", "value"), "final_value": raw.get("expected"),
            "source_channel": channel, "value_origin": origin, "confidence": confidence,
            "decision": "unresolved", "confirmed_by": None, "evidence_refs": [],
        })
    meta_payload = evidence.get("source_template", evidence.get("source_template_meta"))
    report_payload = evidence.get("extract_report", evidence.get("report"))
    table_payload = evidence.get("source_table")
    try:
        meta = meta_payload if isinstance(meta_payload, SourceTemplateMeta) else SourceTemplateMeta.model_validate(meta_payload) if meta_payload is not None else None
        report = report_payload if isinstance(report_payload, ExtractReport) else ExtractReport.model_validate(report_payload) if report_payload is not None else None
        table = table_payload if isinstance(table_payload, SourceTable) else SourceTable.model_validate(table_payload) if table_payload is not None else None
    except ValueError as exc:
        raise _broken("/1 导入证据 Schema 无效", reason=str(exc)) from exc
    complete = meta is not None and report is not None and table is not None and meta.tpl_sha256 is not None
    if complete:
        assert meta is not None and report is not None and table is not None
        migrated = FormatSpecV2(
            spec_id=evidence["spec_id"], parent_spec_id=None,
            rules=mapped_rows, conflicts=v1_payload.get("conflicts", []),
            unresolved=v1_payload.get("unresolved", []),
            derivations={"tpl_sha256": meta.tpl_sha256, "report_sha256": report.report_sha256, "table_sha256": table.table_sha256},
            legacy_unverified=False,
        )
        verify_spec_chain(meta, report, table, migrated, validate_decisions=True)
        migrated.spec_sha256 = compute_spec_sha256(migrated)
        return migrated
    return FormatSpecV2(
        spec_id=evidence["spec_id"], parent_spec_id=None, rules=mapped_rows,
        conflicts=v1_payload.get("conflicts", []), unresolved=v1_payload.get("unresolved", []),
        derivations={
            "tpl_sha256": meta.tpl_sha256 if meta else None,
            "report_sha256": report.report_sha256 if report else None,
            "table_sha256": table.table_sha256 if table else None,
        },
        confirmation=None, legacy_unverified=True, spec_sha256=None,
    )
