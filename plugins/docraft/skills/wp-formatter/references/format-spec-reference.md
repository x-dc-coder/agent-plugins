# `wp.fmt-spec` 契约速查与学术论文默认预设

> 运行时说明（`wp-formatter` 0.2.0 CLI）：实际规范包使用 `wp.fmt-spec/2` 四件套与 A0–A4 哈希链，由 `wp-formatter template-extract` 提取并发布不可变草稿、由 `wp-formatter template-confirm` 按用户决策签发新规范包，可用 `spec-list`、`spec-get`、`schema-validate` 与 `spec-export` 管理。草稿 `source_table` 中的 `rule_id` 形如 `<style_id>.<attribute>`，`confidence` 取值为 `verified_com`、`verified_xml`、`inferred_low_sample`、`missing_gap`，`source_channel` 取值为 `template_observed`、`user_explicit`、`preset_fallback`、`agent_derived`；所有未决项必须在 `template-confirm --decisions '<JSON_OBJECT>'` 中逐项给出最终值。以下章节保留规则语义、`expected` 写法与推荐默认值的参考信息，实际签发与执行以 `source_table` 规则行和 CLI 返回为准。

本文件是 `wp-formatter` Agent 构造 `FormatSpec` 时的唯一速查入口。规则字段示例使用 `schema_version: "wp.fmt-spec/1"` 兼容语义作为速查写法；实际 0.2.0 运行时规范包以 `wp.fmt-spec/2` 为准，不依赖 `SchoolConfig`、学校 YAML 或项目源码。

## 1. 顶层与规则结构

```json
{
  "schema_version": "wp.fmt-spec/1",
  "name": "academic-paper-default",
  "document": null,
  "rules": [
    {
      "rule_id": "body-font",
      "category": "style",
      "attribute": "font",
      "expected": {"target": "style", "style": "Body Text", "value": "宋体"},
      "confidence": "confident",
      "source": {"channel": "agent_inline"}
    }
  ],
  "confirmation": {"status": "agent_inline"}
}
```

- `rule_id` 必须唯一并保持稳定；`plan_hash` 与 `spec_sha256` 由内核计算，Agent 不得自行编造。
- `confidence` 表示证据置信度。存在未决缺口或冲突时，规范必须经 `wp-formatter template-confirm <spec_id> --decisions '<JSON_OBJECT>' --confirmed-by <NAME>` 签发。
- `expected` 有两种等价写法：直接值，或 `{"value": 实际值, "selector": {...}}`。页面、表格、目录等对象型规则通常直接写对象。
- 段落选择器支持 `text`、`text_sha256`、`style`；`target: "style"` 表示修改样式定义。`chain: true` 仅用于连续段落的 `keep_next` 链。
- 样式名一律使用标准英文名：`Normal`、`Body Text`、`First Paragraph`、`Heading 1`、`Heading 2`、`Heading 3`、`Source Code`。内核负责兼容中文 Word 的 `正文`、`正文文本`、`首行`、`标题 1` 等本地化名称。

## 2. 规则路由与 `expected` 契约

### 2.1 样式与段落

| 触发类别 | 常用 `attribute` | `expected` | 相位 / 引擎 |
|---|---|---|---|
| `style`、`styles`，或 `normal`、`body_text`、`heading_1..3` | `font` | 东亚字体名，如 `"宋体"` | S2 / COM |
| 同上 | `latin_font` | 西文字体名，如 `"Times New Roman"` | S2 / COM |
| 同上 | `font_size` | 磅数，如 `12`、`14` | S2 / COM |
| 同上 | `bold`、`italic` | 布尔值 | S2 / COM |
| 同上 | `line_spacing` | 倍数 `1.5`，或 `{"rule":"exact","pt":22}`、`{"rule":"atLeast","pt":18}` | S2 / COM |
| 同上 | `space_before`、`space_after` | 磅数，或 `{"lines": 1.5}` | S2 / COM |
| 同上 | `first_line_indent`、`left_indent` | 字符数，如 `2`、`1.5` | S2 / COM |
| 同上 | `alignment` | `left`、`center`、`right`、`justify` | S2 / COM |
| 同上 | `keep_next` | 布尔值；段落规则可加 `chain: true` | S2 或 S3 / COM |
| `paragraph`、`run` | 上述格式属性 | 直接值或 `{"value": ..., "selector": ...}` | S3 / COM |

样式规则示例：

```json
{"rule_id":"h1-font","category":"style","attribute":"font","expected":{"target":"style","style":"Heading 1","value":"黑体"}}
```

段落规则示例：

```json
{"rule_id":"abstract-keep","category":"paragraph","attribute":"keep_next","expected":{"value":true,"selector":{"text":"摘要"},"chain":true}}
```

### 2.2 页面尺寸与页边距

触发条件：`category` 为 `page`、`page_setup`、`margins`，或 `attribute` 为 `page_setup`、`page_margins`、`margins`、`page_size`。

| `expected` 字段 | 含义 | 默认 / 单位 |
|---|---|---|
| `width_cm` | 页面宽度 | 默认 `21.0` cm |
| `height_cm` | 页面高度 | 默认 `29.7` cm |
| `top_cm`、`bottom_cm` | 上、下页边距 | 仅在显式传入时修改 |
| `left_cm`、`right_cm` | 左、右页边距 | 仅在显式传入时修改 |
| `header_cm`、`footer_cm` | 页眉、页脚距页面边缘 | 仅在显式传入时修改 |

内核按 `twips = round(cm * 566.929)` 写入所有 `w:sectPr`，比较容差为 `15 twips`。未显式传入的边距保持原值。

```json
{"rule_id":"page","category":"page","attribute":"page_setup","expected":{"width_cm":21.0,"height_cm":29.7,"top_cm":2.5,"bottom_cm":2.5,"left_cm":2.5,"right_cm":2.5,"header_cm":1.5,"footer_cm":1.5}}
```

