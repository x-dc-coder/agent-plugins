"""W1.3：来源表 T1--T6、A0--A4 哈希链与不可变规范包。"""
from __future__ import annotations

import copy
import json
import stat

import pytest
from pydantic import ValidationError

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.schema.spec import (
    ExtractReport,
    FormatSpecV2,
    SourceTable,
    SourceTableRow,
    SourceTemplateMeta,
    SpecBundle,
    compute_reference_cache_key,
    compute_report_sha256,
    compute_spec_sha256,
    compute_table_sha256,
    import_spec_v1,
    render_source_table_markdown,
    validate_source_table,
    verify_spec_chain,
)
from formatter.specs import PACKAGE_FILES, SpecStore

pytestmark = pytest.mark.spec_chain
SPEC_ID = "sp_01ARZ3NDEKTSV4RRFFQ69G5FAV"
GLOBAL_ID = "sp_01ARZ3NDEKTSV4RRFFQ69G5FAW"
TPLSHA = "a" * 64
OTHER_TPL = "b" * 64


def _row(**changes):
    payload = {
        "rule_id": "body.font_size", "category": "body", "attribute": "font_size",
        "template_value": 12, "recommended_default": 12,
        "source_channel": "template_observed", "value_origin": "com:styles.body.font_size",
        "confidence": "verified_com", "final_value": 12,
        "decision": "template_observed", "confirmed_by": None,
        "evidence_refs": ["body.font_size"],
    }
    payload.update(changes)
    return SourceTableRow.model_validate(payload)


def _bundle(*, has_template=True, spec_id=SPEC_ID, confirmed=True):
    meta = SourceTemplateMeta(
        source_path_display="templates/thesis.docx" if has_template else "",
        byte_size=123, tpl_sha256=TPLSHA if has_template else None,
        word_build="16.0.1", extracted_at="2026-12-14T08:00:00+08:00",
    )
    report = ExtractReport(
        tpl_sha256=TPLSHA if has_template else None,
        styles={"body.font_size": 12},
        evidence={"body.font_size": {"value": 12, "method": "com"}},
    )
    report.report_sha256 = compute_report_sha256(report)
    table = SourceTable(report_sha256=report.report_sha256, rows=[_row()])
    table.table_sha256 = compute_table_sha256(table)
    spec = FormatSpecV2(
        spec_id=spec_id,
        rules=[{
            "rule_id": "body.font_size", "category": "body", "attribute": "font_size",
            "final_value": 12, "source_channel": "template_observed",
            "confidence": "verified_com",
        }],
        derivations={
            "tpl_sha256": meta.tpl_sha256, "report_sha256": report.report_sha256,
            "table_sha256": table.table_sha256,
        },
    )
    spec.spec_sha256 = compute_spec_sha256(spec)
    if confirmed:
        spec.confirmation = {
            "spec_sha256": spec.spec_sha256, "table_sha256": table.table_sha256,
            "confirmed_by": "x-dc", "confirmed_at": "2026-12-14T01:00:00Z", "mode": "interactive",
        }
    return SpecBundle(source_template_meta=meta, extract_report=report, source_table=table, format_spec=spec)


def _sign(bundle: SpecBundle, *, table=True) -> SpecBundle:
    if table:
        bundle.source_table.report_sha256 = bundle.extract_report.report_sha256
        bundle.source_table.table_sha256 = compute_table_sha256(bundle.source_table)
    bundle.format_spec.derivations.report_sha256 = bundle.extract_report.report_sha256
    bundle.format_spec.derivations.table_sha256 = bundle.source_table.table_sha256
    rules = {rule.rule_id: rule for rule in bundle.format_spec.rules}
    for row in bundle.source_table.rows:
        rule = rules[row.rule_id]
        rule.final_value = row.final_value
        rule.source_channel = row.source_channel
        rule.confidence = row.confidence
    bundle.format_spec.confirmation = None
    bundle.format_spec.spec_sha256 = compute_spec_sha256(bundle.format_spec)
    return bundle


def _code(exc_info) -> str:
    return exc_info.value.code


