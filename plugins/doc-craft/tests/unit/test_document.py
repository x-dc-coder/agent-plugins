from __future__ import annotations

import zipfile
from pathlib import Path

from formatter.compile import FixOperation
from formatter.document import lint_document
from formatter.engines.standalone_xml import W_NS, apply_style_definitions
from formatter.schema.spec import FormatSpecV2

W = f"{{{W_NS}}}"
STYLES = f'''<w:styles xmlns:w="{W_NS}">
<w:style w:type="paragraph" w:default="1" w:styleId="a"><w:name w:val="Normal"/><w:rPr><w:rFonts w:ascii="SimSun" w:eastAsia="SimSun"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="1"><w:name w:val="heading 1"/><w:basedOn w:val="a"/></w:style>
</w:styles>'''
DOCUMENT = f'<w:document xmlns:w="{W_NS}" xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml"><w:body><w:p w14:paraId="1234ABCD"/></w:body></w:document>'


def _docx(path: Path, styles: str = STYLES) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", DOCUMENT)
        archive.writestr("word/styles.xml", styles)
    return path


def _op(op_id: str, style: str, **params) -> FixOperation:
    return FixOperation(op_id=op_id, phase="S2", kind="style_define", target=style,
                        owner="s0_s7_engine", params={"style": style, **params})


def _spec() -> FormatSpecV2:
    return FormatSpecV2.model_validate({
        "spec_id": "sp_01ARZ3NDEKTSV4RRFFQ69G5FAV",
        "rules": [
            {"rule_id": "Normal.font", "category": "normal", "attribute": "font",
             "final_value": "宋体", "source_channel": "template_observed", "confidence": "verified_com"},
            {"rule_id": "Normal.alignment", "category": "normal", "attribute": "alignment",
             "final_value": "left", "source_channel": "template_observed", "confidence": "verified_com"},
            {"rule_id": "Heading1.font", "category": "heading1", "attribute": "font",
             "final_value": "宋体", "source_channel": "template_observed", "confidence": "verified_com"},
            {"rule_id": "Heading1.alignment", "category": "heading1", "attribute": "alignment",
             "final_value": "left", "source_channel": "template_observed", "confidence": "verified_com"},
        ],
    })


def test_style_postfill_writes_font_and_default_alignment(tmp_path):
    path = _docx(tmp_path / "styles.docx")
    assert apply_style_definitions(path, [
        _op("normal-font", "Normal", font="宋体"),
        _op("normal-align", "Normal", alignment="left"),
        _op("heading-font", "Heading 1", font="宋体"),
        _op("heading-align", "Heading 1", alignment="left"),
    ]) == 4
    with zipfile.ZipFile(path) as archive:
        from lxml import etree
        styles = etree.fromstring(archive.read("word/styles.xml"))
    normal = styles.findall(W + "style")[0]
    heading = styles.findall(W + "style")[1]
    assert normal.find(W + "rPr/" + W + "rFonts").get(W + "ascii") == "宋体"
    assert normal.find(W + "pPr/" + W + "jc").get(W + "val") == "left"
    assert heading.find(W + "rPr/" + W + "rFonts").get(W + "ascii") == "宋体"
    assert heading.find(W + "pPr/" + W + "jc").get(W + "val") == "left"
    assert lint_document(path, _spec())["valid"] is True


def test_lint_accepts_word_font_alias_inheritance_and_default_alignment(tmp_path):
    path = _docx(tmp_path / "inherited.docx")
    assert lint_document(path, _spec())["valid"] is True
