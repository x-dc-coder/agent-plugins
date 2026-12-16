"""测试用最小 OOXML 文档构造器。"""
from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
W15 = "http://schemas.microsoft.com/office/word/2012/wordml"
W16CID = "http://schemas.microsoft.com/office/word/2016/wordml/cid"
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
XML = "http://www.w3.org/XML/1998/namespace"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def w(local: str) -> str:
    return f"{{{W}}}{local}"


def paragraph(text: str, para_id: str | None = None, style: str | None = None) -> etree._Element:
    node = etree.Element(w("p"))
    if para_id or style:
        ppr = etree.SubElement(node, w("pPr"))
        if style:
            etree.SubElement(ppr, w("pStyle")).set(w("val"), style)
        if para_id:
            node.set(f"{{{W14}}}paraId", para_id)
    run = etree.SubElement(node, w("r"))
    etree.SubElement(run, w("t")).text = text
    return node


def object_paragraph(prefix: str, suffix: str, para_id: str, value: str = "x", kind: str = "math") -> etree._Element:
    node = paragraph(prefix, para_id)
    run = etree.SubElement(node, w("r"))
    if kind == "math":
        math = etree.SubElement(run, f"{{{M}}}oMath")
        math_run = etree.SubElement(math, f"{{{M}}}r")
        etree.SubElement(math_run, f"{{{M}}}t").text = value
    else:
        drawing = etree.SubElement(run, w("drawing"))
        inline = etree.SubElement(drawing, f"{{{WP}}}inline")
        etree.SubElement(inline, f"{{{WP}}}extent").set("cx", "100")
        etree.SubElement(inline, f"{{{WP}}}docPr").set("id", "1")
        graphic = etree.SubElement(inline, f"{{{WP}}}graphic")
        data = etree.SubElement(graphic, f"{{{WP}}}graphicData")
        data.set("uri", "urn:test")
        etree.SubElement(data, w("tbl"))
    etree.SubElement(node, w("r"))
    node[-1].append(etree.Element(w("t")))
    node[-1][0].text = suffix
    return node


def textbox_paragraph(host_id: str, text: str, textbox_para_id: str) -> etree._Element:
    node = paragraph("Host", host_id)
    run = etree.SubElement(node, w("r"))
    drawing = etree.SubElement(run, w("drawing"))
    inline = etree.SubElement(drawing, f"{{{WP}}}inline")
    content = etree.SubElement(inline, w("txbxContent"))
    content.append(paragraph(text, textbox_para_id, "TextBox"))
    return node


def revised_paragraph(text: str, para_id: str) -> etree._Element:
    node = etree.Element(w("p"))
    node.set(f"{{{W14}}}paraId", para_id)
    deleted = etree.SubElement(node, w("del"))
    run = etree.SubElement(deleted, w("r"))
    etree.SubElement(run, w("delText")).text = text
    inserted = etree.SubElement(node, w("ins"))
    run = etree.SubElement(inserted, w("r"))
    etree.SubElement(run, w("t")).text = text + "!"
    return node


def _add_markers(node: etree._Element, text: str, start: int, end: int, comment_id: str) -> None:
    run = node.find(w("r"))
    if run is None:
        return
    position = node.index(run)
    before = paragraph("").find(w("r"))
    node.remove(run)
    if start:
        left = etree.Element(w("r"))
        etree.SubElement(left, w("t")).text = text[:start]
        node.insert(position, left)
        position += 1
    marker = etree.Element(w("commentRangeStart"))
    marker.set(w("id"), comment_id)
    node.insert(position, marker)
    position += 1
    middle = etree.Element(w("r"))
    etree.SubElement(middle, w("t")).text = text[start:end]
    node.insert(position, middle)
    position += 1
    marker = etree.Element(w("commentRangeEnd"))
    marker.set(w("id"), comment_id)
    node.insert(position, marker)
    position += 1
    if end < len(text):
        right = etree.Element(w("r"))
        etree.SubElement(right, w("t")).text = text[end:]
        node.insert(position, right)
        position += 1
    reference_run = etree.Element(w("r"))
    etree.SubElement(reference_run, w("rPr")).append(etree.Element(w("rStyle")))
    reference_run[0][0].set(w("val"), "CommentReference")
    etree.SubElement(reference_run, w("commentReference")).set(w("id"), comment_id)
    node.insert(position, reference_run)


