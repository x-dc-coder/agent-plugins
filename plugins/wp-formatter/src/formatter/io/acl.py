"""跨平台只读属性与 Windows 拒写 ACL；保护解除供测试清理。"""
from __future__ import annotations

import ctypes
import os
import subprocess
from pathlib import Path

FILE_ATTRIBUTE_READONLY = 0x01
_ACL_USERS: dict[str, tuple[str, ...]] = {}


def set_readonly(path: str | Path) -> None:
    target = Path(path)
    if os.name == "nt":
        if not ctypes.windll.kernel32.SetFileAttributesW(str(target), FILE_ATTRIBUTE_READONLY):
            raise OSError("SetFileAttributesW 设置只读属性失败")
    else:
        target.chmod(target.stat().st_mode & ~0o222)


def clear_readonly(path: str | Path) -> None:
    target = Path(path)
    if os.name == "nt":
        attributes = ctypes.windll.kernel32.GetFileAttributesW(str(target))
        if attributes != 0xFFFFFFFF:
            ctypes.windll.kernel32.SetFileAttributesW(str(target), attributes & ~FILE_ATTRIBUTE_READONLY)
    else:
        target.chmod(target.stat().st_mode | 0o200)


def _acl_targets(path: str | Path) -> tuple[str, ...]:
    if os.name != "nt":
        return ()
    # 使用当前令牌 SID；显式列出写入类权限，避开 (W) 携带的同步位导致只读目标连读取都被拒。
    result = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False,
    )
    sids = []
    for line in result.stdout.replace('"', "").splitlines():
        parts = [part.strip() for part in line.split(",")]
        if len(parts) >= 2 and parts[-1].startswith("S-1-"):
            sids.append(f"*{parts[-1]}")
    return tuple(sids)


def _run_icacls(path: Path, *args: str) -> None:
    result = subprocess.run(["icacls", str(path), *args], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", check=False)
    if result.returncode != 0:
        raise OSError(f"icacls 失败: {result.stdout} {result.stderr}")


def deny_write(path: str | Path) -> bool:
    """Windows 对当前用户追加显式拒写 ACE；POSIX 由只读位提供保护。"""
    if os.name != "nt":
        set_readonly(path)
        return False
    target = Path(path).resolve()
    sids = _acl_targets(target)
    if not sids:
        raise OSError("无法解析当前用户 SID")
    _run_icacls(target, "/deny", *(f"{sid}:(WD,AD,WEA,WA)" for sid in sids))
    _ACL_USERS[str(target)] = sids
    return True


def is_write_denied(path: str | Path) -> bool:
    return str(Path(path).resolve()) in _ACL_USERS


def cleanup_protection(path: str | Path) -> None:
    """撤销本模块添加的 ACE 与只读属性，使 tmp_path 可回收。"""
    target = Path(path).resolve()
    if os.name == "nt":
        for sid in _ACL_USERS.pop(str(target), ()):
            _run_icacls(target, "/remove:d", sid)
    clear_readonly(target)


def protect_readonly_file(path: str | Path) -> None:
    """封存文件保护：置只读属性并追加拒写 ACL。"""
    target = Path(path).resolve()
    set_readonly(target)
    deny_write(target)


def unprotect_file(path: str | Path) -> None:
    """解除 protect_readonly_file 施加的保护，供测试与显式清理使用。"""
    target = Path(path)
    if not target.exists():
        _ACL_USERS.pop(str(target.resolve()), None)
        return
    cleanup_protection(target)
