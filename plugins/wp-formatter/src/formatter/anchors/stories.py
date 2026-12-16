"""OOXML story 与容器感知的段落遍历。

文本框是独立 story；宿主段落只保留一个对象占位，绝不递归混入文本框段落。
"""
from __future__ import annotations

import hashlib
import posixpath
import re
from dataclasses import dataclass, replace
from typing import Any, Iterator

from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14_NS = "http://schemas.microsoft.com/office/word/2010/wordml"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
W_P = f"{{{W_NS}}}p"
W_T = f"{{{W_NS}}}t"
W14_PARA_ID = f"{{{W14_NS}}}paraId"
W_TXBX_CONTENT = f"{{{W_NS}}}txbxContent"
W_INS = f"{{{W_NS}}}ins"
W_DEL = f"{{{W_NS}}}del"
W_DEL_TEXT = f"{{{W_NS}}}delText"
OBJECT_TAGS = (f"{{{M_NS}}}oMath", f"{{{W_NS}}}drawing", f"{{{W_NS}}}object")
RSID_RE = re.compile(r"^\{[^}]+}rsid[A-Za-z0-9]*$")
STORY_PART_RE = re.compile(r"^word/(header\d+|footer\d+|footnotes|endnotes|comments)\.xml$")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def story_type_for_part(part: str) -> str:
    normalized = part.lstrip("/")
    if normalized == "word/document.xml":
        return "body"
    stem = posixpath.basename(normalized).removesuffix(".xml")
    for prefix, story in (("header", "header"), ("footer", "footer"),
                          ("footnote", "footnote"), ("endnote", "endnote"),
                          ("comment", "comment")):
        if stem.startswith(prefix):
            return story
    return "other"


def paragraph_style_id(element: etree._Element) -> str:
    ppr = element.find(f"{{{W_NS}}}pPr")
    style = ppr.find(f"{{{W_NS}}}pStyle") if ppr is not None else None
    return (style.get(f"{{{W_NS}}}val") or "") if style is not None else ""


def _canonical_object(element: etree._Element) -> bytes:
    clone = etree.fromstring(etree.tostring(element))
    for node in clone.iter():
        for attr in list(node.attrib):
            if RSID_RE.match(attr) or attr in {W14_PARA_ID, f"{{{W14_NS}}}textId"}:
                del node.attrib[attr]
    return etree.tostring(clone, method="c14n", exclusive=True, with_comments=False)


def _host_objects(element: etree._Element) -> list[etree._Element]:
    objects: list[etree._Element] = []
    for node in element.iter():
        # 文本框内对象属于 textbox story，不属于宿主段落。
        if any(ancestor.tag == W_TXBX_CONTENT for ancestor in node.iterancestors()):
            continue
        if node.tag in OBJECT_TAGS:
            objects.append(node)
    return objects


def object_fingerprint(element: etree._Element) -> dict[str, Any]:
    objects = _host_objects(element)
    return {
        "counts": {etree.QName(tag).localname: sum(1 for obj in objects if obj.tag == tag)
                   for tag in OBJECT_TAGS},
        "hashes": [sha256_bytes(_canonical_object(obj)) for obj in objects],
    }


@dataclass(frozen=True)
class ContainerPath:
    story: str
    part: str
    section_index: int = 0
    table_path: tuple[tuple[int, int, int], ...] = ()
    textbox_id: str | None = None

    @property
    def table_key(self) -> tuple[tuple[int, int, int], ...]:
        return self.table_path

    def compatible_with(self, other: "ContainerPath") -> bool:
        return (
            self.story == other.story
            and self.part == other.part
            and self.section_index == other.section_index
            and self.table_path == other.table_path
            and self.textbox_id == other.textbox_id
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "story": self.story,
            "part": self.part,
            "section_index": self.section_index,
            "table_path": [list(item) for item in self.table_path],
            "textbox_id": self.textbox_id,
        }


