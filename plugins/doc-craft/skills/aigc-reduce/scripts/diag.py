# -*- coding: utf-8 -*-
"""诊断指定段落：打印分项得分与命中项。"""
import json
import sys

p = sys.argv[1]
want = [int(x) for x in sys.argv[2].split(",")]
d = json.load(open(p, encoding="utf-8"))
for x in d["paragraphs"]:
    if x["index"] in want:
        print("[idx=%d risk=%.3f %d字 tier=%s]" % (x["index"], x["risk"], x["chars"], x["tier"]))
        print(x["text"][:300])
        print("  sub:", json.dumps(x["metrics"]["sub"], ensure_ascii=False))
        print("  cv=%.2f span=%.1f ac=%.2f anchors=%d punct_ent=%.2f" % (
            x["metrics"]["cv"], x["metrics"]["span"], x["metrics"]["autocorr"],
            x["metrics"]["anchors"], x["metrics"]["punct_entropy"]))
        for h in x["hits"]:
            print("   ·", h)
        for a in x["advice"]:
            print("   →", a)
        print()
