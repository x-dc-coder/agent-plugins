from __future__ import annotations

import pytest
from lxml import etree

from docx_samples import (
    W,
    commented_paragraph,
    make_docx,
    object_paragraph,
    paragraph,
    revised_paragraph,
    surround_with_comment,
    textbox_paragraph,
)
from formatter.anchors import (
    AnchorLocator,
    baseline_text,
    inspect_xml_snapshot,
    locate_comments,
    paragraph_texts,
    parse_comment_bundle,
    read_docx_parts,
)
from formatter.anchors.locate import document_paragraphs

pytestmark = pytest.mark.anchors


def _nested_table() -> etree._Element:
    table = etree.Element(f"{{{W}}}tbl")
    row = etree.SubElement(table, f"{{{W}}}tr")
    cell = etree.SubElement(row, f"{{{W}}}tc")
    cell.append(paragraph("outer", "p_outer"))
    nested = etree.SubElement(cell, f"{{{W}}}tbl")
    nested_row = etree.SubElement(nested, f"{{{W}}}tr")
    nested_cell = etree.SubElement(nested_row, f"{{{W}}}tc")
    nested_cell.append(paragraph("nested", "p_nested", "Cell"))
    return table


def test_structured_containers_and_textbox_story(tmp_path):
    docx = make_docx(tmp_path / "containers.docx", [
        paragraph("body", "p_body"), _nested_table(), textbox_paragraph("p_host", "inside", "p_box"),
    ])
    records = document_paragraphs(docx)
    by_id = {record.para_id: record for record in records}
    assert by_id["p_body"].container.story == "body"
    assert by_id["p_body"].container.table_path == ()
    assert by_id["p_outer"].container.table_path == ((0, 0, 0),)
    assert by_id["p_nested"].container.table_path == ((0, 0, 0), (0, 0, 0))
    assert by_id["p_box"].container.story == "textbox"
    assert by_id["p_box"].container.textbox_id == "txbx_1"
    assert by_id["p_host"].container.story == "body"
    assert by_id["p_host"].container.table_path == ()
    assert baseline_text(by_id["p_host"].element) == "Host\ufffc"
    assert baseline_text(by_id["p_box"].element) == "inside"
    assert by_id["p_host"].object_count == 1
    snapshot = inspect_xml_snapshot(docx)
    assert len(snapshot.anchors) == len(records) == 5
    assert {anchor.story_type for anchor in snapshot.anchors} == {"body", "textbox"}
    assert all(anchor.container is not None for anchor in snapshot.anchors)


def test_eighteen_revision_paragraphs_match_baseline_18_of_18(tmp_path):
    base_body = [paragraph(f"Paragraph number {index}", f"base_{index}") for index in range(18)]
    review_body = [
        surround_with_comment(revised_paragraph(f"Paragraph number {index}", f"base_{index}"), str(index))
        for index in range(18)
    ]
    comments = [{"id": index, "body": "review text"} for index in range(18)]
    base = make_docx(tmp_path / "base18.docx", base_body)
    review = make_docx(tmp_path / "review18.docx", review_body, comments=comments)
    review_records = document_paragraphs(review)
    base_texts = [baseline_text(record.element) for record in document_paragraphs(base)]
    assert [baseline_text(record.element) for record in review_records] == base_texts
    results = locate_comments(base, review, review_id="rv_probe")
    assert len(results) == 18
    assert sum(result.tier == "L1" for result in results) == 18
    assert f"{sum(result.ok for result in results)}/18 (100.0%)" == "18/18 (100.0%)"


def test_l2a_unique_interval_mapping(tmp_path):
    base = make_docx(tmp_path / "base-l2a.docx", [paragraph("hello world", "p1")])
    review = make_docx(
        tmp_path / "review-l2a.docx", [commented_paragraph("hello brave world", 12, 17, para_id="p1")],
        comments=[{"id": 0, "body": "replace world with earth"}],
    )
    result = locate_comments(base, review)[0]
    assert result.tier == "L2a" and result.ok
    assert result.located_range.start.char_offset == 6
    assert result.located_range.selected_text == "world"


def test_l2b_context_sixgram_unique_without_para_id(tmp_path):
    base = make_docx(tmp_path / "base-l2b.docx", [paragraph("unique context around target", "p1")])
    text = "unique context around target"
    review = make_docx(
        tmp_path / "review-l2b.docx", [commented_paragraph(text, text.index("target"), len(text))],
        comments=[{"id": 0, "body": "review"}],
    )
    result = locate_comments(base, review)[0]
    assert result.tier == "L2b" and result.ok
    assert result.paragraph.para_id == "p1"


