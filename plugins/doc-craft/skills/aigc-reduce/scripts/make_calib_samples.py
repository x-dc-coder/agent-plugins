# -*- coding: utf-8 -*-
"""从扫描结果里取"原始/改写后"成对样本，用于与站点做标定对照。"""
import json

BASE = Path.cwd() / "thesis_work"
base = json.load(open(BASE + r"\scan_base.json", encoding="utf-8"))
r3 = json.load(open(BASE + r"\scan2_deliverable-r3.json", encoding="utf-8"))

base_by_idx = {p["index"]: p for p in base["paragraphs"]}
r3_by_idx = {p["index"]: p for p in r3["paragraphs"]}

# 原始里风险最高的 8 段
top = sorted(base["paragraphs"], key=lambda p: -p["risk"])[:8]
items = []
for p in top:
    i = p["index"]
    items.append({"id": "orig-%d" % i, "risk_local": p["risk"], "text": p["text"]})
    q = r3_by_idx.get(i)
    if q:
        items.append({"id": "rewr-%d" % i, "risk_local": q["risk"], "text": q["text"]})

json.dump(items, open(BASE + r"\calib-samples.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=2)
print("wrote", len(items))
for it in items:
    print("%-12s local=%.3f  %d字" % (it["id"], it["risk_local"], len(it["text"])))
