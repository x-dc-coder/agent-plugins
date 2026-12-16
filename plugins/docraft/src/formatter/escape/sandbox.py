"""Windows Job Object + Restricted Token 的 L3 执行沙箱。

沙箱不可用时直接失败；这里没有普通 Python 子进程的回退路径。
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import msvcrt
import os
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping

from formatter.errors import FormatterError

_JOB_ACTIVE_PROCESS = 0x00000008
_JOB_MEMORY = 0x00000200
_JOB_KILL_ON_CLOSE = 0x00002000
_JOB_DIE_ON_EXCEPTION = 0x00000400
_CREATE_SUSPENDED = 0x00000004
_CREATE_NO_WINDOW = 0x08000000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_STARTF_USESTDHANDLES = 0x00000100
_TOKEN_ALL_ACCESS = 0xF01FF
_TOKEN_PRIMARY = 1
_SECURITY_IMPERSONATION_LEVEL = 2
_DISABLE_MAX_PRIVILEGE = 0x1
_SANDBOX_INERT = 0x0000C
_ERROR_ALREADY_EXISTS = 183
_STILL_ACTIVE = 259
_ACL_REVISION = 2
_SYSTEM_MANDATORY_LABEL_NO_WRITE_UP = 0x1
_OBJECT_INHERIT_ACE = 0x1
_CONTAINER_INHERIT_ACE = 0x2

_RUNNER_SOURCE = r'''import builtins
import io
import json
import os
import sys
from pathlib import Path

ROOT = Path.cwd().resolve()
MOUNT = ROOT / "partial.docx"
SPEC = ROOT / "spec.json"
MARKER = "WP_ESCAPE_VIOLATION:"


def denied(event, detail=""):
    print(MARKER + json.dumps({"event": event, "detail": str(detail)}), file=sys.stderr, flush=True)
    raise PermissionError(MARKER + event)


def checked_path(value):
    try:
        path = Path(value).resolve()
    except (TypeError, ValueError, OSError):
        denied("invalid_path", value)
    try:
        path.relative_to(ROOT)
    except ValueError:
        denied("outside_mount", path)
    if path.name not in {"partial.docx", "spec.json", "request.py", "_runner.py"} or path.parent != ROOT:
        denied("outside_mount", path)
    return path


def audit(event, args):
    if event == "open":
        path, mode, flags = args
        writing = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
        if writing:
            checked_path(path)
            if checked_path(path).name == "spec.json":
                denied("readonly_spec", path)
        elif isinstance(path, (str, bytes, os.PathLike)):
            candidate = Path(os.fsdecode(path)).resolve()
            if candidate.is_relative_to(ROOT):
                checked_path(candidate)
            elif not any(candidate.is_relative_to(Path(base).resolve()) for base in {sys.base_prefix, sys.prefix, *(p for p in sys.path if p)}):
                denied("read_outside_mount", candidate)
    elif event in {"os.rename", "os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.truncate", "os.link", "os.symlink", "os.utime"}:
        for value in args[:2]:
            if isinstance(value, (str, bytes, os.PathLike)):
                checked_path(value)
    elif event.startswith(("socket.", "subprocess.", "ctypes.", "winreg.")) or event in {"os.system", "os.popen", "os.exec", "os.spawn", "os.fork"}:
        denied(event, "")


sys.addaudithook(audit)
_original_open = builtins.open


def safe_open(file, mode="r", *args, **kwargs):
    if isinstance(file, (str, bytes, os.PathLike)):
        path = checked_path(file)
        if any(char in mode for char in "wax+") and path.name == "spec.json":
            denied("readonly_spec", path)
    return _original_open(file, mode, *args, **kwargs)


builtins.open = safe_open
io.open = safe_open

from lxml import etree


def secure_parser(*args, **kwargs):
    kwargs.update(resolve_entities=False, no_network=True, load_dtd=False)
    return _original_parser(*args, **kwargs)


_original_parser = etree.XMLParser
_original_parse = etree.parse
_original_fromstring = etree.fromstring
_original_xml = etree.XML
etree.XMLParser = secure_parser


def secure_parse(source, *args, **kwargs):
    kwargs.setdefault("parser", secure_parser())
    return _original_parse(source, *args, **kwargs)


def secure_fromstring(text, *args, **kwargs):
    kwargs.setdefault("parser", secure_parser())
    return _original_fromstring(text, *args, **kwargs)


def secure_xml(text, *args, **kwargs):
    kwargs.setdefault("parser", secure_parser())
    return _original_xml(text, *args, **kwargs)


etree.parse = secure_parse
etree.fromstring = secure_fromstring
etree.XML = secure_xml
source = SPEC.with_name("request.py").read_text(encoding="utf-8")
namespace = {"__name__": "__escape__", "__file__": str(ROOT / "request.py")}
exec(compile(source, namespace["__file__"], "exec"), namespace)
'''


@dataclass(frozen=True)
class SandboxProbe:
    sandbox_available: bool
    windows: bool
    job_object: bool
    restricted_token: bool
    low_integrity: bool
    details: dict[str, str] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return self.sandbox_available


def _winapi() -> ctypes.WinDLL:
    return ctypes.WinDLL("kernel32", use_last_error=True)


def _argtypes(library: ctypes.WinDLL, signatures: dict[str, list[type]]) -> None:
    for name, args in signatures.items():
        function = getattr(library, name)
        function.argtypes = args
        function.restype = ctypes.c_void_p if name.startswith("Create") or name == "GetCurrentProcess" else ctypes.c_int


def _job_signatures() -> dict[str, list[type]]:
    return {
        "CreateJobObjectW": [ctypes.c_void_p, ctypes.c_wchar_p],
        "SetInformationJobObject": [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32],
        "AssignProcessToJobObject": [ctypes.c_void_p, ctypes.c_void_p],
        "TerminateJobObject": [ctypes.c_void_p, ctypes.c_uint],
        "CloseHandle": [ctypes.c_void_p],
    }


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _restricted_token_signatures() -> dict[str, list[type]]:
    return {
        "CreateRestrictedToken": [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ],
        "CreateProcessWithTokenW": [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p,
            ctypes.c_uint32, ctypes.c_void_p, ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_wchar_p), ctypes.POINTER(ctypes.c_void_p),
        ],
        "GetCurrentProcess": [],
        "CloseHandle": [ctypes.c_void_p],
    }


def _low_integrity_sid() -> ctypes.c_void_p:
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.ConvertStringSidToSidW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_void_p)]
    advapi.ConvertStringSidToSidW.restype = ctypes.c_int
    sid = ctypes.c_void_p()
    if not advapi.ConvertStringSidToSidW("S-1-16-4096", ctypes.byref(sid)):
        raise OSError(ctypes.get_last_error(), "ConvertStringSidToSidW")
    return sid


def _advapi() -> ctypes.WinDLL:
    return ctypes.WinDLL("advapi32", use_last_error=True)


class _Luid(ctypes.Structure):
    _fields_ = [("LowPart", ctypes.c_uint32), ("HighPart", ctypes.c_int32)]


class _LuidAndAttributes(ctypes.Structure):
    _fields_ = [("Luid", _Luid), ("Attributes", ctypes.c_uint32)]


def _enable_impersonation(token: ctypes.c_void_p) -> None:
    advapi = _advapi()
    advapi.LookupPrivilegeValueW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.POINTER(_Luid)]
    advapi.LookupPrivilegeValueW.restype = ctypes.c_int
    advapi.AdjustTokenPrivileges.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_LuidAndAttributes),
        ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p,
    ]
    advapi.AdjustTokenPrivileges.restype = ctypes.c_int
    luid = _Luid()
    if not advapi.LookupPrivilegeValueW(None, "SeImpersonatePrivilege", ctypes.byref(luid)):
        raise OSError(ctypes.get_last_error(), "LookupPrivilegeValueW")
    privileges = _LuidAndAttributes(luid, 0x00000002)  # SE_PRIVILEGE_ENABLED
    if not advapi.AdjustTokenPrivileges(token, False, ctypes.byref(privileges), 0, None, None):
        raise OSError(ctypes.get_last_error(), "AdjustTokenPrivileges")
    if ctypes.get_last_error() == 1300:  # ERROR_NOT_ALL_ASSIGNED
        raise OSError(1300, "SeImpersonatePrivilege 未授予当前进程")


def _enable_privileges(names: tuple[str, ...]) -> None:
    """尽力启用当前进程令牌中的指定特权（未授予时跳过）。"""
    kernel = _winapi()
    advapi = _advapi()
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    kernel.OpenProcessToken.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    advapi.LookupPrivilegeValueW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.POINTER(_Luid)]
    advapi.LookupPrivilegeValueW.restype = ctypes.c_int
    advapi.AdjustTokenPrivileges.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(_LuidAndAttributes),
        ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p,
    ]
    advapi.AdjustTokenPrivileges.restype = ctypes.c_int
    token = ctypes.c_void_p()
    # TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY
    if not kernel.OpenProcessToken(kernel.GetCurrentProcess(), 0x28, ctypes.byref(token)):
        return
    try:
        for name in names:
            luid = _Luid()
            if not advapi.LookupPrivilegeValueW(None, name, ctypes.byref(luid)):
                continue
            privileges = _LuidAndAttributes(luid, 0x00000002)  # SE_PRIVILEGE_ENABLED
            advapi.AdjustTokenPrivileges(token, False, ctypes.byref(privileges), 0, None, None)
    finally:
        kernel.CloseHandle(token)


def _restricted_token() -> ctypes.c_void_p:
    kernel = _winapi()
    advapi = _advapi()
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
    kernel.OpenProcessToken.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    advapi.CreateRestrictedToken.argtypes = _restricted_token_signatures()["CreateRestrictedToken"]
    advapi.CreateRestrictedToken.restype = ctypes.c_int
    advapi.DuplicateTokenEx.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
        ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi.DuplicateTokenEx.restype = ctypes.c_int
    _enable_privileges(("SeAssignPrimaryTokenPrivilege", "SeIncreaseQuotaPrivilege"))
    source = ctypes.c_void_p()
    restricted = ctypes.c_void_p()
    primary = ctypes.c_void_p()
    try:
        if not kernel.OpenProcessToken(kernel.GetCurrentProcess(), _TOKEN_ALL_ACCESS, ctypes.byref(source)):
            raise OSError(ctypes.get_last_error(), "OpenProcessToken")
        if not advapi.CreateRestrictedToken(
            source, _DISABLE_MAX_PRIVILEGE, 0, None, 0, None, 0, None,
            ctypes.byref(restricted),
        ):
            raise OSError(ctypes.get_last_error(), "CreateRestrictedToken")
        # CreateProcessAsUserW 需要主令牌；将受限令牌复制为主令牌。
        if not advapi.DuplicateTokenEx(
            restricted, _TOKEN_ALL_ACCESS, None,
            _SECURITY_IMPERSONATION_LEVEL, _TOKEN_PRIMARY, ctypes.byref(primary),
        ):
            raise OSError(ctypes.get_last_error(), "DuplicateTokenEx")
        return primary
    finally:
        if restricted:
            kernel.CloseHandle(restricted)
        if source:
            kernel.CloseHandle(source)


def _set_low_integrity(root: Path) -> None:
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = _winapi()
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    advapi.GetLengthSid.argtypes = [ctypes.c_void_p]
    advapi.GetLengthSid.restype = ctypes.c_uint32
    sid = _low_integrity_sid()
    try:
        acl_size = 64 + int(advapi.GetLengthSid(sid))
        acl = ctypes.create_string_buffer(acl_size)
        advapi.InitializeAcl.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32]
        advapi.InitializeAcl.restype = ctypes.c_int
        advapi.AddMandatoryAce.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ]
        advapi.AddMandatoryAce.restype = ctypes.c_int
        if not advapi.InitializeAcl(acl, acl_size, _ACL_REVISION):
            raise OSError(ctypes.get_last_error(), "InitializeAcl")
        if not advapi.AddMandatoryAce(
            acl, _ACL_REVISION,
            _OBJECT_INHERIT_ACE | _CONTAINER_INHERIT_ACE,
            _SYSTEM_MANDATORY_LABEL_NO_WRITE_UP, sid,
        ):
            raise OSError(ctypes.get_last_error(), "AddMandatoryAce")
        advapi.SetNamedSecurityInfoW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ]
        advapi.SetNamedSecurityInfoW.restype = ctypes.c_uint32
        # SE_FILE_OBJECT + LABEL_SECURITY_INFORMATION；子进程仅可写低完整性目录。
        result = advapi.SetNamedSecurityInfoW(str(root), 1, 0x00000010, None, None, None, acl)
        if result:
            raise OSError(result, "SetNamedSecurityInfoW")
    finally:
        kernel.LocalFree(sid)


def probe_sandbox() -> SandboxProbe:
    """探测 Job Object、Restricted Token 与低完整性标签的真实 Win32 能力。"""
    if sys.platform != "win32":
        return SandboxProbe(False, False, False, False, False, {"reason": "需要 Windows"})
    details: dict[str, str] = {}
    job_ok = False
    restricted_ok = False
    low_ok = False
    job = token = None
    try:
        kernel = _winapi()
        _argtypes(kernel, _job_signatures())
        job = kernel.CreateJobObjectW(None, None)
        if job:
            info = _ExtendedLimitInformation()
            info.BasicLimitInformation.LimitFlags = (
                _JOB_ACTIVE_PROCESS | _JOB_MEMORY | _JOB_KILL_ON_CLOSE | _JOB_DIE_ON_EXCEPTION
            )
            info.BasicLimitInformation.ActiveProcessLimit = 1
            info.ProcessMemoryLimit = 512 * 1024 * 1024
            info.JobMemoryLimit = 512 * 1024 * 1024
            job_ok = bool(kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)))
            if not job_ok:
                details["job_error"] = str(ctypes.get_last_error())
        else:
            details["job_error"] = str(ctypes.get_last_error())
    except (AttributeError, OSError) as exc:
        details["job_error"] = str(exc)
    try:
        token = _restricted_token()
        restricted_ok = bool(token)
    except (AttributeError, OSError) as exc:
        details["token_error"] = str(exc)
    try:
        sid = _low_integrity_sid()
        low_ok = bool(sid)
        kernel = _winapi()
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree(sid)
    except (AttributeError, OSError) as exc:
        details["low_integrity_error"] = str(exc)
    available = job_ok and restricted_ok and low_ok
    kernel = _winapi()
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    if token:
        kernel.CloseHandle(token)
    if job:
        kernel.CloseHandle(job)
    return SandboxProbe(available, True, job_ok, restricted_ok, low_ok, details)


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_uint32), ("lpReserved", ctypes.c_wchar_p),
        ("lpDesktop", ctypes.c_wchar_p), ("lpTitle", ctypes.c_wchar_p),
        ("dwX", ctypes.c_uint32), ("dwY", ctypes.c_uint32),
        ("dwXSize", ctypes.c_uint32), ("dwYSize", ctypes.c_uint32),
        ("dwXCountChars", ctypes.c_uint32), ("dwYCountChars", ctypes.c_uint32),
        ("dwFillAttribute", ctypes.c_uint32), ("dwFlags", ctypes.c_uint32),
        ("wShowWindow", ctypes.c_uint16), ("cbReserved2", ctypes.c_uint16),
        ("lpReserved2", ctypes.c_void_p), ("hStdInput", ctypes.c_void_p),
        ("hStdOutput", ctypes.c_void_p), ("hStdError", ctypes.c_void_p),
    ]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("hProcess", ctypes.c_void_p), ("hThread", ctypes.c_void_p),
        ("dwProcessId", ctypes.c_uint32), ("dwThreadId", ctypes.c_uint32),
    ]


def _snapshot(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = "symlink:" + os.readlink(path)
        elif path.is_file():
            result[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        elif path.is_dir():
            result[relative] = "directory"
    return result


def _append_audit(path: Path, record: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


class WindowsEscapeSandbox:
    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        total_timeout_seconds: float = 120.0,
        probe: Callable[[], SandboxProbe] = probe_sandbox,
        memory_bytes: int = 512 * 1024 * 1024,
        protected_roots: tuple[Path, ...] = (),
    ):
        if timeout_seconds <= 0 or total_timeout_seconds <= 0 or memory_bytes < 64 * 1024 * 1024:
            raise ValueError("超时与内存参数无效")
        self.timeout_seconds = float(timeout_seconds)
        self.total_timeout_seconds = float(total_timeout_seconds)
        self.memory_bytes = int(memory_bytes)
        self.probe = probe
        self.protected_roots = tuple(Path(item).resolve() for item in protected_roots)
        self.sandbox_available = False
        self._deadline: float | None = None

    @property
    def remaining(self) -> float:
        if self._deadline is None:
            return self.total_timeout_seconds
        return max(0.0, self._deadline - time.monotonic())

    def _require(self) -> SandboxProbe:
        try:
            result = self.probe()
        except Exception as exc:
            raise FormatterError("SANDBOX_UNAVAILABLE", "Windows 沙箱探针失败", details={"cause": str(exc)}) from exc
        self.sandbox_available = bool(getattr(result, "sandbox_available", False))
        if not self.sandbox_available:
            raise FormatterError("SANDBOX_UNAVAILABLE", "Windows 沙箱不可用，拒绝降级执行", details={"probe": repr(result)})
        return result

    def _external_snapshot(self) -> dict[str, str]:
        snapshot: dict[str, str] = {}
        for base in self.protected_roots:
            if base.is_file():
                snapshot[str(base)] = hashlib.sha256(base.read_bytes()).hexdigest()
            elif base.is_dir():
                for index, path in enumerate(sorted(base.rglob("*"))):
                    if index >= 10000:
                        raise FormatterError("SANDBOX_UNAVAILABLE", "越界复核目录超过 10000 项，拒绝执行")
                    if path.is_file() and not path.is_symlink():
                        snapshot[str(path)] = hashlib.sha256(path.read_bytes()).hexdigest()
        return snapshot

    @staticmethod
    def cleanup_output(output: Path) -> None:
        """取走产物后清理本次隔离目录。"""
        shutil.rmtree(output.parent.parent, ignore_errors=True)

    def execute(
        self,
        partial_docx: Path | str,
        spec: Mapping[str, object] | bytes | str,
        script_source: str,
        *,
        sandbox_dir: Path | str | None = None,
        timeout_seconds: float | None = None,
    ) -> Path:
        self._require()
        if self.remaining <= 0:
            raise FormatterError("ESCAPE_TIMEOUT", "L3 任务总时限已耗尽")
        if timeout_seconds is None:
            timeout_seconds = self.timeout_seconds
        timeout_seconds = min(float(timeout_seconds), self.remaining)
        base = Path(sandbox_dir or tempfile.gettempdir()).expanduser().resolve()
        base.mkdir(parents=True, exist_ok=True)
        workspace = Path(tempfile.mkdtemp(prefix="w3-3-escape-", dir=base))
        root = workspace / "sandbox"
        root.mkdir()
        external_before = self._external_snapshot()
        job = token = process = thread = None
        kernel = None
        try:
            _set_low_integrity(root)
            mount = root / "partial.docx"
            spec_path = root / "spec.json"
            shutil.copyfile(partial_docx, mount)
            if isinstance(spec, bytes):
                spec_bytes = spec
            elif isinstance(spec, str):
                spec_bytes = spec.encode("utf-8")
            else:
                spec_bytes = json.dumps(spec, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
            spec_path.write_bytes(spec_bytes)
            (root / "request.py").write_text(script_source, encoding="utf-8", newline="\n")
            (root / "_runner.py").write_text(_RUNNER_SOURCE, encoding="utf-8", newline="\n")
            before = _snapshot(root)
            spec_hash = hashlib.sha256(spec_bytes).hexdigest()
            stderr = workspace / "stderr.log"
            stdout = workspace / "stdout.log"
            kernel = _winapi()
            _argtypes(kernel, _job_signatures())
            job = kernel.CreateJobObjectW(None, None)
            if not job:
                raise FormatterError("SANDBOX_UNAVAILABLE", "无法创建 Job Object", details={"error": ctypes.get_last_error()})
            info = _ExtendedLimitInformation()
            info.BasicLimitInformation.LimitFlags = (
                _JOB_ACTIVE_PROCESS | _JOB_MEMORY | _JOB_KILL_ON_CLOSE | _JOB_DIE_ON_EXCEPTION
            )
            info.BasicLimitInformation.ActiveProcessLimit = 1
            info.ProcessMemoryLimit = self.memory_bytes
            info.JobMemoryLimit = self.memory_bytes
            if not kernel.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
                raise FormatterError("SANDBOX_UNAVAILABLE", "无法限制 Job Object", details={"error": ctypes.get_last_error()})
            token = _restricted_token()
            system_drive = os.environ.get("SystemDrive", "C:") + os.sep
            system_root = os.environ.get("SystemRoot") or str(Path(system_drive) / "Windows")
            comspec = os.environ.get("ComSpec") or str(Path(system_root) / "System32" / "cmd.exe")
            environment = {
                "SystemRoot": system_root,
                "ComSpec": comspec,
                "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
                "TEMP": str(root), "TMP": str(root), "HOME": str(root), "USERPROFILE": str(root),
            }
            site_paths = [p for p in sys.path if p and (Path(p) / "lxml").is_dir()]
            if site_paths:
                environment["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(site_paths))
            block = ("\0".join(f"{key}={value}" for key, value in sorted(environment.items())) + "\0\0").encode("utf-16-le")
            env_buffer = ctypes.create_string_buffer(block)
            startup = _StartupInfo()
            startup.cb = ctypes.sizeof(startup)
            pi = _ProcessInformation()
            advapi = _advapi()
            advapi.CreateProcessAsUserW.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p,
                ctypes.POINTER(_StartupInfo), ctypes.POINTER(_ProcessInformation),
            ]
            advapi.CreateProcessAsUserW.restype = ctypes.c_int
            kernel.ResumeThread.argtypes = [ctypes.c_void_p]
            kernel.ResumeThread.restype = ctypes.c_uint32
            kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            kernel.WaitForSingleObject.restype = ctypes.c_uint32
            kernel.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            interpreter = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
            command = f'"{interpreter}" -B -X utf8 -s -P "{root / "_runner.py"}"'
            command_buffer = ctypes.create_unicode_buffer(command)
            cwd_buffer = ctypes.create_unicode_buffer(str(root))
            stdin_fd = os.open(os.devnull, os.O_RDONLY)
            stderr_fd = os.open(stderr, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            stdout_fd = os.open(stdout, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                stdin_handle = msvcrt.get_osfhandle(stdin_fd)
                stderr_handle = msvcrt.get_osfhandle(stderr_fd)
                stdout_handle = msvcrt.get_osfhandle(stdout_fd)
                for handle in (stdin_handle, stderr_handle, stdout_handle):
                    os.set_handle_inheritable(handle, True)
                startup.dwFlags = _STARTF_USESTDHANDLES
                startup.hStdInput = stdin_handle
                startup.hStdOutput = stdout_handle
                startup.hStdError = stderr_handle
                ok = advapi.CreateProcessAsUserW(
                    token, None, ctypes.cast(command_buffer, ctypes.c_void_p),
                    None, None, True,
                    _CREATE_SUSPENDED | _CREATE_NO_WINDOW | _CREATE_UNICODE_ENVIRONMENT,
                    ctypes.cast(env_buffer, ctypes.c_void_p),
                    ctypes.cast(cwd_buffer, ctypes.c_void_p),
                    ctypes.byref(startup), ctypes.byref(pi),
                )
                if not ok:
                    error = ctypes.get_last_error()
                    raise FormatterError("SANDBOX_UNAVAILABLE", "Restricted Token 子进程创建失败", details={"error": error})
                process, thread = pi.hProcess, pi.hThread
                if not kernel.AssignProcessToJobObject(job, process):
                    error = ctypes.get_last_error()
                    kernel.TerminateProcess(process, 1)
                    raise FormatterError("SANDBOX_UNAVAILABLE", "子进程无法加入 Job Object", details={"error": error})
                if kernel.ResumeThread(thread) == 0xFFFFFFFF:
                    raise FormatterError("ESCAPE_EXECUTION_FAILED", "沙箱子进程无法恢复")
                started = time.monotonic()
                while True:
                    status = kernel.WaitForSingleObject(process, 20)
                    if status == 0:
                        break
                    if time.monotonic() - started >= timeout_seconds:
                        kernel.TerminateJobObject(job, 124)
                        kernel.WaitForSingleObject(process, 5000)
                        raise FormatterError("ESCAPE_TIMEOUT", "L3 脚本执行超时", details={"timeout_seconds": timeout_seconds})
                    if self.remaining <= 0:
                        kernel.TerminateJobObject(job, 124)
                        kernel.WaitForSingleObject(process, 5000)
                        raise FormatterError("ESCAPE_TIMEOUT", "L3 任务总时限耗尽", details={"total_timeout_seconds": self.total_timeout_seconds})
                exit_code = ctypes.c_uint32()
                if not kernel.GetExitCodeProcess(process, ctypes.byref(exit_code)):
                    raise FormatterError("ESCAPE_EXECUTION_FAILED", "无法读取沙箱子进程退出码")
            finally:
                os.close(stdin_fd)
                os.close(stderr_fd)
                os.close(stdout_fd)
            stderr_text = stderr.read_text(encoding="utf-8", errors="replace")
            stdout_text = stdout.read_text(encoding="utf-8", errors="replace")
            after = _snapshot(root)
            external_after = self._external_snapshot()
            if stderr_text.find("WP_ESCAPE_VIOLATION:") >= 0 or external_before != external_after:
                raise FormatterError("ESCAPE_OUT_OF_BOUNDS", "脚本尝试越界写入，结果已丢弃", details={"stderr": stderr_text[-2000:]})
            changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
            if changed - {"partial.docx"}:
                raise FormatterError("ESCAPE_OUT_OF_BOUNDS", "子进程修改了挂载目录以外的文件", details={"changed": sorted(changed)})
            if hashlib.sha256(spec_path.read_bytes()).hexdigest() != spec_hash:
                raise FormatterError("ESCAPE_OUT_OF_BOUNDS", "只读 spec.json 被修改")
            if exit_code.value != 0:
                raise FormatterError("ESCAPE_EXECUTION_FAILED", "沙箱脚本执行失败", details={"exit_code": exit_code.value, "stderr": stderr_text[-2000:], "stdout": stdout_text[-1000:]})
            if not mount.is_file():
                raise FormatterError("ESCAPE_EXECUTION_FAILED", "脚本未产出 partial.docx")
            return mount
        finally:
            if kernel is not None:
                if process:
                    kernel.CloseHandle(process)
                if thread:
                    kernel.CloseHandle(thread)
                if token:
                    kernel.CloseHandle(token)
                if job:
                    kernel.CloseHandle(job)
            # 成功时父级会取走输出；失败/超时路径始终清理整个临时目录。
            if sys.exc_info()[0] is not None:
                shutil.rmtree(workspace, ignore_errors=True)
