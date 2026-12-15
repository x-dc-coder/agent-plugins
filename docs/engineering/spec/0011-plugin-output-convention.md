# 插件产物输出规范（Lean v2）

> 状态：adr · 日期：2026-12-15 · Scope：plugin
> 取代：[0006-skill-output-convention.md](./0006-skill-output-convention.md)（原文已标记 superseded，历史输出规范保留在该文）

## 适用范围与背景

本规范约束插件技能运行后产生的文件产物、中间产物与跨会话状态的落盘位置与命名，适用于当前 `diagram-drawing` 插件及其四个图表辅助脚本，也适用于未来使用仓库共享输出模块的 Python 插件。实现基准为插件内 `plugins/diagram-drawing/lib/output.py`（R20）与仓库根 `scripts/common.py`（`plan_output` / `OutputPlan` / `commit_final`）。本规范不覆盖写入用户项目源码树的安装/脚手架动作，也不覆盖自动化巡检与更新聚合器自身账本的详细格式（见 [0009](./0009-governance-plugin-assets.md) 与 [0010](./0010-governance-plugin-snapshot.md)）。

当前事实：`diagram-drawing` 的四类图表默认写入 `<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>`，显式 `--output`/`--out` 优先；插件脚本通过 `Path(__file__)` 定位插件根并运行于 `uv run --project <plugin-root>`，不导入仓库根私有脚本。仓库根 `scripts/common.py` 提供带审计副本的统一输出规划，供仓库治理脚本使用。已登记的输出位置例外见 P-11 的 `exp-contract-experiment-tree`。

## 规范条款

**P-01 统一产物树。** 技能默认产物必须落到当前工作目录下的 `<cwd>/skills-output/<分组>/...`，禁止在插件目录内创建 `output/`、`data/`、`cache/`、`-workspace/` 或任何运行期产物目录，禁止硬编码旧用户目录或旧两级回退路径。原因：插件目录保持只读可导出，运行产物集中可清理。已登记的输出位置例外见 P-11。

**P-02 分组命名。** 产物分组由插件归属推导：`diagram-drawing` 固定映射为 `drawing`，其他插件使用插件 ID，无法定位时回落 `standalone`；仓库共享模块保留对历史 frontmatter 覆盖键的兼容读取，但 Lean v2 插件技能禁止写入该键，必须按插件归属统一落盘。原因：输出树层级可预测且不引入新的隐式元数据。

**P-03 时间戳目录。** 每次运行使用独立时间戳目录，格式为本地时间 `YYYYMMDD-HHMMSS`，不含冒号以兼容 Windows；同一 CLI 进程内多次落盘共享同一进程级时间戳（`run_timestamp`），不同进程调用生成不同目录；时间戳目录天然防覆盖，不引入 `--reuse` 或 `latest.json` 之类的复用机制；最终文件名不携带时间戳。原因：路径字典序即时间序、可整批清理、跨平台安全。已登记的输出位置例外见 P-11。

**P-04 图表输出路径（R20）。** `diagram` 四个辅助脚本默认输出路径固定为 `<cwd>/skills-output/drawing/<timestamp>/<diagram-type>/<default-name>`，其中 `<diagram-type>` 只能是 `diagram-er`、`diagram-module`、`diagram-sequence`、`diagram-usecase`，且必须拒绝空值、`.`、`..` 或包含路径分隔符的类型名。默认文件名：`er-diagram.png`、`module-diagram.png`、`sequence-diagram.png`（`--format svg` 时为 `sequence-diagram.svg`）、`usecase-diagram.png`。`--output` / `--out` 优先级最高：带扩展名的路径按完整文件路径处理，无扩展名的路径按输出目录处理并拼接默认文件名；相对显式路径基于当前工作目录解析。原因：R20 固定产物结构并保持既有图表兼容。

**P-05 仓库共享输出模块。** 仓库治理脚本或需要审计副本的流程必须复用 `scripts/common.py`：`plan_output(group, skill_name, default_name, explicit, cwd)` 的默认主产物为 `<cwd>/skills-output/<group>/<skill_name>/<timestamp>/<default_name>`；显式 `explicit` 带后缀按文件路径处理、不带后缀按目录加默认文件名处理；主产物写入完成后调用 `OutputPlan.commit()` 或 `commit_final(plan)`。当主产物不在 `<repo-root>/skills-output/` 下时，`commit()` 将最终产物复制到 `<repo-root>/skills-output/<group>/<skill_name>/<timestamp>/<primary-name>` 作为审计副本；主产物已位于仓库统一产物树内时不重复拷贝；主产物尚未写成文件时 `commit()` 不复制。原因：审计轨迹集中且不重复堆积。

