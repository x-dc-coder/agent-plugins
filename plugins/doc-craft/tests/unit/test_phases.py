from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import pytest
from lxml import etree
from pydantic import ValidationError

from formatter.compile import (
    OPERATION_KINDS,
    PHASE_REGISTRY,
    PHASES,
    FixOperation,
    FixPlanV2,
    compile_fix_plan,
    compute_plan_hash,
)
from formatter.engines.standalone_xml import (
    W14_NS,
    MC_NS,
    W_NS,
    ensure_para_ids,
    run_s0a_preflight,
    run_s7_postfill,
)
from formatter.errors import FormatterError

pytestmark = pytest.mark.phases

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/header1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml"/>
  <Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>
</Types>"""

ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

DOCUMENT_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml">
  <w:body>
    <w:p w14:paraId="1A2B3C4D"><w:r><w:t>Hello</w:t></w:r></w:p>
    <w:p><w:r><w:t>World </w:t></w:r>
      <w:hyperlink w:anchor="top"><w:r><w:t>Link</w:t></w:r></w:hyperlink>
    </w:p>
  </w:body>
</w:document>"""

HEADER_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:p><w:r><w:t>Header</w:t></w:r></w:p>
</w:hdr>"""

FOOTNOTES_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:footnote w:id="1"><w:p><w:r><w:t>Footnote</w:t></w:r></w:p></w:footnote>
</w:footnotes>"""


def _write_docx(
    path: Path,
    *,
    document: str = DOCUMENT_XML,
    header: str | None = HEADER_XML,
    footnotes: str | None = FOOTNOTES_XML,
) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("_rels/.rels", ROOT_RELS)
        zf.writestr("word/document.xml", document)
        if header is not None:
            zf.writestr("word/header1.xml", header)
        if footnotes is not None:
            zf.writestr("word/footnotes.xml", footnotes)
    return path


def _read_part(path: Path, part: str) -> bytes:
    with zipfile.ZipFile(path) as zf:
        return zf.read(part)


def _all_para_ids(root: etree._Element) -> list[str]:
    return [p.get(f"{{{W14_NS}}}paraId") for p in root.iter(f"{{{W_NS}}}p")]


def _op(
    op_id: str,
    phase: str,
    kind: str,
    target: str = "p:1",
    owner: str = "owner-a",
    changes_structure: bool = False,
    **params,
) -> FixOperation:
    return FixOperation(
        op_id=op_id,
        phase=phase,
        kind=kind,
        target=target,
        owner=owner,
        params=params,
        changes_structure=changes_structure,
    )


def test_phase_registry_order_engine_and_structure_whitelist():
    assert list(PHASE_REGISTRY) == list(PHASES)
    orders = [PHASE_REGISTRY[phase].order for phase in PHASES]
    assert orders == sorted(orders) == list(range(len(PHASES)))
    assert PHASE_REGISTRY["S0a"].engine == "ooxml"
    assert PHASE_REGISTRY["S7"].engine == "ooxml"
    for phase in ("S0b", "S1", "S2", "S3", "S4", "S5", "S6"):
        assert PHASE_REGISTRY[phase].engine == "com"
    for phase in PHASES:
        assert PHASE_REGISTRY[phase].allow_changes_structure is (phase in {"S1", "S5"})

    cover_op = _op("o1", "S1", "cover_merge", target="section:1")
    cover_op.changes_structure = True
    caption_op = _op("o3", "S5", "caption", target="caption:1")
    caption_op.changes_structure = True
    assert cover_op.changes_structure is True
    assert caption_op.changes_structure is True

    with pytest.raises(ValidationError):
        _op("bad1", "S2", "style_define", target="Normal", changes_structure=True)
    with pytest.raises(ValidationError):
        _op("bad2", "S3", "paragraph_format", target="p:1", changes_structure=True)
    with pytest.raises(ValidationError):
        _op("bad3", "S4", "page_number", target="section:1", changes_structure=True)
    with pytest.raises(ValidationError):
        _op("bad4", "S6", "update_fields", target="document", changes_structure=True)
    with pytest.raises(ValidationError):
        _op("bad5", "S7", "postfill_run_font", target="*", changes_structure=True)
    with pytest.raises(FormatterError) as exc_info:
        compile_fix_plan(
            [
                {
                    "op_id": "bad6",
                    "phase": "S3",
                    "kind": "paragraph_format",
                    "target": "p:1",
                    "owner": "owner-a",
                    "changes_structure": True,
                }
            ],
            before_sha256="a" * 64,
            spec_sha256="b" * 64,
        )
    assert exc_info.value.code == "INVALID_INPUT"

    with pytest.raises(ValidationError):
        FixOperation(
            op_id="bad7",
            phase="S2",
            kind="not_a_real_kind",
            target="Normal",
            owner="owner-a",
        )
    assert "style_define" in OPERATION_KINDS


