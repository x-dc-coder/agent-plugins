#!/usr/bin/env python3
"""Export the selective public plugin tree (spec 0001, R47-R54).

The exporter never pushes, tags, or creates a release. ``--commit`` only
verifies that the selected git commit exists and the working tree is clean.

Usage:
    uv run python scripts/export-public.py --check
    uv run python scripts/export-public.py --dry-run
    uv run python scripts/export-public.py --output .dist/public
    uv run python scripts/export-public.py --output .dist/public --commit <REF>
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Any

import yaml

PUBLIC_PLUGIN = "diagram-drawing"
HELPERS = ("diagram-er", "diagram-module", "diagram-sequence", "diagram-usecase")
RETIRED_SKILLS = {
    "thesis-writing", "thesis-ref-check", "md-to-thesis-latex", "paper-metrics",
    "paper-reader", "design-ui", "design-diagram", "design-dataviz", "programming",
    "debugging", "git-master", "remove-ai-slops", "test-guardian", "codegraph-explore",
    "orca-orchestration", "unified-search", "kimi-webbridge", "vision-workflow",
    "drawio-xml", "unified-gateway", "agent-balances", "db-skill", "word-extractor",
    "wsl-windows-bridge", "proxy-ops", "cloudreve-storage", "dc-skill-creator",
}
RETIRED_DIAGRAM_HELPERS = {"diagram-ers", "diagram-draft"}
REQUIRED_FILES = (
    "plugin.json", ".claude-plugin/plugin.json", "hooks.json", "hooks/hooks.json",
    "skills/diagram/SKILL.md", "README.md", "CHANGELOG.md", "LICENSE",
    "THIRD_PARTY_NOTICES.md", "pyproject.toml",
)
REQUIRED_DIRS = ("hooks", "lib", "tests") + tuple(
    f"skills/diagram/scripts/{helper}" for helper in HELPERS
)
TEXT_SUFFIXES = {
    ".md", ".markdown", ".py", ".pyi", ".mjs", ".cjs", ".js", ".ts", ".tsx",
    ".json", ".jsonc", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".sh", ".ps1",
    ".txt", ".sql", ".html", ".css", ".xml", ".mmd", ".lock",
}
TEXT_NAMES = {"LICENSE", "NOTICE", "THIRD_PARTY_NOTICES"}
SKIP_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".venv"}
FORBIDDEN_DIRS = {
    ".git", "venv", "node_modules", "archive", "skills-output",
    ".ssh", ".aws", ".gnupg", ".claude", ".config", ".kube", ".npm", ".cache",
}
FORBIDDEN_FILES = {".npmrc", ".pypirc", ".netrc", ".gitconfig", "credentials.json"}
FORBIDDEN_SUFFIXES = {
    ".gguf", ".ggml", ".safetensors", ".pt", ".pth", ".ckpt", ".onnx",
    ".bin", ".h5", ".hdf5", ".weights", ".db", ".sqlite", ".sqlite3",
}
MANIFEST_NAME = "EXPORT_MANIFEST.json"
GENERATOR = "scripts/export-public.py"


class ExportError(RuntimeError):
    """A fail-closed export violation or unsafe output operation."""


@dataclass(frozen=True)
class ExportPlan:
    files: dict[str, bytes]
    manifest: bytes
    tree_sha256: str


class _Violations:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def add(self, rule: str, path: str, message: str) -> None:
        self.messages.append(f"{rule}: {path}: {message}")


API_KEY_PATTERNS = (
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bASIA[0-9A-Z]{16}\b"),
    re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
)
# Requiring a newline and a base64 body distinguishes key material from the
# detector regex source shipped in hooks/core/policy.mjs.
PRIVATE_KEY_PATTERN = re.compile(
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----[ \t]*\r?\n"
    r"(?:[A-Za-z0-9+/=]{40,}[ \t]*\r?\n){2,}"
)
BEARER_PATTERN = re.compile(r"(?i)\bBearer[ \t]+[A-Za-z0-9._~+/-]{20,}={0,2}\b")
COOKIE_PATTERN = re.compile(
    r"(?i)\b(?:set-cookie|cookie)[ \t]*[:=][ \t]*(?:\"[^\"\r\n]+\"|'[^'\r\n]+'|[^\s\r\n;,]+)"
)
ASSIGNMENT_PATTERN = re.compile(
    r"(?i)\b(?:api[_-]?key|secret|password|passwd|token|access[_-]?key|"
    r"auth[_-]?token|client[_-]?secret)\b[ \t]*[:=][ \t]*"
    r"(?:\"([^\"\r\n]+)\"|'([^'\r\n]+)'|([^\s\"'#,;]+))"
)
DRIVE_PATH_PATTERN = re.compile(r"(?i)(?<![A-Za-z0-9])[a-z]:[\\/]")
PERSONAL_PATH_PATTERNS = {
    "/home/": "个人 /home 路径",
    "/Users/": "个人用户路径",
    "/root/": "个人 root 路径",
    "~/projects/": "个人项目路径",
    "//wsl.localhost/": "WSL UNC 路径",
}
PRIVATE_IP_PATTERN = re.compile(
    r"(?<![\d.])(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"127\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
    r"169\.254\.\d{1,3}\.\d{1,3}|0\.0\.0\.0|\[?::1\]?|"
    r"\bf[cd][0-9a-f]{2}:[0-9a-f:]{4,}\b)(?![\d.])",
    re.IGNORECASE,
)
INTERNAL_SUFFIX_PATTERN = re.compile(
    r"(?i)(?:https?://|ssh://|git@)[^\s/\"'@]*(?:\.(?:internal|local|corp|lan|home|intranet)|"
    r"\.localhost)(?=[:/\s\"']|$)"
)
SINGLE_LABEL_HOST_PATTERN = re.compile(
    r"(?i)(?:https?://|ssh://)([A-Za-z0-9_-]+)(?=[:/\s\"']|$)"
)
PUBLIC_GIT_HOSTS = {"github.com", "gitlab.com", "bitbucket.org"}
MCP_REFERENCE_PATTERN = re.compile(r"\bmcp__[A-Za-z0-9_-]+")
MCP_CONFIG_PATTERN = re.compile(r"(?i)\b(?:mcpServers|mcp_servers)\b")
REPO_ESCAPE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_-])\.\.[/\\](?:(?:\.\.[/\\])+|"
    r"(?:scripts|tests|docs|plugins|archive|skills-output|agent-map\.yaml|registry\.yaml)(?=[/\s\"'`)]|$))"
)
ROOT_GOVERNANCE_PATTERN = re.compile(
    r"(?i)(?:^|[\s\"'`(])(?:\./)?(?:agent-map\.yaml|registry\.yaml|AGENTS\.md|"
    r"archive/)(?=[/\s\"'`)]|$)"
)
ENTROPY_CANDIDATE_PATTERN = re.compile(r"[A-Za-z0-9+/_-]{32,}={0,2}")
HEX_ONLY_PATTERN = re.compile(r"[0-9a-fA-F]+\Z")


def _is_reparse_point(path: Path) -> bool:
    """Detect symlinks and Windows junctions/reparse points without following them."""
    if path.is_symlink():
        return True
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    attributes = getattr(mode, "st_file_attributes", 0)
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _assert_plain_path(path: Path) -> None:
    if _is_reparse_point(path):
        raise ExportError(f"R50: {path}: 禁止符号链接、junction 或 reparse point")


def _load_agent_map(root: Path) -> dict[str, Any]:
    path = root / "agent-map.yaml"
    _assert_plain_path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ExportError(f"R47: 无法读取 {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        raise ExportError("R47: agent-map.yaml 必须包含 plugins 映射")
    return data


def _private_plugins(agent_map: dict[str, Any]) -> set[str]:
    """Derive all non-public plugin IDs dynamically from agent-map.yaml."""
    return {
        name for name, config in agent_map["plugins"].items()
        if not (isinstance(config, dict) and config.get("visibility") == "public")
    }


def _public_plugins(agent_map: dict[str, Any]) -> set[str]:
    return {
        name for name, config in agent_map["plugins"].items()
        if isinstance(config, dict) and config.get("visibility") == "public"
    }


def _validate_public_set(agent_map: dict[str, Any]) -> None:
    plugins = agent_map["plugins"]
    public = _public_plugins(agent_map)
    if not public:
        raise ExportError("R47: 至少需要一个 visibility: public 插件用于公开聚合市场导出")
    for name in sorted(public):
        cfg = plugins[name]
        lifecycle = cfg.get("lifecycle", "active")
        if lifecycle in {"incubating", "retiring"}:
            raise ExportError(f"R01/R47: {name} 的 lifecycle={lifecycle} 不允许设为 public")


def _private_dependency_names(agent_map: dict[str, Any]) -> set[str]:
    public_plugins = _public_plugins(agent_map)
    names = set(RETIRED_SKILLS) | set(RETIRED_DIAGRAM_HELPERS) | _private_plugins(agent_map)
    for plugin_name, config in agent_map["plugins"].items():
        if plugin_name in public_plugins or not isinstance(config, dict):
            continue
        names.add(plugin_name)
        names.update(str(skill) for skill in config.get("skills") or [])
    names.update(str(skill) for skill in agent_map.get("retired") or [])
    names.update(str(helper) for helper in agent_map.get("retired_diagram_helpers") or [])
    return {name for name in names if name}


def _validate_relative_path(path: str, violations: _Violations, private_plugins: set[str]) -> None:
    parts = Path(path).parts
    if Path(path).is_absolute() or ".." in parts:
        violations.add("R47", path, "非法或越界导出路径")
        return
    for part in parts:
        if part in private_plugins or part in RETIRED_SKILLS or part in RETIRED_DIAGRAM_HELPERS:
            violations.add("R47", path, f"包含禁止的插件、退役技能或辅助目录 {part}")
        if part in FORBIDDEN_DIRS or part in FORBIDDEN_FILES or part.startswith(".env"):
            violations.add("R50", path, f"包含禁止的目录、个人配置或环境文件 {part}")
        if Path(part).suffix.lower() in FORBIDDEN_SUFFIXES:
            violations.add("R50", path, "包含模型权重或个人本地数据库")


def _collect_plugin_files(
    plugin_name: str,
    plugin_root: Path,
    plugin_config: dict[str, Any],
    private_plugins: set[str],
) -> dict[str, Path]:
    violations = _Violations()
    _assert_plain_path(plugin_root)
    if not plugin_root.is_dir():
        raise ExportError(f"R49: 公开插件目录不存在: {plugin_root}")
    files: dict[str, Path] = {}
    declared_skills = {str(s) for s in plugin_config.get("skills") or []}

    def visit(directory: Path) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError as exc:
            raise ExportError(f"R49: 无法遍历 {directory}: {exc}") from exc
        for entry in entries:
            path = Path(entry.path)
            relative = path.relative_to(plugin_root).as_posix()
            _validate_relative_path(relative, violations, private_plugins)
            _assert_plain_path(path)
            if entry.is_symlink():
                violations.add("R50", relative, "禁止符号链接")
                continue
            if entry.is_dir(follow_symlinks=False):
                if entry.name in SKIP_DIRS:
                    continue
                if entry.name in FORBIDDEN_DIRS:
                    violations.add("R50", relative, "禁止目录")
                else:
                    visit(path)
            elif entry.is_file(follow_symlinks=False):
                files[relative] = path

    visit(plugin_root)
    for relative in files:
        parts = Path(relative).parts
        if parts and parts[0] == "skills":
            if len(parts) < 2 or (parts[1] != "_shared" and parts[1] not in declared_skills):
                violations.add("R47", relative, f"公开插件 {plugin_name} 包含未声明的技能目录")
        if plugin_name == PUBLIC_PLUGIN and len(parts) >= 4 and parts[:3] == ("skills", "diagram", "scripts"):
            if parts[3] not in HELPERS:
                violations.add("R47", relative, f"公开插件只能包含四个图表辅助目录: {parts[3]}")
    if violations.messages:
        raise ExportError("\n".join(violations.messages))

    if plugin_name == PUBLIC_PLUGIN:
        for relative in REQUIRED_FILES:
            if relative not in files:
                raise ExportError(f"R49: 公开插件缺少必需文件 {relative}")
        for relative in REQUIRED_DIRS:
            if not (plugin_root / relative).is_dir():
                raise ExportError(f"R49: 公开插件缺少必需目录 {relative}")
    else:
        base_required = ("plugin.json", ".claude-plugin/plugin.json", "README.md", "LICENSE")
        for relative in base_required:
            if relative not in files:
                raise ExportError(f"R49: 公开插件 {plugin_name} 缺少必需文件 {relative}")
        for skill in sorted(declared_skills):
            skill_md = f"skills/{skill}/SKILL.md"
            if skill_md not in files:
                raise ExportError(f"R49: 公开插件 {plugin_name} 缺少技能文件 {skill_md}")
    return files


def _is_text_file(path: str, data: bytes) -> bool:
    name = Path(path).name
    return (
        Path(path).suffix.lower() in TEXT_SUFFIXES
        or name in TEXT_NAMES
        or name.startswith(("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES"))
    ) and b"\x00" not in data


def _is_placeholder_secret(value: str) -> bool:
    normalized = value.strip().lower()
    return (
        normalized.startswith(("${", "<", "{{"))
        or normalized in {"...", "changeme", "change_me", "placeholder", "redacted", "dummy", "example"}
        or normalized.startswith(("your_", "your-", "example_", "test_", "dummy_"))
    )


def _has_high_entropy(text: str) -> bool:
    for match in ENTROPY_CANDIDATE_PATTERN.finditer(text):
        candidate = match.group(0)
        if len(candidate) < 32 or HEX_ONLY_PATTERN.fullmatch(candidate):
            continue
        if not any(char.isdigit() for char in candidate):
            continue
        if not any(char.islower() for char in candidate) or not any(char.isupper() for char in candidate):
            continue
        counts = Counter(candidate)
        entropy = -sum((count / len(candidate)) * math.log2(count / len(candidate)) for count in counts.values())
        if entropy >= 4.5:
            return True
    return False


def _private_remote(message: str) -> str | None:
    for match in re.finditer(r"\bgit@([^:\s]+):", message):
        if match.group(1).lower() not in PUBLIC_GIT_HOSTS:
            return "私有 Git 远端"
    for match in re.finditer(r"(?:https?|ssh)://([^\s/\"']+)/[^\s\"']*\.git(?=[\s\"'#)]|$)", message):
        if match.group(1).lower() not in PUBLIC_GIT_HOSTS:
            return "私有 Git 远端"
    return None


def _scan_text(relative: str, text: str, violations: _Violations, private_names: set[str]) -> None:
    for pattern in API_KEY_PATTERNS:
        if pattern.search(text):
            violations.add("R50", relative, "检测到 API key")
            break
    if PRIVATE_KEY_PATTERN.search(text):
        violations.add("R50", relative, "检测到私钥")
    if BEARER_PATTERN.search(text):
        violations.add("R50", relative, "检测到 Bearer token")
    if COOKIE_PATTERN.search(text):
        violations.add("R50", relative, "检测到 Cookie")
    for match in ASSIGNMENT_PATTERN.finditer(text):
        value = next(group for group in match.groups() if group is not None)
        if not _is_placeholder_secret(value):
            violations.add("R50", relative, "检测到密码或令牌赋值")
            break
    if _has_high_entropy(text):
        violations.add("R50", relative, "检测到高熵秘密字符串")
    if DRIVE_PATH_PATTERN.search(text):
        violations.add("R50", relative, "检测到固定盘符路径")
    for needle, label in PERSONAL_PATH_PATTERNS.items():
        if needle.lower() in text.lower():
            violations.add("R50", relative, label)
    if PRIVATE_IP_PATTERN.search(text):
        violations.add("R50", relative, "检测到私有 IP 或回环地址")
    if INTERNAL_SUFFIX_PATTERN.search(text) or SINGLE_LABEL_HOST_PATTERN.search(text):
        violations.add("R50", relative, "检测到内部域名")
    remote_problem = _private_remote(text)
    if remote_problem:
        violations.add("R50", relative, remote_problem)

    # R51 applies to both text content and exported filenames.
    searchable = f"{relative}\n{text}"
    for name in sorted(private_names):
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", searchable):
            violations.add("R51", relative, f"引用私有技能、插件或退役目录 {name}")
    if MCP_REFERENCE_PATTERN.search(searchable) or MCP_CONFIG_PATTERN.search(searchable):
        violations.add("R51", relative, "引用 MCP；公开插件未声明任何公开 MCP 依赖")
    if REPO_ESCAPE_PATTERN.search(searchable) or ROOT_GOVERNANCE_PATTERN.search(searchable):
        violations.add("R51", relative, "引用私有仓库根路径或越出插件根目录")


def _canonical_json_bytes(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def build_export(root: Path) -> ExportPlan:
    """Validate the source and build the complete deterministic export in memory."""
    root = Path(root)
    _assert_plain_path(root)
    agent_map = _load_agent_map(root)
    _validate_public_set(agent_map)
    public_plugins = sorted(_public_plugins(agent_map))
    private_plugins = _private_plugins(agent_map)

    files: dict[str, bytes] = {}
    marketplace_entries: list[dict[str, Any]] = []
    owner_name = "x-dc"

    for plugin_name in public_plugins:
        plugin_root = root / "plugins" / plugin_name
        plugin_config = agent_map["plugins"][plugin_name]
        source_files = _collect_plugin_files(plugin_name, plugin_root, plugin_config, private_plugins)
        for relative, path in sorted(source_files.items()):
            files[f"plugins/{plugin_name}/{relative}"] = path.read_bytes()
        if isinstance(plugin_config.get("author"), dict) and plugin_config["author"].get("name"):
            owner_name = plugin_config["author"]["name"]
        marketplace_entries.append({
            "name": plugin_name,
            "source": f"./plugins/{plugin_name}",
            "description": plugin_config.get("description", ""),
            "version": plugin_config.get("version", ""),
            "category": plugin_config.get("category", ""),
            "strict": True,
        })

    files[".claude-plugin/marketplace.json"] = _canonical_json_bytes({
        "name": "agent-plugins",
        "owner": {"name": owner_name},
        "plugins": marketplace_entries,
    })
    files[".agents/plugins.json"] = _canonical_json_bytes({"entries": [{"path": "./plugins"}]})

    violations = _Violations()
    private_names = _private_dependency_names(agent_map)
    for relative, data in sorted(files.items()):
        _validate_relative_path(relative, violations, private_plugins)
        if _is_text_file(relative, data):
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                violations.add("R50", relative, "文本文件不是有效 UTF-8")
                continue
            _scan_text(relative, text, violations, private_names)
    if violations.messages:
        raise ExportError("\n".join(violations.messages))

    entries = [
        {"path": relative, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        for relative, data in sorted(files.items())
    ]
    manifest = _canonical_json_bytes({
        "schema_version": 1,
        "generator": GENERATOR,
        "files": entries,
    })
    tree_hash = hashlib.sha256()
    for entry in entries:
        tree_hash.update(f"{entry['path']}\0{entry['sha256']}\n".encode("utf-8"))
    return ExportPlan(files=files, manifest=manifest, tree_sha256=tree_hash.hexdigest())


def _validate_output_location(root: Path, output: Path) -> None:
    root = root.resolve()
    output = output.resolve()
    plugin_roots = root / "plugins"
    if output == root or output in root.parents:
        raise ExportError(f"R52: 输出目录不能是仓库根或其祖先: {output}")
    if output == plugin_roots or output in plugin_roots.parents or plugin_roots in output.parents:
        raise ExportError(f"R52: 输出目录不能覆盖或位于 plugins 内: {output}")
    _assert_plain_path(output)


def _check_replaceable_output(output: Path) -> None:
    if not output.exists():
        return
    if not output.is_dir() or output.is_symlink():
        raise ExportError(f"R52: 输出路径已存在且不是普通目录: {output}")
    entries = list(output.iterdir())
    if not entries:
        return
    manifest_path = output / MANIFEST_NAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ExportError(f"R52: 拒绝覆盖缺少有效清单的现有目录: {output}") from exc
    if manifest.get("generator") != GENERATOR or manifest.get("schema_version") != 1:
        raise ExportError(f"R52: 拒绝覆盖非本导出器生成的目录: {output}")
    if any(_is_reparse_point(path) for path in output.rglob("*")):
        raise ExportError(f"R52: 现有输出包含符号链接或 junction: {output}")


def write_export(plan: ExportPlan, root: Path, output: Path) -> None:
    """Stage the validated tree, then replace an empty or exporter-owned output."""
    _validate_output_location(root, output)
    _check_replaceable_output(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".export-public-", dir=output.parent))
    try:
        for relative, data in sorted(plan.files.items()):
            destination = staging / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        (staging / MANIFEST_NAME).write_bytes(plan.manifest)
        _check_replaceable_output(output)
        if output.exists():
            shutil.rmtree(output)
        staging.replace(output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def _git(root: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
        )
    except OSError as exc:
        raise ExportError(f"R54: 无法执行 git: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise ExportError(f"R54: git {' '.join(args)} 失败: {detail}")
    return result.stdout.strip()


def verify_commit(root: Path, commit: str) -> str:
    """Verify an existing commit and a clean tree; perform no git write actions."""
    if not commit or commit.startswith("-"):
        raise ExportError("R54: --commit 必须指定有效 Git 引用")
    _git(root, "cat-file", "-e", f"{commit}^{{commit}}")
    resolved = _git(root, "rev-parse", "--verify", f"{commit}^{{commit}}")
    status = _git(root, "status", "--porcelain", "--untracked-files=all")
    if status:
        raise ExportError("R54: Git 工作树不干净；请先提交或暂存区外清理所有变更")
    return resolved


def _print_dry_run(plan: ExportPlan) -> None:
    for entry in json.loads(plan.manifest)["files"]:
        print(f"{entry['sha256']}  {entry['path']}")
    print(f"{plan.tree_sha256}  TREE-SHA256 ({len(plan.files)} files)")


def main(argv: list[str] | None = None, *, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description="选择性地导出公开插件树（R47-R54）")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--check", action="store_true", help="完整验证，不写入输出目录")
    actions.add_argument("--dry-run", action="store_true", help="打印确定性文件清单与 SHA-256")
    parser.add_argument("--output", type=Path, metavar="DIR", help="写入干净公开树与清单")
    parser.add_argument("--commit", metavar="REF", help="验证指定提交存在且工作树干净")
    args = parser.parse_args(argv)
    if not (args.check or args.dry_run or args.output):
        parser.error("必须指定 --check、--dry-run 或 --output")
    source_root = Path(root) if root is not None else Path(__file__).resolve().parent.parent
    try:
        if args.commit:
            verify_commit(source_root, args.commit)
        plan = build_export(source_root)
        if args.check:
            print(f"OK: {len(plan.files)} files; tree-sha256 {plan.tree_sha256}")
        elif args.dry_run:
            _print_dry_run(plan)
        else:
            write_export(plan, source_root, args.output)
            print(f"Exported {len(plan.files)} files to {args.output}; tree-sha256 {plan.tree_sha256}")
        return 0
    except (ExportError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
