"""L3 受限 Python 脚本的静态 AST 白名单校验。"""
from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

MAX_SCRIPT_LINES = 200

ALLOWED_MODULES = frozenset(
    {
        "lxml",
        "zipfile",
        "json",
        "re",
        "math",
        "collections",
        "itertools",
        "pathlib",
        "dataclasses",
        "typing",
    }
)

FORBIDDEN_MODULES = frozenset(
    {
        "win32com",
        "pythoncom",
        "ctypes",
        "subprocess",
        "socket",
        "http",
        "urllib",
        "os",
        "sys",
        "shutil",
        "importlib",
        "builtins",
        "nt",
        "posix",
        "_winapi",
        "winreg",
        "marshal",
        "pickle",
        "multiprocessing",
        "threading",
        "asyncio",
        "tempfile",
        "glob",
        "pkgutil",
        "runpy",
        "webbrowser",
        "ftplib",
        "smtplib",
        "ssl",
        "requests",
        "httpx",
    }
)

FORBIDDEN_CALL_NAMES = frozenset({"eval", "exec", "compile", "__import__"})
FORBIDDEN_IDENTIFIERS = frozenset(
    FORBIDDEN_CALL_NAMES
    | FORBIDDEN_MODULES
    | {"__builtins__", "globals", "locals", "vars", "getattr", "setattr", "delattr", "breakpoint", "input"}
)
FORBIDDEN_ATTRIBUTE_NAMES = frozenset(
    FORBIDDEN_MODULES | FORBIDDEN_CALL_NAMES | {"system", "popen", "startfile"}
)
PATH_CALL_NAMES = frozenset(
    {
        "open",
        "Path",
        "PurePath",
        "PurePosixPath",
        "PureWindowsPath",
        "PosixPath",
        "WindowsPath",
        "ZipFile",
    }
)
PATH_ATTRIBUTE_CALLS = frozenset({"ZipFile", "parse", "open"})
_TEXT_PATH_RE = re.compile(r"^[A-Za-z]:")


@dataclass
class AstGuardResult:
    """AST 校验结果；violations 为空表示通过。"""

    script_sha256: str
    violations: list[str] = field(default_factory=list)
    line_count: int = 0
    normalized_source: str = ""

    @property
    def valid(self) -> bool:
        return not self.violations

    @property
    def ok(self) -> bool:
        return self.valid

    def __iter__(self):
        # 兼容立即解包为 (script_sha256, violations) 的调用方式。
        yield self.script_sha256
        yield self.violations


def normalize_script_source(source: str) -> str:
    """规范化脚本全文：去 BOM、统一 LF 换行。"""
    if not isinstance(source, str):
        raise TypeError("script source 必须为字符串")
    text = source[1:] if source.startswith("\ufeff") else source
    return text.replace("\r\n", "\n").replace("\r", "\n")


def compute_script_sha256(source: str) -> str:
    """返回规范化脚本全文的小写 SHA-256。"""
    return hashlib.sha256(normalize_script_source(source).encode("utf-8")).hexdigest()


def _dotted_name(node: ast.AST) -> str | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return ".".join(reversed(parts))
    return None


def _resolve_string(node: ast.AST | None, constants: dict[str, str]) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _resolve_string(node.left, constants)
        right = _resolve_string(node.right, constants)
        if left is not None and right is not None:
            return left + right
    return None


def _collect_string_constants(tree: ast.AST) -> dict[str, str]:
    """收集简单字符串常量赋值，用于识别拆分/拼接后的越界路径。"""
    constants: dict[str, str] = {}
    conflicted: set[str] = set()
    assignments = [
        node for node in ast.walk(tree) if isinstance(node, (ast.Assign, ast.AnnAssign))
    ]
    assignments.sort(key=lambda item: getattr(item, "lineno", 0))
    for node in assignments:
        if isinstance(node, ast.Assign):
            if len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
                continue
            name = node.targets[0].id
            value_node = node.value
        else:
            if not isinstance(node.target, ast.Name) or node.value is None:
                continue
            name = node.target.id
            value_node = node.value
        resolved = _resolve_string(value_node, constants)
        if resolved is None:
            conflicted.add(name)
            constants.pop(name, None)
        elif name in conflicted:
            continue
        elif name in constants and constants[name] != resolved:
            conflicted.add(name)
            constants.pop(name, None)
        else:
            constants[name] = resolved
    return constants


