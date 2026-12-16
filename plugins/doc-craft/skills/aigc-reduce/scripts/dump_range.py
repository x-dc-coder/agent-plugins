# -*- coding: utf-8 -*-
"""按区间导出正文段落，便于逐段改写。"""
import json
import sys

p, start, end = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
d = json.load(open(p, encoding="utf-8"))
for i, b in enumerate(d):
    if i < start or i > end:
        continue
    if b["kind"] == "table":
        print("[%d] <TABLE %dx%d>" % (i, len(b["rows"]), len(b["rows"][0]) if b["rows"] else 0))
        continue
    s = b["style"]
    t = b["text"]
    print("[%d] <%s> (%d) %s" % (i, s, len(t), t))
