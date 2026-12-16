# -*- coding: utf-8 -*-
"""按文档顺序抽取 DOCX 的段落/表格文本。

输出：
  <outdir>/full.txt     : 非空块按顺序拼成纯文本，可直接粘贴到 PaperYY 做同口径对照
  <outdir>/blocks.json  : 每个块的结构、绝对段落下标 paragraph_index、文本与输出行号

重要：后续 apply_rewrites.py 的键使用绝对段落下标（python-docx 的 doc.paragraphs 下标，
包括空段），不是这里的 block_index，也不是表格行号。
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph


def extract(src: Path, outdir: Path) -> dict:
    doc = Document(str(src))
    blocks: list[dict] = []
    lines: list[str] = []
    paragraph_index = 0
    table_index = 0

    for child in doc.element.body.iterchildren():
        if child.tag == qn("w:p"):
            para = Paragraph(child, doc)
            text = para.text
            block = {
                "block_index": len(blocks),
                "kind": "paragraph",
                "paragraph_index": paragraph_index,
                "style": para.style.name if para.style is not None else "",
                "text": text,
                "nonempty": bool(text.strip()),
                "runs": len(para.runs),
            }
            paragraph_index += 1
            if text.strip():
                block["output_line"] = len(lines)
                lines.append(text)
            blocks.append(block)
        elif child.tag == qn("w:tbl"):
            table = Table(child, doc)
            for row_index, row in enumerate(table.rows):
                text = " | ".join(cell.text for cell in row.cells)
                block = {
                    "block_index": len(blocks),
                    "kind": "table_row",
                    "table_index": table_index,
                    "row_index": row_index,
                    "text": text,
                    "nonempty": bool(text.strip()),
                }
                if text.strip():
                    block["output_line"] = len(lines)
                    lines.append(text)
                blocks.append(block)
            table_index += 1

    outdir.mkdir(parents=True, exist_ok=True)
    full_text = "\n".join(lines)
    (outdir / "full.txt").write_text(full_text, encoding="utf-8")
    meta = {
        "source": str(src.resolve()),
        "source_sha256": hashlib.sha256(src.read_bytes()).hexdigest(),
        "paragraph_count": len(doc.paragraphs),
        "table_count": len(doc.tables),
        "nonempty_paragraphs": sum(1 for p in doc.paragraphs if p.text.strip()),
        "output_lines": len(lines),
        "non_whitespace_chars": len("".join(full_text.split())),
        "blocks": blocks,
    }
    (outdir / "blocks.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def main() -> int:
    ap = argparse.ArgumentParser(description="抽取 DOCX 段落/表格文本及稳定索引")
    ap.add_argument("src", type=Path, help="输入 DOCX")
    ap.add_argument("outdir", type=Path, help="输出目录")
    args = ap.parse_args()
    meta = extract(args.src, args.outdir)
    print(f"OK  {meta['source']}")
    print(f"段落下标空间 {meta['paragraph_count']}（非空 {meta['nonempty_paragraphs']}），表格 {meta['table_count']} 个")
    print(f"输出文本行 {meta['output_lines']}，非空白字符 {meta['non_whitespace_chars']}")
    print(f"写入 {args.outdir / 'full.txt'} 与 {args.outdir / 'blocks.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