def _unsafe_path_reason(value: str) -> str | None:
    text = value.strip()
    if not text:
        return None
    normalized = text.replace("\\", "/")
    if normalized.startswith("/") or _TEXT_PATH_RE.match(normalized):
        return "absolute path"
    if normalized.startswith("~"):
        return "home directory path"
    try:
        parts = PurePosixPath(normalized).parts
    except ValueError:
        return "invalid path"
    if ".." in parts:
        return "parent traversal"
    return None


class _GuardVisitor(ast.NodeVisitor):
    def __init__(self, constants: dict[str, str]):
        self.constants = constants
        self.violations: list[str] = []

    def _add(self, node: ast.AST, code: str, message: str) -> None:
        line = getattr(node, "lineno", "?")
        self.violations.append(f"{code}: {message} (line {line})")

    def _check_path_call(self, node: ast.Call, call_name: str) -> None:
        target_node: ast.AST | None = None
        if call_name == "open":
            if node.args:
                target_node = node.args[0]
            else:
                for keyword in node.keywords:
                    if keyword.arg == "file":
                        target_node = keyword.value
                        break
        elif node.args:
            target_node = node.args[0]
        if target_node is None:
            return
        resolved = _resolve_string(target_node, self.constants)
        if resolved is None:
            # 动态路径由运行时审计钩子与 Windows 沙箱兜底拒绝。
            return
        reason = _unsafe_path_reason(resolved)
        if reason:
            self._add(node, "OPEN_OUTSIDE_MOUNT", f"{call_name} {resolved!r}: {reason}")
            return
        mounted_name = PurePosixPath(resolved.replace("\\", "/")).name.lower()
        if mounted_name not in {"partial.docx", "spec.json"} or "/" in resolved.replace("\\", "/") or "\\" in resolved:
            self._add(node, "OPEN_OUTSIDE_MOUNT", f"{call_name} {resolved!r}: 仅允许 partial.docx / spec.json")
            return
        mode_node: ast.AST | None = None
        if call_name == "open":
            if len(node.args) >= 2:
                mode_node = node.args[1]
            else:
                for keyword in node.keywords:
                    if keyword.arg == "mode":
                        mode_node = keyword.value
                        break
        elif mounted_name == "partial.docx" and len(node.args) >= 2:
            mode_node = node.args[1]
        mode = _resolve_string(mode_node, self.constants) if mode_node is not None else ("w" if call_name == "ZipFile" else "r")
        writing = mode is None or any(ch in mode for ch in "wax+")
        if mounted_name == "spec.json" and writing:
            self._add(node, "READONLY_MOUNT", "spec.json 为只读挂载，禁止写模式")
        elif mounted_name == "partial.docx" and not writing:
            self._add(node, "READONLY_MOUNT", "partial.docx 仅允许写模式")

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            top = alias.name.split(".")[0]
            if top in FORBIDDEN_MODULES:
                self._add(node, "FORBIDDEN_IMPORT", f"禁止导入 {alias.name}")
            elif top not in ALLOWED_MODULES:
                self._add(node, "MODULE_NOT_ALLOWED", f"模块不在白名单: {alias.name}")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            self._add(node, "FORBIDDEN_IMPORT", "禁止相对导入")
            return
        module = node.module or ""
        top = module.split(".")[0]
        if top in FORBIDDEN_MODULES:
            self._add(node, "FORBIDDEN_IMPORT", f"禁止导入 {module}")
        elif top not in ALLOWED_MODULES:
            self._add(node, "MODULE_NOT_ALLOWED", f"模块不在白名单: {module}")
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        name = node.id
        if name in FORBIDDEN_CALL_NAMES:
            self._add(node, "FORBIDDEN_CALL", f"禁止调用 {name}")
        elif name in FORBIDDEN_MODULES:
            self._add(node, "FORBIDDEN_IMPORT", f"禁止引用模块 {name}")
        elif name in {"__builtins__", "globals", "locals", "vars", "getattr", "setattr", "delattr", "breakpoint", "input"}:
            self._add(node, "FORBIDDEN_NAME", f"禁止引用 {name}")
        elif name == "open":
            self._add(node, "FORBIDDEN_NAME", "open 只能作为直接调用表达式使用")
        if name.startswith("__") and name.endswith("__") and name not in {"__future__"}:
            self._add(node, "FORBIDDEN_DUNDER_NAME", f"禁止引用 dunder 名称 {name}")
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        attr = node.attr
        dotted = _dotted_name(node) or attr
        if attr.startswith("__") and attr.endswith("__"):
            self._add(node, "FORBIDDEN_DUNDER_ATTRIBUTE", f"禁止访问 {dotted}")
        elif attr in FORBIDDEN_ATTRIBUTE_NAMES:
            self._add(node, "FORBIDDEN_CALL", f"禁止调用或访问 {dotted}")
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Name):
            name = func.id
            if name in FORBIDDEN_CALL_NAMES:
                self._add(node, "FORBIDDEN_CALL", f"禁止调用 {name}")
            elif name in FORBIDDEN_IDENTIFIERS:
                self._add(node, "FORBIDDEN_NAME", f"禁止调用 {name}")
            if name == "open" or name in PATH_CALL_NAMES and name != "open":
                self._check_path_call(node, name)
        elif isinstance(func, ast.Attribute):
            attr = func.attr
            dotted = _dotted_name(func) or attr
            if attr in {"system", "popen"} or attr in FORBIDDEN_ATTRIBUTE_NAMES:
                self._add(node, "FORBIDDEN_CALL", f"禁止调用 {dotted}")
            elif attr in PATH_ATTRIBUTE_CALLS and attr != "open":
                self._check_path_call(node, attr)
            self.visit(func.value)
        else:
            self.visit(func)
        for arg in node.args:
            self.visit(arg)
        for keyword in node.keywords:
            self.visit(keyword.value)