def test_hash_chain_valid_utc_and_manifest_replaces_no_content_validation():
    bundle = _bundle()
    result = verify_spec_chain(bundle=bundle)
    assert result == {
        "tpl_sha256": TPLSHA, "report_sha256": bundle.extract_report.report_sha256,
        "table_sha256": bundle.source_table.table_sha256,
        "spec_sha256": bundle.format_spec.spec_sha256,
    }
    assert bundle.source_template_meta.extracted_at == "2026-12-14T00:00:00+00:00"
    assert bundle.format_spec.confirmation.confirmed_at == "2026-12-14T01:00:00+00:00"


@pytest.mark.parametrize("layer", ["a0", "a1", "a2"])
def test_a0_a2_tampering_is_chain_broken(layer):
    bundle = _bundle()
    if layer == "a0":
        bundle.source_template_meta.tpl_sha256 = OTHER_TPL
    elif layer == "a1":
        bundle.extract_report.styles["body.font_size"] = 14
    else:
        bundle.source_table.rows[0].final_value = 14
    with pytest.raises(FormatterError) as caught:
        verify_spec_chain(bundle=bundle)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"


def test_provenance_forgery_and_decision_stale():
    bundle = _bundle()
    bundle.extract_report.evidence["body.font_size"]["value"] = 14
    bundle.extract_report.report_sha256 = compute_report_sha256(bundle.extract_report)
    bundle = _sign(bundle)
    with pytest.raises(FormatterError) as caught:
        verify_spec_chain(bundle=bundle)
    assert _code(caught) == "PROVENANCE_FORGERY"
    with pytest.raises(FormatterError) as caught:
        verify_spec_chain(bundle=_bundle(), expected_tpl_sha256=OTHER_TPL)
    assert _code(caught) == "DECISION_STALE"
    with pytest.raises(FormatterError) as caught:
        verify_spec_chain(bundle=_bundle(), source_template_bytes=b"new template bytes")
    assert _code(caught) == "DECISION_STALE"


def test_confirmation_binds_spec_and_table_and_prevents_self_reference():
    bundle = _bundle()
    original = compute_spec_sha256(bundle.format_spec)
    bundle.format_spec.confirmation.confirmed_by = "another-user"
    assert compute_spec_sha256(bundle.format_spec) == original
    bundle.format_spec.spec_sha256 = "c" * 64
    assert compute_spec_sha256(bundle.format_spec) == original
    bundle = _bundle()
    bundle.source_table.rows[0].confirmed_by = "reviewer"
    bundle.source_table.table_sha256 = compute_table_sha256(bundle.source_table)
    bundle.format_spec.derivations.table_sha256 = bundle.source_table.table_sha256
    bundle.format_spec.spec_sha256 = compute_spec_sha256(bundle.format_spec)
    bundle.format_spec.confirmation.spec_sha256 = bundle.format_spec.spec_sha256
    with pytest.raises(FormatterError) as caught:
        verify_spec_chain(bundle=bundle)
    assert _code(caught) == "DECISION_STALE"


def test_repeated_issuance_is_stable():
    digests = {compute_spec_sha256(_bundle().format_spec) for _ in range(10)}
    assert len(digests) == 1


def test_user_override_is_user_explicit_and_recorded_conflict():
    bundle = _bundle()
    row = bundle.source_table.rows[0]
    row.template_value = 12
    row.final_value = 14
    row.source_channel = "user_explicit"
    row.value_origin = "user:decision"
    row.confidence = "inferred_low_sample"
    row.decision = "user_overrode"
    row.confirmed_by = "x-dc"
    bundle.format_spec.rules[0].final_value = 14
    bundle.format_spec.rules[0].source_channel = "user_explicit"
    bundle.format_spec.conflicts = [{"rule_id": row.rule_id, "template_value": 12, "final_value": 14}]
    bundle = _sign(bundle)
    validate_source_table(bundle.source_table, bundle.format_spec)
    verify_spec_chain(bundle=bundle)
    bundle.format_spec.conflicts = []
    bundle = _sign(bundle)
    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"


def test_user_explicit_requires_confirmed_by():
    bundle = _bundle()
    row = bundle.source_table.rows[0]
    row.final_value = 14
    row.source_channel = "user_explicit"
    row.value_origin = "user:decision"
    row.confidence = "inferred_low_sample"
    row.decision = "user_overrode"
    row.confirmed_by = None
    bundle.format_spec.rules[0].final_value = 14
    bundle.format_spec.rules[0].source_channel = "user_explicit"
    bundle.format_spec.conflicts = [{
        "rule_id": row.rule_id, "template_value": 12, "final_value": 14,
    }]
    bundle = _sign(bundle)

    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec)
    assert _code(caught) == "NEEDS_CONFIRMATION"


