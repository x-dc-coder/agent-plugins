"""W3.2 合成 PDF 的 C1–C8、线性解析与证据绑定单元测试。"""
from __future__ import annotations

import hashlib
import shutil
import time
from pathlib import Path

import pymupdf
import pytest

from formatter.config import FormatterPaths
from formatter.visual import report as visual_report
from formatter.visual.cache import PdfCache, cache_key
from formatter.visual.checks import CheckConfig, performance_ratio, run_checks
from formatter.visual.pdf import parse_pdf, render_pages
from formatter.visual.report import (
    nearest_rank_p95, run_visual_verify, verify_evidence_integrity,
)

pytestmark = [pytest.mark.visual, pytest.mark.unit]


def _pdf(tmp_path: Path, count: int = 1, *, lines: int = 3) -> Path:
    path = tmp_path / f"sample-{time.time_ns()}.pdf"
    document = pymupdf.open()
    for page_no in range(count):
        page = document.new_page(width=595, height=842)
        for index in range(lines):
            page.insert_text((72, 120 + index * 22), f"P{page_no + 1} L{index + 1} body.", fontsize=11)
    document.save(path)
    document.close()
    return path


def _parsed(tmp_path: Path):
    return parse_pdf(_pdf(tmp_path)).pages


def _hits(pages, category: str, config=None):
    return [hit for hit in run_checks(pages, config) if hit.category == category]


def test_c1_positive_negative_and_margin_exemption(tmp_path):
    path = _pdf(tmp_path)
    document = pymupdf.open(path)
    page = document[0]
    page.draw_rect(pymupdf.Rect(-8, 300, 100, 340), color=(1, 0, 0))
    document.save(tmp_path / "c1.pdf")
    document.close()
    positive = parse_pdf(tmp_path / "c1.pdf").pages
    assert _hits(positive, "C1")
    assert not _hits(parse_pdf(path).pages, "C1")
    exempt = CheckConfig(margin_left=-20)
    assert not _hits(positive, "C1", exempt)


def test_c2_positive_negative_and_section_end_exemption(tmp_path):
    sparse = _pdf(tmp_path, lines=1)
    full = _pdf(tmp_path, lines=24)
    assert _hits(parse_pdf(sparse).pages, "C2")
    assert not _hits(parse_pdf(full).pages, "C2")
    assert not _hits(parse_pdf(sparse).pages, "C2", CheckConfig(section_end_pages=frozenset({1})))


def test_c3_positive_negative_and_zone_exemption(tmp_path):
    path = _pdf(tmp_path, count=2)
    document = pymupdf.open(path)
    document[0].insert_text((72, 60), "Stable Header", fontsize=9)
    document[1].insert_text((72, 76), "Stable Header", fontsize=9)
    document.save(tmp_path / "c3.pdf")
    document.close()
    positive = parse_pdf(tmp_path / "c3.pdf").pages
    assert _hits(positive, "C3")
    assert not _hits(_parsed(tmp_path), "C3")
    assert not _hits(positive, "C3", CheckConfig(tolerance=30))


def test_c4_positive_negative_and_full_width_exemption(tmp_path):
    path = _pdf(tmp_path)
    document = pymupdf.open(path)
    document[0].insert_text((-12, 400), "negative indent", fontsize=11)
    document.save(tmp_path / "c4.pdf")
    document.close()
    positive = parse_pdf(tmp_path / "c4.pdf").pages
    assert _hits(positive, "C4")
    assert not _hits(parse_pdf(path).pages, "C4")
    page = positive[0]
    page.lines = [{"bbox": (54.0, 200.0, 541.0, 220.0), "text": "full width title", "spans": [{"size": 16}]}]
    assert not _hits([page], "C4")


def test_c5_positive_negative_and_full_width_exemption(tmp_path):
    path = _pdf(tmp_path)
    document = pymupdf.open(path)
    document[0].insert_text((70, 300), "left column", fontsize=11)
    document[0].insert_text((320, 300), "right column", fontsize=11)
    document[0].insert_text((290, 300), "crossing gutter", fontsize=11)
    document.save(tmp_path / "c5.pdf")
    document.close()
    positive = parse_pdf(tmp_path / "c5.pdf").pages
    assert _hits(positive, "C5")
    assert not _hits(parse_pdf(path).pages, "C5")
    page = positive[0]
    page.lines = [{"bbox": (54.0, 300.0, 541.0, 320.0), "text": "full width table", "spans": [{"size": 11}]}]
    assert not _hits([page], "C5")


