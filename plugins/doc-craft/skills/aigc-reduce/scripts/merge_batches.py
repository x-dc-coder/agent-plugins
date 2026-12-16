# -*- coding: utf-8 -*-
"""合并所有改写批次，校验后写出单一 rewrites 文件。"""
import glob
import json
import os

BASE = Path.cwd() / "thesis_work"
blocks = json.load(open(os.path.join(BASE, "thesis_blocks.json"), encoding="utf-8"))

merged = {}
order = []
for f in sorted(glob.glob(os.path.join(BASE, "rw_b*.json"))):
    part = json.load(open(f, encoding="utf-8"))
    for k, v in part.items():
        if k in merged and merged[k] != v:
            order.append(("覆盖", k, os.path.basename(f)))
        merged[k] = v

# 校验
problems = []
for k, v in merged.items():
    i = int(k)
    if i >= len(blocks):
        problems.append((k, "越界")); continue
    if blocks[i]["kind"] != "p":
        problems.append((k, "非段落")); continue
    if len(v) < 20:
        problems.append((k, "过短"))
    if v == blocks[i]["text"]:
        problems.append((k, "未改动"))

out = os.path.join(BASE, "rewrites_all.json")
json.dump(merged, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)

print("合并段落数:", len(merged))
print("覆盖记录:", order if order else "无")
print("异常:", problems if problems else "无")
print("→", out)

# 字数对比
tot_old = sum(len(blocks[int(k)]["text"]) for k in merged)
tot_new = sum(len(v) for v in merged.values())
print("字数 %d → %d (%+.1f%%)" % (tot_old, tot_new, (tot_new - tot_old) / tot_old * 100))
