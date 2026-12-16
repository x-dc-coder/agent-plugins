"""Standalone Pandoc discovery, Markdown preflight and DOCX compilation."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from formatter.errors import FormatterError
from formatter.io.fs import sha256_file

_VERSION_RE = re.compile(r"^pandoc\s+(\d+\.\d+(?:\.\d+)?)", re.IGNORECASE | re.MULTILINE)
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
_LINK_DEF_RE = re.compile(r'^\s{0,3}\[([^\]]+)\]:\s*(\S+)', re.MULTILINE)
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S", re.MULTILINE)


@dataclass(frozen=True)
class PandocInfo:
    path: str
    version: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "version": self.version}


def _windows_candidates() -> list[Path]:
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
    system_drive = os.environ.get("SystemDrive", "C:") + os.sep
    program_files = Path(os.environ.get("ProgramFiles", str(Path(system_drive) / "Program Files")))
    candidates = [local / "Pandoc/pandoc.exe"]
    for root in (local / "Microsoft/WinGet/Links", local / "Microsoft/WinGet/Packages",
                 local / "scoop/apps/pandoc/current", Path.home() / "scoop/apps/pandoc/current",
                 Path(os.environ.get("USERPROFILE", Path.home())) / "miniconda3",
                 Path(os.environ.get("USERPROFILE", Path.home())) / "anaconda3",
                 Path(os.environ.get("CONDA_PREFIX", ""))):
        if str(root) in {"", "."}:
            continue
        candidates.extend((root / "pandoc.exe", root / "Library/bin/pandoc.exe",
                           root / "Scripts/pandoc.exe"))
    candidates.append(program_files / "Pandoc/pandoc.exe")
    candidates.extend(sorted((local / "Pandoc").glob("pandoc-*/pandoc.exe")))
    for root in (Path(os.environ.get("CONDA_PREFIX", "")) / "pkgs",):
        if str(root) not in {"", "."}:
            candidates.extend(sorted(root.glob("pandoc-*/Library/bin/pandoc.exe")))
    return candidates


def find_pandoc() -> PandocInfo:
    """Resolve Pandoc and read its version without invoking a shell."""
    candidates: list[Path] = []
    override = os.environ.get("WP_FORMATTER_PANDOC_PATH")
    if override:
        candidates.append(Path(override).expanduser())
    which = shutil.which("pandoc")
    if which:
        candidates.append(Path(which))
    candidates.extend(_windows_candidates())
    # WSL installations are usable when this executable itself runs under WSL.
    if os.name != "nt":
        candidates.extend((Path("/usr/bin/pandoc"), Path("/usr/local/bin/pandoc"),
                           Path("/opt/conda/bin/pandoc")))
    seen: set[str] = set()
    for candidate in candidates:
        key = os.path.normcase(str(candidate))
        if key in seen:
            continue
        seen.add(key)
        if not candidate.is_file():
            continue
        try:
            completed = subprocess.run(
                [str(candidate), "--version"], check=False, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise FormatterError("PANDOC_FAILED", "Pandoc 版本探测失败", details={"path": str(candidate), "cause": str(exc)}) from exc
        match = _VERSION_RE.search(completed.stdout or "")
        if completed.returncode == 0 and match:
            return PandocInfo(path=str(candidate.resolve()), version=match.group(1))
        raise FormatterError("PANDOC_FAILED", "Pandoc 版本输出无效", details={"path": str(candidate), "stdout": completed.stdout})
    raise FormatterError("PANDOC_NOT_FOUND", "未找到 Pandoc；请安装或设置 WP_FORMATTER_PANDOC_PATH")


def _resource_target(raw: str) -> str:
    value = raw.strip()
    if value.startswith("<") and ">" in value:
        value = value[1:value.index(">")]
    # Optional Markdown title follows the destination.
    value = re.split(r"\s+[\"']", value, maxsplit=1)[0].strip()
    parsed = urlparse(value)
    if parsed.scheme and parsed.scheme.lower() != "file":
        raise FormatterError("INVALID_INPUT", "MD 图片必须为本地文件", details={"image": value})
    if parsed.scheme.lower() == "file" and parsed.netloc not in {"", "localhost"}:
        raise FormatterError("INVALID_INPUT", "不支持远程 UNC 图片", details={"image": value})
    return unquote(parsed.path if parsed.scheme else value).replace("/", os.sep)


def validate_markdown(md_path: str | Path, resource_path: str | Path | None = None) -> dict[str, Any]:
    """Validate UTF-8, basic Markdown structure and every local image reference."""
    path = Path(md_path).expanduser().resolve()
    if not path.is_file():
        raise FormatterError("INVALID_INPUT", "Markdown 输入不存在", details={"path": str(path)})
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise FormatterError("INVALID_INPUT", "Markdown 必须为无 BOM 兼容的 UTF-8 文本", details={"path": str(path), "cause": str(exc)}) from exc
    if not text.strip():
        raise FormatterError("INVALID_INPUT", "Markdown 内容为空", details={"path": str(path)})
    if not _HEADING_RE.search(text):
        raise FormatterError("INVALID_INPUT", "Markdown 至少需要一个 ATX 标题", details={"path": str(path)})
    open_fence: str | None = None
    for line in text.splitlines():
        match = _FENCE_RE.match(line)
        if match:
            marker = match.group(1)
            if open_fence is None:
                open_fence = marker
            elif marker[0] == open_fence[0] and len(marker) >= len(open_fence) and not line[match.end():].strip():
                open_fence = None
    if open_fence is not None:
        raise FormatterError("INVALID_INPUT", "Markdown 代码围栏未闭合", details={"path": str(path)})

    definitions = {name.casefold(): target for name, target in _LINK_DEF_RE.findall(text)}
    inline = [(match.group(1), match.start()) for match in _IMAGE_RE.finditer(text)]
    reference_images = [
        (match.group(1), match.start())
        for match in re.finditer(r"!\[([^\]]*)\]\[([^\]]*)\]", text)
    ]
    images: list[str] = []
    for destination, _ in inline:
        images.append(destination)
    for label, reference in reference_images:
        key = (reference or label).strip().casefold()
        if key not in definitions:
            raise FormatterError("INVALID_INPUT", "Markdown 图片引用定义缺失", details={"image": label})
        images.append(definitions[key])
    roots = [path.parent]
    if resource_path is not None:
        extra = Path(resource_path).expanduser().resolve()
        if extra.is_file():
            roots.append(extra.parent)
        else:
            roots.append(extra)
    resolved: list[str] = []
    for image in images:
        relative = _resource_target(image)
        target = Path(relative)
        candidates = [target] if target.is_absolute() else [root / target for root in roots]
        found = next((candidate.resolve() for candidate in candidates if candidate.is_file()), None)
        if found is None:
            raise FormatterError("INVALID_INPUT", "Markdown 引用图片不存在", details={"image": image, "markdown": str(path)})
        resolved.append(str(found))
    return {"markdown": str(path), "markdown_sha256": sha256_file(path), "images": resolved}


def run_pandoc_md_to_docx(
    md_path: str | Path,
    reference_docx: str | Path,
    output_docx: str | Path,
    resource_path: str | Path | None = None,
) -> dict[str, Any]:
    """Compile Markdown without an implicit TOC or syntax highlighting."""
    inspection = validate_markdown(md_path, resource_path)
    reference = Path(reference_docx).expanduser().resolve()
    if not reference.is_file():
        raise FormatterError("INVALID_INPUT", "reference.docx 不存在", details={"path": str(reference)})
    output = Path(output_docx).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    pandoc = find_pandoc()
    command = [
        pandoc.path, str(Path(md_path).resolve()), f"--reference-doc={reference}",
        "--from=markdown", "--to=docx", "--no-highlight", "--output", str(output),
    ]
    if resource_path is not None:
        command.append(f"--resource-path={Path(resource_path).expanduser().resolve()}")
    else:
        command.append(f"--resource-path={Path(md_path).resolve().parent}")
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            command, check=False, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise FormatterError("PANDOC_FAILED", "Pandoc 编译超时", details={"timeout_s": 120}) from exc
    except OSError as exc:
        raise FormatterError("PANDOC_FAILED", "Pandoc 执行失败", details={"cause": str(exc)}) from exc
    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 3)
    if completed.returncode != 0:
        raise FormatterError("PANDOC_FAILED", "Pandoc MD→DOCX 编译失败", details={
            "returncode": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr,
        })
    if not output.is_file() or output.stat().st_size == 0:
        raise FormatterError("PANDOC_FAILED", "Pandoc 未生成有效 DOCX", details={"output": str(output)})
    return {
        **inspection, "output": str(output), "output_sha256": sha256_file(output),
        "reference_sha256": sha256_file(reference), "pandoc": pandoc.to_dict(),
        "elapsed_ms": elapsed_ms, "toc": False, "highlight": False,
    }


__all__ = ["PandocInfo", "find_pandoc", "run_pandoc_md_to_docx", "validate_markdown"]