### 2.3 分栏

触发条件：`category: "columns"`，或 `attribute` 为 `columns`、`section_columns`、`continuous_sections`。相位为 S0，纯 XML 执行。

```json
{
  "rule_id": "columns",
  "category": "columns",
  "attribute": "columns",
  "expected": {
    "body": {"count": 2, "space_twips": 720, "separator": false, "start_markers": ["第一章 绪论"]},
    "full_width_kinds": ["table", "figure", "caption"],
    "keep_blocks_together": true
  }
}
```

`body.count` 支持 `1`、`2`、`3`；`full_width_kinds` 仅支持 `table`、`figure`、`caption`。连续分节符禁止携带页码重启。

### 2.4 封面

触发条件：`category: "cover"`，或 `attribute` 为 `cover_merge`、`cover_styles`、`style_isolation`。相位为 S1，COM 执行。

```json
{
  "rule_id": "cover",
  "category": "cover",
  "attribute": "cover_merge",
  "expected": {
    "cover_doc": "<ABS_PATH>/cover.docx",
    "style_prefix": "Cover_",
    "force_page_size": false,
    "cover_text": "论文封面"
  }
}
```

`cover_doc` 必须是可访问的绝对路径。封面样式隔离与正文样式恢复由内核完成。

### 2.5 页眉

触发条件：`category` 为 `header`、`footer`、`header_footer`，或 `attribute` 为 `styleref`、`header_text`、`header_mode`、`odd_even`、`split_header`。相位为 S4，COM 执行。

```json
{
  "rule_id": "header",
  "category": "header",
  "attribute": "header_mode",
  "expected": {
    "mode": "split",
    "start_section": 2,
    "cover_section_count": 1,
    "odd": {"left": {"text": "学校名称"}, "right": {"styleref": "Heading 1"}},
    "even": {"left": {"styleref": "Heading 1"}, "right": {"text": "学校名称"}},
    "east_asia_font": "宋体",
    "latin_font": "Times New Roman",
    "size_pt": 10.5,
    "align": "center",
    "underline": true
  }
}
```

内容描述支持字符串、`{"text":"..."}`、`{"styleref":"Heading 1"}`；奇偶页模式可使用 `left` / `right` 分栏描述。

### 2.6 分节页码

触发条件：`category` 为 `page_number`、`pagination`、`section_page`，或 `attribute` 为 `page_start`、`page_number`、`pg_num_type`、`number_style`。相位为 S4，COM 执行。

```json
{
  "rule_id": "page-numbers",
  "category": "page_number",
  "attribute": "page_number",
  "expected": {
    "sections": [
      {"index": 1, "role": "cover", "exclude": true},
      {"index": 2, "role": "body", "style": "arabic", "start": 1}
    ]
  }
}
```

- `index` 从 `1` 开始，必须覆盖实际需要处理的节。
- `style` 支持 `arabic`、`roman`、`none`；罗马数字可用 `case: "lower"` 或 `"upper"`。
- `continuous: true` 或 `section_start: 0` 的节禁止 `pgNumType` 与页码重启。
- 页码始终由内核居中写入；`east_asia_font`、`latin_font`、`size_pt`、`bold` 可选。

### 2.7 表格列宽

触发条件：`attribute` 为 `column_widths`、`table_widths`、`widths`。相位为 S5，XML 执行。

```json
{"rule_id":"table-widths","category":"table","attribute":"column_widths","expected":{"font_size":9,"total_width_twips":9072}}
```

未写宽度时，内核按表格所在节的 `w:pgSz`、`w:pgMar` 与 `w:cols` 派生净栏宽：单栏为页宽减左右边距，多栏再扣除栏间距（`w:space` 缺省 720 twips）后整除栏数。显式 `total_width_twips`、`max_width_twips` 或 `content_width_dxa` 覆盖该派生值。A4、左右各 2.5 cm、单栏时约为 `9072` twips。可选 `font_size`（默认 `9`）用于按视觉宽度估算列宽配比。

### 2.8 三线表与表格布局

触发条件：`category: "table_layout"`，或 `attribute` 为 `table_borders`、`table_layout`、`repeating_header`。相位为 S5，XML 执行。

```json
{
  "rule_id": "table-layout",
  "category": "table_layout",
  "attribute": "table_borders",
  "expected": {
    "borders": "three_line",
    "repeating_header": true,
    "cant_split": true,
    "keep_next": true,
    "cell_v_align": "center",
    "cell_align": "center",
    "header_bold": true,
    "header_no_wrap": true,
    "font": "宋体",
    "latin_font": "Times New Roman",
    "font_size": 9,
    "space_after_table_pt": 6
  }
}
```

- `borders: "three_line"`：表格上下线为 `single/12/0/auto`，左右线、内部横线、内部竖线为 `none/0/0/auto`；首行单元格底线为 `single/6/0/auto`，非首行清除单元格上下边框。
- `borders: "single"`：保留既有统一单线边框能力。
- `repeating_header` 写入首行 `w:tblHeader`；`cant_split` 写入每行 `w:cantSplit`；`keep_next` 将表前段落与表格保持同页。
- 表内排版参数（均为可选，设置后才会检查与写入）：`cell_v_align`（如 `"center"`）设置单元格垂直对齐；`cell_align`（如 `"center"`）设置表内段落水平对齐并清零首行/左缩进；`header_bold` 加粗表头行；`header_no_wrap` 为表头行写入 `w:noWrap`；`font` / `latin_font` / `font_size` 统一表内文字字体字号及单倍行距、零段前段后。
- `space_after_table_pt` 默认 `6`，为表格后的首个正文段设置最小段前间距；已有更大间距时保持原值。设为 `0` 或 `null` 时关闭该间距处理。该值不改变表格内部单元格段距。
- 文档没有数据表时，规则直接通过，不产生操作。

### 2.9 原生图表题注（`caption_seq`）

