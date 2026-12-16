"""W3.1: thirteen properties, mixed-font resolution, conversion checks and source issuance."""
from __future__ import annotations

import copy
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from lxml import etree

from formatter.config import FormatterPaths
from formatter.errors import FormatterError
from formatter.extract.package import build_bundle, confirm_template, extract_template
from formatter.extract.standalone_aligner import align_evidence, apply_decisions, validate_vocabularies
from formatter.extract.standalone_com import (
    ComExtraction, apply_doc_conversion_outcome, calibrate_paragraphs, document_tuple,
    extract_com_template, verify_doc_conversion,
)
from formatter.extract.standalone_stories import ATTRIBUTES, CONFIDENCES, SOURCE_CHANNELS, extract_xml_stories
from formatter.io.fs import sha256_file
from formatter.schema.spec import (
    SourceTable, compute_report_sha256, compute_spec_sha256, render_source_table_markdown,
    validate_source_table, verify_spec_chain,
)
from formatter.specs import PACKAGE_FILES, SpecStore

pytestmark = pytest.mark.extract

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def w(name: str) -> str:
    return f"{{{W}}}{name}"


def _paragraph(text: str = "测试 ABC", *, style: str = "Body", extra_ppr: str = "", runs: str | None = None) -> str:
    run_xml = runs or f'<w:r><w:rPr><w:rFonts w:eastAsia="宋体" w:ascii="Arial"/><w:sz w:val="24"/></w:rPr><w:t>{text}</w:t></w:r>'
    return f'<w:p><w:pPr><w:pStyle w:val="{style}"/>{extra_ppr}</w:pPr>{run_xml}</w:p>'


def _make_docx(path: Path, paragraphs: list[str] | None = None, *, styles: str | None = None, doc_defaults: str = "", extra: dict[str, bytes] | None = None) -> Path:
    body = "".join(paragraphs or [_paragraph(extra_ppr='<w:jc w:val="center"/><w:spacing w:before="240" w:after="120" w:line="360" w:lineRule="auto"/><w:ind w:firstLineChars="200" w:leftChars="100"/><w:keepNext/>')])
    style_xml = styles or f'''<w:styles xmlns:w="{W}"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:eastAsia="宋体"/><w:sz w:val="24"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>{doc_defaults}</w:pPr></w:pPrDefault></w:docDefaults><w:style w:type="paragraph" w:default="1" w:styleId="Body"><w:name w:val="Body"/><w:basedOn w:val="Base"/><w:rPr><w:b/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Base"><w:name w:val="Base"/><w:pPr><w:spacing w:line="480" w:lineRule="auto"/></w:pPr><w:rPr><w:i/></w:rPr></w:style></w:styles>'''
    theme = f'''<a:theme xmlns:a="{A}"><a:themeElements><a:fontScheme name="test"><a:majorFont><a:latin typeface="Theme Major"/><a:ea typeface="主题中文"/><a:cs typeface="Theme CS"/></a:majorFont><a:minorFont><a:latin typeface="Theme Minor"/><a:ea typeface="主题次要"/></a:minorFont></a:fontScheme></a:themeElements></a:theme>'''
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{REL}"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<w:document xmlns:w="{W}" xmlns:w14="{W14}"><w:body>{body}<w:sectPr/></w:body></w:document>',
        "word/styles.xml": style_xml,
        "word/theme/theme1.xml": theme,
    }
    parts.update(extra or {})
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return path


def _all_decisions(bundle):
    decisions = {}
    for row in bundle.source_table.rows:
        decisions[row.rule_id] = copy.deepcopy(row.final_value if row.final_value is not None else row.recommended_default)
    return decisions


def test_all_thirteen_properties_and_story_coverage(tmp_path):
    path = _make_docx(tmp_path / "all.docx", extra={
        "word/header1.xml": f'<w:hdr xmlns:w="{W}">{_paragraph("页眉")}</w:hdr>',
        "word/footer1.xml": f'<w:ftr xmlns:w="{W}">{_paragraph("页脚")}</w:ftr>',
        "word/footnotes.xml": f'<w:footnotes xmlns:w="{W}">{_paragraph("脚注")}</w:footnotes>',
        "word/endnotes.xml": f'<w:endnotes xmlns:w="{W}">{_paragraph("尾注")}</w:endnotes>',
        "word/comments.xml": f'<w:comments xmlns:w="{W}">{_paragraph("批注")}</w:comments>',
    })
    result = extract_xml_stories(path)
    assert {item["story"] for item in result.paragraphs} == {"body", "header", "footer", "footnote", "endnote", "comment"}
    props = next(item for item in result.paragraphs if item["story"] == "body")["properties"]
    assert set(props) == set(ATTRIBUTES)
    assert props["font"] == "宋体"
    assert props["latin_font"] == "Arial"
    assert props["font_size"] == 12
    assert props["bold"] is True
    assert props["italic"] is True
    assert props["alignment"] == "center"
    assert props["line_spacing"] == {"rule": "one_point_five"}
    assert props["space_before"]["pt"] == 12
    assert props["space_before"]["lines"] == 1
    assert props["space_after"]["pt"] == 6
    assert props["space_after"]["lines"] == 0.5
    assert props["first_line_indent"]["chars"] == 2
    assert props["first_line_indent"]["pt"] == 24
    assert props["left_indent"]["chars"] == 1
    assert props["keep_next"] is True
    assert props["snap_to_grid"] is True


