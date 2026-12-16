"""L3 逃生舱：显式审批、静态校验、Windows 沙箱与后置复验。"""
from formatter.escape.ast_guard import AstGuardResult, validate_escape_script
from formatter.escape.request import EscapeRequest, L3Config, approve_request, assert_request_approved
from formatter.escape.sandbox import SandboxProbe, WindowsEscapeSandbox, probe_sandbox

__all__ = [
    "AstGuardResult",
    "EscapeRequest",
    "L3Config",
    "SandboxProbe",
    "WindowsEscapeSandbox",
    "approve_request",
    "assert_request_approved",
    "probe_sandbox",
    "validate_escape_script",
]
