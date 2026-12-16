# -*- coding: utf-8 -*-
"""本地改写质量探针：比较原稿与改写稿的段落重叠，复核报告中的标红片段是否被打断。

这不是 PaperYY 官方算法复刻。PaperYY 页面公开说明为“连续重复阈值 13，灵敏度 65%”，
本脚本用“去掉标点/空白后的最长公共子串 + 13-gram”作为免费、确定性的前筛指标。
官方查重率必须以平台报告为准。

用法：
  python check_overlap.py original.docx rewritten.docx
  python check_overlap.py original.docx rewritten.docx --report parsed_report.json -o overlap.json
"""
from __future__ import annotations

import argparse
import json
import unicodedata
from pathlib import Path

from docx import Document


def normalize(s: str) -> str:
    return "".join(ch for ch in s if unicodedata.category(ch)[0] in ("L", "N"))


def longest_common_substring_len(a: str, b: str) -> tuple[int, str]:
    if not a or not b:
        return 0, ""
    if len(a) < len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    best = 0
    end = 0
    for i, ca in enumerate(a, 1):
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                v = prev[j - 1] + 1
                cur[j] = v
                if v > best:
                    best = v
                    end = i
        prev = cur
    return best, a[end - best:end]


def grams(s: str, k: int) -> set[str]:
    return {s[i:i + k] for i in range(max(0, len(s) - k + 1))}


def analyze(src: Path, out: Path, k: int) -> dict:
    od = Document(str(src))
    nd = Document(str(out))
    if len(od.paragraphs) != len(nd.paragraphs):
        raise ValueError(f"段落数不同：{len(od.paragraphs)} vs {len(nd.paragraphs)}")
    changed = []
    for i, (op, np_) in enumerate(zip(od.paragraphs, nd.paragraphs)):
        if op.text == np_.text:
            continue
        a, b = normalize(op.text), normalize(np_.text)
        lcs_len, lcs_text = longest_common_substring_len(a, b)
        old_g = grams(a, k)
        new_g = grams(b, k)
        changed.append({
            "paragraph_index": i,
            "old_text": op.text,
            "new_text": np_.text,
            "old_chars_no_punct": len(a),
            "new_chars_no_punct": len(b),
            "diff": len(b) - len(a),
            "longest_common_run": lcs_len,
            "longest_common_sample": lcs_text,
            f"shared_{k}grams": len(old_g & new_g),
            f"old_{k}grams": len(old_g),
        })
    return {
        "source": str(src.resolve()),
        "rewritten": str(out.resolve()),
        "threshold_k": k,
        "paragraphs": len(nd.paragraphs),
        "changed_paragraphs": len(changed),
        "total_diff_no_punct": sum(x["diff"] for x in changed),
        "changes": changed,
        "paragraph_texts": [p.text for p in nd.paragraphs],
        "original_paragraph_texts": [p.text for p in od.paragraphs],
    }


def evaluate_flagged(analysis: dict, report_fragments: list[dict], k: int) -> dict:
    old = analysis["original_paragraph_texts"]
    new = analysis["paragraph_texts"]
    old_norm = [normalize(x) for x in old]
    new_norm = [normalize(x) for x in new]
    rows = []
    for frag in report_fragments:
        text = frag["text"] if isinstance(frag, dict) else str(frag)
        fn = normalize(text)
        if not fn:
            continue
        candidates = [i for i, on in enumerate(old_norm) if fn and fn in on]
        if not candidates:
            # 容错：报告标红范围可能包含标点或跨 run，按覆盖比例找最大候选
            best_idx, best_cov = None, 0.0
            for i, on in enumerate(old_norm):
                if not on:
                    continue
                run_len, _ = longest_common_substring_len(fn, on)
                cov = run_len / len(fn)
                if cov > best_cov:
                    best_idx, best_cov = i, cov
            if best_idx is not None and best_cov >= 0.7:
                candidates = [best_idx]
        if not candidates:
            rows.append({"status": "unmapped", "chars": len(fn), "text_preview": text[:80],
                         "note": "可能在表格/页眉等非 doc.paragraphs 区域，或原文标点已变"})
            continue
        idx = candidates[0]
        run_len, sample = longest_common_substring_len(fn, new_norm[idx])
        unchanged = old[idx] == new[idx]
        if run_len >= k:
            status = "residual_proxy"
        else:
            status = "cleared_proxy"
        rows.append({
            "status": status,
            "paragraph_index": idx,
            "paragraph_unchanged": unchanged,
            "chars_no_punct": len(fn),
            "rewritten_max_common_run": run_len,
            "sample": sample[:80],
            "text_preview": text[:80],
        })
    residual = [r for r in rows if r["status"] == "residual_proxy"]
    cleared = [r for r in rows if r["status"] == "cleared_proxy"]
    unmapped = [r for r in rows if r["status"] == "unmapped"]
    residual_unchanged = [r for r in residual if r.get("paragraph_unchanged")]
    residual_rewritten = [r for r in residual if not r.get("paragraph_unchanged")]
    return {
        "threshold_k": k,
        "flagged_fragments": len(rows),
        "residual_proxy": len(residual),
        "residual_proxy_unchanged_paragraph": len(residual_unchanged),
        "residual_proxy_in_rewritten_paragraph": len(residual_rewritten),
        "cleared_proxy": len(cleared),
        "unmapped": len(unmapped),
        "rows": rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="比较原稿与改写稿的局部重叠（PaperYY 前筛代理）")
    ap.add_argument("original", type=Path)
    ap.add_argument("rewritten", type=Path)
    ap.add_argument("--report", type=Path, default=None, help="parse_paperyy_report.py 输出的 report.json")
    ap.add_argument("-o", "--output", type=Path, default=None)
    ap.add_argument("-k", "--threshold", type=int, default=13)
    args = ap.parse_args()

    result = analyze(args.original, args.rewritten, args.threshold)
    print(f"改写段落 {result['changed_paragraphs']} / {result['paragraphs']}，净增字符（去标点） {result['total_diff_no_punct']:+d}")
    for c in result["changes"]:
        flag = "  <-- >=K" if c["longest_common_run"] >= args.threshold else ""
        print(f"  P{c['paragraph_index']:>3}  {c['diff']:+4d}字  LCS={c['longest_common_run']:>3}  shared-{args.threshold}gram={c[f'shared_{args.threshold}grams']:>3}  sample={c['longest_common_sample'][:32]!r}{flag}")
    if args.report:
        rep = json.loads(args.report.read_text(encoding="utf-8"))
        check = evaluate_flagged(result, rep.get("duplicate_fragments", []), args.threshold)
        result["flagged_check"] = check
        print("\n标红片段复核（本地代理）：")
        print(f"  片段 {check['flagged_fragments']} | 清除代理 {check['cleared_proxy']} | 仍>=K {check['residual_proxy']}（未改段 {check['residual_proxy_unchanged_paragraph']}，重写段 {check['residual_proxy_in_rewritten_paragraph']}） | 未映射 {check['unmapped']}")
        for r in check["rows"]:
            if r["status"] == "residual_proxy":
                tag = "未改结构段" if r.get("paragraph_unchanged") else "重写段残留"
                print(f"  [{tag}] P{r['paragraph_index']:>3} maxrun={r['rewritten_max_common_run']:>3} {r['sample']!r}")
        for r in check["rows"]:
            if r["status"] == "unmapped":
                print(f"  [未映射] {r['chars']}字 {r['text_preview']!r}")
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nJSON 明细 -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
