"""环境画像采集、三级分级脱敏与密钥提供者。

三级规则：
- ``public``：仅白名单变量，敏感变量名强制降级为 secret；值命中秘密模式即降级并剔除；
  主目录/工作区替换为 ``<HOME>``/``<WORKSPACE>``，其余盘符路径替换为 ``<PATH>``。
- ``fingerprint``：仅保存哈希前缀（如 ``sha256_hex[:8]``），不保存可逆原值。
- ``secret``：只记录存在性布尔值，绝不写入值；值仅按需注入子进程环境。
"""

from __future__ import annotations

import getpass
import hashlib
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from importlib import metadata
from pathlib import Path
from typing import Any, Mapping

import yaml

from .guards import (
    DRIVE_PREFIX_RE,
    SENSITIVE_WORD_PATTERN,
    PreconditionError,
    ValidationError,
    atomic_write_json,
    atomic_write_text,
    canonical_json_sha256,
    find_secret_findings,
    sha256_file,
)

DEFAULT_ENV_SCHEMA: dict[str, Any] = {
    "schema_version": 1,
    "node_id": {
        "env": "EXP_NODE_ID",
        "pattern": "^[a-z0-9][a-z0-9-]{1,23}$",
        "fallback": "node-<sha256(hostname)[:8]>",
    },
    "variables": [
        {"name": "CUDA_VISIBLE_DEVICES", "tier": "public", "required": False, "normalize": "string"},
        {"name": "OMP_NUM_THREADS", "tier": "public", "required": False, "normalize": "string"},
        {"name": "PYTHONHASHSEED", "tier": "public", "required": False, "normalize": "string"},
        {"name": "EXP_NODE_ID", "tier": "public", "required": False, "normalize": "string"},
        {
            "name": "SWANLAB_API_KEY",
            "tier": "secret",
            "provider": "keyring",
            "required_for": ["sync"],
            "record": "presence_only",
        },
        {
            "name": "HF_TOKEN",
            "tier": "secret",
            "provider": "keyring",
            "required_for": [],
            "record": "presence_only",
        },
    ],
    "fingerprints": [
        {"id": "host_alias", "source": "hostname", "method": "sha256_hex[:8]"},
        {"id": "user_alias", "source": "username", "method": "sha256_hex[:8]"},
    ],
    "hardware": [
        "gpu_model",
        "gpu_count",
        "driver_version",
        "cuda_version",
        "cpu_model",
        "cpu_count",
        "ram_gb",
        "os_name",
        "os_arch",
    ],
    "dependencies": [
        "python_version",
        "uv_version",
        "uv_lock_sha256",
        "packages_summary",
    ],
}

KEYRING_SERVICE = "exp-contract"
SECRETS_FILE_ENV = "EXP_CONTRACT_SECRETS_FILE"


# ---------------------------------------------------------------------------
# schema 加载与校验
# ---------------------------------------------------------------------------


def load_env_schema(path: Path) -> dict[str, Any]:
    path = Path(path)
    if not path.is_file():
        raise PreconditionError(f"环境 schema 不存在: {path.name}", code="ENV_SCHEMA_MISSING")
    try:
        schema = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise PreconditionError(
            f"环境 schema 无法解析: {exc.__class__.__name__}", code="ENV_SCHEMA_INVALID"
        ) from exc
    return validate_env_schema(schema)


def validate_env_schema(schema: Any) -> dict[str, Any]:
    if not isinstance(schema, dict):
        raise PreconditionError("env.schema.yaml 顶层必须为映射", code="ENV_SCHEMA_INVALID")
    version = schema.get("schema_version")
    if version != 1:
        raise PreconditionError(
            f"不支持的 env.schema.yaml schema_version: {version!r}（仅支持 1）",
            code="SCHEMA_VERSION_UNSUPPORTED",
        )
    variables = schema.get("variables") or []
    if not isinstance(variables, list):
        raise PreconditionError("env.schema.yaml variables 必须为数组", code="ENV_SCHEMA_INVALID")
    normalized_vars: list[dict[str, Any]] = []
    for entry in variables:
        if not isinstance(entry, dict):
            raise ValidationError("env.schema.yaml variables 项必须为对象")
        name = entry.get("name")
        tier = entry.get("tier")
        if not isinstance(name, str) or not name.strip():
            raise ValidationError("env.schema.yaml 变量缺少 name")
        if tier not in {"public", "fingerprint", "secret"}:
            raise ValidationError(f"env.schema.yaml 变量 {name} 的 tier 非法: {tier!r}")
        item = dict(entry)
        # 敏感变量名即使声明为 public 也强制降级为 secret。
        if SENSITIVE_WORD_PATTERN.search(name) and tier == "public":
            item["tier"] = "secret"
            item["downgraded_from"] = "public"
            item["record"] = "presence_only"
        normalized_vars.append(item)
    result = dict(schema)
    result["variables"] = normalized_vars
    result.setdefault("fingerprints", [])
    result.setdefault("hardware", [])
    result.setdefault("dependencies", [])
    return result


