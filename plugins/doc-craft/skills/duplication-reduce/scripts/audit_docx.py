# -*- coding: utf-8 -*-
"""审计 DOCX 改写前后的结构完整性，并列出发生文本变化的绝对段落下标。

用法：
  python audit_docx.py original.docx rewritten.docx [--json audit.json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

from docx import Document


def geometry(doc) -> list[dict]:
    out = []
    for s in doc.sections:
        out.append({
            "page_width": int(s.page_width) if s.page_width is not None else None,
            "page_height": int(s.page_height) if s.page_height is not None else None,
            "left_margin": int(s.left_margin) if s.left_margin is not None else None,
            "right_margin": int(s.right_margin) if s.right_margin is not None else None,
            "top_margin": int(s.top_margin) if s.top_margin is not None else None,
            "bottom_margin": int(s.bottom_margin) if s.bottom_margin is not None else None,
        })
    return out


def table_signature(doc) -> list[dict]:
    out = []
    for ti, t in enumerate(doc.tables):
        cells = [c.text for row in t.rows for c in row.cells]
        out.append({
            "table_index": ti,
            "rows": len(t.rows),
            "cols": len(t.columns),
            "cells_sha256": hashlib.sha256("\x1f".join(cells).encode("utf-8")).hexdigest(),
        })
    return out


def media_files(path: Path) -> list[str]:
    with zipfile.ZipFile(path) as z:
        return sorted(n for n in z.namelist() if n.startswith("word/media/"))


def inspect(path: Path) -> dict:
    doc = Document(str(path))
    return {
        "path": str(path.resolve()),
        "paragraphs": len(doc.paragraphs),
        "nonempty_paragraphs": sum(1 for p in doc.paragraphs if p.text.strip()),
        "tables": table_signature(doc),
        "inline_shapes": len(doc.inline_shapes),
        "sections": geometry(doc),
        "styles": len(doc.styles),
        "media": media_files(path),
    }


def structural_view(info: dict) -> dict:
    return {k: v for k, v in info.items() if k != "path"}


def main() -> int:
    ap = argparse.ArgumentParser(description="DOCX 改写前后完整性审计")
    ap.add_argument("original", type=Path)
    ap.add_argument("rewritten", type=Path)
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args()

    a = inspect(args.original)
    b = inspect(args.rewritten)
    da, db = Document(str(args.original)), Document(str(args.rewritten))
    if len(da.paragraphs) != len(db.paragraphs):
        print("段落数不同，无法逐段比较", file=sys.stderr)
        return 2
    changed = []
    for i, (x, y) in enumerate(zip(da.paragraphs, db.paragraphs)):
        if x.text != y.text:
            changed.append({"paragraph_index": i, "old_chars": len(x.text), "new_chars": len(y.text),
                            "old_preview": x.text[:42], "new_preview": y.text[:42]})

    checks = {
        "paragraph_count_equal": a["paragraphs"] == b["paragraphs"],
        "nonempty_paragraph_count_equal": a["nonempty_paragraphs"] == b["nonempty_paragraphs"],
        "table_structure_and_text_equal": a["tables"] == b["tables"],
        "inline_shape_count_equal": a["inline_shapes"] == b["inline_shapes"],
        "section_geometry_equal": a["sections"] == b["sections"],
        "style_count_equal": a["styles"] == b["styles"],
        "media_files_equal": a["media"] == b["media"],
    }
    ok = all(checks.values())
    report = {"ok": ok, "checks": checks, "original": a, "rewritten": b, "changed_paragraphs": changed}

    print(f"完整性审计：{'通过' if ok else '未通过'}  {args.original.name} → {args.rewritten.name}")
    for k, v in checks.items():
        print(f"  [{'OK' if v else 'DIFF'}] {k}")
    print(f"段落 {a['paragraphs']} → {b['paragraphs']}；非空 {a['nonempty_paragraphs']} → {b['nonempty_paragraphs']}；表格 {len(a['tables'])} → {len(b['tables'])}；内嵌图形 {a['inline_shapes']} → {b['inline_shapes']}；样式 {a['styles']} → {b['styles']}")
    print(f"文字变化段落 {len(changed)} 个：{[x['paragraph_index'] for x in changed]}")
    if args.json:
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"JSON -> {args.json}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
