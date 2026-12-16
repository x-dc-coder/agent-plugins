# -*- coding: utf-8 -*-
"""列出指定档位的段落，供改写清单使用。"""
import json
import sys

p = sys.argv[1]
want = sys.argv[2] if len(sys.argv) > 2 else "高度疑似"
d = json.load(open(p, encoding="utf-8"))
rows = [x for x in d["paragraphs"] if x["tier"] == want]
rows.sort(key=lambda x: -x["risk"])
print("档位 %s：%d 段，合计 %d 字\n" % (want, len(rows), sum(x["chars"] for x in rows)))
for x in rows:
    print("[idx=%d risk=%.3f %d字]" % (x["index"], x["risk"], x["chars"]))
    print(x["text"])
    print()
