---
name: debugging
description: "MUST USE for any real runtime debugging across ANY language or binary — crashes, silent failures, wrong responses, stuck processes, memory leaks, async misbehavior, unexplained timing, reverse engineering. Hypothesis-driven loop: ≥3 hypotheses, parallel investigation, after 2 failed rounds spawn parallel subagents from orthogonal angles, confirm root cause, lock with a failing test, fix minimally, QA by USING the system. The HOW lives in references/ — READ THEM."
metadata:
  family: software
  role: member
  load-mode: manual
disable-model-invocation: true
---
# Debugging

假设驱动。两条纪律与语言、有没有源码无关：

1. **运行时事实高于读代码。** 关于缺陷为何发生的每句话，都要来自观察到的状态。
2. **不留痕迹。** 调试产物记入日志，收尾前清掉。做完的标准在 Phase 9，不在「测试绿了」。

本文件只做路由。做法在 `references/`。没读完下面点名的文件，不要改代码。

## 开读前

- 先建日志，再附着调试器。
- 一次只读一个 runtime。
- 派子代理只写类别，不在参考文件里抄模型代号。
- 清场前不要宣称修复完成。

## 阅读顺序

每次按这个顺序。工具文档不能代替阶段文件。

1. 读 [`references/methodology/00-setup.md`](references/methodology/00-setup.md)。建 `.debug-journal.md`，写入环境快照。运行时不确定就停在这里。
2. 按运行时表只读一个 runtime。后面的命令以那个文件为准。
3. 读 [`references/methodology/02-investigate.md`](references/methodology/02-investigate.md)。至少三个互相独立的假设，再取证。没有 `agent_teams_*` 就走该文件 Path B，不要建队。
4. 连续两轮失败，或同一缺陷已经查了两小时：读 [`references/methodology/04-oracle-triple.md`](references/methodology/04-oracle-triple.md)。这不是日常第二步。
5. 只有 04 允许的那些情况才读 [`references/methodology/05-escalate.md`](references/methodology/05-escalate.md)。没取证就问用户，不算升级。
6. 根因要同时满足「观测值与假设一致、能复现、拨动原因就能拨动现象」，才读 [`references/methodology/06-fix.md`](references/methodology/06-fix.md)。先红测试，再最小修复。
7. 读 [`references/methodology/08-qa.md`](references/methodology/08-qa.md)，按产品类型真正使用系统。测试绿了不能代替这一步。
8. 读 [`references/methodology/09-cleanup.md`](references/methodology/09-cleanup.md)。日志里的临时产物都要还原。工作区只留下修复和它的测试。

跑不了真实调用（付费接口、没有设备、没有生产凭据、网络隔离）时，才加读 [`references/methodology/partial-runtime-evidence.md`](references/methodology/partial-runtime-evidence.md)。能干净地 mock 就不要用这份。非调试任务的验收不要跑 Oracle Triple，用该文件里的 Verification Oracle。

文件名不是连续编号。00 覆盖 Phase 0 和 1，02 覆盖 Phase 2 和 3，06 覆盖 Phase 6 和 7，09 覆盖 Phase 9 和 10。01、03、07 不存在，不要找。

## 阶段文件一览

| 文件 | 何时读 |
|---|---|
| `methodology/00-setup.md` | 每次首先 |
| `methodology/02-investigate.md` | 每次，假设与取证 |
| `methodology/04-oracle-triple.md` | 连续两轮失败或已查两小时 |
| `methodology/05-escalate.md` | 只有 04 允许时 |
| `methodology/06-fix.md` | 根因三项都满足之后 |
| `methodology/08-qa.md` | 修复之后，按产品类型使用系统 |
| `methodology/09-cleanup.md` | 最后 |
| `methodology/partial-runtime-evidence.md` | 仅真实调用跑不了 |

## 症状 → 额外要读的文件

阶段文件仍然按上一节读。下表只决定额外打开哪一份。

