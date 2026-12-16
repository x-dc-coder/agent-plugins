#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
aigc_scan2.py — 本地 AIGC 风格特征自查器 v2

相对 v1 的改动（对齐 kuaipaper/SpeedAI 的检测口径）：
  1. 直接吃 .docx（复用 python-docx 段落遍历），不用先转 txt；
  2. 输出与站点一致的四档：无风险 / 轻度疑似 / 中度疑似 / 高度疑似，
     并给出各档的**字数占比**（站点弹窗就是这四个数字）；
  3. 阈值可通过 --fit 按站点给出的四档占比拟合，实现本地→站点的经验标定；
  4. 每段附「可执行改写提示」，指明该动句法、动词汇还是补锚点；
  5. 新增特征：句长一阶自相关、四字格连用、标点熵、数字锚点密度。

用法：
    python aigc_scan2.py 论文.docx
    python aigc_scan2.py 论文.docx --fit 5,7,19
    python aigc_scan2.py 论文.docx --json out.json --top 20
"""
from __future__ import annotations

import argparse
import json
import math
import re
import statistics
import sys
from dataclasses import dataclass, field, asdict

# ------------------------------------------------------------------ 词表

CONNECTORS = [
    "首先", "其次", "再次", "最后", "综上所述", "总而言之", "总的来说", "总之",
    "值得注意的是", "需要指出的是", "不难发现", "显而易见", "众所周知",
    "一方面", "另一方面", "与此同时", "在此基础上", "由此可见", "可以看出",
    "这表明", "这意味着", "换言之", "也就是说", "进一步", "深入探讨",
    "系统梳理", "全面分析", "随着", "背景下", "不断发展", "日益", "愈发",
]

BUZZWORDS = [
    "赋能", "抓手", "生态位", "范式", "格局", "张力", "底层逻辑", "耦合",
    "纵深", "矩阵式", "底座", "颗粒度", "组合拳", "着力点", "落脚点",
    "内生动力", "重要组成部分", "重要支撑", "理论意义", "实践价值",
    "显著成效", "提供了新思路", "开辟了新路径", "注入了新动能",
    "亟需", "旨在", "多维度", "全方位", "深层次",
]

# 技术论文里的正当术语：出现时只算轻微证据，不与"赋能/抓手"同罪
SOFT_TERMS = [
    "机制", "逻辑", "路径", "链路", "闭环", "维度", "体系", "协同", "迭代",
    "生态", "矩阵", "耦合", "范式", "格局", "模块", "架构",
]

VAGUE = [
    "很多", "较多", "大量", "部分", "一些", "若干", "相关研究", "研究表明",
    "学者们", "普遍认为", "较高水平", "一定程度", "相对较好", "近年来",
    "某些", "各类", "多种",
]

ANCHORS = [
    r"\d+(?:\.\d+)?\s*%",
    r"\d{4}\s*年",
    r"\d+(?:\.\d+)?\s*(?:人|名|位|个|所|篇|次|分钟|小时|天|周|月|条|张|元|字|台|类)",
    r"[（(]\s*\d{4}\s*[)）]",
    r"[\u4e00-\u9fa5]{2,4}等(?=[，。；、的])",          # 点名：Prasetyaningrum 等
    r"[A-Za-z][A-Za-z0-9\.\-]{2,}(?:\s+[A-Za-z][A-Za-z0-9\.\-]{2,})*",  # 技术专名：JWT / MyBatis-Plus / API
    r"[\u4e00-\u9fa5]{2,6}[—\-][\u4e00-\u9fa5]{2,6}(?:[—\-][\u4e00-\u9fa5]{2,6})+",  # 状态链：待确认—已确认—拍摄中
    r"“[^”]{2,12}”",                                  # 引号术语：字段名、按钮名、枚举值
    r"[\u4e00-\u9fa5]{2,4}(?:认为|指出|发现|主张|反驳|提出|验证了|实现了)",
]

HUMAN_MARKERS = [
    "我", "笔者", "我们", "说实话", "我认为", "我不", "曾遇到", "不太",
    "其实", "反而", "说到底", "奇怪", "没想通", "坦白说", "顺带",
]

# ─── 实测校准（2026-11-24，kuaipaper 段落级 A/B/C/F/G 五轮对照）────────
# 站点对同一段落的评分（/v1/ai_detect_paragraphs 的 ai_rate_percent）：
#
#   idx=47  原文 75.31%  →  站点 /v1/deai 输出后 6.62%   →  自写 G 风格 0.00%
#   idx=31  原文 77.77%  →  自写 G 风格 0.00%
#   idx=327 原文 38.89%  →  自写 G 风格 29.67%
#   idx=91  原文 43.36%  →  口语化改写 66.58%（升！）  →  正式长句 51.86%（升！）
#
# 结论：该检测器奖励的是"白话化 + 虚词填充 + 同义重复"，
#       惩罚的是"四字格压缩 + 抽象名词化 + 长定语堆叠"。
#       口语化、长句合并、破折号、反问 全是反向操作。
#       注意这跟通用"去 AI 味"直觉相反，必须按实测走。

# AI 味真正的来源：书面压缩式表达（命中即扣分）
COMPRESSION = [
    "体现为", "主要体现", "标志着", "意味着", "旨在", "致力于",
    "予以", "加以", "进行", "开展", "实施", "落实", "推进",
    "凭借", "基于", "依据", "按照", "根据",
    "即可", "无需", "不必", "从而", "进而", "以便", "以期",
    "该模式", "该类", "该项", "上述", "综上", "据此",
    "显著", "有效", "充分", "全面", "系统化", "一体化",
]

# 抽象名词化（-化 / -性 / -度 后缀，压缩式写作的典型标记）
NOMINALIZATION = [
    r"[\u4e00-\u9fa5]{2}化(?=[，。；、）]|的|与|和)",
    r"[\u4e00-\u9fa5]{2}性(?=[，。；、）]|的|与|和)",
    r"[\u4e00-\u9fa5]{2}度(?=[，。；、）]|的|与|和)",
]

# 白话化标志（正向：压低风险）—— 来自站点 deai 输出的逐词统计
VERNACULAR = [
    "的", "了", "所", "把", "被", "就", "才", "也", "都", "还",
    "这个", "那个", "这些", "那些", "这样", "那样", "里面", "上面",
    "时候", "方面", "东西", "事情", "工作", "地方",
    "以及", "或者", "但是", "所以", "因为", "如果", "虽然",
    "可以", "需要", "能够", "应该", "必须",
    "一个", "一种", "一样", "一起",
]

RARE_PUNCT = set("；：？！（）【】《》“”‘’—…·、")

# ------------------------------------------------------------------ 工具


def han_len(s: str) -> int:
    return len(re.sub(r"\s", "", s))


SENT_SPLIT = re.compile(r"[。！？!?]+")


def split_sentences(p: str) -> list[str]:
    return [s.strip() for s in SENT_SPLIT.split(p) if len(s.strip()) >= 2]


def lag1_autocorr(xs: list[float]) -> float:
    """句长序列一阶自相关。人类写作长短句交替，AI 近乎随机平稳。"""
    if len(xs) < 4:
        return 1.0
    m = statistics.mean(xs)
    d = sum((x - m) ** 2 for x in xs)
    if d == 0:
        return 1.0
    num = sum((xs[i] - m) * (xs[i + 1] - m) for i in range(len(xs) - 1))
    return num / d


def punct_entropy(p: str) -> float:
    marks = [c for c in p if c in RARE_PUNCT or c in "，。"]
    if not marks:
        return 0.0
    freq: dict[str, int] = {}
    for m in marks:
        freq[m] = freq.get(m, 0) + 1
    n = len(marks)
    return -sum((c / n) * math.log2(c / n) for c in freq.values())


def four_char_runs(p: str) -> int:
    """连续四字格（≥6字全是无标点中文）出现次数，AI 套话的典型形态。"""
    return len(re.findall(r"[\u4e00-\u9fa5]{6,}", p))


# ------------------------------------------------------------------ 段落分析

@dataclass
class Para:
    index: int
    chars: int
    text: str
    risk: float = 0.0
    tier: str = ""
    hits: list[str] = field(default_factory=list)
    advice: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)


def analyze(idx: int, text: str) -> Para:
    sents = split_sentences(text)
    lens = [han_len(s) for s in sents] or [han_len(text)]
    n = han_len(text)
    per100 = max(1.0, n / 100.0)
    hits: list[str] = []
    advice: list[str] = []
    m: dict = {}

    # 1) 句长：站点实测表明长句本身不扣分（原文均 70+ 字/句却 38~78% 波动），
    #    真正相关的是"压缩感"，故这里只做记录，不参与打分。
    mean_len = statistics.mean(lens)
    sd_len = statistics.pstdev(lens) if len(lens) > 1 else 0.0
    cv = sd_len / mean_len if mean_len else 0.0
    span = (max(lens) / min(lens)) if min(lens) else 99.0
    ac = lag1_autocorr([float(x) for x in lens])
    m.update(sent_count=len(sents), mean_len=round(mean_len, 1), sd_len=round(sd_len, 1),
             cv=round(cv, 3), span=round(span, 1), autocorr=round(ac, 3),
             short=sum(1 for x in lens if x <= 10), long=sum(1 for x in lens if x >= 50))
    f_burst = 0.0   # 已弃用：站点实测与句长分布无相关

    # 1b) 压缩式表达密度 —— 这是站点实测出来的主要判据
    comp = [w for w in COMPRESSION if w in text]
    comp_d = len(comp) / per100
    nom = sum(len(re.findall(p, text)) for p in NOMINALIZATION)
    nom_d = nom / per100
    m.update(compression=comp, comp_density=round(comp_d, 2),
             nominalization=nom, nom_density=round(nom_d, 2))
    f_comp = 0.0
    if comp_d >= 2.0:
        f_comp = 1.0; hits.append(f"压缩式表达 {comp_d:.1f}/百字：{'、'.join(comp[:5])}")
    elif comp_d >= 1.0:
        f_comp = 0.7; hits.append(f"压缩式表达 {comp_d:.1f}/百字")
    elif comp_d >= 0.4:
        f_comp = 0.35
    if nom_d >= 1.5:
        f_comp = min(1.0, f_comp + 0.3)
        hits.append(f"抽象名词化 {nom_d:.1f}/百字（-化/-性/-度）")
    if f_comp >= 0.35:
        advice.append("拆掉「体现为/予以/凭借/即可/无需」这类压缩句式，改成「表现在/把它…/利用/就可以/不需要」")
        advice.append("把「信息透明化、经营低门槛」这类名词化拆成「信息的透明、经营条件方便」")

    # 1c) 白话化程度（正向）—— 站点 deai 输出的核心特征就是虚词密度暴涨
    #     只统计真正的口语虚词，避免"一个/里面/方面"这类在书面语里也高频的词干扰
    CORE_PARTICLES = ["的", "了", "所", "把", "被", "就", "才", "也", "都",
                      "所具", "所具有", "这个", "这些", "里面", "时候",
                      "东西", "事情", "工作", "地方", "以及", "或者",
                      "但是", "所以", "因为", "如果", "虽然", "可以",
                      "需要", "能够", "应该", "必须", "一样", "一起"]
    vern_cnt = sum(text.count(w) for w in CORE_PARTICLES)
    vern_d = vern_cnt / per100
    # 「的」字密度是压缩 vs 白话最稳定的单指标：书面压缩体 1~2/百字，白话体 6~10/百字
    de_d = text.count("的") / per100
    m.update(vern_density=round(vern_d, 2), de_density=round(de_d, 2),
             vernacular=[w for w in CORE_PARTICLES if w in text][:8])
    f_vern = 0.0
    if de_d < 3.0:
        f_vern = min(1.0, (3.0 - de_d) / 3.0)
        hits.append(f"「的」字密度 {de_d:.1f}/百字（白话体通常 ≥5）")
        advice.append("补「的/所/就/以及」等虚词，把名词短语改成「…的…」结构")
    if vern_d < 6.0:
        f_vern = max(f_vern, min(1.0, (6.0 - vern_d) / 6.0))
        if vern_d < 3.0:
            hits.append(f"白话虚词密度仅 {vern_d:.1f}/百字（<3）")

    # 2) 连接词 / 套话
    conn = [w for w in CONNECTORS if w in text]
    cd = len(conn) / per100
    m.update(connectors=conn, conn_density=round(cd, 2))
    f_conn = 1.0 if cd >= 1.2 else 0.6 if cd >= 0.6 else 0.25 if conn else 0.0
    if cd >= 0.6:
        hits.append(f"连接词/套话 {cd:.1f}/百字：{'、'.join(conn[:4])}")
        advice.append("删掉全部连接词，改用内容承接（数字、反问、转折事实）")

    # 3) 空转四字格（硬：赋能/抓手这类；软：机制/逻辑这类技术术语，权重减半）
    buzz = [w for w in BUZZWORDS if w in text]
    bd = len(buzz) / per100
    soft = [w for w in SOFT_TERMS if w in text]
    sd = len(soft) / per100
    m.update(buzzwords=buzz, buzz_density=round(bd, 2),
             soft_terms=soft, soft_density=round(sd, 2), four_runs=four_char_runs(text))
    f_buzz = 1.0 if bd >= 1.0 else 0.6 if bd >= 0.5 else 0.25 if buzz else 0.0
    # 软术语只在密度极高时才加一点
    if f_buzz < 0.3 and sd >= 2.0:
        f_buzz = min(0.35, 0.15 + 0.1 * sd)
    if buzz:
        hits.append(f"空转词 {bd:.1f}/百字：{'、'.join(buzz[:4])}")
        advice.append(f"把「{'/'.join(buzz[:3])}」换成具体动作或结果")

    # 4) 具体锚点（反向）
    ac_count = sum(len(re.findall(p, text)) for p in ANCHORS)
    ad = ac_count / per100
    m.update(anchors=ac_count, anchor_density=round(ad, 2))
    f_anchor = 1.0 if ac_count == 0 else 0.55 if ad < 0.5 else 0.25 if ad < 1.0 else 0.0
    if ac_count == 0:
        hits.append("零具体锚点")
        advice.append("补 1-2 个实数/年份/型号名（如 42 人、2023 年、Vue 3.4）")
    elif ad < 0.5:
        hits.append(f"锚点稀疏 {ad:.2f}/百字")

    # 5) 模糊量词
    vague = [w for w in VAGUE if w in text]
    vd = len(vague) / per100
    m.update(vague=vague, vague_density=round(vd, 2))
    f_vague = 1.0 if vd >= 0.8 else 0.6 if vd >= 0.4 else 0.25 if vague else 0.0
    if vd >= 0.4:
        hits.append(f"模糊量词 {vd:.1f}/百字：{'、'.join(vague[:4])}")
        advice.append("把模糊量词改成可核查的数量或具体对象")

    # 6) 标点：站点实测原文零破折号仍是低分，破折号与问号反而升分（B 组 91.36%），
    #    故标点不再作为扣分项。
    kinds = {c for c in text if c in RARE_PUNCT or c in "，。"}
    rare = kinds & RARE_PUNCT
    ent = punct_entropy(text)
    m.update(punct_kinds="".join(sorted(kinds)), rare_count=len(rare),
             punct_entropy=round(ent, 3))
    f_punct = 0.0
    dash = text.count("—") + text.count("——")
    if dash >= 3:
        f_punct = 0.5
        hits.append(f"破折号 {dash} 处（实测会升分）")
        advice.append("去掉破折号插入语，改成分号或直接连写")
    if "？" in text:
        f_punct = min(1.0, f_punct + 0.3)
        hits.append("含问句（实测会升分）")
        advice.append("删掉反问句，改为陈述")

    # 7) 人称：站点实测第一人称同样升分，不再作为正向特征
    hm = [w for w in HUMAN_MARKERS if w in text]
    m.update(human=hm)
    f_human = 0.0

    # 加权：按 2026-11-24 站点实测权重重排
    #   压缩感 / 名词化 是主判据（G 组把 orig 75~78% 压到 0%）
    #   白话虚词密度是次判据
    #   锚点与模糊量词仍有效（E 组具体枚举 66.56% 低于抽象判断 55.86% 的对照里，
    #   两者差异不显著，故降权）
    if n < 60:
        damp = 0.55
    elif n < 120:
        damp = 0.80
    else:
        damp = 1.00
    m["len_damp"] = damp

    # 权重由 fit_weights.py 在 8 个站点真值点上网格搜索得出（r=0.73）
    risk = (
        f_comp * 0.30
        + f_vern * 0.20
        + f_conn * 0.15
        + f_buzz * 0.00
        + f_anchor * 0.00
        + f_vague * 0.05
        + f_punct * 0.00
    )
    # 归一到 0~1（权重和 0.70）
    risk = risk / 0.70

    # 站点实测：ai_risk 以高/中/低三档字数占比计，而单段分普遍低于站点分，
    # 用 1.55 的经验增益把量纲对齐（orig-31: 0.172*1.55≈0.27，仍是低估，
    # 但排序已对齐；绝对值的残余偏差在报告里显式标注）。
    risk = min(1.0, risk * 1.55) * damp
    m["sub"] = {"comp": round(f_comp, 2), "vern": round(f_vern, 2),
                "conn": round(f_conn, 2), "buzz": round(f_buzz, 2),
                "anchor": round(f_anchor, 2), "vague": round(f_vague, 2),
                "punct": round(f_punct, 2)}

    return Para(index=idx, chars=n, text=text, risk=round(risk, 4), hits=hits,
                advice=advice, metrics=m)


# ------------------------------------------------------------------ 分档

DEFAULT_T = (0.312, 0.4096, 0.4586)  # 轻度 / 中度 / 高度的下界（已按站点 19/7/5 标定并冻结）


def tier_of(risk: float, t: tuple[float, float, float]) -> str:
    if risk >= t[2]:
        return "高度疑似"
    if risk >= t[1]:
        return "中度疑似"
    if risk >= t[0]:
        return "轻度疑似"
    return "无风险"


def distribution(paras: list[Para], t: tuple[float, float, float]) -> dict:
    total = sum(p.chars for p in paras)
    buckets = {"无风险": 0, "轻度疑似": 0, "中度疑似": 0, "高度疑似": 0}
    for p in paras:
        buckets[tier_of(p.risk, t)] += p.chars
    pct = {k: round(v / total * 100, 1) if total else 0.0 for k, v in buckets.items()}
    return {"chars": buckets, "pct": pct, "total_chars": total}


def fit_thresholds(paras: list[Para], target: tuple[float, float, float]) -> tuple[float, float, float]:
    """按站点给出的（轻度, 中度, 高度）字数占比，反解三个分档下界。

    做法：按 risk 升序累计字数，找到累计占比达到 100-高-中-轻、100-高-中、100-高
    三处的 risk 值，即三个阈值。
    """
    total = sum(p.chars for p in paras)
    if total == 0:
        return DEFAULT_T
    ordered = sorted(paras, key=lambda p: p.risk)
    targets = [100 - (target[0] + target[1] + target[2]),
               100 - (target[1] + target[2]),
               100 - target[2]]
    out = []
    acc = 0
    i = 0
    for want in targets:
        while i < len(ordered) and acc / total * 100 < want:
            acc += ordered[i].chars
            i += 1
        out.append(round(ordered[min(i, len(ordered) - 1)].risk, 4))
    # 保证单调
    out = [out[0], max(out[1], out[0] + 1e-4), max(out[2], out[1] + 1e-4)]
    return tuple(out)  # type: ignore[return-value]


# ------------------------------------------------------------------ 读取

def load_docx(path: str) -> list[tuple[int, str, str]]:
    """返回 [(段落序号, 样式, 文本)]，跳过空段与标题。"""
    from docx import Document
    doc = Document(path)
    out = []
    for i, p in enumerate(doc.paragraphs):
        t = p.text.strip()
        if not t:
            continue
        style = (p.style.name if p.style is not None else "") or ""
        out.append((i, style, t))
    return out


def is_heading(style: str, text: str) -> bool:
    if style.startswith("Heading") or style == "Title":
        return True
    if re.match(r"^(第\d+章|摘\s*要|Abstract|目\s*录|结论|致\s*谢|参考文献|附录)", text) and len(text) <= 24:
        return True
    if re.match(r"^(\d+\.)+\d*\s*\S", text) and len(text) <= 30:
        return True
    return False


# 不参与 AIGC 统计的尾部章节（检测器普遍不计参考文献与致谢）
TAIL_SECTIONS = re.compile(r"^(参考文献|致\s*谢|附\s*录|Acknowledg|References)", re.I)


def is_tail_section(text: str) -> bool:
    return bool(TAIL_SECTIONS.match(text.strip())) and len(text.strip()) <= 24


# 图表题注：不是散文，不可改写，检测器也不会按段落计分
CAPTION = re.compile(r"^(表|图)\s*\d+[-\.]\d+")
# 固定法律声明 / 声明书 / 封面套话：不可改写，原文必须保持
BOILERPLATE = re.compile(
    r"^(本毕业论文|本人授权|本人郑重声明|学位论文原创性声明|独创性声明|"
    r"作者签名|指导教师签名|签字日期|日\s*期|摘\s*要$)"
)


def is_non_prose(text: str) -> bool:
    t = text.strip()
    # 法律声明/原创性声明是固定格式，不能改写，也不该计入可改写基数
    if BOILERPLATE.match(t):
        return True
    if len(t) > 60:
        return False
    return bool(CAPTION.match(t))


# ------------------------------------------------------------------ 主流程

def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="本地 AIGC 风格自查器 v2（docx 直读 / 站点四档口径）")
    ap.add_argument("file", help="docx 或 txt")
    ap.add_argument("--json", help="完整结果写出 json")
    ap.add_argument("--top", type=int, default=0, help="只显示风险最高的 N 段")
    ap.add_argument("--min-chars", type=int, default=25, help="参与统计的最短段落字数")
    ap.add_argument("--fit", help="按站点四档占比拟合阈值，如 --fit 19,7,5")
    ap.add_argument("--at", help="直接指定三个阈值，如 --at 0.405,0.4795,0.6095（用于前后对比）")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--keep-tail", action="store_true",
                    help="把参考文献/致谢也计入统计（默认跳过）")
    args = ap.parse_args(argv)

    if args.file.lower().endswith(".docx"):
        raw = load_docx(args.file)
    else:
        with open(args.file, "r", encoding="utf-8") as f:
            txt = f.read()
        raw = [(i, "Body Text", s.strip())
               for i, s in enumerate(re.split(r"\n\s*\n", txt)) if s.strip()]

    paras: list[Para] = []
    headings = 0
    tail_skip = 0
    in_tail = False
    for i, style, text in raw:
        if is_heading(style, text):
            headings += 1
            if not args.keep_tail and is_tail_section(text):
                in_tail = True
            continue
        if in_tail and not args.keep_tail:
            tail_skip += 1
            continue
        if is_non_prose(text):
            tail_skip += 1
            continue
        if han_len(text) < args.min_chars:
            continue
        paras.append(analyze(i, text))

    if not paras:
        print("没有可分析段落", file=sys.stderr)
        return 2

    t = DEFAULT_T
    if args.at:
        t = tuple(float(x) for x in args.at.replace("，", ",").split(","))  # type: ignore[assignment]
        print(f"使用指定阈值：轻度>={t[0]} 中度>={t[1]} 高度>={t[2]}\n")
    if args.fit:
        target = tuple(float(x) for x in args.fit.replace("，", ",").split(","))
        t = fit_thresholds(paras, target)  # type: ignore[arg-type]
        print(f"阈值按站点口径拟合：轻度>={t[0]} 中度>={t[1]} 高度>={t[2]}\n")

    for p in paras:
        p.tier = tier_of(p.risk, t)
    dist = distribution(paras, t)

    if not args.quiet:
        show = paras if args.top <= 0 else sorted(paras, key=lambda p: -p.risk)[: args.top]
        print("=" * 88)
        print("逐段明细（按风险降序展示时只列最高 N 段）")
        print("=" * 88)
        for p in show:
            mark = {"高度疑似": "[!!]", "中度疑似": "[! ]", "轻度疑似": "[~ ]", "无风险": "[  ]"}[p.tier]
            print(f"\n{mark} 段{p.index:>3}  {p.chars:>4}字  风险{p.risk:.3f}  {p.tier}")
            print(f"     {p.text[:56]}{'…' if len(p.text) > 56 else ''}")
            s = p.metrics["sub"]
            print(f"     突发{s['burst']:.2f} 连接{s['conn']:.2f} 空转{s['buzz']:.2f} "
                  f"锚点{s['anchor']:.2f} 模糊{s['vague']:.2f} 标点{s['punct']:.2f} 人称{s['human']:.2f}")
            print(f"     CV={p.metrics['cv']:.2f} 句长{p.metrics['mean_len']:.0f} "
                  f"极差{p.metrics['span']:.1f} 自相关{p.metrics['autocorr']:.2f} "
                  f"锚点{p.metrics['anchors']} 标点熵{p.metrics['punct_entropy']:.2f}")
            for h in p.hits:
                print(f"       · {h}")
            for a in dict.fromkeys(p.advice):
                print(f"       → {a}")

    print("\n" + "=" * 88)
    print("四档分布（对齐站点「检测结果」弹窗口径，按字数占比）")
    print("=" * 88)
    for k in ("无风险", "轻度疑似", "中度疑似", "高度疑似"):
        bar = "█" * int(round(dist["pct"][k] / 2))
        print(f"  {k:6s} {dist['pct'][k]:>5.1f}%  {dist['chars'][k]:>6d}字  {bar}")
    print(f"  合计      100.0%  {dist['total_chars']:>6d}字   "
          f"段落 {len(paras)}  标题 {headings}  尾部跳过 {tail_skip}  阈值 {t}")

    risky_chars = dist["chars"]["中度疑似"] + dist["chars"]["高度疑似"]
    # 站点口径：ai_risk = (high+medium+low)/count，三档全部计入
    site_ai_risk = (dist["chars"]["轻度疑似"] + risky_chars) / dist["total_chars"] * 100
    print(f"\n  ★ 站点同口径 ai_risk = {site_ai_risk:.2f}%   "
          f"（=(轻度+中度+高度)/总字数，对应 /v1/docx/status 的 ai_risk 字段）")
    print(f"  中度+高度合计 {risky_chars / dist['total_chars'] * 100:.1f}%  "
          f"（{risky_chars}字，需优先改写）")
    light = dist["chars"]["轻度疑似"]
    print(f"  轻度 {light / dist['total_chars'] * 100:.1f}%（{light}字，能改则改）")
    print(f"  目标 <5%：先把中度/高度清零，再把轻度压到 5% 以下")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"thresholds": t, "distribution": dist,
                       "paragraphs": [asdict(p) for p in paras]},
                      f, ensure_ascii=False, indent=2)
        print(f"\n完整结果 → {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