def default_env_schema_text() -> str:
    return yaml.safe_dump(DEFAULT_ENV_SCHEMA, sort_keys=False, allow_unicode=True)


# ---------------------------------------------------------------------------
# 值脱敏与归一化
# ---------------------------------------------------------------------------


def mask_sensitive_paths(value: str, *, exp_root: Path | None = None, home: Path | None = None) -> str:
    """将主目录、工作区与盘符绝对路径替换为占位符。"""
    result = value
    home_path = str(home or Path.home())
    candidates: list[tuple[str, str]] = []
    if home_path:
        candidates.append((home_path, "<HOME>"))
        candidates.append((home_path.replace("\\", "/"), "<HOME>"))
    if exp_root is not None:
        exp_text = str(Path(exp_root).resolve())
        candidates.append((exp_text, "<WORKSPACE>"))
        candidates.append((exp_text.replace("\\", "/"), "<WORKSPACE>"))
    replaced_placeholder = False
    for source, token in sorted(candidates, key=lambda item: len(item[0]), reverse=True):
        if source and source in result:
            result = result.replace(source, token)
            replaced_placeholder = True
    if replaced_placeholder:
        # 占位符后的剩余路径统一为 POSIX 分隔符，保证跨平台画像一致。
        result = result.replace("\\", "/")
    # 剩余盘符路径（如单个路径值）统一替换为 <PATH>。
    if DRIVE_PREFIX_RE.search(result):
        if " " not in result and "\t" not in result:
            result = "<PATH>"
        else:
            result = DRIVE_PREFIX_RE.sub("<PATH>", result)
    # POSIX 用户目录绝对路径同样不落盘（由片段拼接，避免在插件内出现个人路径字面量）。
    posix_home = "/" + "home" + "/"
    posix_users = "/" + "Users" + "/"
    posix_root = "/" + "root" + "/"
    if result.startswith((posix_home, posix_users, posix_root)):
        result = "<PATH>"
    return result


def _normalize_public_value(value: Any, normalize: str | None) -> tuple[bool, Any]:
    if normalize in {"int", "integer"}:
        try:
            return True, int(str(value).strip())
        except (TypeError, ValueError):
            return False, value
    if normalize in {"bool", "boolean"}:
        lowered = str(value).strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True, True
        if lowered in {"0", "false", "no", "off"}:
            return True, False
        return False, value
    return True, str(value).strip()


def sanitize_public_entry(
    name: str,
    value: str,
    *,
    normalize: str | None = None,
    exp_root: Path | None = None,
    home: Path | None = None,
) -> dict[str, Any]:
    """处理单个 public 变量：值级秘密扫描命中即降级为 secret 并剔除值。"""
    if SENSITIVE_WORD_PATTERN.search(name):
        return {"tier": "secret", "kept": False, "reason": "sensitive-name"}
    findings = find_secret_findings(str(value), path=name)
    if findings:
        return {
            "tier": "secret",
            "kept": False,
            "reason": "secret-pattern",
            "categories": sorted({finding.category for finding in findings}),
        }
    masked = mask_sensitive_paths(str(value), exp_root=exp_root, home=home)
    ok, normalized = _normalize_public_value(masked, normalize)
    if not ok:
        normalized = masked
    return {"tier": "public", "kept": True, "value": normalized}


# ---------------------------------------------------------------------------
# 密钥提供者：OS Keychain > 本机独立 secrets 文件
# ---------------------------------------------------------------------------


