#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""提取 docx 正文段落，输出为 txt（每段一行空行分隔）+ 段落索引 json。"""
import json
import sys
from pathlib import Path

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.oxml.ns import qn


def iter_block_items(parent):
    from docx.document import Document as _Doc
    if isinstance(parent, _Doc):
        parent_elm = parent.element.body
    else:
        parent_elm = parent._tc
    for child in parent_elm.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, parent)
        elif child.tag == qn("w:tbl"):
            yield Table(child, parent)


def main(src: str, outdir: str) -> int:
    doc = Document(src)
    blocks = []
    for b in iter_block_items(doc):
        if isinstance(b, Paragraph):
            t = b.text.strip()
            style = (b.style.name or "") if b.style is not None else ""
            if t:
                blocks.append({"kind": "p", "style": style, "text": t})
        else:
            rows = []
            for r in b.rows:
                cells = [c.text.strip().replace("\n", " ") for c in r.cells]
                if any(cells):
                    rows.append(cells)
            if rows:
                blocks.append({"kind": "table", "rows": rows})

    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    # 纯文本：段落之间空行，表格用 markdown
    lines = []
    for b in blocks:
        if b["kind"] == "p":
            lines.append(b["text"])
        else:
            for r in b["rows"]:
                lines.append("| " + " | ".join(r) + " |")
        lines.append("")
    (outdir / "thesis.txt").write_text("\n".join(lines), encoding="utf-8")

    (outdir / "thesis_blocks.json").write_text(
        json.dumps(blocks, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    paras = [b for b in blocks if b["kind"] == "p"]
    chars = sum(len(b["text"]) for b in paras)
    print(f"段落数 {len(paras)}  表格数 {len(blocks) - len(paras)}  正文总字数 {chars}")
    styles = {}
    for b in paras:
        styles[b["style"]] = styles.get(b["style"], 0) + 1
    print("样式分布:", json.dumps(styles, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
