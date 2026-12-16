# -*- coding: utf-8 -*-
"""把改写稿回写到 docx（三索引空间正确换算）。

本项目的三种索引口径：
  1. full-block  ：thesis_blocks.json 的全量序号（含 Heading / TABLE）——dump_range.py 打印的、改写稿用的
  2. p-only      ：仅 kind=="p" 的序号
  3. doc-paragraph：doc.paragraphs 的绝对序号（含空段）

换算链：full-block --(查 p 序)--> p-only --(查非空段表)--> doc-paragraph
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from docx import Document


def build_maps(blocks: list[dict], doc) -> tuple[dict[int, int], list[int]]:
    """返回 (full_block→doc-paragraph, 非空段绝对索引表)。"""
    nonempty = [i for i, p in enumerate(doc.paragraphs) if p.text.strip()]
    p_positions = [i for i, b in enumerate(blocks) if b["kind"] == "p"]
    mapping = {}
    for j, full_i in enumerate(p_positions):
        if j < len(nonempty):
            mapping[full_i] = nonempty[j]
    return mapping, nonempty


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("rewrites")
    ap.add_argument("out")
    ap.add_argument("--blocks", required=True, help="full-block 索引清单 JSON（extract_docx.py 产出）")
    args = ap.parse_args(argv)

    src, out = Path(args.src), Path(args.out)
    if src.resolve() == out.resolve():
        print("输出不能覆盖原文件", file=sys.stderr)
        return 2

    blocks = json.load(open(args.blocks, encoding="utf-8"))
    rw = {int(k): v for k, v in json.load(open(args.rewrites, encoding="utf-8")).items()}

    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, out)
    doc = Document(str(out))

    mapping, nonempty = build_maps(blocks, doc)
    print(f"full-block {len(blocks)}  p 段 {len(mapping)}  非空段 {len(nonempty)}  总段 {len(doc.paragraphs)}")

    done, missed, sample = 0, [], []
    for k in sorted(rw):
        idx = mapping.get(k)
        if idx is None:
            missed.append((k, "非 p 段或越界"))
            continue
        p = doc.paragraphs[idx]
        old = p.text
        if not p.runs:
            missed.append((k, "无 run"))
            continue
        p.runs[0].text = rw[k]
        for r in p.runs[1:]:
            r.text = ""
        done += 1
        if len(sample) < 4:
            sample.append((k, idx, old[:24], rw[k][:24]))

    doc.save(str(out))
    print(f"\n已改写 {done} 段 → {out}")
    for k, idx, o, n in sample:
        print(f"  blocks[{k}] → para[{idx}]")
        print(f"    旧: {o}…")
        print(f"    新: {n}…")
    if missed:
        print(f"跳过 {len(missed)} 段: {missed[:8]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
