"""Word 实例租约模型与追加登记/复核注册表。"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.runtime import process as word_process


class WordLease(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pid: int
    process_created_at: int
    hwnd: int
    nonce: str
    runtime_id: str
    owned: bool = True
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


def default_lease_path() -> Path:
    return FormatterPaths.discover().global_dir / "runtime" / "word-leases.jsonl"


class LeaseRegistry:
    """word-leases.jsonl 追加登记与五项租约复核。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_lease_path()

    def record(self, lease: WordLease) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = lease.model_dump_json() + "\n"
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())

    def entries(self) -> list[WordLease]:
        if not self.path.is_file():
            return []
        leases: list[WordLease] = []
        for raw in self.path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                leases.append(WordLease.model_validate_json(line))
            except ValueError:
                continue
        return leases

    def latest_for_runtime(self, runtime_id: str) -> WordLease | None:
        for lease in reversed(self.entries()):
            if lease.runtime_id == runtime_id:
                return lease
        return None

    def verify_lease(self, lease: WordLease) -> None:
        """五项复核 (pid, process_created_at, hwnd, nonce, runtime_id)。

        任一失配立即抛 WORD_LEASE_MISMATCH；调用方必须零清理（不得 Quit）。
        """
        mismatches: list[str] = []

        latest = self.latest_for_runtime(lease.runtime_id)
        if latest is None or latest.model_dump() != lease.model_dump():
            mismatches.append("runtime_id")

        window_ok = False
        live_pid = 0
        try:
            if word_process.window_exists(lease.hwnd):
                window_class = word_process.get_window_class(lease.hwnd)
                live_pid = word_process.get_window_pid(lease.hwnd)
                window_ok = window_class == "OpusApp"
        except Exception:
            window_ok = False
        if not window_ok or live_pid != lease.pid:
            mismatches.append("pid")
        if not window_ok:
            mismatches.append("hwnd")

        try:
            live_created = word_process.get_process_creation_time(lease.pid)
        except Exception:
            live_created = None
        if live_created != lease.process_created_at:
            mismatches.append("process_created_at")

        nonce_ok = False
        try:
            title = word_process.get_window_text(lease.hwnd) if window_ok else ""
            unique_hwnd, unique_pid = word_process.find_word_window(lease.nonce)
            nonce_ok = bool(
                lease.nonce
                and lease.nonce in title
                and unique_hwnd == lease.hwnd
                and unique_pid == lease.pid
            )
        except Exception:
            nonce_ok = False
        if not nonce_ok:
            mismatches.append("nonce")

        if mismatches:
            raise FormatterError(
                "WORD_LEASE_MISMATCH",
                "Word 租约五项复核失败",
                details={
                    "runtime_id": lease.runtime_id,
                    "mismatches": mismatches,
                    "lease": lease.model_dump(),
                },
            )