def validate_escape_script(source: str) -> AstGuardResult:
    """静态校验 L3 脚本并返回规范化哈希与违规列表。"""
    normalized = normalize_script_source(source)
    script_sha256 = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
    line_count = len(normalized.splitlines())
    violations: list[str] = []
    if line_count > MAX_SCRIPT_LINES:
        violations.append(
            f"MAX_LINES_EXCEEDED: 脚本 {line_count} 行，超过上限 {MAX_SCRIPT_LINES} 行 (line {MAX_SCRIPT_LINES + 1})"
        )
    if "\x00" in normalized:
        violations.append("NUL_BYTE: 脚本包含 NUL 字符 (line 0)")
    try:
        tree = ast.parse(normalized)
    except SyntaxError as exc:
        violations.append(f"SYNTAX_ERROR: {exc.msg} (line {exc.lineno})")
        return AstGuardResult(
            script_sha256=script_sha256,
            violations=violations,
            line_count=line_count,
            normalized_source=normalized,
        )
    constants = _collect_string_constants(tree)
    visitor = _GuardVisitor(constants)
    visitor.visit(tree)
    # 去重并保持首次出现顺序。
    seen: set[str] = set()
    for message in visitor.violations:
        if message not in seen:
            seen.add(message)
            violations.append(message)
    return AstGuardResult(
        script_sha256=script_sha256,
        violations=violations,
        line_count=line_count,
        normalized_source=normalized,
    )
