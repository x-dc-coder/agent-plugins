"""VisualReport 八态契约、七项证据绑定与 P0 基准。"""
from __future__ import annotations

import hashlib
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Literal

import pydantic
import pymupdf

from formatter.compile.pandoc import find_pandoc
from formatter.io.fs import atomic_write_json, canonical_json, sha256_bytes, sha256_file
from formatter.visual.cache import PdfCache, cache_key
from formatter.visual.checks import (
    CHECK_NAMES, CheckConfig, check_evidence, run_checks, violation_pages,
)
from formatter.visual.pdf import RENDER_DPI, export_pdf_with_word, parse_pdf, render_pages

if pydantic.VERSION.startswith("2."):
    BaseModel = pydantic.BaseModel
    ConfigDict = pydantic.ConfigDict
    Field = pydantic.Field
else:  # pragma: no cover - 独立包声明 Pydantic v2
    raise RuntimeError("wp-formatter 视觉契约要求 Pydantic v2")

VisualStatus = Literal[
    "pass_full", "pass_vacuous", "pass_partial", "skipped",
    "rasterizer_unavailable", "timeout", "unknown", "fail",
]


class PngManifestEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page_no: int = Field(ge=1)
    path: str
    png_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot_path: str
    page_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dpi: int = RENDER_DPI


class CheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str = Field(pattern=r"^C[1-8]$")
    page_no: int = Field(ge=1)
    bbox: list[float] = Field(min_length=4, max_length=4)
    evidence_png_path: str
    page_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    confidence: float = Field(ge=0, le=1)
    detail: dict[str, Any] = Field(default_factory=dict)


class Timings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cache_lookup_ms: float = 0
    lock_wait_ms: float = 0
    word_open_ms: float = 0
    word_export_ms: float = 0
    scan_ms: float = 0
    render_ms: float = 0
    total_ms: float = 0


class VisualReport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["wp.fmt-visual/1"] = "wp.fmt-visual/1"
    capture_id: str
    status: VisualStatus
    gate: Literal["open", "blocked"]
    reason: str = ""
    docx_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    spec_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    pandoc_version: str
    word_version: str
    word_build: str
    formatter_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    pdf_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    pdf_path: str
    dpi: int = RENDER_DPI
    page_count: int = Field(ge=0)
    png_manifest: list[PngManifestEntry] = Field(default_factory=list)
    checks: list[CheckResult] = Field(default_factory=list)
    path: Literal["A", "B"]
    cache_key: str = ""
    cache_hit: bool = False
    cache_state: Literal["cold", "warm"] = "cold"
    parse_call_count: int = 0
    block_count: int = 0
    violation_pages: list[int] = Field(default_factory=list)
    timings: Timings = Field(default_factory=Timings)
    coverage_complete: bool = True
    environment: dict[str, Any] = Field(default_factory=dict)


def formatter_fingerprint() -> str:
    digest = hashlib.sha256(b"wp.fmt-formatter-fp/1\0")
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(path.name.encode("utf-8") + b"\0" + path.read_bytes())
    return digest.hexdigest()


def environment_info() -> dict[str, Any]:
    try:
        pandoc = find_pandoc().version
    except Exception as exc:
        pandoc = f"unavailable: {type(exc).__name__}"
    return {
        "python": sys.version.split()[0], "platform": platform.platform(),
        "machine": platform.machine(), "processor": platform.processor(),
        "pymupdf": pymupdf.VersionBind, "pandoc": pandoc,
        "word_version": "", "word_build": "", "logical_cpu_count": os.cpu_count(),
        "memory_bytes": _memory_bytes(),
    }


def _memory_bytes() -> int | None:
    try:
        if sys.platform == "win32":
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                            ("total", ctypes.c_ulonglong), ("available", ctypes.c_ulonglong),
                            ("total_page", ctypes.c_ulonglong), ("available_page", ctypes.c_ulonglong),
                            ("total_virtual", ctypes.c_ulonglong), ("available_virtual", ctypes.c_ulonglong),
                            ("extended", ctypes.c_ulonglong)]

            status = MemoryStatus()
            status.length = ctypes.sizeof(status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.total)
        else:
            return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except Exception:
        return None


def _blocked(report: VisualReport, status: VisualStatus, reason: str) -> VisualReport:
    report.status = status
    report.gate = "blocked"
    report.reason = reason
    report.coverage_complete = False
    return report