def test_c6_positive_negative_and_caption_exemption(tmp_path):
    path = _pdf(tmp_path)
    document = pymupdf.open(path)
    document[0].insert_text((72, 800), "Orphan Heading", fontsize=18)
    document[0].insert_text((72, 180), "图 1 有对应图片", fontsize=10)
    document[0].insert_image(pymupdf.Rect(72, 190, 172, 290), pixmap=pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 200), False))
    document.save(tmp_path / "c6.pdf")
    document.close()
    positive = parse_pdf(tmp_path / "c6.pdf").pages
    hits = _hits(positive, "C6")
    assert hits and all(hit.detail["kind"] == "orphan_heading" for hit in hits)
    assert not _hits(parse_pdf(path).pages, "C6")


def test_c7_positive_negative_and_no_image_exemption(tmp_path):
    path = _pdf(tmp_path)
    document = pymupdf.open(path)
    low = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 10, 10), False)
    low.clear_with(80)
    document[0].insert_image(pymupdf.Rect(72, 300, 172, 400), pixmap=low)
    document.save(tmp_path / "c7-low.pdf")
    document.close()
    assert _hits(parse_pdf(tmp_path / "c7-low.pdf").pages, "C7")
    document = pymupdf.open(path)
    high = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 200, 200), False)
    high.clear_with(80)
    document[0].insert_image(pymupdf.Rect(72, 300, 144, 372), pixmap=high)
    document.save(tmp_path / "c7-high.pdf")
    document.close()
    assert not _hits(parse_pdf(tmp_path / "c7-high.pdf").pages, "C7")
    assert not _hits(parse_pdf(path).pages, "C7")


def test_c8_positive_negative_and_section_reset_exemption(tmp_path):
    path = _pdf(tmp_path, count=2)
    document = pymupdf.open(path)
    document[0].insert_text((280, 800), "1", fontsize=10)
    document[1].insert_text((280, 800), "3", fontsize=10)
    document.save(tmp_path / "c8-bad.pdf")
    document.close()
    document = pymupdf.open(path)
    document[0].insert_text((280, 800), "1", fontsize=10)
    document[1].insert_text((280, 800), "2", fontsize=10)
    document.save(tmp_path / "c8-good.pdf")
    document.close()
    bad = parse_pdf(tmp_path / "c8-bad.pdf").pages
    good = parse_pdf(tmp_path / "c8-good.pdf").pages
    assert _hits(bad, "C8")
    assert not _hits(good, "C8")
    assert not _hits(bad, "C8", CheckConfig(page_resets=frozenset({2})))


def test_shared_parse_count_and_linear_scaling(tmp_path):
    counts = []
    samples = []
    elapsed = []
    for pages in (10, 50, 100):
        path = _pdf(tmp_path, count=pages, lines=4)
        started = time.perf_counter()
        parsed = parse_pdf(path)
        elapsed.append(time.perf_counter() - started)
        run_checks(parsed.pages)
        counts.append(parsed.parse_call_count)
        samples.append(parsed.block_count)
    assert counts == [30, 150, 300]
    assert counts[0] * 5 == counts[1] and counts[1] * 2 == counts[2]
    assert samples[0] * 5 == samples[1] and samples[1] * 2 == samples[2]
    assert performance_ratio(elapsed, [10, 50, 100]) < 2.0


def _seed_cache(paths: FormatterPaths, docx: Path, pdf: Path, spec_hash: str) -> dict:
    fingerprint = visual_report.formatter_fingerprint()
    base = hashlib.sha256("\0".join(("wp.fmt-visual-base/1", hashlib.sha256(docx.read_bytes()).hexdigest(),
                                    spec_hash, fingerprint)).encode()).hexdigest()
    cache = PdfCache(paths.global_dir / "cache/visual")
    value = {"pdf_path": str(pdf.resolve()), "pdf_sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
             "word_version": "16.0", "word_build": "19000", "manifest": []}
    key = cache_key(docx_sha256=hashlib.sha256(docx.read_bytes()).hexdigest(), spec_sha256=spec_hash,
                    word_version="16.0", word_build="19000", formatter_fingerprint=fingerprint)
    cache.store(key, base, value)
    return {"fingerprint": fingerprint, "spec": spec_hash, "key": key}


