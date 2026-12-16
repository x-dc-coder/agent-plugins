"""Phase registry, FixPlanV2 contracts and deterministic plan compilation."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from formatter.errors import FormatterError
from formatter.io.fs import canonical_json, sha256_bytes

PHASES = ("S0a", "S0b", "S1", "S2", "S3", "S4", "S5", "S6", "S7")
PhaseName = Literal["S0a", "S0b", "S1", "S2", "S3", "S4", "S5", "S6", "S7"]
EngineName = Literal["ooxml", "com"]

OPERATION_PHASES: dict[str, str] = {
    "preflight": "S0a",
    "convert_compat": "S0b",
    "section_setup": "S1",
    "section_break": "S1",
    "cover_merge": "S1",
    "style_define": "S2",
    "paragraph_format": "S3",
    "run_format": "S3",
    "keep_next": "S3",
    "header_footer": "S4",
    "page_number": "S4",
    "table_format": "S5",
    "caption": "S5",
    "bookmark": "S5",
    "static_numbering": "S5",
    "caption_seq": "S5",
    "seq_caption": "S5",
    "update_fields": "S6",
    "update_toc": "S6",
    "postfill_run_font": "S7",
    "postfill_hyperlink_style": "S7",
    "postfill_footnote_numfmt": "S7",
}
OPERATION_KINDS: tuple[str, ...] = tuple(OPERATION_PHASES)


@dataclass(frozen=True)
class PhaseSpec:
    phase: str
    engine: EngineName
    order: int
    allow_changes_structure: bool
    allowed_kinds: tuple[str, ...]

    @property
    def changes_structure_allowed(self) -> bool:
        return self.allow_changes_structure

    @property
    def changes_structure(self) -> bool:
        return self.allow_changes_structure


def _phase_spec(
    phase: str, engine: EngineName, order: int, allow_changes_structure: bool
) -> PhaseSpec:
    kinds = tuple(kind for kind, owner_phase in OPERATION_PHASES.items() if owner_phase == phase)
    return PhaseSpec(
        phase=phase,
        engine=engine,
        order=order,
        allow_changes_structure=allow_changes_structure,
        allowed_kinds=kinds,
    )


PHASE_REGISTRY: dict[str, PhaseSpec] = {
    spec.phase: spec
    for spec in (
        _phase_spec("S0a", "ooxml", 0, False),
        _phase_spec("S0b", "com", 1, False),
        _phase_spec("S1", "com", 2, True),
        _phase_spec("S2", "com", 3, False),
        _phase_spec("S3", "com", 4, False),
        _phase_spec("S4", "com", 5, False),
        _phase_spec("S5", "com", 6, True),
        _phase_spec("S6", "com", 7, False),
        _phase_spec("S7", "ooxml", 8, False),
    )
}


def _normalize_sha(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("sha256 必须为字符串")
    normalized = value.strip().lower()
    if len(normalized) != 64 or any(ch not in "0123456789abcdef" for ch in normalized):
        raise ValueError("sha256 必须为 64 位十六进制")
    return normalized


class FixOperation(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    op_id: str = Field(min_length=1)
    phase: PhaseName
    kind: str
    target: str
    owner: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    changes_structure: bool = False

    @field_validator("kind")
    @classmethod
    def _validate_kind(cls, value: str) -> str:
        if value not in OPERATION_PHASES:
            raise ValueError(f"未知操作 kind: {value!r}；闭集为 {OPERATION_KINDS}")
        return value

    @model_validator(mode="after")
    def _validate_phase_policy(self) -> "FixOperation":
        spec = PHASE_REGISTRY[self.phase]
        if self.kind not in spec.allowed_kinds:
            raise ValueError(f"操作 {self.kind!r} 不属于相位 {self.phase}")
        if self.changes_structure and not spec.allow_changes_structure:
            raise ValueError(
                f"相位 {self.phase} 禁止结构变更（仅 S1/S5 允许 changes_structure=True）"
            )
        return self


class FixPlanV2(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["wp.docx-fix-plan/2"] = "wp.docx-fix-plan/2"
    before_sha256: str
    spec_sha256: str
    operations: list[FixOperation] = Field(default_factory=list)
    owner_map: dict[str, str] = Field(default_factory=dict)
    plan_hash: str = ""

    @field_validator("before_sha256", "spec_sha256")
    @classmethod
    def _validate_input_sha(cls, value: str) -> str:
        return _normalize_sha(value)

    @field_validator("plan_hash")
    @classmethod
    def _validate_plan_hash(cls, value: str) -> str:
        if value == "":
            return value
        return _normalize_sha(value)

    @model_validator(mode="after")
    def _bind_plan_hash(self) -> "FixPlanV2":
        self.operations = sorted(
            self.operations,
            key=lambda op: (PHASE_REGISTRY[op.phase].order, op.op_id, op.target, op.kind),
        )
        self.owner_map = dict(sorted(self.owner_map.items()))
        if not self.plan_hash:
            self.plan_hash = _hash_plan_payload(self.model_dump(mode="json", exclude={"plan_hash"}))
        return self


def _hash_plan_payload(payload: Mapping[str, Any]) -> str:
    return sha256_bytes(canonical_json(dict(payload)).encode("utf-8"))


def compute_plan_hash(plan: FixPlanV2 | Mapping[str, Any]) -> str:
    if isinstance(plan, FixPlanV2):
        payload = plan.model_dump(mode="json", exclude={"plan_hash"})
    else:
        payload = dict(plan)
        payload.pop("plan_hash", None)
    return _hash_plan_payload(payload)


def _leaf_attr(op: FixOperation) -> str:
    for key in ("attr", "attribute", "property", "leaf_attr"):
        value = op.params.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return op.kind


def _numbering_mode(op: FixOperation) -> str | None:
    for key in ("numbering", "numbering_mode", "mode"):
        value = op.params.get(key)
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in {"static", "seq"}:
                return lowered
    if op.kind == "static_numbering":
        return "static"
    if op.kind in {"caption_seq", "seq_caption"}:
        return "seq"
    if op.params.get("use_seq") is True:
        return "seq"
    field_name = op.params.get("field")
    if isinstance(field_name, str) and field_name.strip().upper() == "SEQ":
        return "seq"
    instr = op.params.get("instr")
    if isinstance(instr, str) and "SEQ" in instr.upper():
        return "seq"
    return None


def _detect_owner_conflicts(operations: Sequence[FixOperation]) -> None:
    leaf_owners: dict[tuple[str, str], dict[str, list[str]]] = {}
    numbering_modes: dict[str, dict[str, list[str]]] = {}
    for op in operations:
        leaf = (op.target, _leaf_attr(op))
        leaf_owners.setdefault(leaf, {}).setdefault(op.owner, []).append(op.op_id)
        mode = _numbering_mode(op)
        if mode is not None:
            numbering_modes.setdefault(op.target, {}).setdefault(mode, []).append(op.op_id)

    for (target, attr), owners in sorted(leaf_owners.items()):
        if len(owners) > 1:
            raise FormatterError(
                "OWNER_CONFLICT",
                f"叶节点 {target}#{attr} 存在多 owner 竞争",
                details={
                    "target": target,
                    "attr": attr,
                    "owners": sorted(owners),
                    "op_ids": sorted(op_id for ids in owners.values() for op_id in ids),
                },
            )

    for target, modes in sorted(numbering_modes.items()):
        if "static" in modes and "seq" in modes:
            raise FormatterError(
                "OWNER_CONFLICT",
                f"目标 {target} 同时存在静态编号与 SEQ 域",
                details={
                    "target": target,
                    "reason": "static_numbering_vs_seq",
                    "static_op_ids": sorted(modes["static"]),
                    "seq_op_ids": sorted(modes["seq"]),
                },
            )


def compile_fix_plan(
    operations: Iterable[FixOperation | Mapping[str, Any]],
    *,
    before_sha256: str,
    spec_sha256: str,
    owner_map: Mapping[str, str] | None = None,
) -> FixPlanV2:
    normalized: list[FixOperation] = []
    seen_op_ids: set[str] = set()
    try:
        for item in operations:
            op = item if isinstance(item, FixOperation) else FixOperation.model_validate(item)
            if op.op_id in seen_op_ids:
                raise FormatterError(
                    "INVALID_INPUT",
                    f"重复的 op_id: {op.op_id}",
                    details={"op_id": op.op_id},
                )
            seen_op_ids.add(op.op_id)
            normalized.append(op)
    except FormatterError:
        raise
    except Exception as exc:
        raise FormatterError(
            "INVALID_INPUT",
            f"FixOperation 校验失败: {exc}",
            details={"cause": f"{type(exc).__name__}: {exc}"},
        ) from exc

    normalized.sort(
        key=lambda op: (PHASE_REGISTRY[op.phase].order, op.op_id, op.target, op.kind)
    )
    _detect_owner_conflicts(normalized)

    if owner_map is None:
        resolved_map = {
            f"{op.target}#{_leaf_attr(op)}": op.owner for op in normalized
        }
    else:
        resolved_map = {str(key): str(value) for key, value in owner_map.items()}

    payload = {
        "schema_version": "wp.docx-fix-plan/2",
        "before_sha256": _normalize_sha(before_sha256),
        "spec_sha256": _normalize_sha(spec_sha256),
        "operations": [op.model_dump(mode="json") for op in normalized],
        "owner_map": dict(sorted(resolved_map.items())),
    }
    plan_hash = _hash_plan_payload(payload)
    return FixPlanV2(**payload, plan_hash=plan_hash)