触发条件：`category` 为 `figure_caption`、`table_caption`，或 `attribute` 为 `caption_seq`、`captions`。相位为 S5（由纯 XML 处理器按确定性次序落盘，与 `figures_and_captions`、`repair_cross_references` 无缝协同）。

```json
{
  "rule_id": "captions",
  "category": "figure_caption",
  "attribute": "caption_seq",
  "expected": {
    "figure_label": "图",
    "table_label": "表",
    "include_chapter": false,
    "separator": "-",
    "figure_position": "below",
    "table_position": "above",
    "suppress_field_update": true
  }
}
```

- `fonts` 可省略。省略时题注字体跟随 `figures_and_captions` 的 `figure_caption` / `table_caption`；仅提供 `caption_seq.fonts` 时仍按该字体回退；两者同时提供时，`figures_and_captions` 的同名字段优先，`fonts` 只补缺。
- **双编号模式**：
  - `include_chapter: false`：全篇连续单数字编号（`图 1`、`表 1`），不按章重置，书签命名为 `_RefFig1`、`_RefTbl1`。
  - `include_chapter: true`：按一级标题章号编号（`图 1-1`、`表 1-1`），默认随章重置（`SEQ ... \s 1`），书签命名为 `_RefFig1_1`、`_RefTbl1_1`。
- **书签精确边界**：`_RefFig*` / `_RefTbl*` 书签严格只包裹编号部分（无章号时只框 `SEQ` 域；有章号时框 `{chapter}{separator}` + `SEQ` 域），绝不包裹 `"图 "` / `"表 "` 标签及后续说明文字；`SEQ` 域静态显示准确序号且 `dirty=False`。
- **与 `note_style` 的区分**：`caption_seq` 负责图题（图下方）与表题（表上方）的 `SEQ` 自动编号与书签；图/表下方的说明性注释行（`注：...` / `资料来源：...` / `Note:...`）不参与 `SEQ` 编号，由 `figures_and_captions.note_style` 单独排版。

### 2.10 正文段内交叉引用（`crossref` / `ref_targets`）

触发条件：`category` 为 `crossref`、`caption_crossref`，或 `attribute` 为 `ref_targets`、`crossref`、`cross_reference`。相位为 S5（依赖 `apply_captions_and_bookmarks` 生成的题注书签，XML 执行）。

```json
{"rule_id":"refs","category":"crossref","attribute":"ref_targets","expected":{"require_complete":true}}
```

- 同时支持单数字（`如图1所示`、`汇总于表1`、`图2(b)`、`图3`）与章-序（`如图 1-1 所示`、`见表 2-3`）引用，支持跨 `<w:r>` 拆分与同段多次引用同一目标（如 `结合表1与图2...（图2(b)）`）。
- 仅替换编号数字区间为 `<w:hyperlink w:anchor="...">` 包裹的 `REF ... \h \* MERGEFORMAT` 域（`dirty=False`，完整保留原 run 的 `rPr` 字体字号），只匹配文档中实际存在对应 `_RefFig*` / `_RefTbl*` 书签的目标（不误伤年份、小数或无关数字），自动跳过题注自身、表格单元格、代码块、数学公式及参考文献列表。

### 2.11 目录

触发条件：`category` 为 `toc`、`table_of_contents`，或 `attribute` 为 `toc`、`toc_entries`、`toc_consistency`、`field_results`、`stale_fields`、`field_update`。相位为 S6，COM 执行。

```json
{
  "rule_id": "toc",
  "category": "toc",
  "attribute": "toc_consistency",
  "expected": {
    "enabled": true,
    "depth": 3,
    "page_break_before": true,
    "insert_before_text": "1 引言",
    "insert_before_pattern": "^1\\s+引\\s*言",
    "title_text": "目  录",
    "title_size_pt": 16,
    "title_bold": true,
    "title_east_asia_font": "黑体",
    "title_latin_font": "Times New Roman",
    "levels": {
      "1": {"east_asia_font": "黑体", "latin_font": "Times New Roman", "size_pt": 14, "bold": true},
      "2": {"east_asia_font": "宋体", "latin_font": "Times New Roman", "size_pt": 12}
    },
    "entries": [{"text": "绪论", "level": "1", "page": 1}]
  }
}
```

`levels` 支持 `first_line_indent_chars`、`left_indent_chars`；`hyperlink` 可单独指定字体。`page_break_before`（默认 `true`）在自动插入目录标题段时设置段前分页（`PageBreakBefore = true`），使目录独立成页并与前置摘要/联系方式分隔。当 `enabled: true` 且文档尚无目录（`TablesOfContents.Count == 0`）时，COM 侧会在 `insert_before_text` / `insert_before_pattern` 匹配段落前（若其前一段是分节符段，则插在该分节符段之前使目录留在前置节；未提供锚点则插在文档顶部）自动插入目录标题段（默认 `"目  录"`，居中黑体加粗）并调用 `TablesOfContents.Add` 生成目录域（深度由 `depth` 指定，默认 `3`）。目录更新后内核按 story 刷新域，并拒绝过期域结果。

### 2.12 参考文献列表（`format_references`）

触发条件：`category` 为 `references`、`reference_list`、`bibliography`，或 `attribute` 为 `references_format`、`reference_list`、`bibliography`。相位为 S5（注册表标记 `com`，由纯 XML 处理器落盘并校验 `xml.references_format`）。

```json
{
  "rule_id": "references",
  "category": "references",
  "attribute": "references_format",
  "expected": {
    "auto_numbering": true,
    "font": "宋体",
    "latin_font": "Times New Roman",
    "font_size": 10.5,
    "alignment": "justify",
    "first_line_indent": 0,
    "left_indent": 2,
    "hanging_indent": 2,
    "line_spacing": 1.15,
    "space_before": 0,
    "space_after": 0
  }
}
```