def test_user_override_conflict_requires_value_key():
    bundle = _bundle()
    row = bundle.source_table.rows[0]
    row.final_value = 14
    row.source_channel = "user_explicit"
    row.value_origin = "user:decision"
    row.confidence = "inferred_low_sample"
    row.decision = "user_overrode"
    row.confirmed_by = "x-dc"
    bundle.format_spec.rules[0].final_value = 14
    bundle.format_spec.rules[0].source_channel = "user_explicit"
    bundle.format_spec.conflicts = [{"rule_id": row.rule_id, "template_value": 12}]
    bundle = _sign(bundle)

    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"


def test_t1_closed_vocabularies_and_t2_complete_rows():
    with pytest.raises(ValidationError):
        _row(source_channel="reference_a")
    with pytest.raises(ValidationError):
        _row(confidence="confident")
    bundle = _bundle()
    bundle.source_table.rows.append(_row())
    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"
    bundle = _bundle()
    bundle.format_spec.rules[0].confidence = "verified_xml"
    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"
    bundle = _bundle()
    bundle.source_table.rows = []
    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"
    markdown = render_source_table_markdown(_bundle().source_table)
    assert "| body.font_size | body | font_size | 12 | 12 |" in markdown
    assert markdown.endswith("\n")


def test_t3_no_template_allows_preset_and_gap_requires_user_default():
    bundle = _bundle(has_template=False)
    row = bundle.source_table.rows[0]
    row.source_channel = "preset_fallback"
    row.value_origin = "preset:body"
    row.confidence = "missing_gap"
    row.decision = "preset_selected"
    row.confirmed_by = None
    row.template_value = None
    bundle.format_spec.rules[0].source_channel = "preset_fallback"
    bundle.format_spec.derivations.tpl_sha256 = None
    bundle = _sign(bundle)
    validate_source_table(bundle.source_table, bundle.format_spec, has_template=False)
    bundle.source_template_meta.tpl_sha256 = TPLSHA
    bundle.extract_report.tpl_sha256 = TPLSHA
    bundle.format_spec.derivations.tpl_sha256 = TPLSHA
    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec, has_template=True)
    assert _code(caught) == "NEEDS_CONFIRMATION"
    row.decision = "user_selected_default"
    row.confirmed_by = "x-dc"
    validate_source_table(bundle.source_table, bundle.format_spec, has_template=True)


@pytest.mark.parametrize("change", ["confidence", "final_value", "default_mismatch", "no_confirmer"])
def test_t5_rejects_inconsistent_channels(change):
    bundle = _bundle()
    row = bundle.source_table.rows[0]
    if change == "confidence":
        row.confidence = "missing_gap"
    elif change == "final_value":
        row.final_value = 14
    elif change == "default_mismatch":
        row.source_channel = "preset_fallback"
        row.recommended_default = 10
    else:
        row.source_channel = "preset_fallback"
    bundle.format_spec.rules[0].final_value = row.final_value
    bundle.format_spec.rules[0].source_channel = row.source_channel
    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec)
    assert _code(caught) in {"SPEC_CHAIN_BROKEN", "NEEDS_CONFIRMATION"}


def test_t5_preset_fallback_rejects_empty_final_and_default_values():
    bundle = _bundle(has_template=False)
    row = bundle.source_table.rows[0]
    row.source_channel = "preset_fallback"
    row.value_origin = "preset:body"
    row.confidence = "missing_gap"
    row.decision = "preset_selected"
    row.confirmed_by = None
    row.final_value = None
    row.recommended_default = None
    bundle.format_spec.rules[0].source_channel = "preset_fallback"
    bundle.format_spec.rules[0].final_value = None
    bundle.format_spec.derivations.tpl_sha256 = None

    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec, has_template=False)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"