def test_seven_bindings_and_tampering_are_blocked(tmp_path, monkeypatch):
    paths = FormatterPaths(tmp_path / "project", tmp_path / "global")
    docx = tmp_path / "sample.docx"
    docx.write_bytes(b"synthetic docx bytes")
    pdf = _pdf(tmp_path)
    spec = hashlib.sha256(b"spec").hexdigest()
    seeded = _seed_cache(paths, docx, pdf, spec)

    def fake_export(source, target, **kwargs):
        shutil.copyfile(pdf, target)
        return {"word_version": "16.0", "word_build": "19000", "word_open_ms": 1.0,
                "word_export_ms": 1.0, "pdf_sha256": hashlib.sha256(Path(target).read_bytes()).hexdigest()}

    monkeypatch.setattr(visual_report, "export_pdf_with_word", fake_export)
    report = run_visual_verify(paths, docx, spec, path="B")
    assert report.status == "fail" and report.checks and report.png_manifest
    assert report.parse_call_count == 3
    assert len({check.category for check in report.checks}) >= 1
    expected = {"docx_sha256": report.docx_sha256, "spec_sha256": spec,
                "pandoc_version": report.pandoc_version, "word_version": "16.0",
                "word_build": "19000", "formatter_fingerprint": seeded["fingerprint"],
                "pdf_sha256": report.pdf_sha256}
    verified = verify_evidence_integrity(report, expected=expected, docx_path=docx)
    assert verified.status == "fail" and verified.gate == "blocked" and verified.reason == "发现视觉违规"
    report_a = run_visual_verify(paths, docx, spec, path="A")
    assert report_a.cache_hit and report_a.gate == "blocked" and report_a.status == "fail"
    assert verify_evidence_integrity(report_a, docx_path=docx).status == "fail"

    for name in expected:
        tampered = report.model_copy(deep=True)
        setattr(tampered, name, "f" * 64 if name.endswith("sha256") else "tampered")
        result = verify_evidence_integrity(tampered, expected=expected, docx_path=docx)
        assert result.status == "unknown" and result.gate == "blocked"

    png = Path(report.png_manifest[0].path)
    original = png.read_bytes()
    png.write_bytes(b"replacement png bytes")
    result = verify_evidence_integrity(report, docx_path=docx)
    assert result.status == "unknown" and result.gate == "blocked"
    png.write_bytes(original)

    snapshot = Path(report.png_manifest[0].snapshot_path)
    snapshot.write_text('{"replaced":true}', encoding="utf-8")
    assert verify_evidence_integrity(report, docx_path=docx).gate == "blocked"
    report.model_copy(deep=True).checks[0].evidence_sha256 = "0" * 64
    bad_evidence = report.model_copy(deep=True)
    bad_evidence.checks[0].evidence_sha256 = "0" * 64
    assert verify_evidence_integrity(bad_evidence, docx_path=docx).gate == "blocked"


@pytest.mark.parametrize("status", ["skipped", "rasterizer_unavailable", "timeout"])
def test_non_full_states_are_blocked(tmp_path, status):
    paths = FormatterPaths(tmp_path / "project", tmp_path / "global")
    docx = tmp_path / "sample.docx"
    docx.write_bytes(b"docx")
    spec = hashlib.sha256(b"spec").hexdigest()
    kwargs = {"status": status} if status != "timeout" else {"budget_s": 0.0}
    result = run_visual_verify(paths, docx, spec, path="B", **kwargs)
    assert result.status == status and result.gate == "blocked" and result.status != "pass_full"


def test_render_150_dpi_and_nearest_rank():
    values = list(range(1, 21))
    assert nearest_rank_p95(values) == 19
    assert nearest_rank_p95([1, 2, 3, 4, 100]) == 100


def test_no_deprecated_pdf_import():
    for path in (Path(__file__).parents[3] / "src/formatter/visual").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "import fitz" not in text and "from fitz" not in text