def test_owner_conflict_same_leaf_and_static_seq():
    conflict_ops = [
        _op("a", "S3", "paragraph_format", target="p:1", owner="owner-a", attr="jc", alignment="left"),
        _op("b", "S3", "paragraph_format", target="p:1", owner="owner-b", attr="jc", alignment="center"),
    ]
    with pytest.raises(FormatterError) as exc_info:
        compile_fix_plan(conflict_ops, before_sha256="a" * 64, spec_sha256="b" * 64)
    assert exc_info.value.code == "OWNER_CONFLICT"
    assert exc_info.value.exit_code == 3
    assert exc_info.value.details["target"] == "p:1"
    assert exc_info.value.details["attr"] == "jc"
    assert exc_info.value.details["owners"] == ["owner-a", "owner-b"]

    independent_ops = [
        _op("a", "S3", "paragraph_format", target="p:1", owner="owner-a", attr="jc", alignment="left"),
        _op("b", "S3", "paragraph_format", target="p:1", owner="owner-b", attr="keepNext", keep_next=True),
    ]
    plan = compile_fix_plan(independent_ops, before_sha256="a" * 64, spec_sha256="b" * 64)
    assert len(plan.operations) == 2

    numbering_ops = [
        _op("s", "S5", "static_numbering", target="caption:1", owner="owner-a"),
        _op("q", "S5", "caption_seq", target="caption:1", owner="owner-b"),
    ]
    with pytest.raises(FormatterError) as exc_info:
        compile_fix_plan(numbering_ops, before_sha256="a" * 64, spec_sha256="b" * 64)
    assert exc_info.value.code == "OWNER_CONFLICT"
    assert exc_info.value.details["reason"] == "static_numbering_vs_seq"


def test_fix_plan_v2_deterministic_hash_and_validation():
    ops = [
        _op("z", "S3", "paragraph_format", target="p:2", owner="owner-b", alignment="center"),
        _op("a", "S2", "style_define", target="Normal", owner="owner-a", font="Arial", size_pt=12),
        _op("m", "S7", "postfill_run_font", target="*", owner="owner-a", font="Times New Roman"),
    ]
    plan1 = compile_fix_plan(ops, before_sha256="A" * 64, spec_sha256="B" * 64)
    plan2 = compile_fix_plan(list(reversed(ops)), before_sha256="a" * 64, spec_sha256="b" * 64)
    assert plan1.schema_version == "wp.docx-fix-plan/2"
    assert plan1.before_sha256 == "a" * 64
    assert re.fullmatch(r"[0-9a-f]{64}", plan1.plan_hash)
    assert plan1.plan_hash == plan2.plan_hash
    assert plan1.plan_hash == compute_plan_hash(plan1)
    assert [op.op_id for op in plan1.operations] == ["a", "z", "m"]
    assert [PHASE_REGISTRY[op.phase].order for op in plan1.operations] == sorted(
        PHASE_REGISTRY[op.phase].order for op in plan1.operations
    )
    assert plan1.owner_map == plan2.owner_map

    changed = [
        _op("z", "S3", "paragraph_format", target="p:2", owner="owner-b", alignment="right"),
        ops[1],
    ]
    plan3 = compile_fix_plan(changed, before_sha256="a" * 64, spec_sha256="b" * 64)
    assert plan3.plan_hash != plan1.plan_hash

    with pytest.raises(ValidationError):
        FixPlanV2(
            before_sha256="a" * 64,
            spec_sha256="b" * 64,
            operations=[],
            unexpected=True,
        )
    with pytest.raises(ValidationError):
        FixPlanV2(
            schema_version="wp.docx-fix-plan/1",
            before_sha256="a" * 64,
            spec_sha256="b" * 64,
            operations=[],
        )


