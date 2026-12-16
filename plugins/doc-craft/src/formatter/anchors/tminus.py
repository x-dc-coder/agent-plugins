"""段落基线文本 T^-、接受态文本 T 与对象占位序列。"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Iterable

from lxml import etree

from formatter.anchors.stories import (
    OBJECT_TAGS,
    W_DEL_TEXT,
    W_INS,
    W_NS,
    W_P,
    W_T,
    W_TXBX_CONTENT,
    _canonical_object,
)

OBJECT_PLACEHOLDER = "\ufffc"


@dataclass(frozen=True)
class ParagraphTexts:
    baseline: str
    accepted: str

    @property
    def tminus(self) -> str:
        return self.baseline

    @property
    def text(self) -> str:
        return self.accepted


def _object_hash(element: etree._Element) -> str:
    return hashlib.sha256(_canonical_object(element)).hexdigest()


def _walk(node: etree._Element, *, baseline: bool) -> tuple[list[str], list[str]]:
    if node.tag == W_TXBX_CONTENT:
        return [], []
    if baseline and node.tag == W_INS:
        return [], []
    if not baseline and node.tag == f"{{{W_NS}}}del":
        return [], []
    if node.tag in OBJECT_TAGS:
        return [OBJECT_PLACEHOLDER], [_object_hash(node)]
    text_tag = W_DEL_TEXT if baseline else W_T
    if node.tag == text_tag:
        return [node.text or ""], []
    if baseline and node.tag == W_T:
        return [node.text or ""], []
    chunks: list[str] = []
    hashes: list[str] = []
    for child in node:
        child_chunks, child_hashes = _walk(child, baseline=baseline)
        chunks.extend(child_chunks)
        hashes.extend(child_hashes)
    return chunks, hashes


def paragraph_texts(paragraph: etree._Element) -> ParagraphTexts:
    baseline_chunks, hashes = _walk(paragraph, baseline=True)
    accepted_chunks, _ = _walk(paragraph, baseline=False)
    return ParagraphTexts("".join(baseline_chunks), "".join(accepted_chunks))


def baseline_text(paragraph: etree._Element) -> str:
    return paragraph_texts(paragraph).baseline


def accepted_text(paragraph: etree._Element) -> str:
    return paragraph_texts(paragraph).accepted


def object_hashes(paragraph: etree._Element) -> tuple[str, ...]:
    _, hashes = _walk(paragraph, baseline=True)
    return tuple(hashes)


def normalized_text(text: str) -> str:
    """指纹比较只折叠空白，不改变定位时使用的真实字符偏移。"""
    return " ".join(text.split())


def ngrams(text: str, size: int = 6) -> list[str]:
    if size <= 0:
        raise ValueError("ngram size 必须为正数")
    return [text[index:index + size] for index in range(max(0, len(text) - size + 1))]


__all__ = [
    "OBJECT_PLACEHOLDER", "ParagraphTexts", "accepted_text", "baseline_text",
    "ngrams", "normalized_text", "object_hashes", "paragraph_texts",
]