def verify_evidence_integrity(
    report: VisualReport,
    *,
    expected: dict[str, str] | None = None,
    docx_path: str | Path | None = None,
    pdf_path: str | Path | None = None,
) -> VisualReport:
    """回读 DOCX/PDF/PNG/页快照并重算每条证据；失败立即阻断。"""
    expected = expected or {}
    try:
        for name, value in expected.items():
            if str(getattr(report, name)) != value:
                return _blocked(report, "unknown", f"证据绑定失配: {name}")
        if docx_path is not None and sha256_file(docx_path) != report.docx_sha256:
            return _blocked(report, "unknown", "DOCX 字节已变化")
        pdf = Path(pdf_path or report.pdf_path)
        if sha256_file(pdf) != report.pdf_sha256:
            return _blocked(report, "unknown", "PDF 字节已变化")
        if report.dpi != RENDER_DPI:
            return _blocked(report, "unknown", "证据 DPI 与 150 DPI 契约不符")
        manifests = {item.page_no: item for item in report.png_manifest}
        if len(manifests) != len(report.png_manifest):
            return _blocked(report, "unknown", "PNG 清单页号重复")
        for item in report.png_manifest:
            if sha256_file(item.path) != item.png_sha256:
                return _blocked(report, "unknown", f"PNG 字节已变化: {item.page_no}")
            if sha256_file(item.snapshot_path) != item.page_snapshot_sha256:
                return _blocked(report, "unknown", f"页快照已变化: {item.page_no}")
        for check in report.checks:
            item = manifests.get(check.page_no)
            if item is None or item.path != check.evidence_png_path:
                return _blocked(report, "unknown", f"检查缺少 PNG 证据: {check.page_no}")
            if item.page_snapshot_sha256 != check.page_snapshot_sha256:
                return _blocked(report, "unknown", f"检查页快照失配: {check.page_no}")
            binding = canonical_json({"bbox": check.bbox, "category": check.category,
                                      "page_no": check.page_no, "confidence": check.confidence})
            actual = sha256_bytes(b"wp.fmt-evidence/1\0" + check.page_snapshot_sha256.encode("ascii")
                                  + b"\0" + item.png_sha256.encode("ascii") + b"\0" + binding.encode("utf-8"))
            if actual != check.evidence_sha256:
                return _blocked(report, "unknown", f"evidence_sha256 失配: {check.page_no}")
        # 证据完整性独立于视觉判定；原有 fail/timeout 状态保持不变。
        return report
    except (OSError, ValueError, KeyError) as exc:
        return _blocked(report, "unknown", f"证据无法复验: {exc}")


def _empty_report(*, status: VisualStatus, reason: str, spec_sha256: str,
                  docx_sha256: str | None, pdf_sha256: str | None = None) -> VisualReport:
    return VisualReport(
        capture_id=f"cap-{uuid.uuid4().hex}", status=status,
        gate="blocked" if status != "pass_vacuous" else "open", reason=reason,
        docx_sha256=docx_sha256 or "0" * 64, spec_sha256=spec_sha256 or "0" * 64,
        pandoc_version=environment_info()["pandoc"], word_version="unavailable",
        word_build="unavailable", formatter_fingerprint=formatter_fingerprint(),
        pdf_sha256=pdf_sha256 or "0" * 64, pdf_path="", page_count=0,
        path="B", coverage_complete=False,
    )


