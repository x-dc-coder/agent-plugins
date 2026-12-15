---
name: vision-workflow
description: 图像理解、网页截图核验、OCR 文字提取与本地图片批量分析——通过统一模型网关 (127.0.0.1:8320) 的 CLI 调用。当任务涉及看图、识图、图片内容理解、截图验证、图表解读或批量处理图片时使用本技能。
metadata:
  family: info
  role: member
  load-mode: manual
disable-model-invocation: true
---

# Vision Workflow（视觉任务编排 · 网关 CLI 版）

> 2026-10-29 起 Vision-MCP 已退役，本技能改为调用统一网关 CLI。
> 批量任务与多模型横评优先使用 Grok 的 `/vision-workflow` 工作流；本技能覆盖单图与脚本化批量场景。

## 调用方式

```bash
python3 /home/dc/.local/share/model-gateway/scripts/vision_call.py \
  --model <模型> --image <图片路径> \
  [--prompt "<提示词>"] [--max-tokens 4000] [--out <结果.json>]
```

- 无论成功失败都写 `--out` JSON（`ok/content/usage/latency_s/error`）；HTTP 错误时退出码为 2，结果文件仍可读。
- 模型选型（全部已接入网关，费用走账户优惠券/余额）：
  - **日常性价比**：`qwen3-vl-plus`（无思考、亚秒级）
  - **高质量 / 旗舰**：`qwen3.8-flash` / `qwen3.8-max`（思考走独立 reasoning_content，正文干净）
  - **OCR 文档转录**：`qwen-vl-ocr`（38K 窗）或 `deepseek-ocr`（8K 窗、单价比一半，2026-10-29 横评与 qwen-vl-ocr 逐字节等价）
  - **快速文档分析**：`doc-analysis-pro`（伶鹊，无思考、亚秒级）

## 场景 SOP

### A. 单图理解
`--model qwen3.8-flash --prompt "描述这张图：对象/关系/文字/异常点"`，读 `--out` JSON 的 `content` 原样引用，不要脱离结果编造。

### B. 网页截图核验
`--model qwen3-vl-plus --prompt "逐项核验：1) 页面正常加载 2) 无报错弹窗 3) 关键元素可见"`，按返回逐项汇报 pass/fail，fail 项加粗并给修复建议。

### C. OCR 文字提取
`--model qwen-vl-ocr --prompt "逐字转录全部文字，保持原有标点与排版，不要任何解释"`。
**提示词必须包含"保持原有标点与排版"**——实测这句能避免转录时半角标点被转成全角。原样输出 `content`，不要润色。

### D. 批量图片分析
for 循环逐张调用并汇总各 `--out` JSON；大批量或需要多模型横评时改用 Grok 的 `/vision-workflow` 工作流（compare 模式自带评审结论）。

## 注意事项

- DashScope 对图片有最小尺寸要求：1×1 像素会 400，正常截图/照片无影响。
- 开思考的模型（qwen3.8-max / qwen3.8-flash）`max_tokens` 不约束正文长度；需要限长时先 `enable_thinking=false`。
- 网关异常先自查：`curl -s http://127.0.0.1:8320/health`。