@dataclass
class ParagraphRecord:
    element: etree._Element
    container: ContainerPath
    para_index_in_container: int
    para_id: str | None
    style_id: str
    objects: dict[str, Any]

    @property
    def object_count(self) -> int:
        return len(self.objects["hashes"])

    @property
    def object_hashes(self) -> tuple[str, ...]:
        return tuple(self.objects["hashes"])

    def to_dict(self) -> dict[str, Any]:
        return {
            "container": self.container.to_dict(),
            "para_index_in_container": self.para_index_in_container,
            "para_id": self.para_id,
            "style_id": self.style_id,
            "objects": self.objects,
        }


class _WalkState:
    def __init__(self) -> None:
        self.section_index = 0
        self.textbox_count = 0
        self.paragraph_counts: dict[ContainerPath, int] = {}


def _section_after_paragraph(paragraph: etree._Element, state: _WalkState) -> bool:
    ppr = paragraph.find(f"{{{W_NS}}}pPr")
    return ppr is not None and ppr.find(f"{{{W_NS}}}sectPr") is not None


def _walk_children(
    parent: etree._Element,
    container: ContainerPath,
    state: _WalkState,
) -> Iterator[ParagraphRecord]:
    for child_position, child in enumerate(parent):
        if child.tag == W_P:
            index = state.paragraph_counts.get(container, 0)
            state.paragraph_counts[container] = index + 1
            yield ParagraphRecord(
                element=child,
                container=container,
                para_index_in_container=index,
                para_id=child.get(W14_PARA_ID),
                style_id=paragraph_style_id(child),
                objects=object_fingerprint(child),
            )
            # 文本框在宿主 p 内是独立 story，另行遍历。
            for nested in child.iter(W_TXBX_CONTENT):
                state.textbox_count += 1
                textbox_id = f"txbx_{state.textbox_count}"
                yield from _walk_children(
                    nested,
                    replace(container, story="textbox", table_path=(), textbox_id=textbox_id),
                    state,
                )
            if container.story == "body" and _section_after_paragraph(child, state):
                state.section_index += 1
        elif child.tag == f"{{{W_NS}}}tbl":
            table_index = sum(1 for sibling in list(parent)[:child_position] if sibling.tag == f"{{{W_NS}}}tbl")
            rows = child.findall(f"{{{W_NS}}}tr")
            for row_index, row in enumerate(rows):
                cells = row.findall(f"{{{W_NS}}}tc")
                for cell_index, cell in enumerate(cells):
                    cell_container = replace(
                        container,
                        table_path=(*container.table_path, (table_index, row_index, cell_index)),
                    )
                    yield from _walk_children(cell, cell_container, state)
        else:
            # sdt/customXml 等透明容器继续向下，仍保持同一容器路径。
            yield from _walk_children(child, container, state)


def iter_story_paragraphs(root: etree._Element, part: str) -> Iterator[ParagraphRecord]:
    """按 DOM 顺序枚举段落，严格保留 story、节和嵌套表格路径。"""
    if root.tag == W_P:
        roots = [root]
    else:
        roots = list(root)
    state = _WalkState()
    container = ContainerPath(story=story_type_for_part(part), part=part)
    for child in roots:
        if child.tag in {W_P, f"{{{W_NS}}}tbl"}:
            yield from _walk_children(child, container, state)
        elif child.tag == W_TXBX_CONTENT:
            state.textbox_count += 1
            yield from _walk_children(
                child,
                replace(container, story="textbox", table_path=(), textbox_id=f"txbx_{state.textbox_count}"),
                state,
            )
        else:
            yield from _walk_children(child, container, state)


__all__ = [
    "ContainerPath", "OBJECT_TAGS", "ParagraphRecord", "W14_PARA_ID", "W_DEL_TEXT",
    "W_INS", "W_P", "W_T", "W_TXBX_CONTENT", "iter_story_paragraphs",
    "object_fingerprint", "paragraph_style_id", "sha256_bytes", "story_type_for_part",
]
