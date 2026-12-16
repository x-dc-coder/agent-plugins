"""内容寻址对象库与封存目标守卫（I1–I4）。"""
from __future__ import annotations

import os
import re
import stat
import tempfile
from pathlib import Path

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.io.acl import is_write_denied, protect_readonly_file
from formatter.io.fs import atomic_write_bytes, sha256_bytes, sha256_file
from formatter.schema.version import SHA256_PATTERN, VERSION_ID_PATTERN

_SHA256_RE = re.compile(SHA256_PATTERN)
_VERSION_ID_RE = re.compile(VERSION_ID_PATTERN)
_VERSION_DIR_RE = re.compile(r"^v[0-9]{3,}$")


def object_sha256(path: str | Path) -> str:
    """对象文件内容 SHA-256（便于调用方核对封存字节）。"""
    return sha256_file(path)


def _validate_sha256(value: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise FormatterError("INVALID_INPUT", "sha256 必须为小写 64 位十六进制", details={"sha256": value})
    return value


def _norm(path: str | Path) -> str:
    return os.path.normcase(os.path.abspath(str(Path(path).expanduser().resolve())))


class ObjectStore:
    """objects/<aa>/<sha256>.docx 唯一字节存储。"""

    def __init__(self, paths: FormatterPaths):
        self.paths = paths
        self.paths.initialize()
        self.versions_dir = self.paths.project / "versions"
        self.objects_dir = self.versions_dir / "objects"

    def object_path(self, sha256: str) -> Path:
        digest = _validate_sha256(sha256)
        return self.objects_dir / digest[:2] / f"{digest}.docx"

    def is_sealed_target(self, target: str | Path) -> bool:
        """判断目标路径是否属于封存路径（objects/ 或任何 v00k/base.docx）。"""
        candidate = Path(target).expanduser()
        normalized = _norm(candidate)
        try:
            if os.path.commonpath([normalized, _norm(self.objects_dir)]) == _norm(self.objects_dir):
                return True
        except ValueError:
            pass
        try:
            relative = Path(os.path.relpath(normalized, _norm(self.versions_dir)))
        except ValueError:
            return False
        parts = relative.parts
        if relative.is_absolute() or not parts or parts[0] == "..":
            return False
        return (
            len(parts) == 2
            and _VERSION_DIR_RE.fullmatch(parts[0]) is not None
            and parts[1].lower() == "base.docx"
        )

    def _is_pending_version_view(self, target: str | Path) -> bool:
        """仅允许在已写入 .pending 标记的新版本目录内初始化 base.docx 逻辑视图。"""
        normalized = _norm(target)
        try:
            relative = Path(os.path.relpath(normalized, _norm(self.versions_dir)))
        except ValueError:
            return False
        parts = relative.parts
        if (
            relative.is_absolute()
            or len(parts) != 2
            or _VERSION_DIR_RE.fullmatch(parts[0]) is None
            or parts[1].lower() != "base.docx"
        ):
            return False
        return (self.versions_dir / parts[0] / ".pending").is_file()

    def assert_writable_target(self, target: str | Path) -> None:
        """I3/I4：拒绝写入封存路径，以及拒绝原地改写封存字节的任意副本。"""
        if self.is_sealed_target(target):
            raise FormatterError(
                "SEALED_TARGET",
                "禁止改写封存目标路径",
                details={"target": str(target)},
            )
        self.assert_not_sealed_bytes(target)

    def assert_not_sealed_bytes(self, target: str | Path) -> None:
        """I4：目标当前字节命中对象库中任意封存对象时拒绝原地改写。"""
        path = Path(target)
        if not path.is_file():
            return
        digest = sha256_file(path)
        stored = self.object_path(digest)
        if stored.is_file() and sha256_file(stored) == digest:
            raise FormatterError(
                "SEALED_BYTES",
                "目标字节命中已封存对象，禁止原地改写",
                details={"target": str(path), "sha256": digest},
            )

    @staticmethod
    def _ensure_protected(path: Path) -> None:
        readonly = not bool(path.stat().st_mode & stat.S_IWRITE)
        denied = is_write_denied(path) if os.name == "nt" else True
        if not (readonly and denied):
            protect_readonly_file(path)

    def seal_bytes(self, staging_path: str | Path) -> str:
        """I1/I2：从 staging 封存对象；同哈希复用且绝不覆盖已有对象。"""
        if isinstance(staging_path, (bytes, bytearray, memoryview)):
            temporary_dir = self.versions_dir / ".staging"
            temporary_dir.mkdir(parents=True, exist_ok=True)
            descriptor, name = tempfile.mkstemp(prefix="seal-", suffix=".docx", dir=temporary_dir)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(bytes(staging_path))
                    stream.flush()
                    os.fsync(stream.fileno())
                return self.seal_bytes(Path(name))
            finally:
                Path(name).unlink(missing_ok=True)
        staging = Path(staging_path)
        if not staging.is_file():
            raise FormatterError("INVALID_INPUT", f"staging 文件不存在: {staging}", details={"path": str(staging)})
        first_digest = sha256_file(staging)
        payload = staging.read_bytes()
        second_digest = sha256_bytes(payload)
        if first_digest != second_digest:
            raise FormatterError("SEALED_BYTES", "staging 读取期间内容发生变化", details={"path": str(staging)})
        digest = first_digest
        target = self.object_path(digest)
        if target.exists():
            if not target.is_file() or sha256_file(target) != digest:
                raise FormatterError(
                    "SEALED_BYTES",
                    "对象库已有条目哈希不一致，拒绝覆盖",
                    details={"object": str(target), "sha256": digest},
                )
            self._ensure_protected(target)
            return digest
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            if sha256_file(target) != digest:
                raise FormatterError(
                    "SEALED_BYTES",
                    "对象库并发写入哈希不一致",
                    details={"object": str(target), "sha256": digest},
                )
            self._ensure_protected(target)
            return digest
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            readback = target.read_bytes()
            if sha256_bytes(readback) != digest:
                raise FormatterError(
                    "SEALED_BYTES",
                    "封存对象回读哈希不一致",
                    details={"object": str(target), "sha256": digest},
                )
            protect_readonly_file(target)
        except Exception:
            # 回读失败时移除不完整对象，避免留下可被误引用的半成品。
            if target.exists():
                try:
                    target.unlink()
                except OSError:
                    pass
            raise
        return digest

    def seal_file(self, staging_path: str | Path) -> str:
        """seal_bytes 的语义别名。"""
        return self.seal_bytes(staging_path)

    def materialize_readonly_view(self, sha256: str, dest: str | Path) -> Path:
        """将对象字节落为只读逻辑视图（v00k/base.docx），不维护第二份可写真相。"""
        digest = _validate_sha256(sha256)
        source = self.object_path(digest)
        if not source.is_file() or sha256_file(source) != digest:
            raise FormatterError(
                "SEALED_BYTES",
                "对象库缺少对应封存对象或哈希不符",
                details={"sha256": digest, "object": str(source)},
            )
        target = Path(dest)
        if target.is_symlink():
            raise FormatterError(
                "SEALED_TARGET",
                "只读视图目标不得为符号链接",
                details={"dest": str(target), "sha256": digest},
            )
        if target.exists():
            if not target.is_file():
                raise FormatterError(
                    "SEALED_TARGET",
                    "只读视图目标不是普通文件",
                    details={"dest": str(target), "sha256": digest},
                )
            # 已有目标一律经 I3/I4 守卫拒绝改写：封存路径/字节报对应错误，其余普通文件同样不覆盖。
            self.assert_writable_target(target)
            raise FormatterError(
                "SEALED_TARGET",
                "只读视图已存在，拒绝覆盖",
                details={"dest": str(target), "sha256": digest},
            )
        if self.is_sealed_target(target):
            if not self._is_pending_version_view(target):
                raise FormatterError(
                    "SEALED_TARGET",
                    "禁止写入封存目标路径",
                    details={"target": str(target)},
                )
            self.assert_not_sealed_bytes(target)
        else:
            self.assert_writable_target(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = source.read_bytes()
        if sha256_bytes(payload) != digest:
            raise FormatterError("SEALED_BYTES", "对象读取期间哈希变化", details={"sha256": digest})
        atomic_write_bytes(target, payload)
        if sha256_file(target) != digest:
            raise FormatterError(
                "SEALED_BYTES",
                "只读视图写入后哈希不一致",
                details={"dest": str(target), "sha256": digest},
            )
        protect_readonly_file(target)
        return target

    @staticmethod
    def export_version_name(stem: str, version_id: str) -> str:
        """生成 <stem>.<short_ver>.docx 逻辑导出名。"""
        if not isinstance(stem, str) or not stem.strip():
            raise FormatterError("INVALID_INPUT", "导出文件 stem 不能为空")
        if not _VERSION_ID_RE.fullmatch(version_id):
            raise FormatterError("INVALID_INPUT", "version_id 格式无效", details={"version_id": version_id})
        base = stem.strip()
        if base.lower().endswith(".docx"):
            base = base[:-5]
        base = Path(base).name
        if not base:
            raise FormatterError("INVALID_INPUT", "导出文件 stem 不能为空")
        return f"{base}.{version_id}.docx"


__all__ = ["ObjectStore", "object_sha256"]
