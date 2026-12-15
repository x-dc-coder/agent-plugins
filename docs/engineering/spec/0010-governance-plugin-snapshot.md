# 插件资产快照与驾驶舱规范（Lean v2）

> 状态：adr · 日期：2026-12-15 · Scope：governance
> 取代：[0005-governance-snapshot-cockpit.md](./0005-governance-snapshot-cockpit.md)（原文已标记 superseded，历史驾驶舱方案保留在该文）

## 适用范围与背景

本规范约束插件资产状态快照的生成、持久化与离线 HTML 驾驶舱渲染，实现位于 `scripts/snapshot.py`，由 `scripts/assets-doctor --export-snapshot --html` 触发。快照是 `agent-map.yaml` 与 `assets-doctor` 巡检结果的只读投影，供离线查看和外部只读消费者读取；默认快照路径为 `($XDG_STATE_HOME 或 ~/.local/state)/agent-plugins/skills-snapshot.json`，默认 HTML 路径为仓库内 `skills-output/dashboard/skills-dashboard.html`。本规范不实现外部监控面板，不定义实时指标采集，也不允许任何界面或消费者反向修改仓库声明。

| 范畴 | 当前工作树现状 | 后续规划 |
| --- | --- | --- |
| 快照生产 | `scripts/snapshot.py` 的 `build_snapshot`、`export_snapshot`、`render_html_dashboard`；由 `assets-doctor` 调用 | 字段只增不删；破坏性变更必须递增 `schema_version` |
| 当前资产基线 | 6 个插件 / 7 个活跃技能 / 27 个退役技能；公开 1、私有 5 | 数量随 `agent-map.yaml` 动态生成，不在快照代码中硬编码 |
| 消费方式 | 磁盘单向 JSON 文件 + 自包含离线 HTML | 外部消费者仅只读读取，不在本仓库建立常驻服务 |
| 历史引用 | `snapshot.py` 文件注释与 HTML 页脚当前仍引用已 superseded 的 0005；默认路径与页面标题已使用 `agent-plugins` 命名 | 下一次实现同步时把注释与页脚改为指向本文，不改变数据契约 |

## 规范条款

**S-01 单向只读与事实源。** 快照只能由 `assets-doctor` 经 `snapshot.py` 生成；数据来源必须是 `agent-map.yaml`（经 `farm_model.py` 解析）与当次 `assets-doctor` 巡检报告；禁止向 `agent-map.yaml`、`registry.yaml` 或任何插件配置回写数据；禁止引入常驻服务、网络请求或外网 CDN 依赖。原因：投影层不得成为第二事实源，保持声明层可审计。

**S-02 默认路径与覆盖。** 快照默认写入 `($XDG_STATE_HOME 或 ~/.local/state)/agent-plugins/skills-snapshot.json`，HTML 默认写入 `<repo-root>/skills-output/dashboard/skills-dashboard.html`；`assets-doctor` 必须支持 `--snapshot-path <path>` 与 `--html-path <path>` 覆盖目标，并自动创建父目录。默认快照不得写入 Git 工作树，仓库内 `skills-output/` 由 `.gitignore` 忽略。原因：运行期状态不污染仓库，同时允许测试和离线导出重定向。

**S-03 Schema 版本与顶层结构。** 顶层必须包含 `schema_version: 1`、`meta`、`summary`、`plugins`、`skills`；另保留一个固定为空数组的历史兼容分组键，消费端不得依赖其内容。字段演进遵循只增不删原则，任何破坏性重构必须递增 `schema_version` 并同步消费端与测试。`meta` 必须包含 `generated_at`（带时区的 ISO 时间）、`duration_ms`、`producer`（固定 `assets-doctor`）、`master_commit`（Git 短哈希或 `null`）、`offline`（布尔）与 `product`（固定 `agent-plugins`）。原因：外部消费者需要稳定版本号与基本来源信息。

**S-04 `summary` 字段。** `summary` 必须包含 `plugins_total`、`skills_total`、`visibility`（`public` 与 `private` 计数）、`retired_total`、`agents`（从 `agent-map.yaml` 的 `agents:` 平台矩阵解析，当前为空数组）与 `doctor`（`crit`、`warn`、`ok`，取自当次巡检报告计数）；为兼容 `schema_version: 1` 保留的其余占位计数固定为空或零，新消费端不得据此判断技能触发或分组。当前基线应输出 `plugins_total: 6`、`skills_total: 7`、`retired_total: 27`、`visibility: {public: 1, private: 5}`。原因：汇总数字与 `agent-map.yaml` 零漂移。

**S-05 `plugins` 字段。** `plugins` 按插件 ID 升序（`iter_plugins` 顺序）为每个活跃插件输出一个对象，字段必须包含：`name`（插件 ID）、`visibility`、`version`、`description`、`skills`（技能名列表）、`helper_dirs`（辅助目录列表）、`path`（仓库内相对路径，使用 `/` 分隔）。原因：消费端需要插件级元数据展示与核对。

**S-06 `skills` 字段。** `skills` 为每个活跃技能输出一个对象，字段必须包含：`name`、`plugin`、`visibility`、`version`、`path`（`plugins/<plugin>/skills/<skill>` 相对路径）、`mounts`（按 `agents:` 矩阵计算，状态仅允许 `mounted`、`missing`、`extra`、`unmounted`；当前没有 `agents:` 矩阵时为空对象）、`deps`（`cli` 解析自 `metadata.requires-bins` 的逗号分隔列表，`mcp` 当前为空数组）、`last_commit`（`git log -n 1 --format=%h %cs` 输出或 `null`）、`status`（`ok`/`warn`/`crit`）、`status_hint`（对应巡检项消息，默认“正常”）与 `description`（提取自 `SKILL.md` frontmatter）。为兼容 `schema_version: 1` 保留的三个历史占位键值固定为 `null`、`plugin`、`auto`，消费端不得据此做分组或显式调用判断。退役技能不得出现在 `skills` 中。原因：快照只反映活跃插件资产且与巡检结果逐项对应。

