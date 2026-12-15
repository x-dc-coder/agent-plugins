"""不可变 run_id 的生成、校验与排他目录预留。

格式：``{UTC时间戳}-{node_id}-{exp_slug}-{32位随机hex}``
总长度上限 107 字符（16 + 1 + 24 + 1 + 32 + 1 + 32）。
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import socket
from datetime import datetime, timezone
from pathlib import Path

UTC_COMPACT_FORMAT = "%Y%m%dT%H%M%SZ"
UTC_ISO_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

TIMESTAMP_RE = re.compile(r"^\d{8}T\d{6}Z$")
NODE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,23}$")
EXP_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
RANDOM_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
RUN_ID_RE = re.compile(
    r"^\d{8}T\d{6}Z-[a-z0-9][a-z0-9-]{1,23}-[a-z0-9][a-z0-9-]{0,31}-[0-9a-f]{32}$"
)

MAX_RUN_ID_LENGTH = 107
GENERATED_SLUG_MAX_LENGTH = 24
MANUAL_SLUG_MAX_LENGTH = 32
NODE_ID_MIN_LENGTH = 2
NODE_ID_MAX_LENGTH = 24
MAX_CREATE_RETRIES = 3


class RunIdError(ValueError):
    """run_id、node_id 或 exp_slug 不合法（CLI 退出码 2）。"""

    exit_code = 2


class RunIdConflictError(RuntimeError):
    """排他创建 run 目录重试耗尽（CLI 退出码 2）。"""

    exit_code = 2


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_compact(moment: datetime | None = None) -> str:
    """返回紧凑 UTC 时间戳 ``YYYYMMDDTHHMMSSZ``（避免路径非法字符）。"""
    moment = moment or utc_now()
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime(UTC_COMPACT_FORMAT)


def utc_iso(moment: datetime | None = None) -> str:
    """返回秒级 ISO-8601 UTC 时间 ``YYYY-MM-DDTHH:MM:SSZ``。"""
    moment = moment or utc_now()
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime(UTC_ISO_FORMAT)


def slugify_exp_name(value: str | None, *, max_length: int = GENERATED_SLUG_MAX_LENGTH) -> str:
    """将实验名转换为合法 ASCII 小写短名，空值回落 ``exp``。"""
    text = (value or "").strip().lower()
    ascii_text = "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in text)
    collapsed = re.sub(r"-+", "-", ascii_text).strip("-")
    if not collapsed:
        return "exp"
    return collapsed[:max_length].strip("-") or "exp"


def validate_node_id(node_id: str) -> str:
    if not isinstance(node_id, str) or not NODE_ID_RE.fullmatch(node_id):
        raise RunIdError(
            "node_id 必须匹配 ^[a-z0-9][a-z0-9-]{1,23}$（2-24 字符，小写字母数字与短横线）"
        )
    return node_id


def validate_exp_slug(slug: str, *, generated: bool = False) -> str:
    limit = GENERATED_SLUG_MAX_LENGTH if generated else MANUAL_SLUG_MAX_LENGTH
    if not isinstance(slug, str) or len(slug) > limit or not EXP_SLUG_RE.fullmatch(slug):
        raise RunIdError(
            f"exp_slug 必须匹配 ^[a-z0-9][a-z0-9-]{{0,{limit - 1}}}$（最长 {limit} 字符）"
        )
    return slug


def resolve_node_id(
    explicit: str | None = None,
    *,
    environ: dict[str, str] | None = None,
) -> str:
    """按 ``--node-id`` > ``EXP_NODE_ID`` > ``node-<sha256(hostname)[:8]>`` 解析。"""
    env = os.environ if environ is None else environ
    if explicit is not None:
        return validate_node_id(explicit)
    env_value = env.get("EXP_NODE_ID")
    if env_value:
        return validate_node_id(env_value.strip().lower())
    hostname = socket.gethostname() or "unknown"
    digest = hashlib.sha256(hostname.encode("utf-8")).hexdigest()[:8]
    return validate_node_id(f"node-{digest}")


def build_run_id(
    node_id: str,
    exp_slug: str,
    *,
    moment: datetime | None = None,
    random_hex: str | None = None,
    generated_slug: bool = False,
) -> str:
    """按给定段构造 run_id，并在返回前做完整校验与长度上限检查。"""
    validate_node_id(node_id)
    validate_exp_slug(exp_slug, generated=generated_slug)
    timestamp = utc_compact(moment)
    token = random_hex if random_hex is not None else secrets.token_hex(16)
    if not RANDOM_HEX_RE.fullmatch(token):
        raise RunIdError("run_id 随机段必须为 32 位小写十六进制")
    run_id = f"{timestamp}-{node_id}-{exp_slug}-{token}"
    return validate_run_id(run_id)


def generate_run_id(
    node_id: str,
    exp_slug: str,
    *,
    moment: datetime | None = None,
    generated_slug: bool = True,
) -> str:
    """生成候选 run_id；生成式调用将实验短名规范化并截断到 24 字符。"""
    normalized = slugify_exp_name(exp_slug) if generated_slug else exp_slug
    return build_run_id(
        node_id,
        normalized,
        moment=moment,
        generated_slug=generated_slug,
    )


def validate_run_id(run_id: str) -> str:
    if not isinstance(run_id, str):
        raise RunIdError("run_id 必须为字符串")
    if len(run_id) > MAX_RUN_ID_LENGTH:
        raise RunIdError(f"run_id 超过 {MAX_RUN_ID_LENGTH} 字符上限: {len(run_id)}")
    if not RUN_ID_RE.fullmatch(run_id):
        raise RunIdError(
            "run_id 必须匹配 ^{UTC}-{node_id}-{exp_slug}-{32hex}$ 且各段合法"
        )
    return run_id


def parse_run_id(run_id: str) -> dict[str, str]:
    """解析合法 run_id 的各段。

    ``node_id`` 与 ``exp_slug`` 都允许包含短横线，中间段存在多解时：
    优先识别默认的 ``node-<8hex>`` 主机回退格式，否则取最短的合法 ``node_id``
    前缀（通常为单个主机名 token），以便保留 ``exp_slug`` 内部的短横线。
    """
    validate_run_id(run_id)
    timestamp, rest = run_id.split("-", 1)
    middle, random_hex = rest.rsplit("-", 1)
    parts = middle.split("-")
    candidates: list[tuple[str, str]] = []
    for index in range(1, len(parts)):
        node_candidate = "-".join(parts[:index])
        slug_candidate = "-".join(parts[index:])
        if not node_candidate or not slug_candidate:
            continue
        if (
            NODE_ID_RE.fullmatch(node_candidate)
            and EXP_SLUG_RE.fullmatch(slug_candidate)
            and len(slug_candidate) <= MANUAL_SLUG_MAX_LENGTH
        ):
            candidates.append((node_candidate, slug_candidate))
    if not candidates:
        raise RunIdError(f"无法从 run_id 解析 node_id 与 exp_slug: {run_id}")
    default_node = re.compile(r"^node-[0-9a-f]{8}$")
    preferred = [item for item in candidates if default_node.fullmatch(item[0])]
    if preferred:
        node_id, exp_slug = preferred[0]
    else:
        node_id, exp_slug = min(
            candidates, key=lambda item: (item[0].count("-"), len(item[0]), item[0])
        )
    return {
        "timestamp": timestamp,
        "node_id": node_id,
        "exp_slug": exp_slug,
        "random_hex": random_hex,
    }


def reserve_run_dir(
    kind_root: Path,
    *,
    node_id: str,
    exp_slug: str,
    moment: datetime | None = None,
    max_retries: int = MAX_CREATE_RETRIES,
    generated_slug: bool = True,
) -> tuple[str, Path]:
    """排他创建 ``<kind_root>/<run_id>/``；冲突时重生成 32 位 hex 重试。

    创建成功后返回 ``(run_id, run_dir)``。重试耗尽抛出 ``RunIdConflictError``，
    不覆盖任何已有目录。
    """
    validate_node_id(node_id)
    normalized_slug = slugify_exp_name(exp_slug) if generated_slug else exp_slug
    validate_exp_slug(normalized_slug, generated=generated_slug)
    kind_root = Path(kind_root)
    try:
        kind_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RunIdConflictError(f"无法创建运行类型目录: {exc.__class__.__name__}") from exc

    timestamp = utc_compact(moment)
    attempts = max(1, int(max_retries))
    last_error: OSError | None = None
    for _ in range(attempts):
        token = secrets.token_hex(16)
        run_id = build_run_id(
            node_id,
            normalized_slug,
            moment=moment,
            random_hex=token,
            generated_slug=generated_slug,
        )
        run_dir = kind_root / run_id
        try:
            run_dir.mkdir(parents=False, exist_ok=False)
            return run_id, run_dir
        except FileExistsError as exc:
            last_error = exc
            continue
        except OSError as exc:
            last_error = exc
            continue
    detail = last_error.__class__.__name__ if last_error else "unknown"
    raise RunIdConflictError(
        f"run_id 目录排他创建重试 {attempts} 次后仍冲突（{detail}），未覆盖任何已有目录"
    )