- 仅作用于「参考文献 / References / Bibliography」标题到下一一级标题（或「附录 / 致谢」）之间的文献条目；文献标题与后续章节（如附录、致谢）保持原样。
- `auto_numbering: true`：在 `word/numbering.xml` 中自动创建/复用 `lvlText="[%1]"`、`numFmt="decimal"`、`start="1"`、`suff="tab"` 且 `left`/`hanging >= 440 twips`（按 `left_indent`/`hanging_indent` 换算并取最小 `440 twips`）的 Word 原生自动编号列表，并补齐 `[Content_Types].xml` 与 `word/_rels/document.xml.rels` 声明；同时剥离条目段首静态 `[n]` 及前导空格、写入 `w:numPr` 并移除段级 `w:ind`（防止两位数 `[10]+` 触发 tab 跳格大缩进）。已转换后按连续带 `w:numPr` 的非空段落顺序识别 `1..N`，保持严格幂等。
- `auto_numbering: false`（未传时默认）：保留静态 `[n]`，在条目段显式写入 `w:firstLine` / `w:firstLineChars`、`w:left` / `w:leftChars`、`w:hanging` / `w:hangingChars`，并清除 run 级 `*Theme` 字体绑定。
- 文档无参考文献条目时，规则直接满足，不产生操作。

### 2.13 正文引用角标与交叉引用（`format_citations`）

触发条件：`category` 为 `citation`、`citations`，或 `attribute` 为 `citation_format`、`citations`、`citation_superscript`。相位为 S5（依赖 `format_references` 产生的 `reference_list`，由纯 XML 处理器落盘并校验 `xml.citation_format`）。

```json
{
  "rule_id": "citations",
  "category": "citations",
  "attribute": "citation_format",
  "expected": {
    "superscript": true,
    "normalize_gbt": true,
    "crossref": true,
    "skip_tables": true,
    "skip_code": true
  }
}
```

- 仅处理参考文献标题之前的正文段落，且仅当引用组内全部编号均存在于文献表 `{1..N}` 时才改写（不误伤 `[0, 1]` 等数值区间）。
- 自动跳过 `m:oMath` 数学公式与行内代码字符样式（如 `VerbatimChar*`）；`skip_tables` / `skip_code` 默认均为 `true`。
- `normalize_gbt: true` 支持跨 run 合并并按 GB/T 7714 归一化（如 `[1, 2, 3]` → `[1-3]`、`[3, 4]` → `[3,4]`）。
- `crossref: true`（默认开启）自动联动文献编号模式：
  - 当参考文献区已使用 `w:numPr` 自动编号（如 `references` 开启 `auto_numbering: true`）时，在每条文献段上创建整段书签 `_RefPara<n>`（`bookmarkStart` 位于 `pPr` 之后、段尾落 `bookmarkEnd`），并将正文引用注入 `w:hyperlink(anchor="_RefPara<n>")` + `REF _RefPara<n> \r \h \* MERGEFORMAT`（`dirty=False` 保留准确数字文本与上标）；
  - 当参考文献保留静态 `[n]` 时，为数字补充 `_Ref<n>` 书签并将正文引用替换为 `REF _Ref<n> \h \* MERGEFORMAT` 超链接域。
  - S5 写入书签与 REF 超链接后，S6 通过 Word COM 执行 `Fields.Update` 刷新域结果；S7 在域刷新后恢复并核对 REF 超链接包装，避免域更新破坏正文引用的可点击结构。

### 2.14 代码块与伪代码优化（`format_code_blocks`）

触发条件：`category` 为 `code_block`、`code_blocks`，或 `attribute` 为 `code_block_format`、`code_blocks`。相位为 S5（由纯 XML 处理器落盘并校验 `xml.code_block_format`，结构拆段采用 `local_text_window` 策略）。

```json
{
  "rule_id": "code-blocks",
  "category": "code_blocks",
  "attribute": "code_block_format",
  "expected": {
    "style": "Source Code",
    "split_lines": true,
    "font": "宋体",
    "latin_font": "Consolas",
    "font_size": 9,
    "line_spacing": {"rule": "exact", "pt": 11},
    "alignment": "left",
    "first_line_indent": 0,
    "left_indent": 0,
    "space_before": 0,
    "space_after": 0,
    "shading_fill": "F6F8FA",
    "keep_lines": false,
    "strip_pseudocode_line_numbers": false,
    "clean_pseudocode_cjk_spaces": false,
    "border": {"val": "single", "sz": 4, "space": 4, "color": "D0D7DE"}
  }
}
```

- 匹配 `pStyle` 为 `style`（默认 `"Source Code"`，自动兼容 `"SourceCode"`）的段落；无代码块时直接满足。
- `split_lines: true` 将段落内 run 中的软回车 `w:br` 拆分为逐行独立段落，完整保留 `pPr`、`rPr` 与语法高亮字符样式/颜色。
- 统一设置 9pt 字号、11pt 固定行距、左对齐、零首行/左缩进、淡灰底纹（`F6F8FA`）与细灰外框（`single/sz=4/space=4/D0D7DE`）；默认 `keep_lines: false`（移除 `w:keepLines`，避免出现段首黑点并允许长代码跨页），同时将 `between` 设为 `none` 并清理 `bar`，消除行间多余连线。
- 可选伪代码清洗开关（均默认 `false`，按需开启；仅作用于包含中文字符的连续 `Source Code` 段落组，不误伤纯英文编程语言代码）：
  - `strip_pseudocode_line_numbers: true`：剥离每行行首序号 `^\s*\d+\.\s+`，并保留序号后的额外缩进空格（如 `"5.      IF ..."` 保留缩进空格）。
  - `clean_pseudocode_cjk_spaces: true`：清理中文伪代码块中英文/数学符号间多余空格，同时严格保留行首缩进空格。

### 2.15 图表与题注格式（`format_figures_and_captions`）

触发条件：`category` 为 `figure_table_caption`、`caption_style`、`figures`，或 `attribute` 为 `figure_caption_style`、`caption_alignment`、`figures_and_captions`。相位为 S5（由纯 XML 处理器落盘并校验 `xml.figures_and_captions`）。

