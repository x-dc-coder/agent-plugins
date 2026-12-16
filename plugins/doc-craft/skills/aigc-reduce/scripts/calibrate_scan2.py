# -*- coding: utf-8 -*-
"""用站点实测的 6 个已知点校准 aigc_scan2 的新模型，看本地分与站点分是否同向。

站点真值（段落级 /v1/ai_detect_paragraphs 的 ai_rate_percent）：
   orig-47   75.31     orig-31  77.77     orig-327 38.89
   orig-91   43.36     G-47     0.00      G-31     0.00     G-327 29.67
"""
import json
import subprocess
import sys

PY = sys.executable
SCAN = Path(__file__).resolve().parents[1] / "scripts" / "aigc_scan2.py"
BASE = Path.cwd() / "thesis_work"

items = json.load(open(BASE + r"\g-samples.json", encoding="utf-8"))
truth = {"orig-47": 75.31, "G-47": 0.00, "orig-31": 77.77, "G-31": 0.00,
         "orig-327": 38.89, "G-327": 29.67, "orig-91": 43.36, "orig-323": 38.89,
         "orig-355": None, "orig-356": None, "orig-102": None}

# 把每条样本写成一个临时 txt，跑 aigc_scan2 拿 risk
import importlib.util
import sys as _sys

spec = importlib.util.spec_from_file_location("scan2", SCAN)
mod = importlib.util.module_from_spec(spec)
_sys.modules["scan2"] = mod          # dataclass 需要模块已在 sys.modules 中
spec.loader.exec_module(mod)

rows = []
for it in items:
    p = mod.analyze(0, it["text"])
    t = truth.get(it["id"])
    rows.append((it["id"], it["text"], p.risk, p.metrics["sub"], t))

print("%-10s %6s %6s  %s" % ("id", "local", "site", "分项"))
for i, text, risk, sub, t in rows:
    site = "—" if t is None else "%.2f" % t
    print("%-10s %6.3f %6s  comp=%.2f vern=%.2f conn=%.2f buzz=%.2f anchor=%.2f"
          % (i, risk, site, sub["comp"], sub["vern"], sub["conn"], sub["buzz"], sub["anchor"]))

# 相关性
pairs = [(r[2], r[4]) for r in rows if r[4] is not None]
if len(pairs) >= 3:
    xs = [p[0] for p in pairs]; ys = [p[1] / 100 for p in pairs]
    n = len(xs)
    mx = sum(xs) / n; my = sum(ys) / n
    cxx = sum((x - mx) ** 2 for x in xs); cyy = sum((y - my) ** 2 for y in ys)
    cxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    r = cxy / (cxx * cyy) ** 0.5 if cxx and cyy else 0
    print("\nPearson r = %.3f  (n=%d)" % (r, n))