def test_theme_font_resolution_and_doc_default_snap(tmp_path):
    path = _make_docx(tmp_path / "theme.docx", [_paragraph(runs='<w:r><w:rPr><w:rFonts eastAsiaTheme="majorEastAsia" asciiTheme="minorHAnsi"/></w:rPr><w:t>中文 Latin</w:t></w:r>')], doc_defaults='<w:snapToGrid w:val="0"/>')
    result = extract_xml_stories(path)
    props = result.paragraphs[0]["properties"]
    assert props["font"] == "主题中文"
    assert props["latin_font"] == "Theme Minor"
    assert props["snap_to_grid"] is False


@pytest.mark.parametrize("line,rule,expected", [
    ("240", "auto", {"rule": "single"}),
    ("360", "auto", {"rule": "one_point_five"}),
    ("480", "auto", {"rule": "double"}),
    ("300", "auto", {"rule": "multiple", "lines": 1.25}),
    ("240", "atLeast", {"rule": "at_least", "pt": 12}),
    ("240", "exact", {"rule": "exactly", "pt": 12}),
])
def test_six_line_spacing_enums(tmp_path, line, rule, expected):
    path = _make_docx(tmp_path / f"line-{rule}-{line}.docx", [_paragraph(extra_ppr=f'<w:spacing w:line="{line}" w:lineRule="{rule}"/>')])
    assert extract_xml_stories(path).paragraphs[0]["properties"]["line_spacing"] == expected


def test_missing_font_size_and_keep_next_remain_gaps(tmp_path):
    path = _make_docx(tmp_path / "missing.docx", [_paragraph(runs='<w:r><w:t>文本</w:t></w:r>')], styles=f'<w:styles xmlns:w="{W}"><w:style w:type="paragraph" w:default="1" w:styleId="Body"><w:name w:val="Body"/></w:style></w:styles>')
    result = extract_xml_stories(path)
    props = result.paragraphs[0]["properties"]
    assert props["font_size"] is None
    assert props["keep_next"] is None
    assert result.paragraphs[0]["confidence"]["font_size"] == "missing_gap"
    assert result.paragraphs[0]["confidence"]["keep_next"] == "missing_gap"


def _mixed_runs(cjk: list[tuple[str, str]], latin: list[tuple[str, str]]) -> str:
    runs = []
    for font, text in cjk:
        runs.append(f'<w:r><w:rPr><w:rFonts w:eastAsia="{font}"/></w:rPr><w:t>{text}</w:t></w:r>')
    for font, text in latin:
        runs.append(f'<w:r><w:rPr><w:rFonts w:ascii="{font}"/></w:rPr><w:t>{text}</w:t></w:r>')
    return "".join(runs)


def test_mixed_9999999_weighted_resolution_records_candidates(tmp_path):
    runs = _mixed_runs([("宋体", "中文测试内容"), ("黑体", "字")], [("Arial", "LatinText"), ("Times", "x")])
    path = _make_docx(tmp_path / "mixed.docx", [_paragraph(runs=runs)])
    paragraph = extract_xml_stories(path).paragraphs[0]
    assert paragraph["properties"]["font"] == "宋体"
    assert paragraph["properties"]["latin_font"] == "Arial"
    assert paragraph["evidence"]["mixed"]["font"]["weighted_ratio"] == pytest.approx(6 / 7)
    assert len(paragraph["evidence"]["mixed"]["font"]["candidates"]) == 2


@pytest.mark.parametrize("tie", [False, True])
def test_mixed_low_ratio_or_tie_is_missing_gap(tmp_path, tie):
    if tie:
        cjk = [("宋体", "中文"), ("黑体", "测试")]
    else:
        cjk = [("宋体", "中文测试"), ("黑体", "文字内"), ("楷体", "容")]
    path = _make_docx(tmp_path / f"gap-{tie}.docx", [_paragraph(runs=_mixed_runs(cjk, []))])
    paragraph = extract_xml_stories(path).paragraphs[0]
    assert paragraph["properties"]["font"] is None
    assert paragraph["confidence"]["font"] == "missing_gap"
    assert paragraph["gaps"]["font"]["candidates"]