**P-06 插件内与仓库脚本边界。** 插件内脚本必须使用插件自有 `lib/output.py` 或等价本地实现，通过 `Path(__file__)` 推导插件根并保持插件闭合，禁止导入仓库根 `scripts/common.py` 或其他私有脚本；仓库治理脚本使用 `scripts/common.py`。当前 `diagram-drawing/lib/output.py` 的 `plan_output` 只解析主产物路径并返回 `OutputPlan(primary)`，不生成仓库级审计副本；审计副本契约适用于走 `scripts/common.py` 的流程。原因：R17/R19/R20 要求插件可独立导出运行，两类实现的当前差异必须写明。

**P-07 中间产物与文件名。** 一次运行的中间产物（如 `.dot`、临时 `.mmd`、中间 JSON）必须与最终产物同根放入 `<timestamp>/.work/`，并与最终产物同批清理；最终产物必须使用固定默认文件名或显式 `--output` 指定名，禁止用 `mkstemp` 随机名充当最终产物；禁止创建 `/tmp/skills-output/<date>/` 之类永久堆积目录。原因：产物目录结构清晰、可清理、可复现。

**P-08 跨会话状态。** 需要跨运行保留的状态必须落到 `<cwd>/skills-output/<group>/<skill_name>/.state/<语料标识>/`，并在对应 `SKILL.md` 写明保留窗口与清理方式；禁止把状态文件写入插件目录。原因：状态与产物同根便于排查和清理，同时保持插件目录不可变。

**P-09 全局运行期簿记与临时文件。** 跨项目共享、非用户产物的技能簿记必须放在插件目录外的用户状态目录（默认遵循 `$XDG_STATE_HOME` 或 `~/.local/state`），并在规范或实现中登记用途与清理策略；进程级临时文件必须使用 `tempfile` 或 `$TMPDIR` 并在退出时删除；确需持久化 `/tmp` 的场景必须登记位置、使用者、原因与清理时机。原因：避免插件目录与用户工作区被隐式污染。

**P-10 跨设备路径与禁止项。** WSL 侧读写 Windows 盘必须使用 `/mnt/<drive>/...` 形式，禁止 `//wsl.localhost/` 或 `wsl$` UNC 路径；Windows 侧路径默认值必须可由 CLI 参数或环境变量覆盖；插件与脚本禁止硬编码个人绝对路径、固定盘符或指向仓库私有脚本的路径。原因：跨设备可移植，并满足 R18/R50 路径安全要求。

**P-11 Git 忽略与例外登记。** 仓库内 `skills-output/` 已由 `.gitignore` 忽略；在用户项目中落盘时不得把产物写入需要提交的源码树，由用户项目或全局忽略规则防止污染。任何脱离统一产物树的输出位置例外（如直接写输入文件同级或外部固定目录）必须在本规范登记例外名称、位置、理由与清理策略，并由校验器或测试覆盖；禁止未登记的回退目录。原因：例外可见、可审计并防止静默扩散。

已登记输出位置例外：

| 例外名称 | 位置 | 理由 | 清理策略 |
| --- | --- | --- | --- |
| `exp-contract-experiment-tree` | 实验工作区 `<exp_root>`：用户项目场景下为 `<project>/experiments/`，包含 `<project>/experiments/runs/<run_id>/` 与 `<project>/experiments/canonical/`；完整路径约定为 `<exp_root>/env.schema.yaml` 与 `<exp_root>/{prereg,runs,outputs,env,canonical,sync,guards}`。`exp_root` 解析顺序为 `--exp-root` > 环境变量 `EXP_CONTRACT_ROOT` > 从当前目录向上查找的 `.exp-contract.yaml`，三者都不存在时失败而不静默落盘 | 实验契约需要稳定的 `run_id` 目录、可随实验仓库 Git 审计的预注册与权威索引，并将轻量台账 `runs/` 与重产物 `outputs/` 分离 | 轻量文件（`prereg/`、`runs/`、`env/`、`canonical/`、`sync/`、`guards/`）随实验仓库 Git 追踪并保留；`outputs/` 加入实验仓库 `.gitignore`，通过 `manifest.json` 校验和引用；作废使用 `*.voided-*` 标记；重产物由用户显式归档或清理；`run_ctx` 原子写入并遵守该目录规划，插件不写自身目录 |

