# 文档中心

本项目文档按模式分区管理，不同模式的文档独立建表、互不混排。工程文档的命名、取号与状态流转规则由 [`engineering/MAINTENANCE.md`](./engineering/MAINTENANCE.md) 统一约束。

## 模式导航

| 顶层模式 | 子模式 / 入口 | 定位与职责 | 状态流转 |
| --- | --- | --- | --- |
| **工程研发模式**（`docs/engineering/`） | [调研模式 `research/`](./engineering/research/) | 客观现状、外部机制与实测证据 | 无状态（仅记日期） |
| **工程研发模式**（`docs/engineering/`） | [设计模式 `design/`](./engineering/design/) | 模块职责、数据接口、异常处理与验证方式 | `draft → rfc → adr` |
| **工程研发模式**（`docs/engineering/`） | [规范模式 `spec/`](./engineering/spec/) | 跨模块标准、协议格式与长期架构红线 | `draft → rfc → adr` |
| **工程研发模式**（`docs/engineering/`） | [手册模式 `runbook/`](./engineering/runbook/) | 部署发布、告警排查与故障止血恢复 SOP | `draft → active → deprecated` |
| **实施计划模式**（`docs/plan/`） | [计划看板 `./plan/README.md`](./plan/README.md) | 分阶段改造路线、兼容迁移与切流回滚（完结归入 `archive/`） | `draft → ready → in-progress → done` |
| **项目基建模式**（`docs/` 根级） | [`scope-manage.md`](./scope-manage.md) · [`MAINTENANCE.md`](./engineering/MAINTENANCE.md) | 业务域词表总账与工程文档维护器公约 | 持续维护 |

## 工程文档台账（按模式分表）

### 调研模式（`research/`）

| 编号 | 文档 | Scope | 调研日期 |
| --- | --- | --- | --- |
| 0001 | [指标基座优化设计（content_list.json → 分层文档模型）](./engineering/research/0001-arch-canonical-base-design.md) | arch | 2026-09-14 |
| 0002 | [Open-source Technology Matrix（Issue #11 产出）](./engineering/research/0002-arch-open-source-tech-matrix.md) | arch | 2026-09-13 |
| 0003 | [剩余任务分析（paper-reader / paper-metrics）](./engineering/research/0003-arch-remaining-work.md) | arch | 2026-09-14 |

### 设计模式（`design/`）

| 编号 | 文档 | Scope | 阶段状态 |
| --- | --- | --- | --- |
| 0001 | [模型登记](./engineering/design/0001-governance-model-channels.md) | governance | superseded |
| 0002 | [SKILL 环境依赖总览（环境依赖.md）](./engineering/design/0002-governance-env-dependencies.md) | governance | adr |
| 0003 | [上下文预算与技能农场优化方案](./engineering/design/0003-skill-context-budget-optimization.md) | skill | superseded |
| 0004 | [外部编排与模型渠道设计（Lean v2）](./engineering/design/0004-governance-external-orchestration.md) | governance | adr |
| 0005 | [插件技能上下文预算设计（Lean v2）](./engineering/design/0005-plugin-context-budget.md) | plugin | adr |
| 0006 | [exp-contract 科研实验契约与跨机治理插件设计](./engineering/design/0006-plugin-exp-contract.md) | plugin | adr |

### 规范模式（`spec/`）

| 编号 | 文档 | Scope | 阶段状态 |
| --- | --- | --- | --- |
| 0001 | [插件化标准与多端兼容规范（Lean v2）](./engineering/spec/0001-plugin-cross-platform-standard.md) | plugin | adr |
| 0002 | [SKILL 开发与修改规则](./engineering/spec/0002-skill-authoring-rules.md) | skill | superseded |
| 0003 | [SKILL 统一管理方案（全机唯一事实源）](./engineering/spec/0003-skill-management.md) | skill | superseded |
| 0004 | [全资产治理规格说明书](./engineering/spec/0004-governance-asset-audit.md) | governance | superseded |
| 0005 | [技能资产快照与驾驶舱规格说明书](./engineering/spec/0005-governance-snapshot-cockpit.md) | governance | superseded |
| 0006 | [SKILL 输出目录规范（输出规范.md）—— 统一产物树](./engineering/spec/0006-skill-output-convention.md) | skill | superseded |
| 0007 | [插件技能编写规范（Lean v2）](./engineering/spec/0007-plugin-skill-authoring.md) | skill | adr |
| 0008 | [插件技能管理规范（Lean v2）](./engineering/spec/0008-plugin-skill-management.md) | skill | adr |
| 0009 | [插件资产治理规范（Lean v2）](./engineering/spec/0009-governance-plugin-assets.md) | governance | adr |
| 0010 | [插件资产快照与驾驶舱规范（Lean v2）](./engineering/spec/0010-governance-plugin-snapshot.md) | governance | adr |
| 0011 | [插件产物输出规范（Lean v2）](./engineering/spec/0011-plugin-output-convention.md) | plugin | adr |

### 手册模式（`runbook/`）

| 编号 | 文档 | Scope | 状态 |
| --- | --- | --- | --- |
| 0001 | [跨设备环境搭建手册](./engineering/runbook/0001-ops-cross-device-setup.md) | ops | active |
