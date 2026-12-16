"""独立 C1–C8 视觉验收包。"""
from formatter.visual.checks import CHECK_NAMES, CheckConfig, Finding, run_checks
from formatter.visual.pdf import ParsedPage, ParsedPdf, parse_pdf
from formatter.visual.report import (
    VisualReport, environment_info, nearest_rank_p95, run_p0_benchmark,
    run_visual_verify, verify_evidence_integrity,
)

__all__ = [
    "CHECK_NAMES", "CheckConfig", "Finding", "ParsedPage", "ParsedPdf", "VisualReport",
    "environment_info", "nearest_rank_p95", "parse_pdf", "run_checks", "run_p0_benchmark",
    "run_visual_verify", "verify_evidence_integrity",
]