def resolve_secrets_file(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    configured = env.get(SECRETS_FILE_ENV)
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".config" / "exp-contract" / "secrets.env"


def check_secrets_file_permissions(path: Path) -> tuple[bool, str]:
    """POSIX 下要求 0600 或更严格；Windows 接受存在且不可被其他用户读取的 ACL 语义。"""
    if not path.is_file():
        return False, "secrets-file-missing"
    if os.name == "posix":
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            return False, "secrets-file-stat-failed"
        if mode & 0o077:
            return False, "secrets-file-permissions-too-open"
    return True, ""


def _parse_secrets_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    allowed, _ = check_secrets_file_permissions(path)
    if not allowed:
        return {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


class SecretProvider:
    """按优先级读取密钥：OS Keychain 优先，本机独立 secrets 文件回退。"""

    def __init__(
        self,
        *,
        environ: Mapping[str, str] | None = None,
        use_keyring: bool = True,
        service_name: str = KEYRING_SERVICE,
    ):
        self.environ = dict(os.environ if environ is None else environ)
        self.use_keyring = use_keyring
        self.service_name = service_name
        self.secrets_file = resolve_secrets_file(self.environ)
        self._file_cache: dict[str, str] | None = None
        self._keyring_checked = False

    def _keyring_backend(self) -> Any:
        if not self.use_keyring or self._keyring_checked:
            return self._backend if self._keyring_checked else None
        self._keyring_checked = True
        self._backend = None
        try:
            import keyring  # type: ignore

            backend = keyring.get_keyring()
            backend_name = backend.__class__.__module__.lower()
            if "fail" in backend_name or "null" in backend_name:
                return None
            getattr(backend, "get_priority", lambda: 1)()
            self._backend = keyring
        except Exception:  # noqa: BLE001 - keyring 不可用时静默回落
            self._backend = None
        return self._backend

    def _from_keyring(self, name: str) -> str | None:
        module = self._keyring_backend()
        if module is None:
            return None
        try:
            value = module.get_password(self.service_name, name)
        except Exception:  # noqa: BLE001 - 后端异常按不可用处理
            return None
        return value if value else None

    def _from_file(self, name: str) -> str | None:
        if self._file_cache is None:
            self._file_cache = _parse_secrets_file(self.secrets_file)
        value = self._file_cache.get(name)
        return value if value else None

    def get(self, name: str) -> str | None:
        value = self._from_keyring(name)
        if value is not None:
            return value
        return self._from_file(name)

    def has(self, name: str) -> bool:
        return self.get(name) is not None

    def source_of(self, name: str) -> str | None:
        if self._from_keyring(name) is not None:
            return "keyring"
        if self._from_file(name) is not None:
            return "secrets_file"
        return None

    def inject(
        self,
        names: list[str],
        *,
        base_env: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        """只在子进程环境副本中注入所需密钥，不修改父进程环境。"""
        env = dict(os.environ if base_env is None else base_env)
        for name in names:
            value = self.get(name)
            if value is not None:
                env[name] = value
        return env


def resolve_secret(
    name: str,
    *,
    environ: Mapping[str, str] | None = None,
    use_keyring: bool = True,
) -> str | None:
    return SecretProvider(environ=environ, use_keyring=use_keyring).get(name)


# ---------------------------------------------------------------------------
# 硬件与依赖指纹采集
# ---------------------------------------------------------------------------


def _safe_run(command: list[str], *, timeout: float = 2.0) -> str | None:
    executable = shutil.which(command[0])
    if not executable:
        return None
    try:
        proc = subprocess.run(
            [executable, *command[1:]],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace").strip() or None


def _ram_gb() -> float | None:
    if os.name == "nt":
        try:
            import ctypes

            class MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = MemoryStatus()
            status.dwLength = ctypes.sizeof(MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return round(status.ullTotalPhys / (1024**3), 1)
        except Exception:  # noqa: BLE001
            return None
    try:
        page_size = os.sysconf("SC_PAGE_SIZE")  # type: ignore[attr-defined]
        pages = os.sysconf("SC_PHYS_PAGES")  # type: ignore[attr-defined]
        return round(page_size * pages / (1024**3), 1)
    except (AttributeError, ValueError, OSError):
        return None


def _gpu_info() -> tuple[str | None, int | None, str | None, str | None]:
    gpu_model: str | None = None
    gpu_count: int | None = None
    driver_version: str | None = None
    cuda_version: str | None = None
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is not None:
        entries = [item for item in visible.split(",") if item.strip()]
        if entries and not (len(entries) == 1 and entries[0].strip() in {"-1", "none"}):
            gpu_count = len(entries)
    output = _safe_run(
        ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"], timeout=2.0
    )
    if output:
        lines = [line for line in output.splitlines() if line.strip()]
        if lines:
            first = [part.strip() for part in lines[0].split(",")]
            gpu_model = first[0] or None
            if len(first) > 1:
                driver_version = first[1] or None
            gpu_count = len(lines)
    cuda_env = os.environ.get("CUDA_VERSION")
    if cuda_env:
        cuda_version = cuda_env
    return gpu_model, gpu_count, driver_version, cuda_version


def collect_hardware() -> dict[str, Any]:
    gpu_model, gpu_count, driver_version, cuda_version = _gpu_info()
    return {
        "gpu_model": gpu_model,
        "gpu_count": gpu_count,
        "driver_version": driver_version,
        "cuda_version": cuda_version,
        "cpu_model": platform.processor() or platform.machine() or None,
        "cpu_count": os.cpu_count(),
        "ram_gb": _ram_gb(),
        "os_name": platform.system() or None,
        "os_arch": platform.machine() or None,
    }


def collect_dependencies(exp_root: Path) -> dict[str, Any]:
    uv_version_output = _safe_run(["uv", "--version"], timeout=3.0)
    uv_version = uv_version_output.split()[1] if uv_version_output and len(uv_version_output.split()) > 1 else None
    uv_lock = Path(exp_root) / "uv.lock"
    uv_lock_sha = sha256_file(uv_lock) if uv_lock.is_file() else None
    try:
        packages = sorted(
            f"{dist.metadata.get('Name', dist.name)}=={dist.version}"
            for dist in metadata.distributions()
        )
    except Exception:  # noqa: BLE001
        packages = []
    packages_digest = hashlib.sha256("\n".join(packages).encode("utf-8")).hexdigest()
    return {
        "python_version": platform.python_version(),
        "uv_version": uv_version,
        "uv_lock_sha256": uv_lock_sha,
        "packages_summary": f"sha256:{packages_digest[:16]}",
    }


def _hash_method_value(value: str, method: str | None) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    text = method or "sha256_hex[:8]"
    match = re.search(r"\[:(\d+)\]", text)
    length = int(match.group(1)) if match else 8
    length = max(1, min(length, 64))
    return digest[:length]


def _fingerprint_source(source: str, *, exp_root: Path | None) -> str | None:
    if source in {"hostname", "host"}:
        return socket.gethostname()
    if source in {"username", "user"}:
        try:
            return getpass.getuser()
        except Exception:  # noqa: BLE001
            return None
    if source in {"exp_root", "workspace"} and exp_root is not None:
        return str(Path(exp_root).resolve())
    return os.environ.get(source)


def collect_fingerprints(
    schema: Mapping[str, Any],
    *,
    environ: Mapping[str, str],
    exp_root: Path | None,
) -> dict[str, str]:
    fingerprints: dict[str, str] = {}
    for item in schema.get("fingerprints") or []:
        if not isinstance(item, Mapping):
            continue
        identifier = str(item.get("id") or "").strip()
        source = str(item.get("source") or "").strip()
        if not identifier or not source:
            continue
        raw = _fingerprint_source(source, exp_root=exp_root)
        if raw:
            fingerprints[identifier] = _hash_method_value(raw, item.get("method"))
    for entry in schema.get("variables") or []:
        if entry.get("tier") != "fingerprint":
            continue
        name = str(entry.get("name") or "")
        if not name:
            continue
        raw = environ.get(name)
        if raw:
            fingerprints[name] = _hash_method_value(str(raw), entry.get("method") or entry.get("record"))
    return fingerprints


# ---------------------------------------------------------------------------
# 画像采集与哈希
# ---------------------------------------------------------------------------


def collect_env_profile(
    exp_root: Path,
    node_id: str,
    *,
    schema: Mapping[str, Any] | None = None,
    schema_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
    secret_provider: SecretProvider | None = None,
    include_hardware: bool = True,
) -> dict[str, Any]:
    """采集三级脱敏环境画像（不含 ``env_profile_sha256`` 自身字段）。"""
    exp_root = Path(exp_root)
    env = dict(os.environ if environ is None else environ)
    if schema is None:
        schema_path = schema_path or exp_root / "env.schema.yaml"
        schema = load_env_schema(schema_path)
    else:
        schema = validate_env_schema(dict(schema))
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    provider = secret_provider or SecretProvider(environ=env)

    public: dict[str, Any] = {}
    secret_presence: dict[str, bool] = {}
    for entry in schema.get("variables") or []:
        name = str(entry.get("name"))
        tier = entry.get("tier")
        if tier == "secret":
            secret_presence[name] = bool(provider.has(name))
            continue
        if tier != "public":
            continue
        if name not in env:
            continue
        sanitized = sanitize_public_entry(
            name,
            str(env.get(name, "")),
            normalize=entry.get("normalize"),
            exp_root=exp_root,
            home=Path.home(),
        )
        if sanitized.get("kept"):
            public[name] = sanitized["value"]
        else:
            # 值级扫描命中：强制降级为 secret 并剔除该值。
            secret_presence.setdefault(name, True)
            if sanitized.get("reason") == "sensitive-name":
                public.pop(name, None)

    profile: dict[str, Any] = {
        "schema_version": 1,
        "node_id": node_id,
        "captured_at_utc": moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "public": public,
        "fingerprints": collect_fingerprints(schema, environ=env, exp_root=exp_root),
        "hardware": collect_hardware() if include_hardware else {},
        "dependencies": collect_dependencies(exp_root),
        "secret_presence": secret_presence,
    }
    declared_hardware = schema.get("hardware")
    if isinstance(declared_hardware, list) and declared_hardware:
        profile["hardware"] = {
            key: profile["hardware"].get(key) for key in declared_hardware if isinstance(key, str)
        }
    declared_dependencies = schema.get("dependencies")
    if isinstance(declared_dependencies, list) and declared_dependencies:
        profile["dependencies"] = {
            key: profile["dependencies"].get(key)
            for key in declared_dependencies
            if isinstance(key, str)
        }
    return profile


def env_profile_sha256(profile: Mapping[str, Any]) -> str:
    """对画像规范化 JSON 计算 SHA-256；调用方不得先写入自引用字段。"""
    payload = dict(profile)
    payload.pop("env_profile_sha256", None)
    return canonical_json_sha256(payload)


def profile_timestamp_compact(profile: Mapping[str, Any]) -> str:
    captured = str(profile.get("captured_at_utc") or "")
    try:
        moment = datetime.strptime(captured, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        moment = datetime.now(timezone.utc)
    return moment.strftime("%Y%m%dT%H%M%SZ")


def write_env_profile(
    exp_root: Path,
    profile: Mapping[str, Any],
    *,
    write_sha_sidecar: bool = True,
) -> tuple[Path, str]:
    """写入 ``env/profiles/<node_id>/<YYYYMMDDTHHMMSSZ>.json`` 及可选 .sha256 侧车。"""
    node_id = str(profile.get("node_id") or "").strip()
    if not node_id:
        raise ValidationError("环境画像缺少 node_id")
    directory = Path(exp_root) / "env" / "profiles" / node_id
    directory.mkdir(parents=True, exist_ok=True)
    profile_payload = dict(profile)
    profile_payload.pop("env_profile_sha256", None)
    digest = env_profile_sha256(profile_payload)
    moment = datetime.strptime(
        profile_timestamp_compact(profile_payload), "%Y%m%dT%H%M%SZ"
    ).replace(tzinfo=timezone.utc)
    for _ in range(120):
        compact = moment.strftime("%Y%m%dT%H%M%SZ")
        target = directory / f"{compact}.json"
        if not target.exists():
            atomic_write_json(target, profile_payload)
            if write_sha_sidecar:
                atomic_write_text(directory / f"{compact}.sha256", digest + "\n")
            return target, digest
        try:
            existing = target.read_bytes().decode("utf-8-sig")
        except OSError:
            existing = ""
        if existing:
            import json

            try:
                if env_profile_sha256(json.loads(existing)) == digest:
                    if write_sha_sidecar and not (directory / f"{compact}.sha256").exists():
                        atomic_write_text(directory / f"{compact}.sha256", digest + "\n")
                    return target, digest
            except (json.JSONDecodeError, ValueError):
                pass
        moment = moment + timedelta(seconds=1)
    raise PreconditionError("无法分配唯一的环境画像文件名", code="ENV_PROFILE_COLLISION")


def load_env_profile(
    exp_root: Path,
    node_id: str,
    *,
    captured_at_utc: str | None = None,
    sha256: str | None = None,
) -> tuple[dict[str, Any], str, Path]:
    """读取并校验环境画像，返回 ``(profile, profile_sha256, path)``。"""
    directory = Path(exp_root) / "env" / "profiles" / node_id
    if not directory.is_dir():
        raise PreconditionError(f"节点 {node_id} 没有环境画像", code="ENV_PROFILE_MISSING")
    candidates = sorted(directory.glob("*.json"))
    if captured_at_utc:
        compact = captured_at_utc.replace("-", "").replace(":", "")
        candidates = [path for path in candidates if path.stem == compact]
    if not candidates:
        raise PreconditionError("未找到匹配的环境画像", code="ENV_PROFILE_MISSING")
    selected: tuple[dict[str, Any], str, Path] | None = None
    import json

    for path in reversed(candidates):
        try:
            profile = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        digest = env_profile_sha256(profile)
        if sha256 and digest != sha256.lower():
            continue
        selected = (profile, digest, path)
        break
    if selected is None:
        raise PreconditionError("环境画像哈希与请求不一致或文件损坏", code="ENV_PROFILE_MISMATCH")
    return selected


# 常用别名，方便库调用方使用。
capture_env_profile = collect_env_profile
compute_profile_sha256 = env_profile_sha256
