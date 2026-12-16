"""只追加链式账本与 Copy-on-Write 版本树（I5–I9）。"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from pydantic import ValidationError

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.io.acl import unprotect_file
from formatter.io.fs import atomic_write_bytes, append_jsonl, atomic_write_json, canonical_json, read_json, sha256_bytes, sha256_file
from formatter.schema.version import VERSION_ID_PATTERN, VersionNode
from formatter.versions.objects import ObjectStore
from formatter.versions.refs import RefStore

GENESIS_SHA256 = "0" * 64
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_ID_RE = re.compile(VERSION_ID_PATTERN)
_VERSION_DIR_RE = re.compile(r"^v[0-9]{3,}$")
_ALLOWED_REASONS = {"bootstrap", "fix", "review_resolve", "restore", "resolution_only"}
_VERSION_LOCK_GUARD = threading.Lock()
_VERSION_THREAD_LOCKS: dict[str, threading.Lock] = {}
_PROTECTED_VERSION_FIELDS = (
    "version_id",
    "parent_version_id",
    "base_sha256",
    "reason",
    "resolved_review_items",
    "restored_from",
    "spec_sha256",
    "txn_id",
)


def _thread_lock_for(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _VERSION_LOCK_GUARD:
        return _VERSION_THREAD_LOCKS.setdefault(key, threading.Lock())


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """同一账本文件的跨线程 + 跨进程独占锁（Windows msvcrt / POSIX flock）。"""
    lock_path = path.parent / f".{path.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    thread_lock = _thread_lock_for(lock_path)
    with thread_lock:
        with lock_path.open("a+b") as stream:
            if os.name == "nt":
                import msvcrt

                stream.seek(0, os.SEEK_END)
                if stream.tell() == 0:
                    stream.write(b"\0")
                    stream.flush()
                stream.seek(0)
                while True:
                    try:
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.01)
                try:
                    yield
                finally:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class ChainedJsonl:
    """带前向哈希链与侧车行数的只追加 JSONL 账本。"""

    def __init__(self, path: str | Path, sidecar_path: str | Path):
        self.path = Path(path)
        self.sidecar_path = Path(sidecar_path)

    def _tampered(self, message: str, **details: Any) -> FormatterError:
        payload = {"path": str(self.path), **details}
        return FormatterError("LEDGER_TAMPERED", message, details=payload)

    @staticmethod
    def _line_hash(payload: dict[str, Any]) -> str:
        return sha256_bytes(canonical_json(payload).encode("utf-8"))

    def _write_head(self, line_count: int, last_line_sha256: str) -> None:
        atomic_write_json(
            self.sidecar_path,
            {
                "schema_version": "wp.fmt-ledger-head/1",
                "line_count": line_count,
                "last_line_sha256": last_line_sha256,
            },
        )

    def _read_and_verify(self) -> tuple[list[dict[str, Any]], int]:
        with _file_lock(self.path):
            return self._read_and_verify_unlocked()

    def _read_and_verify_unlocked(self) -> tuple[list[dict[str, Any]], int]:
        ledger_exists = self.path.exists()
        sidecar_exists = self.sidecar_path.exists()
        if not ledger_exists:
            if sidecar_exists:
                sidecar = self._load_sidecar()
                if sidecar.get("line_count") != 0:
                    raise self._tampered("账本文件缺失但侧车记录非空", sidecar_count=sidecar.get("line_count"))
            return [], 0
        if not self.path.is_file():
            raise self._tampered("账本路径不是普通文件")
        raw_bytes = self.path.read_bytes()
        try:
            raw_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise self._tampered("账本编码损坏", error=str(exc)) from exc
        if raw_text and not raw_text.endswith("\n"):
            raise self._tampered("账本最后一行缺少换行终止符")
        lines = raw_text.splitlines()
        records: list[dict[str, Any]] = []
        previous_hash = GENESIS_SHA256
        for index, line in enumerate(lines, start=1):
            if not line.strip():
                raise self._tampered("账本包含空行", line=index)
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError as exc:
                raise self._tampered("账本行 JSON 损坏", line=index, error=str(exc)) from exc
            if not isinstance(parsed, dict):
                raise self._tampered("账本行必须为 JSON 对象", line=index)
            seq = parsed.get("seq")
            if isinstance(seq, bool) or not isinstance(seq, int) or seq != index:
                raise self._tampered("账本序号不连续", line=index, seq=seq)
            prev_hash = parsed.get("prev_line_sha256")
            line_hash = parsed.get("line_sha256")
            if not isinstance(prev_hash, str) or not _SHA256_RE.fullmatch(prev_hash):
                raise self._tampered("账本前向链哈希无效", line=index)
            if not isinstance(line_hash, str) or not _SHA256_RE.fullmatch(line_hash):
                raise self._tampered("账本行哈希无效", line=index)
            if prev_hash != previous_hash:
                raise self._tampered("账本前向链断裂", line=index)
            payload = {key: value for key, value in parsed.items() if key != "line_sha256"}
            computed = self._line_hash(payload)
            if computed != line_hash:
                raise self._tampered("账本行内容哈希不匹配", line=index)
            previous_hash = line_hash
            records.append(parsed)
        if records:
            if not sidecar_exists:
                raise self._tampered("账本缺少侧车校验文件")
            sidecar = self._load_sidecar()
            side_count = sidecar.get("line_count")
            side_hash = sidecar.get("last_line_sha256")
            if side_count != len(records) or side_hash != previous_hash:
                # 侧车仅作为尾部截断校验锚：账本自身完整且仅比侧车多 1 条连续续行时自愈推进侧车。
                prefix_hash = (
                    records[side_count - 1]["line_sha256"]
                    if isinstance(side_count, int) and not isinstance(side_count, bool) and 1 <= side_count <= len(records) - 1
                    else GENESIS_SHA256
                )
                if (
                    isinstance(side_count, int)
                    and not isinstance(side_count, bool)
                    and side_count == len(records) - 1
                    and side_hash == prefix_hash
                ):
                    self._write_head(len(records), previous_hash)
                else:
                    raise self._tampered("账本侧车与末尾行不一致", line_count=len(records))
        elif sidecar_exists:
            sidecar = self._load_sidecar()
            if sidecar.get("line_count") not in (None, 0):
                raise self._tampered("空账本与侧车行数不一致")
        return records, len(records)

    def _load_sidecar(self) -> dict[str, Any]:
        try:
            payload = read_json(self.sidecar_path)
        except (OSError, ValueError) as exc:
            raise self._tampered("账本侧车损坏", error=str(exc)) from exc
        if not isinstance(payload, dict):
            raise self._tampered("账本侧车必须为 JSON 对象")
        return payload

    def verify_integrity(self) -> int:
        _, count = self._read_and_verify()
        return count

    def records(self) -> list[dict[str, Any]]:
        records, _ = self._read_and_verify()
        return records

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        with _file_lock(self.path):
            records, count = self._read_and_verify_unlocked()
            previous_hash = records[-1]["line_sha256"] if records else GENESIS_SHA256
            payload = {key: value for key, value in record.items() if key not in {"seq", "prev_line_sha256", "line_sha256"}}
            payload["seq"] = count + 1
            payload["prev_line_sha256"] = previous_hash
            line_hash = self._line_hash(payload)
            stored = {**payload, "line_sha256": line_hash}
            append_jsonl(self.path, stored)
            self._write_head(count + 1, line_hash)
            return stored


class VersionLedger:
    """对象库之上的不可变版本树与只追加版本账本。"""

    def __init__(self, paths: FormatterPaths):
        self.paths = paths
        self.paths.initialize()
        self.versions_dir = self.paths.project / "versions"
        self.objects = ObjectStore(paths)
        self.refs = RefStore(paths)
        self.ledger_path = self.versions_dir / "ledger.jsonl"
        self.sidecar_path = self.versions_dir / "ledger.head.json"
        self._chain = ChainedJsonl(self.ledger_path, self.sidecar_path)

    def verify_integrity(self) -> int:
        records = self._chain.records()
        count = len(records)
        recorded_ids = {
            record["version_id"] for record in records if isinstance(record.get("version_id"), str)
        }
        disk_ids = {entry.name for entry in self._version_dirs()}
        if recorded_ids != disk_ids:
            raise FormatterError(
                "LEDGER_TAMPERED",
                "版本账本与磁盘版本目录不一致",
                details={"path": str(self.ledger_path), "ledger": sorted(recorded_ids), "disk": sorted(disk_ids)},
            )
        if count == 0:
            if self.refs.get_head() is not None or disk_ids:
                raise FormatterError(
                    "LEDGER_TAMPERED",
                    "版本台账为空但存在版本目录或 head 引用",
                    details={"path": str(self.ledger_path)},
                )
        return count

    @staticmethod
    def _record_for_version(records: list[dict[str, Any]], version_id: str) -> dict[str, Any]:
        matches = [record for record in records if record.get("version_id") == version_id]
        if len(matches) != 1:
            raise FormatterError(
                "LEDGER_TAMPERED",
                "版本节点在账本中的登记缺失或重复",
                details={"version_id": version_id, "matches": len(matches)},
            )
        return matches[0]

    @staticmethod
    def _verify_node_against_record(node: VersionNode, record: dict[str, Any]) -> None:
        payload = node.model_dump(mode="json")
        for field in _PROTECTED_VERSION_FIELDS:
            actual = payload.get(field)
            expected = record.get(field)
            if expected != actual:
                raise FormatterError(
                    "LEDGER_TAMPERED",
                    f"版本节点字段与账本不一致: {field}",
                    details={"version_id": node.version_id, "field": field},
                )

    def _version_dirs(self) -> list[Path]:
        if not self.versions_dir.exists():
            return []
        return sorted(
            (
                entry
                for entry in self.versions_dir.iterdir()
                if entry.is_dir() and _VERSION_DIR_RE.fullmatch(entry.name)
            ),
            key=lambda item: (int(item.name[1:]), item.name),
        )

    @staticmethod
    def _validate_version_id(version_id: str) -> str:
        if not isinstance(version_id, str) or not _VERSION_ID_RE.fullmatch(version_id):
            raise FormatterError(
                "INVALID_INPUT",
                "version_id 必须为洁净版本节点 ID（审阅副本不能作为 parent）",
                details={"version_id": version_id},
            )
        return version_id

    def version_dir(self, version_id: str) -> Path:
        return self.versions_dir / self._validate_version_id(version_id)

    def get_version(self, version_id: str) -> VersionNode:
        vid = self._validate_version_id(version_id)
        path = self.version_dir(vid) / "version.json"
        if not path.is_file():
            raise FormatterError("INVALID_INPUT", f"版本不存在: {vid}", details={"version_id": vid})
        try:
            node = VersionNode.model_validate(read_json(path))
        except (OSError, ValueError, ValidationError) as exc:
            raise FormatterError(
                "LEDGER_TAMPERED",
                f"版本节点损坏: {path}",
                details={"path": str(path), "error": str(exc)},
            ) from exc
        if node.version_id != vid:
            raise FormatterError(
                "LEDGER_TAMPERED",
                "版本节点 ID 与目录不一致",
                details={"path": str(path), "version_id": vid},
            )
        records = self._chain.records()
        record = self._record_for_version(records, vid)
        self._verify_node_against_record(node, record)
        return node

    def _verified_version(self, version_id: str) -> VersionNode:
        node = self.get_version(version_id)
        stored = self.objects.object_path(node.base_sha256)
        if not stored.is_file() or sha256_file(stored) != node.base_sha256:
            raise FormatterError(
                "SEALED_BYTES",
                "版本对应封存对象缺失或哈希不符",
                details={"version_id": node.version_id, "sha256": node.base_sha256},
            )
        view = self.version_dir(node.version_id) / "base.docx"
        if not view.is_file() or sha256_file(view) != node.base_sha256:
            raise FormatterError(
                "SEALED_BYTES",
                "版本只读视图缺失或哈希不符",
                details={"version_id": node.version_id, "sha256": node.base_sha256},
            )
        return node

    def list_versions(self) -> list[VersionNode]:
        self.verify_integrity()
        directories = self._version_dirs()
        records = self._chain.records()
        versions: list[VersionNode] = []
        for entry in directories:
            node = self.get_version(entry.name)
            self._verify_node_against_record(node, self._record_for_version(records, entry.name))
            versions.append(node)
        return versions

    def _next_version_id(self) -> str:
        records = self._chain.records()
        numbers = [int(record["version_id"][1:]) for record in records if isinstance(record.get("version_id"), str)]
        numbers.extend(int(entry.name[1:]) for entry in self._version_dirs())
        next_number = max(numbers, default=0) + 1
        version_id = f"v{next_number:03d}"
        if (self.versions_dir / version_id).exists():
            raise FormatterError(
                "LEDGER_TAMPERED",
                f"下一版本目录已存在但未登记: {version_id}",
                details={"version_id": version_id},
            )
        return version_id

    @staticmethod
    def _cleanup_version_dir(version_dir: Path) -> None:
        if not version_dir.exists():
            return
        base_view = version_dir / "base.docx"
        if base_view.exists():
            try:
                unprotect_file(base_view)
            except OSError:
                pass
        shutil.rmtree(version_dir, ignore_errors=True)

    def _commit_node(
        self,
        node: VersionNode,
        *,
        event: str,
        input_sha256: str | None,
        staging_sha256: str | None,
    ) -> VersionNode:
        version_dir = self.version_dir(node.version_id)
        try:
            version_dir.mkdir(parents=False, exist_ok=False)
        except FileExistsError as exc:
            raise FormatterError(
                "LEDGER_TAMPERED",
                f"版本目录已存在但未登记: {node.version_id}",
                details={"version_id": node.version_id},
            ) from exc
        appended = False
        pending_marker = version_dir / ".pending"
        try:
            atomic_write_bytes(pending_marker, b"pending\n")
            self.objects.materialize_readonly_view(node.base_sha256, version_dir / "base.docx")
            atomic_write_json(version_dir / "version.json", node.model_dump(mode="json"))
            record = node.model_dump(mode="json")
            record.update(
                {
                    "event": event,
                    "input_sha256": input_sha256,
                    "output_sha256": node.base_sha256,
                    "staging_sha256": staging_sha256,
                }
            )
            self._chain.append(record)
            appended = True
            pending_marker.unlink(missing_ok=True)
            self.refs.update_head(node.version_id)
        except Exception:
            if not appended:
                self._cleanup_version_dir(version_dir)
            raise
        return node

    @staticmethod
    def _validate_reason(reason: str, allowed: set[str]) -> str:
        if reason not in allowed:
            raise FormatterError("INVALID_INPUT", f"version reason 无效: {reason}", details={"reason": reason})
        return reason

    @staticmethod
    def _build_node(**payload: Any) -> VersionNode:
        try:
            return VersionNode(**payload)
        except ValidationError as exc:
            raise FormatterError(
                "INVALID_INPUT",
                "版本节点字段无效",
                details={"error": str(exc)},
            ) from exc

    def create_initial_version(
        self,
        staging_docx: str | Path,
        reason: str = "bootstrap",
        spec_sha256: str | None = None,
        resolved_review_items: list[str] | None = None,
        txn_id: str | None = None,
    ) -> VersionNode:
        self.verify_integrity()
        if self._chain.verify_integrity() != 0 or self.refs.get_head() is not None or self._version_dirs():
            raise FormatterError("INVALID_INPUT", "初始版本已存在，应使用 fork_version")
        self._validate_reason(reason, _ALLOWED_REASONS)
        digest = self.objects.seal_bytes(staging_docx)
        node = self._build_node(
            version_id="v001",
            parent_version_id=None,
            base_sha256=digest,
            reason=reason,
            resolved_review_items=list(resolved_review_items or []),
            restored_from=None,
            spec_sha256=spec_sha256,
            txn_id=txn_id,
        )
        return self._commit_node(
            node,
            event="init",
            input_sha256=digest,
            staging_sha256=digest,
        )

    def fork_version(
        self,
        parent_version_id: str,
        staging_docx: str | Path | None = None,
        reason: str = "fix",
        resolved_review_items: list[str] | None = None,
        spec_sha256: str | None = None,
        txn_id: str | None = None,
    ) -> VersionNode:
        self.verify_integrity()
        self._validate_reason(reason, {"fix", "review_resolve", "resolution_only"})
        parent = self._verified_version(parent_version_id)
        staging_sha256: str | None = None
        if staging_docx is None:
            if reason != "resolution_only":
                raise FormatterError(
                    "INVALID_INPUT",
                    "fork 需要 staging_docx，除 resolution_only 外",
                    details={"parent_version_id": parent.version_id, "reason": reason},
                )
            base_sha256 = parent.base_sha256
        elif reason == "resolution_only":
            staging_path = Path(staging_docx)
            if not staging_path.is_file():
                raise FormatterError("INVALID_INPUT", f"staging 文件不存在: {staging_path}")
            digest = sha256_file(staging_path)
            if digest != parent.base_sha256:
                raise FormatterError(
                    "INVALID_INPUT",
                    "resolution_only 版本不得改变文档字节",
                    details={"parent_sha256": parent.base_sha256, "staging_sha256": digest},
                )
            base_sha256 = parent.base_sha256
            staging_sha256 = digest
        else:
            base_sha256 = self.objects.seal_bytes(staging_docx)
            staging_sha256 = base_sha256
        version_id = self._next_version_id()
        node = self._build_node(
            version_id=version_id,
            parent_version_id=parent.version_id,
            base_sha256=base_sha256,
            reason=reason,
            resolved_review_items=list(resolved_review_items or []),
            restored_from=None,
            spec_sha256=spec_sha256,
            txn_id=txn_id,
        )
        return self._commit_node(
            node,
            event="fork",
            input_sha256=parent.base_sha256,
            staging_sha256=staging_sha256,
        )

    def restore_version(self, target_version_id: str, txn_id: str | None = None) -> VersionNode:
        self.verify_integrity()
        target = self._verified_version(target_version_id)
        head = self.refs.get_head()
        parent_version_id: str | None = None
        input_sha256: str | None = None
        if head is not None:
            parent = self._verified_version(head.version_id)
            parent_version_id = parent.version_id
            input_sha256 = parent.base_sha256
        version_id = self._next_version_id()
        node = self._build_node(
            version_id=version_id,
            parent_version_id=parent_version_id,
            base_sha256=target.base_sha256,
            reason="restore",
            resolved_review_items=[],
            restored_from=target.version_id,
            spec_sha256=target.spec_sha256,
            txn_id=txn_id,
        )
        return self._commit_node(
            node,
            event="restore",
            input_sha256=input_sha256 if input_sha256 is not None else target.base_sha256,
            staging_sha256=None,
        )


__all__ = ["ChainedJsonl", "GENESIS_SHA256", "VersionLedger"]