def commented_paragraph(
    text: str, start: int, end: int, comment_id: str = "0", para_id: str | None = None,
    style: str | None = None, *, reference: bool = True, crossed: bool = False,
) -> etree._Element:
    node = paragraph(text, para_id, style)
    if crossed:
        # 逆序：end 标记位于 start 标记之前。
        run = node.find(w("r"))
        node.remove(run)
        for marker_name in ("commentRangeEnd", "commentRangeStart"):
            marker = etree.Element(w(marker_name))
            marker.set(w("id"), comment_id)
            node.append(marker)
        node.append(run)
        reference_run = etree.Element(w("r"))
        etree.SubElement(reference_run, w("commentReference")).set(w("id"), comment_id)
        node.append(reference_run)
    else:
        _add_markers(node, text, start, end, comment_id)
    if not reference:
        for marker in list(node.iter(w("commentReference"))):
            marker.getparent().remove(marker)
    return node


def surround_with_comment(node: etree._Element, comment_id: str = "0") -> etree._Element:
    start = etree.Element(w("commentRangeStart"))
    start.set(w("id"), comment_id)
    end = etree.Element(w("commentRangeEnd"))
    end.set(w("id"), comment_id)
    node.insert(0, start)
    node.append(end)
    run = etree.SubElement(node, w("r"))
    etree.SubElement(run, w("commentReference")).set(w("id"), comment_id)
    return node


def make_docx(
    path: str | Path,
    body: list[etree._Element],
    *,
    comments: list[dict[str, Any]] | None = None,
    extended: list[dict[str, Any]] | None = None,
    comments_ids: list[dict[str, Any]] | None = None,
    extra_parts: dict[str, bytes] | None = None,
) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    document = etree.Element(w("document"), nsmap={"w": W, "w14": W14})
    document_body = etree.SubElement(document, w("body"))
    document_body.extend(body)
    sect = etree.SubElement(document_body, w("sectPr"))
    parts: dict[str, bytes] = {
        "word/document.xml": etree.tostring(document, xml_declaration=True, encoding="UTF-8", standalone=True),
        "[Content_Types].xml": f'''<?xml version="1.0" encoding="UTF-8"?><Types xmlns="{CT}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'''.encode(),
        "_rels/.rels": f'''<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{REL}"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>'''.encode(),
    }
    if comments:
        root = etree.Element(w("comments"), nsmap={"w": W, "w16cid": W16CID})
        for item in comments:
            comment = etree.SubElement(root, w("comment"))
            comment.set(w("id"), str(item.get("id", 0)))
            comment.set(w("author"), item.get("author", "Reviewer"))
            comment.set(w("date"), item.get("date", "2026-12-14T00:00:00Z"))
            if item.get("durable_id"):
                comment.set(f"{{{W16CID}}}durableId", item["durable_id"])
            comment.append(paragraph(item.get("body", "replace old with new")))
        parts["word/comments.xml"] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    if extended:
        root = etree.Element(f"{{{W15}}}commentsEx", nsmap={"w15": W15})
        for item in extended:
            node = etree.SubElement(root, f"{{{W15}}}commentEx")
            node.set(f"{{{W15}}}paraId", item["para_id"])
            if item.get("parent") is not None:
                node.set(f"{{{W15}}}paraIdParent", item["parent"])
            if item.get("done") is not None:
                node.set(f"{{{W15}}}done", item["done"])
        parts["word/commentsExtended.xml"] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    if comments_ids:
        root = etree.Element(f"{{{W16CID}}}commentsIds", nsmap={"w16cid": W16CID, "w15": W15})
        for item in comments_ids:
            node = etree.SubElement(root, f"{{{W16CID}}}commentId")
            node.set(f"{{{W16CID}}}durableId", item["durable_id"])
            node.set(f"{{{W15}}}paraId", item["para_id"])
        parts["word/commentsIds.xml"] = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    parts.update(extra_parts or {})
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return target