**S-07 原子写入与失效边界。** 快照写入必须先写到同目录临时文件 `.<name>.tmp.<pid>`，再通过 `os.replace` 原子替换目标；临时文件必须在 `finally` 中清理。生成或写入失败时保留上一份完整快照，不得留下截断 JSON。当前设计不提供跨进程写锁，依赖单一计划任务/单一巡检查询写者；若同时存在多个写者，以最后一次原子替换为准，因此调度方必须避免并发导出。原因：保证消费者不会读到半写入文件，同时如实说明并发边界。

**S-08 离线 HTML 驾驶舱。** HTML 必须是由 `render_html_dashboard` 生成的单文件自包含页面，禁止引用外网 CDN、外链脚本、外链样式或 `http` 资源；快照数据以内嵌 JSON 方式注入。视觉使用 Zinc 暗色调色板（背景 `#09090b`、卡片 `#121215`、主文字 `#f4f4f5`、次级文字 `#71717a`）、等宽数字与状态圆点，不依赖远程字体。页面应展示活跃插件/技能总数、可见性分布、巡检 `crit`/`warn`/`ok` 状态，以及按插件聚合视图与平铺表格视图；所有筛选与搜索只在浏览器内基于内嵌数据完成。原因：离线可读、无网络副作用、与快照数据一致。

**S-09 秘密与最小化。** 快照与 HTML 不得包含 API key、Token、Cookie、认证头、环境变量值或个人路径等敏感信息；`description` 只来自技能 `SKILL.md` frontmatter，巡检摘要只使用 `assets-doctor` 的状态与消息；巡检项不得输出密钥明文。原因：快照可能被外部消费者读取，必须保持最小信息面。

**S-10 消费契约。** 外部消费者只能读取完整落盘的 `skills-snapshot.json`，必须忽略未知字段；不得将快照或 HTML 作为修改声明的入口，也不得把 `doctor` 的巡检状态当作运行时功能测试结果。增量字段演进保持 `schema_version: 1`；删除字段、改变字段语义或改变顶层结构必须发布新版本号并在消费端升级后再切换。原因：跨仓解耦与向后兼容。

## 正反例与边界

```powershell
# ✅ 合规：指定临时路径生成并保留原子写入
uv run python scripts/assets-doctor --check --offline --export-snapshot --html `
  --snapshot-path <TMP_DIR>/skills-snapshot.json `
  --html-path <TMP_DIR>/skills-dashboard.html
```

```python
# ✅ 合规：同目录临时文件 + os.replace 原子替换
tmp = dest.with_name(f".{dest.name}.tmp.{os.getpid()}")
tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
os.replace(tmp, dest)

# ❌ 违规：直接在目标文件上写入，失败时留下截断 JSON
dest.write_text(json.dumps(doc), encoding="utf-8")

# ❌ 违规：在 HTML 中引入外网样式或脚本
<script src="https://cdn.example.com/chart.js"></script>
```

合法边界：

- 顶层空兼容分组键、`summary` 与技能对象中的三个历史占位键是 `schema_version: 1` 的兼容形态，消费端应忽略而不是据此重建旧模型。
- 当前 `agent-map.yaml` 没有 `agents:` 分发矩阵，因此 `summary.agents` 为空数组且 `skills[].mounts` 为空对象；未来启用矩阵后按上述枚举输出。
- `assets-doctor` 未声明的可选检查组（模型渠道、App 根、着陆区）只会产生跳过或汇总结果，不影响快照基本字段。
- 快照中的 `status` 来自巡检报告项匹配，不是对技能运行时的实时探测；离线模式由 `meta.offline` 明示。

## 合规与后果

- **收益与代价**：获得稳定可缓存的状态投影、离线可视化与跨仓只读解耦；代价是快照数据只反映最近一次巡检、需要调度方避免并发写入，且字段演进必须维持兼容。
- **校验与暴露方式**：`uv run python -m pytest tests/test_snapshot_contract.py` 验证默认路径归 `agent-plugins`、Schema 字段与插件/技能计数对齐 `agent-map.yaml`、原子写入无残留临时文件、HTML 自包含且含 `agent-plugins` 标记；`assets-doctor --check --offline --export-snapshot --html` 在测试中验证导出与退出码；`assets-doctor --check --offline` 的 crit/warn/ok 直接进入快照 `summary.doctor`。
- **重评条件**：当外部消费者要求破坏性 Schema 变更、`assets-doctor` 新增或删除检查组、巡检基线扩展到更多资产类别（例如 `agents:` 矩阵或插件级 MCP）、或引入另一个统一监控消费者需要并发写入/带版本协商时，重新评估本规范并同步 `snapshot.py`、消费端契约与测试；推翻须新建 spec 文档并互标 `superseded`。

## 否决项

- 在驾驶舱或外部分析中提供回写 `agent-map.yaml` 的按钮/接口 | 破坏唯一事实源
- 建立常驻快照服务或让消费者直接调用巡检进程 | 增加部署与耦合成本，超出只读投影边界
- 在 HTML 中引用外网 CDN 或远程资源 | 离线不可用且引入网络副作用
- 非原子写入或并发无约束写快照 | 消费者可能读到截断 JSON
- 删除字段或改变字段语义而不递增 `schema_version` | 破坏外部只读消费者
- 在快照或 HTML 中输出密钥、Token 或个人路径 | 泄露敏感信息

## 待确认

- 无（已于 2026-12-15 定稿冻结）。