```json
{
  "rule_id": "figures-and-captions",
  "category": "figures",
  "attribute": "figures_and_captions",
  "expected": {
    "center_figures": true,
    "figure_caption": {
      "align": "center",
      "italic": false,
      "font": "宋体",
      "latin_font": "Times New Roman",
      "font_size": 9,
      "bold": false,
      "space_before": 3,
      "space_after": 6,
      "bilingual_gap_pt": 0,
      "line_spacing": 1.0
    },
    "table_caption": {
      "align": "center",
      "italic": false,
      "font": "黑体",
      "latin_font": "Times New Roman",
      "font_size": 9,
      "bold": true,
      "space_before": 6,
      "space_after": 3,
      "bilingual_gap_pt": 0,
      "line_spacing": 1.0
    },
    "image_scale": {
      "enabled": true,
      "max_width_ratio": 0.92,
      "max_height_ratio": 0.55
    },
    "note_style": {
      "align": "left",
      "italic": false,
      "font": "宋体",
      "latin_font": "Times New Roman",
      "font_size": 7.5,
      "bold": false,
      "space_before": 2,
      "space_after": 6
    }
  }
}
```

- `center_figures: true` 将图片段居中、清零首行缩进，并将 `lineRule="exact"` 的精确行距放宽为 `atLeast` 以防图片上下被裁剪。
- 为图题注（`ImageCaption` / `Caption`，不含表题）与表题注（`TableCaption` / 紧邻表格上方的 `表 N` / `Table N` 段或 `SEQ 表` 题注段）分别统一对齐、零首行缩进、字体字号、显式关闭斜体（`i=0`、`iCs=0`），并移除 `styles.xml` 中题注样式的斜体定义。文档无图片或题注时直接满足。
- `figure_caption` 默认 `space_before: 3`、`space_after: 6`、`bilingual_gap_pt: 0`、`line_spacing: 1.0`；`table_caption` 默认 `space_before: 6`、`space_after: 3`、`bilingual_gap_pt: 0`、`line_spacing: 1.0`。单位均为磅，行距为倍数。
- 中文主题注与紧邻的英文副题注（如 `Fig. 1` / `Figure 1`、`Table 1` / `Tab. 1`）按同一题注组处理：`bilingual_gap_pt` 控制主副题注之间的内部间距，`space_before` / `space_after` 控制整组外侧间距，不在主副题注之间叠加额外段距；主副题注均应用对应题注的字体、字号、行距与去斜体规则。
- `image_scale` 默认 `{"enabled": true, "max_width_ratio": 0.92, "max_height_ratio": 0.55}`，按图片所在节的内容区净宽、净高限制尺寸；只缩小不放大，并始终保持原始纵横比。兼容旧配置 `figures.expected.auto_scale: true`；`enabled: false` 时关闭自动缩放。`image_scale` 与旧 `auto_scale` 同时出现时，以新配置 `image_scale` 为准。
- **职责区分**：`caption_seq`（§2.9）负责将图题/表题升级为原生 `SEQ` 域并生成书签；`figures_and_captions` 负责图表居中、图片缩放与题注排版；可选 `note_style` 专门识别紧邻 `<w:tbl>` 下方 1–2 个非空段或图题段下方 1 个非空段中，以 `注：` / `注:` / `资料来源：` / `数据来源：` / `Note:` 开头的**图注/表注说明行**，统一写入零首行缩进、去斜体、指定字体字号与对齐/段距（严格幂等），与原生题注互不混淆。

### 2.16 中英文混排空格清理（`clean_cjk_latin_spacing`）

触发条件：`category` 为 `typography`、`cjk_latin_spacing`，或 `attribute` 为 `cjk_latin_spacing`、`clean_cjk_latin_spaces`。相位为 S5（由纯 XML 处理器落盘并校验 `xml.cjk_latin_spacing`）。

```json
{
  "rule_id": "cjk-latin-spacing",
  "category": "typography",
  "attribute": "cjk_latin_spacing",
  "expected": {
    "fix_cn_quotes": true,
    "math_inline_spacing": "preserve"
  }
}
```

- `fix_cn_quotes: true`（默认开启）将中文语境中的引号规范为中文全角引号，避免中英文引号混用。
- `math_inline_spacing` 默认 `"preserve"`，保留行内数学式原有空格；设为 `"strip"` 时清理行内数学式相关空格。该选项只控制行内数学式空格处理，不删除公式内容或改变公式语义。
- 自动清理中文字符与英文/数字及常见数学/标点/单位符号（位于 CJK 右侧的 `[%‰°±≤≥≠≈×÷·μσβγληαδθλπω∑∏√∞\[\(\{]` 与位于 CJK 左侧的 `[%‰°±≤≥≠≈×÷·μσβγληαδθλπω\]\)\}]`）边界的普通空格及不间断空格（`\u00a0`），支持跨 `w:r` 边界删除（如 `超出 [P1, P99] 区间`、`1% 与`、`均值 μ 与`、`变换 x'`）。
- 严格保护以下区域不被误删：包含 `SEQ` 域的原生题注段落（保护 `"图 1 说明"` 中的规范空格）、代码块段落（`Source Code`）、行内代码字符样式（`VerbatimChar*` / `CodeChar` / `*tok`）及其两侧空格、数学公式（`m:oMath` / `m:oMathPara`）、URL 与 Email 及其邻接空格、参考文献列表区域、以及纯英文/英文为主段落（ASCII 字母占比 > 70%）。

### 2.17 公式编号三列表（`format_formulas`）

触发条件：`category` 为 `formula`、`formulas`、`equation`，或 `attribute` 为 `formula_table`、`formula_numbering`、`formulas`。相位为 S5（由纯 XML 处理器落盘并校验 `xml.formula_format`，结构变更为 `local_text_window`）。

