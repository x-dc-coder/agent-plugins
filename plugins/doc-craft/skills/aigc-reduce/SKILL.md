---
name: aigc-reduce
description: >-
  Reduce the AIGC-detection suspicion rate of the user's own DOCX manuscripts
  against Weipu/CNKI-style detectors: locate high-risk paragraphs with a local
  statistical scanner, rewrite them with five calibrated vernacular-rewriting
  rules, apply changes back into the DOCX without touching layout, and verify
  with a platform re-check. Use when asked to 降低 AIGC 率、降 AI 率、
  AIGC 降低、humanize、过 AIGC 检测。当用户要求对本人文稿降低 AIGC 疑似率或
  处理 AIGC 检测报告时使用。
license: MIT
compatibility: Requires Python 3.12+ (uv) and python-docx; platform verification needs a logged-in kuaipaper.com session.
metadata:
  plugin: doc-craft
  version: "0.4.0"
  requires-bins: "uv"
  related-skills: "duplication-reduce,wp-formatter"
---

# AIGC 降率改写工作流

对**用户本人文稿**执行 AIGC 疑似率定位、改写与回写。核心方法论来自 2026-11/12 对 kuaipaper（维普/知网仿版模型）的整篇实测标定，详见 [references/实战手册.md](references/实战手册.md) 与 [references/标定报告.md](references/标定报告.md)。

## 0. 红线（每次触发先读）

1. **仅处理用户本人拥有著作权的文稿**；不得用于替考、代写或掩盖非本人成果。
2. **先降重、后降 AI**：查重率与 AIGC 率是两套独立指标，且降重会抬高 AI 率——顺序颠倒会返工。降重走 `duplication-reduce` 技能。
3. **仿版 ≠ 官方**：仿版平台与官方检测差异约 10 个百分点，本技能产出只作自查底线；终审以学校/期刊指定平台（维普 `vpcs.fanyu.com`、知网 `cx.cnki.net`）为准，回复中必须携带此声明。
4. **不可改写段落**：法律声明、签名行、图表题注、参考文献、学校统一模板。改这些既不规范也不划算。
5. **平台提交须用户确认**：任何向外部网站提交文档的动作（消耗额度/点数）必须先向用户说明并获确认，禁止自动提交。
6. 检测结果与写作质量无关，不得承诺"保证通过"。

## 1. 核心改写规律（实测标定，勿用流行教程）

这套检测器**惩罚书面压缩、奖励白话啰嗦**。五条有效规律：

| # | 规律 | 示例 |
|---|---|---|
| 1 | 抽象名词拆成「的」字白话 | 信息透明化 → 信息的透明；经营低门槛 → 经营条件的简便 |
| 2 | 压缩动词换常用词 | 体现为→表现在；凭借→利用；即可→就可以；无需→不需要 |
| 3 | 术语降级为白话 | 决策依据→参考意见；履约→履行 |
| 4 | 补虚词 | 所、的、以及、所具有的、这些 |
| 5 | 同义重复把句子拉长 | 完整流程 → 全部工作 |

量化口径：「的」字密度从 1–2/百字提到 6–10/百字；改写后字数增加 10–15% 属正常且正确。

**已证伪手段（实测反向，严禁使用）**：口语化短句、破折号插入语、反问句、第一人称自述、正式长句合并、拉大句长极差——这些在这套模型上全部升分。完整证伪对照见实战手册第一节。

## 2. 工具与运行时

统一 `uv run --project plugins/doc-craft python plugins/doc-craft/skills/aigc-reduce/scripts/<script>.py ...`（依赖 python-docx，已声明在插件 pyproject）。

| 脚本 | 用途 |
|---|---|
| `aigc_scan2.py <docx>` | 本地免费自查：定位高风险段（校准模型，原始文档误差约 +3.4pp，改写后可能 −12pp，排序可靠、绝对值以站点为准） |
| `kuaipaper_detect.py` | 平台检测客户端（文件/段落、维普/知网模型；错误码在 body，HTTP 恒 200） |
| `extract_docx.py` / `dump_range.py` / `merge_batches.py` / `list_tier.py` | 段落抽取与批次管理 |
| `apply_rw.py src rewrites out --blocks <blocks.json>` | 按索引回写改写稿 |
| `patch_by_abs.py` | 按绝对索引收尾补丁 |
| `audit` 相关：`diag.py` | 结构核对 |
| `fit_weights.py` / `calibrate_scan2.py` / `make_calib_samples.py` | 模型再标定（需新真值时使用） |
| `browser/submit-detect.mjs` + `browser/poll-status.mjs` | ego-browser 整篇提交与轮询（须已登录，提交前获用户确认） |

## 3. 六阶段 SOP

1. **基线**：`extract_docx.py` 抽段落 → `aigc_scan2.py` 本地扫描，列出高风险段清单。
2. **平台基线**（用户确认后）：`submit-detect.mjs` 整篇提交（FILE/TYPE 两变量切换维普/知网）→ `poll-status.mjs` 轮询。
3. **改写**：只改 `ai_rate ≥ 50%` 段，逐段套五条规律，产出 `rewrites.json`（键为 full-block 索引）。
4. **回写**：`apply_rw.py`（注意三索引空间：完整 blocks / 非空段 / docx 绝对段——换算链见实战手册第五节，**回写后必须抽查错位**）；残余高风险段用 `patch_by_abs.py` 按绝对索引补。
5. **本地复扫**：`aigc_scan2.py` 压到高度/中度清零。
6. **平台验收**：再次整篇提交复测。判据：**<5% 达标；5–10% 只改残余段再压一轮；>10% 回炉重标定**。

真值回归样本（16 条原文/白话对照）在 [references/data/truth-samples-zhiwang.json](references/data/truth-samples-zhiwang.json)，改动手册规律前先跑回归。

## 4. 案例锚点（可信度基准）

维普模型整篇实测：51.97% → 3.32%（高度 0.12%）；知网模型：32.30% → 3.87%（高度 0）；22 天回归漂移 +0.12pp。完整数据见标定报告与实战手册第五节。

## 5. 输出

产物统一落 `<cwd>/skills-output/写作/doc-craft/aigc-reduce/<时间戳>/`：改写对照表、rewrites JSON、回写后 docx、两次检测分数。
