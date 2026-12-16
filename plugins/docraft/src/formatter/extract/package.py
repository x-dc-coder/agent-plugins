"""W3.1 template extraction/confirmation API and immutable four-part package issuance."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.extract.standalone_aligner import align_evidence, apply_decisions, new_spec_id
from formatter.extract.standalone_com import (
    ComExtraction, apply_doc_conversion_outcome, extract_com_template, prepare_doc_template,
)
from formatter.extract.standalone_stories import ExtractionResult, extract_xml_stories, style_name_aliases
from formatter.io.fs import sha256_file
from formatter.runtime.word import IsolatedWordRuntime
from formatter.schema.spec import (
    ExtractReport, FormatSpecV2, SourceTable, SourceTemplateMeta, SpecBundle,
    compute_report_sha256, compute_spec_sha256, compute_table_sha256, verify_spec_chain,
)
from formatter.specs import SpecStore


def _downgrade_lossy_xml(xml: ExtractionResult) -> None:
    for style in xml.styles.values():
        for attribute, fact in style.items():
            if isinstance(fact, dict) and fact.get("value") is not None:
                fact["confidence"] = "inferred_low_sample"
    for paragraph in xml.paragraphs:
        paragraph["confidence"] = {key: "inferred_low_sample" if value != "missing_gap" else value for key, value in paragraph["confidence"].items()}


def build_bundle(
    template_path: str | Path,
    *,
    xml: ExtractionResult | None = None,
    com: ComExtraction | None = None,
    source_meta: Mapping[str, Any] | None = None,
    spec_id: str | None = None,
) -> SpecBundle:
    """Build an unsigned, hash-consistent draft; unresolved rows remain visible."""
    path = Path(template_path)
    tpl_sha256 = sha256_file(path)
    meta_values = {
        "source_path_display": str(path.resolve()), "byte_size": path.stat().st_size,
        "tpl_sha256": tpl_sha256, "source_format": path.suffix.lower().lstrip("."),
        "word_build": com.word_build if com else None,
        "extracted_at": datetime.now(timezone.utc).isoformat(), **(source_meta or {}),
    }
    meta = SourceTemplateMeta.model_validate(meta_values)
    xml = xml or extract_xml_stories(path)
    rows, rules, unresolved, styles, evidence = align_evidence(xml, com)
    evidence["com"] = com.report_payload() if com else {"available": False}
    evidence["xml"] = {"paragraph_count": len(xml.paragraphs), "story_parts": sorted({item["part"] for item in xml.paragraphs}), "defaults": xml.defaults}
    report = ExtractReport.model_validate(xml.report_payload(tpl_sha256, extracted_at=meta.extracted_at))
    report.styles = styles
    report.evidence = evidence
    report.conflicts = [{"rule_id": key, "xml_value": fact.get("xml_value"), "com_value": fact.get("com_value")} for key, fact in styles.items() if isinstance(fact, dict) and fact.get("conflict")]
    report.report_sha256 = compute_report_sha256(report)
    table = SourceTable(report_sha256=report.report_sha256, rows=rows)
    table.table_sha256 = compute_table_sha256(table)
    spec = FormatSpecV2(
        spec_id=spec_id or new_spec_id(), rules=rules, unresolved=unresolved,
        conflicts=deepcopy(report.conflicts),
        derivations={"tpl_sha256": tpl_sha256, "report_sha256": report.report_sha256, "table_sha256": table.table_sha256},
    )
    spec.spec_sha256 = compute_spec_sha256(spec)
    return SpecBundle(source_template_meta=meta, extract_report=report, source_table=table, format_spec=spec)


def extract_template(
    paths: FormatterPaths,
    template_path: str | Path,
    use_com: bool = True,
    *,
    runtime: IsolatedWordRuntime | None = None,
    publish: bool = True,
) -> SpecBundle:
    """Extract a template without modifying it and publish an immutable draft package."""
    source = Path(template_path)
    if not source.is_file():
        raise FormatterError("INVALID_INPUT", "模板文件不存在", details={"path": str(source)})
    if source.suffix.lower() not in {".docx", ".doc", ".dotx", ".dot"}:
        raise FormatterError("INVALID_INPUT", "模板扩展名必须为 docx/doc/dotx/dot")
    paths.initialize()
    source_meta: dict[str, Any] = {}
    effective_source = source
    runtime_started = False
    try:
        if source.suffix.lower() in {".doc", ".dot"} or use_com:
            if runtime is None:
                runtime = IsolatedWordRuntime(lease_path=paths.global_dir / "runtime" / "locks" / "extract-leases.jsonl")
                try:
                    runtime.start()
                    runtime_started = True
                except Exception as exc:
                    raise FormatterError("COM_REQUIRED_FOR_DOC", "模板提取需要可用的本机 Word COM", details={"cause": f"{type(exc).__name__}: {exc}"}) from exc
            elif runtime.lease is None:
                try:
                    runtime.start()
                except Exception as exc:
                    raise FormatterError("COM_REQUIRED_FOR_DOC", "模板提取需要可用的本机 Word COM", details={"cause": f"{type(exc).__name__}: {exc}"}) from exc
        if source.suffix.lower() in {".doc", ".dot"}:
            effective_source, conversion = prepare_doc_template(source, paths.global_dir / "cache" / "doc-conversions", runtime)
            source_meta.update(conversion)
        xml = extract_xml_stories(effective_source)
        com = extract_com_template(effective_source, runtime, style_aliases=style_name_aliases(effective_source)) if use_com else None
        if source_meta.get("doc_conversion_lossy"):
            _downgrade_lossy_xml(xml)
            if com:
                apply_doc_conversion_outcome(com, source_meta["doc_conversion"])
        # A0 binds the original source bytes even when a converted cache file was read.
        bundle = build_bundle(source, xml=xml, com=com, source_meta=source_meta)
        bundle.source_template_meta.source_format = source.suffix.lower().lstrip(".")
        bundle.extract_report.tpl_sha256 = bundle.source_template_meta.tpl_sha256
        bundle.extract_report.report_sha256 = compute_report_sha256(bundle.extract_report)
        bundle.source_table.report_sha256 = bundle.extract_report.report_sha256
        bundle.source_table.table_sha256 = compute_table_sha256(bundle.source_table)
        bundle.format_spec.derivations.tpl_sha256 = bundle.source_template_meta.tpl_sha256
        bundle.format_spec.derivations.report_sha256 = bundle.extract_report.report_sha256
        bundle.format_spec.derivations.table_sha256 = bundle.source_table.table_sha256
        bundle.format_spec.spec_sha256 = compute_spec_sha256(bundle.format_spec)
        verify_spec_chain(bundle=bundle)
        if publish:
            SpecStore(paths).publish(bundle)
        return bundle
    finally:
        if runtime_started and runtime is not None:
            runtime.close()


def confirm_template(
    paths: FormatterPaths,
    spec_id: str,
    decisions: Mapping[str, Any],
    confirmed_by: str,
) -> SpecBundle:
    """Validate every explicit decision and issue a confirmed child spec package."""
    if not isinstance(decisions, Mapping):
        raise FormatterError("INVALID_INPUT", "decisions 必须为 rule_id 到显式决策的映射")
    store = SpecStore(paths)
    draft = store.get(spec_id)
    if draft.format_spec.confirmation is not None:
        raise FormatterError("INVALID_INPUT", "该规范已经签发，请使用新的提取草稿")
    signed = apply_decisions(draft, decisions, confirmed_by, issue_new_id=True)
    verify_spec_chain(bundle=signed)
    store.publish(signed)
    return signed


__all__ = ["build_bundle", "confirm_template", "extract_template"]
