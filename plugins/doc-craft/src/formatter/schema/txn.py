"""事务意图与回执契约 wp.fmt-txn/1。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator

from formatter.schema.common import ContractModel, normalize_utc, utc_now


def _normalize_utc_input(value: Any) -> str:
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("时间不能为空")
        try:
            value = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("时间必须为 ISO 8601") from exc
    if not isinstance(value, datetime):
        raise ValueError("时间必须为 ISO 8601 字符串或 datetime")
    return normalize_utc(value)



class TransactionIntent(ContractModel):
    schema_version: Literal["wp.fmt-txn/1"] = "wp.fmt-txn/1"
    txn_id: str = Field(pattern=r"^txn_[0-9]{8}_[0-9]{6}_[0-9a-f]{8}$")
    kind: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9_-]*$")
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    plan_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    state: Literal["intent", "staging", "validated", "sealed", "audit_pending", "committed", "aborted"] = "intent"
    error: dict[str, Any] | None = None
    created_at: str = Field(default_factory=utc_now)

    @field_validator("created_at", mode="before")
    @classmethod
    def timestamp_utc(cls, value: Any) -> str:
        return _normalize_utc_input(value)

    @field_validator("inputs", "outputs")
    @classmethod
    def normalize_hashes(cls, value: dict[str, Any]) -> dict[str, Any]:
        return {key: item.lower() if key.endswith("sha256") and isinstance(item, str) else item for key, item in value.items()}


class TransactionReceipt(ContractModel):
    schema_version: Literal["wp.fmt-txn/1"] = "wp.fmt-txn/1"
    txn_id: str = Field(pattern=r"^txn_[0-9]{8}_[0-9]{6}_[0-9a-f]{8}$")
    kind: str = Field(default="seal", min_length=1)
    state: Literal["committed", "aborted", "audit_pending"] = "committed"
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: dict[str, Any] = Field(default_factory=dict)
    plan_hash: str = Field(default="0" * 64, pattern=r"^[0-9a-f]{64}$")
    committed_at: str = Field(default_factory=utc_now)

    @field_validator("committed_at", mode="before")
    @classmethod
    def timestamp_utc(cls, value: Any) -> str:
        return _normalize_utc_input(value)