def test_agent_derived_requires_confirmation():
    bundle = _bundle()
    row = bundle.source_table.rows[0]
    row.source_channel = "agent_derived"
    row.value_origin = "agent:proposal"
    bundle.format_spec.rules[0].source_channel = "agent_derived"
    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec)
    assert _code(caught) == "NEEDS_CONFIRMATION"
    row.confirmed_by = "x-dc"
    row.decision = "user_accepted"
    validate_source_table(bundle.source_table, bundle.format_spec)


def test_v1_import_without_evidence_is_legacy_unverified():
    v1 = {
        "schema_version": "wp.fmt-spec/1", "name": "legacy",
        "rules": [
            {"rule_id": "a", "category": "body", "attribute": "font", "expected": "宋体",
             "source": {"channel": "reference_a"}},
            {"rule_id": "b", "category": "body", "attribute": "bold", "expected": True,
             "source": {"channel": "school_config"}},
            {"rule_id": "c", "category": "body", "attribute": "italic", "expected": False,
             "source": {"channel": "agent_inline"}},
        ],
    }
    original = copy.deepcopy(v1)
    spec = import_spec_v1(v1)
    assert v1 == original
    assert spec.legacy_unverified is True
    assert spec.confirmation is None
    assert spec.derivations.tpl_sha256 is None
    assert [rule.source_channel for rule in spec.rules] == ["template_observed", "user_explicit", "agent_derived"]
    with pytest.raises(ValidationError):
        spec.schema_version = "wp.fmt-spec/1"


def _publish_pair(tmp_path):
    paths = FormatterPaths(tmp_path / "project", tmp_path / "global")
    store = SpecStore(paths)
    project_bundle = _bundle()
    global_bundle = _bundle(spec_id=GLOBAL_ID)
    global_bundle.format_spec.rules[0].final_value = 10
    global_bundle.source_table.rows[0].final_value = 10
    global_bundle.source_table.rows[0].template_value = 10
    global_bundle.extract_report.styles["body.font_size"] = 10
    global_bundle.extract_report.evidence["body.font_size"]["value"] = 10
    global_bundle.extract_report.report_sha256 = compute_report_sha256(global_bundle.extract_report)
    global_bundle = _sign(global_bundle)
    store.publish(global_bundle, scope="global")
    store.publish(project_bundle)
    return paths, store, project_bundle


def test_store_publish_get_list_export_import_and_immutability(tmp_path):
    paths, store, bundle = _publish_pair(tmp_path)
    assert store.get(SPEC_ID).format_spec.rules[0].final_value == 12
    assert {item["scope"] for item in store.list()} == {"project", "global"}
    assert [item["spec_id"] for item in store.list("project")] == [SPEC_ID]
    assert [item["spec_id"] for item in store.list("global")] == [GLOBAL_ID]
    project_package = paths.project / "specs" / SPEC_ID
    assert {item.name for item in project_package.iterdir()} == set(PACKAGE_FILES)
    with pytest.raises(FormatterError) as caught:
        store.publish(bundle)
    assert _code(caught) == "SEALED_TARGET"
    assert (project_package / "format_spec.json").stat().st_mode & stat.S_IWRITE == 0
    exported = tmp_path / "exported"
    store.export_bundle(SPEC_ID, exported)
    imported = store.import_bundle(exported, scope="global")
    assert imported == paths.global_dir / "specs" / SPEC_ID
    assert store.get(SPEC_ID).format_spec.spec_sha256 == bundle.format_spec.spec_sha256
    with pytest.raises(FormatterError) as caught:
        store.export_bundle(SPEC_ID, exported)
    assert _code(caught) == "SEALED_TARGET"


def test_store_all_lists_global_hash_when_project_duplicate_differs_or_is_corrupt(tmp_path):
    paths, store, project_bundle = _publish_pair(tmp_path)
    global_bundle = _bundle(spec_id=SPEC_ID)
    global_bundle.format_spec.rules[0].final_value = 10
    global_bundle.source_table.rows[0].final_value = 10
    global_bundle.source_table.rows[0].template_value = 10
    global_bundle.extract_report.styles["body.font_size"] = 10
    global_bundle.extract_report.evidence["body.font_size"]["value"] = 10
    global_bundle.extract_report.report_sha256 = compute_report_sha256(global_bundle.extract_report)
    global_bundle = _sign(global_bundle)
    store.publish(global_bundle, scope="global")

    records = store.list("all")
    global_record = next(item for item in records if item["scope"] == "global")
    project_record = next(item for item in records if item["scope"] == "project")
    assert global_record["spec_sha256"] == global_bundle.format_spec.spec_sha256
    assert project_record["spec_sha256"] == project_bundle.format_spec.spec_sha256
    assert global_record["spec_sha256"] != project_record["spec_sha256"]

    project_spec = paths.project / "specs" / SPEC_ID / "format_spec.json"
    project_spec.chmod(stat.S_IWRITE | stat.S_IREAD)
    project_spec.write_bytes(b"{}")
    records = store.list("all")
    assert global_record in records
    assert all(
        item["scope"] == "global"
        for item in records
        if item["spec_id"] == SPEC_ID
    )


