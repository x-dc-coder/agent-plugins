# -*- coding: utf-8 -*-
"""把 JSON 改写稿用回到 DOCX 副本，保留段落样式、页面、表格、图片等非文本部件。

rewrites.json 格式（键 = doc.paragraphs 的绝对下标，字符串或整数均可）：
{
  "8":  "整段新文本",
  "22": {"text": "整段新文本", "bold": ["供给端的关键", "需求端的关键"]},
  "19": {"text": "……", "bold": ["劳动对象向数据要素与绿色资源跃迁"]}
}

行为：
  - 只替换给出键的段落；其它段落、表格、图片、样式、页面设置原样保留；
  - 重建目标段落文本时沿用原段首个普通 run 的字符属性，可用 bold 列表恢复加粗词组；
  - 绝不覆盖源文件；保存后重新打开验证文本一致。

注意：目标段若含公式/OLE/图片等行内对象，重建文本会丢失该对象，遇到请改用人工编辑。
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import shutil
import sys
from pathlib import Path

from docx import Document


def paragraph_specs(rewrites: dict) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for raw_key, val in rewrites.items():
        key = int(raw_key)
        if isinstance(val, str):
            out[key] = {"text": val, "bold": []}
        elif isinstance(val, dict) and isinstance(val.get("text"), str):
            out[key] = {"text": val["text"], "bold": list(val.get("bold", []) or [])}
        else:
            raise ValueError(f"rewrites[{raw_key!r}] 必须是字符串或包含 text 的对象")
    return out


def split_by_bold(text: str, bold_parts: list[str]) -> list[tuple[str, bool]]:
    if not bold_parts:
        return [(text, False)]
    marks = []
    for bp in bold_parts:
        if not bp:
            continue
        start = 0
        while True:
            pos = text.find(bp, start)
            if pos < 0:
                break
            marks.append((pos, pos + len(bp)))
            start = pos + len(bp)
    marks.sort()
    merged: list[tuple[int, int]] = []
    for a, b in marks:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(b, merged[-1][1]))
        else:
            merged.append((a, b))
    parts: list[tuple[str, bool]] = []
    pos = 0
    for a, b in merged:
        if a > pos:
            parts.append((text[pos:a], False))
        parts.append((text[a:b], True))
        pos = b
    if pos < len(text):
        parts.append((text[pos:], False))
    return parts


def replace_paragraph(p, text: str, bold_parts: list[str]) -> None:
    runs = list(p.runs)
    if not runs:
        raise ValueError("目标段落没有 run，无法保留字符格式")
    xml = p._p.xml
    for token in ("<w:drawing", "<w:object", "<m:oMath", "<w:pict"):
        if token in xml:
            raise ValueError(f"目标段落包含行内复杂对象 {token}，请改用人工编辑")

    plain_run = next((r for r in runs if not r.bold), runs[0])
    template_rpr = copy.deepcopy(plain_run._r.rPr) if plain_run._r.rPr is not None else None

    # 清掉原 run 前，先确认模板已深拷贝
    for r in runs:
        r._r.getparent().remove(r._r)

    for seg, is_bold in split_by_bold(text, bold_parts):
        if not seg:
            continue
        run = p.add_run(seg)
        if template_rpr is not None:
            existing = run._r.rPr
            if existing is not None:
                run._r.remove(existing)
            run._r.insert(0, copy.deepcopy(template_rpr))
        if is_bold:
            run.bold = True


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="按绝对段落下标安全应用 DOCX 改写 JSON")
    ap.add_argument("src", type=Path)
    ap.add_argument("rewrites", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--manifest", type=Path, default=None)
    args = ap.parse_args(argv)

    src, out = args.src.resolve(), args.out.resolve()
    if src == out:
        print("拒绝覆盖源文件：输出路径必须与输入不同", file=sys.stderr)
        return 2
    if not src.exists():
        raise FileNotFoundError(src)

    rewrites = paragraph_specs(json.loads(args.rewrites.read_text(encoding="utf-8")))
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, out)
    doc = Document(str(out))
    paras = doc.paragraphs

    missing = [i for i in rewrites if i < 0 or i >= len(paras)]
    if missing:
        print(f"越界段落下标（文档共 {len(paras)} 段）：{missing}", file=sys.stderr)
        return 2

    changed = []
    for idx in sorted(rewrites):
        p = paras[idx]
        old = p.text
        new = rewrites[idx]["text"]
        if old == new:
            changed.append({"paragraph_index": idx, "status": "unchanged", "old_chars": len(old), "new_chars": len(new)})
            continue
        replace_paragraph(p, new, rewrites[idx]["bold"])
        changed.append({
            "paragraph_index": idx,
            "status": "changed",
            "old_chars": len(old),
            "new_chars": len(new),
            "old_preview": old[:48],
            "new_preview": new[:48],
            "old_sha256": hashlib.sha256(old.encode("utf-8")).hexdigest()[:16],
        })
    doc.save(str(out))

    # 保存后重开校验
    check = Document(str(out))
    for idx in rewrites:
        if check.paragraphs[idx].text != rewrites[idx]["text"]:
            print(f"校验失败：段落 {idx} 回写后文本不一致", file=sys.stderr)
            return 3

    print(f"已应用 {len(rewrites)} 段 → {out}")
    for rec in changed[:8]:
        if rec["status"] == "changed":
            print(f"  P{rec['paragraph_index']:>3} {rec['old_chars']}→{rec['new_chars']} 字 | {rec['old_preview']}… → {rec['new_preview']}…")
    print(f"文字有变化的段落 {sum(1 for x in changed if x['status'] == 'changed')} 个，重开校验通过")
    if args.manifest:
        args.manifest.write_text(json.dumps({"source": str(src), "output": str(out), "changes": changed}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"manifest -> {args.manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
