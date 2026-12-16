# -*- coding: utf-8 -*-
"""解析保存下来的 PaperYY 查重报告 HTML（网页版/完整报告）。

支持平台保存的交互式报告 HTML。提取：
  - 总文字复制比、检测字数、重复字数、重复处数；
  - 标注区所有 data-grade=duplicate 的重复片段（保留平台标出的原文范围）。

用法：
  python parse_paperyy_report.py report.html [-o report.json]
"""
from __future__ import annotations

import argparse
import html as html_mod
import json
import re
from pathlib import Path


def _visible_text(raw: str) -> str:
    s = re.sub(r"<script\b.*?</script>", " ", raw, flags=re.S | re.I)
    s = re.sub(r"<style\b.*?</style>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html_mod.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def _num(s: str | None) -> float | int | None:
    if not s:
        return None
    v = float(s.replace(",", ""))
    return int(v) if v.is_integer() else v


def parse_report(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    text = _visible_text(raw)

    def grab(pattern: str) -> str | None:
        m = re.search(pattern, text)
        return m.group(1) if m else None

    rate = _num(grab(r"总文字复制比\s*([0-9]+(?:\.[0-9]+)?)\s*%"))
    scope = re.search(r"检测\s*([\d,]+)\s*字\s*[·•]\s*重复\s*([\d,]+)\s*字", text)
    detected = _num(scope.group(1)) if scope else None
    duplicated = _num(scope.group(2)) if scope else None
    spots_raw = grab(r"重复文字\s*(\d+)\s*处")
    spots = int(spots_raw) if spots_raw else None

    # 兼容网页版报告：fragment span 形如
    # <span class="fragment selected" data-index="6" data-grade="duplicate" ...>文字</span>
    span_re = re.compile(r"<span\b([^>]*\bclass=\"[^\"]*\bfragment\b[^\"]*\"[^>]*)>(.*?)</span>", re.S)
    attr_re = re.compile(r"([\w-]+)=\"([^\"]*)\"")
    duplicates: list[dict] = []
    for m in span_re.finditer(raw):
        attrs = dict(attr_re.findall(m.group(1)))
        grade = attrs.get("data-grade", "")
        if "duplicate" not in grade and "duplicate" not in attrs.get("class", ""):
            continue
        inner = re.sub(r"<[^>]+>", "", m.group(2))
        inner = html_mod.unescape(inner)
        if not inner.strip():
            continue
        duplicates.append({
            "data_index": int(attrs["data-index"]) if attrs.get("data-index", "").isdigit() else None,
            "text": inner,
            "chars": len(inner),
        })

    return {
        "source": str(path.resolve()),
        "metrics": {
            "total_similarity_percent": rate,
            "detected_chars": detected,
            "duplicated_chars": duplicated,
            "duplicate_spots": spots,
            "duplicate_fragments_parsed": len(duplicates),
            "duplicate_fragment_chars_parsed": sum(x["chars"] for x in duplicates),
        },
        "duplicate_fragments": duplicates,
        "notes": [
            "detected/duplicated/spots 取自报告摘要；fragments 为本地解析结果，标点或表格分隔符可能带来 1 字左右计数差。",
            "网页交互抓取（browser 端）会直接读取 #manuscript 中的 data-grade=duplicate 片段；本脚本用于离线保存版 HTML。",
        ],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="离线解析 PaperYY 报告 HTML")
    ap.add_argument("html", type=Path)
    ap.add_argument("-o", "--output", type=Path, default=None)
    args = ap.parse_args()
    data = parse_report(args.html)
    out = args.output or args.html.with_suffix(".parsed.json")
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    m = data["metrics"]
    print(f"OK  {args.html}")
    print(f"总文字复制比 {m['total_similarity_percent']}% | 检测 {m['detected_chars']} 字 | 重复 {m['duplicated_chars']} 字 | {m['duplicate_spots']} 处")
    print(f"解析到重复片段 {m['duplicate_fragments_parsed']} 个（{m['duplicate_fragment_chars_parsed']} 字）")
    for d in data["duplicate_fragments"][:5]:
        print(f"  [{d['data_index']}] {d['chars']}字  {d['text'][:60]}")
    if len(data["duplicate_fragments"]) > 5:
        print(f"  ... 其余 {len(data['duplicate_fragments']) - 5} 个见 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