def test_store_global_fallback_and_corrupt_project_never_falls_back(tmp_path):
    paths, store, _ = _publish_pair(tmp_path)
    store.publish(_bundle(), scope="global")
    package = paths.project / "specs" / SPEC_ID
    (package / "format_spec.json").chmod(stat.S_IWRITE | stat.S_IREAD)
    (package / "format_spec.json").write_bytes(b"{}")
    with pytest.raises(FormatterError) as caught:
        store.get(SPEC_ID)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"
    with pytest.raises(FormatterError):
        store.list("project")
    # 删除项目包后由测试自身清理，再验证正常全局回退。
    (package / "format_spec.json").unlink()
    for item in package.iterdir():
        item.chmod(stat.S_IWRITE | stat.S_IREAD)
        item.unlink()
    package.rmdir()
    assert store.get(SPEC_ID).format_spec.spec_id == SPEC_ID


@pytest.mark.parametrize("name", PACKAGE_FILES[:-1])
def test_store_detects_each_physical_payload_tamper(tmp_path, name):
    paths, store, _ = _publish_pair(tmp_path)
    package = paths.project / "specs" / SPEC_ID
    path = package / name
    path.chmod(stat.S_IWRITE | stat.S_IREAD)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(FormatterError) as caught:
        store.get(SPEC_ID)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"


def test_store_rejects_extra_file_and_invalid_ids(tmp_path):
    paths, store, _ = _publish_pair(tmp_path)
    (paths.project / "specs" / SPEC_ID / "extra.txt").write_text("extra", encoding="utf-8")
    with pytest.raises(FormatterError) as caught:
        store.get(SPEC_ID)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"
    for bad in ("../escape", "/absolute", "C:" + "\\escape", "", "a/b"):
        with pytest.raises(FormatterError) as caught:
            store.get(bad)
        assert _code(caught) == "INVALID_INPUT"


def test_manifest_requires_complete_physical_coverage():
    files = {"format_spec.json": b"{}"}
    with pytest.raises(FormatterError) as caught:
        verify_spec_chain(bundle=_bundle(), manifest_files=files, physical_files={})
    assert _code(caught) == "SPEC_CHAIN_BROKEN"
    with pytest.raises(FormatterError) as caught:
        verify_spec_chain(bundle=_bundle(), manifest_files={"format_spec.json": "a" * 64}, physical_files=files)
    assert _code(caught) == "SPEC_CHAIN_BROKEN"


def test_cache_key_changes_with_every_input():
    base = compute_reference_cache_key(TPLSHA, "compiler-1", "pandoc-3", "windows-11")
    assert base == compute_reference_cache_key(TPLSHA, "compiler-1", "pandoc-3", "windows-11")
    alternatives = [
        (OTHER_TPL, "compiler-1", "pandoc-3", "windows-11"),
        (TPLSHA, "compiler-2", "pandoc-3", "windows-11"),
        (TPLSHA, "compiler-1", "pandoc-4", "windows-11"),
        (TPLSHA, "compiler-1", "pandoc-3", "linux"),
    ]
    assert len({base, *(compute_reference_cache_key(*args) for args in alternatives)}) == 5


def test_schema_forbids_unknown_fields():
    bundle = _bundle()
    payload = bundle.model_dump(mode="json")
    payload["unexpected"] = True
    with pytest.raises(ValidationError):
        SpecBundle.model_validate(payload)
    with pytest.raises(ValidationError):
        SourceTemplateMeta(source_path_display="x", byte_size=1, tpl_sha256="A" * 64)