## 正反例与边界

```python
# ✅ 合规：图表插件通过插件内输出模块规划路径
from lib.output import plan_output

plan = plan_output("diagram-er", "er-diagram.png", cwd=Path.cwd())
# -> <cwd>/skills-output/drawing/<YYYYMMDD-HHMMSS>/diagram-er/er-diagram.png
# 显式覆盖时：plan_output("diagram-er", "er-diagram.png", explicit="out/er.png")
# -> out/er.png

# ✅ 合规：仓库治理流程复用 common.py 并提交审计副本
plan = common.plan_output("drawing", "diagram", "er-diagram.png", explicit="out/er.png")
# 写入 plan.primary 后：
common.commit_final(plan)

# ❌ 违规：在插件目录内写出产物
plugins/diagram-drawing/skills/diagram/output/er-diagram.png

# ❌ 违规：用随机临时名充当最终产物
tempfile.mkstemp(suffix=".png")

# ❌ 违规：硬编码旧兜底目录或 UNC 路径
~/.claude/skills-output/
//wsl.localhost/Ubuntu-New/...
```

```powershell
# ✅ 合规：在辅助目录通过插件项目环境运行，产物默认落统一产物树
uv run --project <plugin-root> python -m scripts.cli --sql-file input.sql
# 显式覆盖输出目录
uv run --project <plugin-root> python -m scripts.cli --sql-file input.sql --output out/
```

合法边界：

- 显式 `--output` / `--out` 始终最高优先；显式路径落在统一产物树之外是允许的，但走 `scripts/common.py` 的流程仍会生成审计副本，走插件本地 `lib/output.py` 的图表脚本只写主产物路径。
- 图表产物目录中的 `<diagram-type>` 使用辅助脚本目录名，不转成业务类型短名；四个辅助目录共享同一插件输出模块。
- `OutputPlan.commit()` 在主产物位于仓库 `skills-output/` 下时不重复复制；若主产物是非文件路径（例如目录）则不触发复制。
- 安装/脚手架类动作写入用户项目源码树不属于本规范的“产物”，不受统一产物树约束。

## 合规与后果

- **收益与代价**：获得可预测、可清理、跨平台安全的产物树与集中的审计轨迹；代价是每个技能必须显式声明默认文件名并接入共享输出模块，不能随手写到当前目录或插件目录。
- **校验与暴露方式**：`uv run python -m pytest plugins/diagram-drawing/tests/test_diagram_plugin.py` 验证默认路径顺序、进程级共享时间戳、显式路径覆盖与非法类型拒绝；`uv run python scripts/validate.py plugins` 检查插件内禁止路径与链接闭合；`uv run python scripts/assets-doctor --check --offline` 检查 R18/R20 相关契约；`githooks/pre-commit` 汇总插件契约测试与全量 pytest。
- **重评条件**：当新增非图表插件需要不同产物结构、仓库共享输出模块与插件本地输出模块收敛为单一实现、宿主或公开导出要求改变默认产物路径、或需要登记新的输出位置例外时，重新评估本规范并同步 `scripts/common.py`、插件 `lib/output.py`、`.gitignore` 与测试；推翻须新建 spec 文档并互标 `superseded`。

## 否决项

- 硬编码旧输出兜底目录或在技能目录内创建 `data/`、`output/`、`cache/` | 污染插件树且与统一产物树冲突
- 用 `mkstemp` 随机名作为最终产物 | 时间戳目录已隔离，随机名破坏可预期命名
- 在插件内导入仓库根 `scripts/common.py` 或私有脚本 | 违反 R17/R19 插件闭合与独立导出
- 使用 `//wsl.localhost/` 等 UNC 路径或硬编码个人绝对路径 | 跨设备不可移植且被路径扫描阻断
- 未经登记擅自增加输出回退目录 | 形成隐性分叉，清理与审计失效
- 把跨会话状态写进插件目录或永久 `/tmp` 目录 | 插件树不可变性与磁盘卫生都会被破坏

## 待确认

- 无（已于 2026-12-15 定稿冻结）。