def test_s0a_preflight_valid_and_rejects_unsafe_or_missing(tmp_path):
    valid = _write_docx(tmp_path / "valid.docx")
    stats = run_s0a_preflight(valid)
    assert stats["story_count"] == 3
    assert stats.stories["word/document.xml"] == 2
    assert stats.stories["word/header1.xml"] == 1
    assert stats.stories["word/footnotes.xml"] == 1
    assert stats.paragraph_count == 4

    missing = tmp_path / "missing.docx"
    with zipfile.ZipFile(missing, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
    with pytest.raises(FormatterError) as exc_info:
        run_s0a_preflight(missing)
    assert exc_info.value.code == "INVALID_INPUT"

    traversal = tmp_path / "traversal.docx"
    with zipfile.ZipFile(traversal, "w") as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", DOCUMENT_XML)
        zf.writestr("../evil.txt", "evil")
    with pytest.raises(FormatterError) as exc_info:
        run_s0a_preflight(traversal)
    assert exc_info.value.code == "INVALID_INPUT"

    not_zip = tmp_path / "broken.docx"
    not_zip.write_bytes(b"not a zip")
    with pytest.raises(FormatterError) as exc_info:
        run_s0a_preflight(not_zip)
    assert exc_info.value.code == "INVALID_INPUT"


def test_ensure_para_ids_all_stories_valid_unique_and_namespace(tmp_path):
    path = _write_docx(tmp_path / "seed.docx")
    seeded = ensure_para_ids(path)
    assert seeded == 3

    ids: list[str] = []
    for part in ("word/document.xml", "word/header1.xml", "word/footnotes.xml"):
        raw = _read_part(path, part)
        root = etree.fromstring(raw)
        assert root.nsmap.get("w14") == W14_NS
        assert root.nsmap.get("mc") == MC_NS
        assert b'xmlns:w14="' in raw
        ignorable = root.get(f"{{{MC_NS}}}Ignorable", "")
        assert "w14" in ignorable.split()
        part_ids = _all_para_ids(root)
        assert all(pid is not None for pid in part_ids)
        for pid in part_ids:
            assert re.fullmatch(r"[0-9A-F]{8}", pid)
            assert pid not in {"00000000", "FFFFFFFF"}
            ids.append(pid)

    assert len(ids) == len(set(ids))
    assert "1A2B3C4D" in ids
    # 第二次调用保持幂等。
    assert ensure_para_ids(path) == 0


def test_s7_postfill_run_font_hyperlink_and_footnote_numfmt(tmp_path):
    path = _write_docx(tmp_path / "s7.docx")
    ops = [
        _op(
            "font1",
            "S7",
            "postfill_run_font",
            target="*",
            owner="owner-font",
            font="Times New Roman",
            size_pt=12,
            eastAsia="SimSun",
        ),
        _op(
            "link1",
            "S7",
            "postfill_hyperlink_style",
            target="*",
            owner="owner-link",
            style_id="Hyperlink",
        ),
        _op(
            "fn1",
            "S7",
            "postfill_footnote_numfmt",
            target="footnotes",
            owner="owner-fn",
            numFmt="decimalEnclosedCircle",
        ),
    ]
    result = run_s7_postfill(path, ops)
    assert result.validated is True
    assert result.applied == 3
    assert result.applied_by_kind == {
        "postfill_footnote_numfmt": 1,
        "postfill_hyperlink_style": 1,
        "postfill_run_font": 1,
    }
    assert re.fullmatch(r"[0-9a-f]{64}", result.output_sha256)

    doc_root = etree.fromstring(_read_part(path, "word/document.xml"))
    ns = {"w": W_NS}
    runs = doc_root.xpath("//w:r", namespaces=ns)
    assert len(runs) == 3
    for run in runs:
        rfonts = run.find(f"{{{W_NS}}}rPr/{{{W_NS}}}rFonts")
        assert rfonts is not None
        assert rfonts.get(f"{{{W_NS}}}ascii") == "Times New Roman"
        assert rfonts.get(f"{{{W_NS}}}eastAsia") == "SimSun"
        sz = run.find(f"{{{W_NS}}}rPr/{{{W_NS}}}sz")
        assert sz is not None and sz.get(f"{{{W_NS}}}val") == "24"
    hyperlink_run = doc_root.xpath("//w:hyperlink/w:r", namespaces=ns)[0]
    rstyle = hyperlink_run.find(f"{{{W_NS}}}rPr/{{{W_NS}}}rStyle")
    assert rstyle is not None and rstyle.get(f"{{{W_NS}}}val") == "Hyperlink"

    fn_root = etree.fromstring(_read_part(path, "word/footnotes.xml"))
    num_fmt = fn_root.find(f"{{{W_NS}}}footnotePr/{{{W_NS}}}numFmt")
    assert num_fmt is not None and num_fmt.get(f"{{{W_NS}}}val") == "decimalEnclosedCircle"
    assert len(doc_root.xpath("//w:p", namespaces=ns)) == 2

    with pytest.raises(FormatterError) as exc_info:
        run_s7_postfill(path, [_op("x", "S3", "paragraph_format", target="p:1")])
    assert exc_info.value.code == "INVALID_INPUT"
