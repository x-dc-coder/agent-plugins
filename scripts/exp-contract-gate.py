#!/usr/bin/env python3
"""exp-contract-gate — 暂存区明文密钥、预注册冻结哈希与权威快照门禁。

运行方式（由 githooks/pre-commit 第 6 步调用）：
  uv run python scripts/exp-contract-gate.py --staged

检查内容：
1. 暂存区文本文件扫描：使用与 hooks/core/policy.mjs、mcp-apply.py 一致的
   SECRET_PATTERNS / ASSIGNMENT_SECRET_PATTERN 拦截明文密钥、私钥、Bearer Token
   与敏感赋值；命中时退出 1，只报告路径、行号与模式类别，绝不回显秘密值。
2. 预注册同步：若暂存区包含 prereg.json 或 prereg.frozen.json，按规范化规则
   （键排序、紧凑分隔符、UTF-8 无 BOM、无缩进）重算 prereg_sha256，并与冻结
   记录比对；缺失或漂移时退出 1。
3. 权威索引：仅当 CANONICAL.json 与其引用的快照文件同时处于暂存区时校验
   snapshot_sha256；部分暂存时打印 `skip: partial canonical staging` 并放行。
4. 不相关文件缺席时明确打印 skip 说明并退出 0。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Iterable

ROOT = Path(__file__).resolve().parent.parent

# 与 plugins/diagram-drawing/hooks/core/policy.mjs、scripts/mcp-apply.py 保持同源模式。
SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"), "private-key"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "aws-access-key"),
    (re.compile(r"\bASIA[0-9A-Z]{16}\b"), "aws-access-key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "github-token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "github-pat"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "api-key"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"), "slack-token"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/-]{20,}\b"), "bearer-token"),
)
ASSIGNMENT_SECRET_PATTERN = re.compile(
    r"(?i)\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key|"
    r"auth[_-]?token|client[_-]?secret)\b[\"']?\s*[:=]\s*"
    r"(?:\"([^\"]{8,})\"|'([^']{8,})'|([A-Za-z0-9_.:/+=-]{12,}))"
)
# 复用 mcp-apply.py 的敏感键语义，覆盖带引号的 JSON/YAML 键与下划线复合键名。
SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?key|access[_-]?key|secret|token|password|passwd|credential|auth[_-]?token)(?:$|[_-])"
)
SENSITIVE_ASSIGNMENT_PATTERN = re.compile(
    r"(?i)(?P<key>[A-Za-z_][A-Za-z0-9_-]*)[\"']?\s*[:=]\s*"
    r"(?:\"(?P<dq>[^\"]{8,})\"|'(?P<sq>[^']{8,})'|(?P<bare>[A-Za-z0-9_.:/+=-]{12,}))"
)
SAFE_ENV_REFERENCE_PATTERN = re.compile(r"^(Bearer\s+)?\$\{[A-Za-z0-9_]+\}$")
CODE_EXTENSIONS = {".py", ".js", ".mjs", ".cjs", ".ts", ".ps1", ".sh"}
CANONICALIZATION_NAME = "json-sort-keys-compact-utf8"
HASH_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class GateError(RuntimeError):
    """Git 或门禁运行环境错误。"""


def _git(root: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def _git_or_error(root: Path, args: list[str], purpose: str) -> bytes:
    proc = _git(root, args)
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateError(f"{purpose}失败: {detail or 'git exit ' + str(proc.returncode)}")
    return proc.stdout


def list_staged_paths(root: Path) -> list[str]:
    """返回暂存区新增/修改/复制/重命名的路径（POSIX 相对路径）。"""
    args = ["diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z"]
    proc = _git(root, args)
    if proc.returncode != 0 and _git(root, ["rev-parse", "--verify", "HEAD"]).returncode != 0:
        # 尚未产生首个提交时，暂存区相对空树比较。
        proc = _git(root, [*args, "4b825dc642cb6eb9a060e54bf8d69288fbee4904"])
    if proc.returncode != 0:
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise GateError(f"读取暂存区文件列表失败: {detail or 'git exit ' + str(proc.returncode)}")
    return [
        item
        for item in proc.stdout.decode("utf-8", errors="replace").split("\0")
        if item
    ]


def read_index_blob(root: Path, relative_path: str) -> bytes | None:
    """读取 Git index（暂存区）中指定路径的内容；不存在时返回 None。"""
    proc = _git(root, ["show", f":{relative_path}"])
    if proc.returncode != 0:
        return None
    return proc.stdout


def decode_text(data: bytes) -> str | None:
    """将字节流按 UTF-8 解码为文本；二进制或不可解码内容返回 None。"""
    if not data or b"\x00" in data:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def find_secret_findings(relative_path: str, text: str) -> list[tuple[str, int, str]]:
    """返回 (路径, 行号, 模式类别) 列表；绝不包含秘密值。"""
    posix_path = relative_path.replace("\\", "/")
    suffix = PurePosixPath(posix_path).suffix.lower()
    is_code = suffix in CODE_EXTENSIONS
    is_test_code = is_code and (
        "/tests/" in f"/{posix_path}" or PurePosixPath(posix_path).name.startswith("test_")
    )
    findings: list[tuple[str, int, str]] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        seen_categories: set[str] = set()
        for pattern, category in SECRET_PATTERNS:
            if pattern.search(line) and category not in seen_categories:
                findings.append((relative_path, line_number, category))
                seen_categories.add(category)
        if is_test_code:
            continue
        for match in ASSIGNMENT_SECRET_PATTERN.finditer(line):
            quoted = match.group(1) or match.group(2) or ""
            bare = match.group(3) or ""
            value = quoted if is_code else (quoted or bare)
            if value and not SAFE_ENV_REFERENCE_PATTERN.match(value.strip()):
                if "secret-assignment" not in seen_categories:
                    findings.append((relative_path, line_number, "secret-assignment"))
                    seen_categories.add("secret-assignment")
        for match in SENSITIVE_ASSIGNMENT_PATTERN.finditer(line):
            key = match.group("key") or ""
            if not SENSITIVE_KEY_PATTERN.search(key):
                continue
            quoted = match.group("dq") or match.group("sq") or ""
            bare = match.group("bare") or ""
            value = quoted if is_code else (quoted or bare)
            if value and not SAFE_ENV_REFERENCE_PATTERN.match(value.strip()):
                if "secret-assignment" not in seen_categories:
                    findings.append((relative_path, line_number, "secret-assignment"))
                    seen_categories.add("secret-assignment")
    return findings


def canonical_json_sha256(data: bytes) -> str:
    """按设计规范化序列化 JSON 后计算 SHA-256（键排序、紧凑、UTF-8 无 BOM）。"""
    parsed = json.loads(data.decode("utf-8-sig"))
    canonical = json.dumps(
        parsed,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _parse_json_object(root: Path, relative_path: str, label: str) -> tuple[dict | None, str | None]:
    data = read_index_blob(root, relative_path)
    if data is None:
        return None, f"{label}: 暂存区/索引中缺少文件 {relative_path}"
    try:
        parsed = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, f"{label}: {relative_path} 不是合法 JSON（{exc.__class__.__name__}）"
    if not isinstance(parsed, dict):
        return None, f"{label}: {relative_path} 顶层必须为 JSON 对象"
    return parsed, None


def check_prereg(root: Path, staged_paths: Iterable[str]) -> tuple[list[str], bool]:
    """校验暂存区 prereg.json / prereg.frozen.json 的哈希同步与结构。"""
    relevant = [
        path for path in staged_paths
        if PurePosixPath(path).name in {"prereg.json", "prereg.frozen.json"}
    ]
    if not relevant:
        return [], False

    errors: list[str] = []
    directories = sorted({str(PurePosixPath(path).parent) for path in relevant})
    for directory in directories:
        prefix = "" if directory in ("", ".") else f"{directory}/"
        prereg_path = f"{prefix}prereg.json"
        frozen_path = f"{prefix}prereg.frozen.json"

        prereg_bytes = read_index_blob(root, prereg_path)
        frozen_obj, frozen_error = _parse_json_object(root, frozen_path, "prereg-gate")
        if frozen_error:
            errors.append(frozen_error)
        if prereg_bytes is None:
            errors.append(f"prereg-gate: 暂存区/索引中缺少预注册文件 {prereg_path}")
            continue
        try:
            computed = canonical_json_sha256(prereg_bytes)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"prereg-gate: {prereg_path} 不是合法 JSON（{exc.__class__.__name__}）")
            continue
        if frozen_error or frozen_obj is None:
            continue

        frozen_hash = frozen_obj.get("prereg_sha256")
        if not isinstance(frozen_hash, str) or not HASH_RE.match(frozen_hash):
            errors.append(f"prereg-gate: {frozen_path} 缺少合法的 prereg_sha256")
            continue
        canonicalization = frozen_obj.get("canonicalization")
        if canonicalization is not None and canonicalization != CANONICALIZATION_NAME:
            errors.append(
                f"prereg-gate: {frozen_path} 的 canonicalization 非法: {canonicalization!r}"
            )
            continue
        if frozen_hash.lower() != computed:
            errors.append(
                f"prereg-gate: {frozen_path} 的 prereg_sha256 与 {prereg_path} 规范化哈希不一致"
            )
    return errors, True


def _is_canonical_pointer(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return len(parts) >= 2 and parts[-1] == "CANONICAL.json" and "canonical" in parts[:-1]


def _is_canonical_snapshot(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return (
        len(parts) >= 3
        and "canonical" in parts
        and "snapshots" in parts
        and parts[-1].endswith(".json")
    )


def _resolve_snapshot_path(pointer_path: str, snapshot_path: str) -> str | None:
    if not isinstance(snapshot_path, str) or not snapshot_path.strip():
        return None
    if PurePosixPath(snapshot_path).is_absolute() or re.match(r"^[A-Za-z]:", snapshot_path):
        return None
    base = str(PurePosixPath(pointer_path).parent)
    resolved = posixpath.normpath(posixpath.join(base, snapshot_path)) if base != "." else posixpath.normpath(snapshot_path)
    if resolved.startswith("../") or resolved == ".." or resolved.startswith("/"):
        return None
    return resolved


def check_canonical(root: Path, staged_paths: Iterable[str]) -> tuple[list[str], str | None]:
    """校验暂存区 CANONICAL.json 与其引用快照哈希；部分暂存时放行。"""
    staged = list(staged_paths)
    canonical_staged = [
        path for path in staged
        if _is_canonical_pointer(path) or _is_canonical_snapshot(path)
    ]
    if not canonical_staged:
        return [], "skip: no canonical changes"

    pointers = [path for path in canonical_staged if _is_canonical_pointer(path)]
    if not pointers:
        return [], "skip: partial canonical staging"

    staged_set = set(staged)
    errors: list[str] = []
    checked_any = False
    partial = False
    for pointer_path in pointers:
        pointer_obj, pointer_error = _parse_json_object(root, pointer_path, "canonical-gate")
        if pointer_error or pointer_obj is None:
            errors.append(pointer_error or f"canonical-gate: {pointer_path} 无法解析")
            continue
        snapshot_sha256 = pointer_obj.get("snapshot_sha256")
        if not isinstance(snapshot_sha256, str) or not HASH_RE.match(snapshot_sha256):
            errors.append(f"canonical-gate: {pointer_path} 缺少合法的 snapshot_sha256")
            continue
        resolved = _resolve_snapshot_path(pointer_path, str(pointer_obj.get("snapshot_path", "")))
        if resolved is None:
            errors.append(f"canonical-gate: {pointer_path} 的 snapshot_path 非法")
            continue
        if resolved not in staged_set:
            partial = True
            continue
        snapshot_bytes = read_index_blob(root, resolved)
        if snapshot_bytes is None:
            errors.append(f"canonical-gate: 暂存区/索引中缺少快照 {resolved}")
            continue
        actual = hashlib.sha256(snapshot_bytes).hexdigest()
        if actual != snapshot_sha256.lower():
            errors.append(
                f"canonical-gate: {resolved} 哈希与 {pointer_path} 的 snapshot_sha256 不一致"
            )
            continue
        checked_any = True

    if partial:
        return errors, "skip: partial canonical staging"
    if errors:
        return errors, None
    if checked_any:
        return [], "ok: canonical snapshot hash verified"
    return errors, None


def run_gate(root: Path) -> int:
    """执行全部暂存区检查，返回进程退出码（0 通过 / 1 违规 / 2 环境错误）。"""
    try:
        staged_paths = list_staged_paths(root)
    except GateError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    text_files: dict[str, str] = {}
    binary_skipped = 0
    for relative_path in staged_paths:
        data = read_index_blob(root, relative_path)
        if data is None:
            continue
        text = decode_text(data)
        if text is None:
            binary_skipped += 1
            continue
        text_files[relative_path] = text

    errors: list[str] = []
    secret_findings: list[tuple[str, int, str]] = []
    for relative_path, text in sorted(text_files.items()):
        secret_findings.extend(find_secret_findings(relative_path, text))

    if secret_findings:
        for relative_path, line_number, category in secret_findings:
            print(f"error: secret-scan {relative_path}:{line_number} [{category}]")
        errors.append("secret-scan")
    elif text_files:
        print(f"ok: secret scan passed ({len(text_files)} staged text files)")
    else:
        detail = f", {binary_skipped} binary skipped" if binary_skipped else ""
        print(f"skip: no staged text files{detail}")

    prereg_errors, prereg_checked = check_prereg(root, staged_paths)
    if prereg_errors:
        for message in prereg_errors:
            print(f"error: {message}")
        errors.extend(prereg_errors)
    elif prereg_checked:
        print("ok: prereg/frozen hash sync verified")
    else:
        print("skip: no prereg changes")

    canonical_errors, canonical_message = check_canonical(root, staged_paths)
    if canonical_errors:
        for message in canonical_errors:
            print(f"error: {message}")
        errors.extend(canonical_errors)
    if canonical_message:
        print(canonical_message)

    return 1 if errors else 0


def _discover_root() -> Path | None:
    proc = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=Path.cwd(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode != 0:
        return None
    text = proc.stdout.decode("utf-8", errors="replace").strip()
    return Path(text) if text else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="exp-contract 暂存区门禁：明文密钥扫描、prereg/frozen 同步与 canonical 快照校验"
    )
    parser.add_argument("--staged", action="store_true", help="扫描 Git 暂存区（index）")
    parser.add_argument("--root", type=Path, default=None, help="仓库根目录（默认由 git 推断）")
    args = parser.parse_args(argv)

    if not args.staged:
        parser.error("仅支持 --staged 模式")

    root = (args.root or _discover_root() or ROOT).resolve()
    return run_gate(root)


if __name__ == "__main__":
    sys.exit(main())