def _table_with_paragraph(text: str, para_id: str) -> etree._Element:
    table = etree.Element(f"{{{W}}}tbl")
    row = etree.SubElement(table, f"{{{W}}}tr")
    cell = etree.SubElement(row, f"{{{W}}}tc")
    cell.append(paragraph(text, para_id))
    return table


@pytest.mark.parametrize("container_kind", ["table", "textbox"])
def test_l2b_rejects_unique_sixgram_in_incompatible_container(tmp_path, container_kind):
    text = "unique context around target"
    foreign = (
        _table_with_paragraph(text, "p_cell")
        if container_kind == "table"
        else textbox_paragraph("p_host", text, "p_box")
    )
    base = make_docx(
        tmp_path / f"base-foreign-{container_kind}.docx",
        [paragraph("甲甲甲甲 乙乙乙乙 丙丙丙丙", "p_body"), foreign],
    )
    review = make_docx(
        tmp_path / f"review-foreign-{container_kind}.docx",
        [commented_paragraph(text, text.index("target"), len(text))],
        comments=[{"id": 0, "body": "review"}],
    )
    result = locate_comments(base, review)[0]
    assert result.tier == "L4"
    assert not result.ok
    assert result.code == "UNLOCATED_COMMENT"


def test_l3_bidirectional_lcs_with_short_context(tmp_path):
    base = make_docx(tmp_path / "base-l3.docx", [paragraph("a x", "p1", "A"), paragraph("b x", "p2", "B")])
    review = make_docx(
        tmp_path / "review-l3.docx", [commented_paragraph("a x", 2, 3, style="A"), paragraph("b x", style="B")],
        comments=[{"id": 0, "body": "review"}],
    )
    result = locate_comments(base, review)[0]
    assert result.tier == "L3" and result.ok
    assert result.paragraph.para_id == "p1"


@pytest.mark.parametrize("case", ["duplicate", "crossed", "object_changed", "orphan"])
def test_golden_counterexamples_fail_closed(tmp_path, case):
    comments = [{"id": 0, "body": "review"}]
    if case == "duplicate":
        base = make_docx(tmp_path / "base-dup.docx", [paragraph("same sentence", "p1"), paragraph("same sentence", "p2")])
        review = make_docx(tmp_path / "review-dup.docx", [commented_paragraph("same sentence", 0, 4)], comments=comments)
        expected = "UNLOCATED_COMMENT"
    elif case == "crossed":
        base = make_docx(tmp_path / "base-cross.docx", [paragraph("hello world", "p1")])
        review = make_docx(tmp_path / "review-cross.docx", [commented_paragraph("hello world", 6, 11, para_id="p1", crossed=True)], comments=comments)
        expected = "range_crossed"
    elif case == "object_changed":
        base = make_docx(tmp_path / "base-obj.docx", [surround_with_comment(object_paragraph("pre", "post", "p1", "x"))])
        review = make_docx(tmp_path / "review-obj.docx", [surround_with_comment(object_paragraph("pre", "post", "p1", "y"))], comments=comments)
        expected = "OBJECT_CHANGED"
    else:
        base = make_docx(tmp_path / "base-orphan.docx", [paragraph("hello world", "p1")])
        review = make_docx(tmp_path / "review-orphan.docx", [paragraph("hello world", "p1")], comments=comments)
        expected = "ORPHAN_COMMENT"
    result = locate_comments(base, review)[0]
    assert result.tier == "L4"
    assert not result.ok
    assert result.code == expected


def test_comment_xml_durable_identity_threads_and_unknown_done(tmp_path):
    review = make_docx(
        tmp_path / "threads.docx",
        [commented_paragraph("hello", 0, 5, "0", "p1"), commented_paragraph("world", 0, 5, "1", "p2")],
        comments=[
            {"id": 0, "author": "A", "body": "first", "durable_id": "durable-0"},
            {"id": 1, "author": "B", "body": "second"},
        ],
        extended=[{"para_id": "comment-para-0"}, {"para_id": "comment-para-1", "parent": "comment-para-0", "done": "0"}],
        comments_ids=[
            {"durable_id": "durable-0", "para_id": "comment-para-0"},
            {"durable_id": "durable-1", "para_id": "comment-para-1"},
        ],
    )
    annotations = parse_comment_bundle(read_docx_parts(review))
    assert annotations[0].comment_key == "durable-0"
    assert annotations[0].word_done == "unknown"
    assert annotations[1].comment_key.startswith("B|")
    assert annotations[1].para_id_parent == "comment-para-0"
    assert annotations[1].thread_parent_key == "durable-0"


def test_tminus_and_accepted_text_object_placeholder(tmp_path):
    node = revised_paragraph("base", "p1")
    texts = paragraph_texts(node)
    assert texts.tminus == "base"
    assert texts.text == "base!"
    math = object_paragraph("a", "b", "p2", "x")
    assert baseline_text(math) == "a\ufffcb"
