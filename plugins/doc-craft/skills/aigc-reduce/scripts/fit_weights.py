# -*- coding: utf-8 -*-
"""在已知的 8 个站点真值点上，穷举/拟合 aigc_scan2 的权重，最大化与站点分的相关性。

已知真值（ai_rate_percent / 100）：
    orig-47  .7531   G-47  0.00
    orig-31  .7777   G-31  0.00
    orig-327 .3889   G-327 .2967
    orig-91  .4336   orig-323 .3889
目标：找到一组权重 w，使 local ≈ site（线性回归 R² 最大）。
"""
import importlib.util
import itertools
import sys

SCAN = Path(__file__).resolve().parents[1] / "scripts" / "aigc_scan2.py"
BASE = Path.cwd() / "thesis_work"
import json

spec = importlib.util.spec_from_file_location("scan2", SCAN)
mod = importlib.util.module_from_spec(spec)
sys.modules["scan2"] = mod
spec.loader.exec_module(mod)

items = json.load(open(BASE + r"\g-samples.json", encoding="utf-8"))
truth = {"orig-47": 75.31, "G-47": 0.0, "orig-31": 77.77, "G-31": 0.0,
         "orig-327": 38.89, "G-327": 29.67, "orig-91": 43.36, "orig-323": 38.89}

feats = {}
for it in items:
    if it["id"] not in truth:
        continue
    p = mod.analyze(0, it["text"])
    s = p.metrics["sub"]
    feats[it["id"]] = dict(
        comp=s["comp"], vern=s["vern"], conn=s["conn"], buzz=s["buzz"],
        anchor=s["anchor"], vague=s["vague"], punct=s["punct"],
        y=truth[it["id"]] / 100,
    )

print("样本特征：")
for k, v in feats.items():
    print("  %-9s y=%.3f comp=%.2f vern=%.2f conn=%.2f buzz=%.2f anchor=%.2f" %
          (k, v["y"], v["comp"], v["vern"], v["conn"], v["buzz"], v["anchor"]))


def corr(ws):
    xs, ys = [], []
    for v in feats.values():
        s = sum(w * v[f] for f, w in ws.items())
        xs.append(s)
        ys.append(v["y"])
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    cxx = sum((x - mx) ** 2 for x in xs)
    cyy = sum((y - my) ** 2 for y in ys)
    cxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if cxx == 0 or cyy == 0:
        return 0.0
    return cxy / (cxx * cyy) ** 0.5


# 网格搜索：comp 与 vern 主导，其余做小量调整
best = None
grid = {
    "comp": [0.30, 0.35, 0.40, 0.45, 0.50, 0.55],
    "vern": [0.10, 0.15, 0.20, 0.25, 0.30],
    "conn": [0.0, 0.05, 0.10, 0.15],
    "buzz": [0.0, 0.05, 0.10],
    "anchor": [0.0, 0.05, 0.10],
    "vague": [0.0, 0.05],
    "punct": [0.0, 0.05],
}
for combo in itertools.product(*grid.values()):
    ws = dict(zip(grid.keys(), combo))
    r = corr(ws)
    if best is None or r > best[0]:
        best = (r, ws)

print("\n最佳权重  r=%.4f" % best[0])
for k, v in best[1].items():
    print("  %-7s %.2f" % (k, v))
print("  合计     %.2f" % sum(best[1].values()))

print("\n拟合后逐点对比：")
for k, v in feats.items():
    s = sum(w * v[f] for f, w in best[1].items())
    print("  %-9s local=%.3f  site=%.3f  差=%+.3f" % (k, s, v["y"], s - v["y"]))
