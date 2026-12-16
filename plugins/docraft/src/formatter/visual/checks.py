"""C1–C8 单趟向量检查与七项证据哈希。"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from formatter.io.fs import canonical_json, sha256_bytes
from formatter.visual.pdf import ParsedPage, ParsedPdf

CHECK_NAMES = tuple(f"C{index}" for index in range(1, 9))
_CAPTION = re.compile(r"^\s*(?:图|表|Figure|Fig\.?|Table)\s*[\d０-９一二三四五六七八九十]+", re.I)
_PAGE_NUMBER = re.compile(r"^\s*(?:第\s*)?[\d０-９]+\s*(?:页)?\s*$", re.I)
_ARABIC = str.maketrans("０１２３４５６７８９", "0123456789")


def _area(rect: Iterable[float]) -> float:
    x0, y0, x1, y1 = rect
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def _intersection(left: Iterable[float], right: Iterable[float]) -> tuple[float, float, float, float]:
    a = list(left)
    b = list(right)
    return (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))


def _outside(rect: Iterable[float], bounds: Iterable[float], tolerance: float) -> bool:
    values = list(rect)
    limit = list(bounds)
    return (values[0] < limit[0] - tolerance or values[1] < limit[1] - tolerance
            or values[2] > limit[2] + tolerance or values[3] > limit[3] + tolerance)


@dataclass(frozen=True)
class CheckConfig:
    margin_top: float = 54.0
    margin_right: float = 54.0
    margin_bottom: float = 54.0
    margin_left: float = 54.0
    tolerance: float = 3.0
    min_dpi: float = 110.0
    section_end_pages: frozenset[int] = field(default_factory=frozenset)
    page_resets: frozenset[int] = field(default_factory=frozenset)
    cover_pages: frozenset[int] = frozenset[int]()


@dataclass
class Finding:
    category: str
    page_no: int
    bbox: tuple[float, float, float, float]
    confidence: float
    detail: dict[str, Any] = field(default_factory=dict)


def _finding(category: str, page: ParsedPage, rect: Iterable[float], confidence: float, **detail: Any) -> Finding:
    return Finding(category, page.page_no, tuple(float(v) for v in rect), confidence, detail)  # type: ignore[assignment]


def _body_rect(page: ParsedPage, config: CheckConfig) -> tuple[float, float, float, float]:
    return (config.margin_left, config.margin_top,
            page.width - config.margin_right, page.height - config.margin_bottom)


def _is_full_width(rect: Iterable[float], page: ParsedPage, config: CheckConfig) -> bool:
    body = _body_rect(page, config)
    values = list(rect)
    return values[0] <= body[0] + config.tolerance and values[2] >= body[2] - config.tolerance


def _c1(page: ParsedPage, config: CheckConfig) -> list[Finding]:
    body = _body_rect(page, config)
    hits: list[Finding] = []
    for line in page.lines:
        if line["text"].strip() and _outside(line["bbox"], body, config.tolerance):
            hits.append(_finding("C1", page, line["bbox"], 0.99, kind="text"))
    for drawing in page.drawings:
        rect = drawing.get("rect")
        if rect is not None and _outside(rect, body, config.tolerance):
            hits.append(_finding("C1", page, rect, 0.97, kind="drawing"))
    for rects in page.image_rects.values():
        for rect in rects:
            if _outside(rect, body, config.tolerance):
                hits.append(_finding("C1", page, rect, 0.97, kind="image"))
    return hits


def _c2(page: ParsedPage, config: CheckConfig) -> list[Finding]:
    if page.page_no in config.section_end_pages:
        return []
    rects = [line["bbox"] for line in page.lines if line["text"].strip()]
    rects.extend(rect for rects_ in page.image_rects.values() for rect in rects_)
    rects.extend(d["rect"] for d in page.drawings if d.get("rect") is not None)
    # 通栏表格/标题占用整页宽度时允许其自然跨页，不按短页误报。
    full_width = any(_is_full_width(rect, page, config) and _area(rect) > page.height * 0.12 for rect in rects)
    if full_width or not rects:
        return []
    top = min(rect[1] for rect in rects)
    bottom = max(rect[3] for rect in rects)
    coverage = (bottom - top) / max(1.0, page.height)
    if coverage < 0.42:
        return [_finding("C2", page, (0, top, page.width, bottom), 0.9, coverage=coverage)]
    return []


def _zone_lines(page: ParsedPage, header: bool) -> list[dict[str, Any]]:
    limit = page.height * (0.14 if header else 0.86)
    return [line for line in page.lines if line["text"].strip()
            and ((line["bbox"][3] <= limit) if header else (line["bbox"][1] >= limit))]


def _c3(pages: list[ParsedPage], config: CheckConfig) -> list[Finding]:
    hits: list[Finding] = []
    for header in (True, False):
        baseline: dict[str, float] = {}
        for page in pages:
            lines = _zone_lines(page, header)
            for line in lines:
                key = " ".join(line["text"].split())
                y = line["bbox"][1]
                if key in baseline and abs(y - baseline[key]) > config.tolerance:
                    hits.append(_finding("C3", page, line["bbox"], 0.96,
                                         header=header, baseline_y=baseline[key], text=key))
                else:
                    baseline.setdefault(key, y)
    return hits


def _c4(pages: list[ParsedPage], config: CheckConfig) -> list[Finding]:
    hits: list[Finding] = []
    for page in pages:
        body = _body_rect(page, config)
        for line in page.lines:
            if not line["text"].strip() or _is_full_width(line["bbox"], page, config):
                continue
            x0, _, x1, _ = line["bbox"]
            if x0 < body[0] - config.tolerance or x1 > page.width + config.tolerance:
                hits.append(_finding("C4", page, line["bbox"], 0.98, kind="negative_or_outside"))
            elif x0 > body[0] + (body[2] - body[0]) * 0.4:
                hits.append(_finding("C4", page, line["bbox"], 0.85, kind="excessive_left_indent"))
    return hits


def _c5(pages: list[ParsedPage], config: CheckConfig) -> list[Finding]:
    hits: list[Finding] = []
    for page in pages:
        if page.width < 360:
            continue
        body = _body_rect(page, config)
        middle = (body[0] + body[2]) / 2
        lines = [line for line in page.lines if line["text"].strip()
                 and not _is_full_width(line["bbox"], page, config)]
        has_columns = (any(line["bbox"][2] < middle - 12 for line in lines)
                       and any(line["bbox"][0] > middle + 12 for line in lines))
        if not has_columns:
            continue
        # 行按 y 排序后仅与活动行比较，避免二次全配对。
        active: list[dict[str, Any]] = []
        for line in lines:
            x0, y0, x1, y1 = line["bbox"]
            active = [other for other in active if other["bbox"][3] > y0]
            for other in active:
                if (x0 < middle < x1) or (other["bbox"][0] < middle < other["bbox"][2]):
                    hits.append(_finding("C5", page, line["bbox"], 0.95, kind="cross_column"))
            intersection = _intersection(line["bbox"], other["bbox"]) if active else (0, 0, 0, 0)
            if active and _area(intersection) / max(1.0, min(_area(line["bbox"]), _area(other["bbox"]))) > 0.28:
                hits.append(_finding("C5", page, intersection, 0.93, kind="column_overlap"))
            active.append(line)
    return hits


def _c6(pages: list[ParsedPage], config: CheckConfig) -> list[Finding]:
    hits: list[Finding] = []
    for page in pages:
        lines = [line for line in page.lines if line["text"].strip()]
        for index, line in enumerate(lines):
            x0, y0, x1, y1 = line["bbox"]
            text = line["text"].strip()
            largest = max((span.get("size", 0) for span in line.get("spans", [])), default=0)
            caption = bool(_CAPTION.match(text))
            heading = largest >= 13 and len(text) <= 100 and y0 > page.height * 0.76
            if not (caption or heading):
                continue
            following = [item for item in lines[index + 1:] if item["bbox"][1] >= y1 - 1]
            if caption:
                # 表题位于表格上方、图题位于图片下方；本页存在对应对象即不分离。
                kind = "table" if text.lower().startswith(("表", "table")) else "figure"
                object_rects = [rect for rects in page.image_rects.values() for rect in rects]
                object_rects.extend(d["rect"] for d in page.drawings if d.get("rect") is not None)
                has_object = any(
                    rect[3] <= y0 + 1 if kind == "table" else rect[1] >= y1 - 1
                    for rect in object_rects
                )
                if not has_object:
                    hits.append(_finding("C6", page, line["bbox"], 0.9, kind="caption_separated"))
            elif not any(item["bbox"][1] >= y1 - 1 and max(
                    (span.get("size", 0) for span in item.get("spans", [])), default=0) < 12
                    for item in following):
                hits.append(_finding("C6", page, line["bbox"], 0.94, kind="orphan_heading"))
    return hits


def _c7(pages: list[ParsedPage], config: CheckConfig) -> list[Finding]:
    hits: list[Finding] = []
    for page in pages:
        for image in page.images:
            rects = page.image_rects.get(image["xref"], [])
            if image["width"] <= 0 or image["height"] <= 0:
                hits.append(_finding("C7", page, (0, 0, page.width, page.height), 0.99, kind="missing_image"))
                continue
            for rect in rects:
                if rect[2] <= rect[0] or rect[3] <= rect[1]:
                    hits.append(_finding("C7", page, rect, 0.98, kind="invalid_image_size"))
                    continue
                dpi = min(image["width"] / ((rect[2] - rect[0]) / 72),
                          image["height"] / ((rect[3] - rect[1]) / 72))
                if dpi < config.min_dpi:
                    hits.append(_finding("C7", page, rect, 0.98, effective_dpi=dpi, xref=image["xref"]))
    return hits


def _c8(pages: list[ParsedPage], config: CheckConfig) -> list[Finding]:
    hits: list[Finding] = []
    previous: int | None = None
    for page in pages:
        if page.page_no in config.cover_pages:
            previous = None
            continue
        numbers = []
        for header in (True, False):
            for line in _zone_lines(page, header):
                text = line["text"].strip().translate(_ARABIC)
                if _PAGE_NUMBER.match(text):
                    numbers.append(int(re.search(r"\d+", text).group()))  # type: ignore[union-attr]
        if not numbers:
            previous = None
            continue
        value = numbers[-1]
        if page.page_no in config.page_resets:
            previous = None
        if previous is not None and value != previous + 1:
            hits.append(_finding("C8", page, (0, page.height * 0.86, page.width, page.height),
                                 0.96, expected=previous + 1, actual=value))
        previous = value
    return hits


def run_checks(pages: list[ParsedPage], config: CheckConfig | None = None) -> list[Finding]:
    """全部类别共享同一份解析；跨页状态仅保留常量基线。"""
    cfg = config or CheckConfig()
    return [
        *[hit for page in pages for hit in _c1(page, cfg)],
        *[hit for page in pages for hit in _c2(page, cfg)],
        *_c3(pages, cfg), *_c4(pages, cfg), *_c5(pages, cfg),
        *_c6(pages, cfg), *_c7(pages, cfg), *_c8(pages, cfg),
    ]


def check_evidence(
    finding: Finding,
    *,
    png_path: str | Path,
    png_sha256: str,
    page_snapshot_sha256: str,
) -> dict[str, Any]:
    binding = canonical_json({
        "bbox": list(finding.bbox), "category": finding.category,
        "page_no": finding.page_no, "confidence": finding.confidence,
    })
    evidence_sha256 = sha256_bytes(
        b"wp.fmt-evidence/1\0" + page_snapshot_sha256.encode("ascii") + b"\0"
        + png_sha256.encode("ascii") + b"\0" + binding.encode("utf-8")
    )
    return {
        "category": finding.category, "page_no": finding.page_no,
        "bbox": list(finding.bbox), "evidence_png_path": str(png_path),
        "page_snapshot_sha256": page_snapshot_sha256,
        "evidence_sha256": evidence_sha256, "confidence": finding.confidence,
        "detail": finding.detail,
    }


def violation_pages(findings: list[Finding], page_count: int) -> list[int]:
    hits = {finding.page_no for finding in findings}
    return sorted(hits) or ([1] if page_count else [])


def performance_ratio(values: list[float], pages: list[int]) -> float:
    """单位页耗时随页数的最大变化率，接近 1 表示线性。"""
    if len(values) < 2 or any(value <= 0 for value in values):
        return math.inf
    base = values[0] / max(1, pages[0])
    return max(value / max(1, count) / base for value, count in zip(values, pages))
