"""统一 JSON 错误契约与进程退出码。"""
from __future__ import annotations

from typing import Any


ERROR_EXIT_CODES = {
    "INVALID_INPUT": 2,
    "SEALED_TARGET": 3,
    "SEALED_BYTES": 3,
    "LEDGER_TAMPERED": 3,
    "SPEC_CHAIN_BROKEN": 3,
    "PROVENANCE_FORGERY": 3,
    "DECISION_STALE": 4,
    "STALE_SNAPSHOT": 4,
    "APPROVAL_REQUIRED": 2,
    "APPROVAL_MISMATCH": 2,
    "ESCAPE_DISABLED": 3,
    "ESCAPE_AST_VIOLATION": 2,
    "ESCAPE_EXECUTION_FAILED": 3,
    "ESCAPE_POLICY_VIOLATION": 3,
    "ESCAPE_POSTCHECK_FAILED": 3,
    "ESCAPE_OUT_OF_BOUNDS": 3,
    "ESCAPE_TIMEOUT": 4,
    "SANDBOX_UNAVAILABLE": 3,
    "APPROVAL_HASH_MISMATCH": 2,
    "OWNER_CONFLICT": 3,
    "REVIEW_BASE_MISMATCH": 3,
    "REVIEW_CONFLICT": 3,
    "UNLOCATED_COMMENT": 4,
    "PANDOC_NOT_FOUND": 5,
    "PANDOC_FAILED": 5,
    "WORD_CREATE_FAILED": 5,
    "COM_REQUIRED_FOR_DOC": 5,
    "WORD_IDENTITY_UNRESOLVED": 5,
    "WORD_LEASE_MISMATCH": 5,
    "WORD_MODAL_BLOCKED": 5,
    "AUDIT_WRITE_FAILED": 5,
    "INTERNAL_ERROR": 5,
}


class FormatterError(Exception):
    """可序列化业务错误；details 只放结构化诊断字段。"""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        self.code = code if code in ERROR_EXIT_CODES else "INTERNAL_ERROR"
        self.message = message
        self.details = details or {}
        super().__init__(message)

    @property
    def exit_code(self) -> int:
        return ERROR_EXIT_CODES[self.code]

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}
