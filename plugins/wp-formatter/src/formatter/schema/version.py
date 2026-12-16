"""版本节点、审阅挂载与引用指针契约。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import AliasChoices, Field, field_validator

from formatter.schema.common import ContractModel, utc_now

SHA256_PATTERN = r"^[0-9a-f]{64}$"
VERSION_ID_PATTERN = r"^v[0-9]{3,}$"
REVIEW_ID_PATTERN = r"^rv_[A-Za-z0-9][A-Za-z0-9_-]*$"


def _normalize_timestamp(value: Any) -> str:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("时间不能为空")
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("时间必须为 ISO 8601") from exc
    else:
        raise ValueError("时间必须为 ISO 8601 字符串或 datetime")
    if parsed.tzinfo is None:
        raise ValueError("时间必须带时区")
    return parsed.astimezone(timezone.utc).isoformat()


def _normalize_timestamp_optional(value: Any) -> str | None:
    if value is None:
        return None
    return _normalize_timestamp(value)


class VersionNode(ContractModel):
    """不可变版本节点 wp.fmt-version/1。"""

    schema_version: Literal["wp.fmt-version/1"] = "wp.fmt-version/1"
    version_id: str = Field(pattern=VERSION_ID_PATTERN)
    parent_version_id: str | None = Field(default=None, pattern=VERSION_ID_PATTERN)
    base_sha256: str = Field(pattern=SHA256_PATTERN)
    reason: Literal["bootstrap", "fix", "review_resolve", "restore", "resolution_only"]
    created_at: str = Field(default_factory=utc_now)
    resolved_review_items: list[str] = Field(default_factory=list)
    restored_from: str | None = Field(default=None, pattern=VERSION_ID_PATTERN)
    spec_sha256: str | None = Field(default=None, pattern=SHA256_PATTERN)
    txn_id: str | None = Field(default=None, min_length=1)

    @field_validator("created_at", mode="before")
    @classmethod
    def timestamp_utc(cls, value: Any) -> str:
        return _normalize_timestamp(value)


class ReviewRecord(ContractModel):
    """审阅副本挂载记录 wp.fmt-review/1。"""

    schema_version: Literal["wp.fmt-review/1"] = "wp.fmt-review/1"
    review_id: str = Field(pattern=REVIEW_ID_PATTERN)
    base_version_id: str = Field(pattern=VERSION_ID_PATTERN)
    base_sha256: str = Field(pattern=SHA256_PATTERN)
    path: str = Field(min_length=1)
    source_sha256: str = Field(pattern=SHA256_PATTERN)
    ledger_fp: str = Field(min_length=1)
    intake_status: Literal["clean", "drifted", "foreign"]
    mounted_at: str = Field(default_factory=utc_now)
    unmounted_at: str | None = None

    @field_validator("mounted_at", mode="before")
    @classmethod
    def mounted_at_utc(cls, value: Any) -> str:
        return _normalize_timestamp(value)

    @field_validator("unmounted_at", mode="before")
    @classmethod
    def unmounted_at_utc(cls, value: Any) -> str | None:
        return _normalize_timestamp_optional(value)


class ReviewEvent(ContractModel):
    """review_events.jsonl 的只追加事件记录。"""

    schema_version: Literal["wp.fmt-review-event/1"] = "wp.fmt-review-event/1"
    review_id: str | None = Field(default=None, pattern=REVIEW_ID_PATTERN)
    base_version_id: str | None = Field(default=None, pattern=VERSION_ID_PATTERN)
    event: str = Field(
        min_length=1,
        pattern=r"^[a-z][a-z0-9_-]*$",
        validation_alias=AliasChoices("event", "event_type", "type", "kind"),
    )
    actor: str | None = None
    comment_key: str | None = None
    action: str | None = None
    anchor_tier: str | None = None
    evidence: Any = None
    decided_by: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=utc_now)

    @field_validator("created_at", mode="before")
    @classmethod
    def timestamp_utc(cls, value: Any) -> str:
        return _normalize_timestamp(value)


class RefPointer(ContractModel):
    """可原子替换的引用指针（head 或 branch）。"""

    schema_version: Literal["wp.fmt-ref/1"] = "wp.fmt-ref/1"
    ref: str = Field(min_length=1)
    version_id: str = Field(pattern=VERSION_ID_PATTERN)
    updated_at: str = Field(default_factory=utc_now)

    @field_validator("updated_at", mode="before")
    @classmethod
    def timestamp_utc(cls, value: Any) -> str:
        return _normalize_timestamp(value)


__all__ = [
    "REVIEW_ID_PATTERN",
    "SHA256_PATTERN",
    "VERSION_ID_PATTERN",
    "RefPointer",
    "ReviewEvent",
    "ReviewRecord",
    "VersionNode",
]
