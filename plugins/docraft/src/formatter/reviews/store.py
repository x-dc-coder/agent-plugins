"""审阅副本挂载与 review_events 只追加存储。"""
from __future__ import annotations

import os
import re
import secrets
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.io.fs import atomic_write_json, read_json, sha256_file
from formatter.schema.version import REVIEW_ID_PATTERN, ReviewEvent, ReviewRecord
from formatter.versions.ledger import ChainedJsonl, VersionLedger

_REVIEW_ID_RE = re.compile(REVIEW_ID_PATTERN)


class ReviewStore:
    """审阅副本只追加挂载；迟到审阅可追加到旧版本而不改写旧版本节点。"""

    def __init__(self, paths: FormatterPaths, ledger: VersionLedger):
        self.paths = paths
        self.paths.initialize()
        self.ledger = ledger
        self.versions_dir = self.paths.project / "versions"
        self.mounts_path = self.versions_dir / "mounts.jsonl"
        self.events_path = self.versions_dir / "review_events.jsonl"
        self.mounts_sidecar_path = self.versions_dir / "mounts.head.json"
        self.events_sidecar_path = self.versions_dir / "review_events.head.json"
        self._mounts_chain = ChainedJsonl(self.mounts_path, self.mounts_sidecar_path)
        self._events_chain = ChainedJsonl(self.events_path, self.events_sidecar_path)

    def verify_integrity(self) -> int:
        count = self._mounts_chain.verify_integrity() + self._events_chain.verify_integrity()
        self.ledger.verify_integrity()
        mounted_ids = {record.review_id for record in self._mount_records()}
        disk_ids: set[str] = set()
        if self.versions_dir.is_dir():
            for review_path in sorted(self.versions_dir.glob("v*/reviews/*.review.json")):
                review_id = review_path.name[: -len(".review.json")]
                if not _REVIEW_ID_RE.fullmatch(review_id):
                    raise FormatterError(
                        "LEDGER_TAMPERED",
                        "磁盘审阅记录文件名无效",
                        details={"path": str(review_path)},
                    )
                try:
                    payload = read_json(review_path)
                except (OSError, ValueError) as exc:
                    raise FormatterError(
                        "LEDGER_TAMPERED",
                        "磁盘审阅记录损坏",
                        details={"path": str(review_path), "error": str(exc)},
                    ) from exc
                if not isinstance(payload, dict) or payload.get("review_id") != review_id:
                    raise FormatterError(
                        "LEDGER_TAMPERED",
                        "磁盘审阅记录 ID 不一致",
                        details={"path": str(review_path), "review_id": review_id},
                    )
                disk_ids.add(review_id)
        if disk_ids != mounted_ids:
            raise FormatterError(
                "LEDGER_TAMPERED",
                "磁盘审阅记录与 mounts.jsonl 挂载集合不一致",
                details={
                    "path": str(self.mounts_path),
                    "disk": sorted(disk_ids),
                    "mounted": sorted(mounted_ids),
                },
            )
        return count

    @staticmethod
    def _validate_review_id(review_id: str) -> str:
        if not isinstance(review_id, str) or not _REVIEW_ID_RE.fullmatch(review_id):
            raise FormatterError("INVALID_INPUT", "review_id 格式无效", details={"review_id": review_id})
        return review_id

    @staticmethod
    def _derive_review_id(review_docx_path: Path) -> str:
        stem = review_docx_path.stem
        if _REVIEW_ID_RE.fullmatch(stem):
            return stem
        cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_-")
        if not cleaned:
            cleaned = secrets.token_hex(4)
        return f"rv_{cleaned}"

    def _mount_records(self) -> list[ReviewRecord]:
        records: list[ReviewRecord] = []
        for raw in self._mounts_chain.records():
            event = raw.get("event") or raw.get("action") or "mount"
            if event not in {"mount", "mounted"}:
                continue
            fields = {key: raw[key] for key in ReviewRecord.model_fields if key in raw}
            try:
                records.append(ReviewRecord.model_validate(fields))
            except ValidationError as exc:
                raise FormatterError(
                    "LEDGER_TAMPERED",
                    "mounts.jsonl 记录字段损坏",
                    details={"path": str(self.mounts_path), "error": str(exc)},
                ) from exc
        return records

    def list_mounts(self, base_version_id: str | None = None) -> list[ReviewRecord]:
        self._mounts_chain.verify_integrity()
        records = self._mount_records()
        if base_version_id is not None:
            if not re.fullmatch(r"^v[0-9]{3,}$", base_version_id):
                raise FormatterError(
                    "INVALID_INPUT",
                    "base_version_id 格式无效",
                    details={"base_version_id": base_version_id},
                )
            records = [record for record in records if record.base_version_id == base_version_id]
        return records

    def mount_review(
        self,
        base_version_id: str,
        review_docx_path: str | Path,
        ledger_fp: str,
        intake_status: str = "clean",
        review_id: str | None = None,
    ) -> ReviewRecord:
        # 先检测既有账本是否被改写，任何篡改都直接拒绝写入。
        self._mounts_chain.verify_integrity()
        self._events_chain.verify_integrity()
        if intake_status == "foreign":
            raise FormatterError(
                "REVIEW_BASE_MISMATCH",
                "foreign 审阅副本不得挂载为可消化审阅",
                details={"base_version_id": base_version_id, "review_docx_path": str(review_docx_path)},
            )
        if intake_status not in {"clean", "drifted"}:
            raise FormatterError(
                "INVALID_INPUT",
                "intake_status 必须为 clean、drifted 或 foreign",
                details={"intake_status": intake_status},
            )
        if not isinstance(ledger_fp, str) or not ledger_fp.strip():
            raise FormatterError("INVALID_INPUT", "ledger_fp 不能为空")
        self.ledger.verify_integrity()
        base_node = self.ledger.get_version(base_version_id)
        base_view = self.ledger.version_dir(base_node.version_id) / "base.docx"
        if not base_view.is_file() or sha256_file(base_view) != base_node.base_sha256:
            raise FormatterError(
                "SEALED_BYTES",
                "审阅基线只读视图缺失或哈希不符",
                details={"base_version_id": base_node.version_id, "sha256": base_node.base_sha256},
            )
        source = Path(review_docx_path)
        if not source.is_file():
            raise FormatterError(
                "INVALID_INPUT",
                f"审阅副本不存在: {source}",
                details={"review_docx_path": str(source)},
            )
        source_sha256 = sha256_file(source)
        rid = self._validate_review_id(review_id) if review_id is not None else self._derive_review_id(source)
        existing = self._mount_records()
        if any(record.review_id == rid for record in existing):
            raise FormatterError(
                "INVALID_INPUT",
                f"审阅 ID 已挂载: {rid}",
                details={"review_id": rid},
            )
        reviews_dir = self.ledger.version_dir(base_node.version_id) / "reviews"
        destination = reviews_dir / f"{rid}.docx"
        record_path = reviews_dir / f"{rid}.review.json"
        if destination.exists() or record_path.exists():
            raise FormatterError(
                "INVALID_INPUT",
                f"审阅挂载文件已存在: {rid}",
                details={"review_id": rid, "base_version_id": base_node.version_id},
            )
        reviews_dir.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError as exc:
            raise FormatterError(
                "INVALID_INPUT",
                f"审阅挂载文件已存在: {rid}",
                details={"review_id": rid, "base_version_id": base_node.version_id},
            ) from exc
        try:
            payload = source.read_bytes()
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            if sha256_file(destination) != source_sha256:
                raise FormatterError("SEALED_BYTES", "审阅副本写入后哈希不一致", details={"review_id": rid})
        except Exception:
            destination.unlink(missing_ok=True)
            raise
        relative_path = destination.relative_to(self.paths.project).as_posix()
        try:
            record = ReviewRecord(
                review_id=rid,
                base_version_id=base_node.version_id,
                base_sha256=base_node.base_sha256,
                path=relative_path,
                source_sha256=source_sha256,
                ledger_fp=ledger_fp,
                intake_status=intake_status,
            )
        except ValidationError as exc:
            destination.unlink(missing_ok=True)
            raise FormatterError("INVALID_INPUT", "审阅挂载字段无效", details={"error": str(exc)}) from exc
        appended = False
        try:
            atomic_write_json(record_path, record.model_dump(mode="json"))
            line = record.model_dump(mode="json")
            line.update({"event": "mount", "action": "mount"})
            self._mounts_chain.append(line)
            appended = True
        except Exception:
            if not appended:
                record_path.unlink(missing_ok=True)
                destination.unlink(missing_ok=True)
            raise
        return record

    def append_event(self, event: ReviewEvent | dict[str, Any]) -> ReviewEvent:
        self.verify_integrity()
        if isinstance(event, ReviewEvent):
            model = event
        elif isinstance(event, dict):
            try:
                model = ReviewEvent.model_validate(event)
            except ValidationError as exc:
                raise FormatterError("INVALID_INPUT", "审阅事件字段无效", details={"error": str(exc)}) from exc
        else:
            raise FormatterError("INVALID_INPUT", "append_event 需要 ReviewEvent 或 dict")
        self._events_chain.append(model.model_dump(mode="json"))
        return model


__all__ = ["ReviewStore"]