| 症状 | 额外阅读 |
|---|---|
| 崩溃、非零退出、segfault | 对应 runtime；无可信源码再加 native-binary |
| 静默失败、退出码 0 但结果空或错 | 对应 runtime 的 silent-failure 节。HTTP 200 空体、被吞掉的异常都算 |
| 结果错误、返回值不对 | 02 的假设轴。确认前不要进 06 |
| 内存泄漏、句柄或 goroutine 只增不减 | go 用 pprof；其余看对应 runtime。QA 用 08 的长运行守护进程行 |
| 卡死、死锁、请求不返回、只在并发时出现 | go 的 race 与 block profile；python 的 asyncio；node 的 inspector；rust 的 tokio |
| 浏览器里才出现，curl 复现不了 | [`references/tools/playwright-cli.md`](references/tools/playwright-cli.md)，再按 08 的浏览器行做 QA |
| 无可信源码的 ELF、Mach-O、PE | [`references/runtimes/native-binary.md`](references/runtimes/native-binary.md) |
| 体积异常大，或 strings 命中 bun、node_modules、electron、pyinstaller | [`references/runtimes/bundled-js-binary.md`](references/runtimes/bundled-js-binary.md) |

三条陷阱：

- **bundled 与 native 互斥。** strings 命中打包器就关掉 native-binary，不要对运行时 VM 用 Ghidra。判别步骤以 bundled-js-binary 开头的检查为准。
- **跑不了真实调用才读 partial-runtime。** 能 mock 就 mock。不要把它当成每个缺陷的默认阅读。
- **浏览器复现用 playwright-cli，不用 kimi-webbridge。** kimi-webbridge 只用于已登录站点的人工查看，不在本技能。

## 运行时（只读一个）

| 看到什么 | 读 |
|---|---|
| `pyproject.toml`、`uv.lock`、`requirements*.txt`、pytest、asyncio | [`references/runtimes/python.md`](references/runtimes/python.md) |
| `package.json`、tsx、ts-node、Bun、Deno | [`references/runtimes/node.md`](references/runtimes/node.md) |
| `go.mod`、goroutine、delve、pprof | [`references/runtimes/go.md`](references/runtimes/go.md) |
| `Cargo.toml`、tokio、panic | [`references/runtimes/rust.md`](references/runtimes/rust.md) |
| 没有可信源码的 ELF、Mach-O、PE | [`references/runtimes/native-binary.md`](references/runtimes/native-binary.md) |
| Bun SEA、Node SEA、Electron、PyInstaller、pkg | [`references/runtimes/bundled-js-binary.md`](references/runtimes/bundled-js-binary.md) |

## 工具（按需，不代替阶段文件）

| 文件 | 只在这时读 |
|---|---|
| [`references/tools/ghidra.md`](references/tools/ghidra.md) | 静态反编译，且 native-binary 已判定它是原生二进制 |
| [`references/tools/pwndbg.md`](references/tools/pwndbg.md) | 交互式原生调试、堆、core |
| [`references/tools/pwntools.md`](references/tools/pwntools.md) | 脚本化喂输入、算偏移、对拍本地和远端 |
| [`references/tools/playwright-cli.md`](references/tools/playwright-cli.md) | 浏览器复现与 QA |

## 派发排查子代理时的模型

Path B 不要写死模型代号。证据收集用「主力执行」，根因收敛用「分析推理」，终审疑问用「架构设计」。代号只查 [`docs/arch/模型渠道.md`](../docs/arch/模型渠道.md) 的「派发类别」「Agent 模型定义」。用户点名的模型仍须落在登记在册的日常、备选或非日常行里。

## 不要

- 不要跳过 00 直接改代码。
- 不要用一次测试通过代替 08 的手工 QA。
- 不要去找 01、03、07。
- 不要对打包应用用 Ghidra。

## 做完的定义

06 的修复、08 的手工 QA、09 的清场都做完，日志里的还原项都勾掉，才可以向用户报告结束。