def run_visual_verify(
    paths: Any,
    docx_path: str | Path,
    spec_sha256: str,
    *,
    path: Literal["A", "B"] = "B",
    pdf_path: str | Path | None = None,
    word_version: str | None = None,
    word_build: str | None = None,
    formatter_fp: str | None = None,
    runtime: Any | None = None,
    check_config: CheckConfig | None = None,
    budget_s: float | None = None,
    render_limit: int = 5,
    status: Literal["skipped", "rasterizer_unavailable"] | None = None,
    reason: str = "",
) -> VisualReport:
    """执行路径 A/B；所有失败状态均保持可序列化且证据完整可回读。"""
    started = time.perf_counter()
    docx = Path(docx_path).resolve()
    docx_hash = sha256_file(docx)
    fingerprint = formatter_fp or formatter_fingerprint()
    budget = budget_s if budget_s is not None else (3.0 if path == "A" else 10.0)
    deadline = started + budget
    timings = Timings()
    capture_root = Path(paths.project) / "visual" / f"cap-{uuid.uuid4().hex}"
    capture_root.mkdir(parents=True, exist_ok=True)
    cache = PdfCache(Path(paths.global_dir) / "cache" / "visual")
    base_payload = "\0".join(("wp.fmt-visual-base/1", docx_hash, spec_sha256, fingerprint))
    base_key = hashlib.sha256(base_payload.encode("utf-8")).hexdigest()
    lookup_started = time.perf_counter()
    cached = cache.read_metadata(base_key)
    timings.cache_lookup_ms = (time.perf_counter() - lookup_started) * 1000
    env = environment_info()
    env["word_version"] = cached.get("word_version", "") if cached else ""
    env["word_build"] = cached.get("word_build", "") if cached else ""
    if status is not None:
        report = _empty_report(status=status, reason=reason or status, spec_sha256=spec_sha256,
                               docx_sha256=docx_hash)
        report.environment = env
        return report
    if not re.fullmatch(r"[0-9a-f]{64}", spec_sha256):
        report = _empty_report(status="unknown", reason="spec_sha256 必须为小写 SHA-256",
                               spec_sha256="0" * 64, docx_sha256=docx_hash)
        return report
    word_open_ms = word_export_ms = 0.0
    lock_started = 0.0
    try:
        if budget <= 0:
            raise TimeoutError("视觉验收预算为零")
        if path == "A":
            if cached is None:
                raise ValueError("路径 A 缺少绑定当前内容的 PDF 缓存")
            word_version = word_version or cached["word_version"]
            word_build = word_build or cached["word_build"]
            key = cache_key(docx_sha256=docx_hash, spec_sha256=spec_sha256,
                            word_version=word_version, word_build=word_build,
                            formatter_fingerprint=fingerprint)
            entry = cache.lookup(key)
            if entry is None or sha256_file(entry["pdf_path"]) != entry["pdf_sha256"]:
                raise ValueError("缓存 PDF 与绑定哈希不一致")
            selected_pdf = Path(entry["pdf_path"])
            report_dir = capture_root
        else:
            with cache.lock(base_key):
                lock_started = time.perf_counter()
                cached = cache.read_metadata(base_key)
                timings.lock_wait_ms = (lock_started - lookup_started) * 1000
                selected_pdf = Path(pdf_path) if pdf_path else capture_root / "capture.pdf"
                exported = export_pdf_with_word(
                    docx, selected_pdf, runtime=runtime,
                    lease_path=capture_root / "word-leases.jsonl",
                )
                word_open_ms, word_export_ms = exported["word_open_ms"], exported["word_export_ms"]
                word_version, word_build = exported["word_version"], exported["word_build"]
                key = cache_key(docx_sha256=docx_hash, spec_sha256=spec_sha256,
                                word_version=word_version, word_build=word_build,
                                formatter_fingerprint=fingerprint)
                cache.store(key, base_key, {
                    "pdf_path": str(selected_pdf.resolve()), "pdf_sha256": exported["pdf_sha256"],
                    "word_version": word_version, "word_build": word_build,
                    "capture_dir": str(capture_root.resolve()),
                })
                report_dir = capture_root
        env["word_version"], env["word_build"] = str(word_version), str(word_build)
        pdf_hash = sha256_file(selected_pdf)
        scan_started = time.perf_counter()
        parsed = parse_pdf(selected_pdf, deadline=deadline)
        findings = run_checks(parsed.pages, check_config)
        timings.scan_ms = (time.perf_counter() - scan_started) * 1000
        pages = violation_pages(findings, len(parsed.pages))
        manifest: list[dict[str, Any]] = []
        if path == "B":
            manifest, timings.render_ms = render_pages(
                selected_pdf, parsed, report_dir / "pages", pages[:render_limit], deadline=deadline,
            )
        elif cached:
            previous = cached.get("manifest", [])
            manifest = [item for item in previous if item["page_no"] in pages[:render_limit]]
        checks = [check_evidence(finding, png_path=item["path"], png_sha256=item["png_sha256"],
                                 page_snapshot_sha256=item["page_snapshot_sha256"])
                  for item in manifest for finding in findings if finding.page_no == item["page_no"]]
        covered = set(item["page_no"] for item in manifest)
        complete = set(pages).issubset(covered)
        status_value: VisualStatus = "fail" if findings else "pass_full"
        if not complete:
            status_value = "pass_partial" if not findings else "fail"
        timings.word_open_ms, timings.word_export_ms = word_open_ms, word_export_ms
        timings.total_ms = (time.perf_counter() - started) * 1000
        if timings.total_ms > budget * 1000:
            status_value = "timeout"
        report = VisualReport(
            capture_id=capture_root.name, status=status_value,
            gate="blocked" if status_value in {"fail", "timeout", "pass_partial"} else "open",
            reason="发现视觉违规" if findings else ("全部 C1–C8 检查通过" if parsed.pages else "空文档"),
            docx_sha256=docx_hash, spec_sha256=spec_sha256,
            pandoc_version=env["pandoc"], word_version=str(word_version), word_build=str(word_build),
            formatter_fingerprint=fingerprint, pdf_sha256=pdf_hash, pdf_path=str(selected_pdf.resolve()),
            page_count=len(parsed.pages), png_manifest=[PngManifestEntry(**item) for item in manifest],
            checks=[CheckResult(**item) for item in checks], path=path, cache_key=key,
            cache_hit=path == "A", cache_state="warm" if path == "A" else "cold",
            parse_call_count=parsed.parse_call_count, block_count=parsed.block_count,
            violation_pages=pages, timings=timings, coverage_complete=complete, environment=env,
        )
        if path == "B":
            cached = cache.read_metadata(base_key) or {}
            cached["manifest"] = manifest
            cache.store(key, base_key, cached)
        verified = verify_evidence_integrity(report, docx_path=docx, pdf_path=selected_pdf)
        return verified
    except TimeoutError as exc:
        timings.total_ms = (time.perf_counter() - started) * 1000
        report = _empty_report(status="timeout", reason=str(exc), spec_sha256=spec_sha256,
                               docx_sha256=docx_hash)
        report.timings = timings
        return report
    except Exception as exc:
        report = _empty_report(status="unknown", reason=f"{type(exc).__name__}: {exc}",
                               spec_sha256=spec_sha256, docx_sha256=docx_hash)
        report.timings = timings
        report.timings.total_ms = (time.perf_counter() - started) * 1000
        return report


