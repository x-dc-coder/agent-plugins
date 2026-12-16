"""intent → staging → validate → seal → receipt 事务状态机。"""
from __future__ import annotations

import re
import secrets
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.io.acl import unprotect_file
from formatter.io.fs import atomic_write_bytes, atomic_write_json, read_json, sha256_bytes, sha256_file
from formatter.schema.txn import TransactionIntent, TransactionReceipt

MARKER = "validate.json"
_VERSION_DIR_RE = re.compile(r"^v[0-9]{3,}$")


class TransactionManager:
    def __init__(self, paths: FormatterPaths):
        self.paths = paths
        self.paths.initialize()
        self.transaction_dir: Path | None = None
        self.state = "idle"
        self.txn_id = ""
        self._audit_once = False

    def _new_id(self) -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        return f"txn_{stamp}_{secrets.token_hex(4)}"

    def _append_audit(self, event: str, **fields: Any) -> None:
        from formatter.io.fs import append_jsonl
        append_jsonl(self.paths.project / "audit/transactions.jsonl", {
            "txn_id": self.txn_id, "event": event, "state": self.state, **fields,
        })

    def _seal(self, payload: bytes) -> dict[str, Any]:
        # W1.2 只建立 staging 封存证据；版本对象库业务在 W1.4 实现。
        target = self.transaction_dir / "sealed.bin"
        atomic_write_bytes(target, payload)
        return {"staging_sha256": sha256_file(target), "bytes": len(payload)}

    def _write_validate_marker(self) -> None:
        atomic_write_json(self.transaction_dir / "staging" / MARKER, {
            "txn_id": self.txn_id, "files": {"base.docx": sha256_file(self.transaction_dir / "staging/base.docx")},
        })

    def _load_marker(self) -> dict | None:
        try:
            marker = read_json(self.transaction_dir / "staging" / MARKER)
            files = marker.get("files", {})
            if marker.get("txn_id") != self.txn_id or "base.docx" not in files:
                return None
            payload = self.transaction_dir / "staging/base.docx"
            if sha256_file(payload) != files["base.docx"]:
                return None
            return marker
        except (OSError, ValueError, AttributeError):
            return None

    def _mark_aborted(self) -> None:
        atomic_write_bytes(self.transaction_dir / "aborted", b"aborted\n")
        self.state = "aborted"

    def _complete(self, outputs: dict[str, Any], plan_hash: str, kind: str) -> TransactionReceipt:
        self.state = "sealed"
        self._seal((self.transaction_dir / "staging/base.docx").read_bytes())
        if not self._load_marker():
            self._mark_aborted()
            return None
        self.state = "audit_pending"
        self._append_audit("commit", outputs=outputs, plan_hash=plan_hash)
        self.state = "committed"
        receipt = TransactionReceipt(txn_id=self.txn_id, kind=kind, outputs=outputs, plan_hash=plan_hash)
        atomic_write_json(self.transaction_dir / "receipt.json", receipt.model_dump(mode="json"))
        return receipt

    def run(self, *, kind: str, inputs: dict[str, Any], payload: bytes,
            validate: Callable[[Path], bool] | None = None) -> TransactionReceipt | None:
        if len(payload) > 256 * 1024 * 1024:
            raise FormatterError("INVALID_INPUT", "事务输入超过 256 MiB")
        txn_id = self._new_id()
        transaction_dir = self.paths.project / "transactions" / txn_id
        transaction_dir.mkdir(parents=False, exist_ok=False)
        self.transaction_dir, self.txn_id = transaction_dir, txn_id
        self.state = "intent"
        intent = TransactionIntent(txn_id=txn_id, kind=kind, inputs=inputs, plan_hash=sha256_bytes(payload))
        atomic_write_json(transaction_dir / "intent.json", intent.model_dump(mode="json"))
        self._append_audit("intent", plan_hash=intent.plan_hash)
        self.state = "staging"
        staging = transaction_dir / "staging"
        staging.mkdir()
        atomic_write_bytes(staging / "base.docx", payload)
        self.state = "validated"
        self._write_validate_marker()
        if validate is not None and not validate(staging):
            self._mark_aborted()
            self._append_audit("aborted", reason="validation_failed")
            return None
        self.state = "sealed"
        try:
            self._complete(intent.outputs, intent.plan_hash, kind)
        except OSError as exc:
            if self.state == "sealed":
                atomic_write_bytes(transaction_dir / "seal_failed", b"seal_failed\n")
                self._mark_aborted()
                return None
            # 对象只能保持 audit_pending，成功响应与 receipt 均不得出现。
            self.state = "audit_pending"
            atomic_write_bytes(transaction_dir / "audit_pending", b"pending\n")
            try:
                atomic_write_json(transaction_dir / "intent.json", intent.model_copy(update={
                    "state": "audit_pending", "outputs": {}, "error": {"code": "AUDIT_WRITE_FAILED", "message": str(exc)},
                }).model_dump(mode="json"))
            except OSError:
                pass
            return None
        return TransactionReceipt.model_validate(read_json(transaction_dir / "receipt.json"))

    def visible_version_count(self) -> int:
        """W1.2 不产生业务版本；W1.4 接入 versions 账本后扩展。"""
        return 0

    def receipt_count(self) -> int:
        if not self.paths.project.exists():
            return 0
        return sum(1 for path in (self.paths.project / "transactions").glob("*/receipt.json")
                   if self._valid_receipt(path))

    @staticmethod
    def _valid_receipt(path: Path) -> bool:
        try:
            return TransactionReceipt.model_validate(read_json(path)).state == "committed"
        except (OSError, ValueError):
            return False

    def _recover_pending_versions(self) -> int:
        """清理崩溃遗留的 versions/v*/.pending 未入账孤儿目录。"""
        versions_dir = self.paths.project / "versions"
        if not versions_dir.is_dir():
            return 0
        from formatter.versions.ledger import ChainedJsonl

        chain = ChainedJsonl(versions_dir / "ledger.jsonl", versions_dir / "ledger.head.json")
        records = chain.records()
        recorded = {
            record.get("version_id") for record in records if isinstance(record.get("version_id"), str)
        }
        cleaned = 0
        for entry in sorted(versions_dir.iterdir()):
            if not entry.is_dir() or not _VERSION_DIR_RE.fullmatch(entry.name):
                continue
            pending = entry / ".pending"
            if not pending.is_file():
                continue
            if entry.name in recorded:
                # 账本追加成功但未移除标记：版本已入账，仅清理标记。
                try:
                    pending.unlink()
                except OSError:
                    pass
                continue
            base_view = entry / "base.docx"
            if base_view.exists():
                try:
                    unprotect_file(base_view)
                except OSError:
                    pass
            shutil.rmtree(entry, ignore_errors=True)
            if not entry.exists():
                cleaned += 1
        return cleaned

    def recover_transactions(self) -> dict[str, int]:
        result = {
            "committed": 0,
            "aborted": 0,
            "audit_pending": 0,
            "orphans_cleaned": self._recover_pending_versions(),
        }
        root = self.paths.project / "transactions"
        if not root.exists():
            return result
        for transaction_dir in sorted(root.iterdir()):
            if not transaction_dir.is_dir():
                continue
            self.transaction_dir, self.txn_id = transaction_dir, transaction_dir.name
            if (transaction_dir / "aborted").exists() or (transaction_dir / "receipt.json").exists():
                result["aborted" if (transaction_dir / "aborted").exists() else "committed"] += 1
                continue
            marker = self._load_marker()
            if marker is None or (transaction_dir / "seal_failed").exists():
                self._mark_aborted()
                self._append_audit("recover_aborted", reason="incomplete_staging")
                result["aborted"] += 1
                continue
            self.state = "sealed"
            intent = TransactionIntent.model_validate(read_json(transaction_dir / "intent.json"))
            try:
                sealed_path = transaction_dir / "sealed.bin"
                if not sealed_path.exists() or sha256_file(sealed_path) != marker["files"]["base.docx"]:
                    self._seal((transaction_dir / "staging/base.docx").read_bytes())
                outputs = {"staging_sha256": marker["files"]["base.docx"]}
                if self._append_audit_pending_marker(transaction_dir):
                    result["audit_pending"] += 1
                self._complete(outputs, intent.plan_hash, intent.kind)
                result["committed"] += 1
                (transaction_dir / "audit_pending").unlink(missing_ok=True)
            except OSError:
                self.state = "audit_pending"
                atomic_write_bytes(transaction_dir / "audit_pending", b"pending\n")
                result["audit_pending"] += 1
        self.transaction_dir = None
        self.state = "idle"
        return result

    @staticmethod
    def _append_audit_pending_marker(transaction_dir: Path) -> bool:
        return (transaction_dir / "audit_pending").exists()