class _Fake:
    def __init__(self, **values):
        self.__dict__.update(values)


class _Collection(_Fake):
    def __init__(self, items):
        super().__init__(Count=len(items))
        self.items = items

    def __call__(self, index):
        if isinstance(index, str):
            return next(item for item in self.items if item.NameLocal == index or item.Name == index)
        return self.items[index - 1]


def _com_style(name, based_on=None, **changes):
    font = _Fake(NameFarEast="宋体", NameAscii="Arial", Size=12, Bold=0, Italic=-1)
    fmt = _Fake(Alignment=0, LineSpacingRule=0, LineSpacing=12, LineUnitBefore=0, SpaceBefore=0, LineUnitAfter=0, SpaceAfter=0, CharacterUnitFirstLineIndent=0, FirstLineIndent=0, CharacterUnitLeftIndent=0, LeftIndent=0, KeepWithNext=0, DisableLineHeightGrid=0)
    for key, value in changes.items():
        if hasattr(font, key):
            setattr(font, key, value)
        else:
            setattr(fmt, key, value)
    return _Fake(NameLocal=name, Name=name, Type=1, BasedOn=_Fake(NameLocal=based_on) if based_on else None, Font=font, ParagraphFormat=fmt)


def test_com_style_anchor_based_on_and_paragraph_calibration(monkeypatch):
    base = _com_style("Base", LineSpacingRule=5, LineSpacing=18, DisableLineHeightGrid=-1)
    body = _com_style("Body", "Base", Bold=-1)
    body.ParagraphFormat.LineSpacingRule = 9999999
    body.ParagraphFormat.LineSpacing = 9999999
    body.ParagraphFormat.DisableLineHeightGrid = 9999999
    styles = _Collection([base, body])
    para = _Fake(Style=body, Range=_Fake(Text="sample\r", Font=body.Font), ParagraphFormat=base.ParagraphFormat)
    paragraphs = _Collection([para])
    document = _Fake(Styles=styles, Content=_Fake(Paragraphs=paragraphs), Sections=_Collection([]))
    runtime = SimpleNamespace(start=lambda: None, lease=object(), _app=_Fake(Version="16.0", Build="26300"), submit=lambda fn, *args: fn(*args))
    monkeypatch.setattr("formatter.extract.standalone_com._open_document", lambda rt, path: document)
    monkeypatch.setattr("formatter.extract.standalone_com._close_document", lambda doc: None)
    result = extract_com_template("unused.docx", runtime)
    body_fact = result.style_facts["Body"]
    assert body_fact["font"]["value"] == "宋体"
    assert body_fact["bold"]["value"] is True
    assert body_fact["bold"]["confidence"] == "verified_com"
    assert body_fact["line_spacing"]["value"] == {"rule": "multiple", "lines": 1.5}
    assert body_fact["snap_to_grid"]["value"] is False
    assert result.paragraphs[0]["direct_override"] is False
    assert result.paragraphs[0]["confidence"]["font"] == "verified_xml"
    assert len(result.groups) == 1


def test_doc_conversion_tuple_equal_and_lossy_downgrade():
    before = {"paragraphs": 2, "sections": 1, "objects": 2, "words": 10, "pages": 1}
    assert verify_doc_conversion(before, before)["doc_conversion_lossy"] is False
    outcome = verify_doc_conversion(before, {**before, "paragraphs": 3})
    assert outcome["doc_conversion_lossy"] is True
    assert outcome["differences"]["paragraphs"] == {"before": 2, "after": 3}
    com = ComExtraction(style_facts={"Body": {"font": {"value": "宋体", "confidence": "verified_com"}}})
    apply_doc_conversion_outcome(com, outcome)
    assert com.style_facts["Body"]["font"]["confidence"] == "inferred_low_sample"


def test_doc_without_com_raises_specific_error(tmp_path, monkeypatch):
    path = tmp_path / "legacy.doc"
    path.write_bytes(b"legacy")
    class BrokenRuntime:
        def __init__(self, **kwargs):
            pass
        def start(self):
            raise OSError("Word unavailable")
    monkeypatch.setattr("formatter.extract.package.IsolatedWordRuntime", BrokenRuntime)
    with pytest.raises(FormatterError) as caught:
        extract_template(FormatterPaths(tmp_path / "project", tmp_path / "global"), path)
    assert caught.value.code == "COM_REQUIRED_FOR_DOC"


