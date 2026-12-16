---
name: duplication-reduce
description: >-
  Reduce the duplicate-text ratio (查重率) of the user's own DOCX manuscripts:
  parse the duplicate-check report HTML to locate flagged passages, rewrite them
  with the empirically ranked three strategies (argument-level rewriting is
  strongest), apply changes back preserving styles/tables, audit structural
  integrity, and re-verify online. Use when asked to 降低查重率、降重、
  查重率降低、处理查重报告、rewrite duplicates。当用户要求对本人文稿降低
  查重率或依据查重报告改写标红段落时使用。
license: MIT
compatibility: Requires Python 3.12+ (uv) and python-docx; online verification needs a logged-in paperyy.com session with free daily quota.
metadata:
  plugin: doc-craft
  version: "0.4.0"
  requires-bins: "uv"
  related-skills: "aigc-reduce,wp-formatter"
---

# 查重率降低改写工作流

对**用户本人文稿**依据查重报告定位标红段落并改写回写。方法论来自 2026-12 对 PaperYY（连续重复阈值 13、灵敏度 65%）的同口径对照实测，详见 [references/降重实战手册.md](references/降重实战手册.md) 与 [references/案例实测记录.md](references/案例实测记录.md)。

## 0. 红线（每次触发先读）

1. **仅处理用户本人拥有著作权的文稿**；本技能做的是"改写表达"，不是掩盖抄袭——引用他人的观点必须保留引注，规范只允许降低**措辞相似度**。
2. **与 AIGC 率解耦**：单纯换词降重不降 AIGC 疑似率（实测基线 71.8% → 换词后 72.4%）。两项指标分开处理，先降重、后降 AI（AIGC 走 `aigc-reduce` 技能）。
3. **结构性文字不改**：封面题名行、学校统一"说明"模板、关键词行、各级标题与表题。这些是查重底噪（案例中占约 5.7 个百分点），为刷比例去改既不规范也不划算。
4. **平台提交须用户确认**：PaperYY 提交消耗每日免费额度，任何提交前必须向用户确认；browser 脚本只接受结算 0.00 元，遇收费/验证码立即停止转人工。
5. 不覆盖原稿文件；每次产出独立副本。
6. 官方口径声明：平台结果仅作自查，终审以学校指定平台为准。

## 1. 三策略决策树（实测排序）

同口径纯文本基线 24.3% 下的对照：

| 策略 | 做法 | 实测 | 适用 |
|---|---|---|---|
| A 词面替换 | 密集同义词替换，保留原句骨架 | 12.9% | 重复串短、时间紧 |
| B 句式重构 | 改语序、主被动、长短句衔接 | 12.2% | A 不够时叠加 |
| **C 论证重写** | 逐段重排逻辑、压缩套话、补机制解释，保留观点/术语/引注编号 | **8.9%** | **首选** |

精修路线：C（8.9%）→ C2 二次精修（DOCX 上传 6.5%）→ C3 定稿（**5.6%**）。C3 残余命中全部为结构性底噪，正文重写部分零标红即止。

要点：逐段先判断它在"解释概念/分析机制/给对策"中的角色，再用**自己的因果链**重写整段；算法是连续 13 字重复判定，词面替换要足够密集才能打断重复串，但易生硬，故首选 C。

## 2. 工具与运行时

统一 `uv run --project plugins/doc-craft python plugins/doc-craft/skills/duplication-reduce/scripts/<script>.py ...`（依赖 python-docx）。

| 脚本 | 用途 |
|---|---|
| `extract_docx_text.py` | DOCX → 纯文本基线 + 段落/表格索引 |
| `parse_paperyy_report.py` | 离线解析查重报告 HTML（比例/字数/重复片段） |
| `check_overlap.py original rewritten` | 本地重叠前筛 + 标红片段残留检查 |
| `apply_rewrites.py` | 按绝对段落下标回写改写稿（键为 rewrites JSON） |
| `audit_docx.py` | 改写前后七项结构完整性审计 |
| `browser/submit.mjs` | ego-browser 提交（config.json 填 mode/file/textFile/title/author；只接受 0.00 元结算） |

改写稿格式：`{ "段落绝对下标": "改写后全文", ... }`，样例见 [references/data/](references/data/) 下 A/B/C/C2/C3 五组案例（含 7 次实测汇总 `benchmark_results.json`）。

## 3. 七阶段 SOP

1. **取同口径基线**：`extract_docx_text.py` 出纯文本；注意 DOCX 上传与粘贴文本的计字口径不同（案例 25.9% vs 24.3%），策略对比只与同口径基线比。
2. **解析报告**：`parse_paperyy_report.py` 读标红片段清单。
3. **定位改写**：只改标红正文段；逐段按策略决策树改写，写 `rewrites.json`。
4. **回写**：`apply_rewrites.py` 按绝对段落下标回写（样式/表格/加粗自动保留）。
5. **审计**：`audit_docx.py` 七项检查（段落数、表格、图片、样式等）。
6. **本地前筛**：`check_overlap.py` 确认标红片段已被打断、无新偶合命中。
7. **平台复测**（用户确认后）：DOCX 直接上传复测，只对残余命中继续精修；正文零标红即收敛。

## 4. 案例锚点

原始 DOCX 25.9% → C 论证重写 8.9% → C3 定稿 **5.6%**（重复 308 字，全部为题名/模板/关键词/标题底噪）。完整链路见案例实测记录。

## 5. 输出

产物统一落 `<cwd>/skills-output/写作/doc-craft/duplication-reduce/<时间戳>/`：报告解析结果、rewrites JSON、回写后 docx、审计结果、前后查重率对照。
