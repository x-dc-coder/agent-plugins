# 环境 Schema、脱敏采集与密钥提供者

实验仓库只保存变量清单与分级声明（`env.schema.yaml`），不保存任何密钥值。环境画像写入
`env/profiles/<node_id>/<YYYYMMDDTHHMMSSZ>.json`（紧凑 UTC 文件名，JSON 内保留 ISO-8601），
可选同目录 `.sha256` 侧车。

## 1. `env.schema.yaml` 示例

```yaml
schema_version: 1
node_id:
  env: EXP_NODE_ID
  pattern: "^[a-z0-9][a-z0-9-]{1,23}$"
  fallback: "node-<sha256(hostname)[:8]>"
variables:
  - name: CUDA_VISIBLE_DEVICES
    tier: public
    required: false
    normalize: string
  - name: OMP_NUM_THREADS
    tier: public
    required: false
  - name: PYTHONHASHSEED
    tier: public
    required: false
  - name: EXP_NODE_ID
    tier: public
    required: false
  - name: SWANLAB_API_KEY
    tier: secret
    provider: keyring
    required_for: [sync]
    record: presence_only
  - name: HF_TOKEN
    tier: secret
    provider: keyring
    required_for: []
    record: presence_only
  - name: USER_ALIAS_SOURCE
    tier: fingerprint
    method: "sha256_hex[:8]"
    record: hash_only
fingerprints:
  - id: host_alias
    source: hostname
    method: "sha256_hex[:8]"
  - id: user_alias
    source: username
    method: "sha256_hex[:8]"
hardware:
  - gpu_model
  - gpu_count
  - driver_version
  - cuda_version
  - cpu_model
  - cpu_count
  - ram_gb
  - os_name
  - os_arch
dependencies:
  - python_version
  - uv_version
  - uv_lock_sha256
  - packages_summary
```

`schema_version` 只支持 `1`；其他值退出 2（`SCHEMA_VERSION_UNSUPPORTED`）。`variables[].tier`
只允许 `public`、`fingerprint`、`secret`。

## 2. 三级分级规则

| 分级 | 采集方式 | 落盘内容 | 禁止项 |
|---|---|---|---|
| `public` | 仅采集白名单变量名且环境中存在该变量；变量名命中敏感词强制降级为 `secret`；值命中秘密模式即降级为 `secret` 并剔除该值；支持 `normalize: int/bool/string` | 归一化后的脱敏值；`<HOME>`、`<WORKSPACE>`、`<PATH>` 替换 | 拒绝全量 `os.environ` 快照；不保存账号名、真实主机名、个人绝对路径或盘符路径 |
| `fingerprint` | 对 `fingerprints[].source`（`hostname`/`username`/`exp_root`/环境变量名）与环境变量 `tier: fingerprint` 计算哈希前缀 | 默认 `sha256_hex[:8]`，只保存哈希前缀 | 不保存可逆原值；不写日志 |
| `secret` | 只检查提供者是否存在该变量（`presence_only`）；绝不读取值写入文件 | `secret_presence: {NAME: true|false}` | 禁止写入仓库、台账、`CANONICAL`、画像、计划、回执、错误消息、日志与 MCP 输出；禁止作为命令行参数传递 |

变量名敏感词：`key`、`secret`、`token`、`password`、`passwd`、`credential`、`auth`
（不区分大小写）。值级扫描使用内置秘密模式类别：

- `private-key`：PEM 私钥起始标记；
- `aws-access-key`：`AKIA`/`ASIA` 开头的访问键；
- `github-token` / `github-pat`：GitHub 令牌前缀；
- `api-key`：`sk-` 前缀；
- `slack-token`：`xox?` 前缀；
- `bearer-token`：`Bearer <长令牌>`；
- `secret-assignment`：敏感键名后接明文赋值（`${ENV_VAR}` 引用豁免）。

命中时只记录类别与计数，不回显秘密值。

## 3. 路径脱敏

顺序执行：

1. 替换用户主目录（含正反斜杠形式）为 `<HOME>`；
2. 替换实验根路径为 `<WORKSPACE>`；
3. 若还剩盘符前缀路径：单路径值整体替换为 `<PATH>`，混合文本则替换每个盘符路径片段为 `<PATH>`；
4. 以 POSIX 用户目录前缀开头的绝对路径替换为 `<PATH>`。

## 4. 环境画像结构

```json
{
  "schema_version": 1,
  "node_id": "gpu03",
  "captured_at_utc": "2026-12-15T09:30:05Z",
  "public": {
    "CUDA_VISIBLE_DEVICES": "0,1",
    "OMP_NUM_THREADS": 8,
    "PYTHONHASHSEED": "0",
    "EXP_NODE_ID": "gpu03"
  },
  "fingerprints": {
    "host_alias": "a1b2c3d4",
    "user_alias": "e5f6a7b8"
  },
  "hardware": {
    "gpu_model": null,
    "gpu_count": 2,
    "driver_version": null,
    "cuda_version": null,
    "cpu_model": "cpu-model-string",
    "cpu_count": 32,
    "ram_gb": 128.0,
    "os_name": "Windows",
    "os_arch": "AMD64"
  },
  "dependencies": {
    "python_version": "3.12.x",
    "uv_version": "0.x.x",
    "uv_lock_sha256": "<64hex or null>",
    "packages_summary": "sha256:<16hex>"
  },
  "secret_presence": {
    "SWANLAB_API_KEY": true,
    "HF_TOKEN": false
  }
}
```

- 画像文件自身不写入 `env_profile_sha256`（避免自引用）。
- `env_profile_sha256 = canonical_sha256(profile)`，由调用方写入 `run_record.json`、台账与
  `.sha256` 侧车。
- `run` 创建运行时会采集并写入画像；缺少 `env.schema.yaml` 时使用内置默认 schema（建议实验
  仓库显式维护该文件）。`env capture --node-id <id>` 可独立采集。
- 同节点同秒碰撞时：内容相同复用已有文件；内容不同则时间戳秒级递增直到可用。
- 跨机归因按 `node_id` 目录与 `env_profile_sha256` 对比硬件/依赖/公开变量差异；同一
  `node_id` 被多机复用时画像哈希差异会暴露冲突。

## 5. 密钥提供者与注入

优先级固定：

1. **OS Keychain**：通过可选 `keyring` 库访问 Windows Credential Manager、macOS Keychain 或
   Linux Secret Service；服务名 `exp-contract`，用户名即变量名（如 `SWANLAB_API_KEY`）。
   keyring 不可用、后端为 fail/null 或调用异常时静默回落到下一层。
2. **本机独立 secrets 文件**：路径来自环境变量 `EXP_CONTRACT_SECRETS_FILE`；未设置时默认
   `~/.config/exp-contract/secrets.env`。文件为 `KEY=VALUE` 行（支持 `#` 注释与成对引号）。
   POSIX 下要求权限不得含组/其他用户位（0600 或更严格）；Windows 接受存在文件并依赖用户
   目录 ACL。权限过宽时该文件来源被视为不可用。

两者都不可用时：

- 需要密钥的操作（`sync execute`）失败关闭，退出 2（`SECRET_UNAVAILABLE`），错误消息脱敏；
- 离线运行、台账、`verify`、`eval`、`canonical`、环境采集与只读查询继续正常工作；
- 禁止回落到实验仓库 `.env`、明文配置文件或命令行参数。

注入规则：仅在构造子进程环境时读取所需变量并写入 `env` 副本；不修改父进程持久环境，不写入
仓库或任何契约文件，不通过命令行参数传递，不记录到日志/回执。离线运行不读取
`SWANLAB_API_KEY`。
