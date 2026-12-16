# -*- coding: utf-8 -*-
"""收尾批次：按 docx 绝对段落索引直接改写剩余的残余高风险段。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from docx import Document


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("docx")
    ap.add_argument("patch", help="json: {绝对段落索引: 新文本}")
    args = ap.parse_args(argv)

    patch = {int(k): v for k, v in json.load(open(args.patch, encoding="utf-8")).items()}
    doc = Document(args.docx)

    done, missed = 0, []
    for i in sorted(patch):
        if i >= len(doc.paragraphs):
            missed.append((i, "越界")); continue
        p = doc.paragraphs[i]
        if not p.runs:
            missed.append((i, "无 run")); continue
        p.runs[0].text = patch[i]
        for r in p.runs[1:]:
            r.text = ""
        done += 1

    doc.save(args.docx)
    print(f"就地改写 {done} 段，跳过 {missed if missed else '无'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
