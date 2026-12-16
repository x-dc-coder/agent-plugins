"""L3 申请契约与逐字审批。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import field_validator

from formatter.errors import FormatterError
from formatter.escape.ast_guard import compute_script_sha256
from formatter.schema.common import ContractModel, normalize_sha256


@dataclass(frozen=True)
class L3Config:
    """出厂关闭；Agent 只能读取，只有配置文件显式设置 True 才能开启。"""

    enabled: bool = False


class EscapeRequest(ContractModel):
    request_id: str
    declarative_attempt: str
    script_source: str
    script_sha256: str
    plan_hash: str
    before_sha256: str
    allow_content_change: bool = False
    status: Literal["pending", "approved", "rejected", "executed", "failed"] = "pending"
    approved_by: str | None = None
    approved_script_sha256: str | None = None
    approved_plan_hash: str | None = None
    approved_fulltext_sha256: str | None = None

    @field_validator("request_id", "declarative_attempt", "script_source")
    @classmethod
    def _nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("字段必须非空")
        return value

    @field_validator("script_sha256", "plan_hash", "before_sha256")
    @classmethod
    def _digest(cls, value: str) -> str:
        return normalize_sha256(value)

    @field_validator("approved_script_sha256", "approved_plan_hash", "approved_fulltext_sha256")
    @classmethod
    def _approved_digest(cls, value: str | None) -> str | None:
        return normalize_sha256(value) if value is not None else None

    @field_validator("status")
    @classmethod
    def _status(cls, value: str) -> str:
        if value not in {"pending", "approved", "rejected", "executed", "failed"}:
            raise ValueError("无效状态")
        return value

    @field_validator("approved_by")
    @classmethod
    def _approver(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("审批人必须非空")
        return value


def _mismatch(reason: str) -> FormatterError:
    return FormatterError("APPROVAL_MISMATCH", f"审批绑定不一致: {reason}")


def approve_request(
    request: EscapeRequest,
    *,
    approved_by: str,
    script_sha256: str,
    plan_hash: str,
    fulltext_sha256: str | None = None,
    approved_script_sha256: str | None = None,
    approved_plan_hash: str | None = None,
    approved_fulltext_sha256: str | None = None,
) -> EscapeRequest:
    """审批人必须逐字提供脚本哈希、计划哈希与规范化全文哈希。"""
    if not approved_by or not approved_by.strip():
        raise FormatterError("APPROVAL_REQUIRED", "审批人必须显式署名")
    if approved_script_sha256 is not None and approved_script_sha256 != script_sha256:
        raise _mismatch("审批人提供的脚本哈希不一致")
    if approved_plan_hash is not None and approved_plan_hash != plan_hash:
        raise _mismatch("审批人提供的计划哈希不一致")
    if approved_fulltext_sha256 is not None and approved_fulltext_sha256 != fulltext_sha256:
        raise _mismatch("审批人提供的全文哈希不一致")
    expected_fulltext = compute_script_sha256(request.script_source)
    supplied_fulltext = fulltext_sha256 if fulltext_sha256 is not None else approved_fulltext_sha256
    if supplied_fulltext is None:
        supplied_fulltext = expected_fulltext
    if request.script_sha256 != script_sha256 or expected_fulltext != script_sha256:
        raise _mismatch("脚本全文或 script_sha256 已变化")
    if supplied_fulltext != expected_fulltext:
        raise _mismatch("全文哈希不匹配")
    if request.plan_hash != plan_hash:
        raise _mismatch("plan_hash 已变化")
    if request.status in {"rejected", "executed", "failed"}:
        raise _mismatch(f"状态 {request.status} 不可重新审批")
    return request.model_copy(update={
        "status": "approved",
        "approved_by": approved_by.strip(),
        "approved_script_sha256": script_sha256,
        "approved_plan_hash": plan_hash,
        "approved_fulltext_sha256": expected_fulltext,
    })


def assert_request_approved(
    request: EscapeRequest | None,
    *,
    script_sha256: str,
    plan_hash: str,
) -> None:
    if request is None:
        raise FormatterError("APPROVAL_REQUIRED", "未提交 L3 申请")
    if request.status != "approved":
        raise FormatterError(
            "APPROVAL_REQUIRED",
            "申请尚未审批",
            details={"request_id": request.request_id, "status": request.status},
        )
    if not request.approved_by or not request.approved_script_sha256 or not request.approved_plan_hash or not request.approved_fulltext_sha256:
        raise _mismatch("审批字段不完整")
    actual_fulltext = compute_script_sha256(request.script_source)
    comparisons = {
        "script_sha256": (request.script_sha256, request.approved_script_sha256),
        "plan_hash": (request.plan_hash, request.approved_plan_hash),
        "fulltext_sha256": (actual_fulltext, request.approved_fulltext_sha256),
        "current_script_sha256": (script_sha256, request.script_sha256),
        "approved_script_sha256": (script_sha256, request.approved_script_sha256),
        "current_plan_hash": (plan_hash, request.plan_hash),
        "approved_plan_hash": (plan_hash, request.approved_plan_hash),
    }
    for field, (actual, approved) in comparisons.items():
        if actual != approved:
            raise _mismatch(field)