def nearest_rank_p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(1, math.ceil(0.95 * len(ordered))) - 1]


def run_p0_benchmark(paths: Any, docx_path: str | Path, spec_sha256: str, *,
                     rounds: int = 5, runtime: Any | None = None,
                     runtime_factory: Any | None = None, verbose: bool = True) -> dict[str, Any]:
    """冷路径 B 与热路径 A 各至少五轮，使用最近秩 P95。

    调用方可传入复用的隔离运行时；每轮仍现场 Open/Export/Close 文档。
    """
    rounds = max(5, rounds)
    reports_a: list[VisualReport] = []
    reports_b: list[VisualReport] = []
    if runtime is None and runtime_factory is not None:
        runtime = runtime_factory()
    owned_runtime = runtime is None
    session = runtime
    if owned_runtime:
        # Word 冷启动只计入环境准备；每轮计时从已运行的实例开始。
        from formatter.runtime.word import IsolatedWordRuntime
        session = IsolatedWordRuntime(lease_path=Path(paths.global_dir) / "runtime" / "locks" / "benchmark-leases.jsonl")
        session.start()
    try:
        for index in range(rounds):
            report_b = run_visual_verify(paths, docx_path, spec_sha256, path="B", runtime=session)
            reports_b.append(report_b)
            if report_b.status == "unknown":
                raise RuntimeError(f"路径 B 证据复验失败: {report_b.reason}")
            report_a = run_visual_verify(paths, docx_path, spec_sha256, path="A")
            reports_a.append(report_a)
            if report_a.status == "unknown":
                raise RuntimeError(f"路径 A 证据复验失败: {report_a.reason}")
            if verbose:
                print(f"P0 round {index + 1}/{rounds}: A={report_a.timings.total_ms:.1f}ms "
                      f"B={report_b.timings.total_ms:.1f}ms statusA={report_a.status} statusB={report_b.status}")
    finally:
        if owned_runtime:
            session.close()
    a_values = [report.timings.total_ms / 1000 for report in reports_a]
    b_values = [report.timings.total_ms / 1000 for report in reports_b]
    return {
        "schema_version": "wp.fmt-benchmark/1", "rounds": rounds,
        "docx_sha256": reports_b[-1].docx_sha256, "page_count": reports_b[-1].page_count,
        "environment": reports_b[-1].environment,
        "path_a": {"samples_s": a_values, "p95_s": nearest_rank_p95(a_values), "budget_s": 3.0,
                   "passed": all(report.status in {"pass_full", "fail", "pass_vacuous"} for report in reports_a)
                             and nearest_rank_p95(a_values) <= 3.0},
        "path_b": {"samples_s": b_values, "p95_s": nearest_rank_p95(b_values), "budget_s": 10.0,
                   "passed": all(report.status in {"pass_full", "fail", "pass_vacuous"} for report in reports_b)
                             and nearest_rank_p95(b_values) <= 10.0},
        "reports_a": [report.model_dump(mode="json") for report in reports_a],
        "reports_b": [report.model_dump(mode="json") for report in reports_b],
    }


def save_benchmark(paths: Any, result: dict[str, Any]) -> Path:
    target = Path(paths.project) / "visual" / f"benchmark-{uuid.uuid4().hex}.json"
    atomic_write_json(target, result)
    return target


def find_p0_sample() -> Path | None:
    root = Path(__file__).resolve().parents[3]
    candidates = [root / "out/adhoc/202610/thesis-20261012-141433-a736/deliverable.docx"]
    probe_json = root / ".wp/products/probe/wp-formatter-p0/probe_b_pandoc_visual.json"
    if probe_json.is_file():
        import json
        try:
            document = json.loads(probe_json.read_text(encoding="utf-8"))["documents"]["real_thesis"]
            candidates.append(Path(document["docx"]))
        except (OSError, KeyError, ValueError):
            pass
    return next((path for path in candidates if path.is_file()), None)
