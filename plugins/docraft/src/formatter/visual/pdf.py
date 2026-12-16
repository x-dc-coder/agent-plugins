"""共享 PDF 解析、Word 只读导出与按需证据渲染。"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pymupdf

from formatter.io.fs import atomic_write_bytes, canonical_json, sha256_file

RENDER_DPI = 150
MAX_RENDER_PAGES = 5


@dataclass
class ParsedPage:
    page_no: int
    width: float
    height: float
    text_dict: dict[str, Any]
    drawings: list[dict[str, Any]]
    images: list[dict[str, Any]]
    image_rects: dict[int, list[tuple[float, float, float, float]]]
    lines: list[dict[str, Any]] = field(default_factory=list)
    spans: list[dict[str, Any]] = field(default_factory=list)

    @property
    def rect(self) -> tuple[float, float, float, float]:
        return (0.0, 0.0, self.width, self.height)

    @property
    def block_count(self) -> int:
        return len(self.text_dict.get("blocks", [])) + len(self.drawings) + len(self.images)


@dataclass
class ParsedPdf:
    pages: list[ParsedPage]
    parse_call_count: int
    parse_ms: float

    @property
    def block_count(self) -> int:
        return sum(page.block_count for page in self.pages)


def _rect(values: Any) -> tuple[float, float, float, float]:
    if hasattr(values, "x0"):
        return (float(values.x0), float(values.y0), float(values.x1), float(values.y1))
    return tuple(float(value) for value in values)  # type: ignore[return-value]


def _json_safe(value: Any) -> Any:
    """将 PyMuPDF 文本字典中的二进制图像字段转为可稳定序列化的占位串。"""
    if isinstance(value, bytes):
        return f"sha256:{hashlib.sha256(value).hexdigest()}:{len(value)}"
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def parse_pdf(pdf_path: str | Path, *, deadline: float | None = None) -> ParsedPdf:
    """每页严格各调用一次文本、绘图与完整图像解析。"""
    started = time.perf_counter()
    pages: list[ParsedPage] = []
    call_count = 0
    with pymupdf.open(pdf_path) as document:
        for index in range(len(document)):
            if deadline is not None and time.perf_counter() >= deadline:
                raise TimeoutError("PDF 共享解析预算耗尽")
            page = document.load_page(index)
            text_dict = _json_safe(page.get_text("dict"))
            drawings = page.get_drawings()
            images = page.get_images(full=True)
            call_count += 3
            parsed = ParsedPage(index + 1, page.rect.width, page.rect.height, text_dict, drawings, [], {})
            for block in text_dict.get("blocks", []):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    spans = line.get("spans", [])
                    parsed.lines.append({
                        "bbox": _rect(line["bbox"]),
                        "text": "".join(span.get("text", "") for span in spans),
                        "spans": spans,
                    })
                    for span in spans:
                        parsed.spans.append({
                            "bbox": _rect(span["bbox"]),
                            "text": span.get("text", ""),
                            "size": float(span.get("size", 0.0)),
                            "flags": int(span.get("flags", 0)),
                        })
            for image in images:
                xref = int(image[0])
                try:
                    rects = [_rect(rect) for rect in page.get_image_rects(xref)]
                except (ValueError, RuntimeError):
                    rects = []
                parsed.image_rects[xref] = rects
                parsed.images.append({
                    "xref": xref, "width": int(image[2]), "height": int(image[3]),
                    "bpc": int(image[4]), "colorspace": image[5],
                })
            parsed.lines.sort(key=lambda line: (line["bbox"][1], line["bbox"][0]))
            pages.append(parsed)
    return ParsedPdf(pages, call_count, (time.perf_counter() - started) * 1000.0)


def page_snapshot_sha256(page: ParsedPage) -> str:
    return hashlib.sha256(canonical_json(page.text_dict).encode("utf-8")).hexdigest()


def render_pages(
    pdf_path: str | Path,
    parsed: ParsedPdf,
    output_dir: str | Path,
    page_numbers: list[int],
    *,
    deadline: float | None = None,
) -> tuple[list[dict[str, Any]], float]:
    started = time.perf_counter()
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    manifest: list[dict[str, Any]] = []
    unique = list(dict.fromkeys(page_numbers))[:MAX_RENDER_PAGES]
    by_number = {page.page_no: page for page in parsed.pages}
    with pymupdf.open(pdf_path) as document:
        for page_no in unique:
            if deadline is not None and time.perf_counter() >= deadline:
                raise TimeoutError("证据渲染预算耗尽")
            page = document.load_page(page_no - 1)
            pixmap = page.get_pixmap(dpi=RENDER_DPI, alpha=False)
            target = directory / f"page_{page_no:04d}.png"
            pixmap.save(target)
            snapshot = directory / f"page_{page_no:04d}.snapshot.json"
            atomic_write_bytes(snapshot, canonical_json(by_number[page_no].text_dict).encode("utf-8"))
            manifest.append({
                "page_no": page_no, "path": str(target.resolve()), "png_sha256": sha256_file(target),
                "snapshot_path": str(snapshot.resolve()),
                "page_snapshot_sha256": page_snapshot_sha256(by_number[page_no]),
                "dpi": RENDER_DPI,
            })
    return manifest, (time.perf_counter() - started) * 1000.0


def export_pdf_with_word(
    docx_path: str | Path,
    pdf_path: str | Path,
    *,
    runtime: Any | None = None,
    lease_path: str | Path | None = None,
) -> dict[str, Any]:
    """经独立 STA 运行时只读打开 DOCX，并导出固定格式 PDF。"""
    from formatter.runtime.word import IsolatedWordRuntime

    target = Path(pdf_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    started = time.perf_counter()

    def export(app: Any) -> dict[str, Any]:
        open_started = time.perf_counter()
        document = app.Documents.Open(
            FileName=str(Path(docx_path).resolve()), ConfirmConversions=False,
            ReadOnly=True, AddToRecentFiles=False,
        )
        open_ms = (time.perf_counter() - open_started) * 1000.0
        try:
            if bool(document.ReadOnly) is not True:
                raise RuntimeError("Word 未按只读模式打开文档")
            document.Repaginate()
            export_started = time.perf_counter()
            document.ExportAsFixedFormat(
                OutputFileName=str(target), ExportFormat=17, OpenAfterExport=False,
                OptimizeFor=0, CreateBookmarks=1,
            )
            export_ms = (time.perf_counter() - export_started) * 1000.0
            build = str(app.Build)
            version = str(app.Version)
            return {"word_version": version, "word_build": build,
                    "word_open_ms": open_ms, "word_export_ms": export_ms}
        finally:
            document.Close(SaveChanges=0)

    owned_runtime = runtime is None
    session: Any = None
    try:
        session = runtime or IsolatedWordRuntime(lease_path=lease_path)
        if owned_runtime:
            session.start()
        result = session.submit(export, session._app)
    finally:
        if owned_runtime and session is not None:
            session.close()
    if not target.is_file():
        raise RuntimeError("Word 未生成 PDF")
    result["word_total_ms"] = (time.perf_counter() - started) * 1000.0
    result["pdf_sha256"] = sha256_file(target)
    return result


def snapshot_from_file(page: ParsedPage, path: str | Path) -> str:
    """回读快照并确认其与当前解析结果完全一致。"""
    raw = Path(path).read_bytes()
    if canonical_json(json.loads(raw)) != canonical_json(page.text_dict):
        raise ValueError("页快照与当前 PDF 解析不一致")
    return hashlib.sha256(raw).hexdigest()