```json
{
  "rule_id": "formulas",
  "category": "formulas",
  "attribute": "formula_table",
  "expected": {
    "left_col_cm": 1.8,
    "right_col_cm": 1.8,
    "font": "宋体",
    "latin_font": "Times New Roman",
    "font_size": 12
  }
}
```

- 严格仅作用于 `w:body` 直接子节点：将独立公式段（含 `m:oMathPara` 或短 `m:oMath`）与紧随其后的 `(N)` / `（N）` 编号段合并为无边框固定列宽三列表（左列空白、中列公式居中、右列编号右对齐，垂直居中）。
- `available_width_cm` 可选。未写 `total_width_twips` / `max_width_twips` / `available_width_cm` 时，按公式表所在节的页面宽度、左右边距和分栏净宽派生，双栏不再落入固定 `9000` twips。配合 `wp-formatter bootstrap` 自动把 Markdown 中的 `$$ ... \tag{N} $$` 拆为公式与编号段（fenced code block 内保持原样）。文档无未转换独立公式对时直接满足。

### 2.18 前置分节符插入（`insert_section_breaks`）

触发条件：`category` 为 `section_break`、`section_breaks`、`sections`，或 `attribute` 为 `section_breaks`、`insert_section_breaks`。相位为 S0，纯 XML 执行并校验 `xml.section_breaks`。

```json
{
  "rule_id": "section-breaks",
  "category": "section_breaks",
  "attribute": "insert_section_breaks",
  "expected": {
    "breaks": [
      {"before_text": "1 引言", "before_pattern": "^1\\s+引\\s*言", "type": "nextPage"}
    ]
  }
}
```

- 按 `before_text`（去空白精确匹配）或 `before_pattern`（正则匹配）定位锚点段落，在其前插入独立分节段（`<w:p><w:pPr><w:sectPr>...</w:sectPr></w:pPr></w:p>`）；锚点前已存在分节符段时幂等跳过。
- `type` 支持 `nextPage`（默认）、`continuous`、`evenPage`、`oddPage`；仅复制文末 `pgSz` 与 `pgMar`，不写入 `pgNumType`（页码样式留给 S4 `page-numbers` 控制）。

## 3. 学术论文默认标准内置参数

内核内置同名预设 `academic-paper-default`。构造规范时写 `extends: "academic-paper-default"`（或预设名列表），只提交差异规则。子规范覆盖父预设的标量字段；对象字段深合并；`rules` 按 `rule_id` 合并，未出现的新规则追加到末尾。未知预设名与循环继承会直接报错。不写 `extends` 的既有规范保持原样。

**继承规则：用户未显式指定的格式项必须自动继承本默认基线；用户显式指定的参数覆盖对应项。** 下面的 JSON 就是内置预设的权威内容。题注字体只在 `figures-and-captions` 声明一次，`captions` 不再重复 `fonts`。`table-widths` 不写死内容区宽度，由所在节页面与分栏净宽派生。

以下预设适用于单节正文。执行 `wp-formatter inspect` 后，若文档有多个节，必须将 `page-numbers` 规则的 `sections` 扩展为实际节列表；封面节使用 `exclude: true`，正文节使用 `style: "arabic"`、`start: 1`。连续节必须标记 `continuous: true`。

