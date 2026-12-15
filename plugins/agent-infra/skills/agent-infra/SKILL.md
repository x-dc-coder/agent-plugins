---
name: agent-infra
description: >-
  Agent 基础设施运维总入口：统一大模型网关调度与各编程 Agent 额度用量对账。当用户需要管理本地
  模型网关（渠道增删、测速、冷却复位、权重调优）或查询多 Agent 账户余额与用量配额
  （Grok/Codex/Cursor/ZCode）时使用。Use when managing agent infrastructure, model
  gateways, or querying agent balance quotas.
license: MIT
compatibility: Requires Python >= 3.11; gateway and quota commands depend on the user's local provider environment.
metadata:
  plugin: agent-infra
  version: "1.0.0"
  requires-bins: "uv"
  related-skills: ""
---

# agent-infra — Agent 基础设施运维总入口

本技能负责统筹本机大模型网关路由调度、性能诊断，以及各主流编程 Agent 的账户额度与用量对账。
详细操作约定见 [references/infra-operations.md](references/infra-operations.md)。

## 1. 能力域与路由

| 业务领域 | 核心场景与触发词 | 处理方式 |
|---|---|---|
| 模型网关运维 | 渠道增删、配置修改、上游协议切换（chat/responses）、流式性能测速（TTFT/TPS）、冷却熔断排查与复位、权重调整、模型发现同步 | 按 [references/infra-operations.md](references/infra-operations.md) 的网关运维流程执行 |
| Agent 额度与用量对账 | 查询 Grok、Codex、Cursor、Claude、Kimi、ZCode 额度余额、周/月消耗对账、导出机器可读 JSON | 按参考文档的额度对账流程执行 |

## 2. 系统拓扑

```text
[用户与各 Agent 交互界面]
          │
          ├── 模型转发层：本地模型网关 ── 上游模型提供商
          │
          └── 用量账本层：各 Provider 认证与用量端点 ── Grok / Codex / Cursor / Claude 等
```

- 网关拓扑与端口以用户本地配置或环境变量为准，不在技能文档中写死固定地址。
- 配置文件位置由环境变量或用户工作区约定指定，避免依赖个人目录。

## 3. 使用指引

### 3.1 模型网关运维

- **适用场景**：
  - 新增上游渠道或轮换 API Key（修改配置后按网关支持方式热重载，避免盲目重启）。
  - 测量模型响应延迟：首字时间（TTFT）、流式解码速率（TPS）与思考耗时占比。
  - 遇到 429 或 502 时区分上游集群限流与个人额度耗尽。
  - 额度恢复后清空内存累积冷却状态，或调整渠道权重。
  - 将新模型同步到各客户端配置（配置文件位置由用户环境确认）。
- **执行要求**：修改前备份配置；不在日志或回复中打印密钥；健康检查以用户配置中的实际地址为准。

### 3.2 Agent 额度与用量对账

- **适用场景**：
  - 终端快速输出全平台额度表格。
  - 导出 JSON 结构化数据供本地监控消费（支持 `--json` 或 `--output` 的脚本按脚本帮助使用）。
  - 单平台故障隔离排查：按 provider 过滤并保留原始响应诊断单家 Token 状态。
- **执行要求**：优先读取各 Provider 本地会话或官方用量端点；只输出额度、状态与版本信息，不输出 Token、Cookie 或认证头。

## 4. 协同规范

1. **入口轻量**：本技能负责意图识别、流程编排与安全边界，长命令与详细示例收敛在 `references/`。
2. **单一事实源**：网关配置以用户本地配置文件或环境变量为准；额度数据以各 Provider 认证端点或本地会话为准。
3. **安全红线**：默认只读；不输出明文凭据；不把本机个人路径与服务地址写入技能文档或产物。
