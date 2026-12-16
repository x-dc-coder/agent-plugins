"""refs/head.json 与 refs/branches/<name>.json 原子指针存储（I5）。"""
from __future__ import annotations

import re
from pathlib import Path

from pydantic import ValidationError

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.io.fs import atomic_write_json, read_json
from formatter.schema.common import utc_now
from formatter.schema.version import VERSION_ID_PATTERN, RefPointer

_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_VERSION_ID_RE = re.compile(VERSION_ID_PATTERN)


class RefStore:
    """可更新引用指针；只允许临时文件原子替换，禁止原地改写。"""

    def __init__(self, paths: FormatterPaths):
        self.paths = paths
        self.paths.initialize()
        self.refs_dir = self.paths.project / "versions" / "refs"
        self.head_path = self.refs_dir / "head.json"
        self.branches_dir = self.refs_dir / "branches"

    def _branch_path(self, name: str) -> Path:
        if not isinstance(name, str) or not _BRANCH_RE.fullmatch(name):
            raise FormatterError("INVALID_INPUT", "分支名必须为 ASCII 标识", details={"branch": name})
        return self.branches_dir / f"{name}.json"

    @staticmethod
    def _validate_version_id(version_id: str) -> str:
        if not isinstance(version_id, str) or not _VERSION_ID_RE.fullmatch(version_id):
            raise FormatterError("INVALID_INPUT", "version_id 格式无效", details={"version_id": version_id})
        return version_id

    @staticmethod
    def _load_pointer(path: Path) -> RefPointer | None:
        if not path.exists():
            return None
        try:
            payload = read_json(path)
            return RefPointer.model_validate(payload)
        except (OSError, ValueError, ValidationError) as exc:
            raise FormatterError(
                "LEDGER_TAMPERED",
                f"引用指针损坏: {path}",
                details={"path": str(path), "error": str(exc)},
            ) from exc

    def get_head(self) -> RefPointer | None:
        return self._load_pointer(self.head_path)

    def get_branch(self, name: str = "main") -> RefPointer | None:
        return self._load_pointer(self._branch_path(name))

    def update_head(self, version_id: str, branch: str = "main") -> RefPointer:
        """原子更新 head.json 与 branches/<branch>.json。"""
        version = self._validate_version_id(version_id)
        branch_path = self._branch_path(branch)
        updated_at = utc_now()
        head = RefPointer(ref="head", version_id=version, updated_at=updated_at)
        branch_pointer = RefPointer(ref=f"branches/{branch}", version_id=version, updated_at=updated_at)
        self.refs_dir.mkdir(parents=True, exist_ok=True)
        self.branches_dir.mkdir(parents=True, exist_ok=True)
        # I5：两条指针都经临时文件 + os.replace 原子替换，不原地截断写入。
        atomic_write_json(self.head_path, head.model_dump(mode="json"))
        atomic_write_json(branch_path, branch_pointer.model_dump(mode="json"))
        return head


__all__ = ["RefStore"]