```json
{
  "schema_version": "wp.fmt-spec/1",
  "name": "academic-paper-default",
  "document": null,
  "rules": [
    {
      "rule_id": "page-setup",
      "category": "page",
      "attribute": "page_setup",
      "expected": {
        "width_cm": 21.0,
        "height_cm": 29.7,
        "top_cm": 2.5,
        "bottom_cm": 2.5,
        "left_cm": 2.5,
        "right_cm": 2.5,
        "header_cm": 1.5,
        "footer_cm": 1.5
      }
    },
    {
      "rule_id": "normal-font",
      "category": "style",
      "attribute": "font",
      "expected": {"target": "style", "style": "Normal", "value": "宋体"}
    },
    {
      "rule_id": "normal-latin-font",
      "category": "style",
      "attribute": "latin_font",
      "expected": {"target": "style", "style": "Normal", "value": "Times New Roman"}
    },
    {
      "rule_id": "normal-size",
      "category": "style",
      "attribute": "font_size",
      "expected": {"target": "style", "style": "Normal", "value": 12}
    },
    {
      "rule_id": "normal-line-spacing",
      "category": "style",
      "attribute": "line_spacing",
      "expected": {"target": "style", "style": "Normal", "value": 1.5}
    },
    {
      "rule_id": "body-font",
      "category": "style",
      "attribute": "font",
      "expected": {"target": "style", "style": "Body Text", "value": "宋体"}
    },
    {
      "rule_id": "body-latin-font",
      "category": "style",
      "attribute": "latin_font",
      "expected": {"target": "style", "style": "Body Text", "value": "Times New Roman"}
    },
    {
      "rule_id": "body-size",
      "category": "style",
      "attribute": "font_size",
      "expected": {"target": "style", "style": "Body Text", "value": 12}
    },
    {
      "rule_id": "body-line-spacing",
      "category": "style",
      "attribute": "line_spacing",
      "expected": {"target": "style", "style": "Body Text", "value": 1.5}
    },
    {
      "rule_id": "body-first-line-indent",
      "category": "style",
      "attribute": "first_line_indent",
      "expected": {"target": "style", "style": "Body Text", "value": 2}
    },
    {
      "rule_id": "body-alignment",
      "category": "style",
      "attribute": "alignment",
      "expected": {"target": "style", "style": "Body Text", "value": "justify"}
    },
    {
      "rule_id": "first-paragraph-font",
      "category": "style",
      "attribute": "font",
      "expected": {"target": "style", "style": "First Paragraph", "value": "宋体"}
    },
    {
      "rule_id": "first-paragraph-latin-font",
      "category": "style",
      "attribute": "latin_font",
      "expected": {"target": "style", "style": "First Paragraph", "value": "Times New Roman"}
    },
    {
      "rule_id": "first-paragraph-size",
      "category": "style",
      "attribute": "font_size",
      "expected": {"target": "style", "style": "First Paragraph", "value": 12}
    },
    {
      "rule_id": "first-paragraph-line-spacing",
      "category": "style",
      "attribute": "line_spacing",
      "expected": {"target": "style", "style": "First Paragraph", "value": 1.5}
    },
    {
      "rule_id": "first-paragraph-indent",
      "category": "style",
      "attribute": "first_line_indent",
      "expected": {"target": "style", "style": "First Paragraph", "value": 2}
    },
    {
      "rule_id": "first-paragraph-alignment",
      "category": "style",
      "attribute": "alignment",
      "expected": {"target": "style", "style": "First Paragraph", "value": "justify"}
    },
    {
      "rule_id": "heading-1-font",
      "category": "style",
      "attribute": "font",
      "expected": {"target": "style", "style": "Heading 1", "value": "黑体"}
    },
    {
      "rule_id": "heading-1-latin-font",
      "category": "style",
      "attribute": "latin_font",
      "expected": {"target": "style", "style": "Heading 1", "value": "Times New Roman"}
    },
    {
      "rule_id": "heading-1-size",
      "category": "style",
      "attribute": "font_size",
      "expected": {"target": "style", "style": "Heading 1", "value": 14}
    },
    {
      "rule_id": "heading-1-bold",
      "category": "style",
      "attribute": "bold",
      "expected": {"target": "style", "style": "Heading 1", "value": true}
    },
    {
      "rule_id": "heading-1-space-before",
      "category": "style",
      "attribute": "space_before",
      "expected": {"target": "style", "style": "Heading 1", "value": 12}
    },
    {
      "rule_id": "heading-1-space-after",
      "category": "style",
      "attribute": "space_after",
      "expected": {"target": "style", "style": "Heading 1", "value": 6}
    },
    {
      "rule_id": "heading-1-keep-next",
      "category": "style",
      "attribute": "keep_next",
      "expected": {"target": "style", "style": "Heading 1", "value": true}
    },
    {
      "rule_id": "heading-2-font",
      "category": "style",
      "attribute": "font",
      "expected": {"target": "style", "style": "Heading 2", "value": "黑体"}
    },
    {
      "rule_id": "heading-2-latin-font",
      "category": "style",
      "attribute": "latin_font",
      "expected": {"target": "style", "style": "Heading 2", "value": "Times New Roman"}
    },
    {
      "rule_id": "heading-2-size",
      "category": "style",
      "attribute": "font_size",
      "expected": {"target": "style", "style": "Heading 2", "value": 12}
    },
    {
      "rule_id": "heading-2-bold",
      "category": "style",
      "attribute": "bold",
      "expected": {"target": "style", "style": "Heading 2", "value": true}
    },
    {
      "rule_id": "heading-2-space-before",
      "category": "style",
      "attribute": "space_before",
      "expected": {"target": "style", "style": "Heading 2", "value": 6}
    },
    {
      "rule_id": "heading-2-space-after",
      "category": "style",
      "attribute": "space_after",
      "expected": {"target": "style", "style": "Heading 2", "value": 6}
    },
    {
      "rule_id": "heading-2-keep-next",
      "category": "style",
      "attribute": "keep_next",
      "expected": {"target": "style", "style": "Heading 2", "value": true}
    },
    {
      "rule_id": "heading-3-font",
      "category": "style",
      "attribute": "font",
      "expected": {"target": "style", "style": "Heading 3", "value": "宋体"}
    },
    {
      "rule_id": "heading-3-latin-font",
      "category": "style",
      "attribute": "latin_font",
      "expected": {"target": "style", "style": "Heading 3", "value": "Times New Roman"}
    },
    {
      "rule_id": "heading-3-size",
      "category": "style",
      "attribute": "font_size",
      "expected": {"target": "style", "style": "Heading 3", "value": 12}
    },
    {
      "rule_id": "heading-3-bold",
      "category": "style",
      "attribute": "bold",
      "expected": {"target": "style", "style": "Heading 3", "value": true}
    },
    {
      "rule_id": "heading-3-space-before",
      "category": "style",
      "attribute": "space_before",
      "expected": {"target": "style", "style": "Heading 3", "value": 6}
    },
    {
      "rule_id": "heading-3-space-after",
      "category": "style",
      "attribute": "space_after",
      "expected": {"target": "style", "style": "Heading 3", "value": 6}
    },
    {
      "rule_id": "heading-3-keep-next",
      "category": "style",
      "attribute": "keep_next",
      "expected": {"target": "style", "style": "Heading 3", "value": true}
    },
    {
      "rule_id": "source-code-font",
      "category": "style",
      "attribute": "font",
      "expected": {"target": "style", "style": "Source Code", "value": "宋体"}
    },
    {
      "rule_id": "source-code-latin-font",
      "category": "style",
      "attribute": "latin_font",
      "expected": {"target": "style", "style": "Source Code", "value": "Courier New"}
    },
    {
      "rule_id": "source-code-size",
      "category": "style",
      "attribute": "font_size",
      "expected": {"target": "style", "style": "Source Code", "value": 9}
    },
    {
      "rule_id": "source-code-line-spacing",
      "category": "style",
      "attribute": "line_spacing",
      "expected": {"target": "style", "style": "Source Code", "value": 1.0}
    },
    {
      "rule_id": "source-code-indent",
      "category": "style",
      "attribute": "first_line_indent",
      "expected": {"target": "style", "style": "Source Code", "value": 0}
    },
    {
      "rule_id": "table-widths",
      "category": "table",
      "attribute": "column_widths",
      "expected": {"font_size": 9}
    },
    {
      "rule_id": "table-layout",
      "category": "table_layout",
      "attribute": "table_borders",
      "expected": {
        "borders": "three_line",
        "repeating_header": true,
        "cant_split": true,
        "keep_next": true,
        "cell_v_align": "center",
        "cell_align": "center",
        "header_bold": true,
        "header_no_wrap": true,
        "font": "宋体",
        "latin_font": "Times New Roman",
        "font_size": 9,
        "space_after_table_pt": 6
      }
    },
    {
      "rule_id": "captions",
      "category": "figure_caption",
      "attribute": "caption_seq",
      "expected": {
        "figure_label": "图",
        "table_label": "表",
        "include_chapter": false,
        "separator": "-",
        "figure_position": "below",
        "table_position": "above",
        "suppress_field_update": true
      }
    },
    {
      "rule_id": "refs",
      "category": "crossref",
      "attribute": "ref_targets",
      "expected": {"require_complete": true}
    },
    {
      "rule_id": "figures-and-captions",
      "category": "figures",
      "attribute": "figures_and_captions",
      "expected": {
        "center_figures": true,
        "figure_caption": {
          "align": "center",
          "italic": false,
          "font": "宋体",
          "latin_font": "Times New Roman",
          "font_size": 9,
          "bold": false,
          "space_before": 3,
          "space_after": 6,
          "bilingual_gap_pt": 0,
          "line_spacing": 1.0
        },
        "table_caption": {
          "align": "center",
          "italic": false,
          "font": "黑体",
          "latin_font": "Times New Roman",
          "font_size": 9,
          "bold": true,
          "space_before": 6,
          "space_after": 3,
          "bilingual_gap_pt": 0,
          "line_spacing": 1.0
        },
        "image_scale": {
          "enabled": true,
          "max_width_ratio": 0.92,
          "max_height_ratio": 0.55
        },
        "note_style": {
          "align": "left",
          "italic": false,
          "font": "宋体",
          "latin_font": "Times New Roman",
          "font_size": 7.5,
          "bold": false,
          "space_before": 2,
          "space_after": 6
        }
      }
    },
    {
      "rule_id": "formulas",
      "category": "formulas",
      "attribute": "formula_table",
      "expected": {
        "left_col_cm": 1.8,
        "right_col_cm": 1.8,
        "font": "宋体",
        "latin_font": "Times New Roman",
        "font_size": 12
      }
    },
    {
      "rule_id": "cjk-latin-spacing",
      "category": "typography",
      "attribute": "cjk_latin_spacing",
      "expected": {
        "fix_cn_quotes": true,
        "math_inline_spacing": "preserve"
      }
    },
    {
      "rule_id": "references",
      "category": "references",
      "attribute": "references_format",
      "expected": {
        "auto_numbering": true,
        "font": "宋体",
        "latin_font": "Times New Roman",
        "font_size": 10.5,
        "alignment": "justify",
        "first_line_indent": 0,
        "left_indent": 2,
        "hanging_indent": 2,
        "line_spacing": 1.15,
        "space_before": 0,
        "space_after": 0
      }
    },
    {
      "rule_id": "citations",
      "category": "citations",
      "attribute": "citation_format",
      "expected": {
        "superscript": true,
        "normalize_gbt": true,
        "crossref": true,
        "skip_tables": true,
        "skip_code": true
      }
    },
    {
      "rule_id": "code-blocks",
      "category": "code_blocks",
      "attribute": "code_block_format",
      "expected": {
        "style": "Source Code",
        "split_lines": true,
        "font": "宋体",
        "latin_font": "Consolas",
        "font_size": 9,
        "line_spacing": {"rule": "exact", "pt": 11},
        "alignment": "left",
        "first_line_indent": 0,
        "left_indent": 0,
        "space_before": 0,
        "space_after": 0,
        "shading_fill": "F6F8FA",
        "keep_lines": false,
        "strip_pseudocode_line_numbers": false,
        "clean_pseudocode_cjk_spaces": false,
        "border": {"val": "single", "sz": 4, "space": 4, "color": "D0D7DE"}
      }
    },
    {
      "rule_id": "page-numbers",
      "category": "page_number",
      "attribute": "page_number",
      "expected": {
        "sections": [
          {"index": 1, "role": "body", "style": "arabic", "start": 1}
        ]
      }
    }
  ],
  "confirmation": {"status": "agent_inline"}
}
```

