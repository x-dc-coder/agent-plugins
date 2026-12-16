"""独立 formatter 的严格 Pydantic 基础契约。"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TXN_ID_RE = re.compile(r"^txn_[0-9]{8}_[0-9]{6}_[0-9a-f]{8}$")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class UtcTimestamp(ContractModel):
    created_at: datetime


def normalize_utc(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("时间必须带时区")
    return value.astimezone(timezone.utc).isoformat()


def normalize_sha256(value: str) -> str:
    if not SHA256_RE.fullmatch(value):
        raise ValueError("必须为小写 SHA-256")
    return value


class ResponseEnvelope(ContractModel):
    schema_version: str = "wp.fmt-response/1"
    request_id: str
    status: Literal["ok", "error", "audit_pending"]
    data: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
