"""ZIP 解压前路径与展开体积守卫。"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path, PurePosixPath

_DRIVE = re.compile(r"^[A-Za-z]:")


class ZipSecurityError(ValueError):
    pass


def validate_zip_member(name: str, total_bytes: int, max_total_bytes: int) -> None:
    if not name or "\x00" in name or "\\" in name:
        raise ZipSecurityError(f"不安全的 ZIP 条目: {name!r}")
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if path.is_absolute() or _DRIVE.match(normalized) or ".." in path.parts:
        raise ZipSecurityError(f"ZIP 路径穿越: {name!r}")
    if any(part in {"", "."} for part in normalized.split("/")[:-1]):
        raise ZipSecurityError(f"ZIP 路径包含空段: {name!r}")
    if total_bytes > max_total_bytes:
        raise ZipSecurityError("ZIP 展开体积超过限制")


def validate_zip_file(
    archive: str | Path,
    *,
    required_parts: tuple[str, ...] = ("word/document.xml", "[Content_Types].xml"),
    max_total_bytes: int = 512 * 1024 * 1024,
) -> list[str]:
    """校验 ZIP 安全性与必需 OOXML 部件，返回规范化成员名列表。"""
    try:
        with zipfile.ZipFile(archive) as zf:
            members = zf.infolist()
            total = sum(member.file_size for member in members)
            names: list[str] = []
            seen: set[str] = set()
            for member in members:
                validate_zip_member(member.filename, total, max_total_bytes)
                if (member.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ZipSecurityError("ZIP 软链接条目被拒绝")
                normalized = member.filename.replace("\\", "/")
                if normalized in seen:
                    raise ZipSecurityError(f"ZIP 包含重复条目: {member.filename!r}")
                seen.add(normalized)
                names.append(normalized)
            bad = zf.testzip()
            if bad is not None:
                raise ZipSecurityError(f"ZIP 校验失败: {bad!r}")
    except ZipSecurityError:
        raise
    except zipfile.BadZipFile as exc:
        raise ZipSecurityError(f"不是合法 ZIP 文件: {exc}") from exc
    missing = [part for part in required_parts if part not in seen]
    if missing:
        raise ZipSecurityError(f"ZIP 缺少必需 OOXML 部件: {missing}")
    return names


def safe_extract_zip(archive: str | Path, destination: str | Path, *, max_total_bytes: int = 512 * 1024 * 1024) -> None:
    destination = Path(destination).resolve()
    with zipfile.ZipFile(archive) as zf:
        members = zf.infolist()
        total = sum(member.file_size for member in members)
        for member in members:
            validate_zip_member(member.filename, total, max_total_bytes)
            if (member.external_attr >> 16) & 0o170000 == 0o120000:
                raise ZipSecurityError("ZIP 软链接条目被拒绝")
        # 解压后逐项验证真实路径，防止平台解析差异。
        for member in members:
            target = (destination / member.filename).resolve()
            if not target.is_relative_to(destination):
                raise ZipSecurityError(f"ZIP 目标越界: {member.filename!r}")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as source, target.open("wb") as output:
                while chunk := source.read(1024 * 1024):
                    output.write(chunk)