### 3.1 最小差异配置

只覆盖字号、章序题注和页码时，不要复制整份预设：

```json
{
  "schema_version": "wp.fmt-spec/1",
  "name": "school-delta",
  "extends": "academic-paper-default",
  "rules": [
    {
      "rule_id": "body-size",
      "expected": {"value": 14}
    },
    {
      "rule_id": "captions",
      "expected": {"include_chapter": true}
    }
  ],
  "confirmation": {"status": "agent_inline"}
}
```

`extends` 也接受预设名列表，后者覆盖前者。多级预设继续写 `extends`，内核检测环。

## 4. 覆盖顺序与交付门禁

1. 先读取本文档。优先提交 `extends: "academic-paper-default"` 与差异规则；需要核对全量默认值时再读第 3 节预设。
2. 根据用户显式要求覆盖对应字段或规则；用户未提及的项保留默认值。
3. 根据 `wp-formatter inspect` 的实际节、表、图、目录与封面信息补充可选规则，并展开多节页码映射。
4. 依次执行 `wp-formatter lint`、`wp-formatter fix-preview`、审批后的 `wp-formatter fix-apply`、`wp-formatter verify`、再次 `wp-formatter fix-preview`。
5. 只有 `wp-formatter verify` 无失败项且第二次 preview 的 `operation_count` 为 `0` 时，才能报告语义幂等。
6. 将 Word 导出为 PDF，并将全部页面逐页转换为 PNG 进行肉眼自查（或使用 `wp-formatter visual-verify` 返回的全部页面 PNG 证据）；发现问题时修订规范并重新审批、修复、复验和转换，直到最终全部页面通过后才交付 Word。纯 XML 模式不得声称完成 Word 渲染真实验证。