def test_four_states_and_closed_channels():
    assert CONFIDENCES == {"verified_com", "verified_xml", "inferred_low_sample", "missing_gap"}
    assert SOURCE_CHANNELS == {"template_observed", "user_explicit", "preset_fallback", "agent_derived"}
    validate_vocabularies("verified_com", CONFIDENCES)
    with pytest.raises(FormatterError):
        validate_vocabularies("reference_b", SOURCE_CHANNELS)


def test_extract_confirm_chain_user_explicit_default_and_gaps(tmp_path):
    template = _make_docx(tmp_path / "template.docx", [_paragraph(runs=_mixed_runs([("宋体", "中文测试"), ("黑体", "文字内"), ("楷体", "容")], []))], styles=f'<w:styles xmlns:w="{W}"><w:style w:type="paragraph" w:default="1" w:styleId="Body"><w:name w:val="Body"/></w:style></w:styles>')
    paths = FormatterPaths(tmp_path / "project", tmp_path / "global")
    bundle = extract_template(paths, template, use_com=False)
    assert bundle.format_spec.confirmation is None
    assert {path.name for path in (paths.project / "specs" / bundle.format_spec.spec_id).iterdir()} == set(PACKAGE_FILES)
    verify_spec_chain(bundle=bundle)
    assert any(row.decision == "unresolved" and row.final_value is None for row in bundle.source_table.rows)
    assert any(row.source_channel == "preset_fallback" and row.recommended_default is not None for row in bundle.source_table.rows)
    with pytest.raises(FormatterError) as caught:
        confirm_template(paths, bundle.format_spec.spec_id, {}, "x-dc")
    assert caught.value.code == "NEEDS_CONFIRMATION"
    decisions = _all_decisions(bundle)
    target = next(row for row in bundle.source_table.rows if row.attribute == "font_size")
    decisions[target.rule_id] = {"value": 14, "decision": "user_overrode"}
    default_rule = next(row for row in bundle.source_table.rows if row.decision == "unresolved")
    decisions[default_rule.rule_id] = {"value": default_rule.recommended_default, "decision": "user_selected_default"}
    signed = confirm_template(paths, bundle.format_spec.spec_id, decisions, "x-dc")
    assert signed.format_spec.parent_spec_id == bundle.format_spec.spec_id
    assert signed.format_spec.confirmation.confirmed_by == "x-dc"
    rows = {row.rule_id: row for row in signed.source_table.rows}
    assert rows[target.rule_id].source_channel == "user_explicit"
    assert rows[target.rule_id].confirmed_by == "x-dc"
    assert rows[default_rule.rule_id].source_channel == "preset_fallback"
    assert rows[default_rule.rule_id].decision == "user_selected_default"
    assert any(item["rule_id"] == target.rule_id for item in signed.format_spec.conflicts)
    verify_spec_chain(bundle=signed)
    validate_source_table(signed.source_table, signed.format_spec)
    stored = SpecStore(paths).get(signed.format_spec.spec_id)
    assert stored.format_spec.spec_sha256 == signed.format_spec.spec_sha256


def test_source_table_rejects_wrong_default_and_forged_evidence(tmp_path):
    bundle = extract_template(FormatterPaths(tmp_path / "p", tmp_path / "g"), _make_docx(tmp_path / "t.docx"), use_com=False)
    default_row = next(row for row in bundle.source_table.rows if row.decision == "unresolved")
    with pytest.raises(FormatterError):
        apply_decisions(bundle, {default_row.rule_id: {"value": {"wrong": True}, "decision": "user_selected_default"}}, "x-dc")
    bundle.extract_report.evidence[next(iter(bundle.extract_report.evidence))]["value"] = "伪造"
    bundle.extract_report.report_sha256 = compute_report_sha256(bundle.extract_report)
    with pytest.raises(FormatterError) as caught:
        verify_spec_chain(bundle=bundle)
    assert caught.value.code in {"SPEC_CHAIN_BROKEN", "PROVENANCE_FORGERY"}


def test_markdown_is_generated_from_json_and_t2_duplicate_rejected(tmp_path):
    bundle = extract_template(FormatterPaths(tmp_path / "p", tmp_path / "g"), _make_docx(tmp_path / "t.docx"), use_com=False)
    markdown = render_source_table_markdown(bundle.source_table)
    assert "| rule_id | category | attribute |" in markdown
    bundle.source_table.rows.append(copy.deepcopy(bundle.source_table.rows[0]))
    with pytest.raises(FormatterError) as caught:
        validate_source_table(bundle.source_table, bundle.format_spec)
    assert caught.value.code == "SPEC_CHAIN_BROKEN"
