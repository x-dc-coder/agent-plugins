"""Win32 进程与窗口反查原语。

只依赖标准库 ctypes；严禁按进程名强杀 Word（本模块不提供任何终止进程接口）。
"""
from __future__ import annotations

import ctypes
import sys
import time
from typing import Any

_WIN32_READY = False
_USER32: Any = None
_KERNEL32: Any = None
_WINTYPES: Any = None
_WNDENUMPROC: Any = None


def _require_windows() -> None:
    if sys.platform != "win32":
        raise OSError("Win32 窗口/进程反查仅在 Windows 可用")


def _load_win32() -> tuple[Any, Any]:
    """延迟加载并配置 Win32 API 签名，保证模块在非 Windows 平台可导入。"""
    global _WIN32_READY, _USER32, _KERNEL32, _WINTYPES, _WNDENUMPROC
    _require_windows()
    if not _WIN32_READY:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user32.FindWindowW.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.GetExitCodeProcess.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        _USER32 = user32
        _KERNEL32 = kernel32
        _WINTYPES = wintypes
        _WNDENUMPROC = enum_proc
        _WIN32_READY = True
    return _USER32, _KERNEL32


def find_word_window(nonce: str) -> tuple[int, int]:
    """按 Caption nonce 反查唯一 OpusApp 窗口。

    先尝试 FindWindowW("OpusApp", nonce) 精确命中，再用 EnumWindows 枚举全部
    class=OpusApp 且标题包含 nonce 的窗口合并去重。只有唯一命中才返回
    (hwnd, pid)，否则返回 (0, 0)，由调用方报 WORD_IDENTITY_UNRESOLVED。
    """
    if not nonce:
        return 0, 0
    user32, _ = _load_win32()
    wintypes = _WINTYPES

    matched: set[int] = set()
    direct = user32.FindWindowW("OpusApp", nonce)
    if direct:
        matched.add(int(direct))

    def _callback(hwnd: int, _lparam: int) -> bool:
        class_buf = ctypes.create_unicode_buffer(128)
        if user32.GetClassNameW(hwnd, class_buf, 128) and class_buf.value == "OpusApp":
            title_buf = ctypes.create_unicode_buffer(1024)
            user32.GetWindowTextW(hwnd, title_buf, 1024)
            if nonce in title_buf.value:
                matched.add(int(hwnd))
        return True

    user32.EnumWindows(_WNDENUMPROC(_callback), 0)
    if len(matched) != 1:
        return 0, 0
    hwnd = next(iter(matched))
    pid = wintypes.DWORD(0)
    if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
        return 0, 0
    if int(pid.value) == 0:
        return 0, 0
    return hwnd, int(pid.value)


def get_process_creation_time(pid: int) -> int:
    """读取进程创建时间（FILETIME 64 位整数），用于防 PID 复用。"""
    if pid <= 0:
        raise OSError("无效 PID")
    _, kernel32 = _load_win32()
    wintypes = _WINTYPES
    # PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel32.OpenProcess(0x1000, False, int(pid))
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        creation = wintypes.FILETIME()
        exit_time = wintypes.FILETIME()
        kernel_time = wintypes.FILETIME()
        user_time = wintypes.FILETIME()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_time),
            ctypes.byref(kernel_time),
            ctypes.byref(user_time),
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        return (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
    finally:
        kernel32.CloseHandle(handle)


def window_exists(hwnd: int) -> bool:
    if hwnd <= 0:
        return False
    user32, _ = _load_win32()
    return bool(user32.IsWindow(int(hwnd)))


def get_window_pid(hwnd: int) -> int:
    if hwnd <= 0:
        return 0
    user32, _ = _load_win32()
    wintypes = _WINTYPES
    pid = wintypes.DWORD(0)
    if not user32.GetWindowThreadProcessId(int(hwnd), ctypes.byref(pid)):
        return 0
    return int(pid.value)


def get_window_class(hwnd: int) -> str:
    if hwnd <= 0:
        return ""
    user32, _ = _load_win32()
    class_buf = ctypes.create_unicode_buffer(128)
    if not user32.GetClassNameW(int(hwnd), class_buf, 128):
        return ""
    return class_buf.value


def get_window_text(hwnd: int) -> str:
    if hwnd <= 0:
        return ""
    user32, _ = _load_win32()
    title_buf = ctypes.create_unicode_buffer(1024)
    if not user32.GetWindowTextW(int(hwnd), title_buf, 1024):
        return ""
    return title_buf.value


def detect_modal_windows(pid: int) -> list[int]:
    """枚举同 PID 的可见 #32770 对话框句柄。"""
    if pid <= 0:
        return []
    user32, _ = _load_win32()
    wintypes = _WINTYPES
    modals: list[int] = []

    def _callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        class_buf = ctypes.create_unicode_buffer(128)
        if not user32.GetClassNameW(hwnd, class_buf, 128):
            return True
        if class_buf.value != "#32770":
            return True
        window_pid = wintypes.DWORD(0)
        if not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid)):
            return True
        if int(window_pid.value) == int(pid):
            modals.append(int(hwnd))
        return True

    user32.EnumWindows(_WNDENUMPROC(_callback), 0)
    return modals


def process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        _, kernel32 = _load_win32()
    except OSError:
        return False
    wintypes = _WINTYPES
    # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel32.OpenProcess(0x00100000 | 0x1000, False, int(pid))
    if not handle:
        return False
    try:
        exit_code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return int(exit_code.value) == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def wait_for_process_exit(pid: int, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + max(0.0, timeout_s)
    while time.monotonic() < deadline:
        if not process_exists(pid):
            return True
        time.sleep(0.05)
    return not process_exists(pid)
