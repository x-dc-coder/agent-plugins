#!/usr/bin/env python3
"""skill-update-check.py — read-only multi-source update aggregator (Mode 1, R40-R46).

Design:
  - Local CLI + state.json ledger only; never upgrades, installs, or mutates monitored sources.
  - Five monitored source types: github, mcp, external_skill, external_plugin, web.
  - GitHub uses releases.atom first and commits/<branch>.atom as fallback (no anonymous REST API).
  - Web sources use RSS/Atom first, then conditional HTTP + CSS selector normalized-text SHA-256.
  - Each source is isolated: one failure yields status=error without aborting other sources.
  - --no-network performs zero network calls (all sources are reported as skipped).

Usage:
  uv run python scripts/skill-update-check.py --only-changed --format markdown
  uv run python scripts/skill-update-check.py --only-changed --format json
  uv run python scripts/skill-update-check.py --no-network
  uv run python scripts/skill-update-check.py --state state.json --config sources.json
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

SKILLS_ROOT = Path(__file__).resolve().parent.parent

STATE_SCHEMA_VERSION = 1
USER_AGENT = "skill-update-check/2.0"
VALID_STATUSES = ("updated", "unchanged", "error", "skipped")

# Default ledger lives in the XDG state directory so normal runs keep the repo clean.
def default_state_path() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser()
    return base / "dc-skills" / "update-check" / "state.json"


# Default monitored sources use only retained capabilities (R32/R37/R38).
DEFAULT_SOURCES: list[dict[str, Any]] = [
    {
        "id": "github:colbymchenry/codegraph",
        "type": "github",
        "repo": "colbymchenry/codegraph",
        "branch": "main",
    },
    {
        "id": "mcp:mmdc",
        "type": "mcp",
        "registry": "npm",
        "package": "@mermaid-js/mermaid-cli",
    },
]

SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")

SECRET_KEY_RE = re.compile(
    r"(?i)(^|[_-])(token|secret|password|passwd|api[_-]?key|apikey|auth|authorization|"
    r"cookie|session|signature|sig|credential|private[_-]?key)([_-]|$)"
)

# Values expanded from ${ENV_VAR} in request headers are remembered so they can be redacted.
_RUNTIME_SECRETS: set[str] = set()


# ══ Version helpers (preserved semver helpers) ═══════════════════════════════

def parse_semver(text: str) -> tuple[int, int, int] | None:
    """Extract (major, minor, patch) from an arbitrary version string."""
    m = SEMVER_RE.search(text or "")
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def is_newer(candidate: str, current: str) -> bool:
    a, b = parse_semver(candidate), parse_semver(current)
    if a is None or b is None:
        return False
    return a > b


def highest_semver(versions: list[str]) -> str | None:
    """Return the highest numeric semver in a version list."""
    best, best_key = None, None
    for v in versions:
        key = parse_semver(v)
        if key is None:
            continue
        if best_key is None or key > best_key:
            best, best_key = v, key
    return best


# ══ Secret redaction (R46) ══════════════════════════════════════════════════

def _sensitive_env_values() -> list[str]:
    values = set(_RUNTIME_SECRETS)
    for name, value in os.environ.items():
        if value and len(value) >= 4 and SECRET_KEY_RE.search(name):
            values.add(value)
    return sorted(values, key=len, reverse=True)


def redact_secrets(text: Any) -> str:
    """Remove tokens, cookies, auth headers, URL credentials, and env secret values."""
    out = "" if text is None else str(text)
    if not out:
        return out
    for value in _sensitive_env_values():
        out = out.replace(value, "[REDACTED]")
    # Bearer / Basic credentials
    out = re.sub(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", r"\1 [REDACTED]", out)
    # Cookie / API-key style headers
    out = re.sub(
        r"(?i)\b(cookie|set-cookie|x-api-key)\s*:\s*[^\r\n]+",
        r"\1: [REDACTED]",
        out,
    )
    # Authorization headers not already normalized to Bearer/Basic [REDACTED]
    out = re.sub(
        r"(?i)\b(authorization|proxy-authorization)\s*:\s*"
        r"(?!Bearer \[REDACTED\]|Basic \[REDACTED\]|\[REDACTED\])[^\r\n]+",
        r"\1: [REDACTED]",
        out,
    )
    # Sensitive query/form parameters
    out = re.sub(
        r"(?i)([?&;,]|\s|^)(token|access_token|refresh_token|api_key|apikey|key|secret|"
        r"password|passwd|auth|authorization|signature|sig|cookie|session|code)=([^&\s;,]*)",
        r"\1\2=[REDACTED]",
        out,
    )
    # URL userinfo credentials
    out = re.sub(r"(https?://)([^/@\s]+)@", r"\1[REDACTED]@", out)
    return out


def sanitize_url(url: Any) -> str:
    """Return a public-safe URL with userinfo and sensitive query values redacted."""
    if not url:
        return ""
    raw = str(url)
    try:
        parts = urllib.parse.urlsplit(raw)
        netloc = parts.netloc
        if "@" in netloc:
            netloc = "[REDACTED]@" + netloc.rsplit("@", 1)[-1]
        query_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        safe_pairs: list[tuple[str, str]] = []
        for k, v in query_pairs:
            if SECRET_KEY_RE.search(k) or k.lower() in {
                "token", "access_token", "refresh_token", "api_key", "apikey",
                "key", "secret", "password", "passwd", "auth", "signature",
                "sig", "cookie", "session", "code",
            }:
                safe_pairs.append((k, "[REDACTED]"))
            else:
                safe_pairs.append((k, v))
        cleaned = urllib.parse.urlunsplit(
            (parts.scheme, netloc, parts.path, urllib.parse.urlencode(safe_pairs), "")
        )
        return redact_secrets(cleaned)
    except Exception:
        return redact_secrets(raw)


# ══ Network layer (read-only, proxy fallback preserved) ═════════════════════

@dataclass
class HttpResult:
    status: int
    body: str = ""
    etag: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


def _openers() -> list[urllib.request.OpenerDirector]:
    """Return openers: env proxy / direct first, then local 7890 proxy fallback."""
    candidates: list[dict[str, str] | None] = []
    env_proxy = (
        os.environ.get("https_proxy")
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("http_proxy")
        or os.environ.get("HTTP_PROXY")
    )
    if env_proxy:
        candidates.append({"http": env_proxy, "https": env_proxy})
    candidates.append(None)  # direct
    candidates.append({"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})
    return [urllib.request.build_opener(urllib.request.ProxyHandler(p)) for p in candidates]


def http_get(
    url: str,
    *,
    etag: str | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 8,
) -> HttpResult:
    """Read-only GET with optional If-None-Match. Returns 304 results instead of raising."""
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update({str(k): str(v) for k, v in headers.items()})
    if etag:
        req_headers["If-None-Match"] = etag

    last_err: Exception | None = None
    for opener in _openers():
        req = urllib.request.Request(url, headers=req_headers, method="GET")
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                resp_headers = getattr(resp, "headers", None)
                return HttpResult(
                    status=int(getattr(resp, "status", 200) or 200),
                    body=raw.decode("utf-8", errors="replace"),
                    etag=(resp_headers.get("ETag") if resp_headers else None),
                    headers={str(k): str(v) for k, v in (resp_headers.items() if resp_headers else [])},
                )
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                resp_headers = getattr(exc, "headers", None)
                return HttpResult(
                    status=304,
                    body="",
                    etag=(resp_headers.get("ETag") if resp_headers else etag) or etag,
                    headers={str(k): str(v) for k, v in (resp_headers.items() if resp_headers else [])},
                )
            last_err = exc
        except Exception as exc:  # noqa: BLE001 - try next opener / proxy fallback
            last_err = exc
    raise last_err if last_err is not None else RuntimeError("no opener succeeded")


def fetch_json(url: str, timeout: float = 8) -> Any:
    """Compatibility helper: read-only GET JSON."""
    resp = http_get(url, timeout=timeout)
    if resp.status != 200:
        raise RuntimeError(f"HTTP {resp.status}")
    return json.loads(resp.body)


ENV_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env(value: Any) -> str:
    def repl(match: re.Match[str]) -> str:
        secret = os.environ.get(match.group(1), "")
        if secret:
            _RUNTIME_SECRETS.add(secret)
        return secret

    return ENV_REF_RE.sub(repl, str(value))


def _build_headers(source: dict[str, Any]) -> dict[str, str]:
    """Build per-source headers. Header values are never emitted in output or state."""
    headers = {
        "Accept": "application/atom+xml, application/xml, application/json, text/html, */*;q=0.8",
    }
    raw = source.get("headers")
    if isinstance(raw, dict):
        for key, value in raw.items():
            headers[str(key)] = _expand_env(value)
    token_env = source.get("token_env") or source.get("auth_token_env")
    if token_env:
        token = os.environ.get(str(token_env), "")
        if token:
            _RUNTIME_SECRETS.add(token)
            headers["Authorization"] = f"Bearer {token}"
    return headers


# ══ Atom / RSS parsing and HTML selector extraction ═════════════════════════

def _local_name(tag: Any) -> str:
    text = str(tag or "")
    if "}" in text:
        return text.rsplit("}", 1)[-1].lower()
    return text.lower()


def _child_text(element: ET.Element, names: set[str]) -> str:
    for child in list(element):
        if _local_name(child.tag) not in names:
            continue
        text = (child.text or "").strip()
        if text:
            return text
        href = (child.attrib.get("href") or "").strip()
        if href:
            return href
    return ""


def parse_feed(xml_text: str) -> list[dict[str, str]]:
    """Parse Atom entries or RSS items into normalized dictionaries."""
    root = ET.fromstring(xml_text)
    entries: list[dict[str, str]] = []
    for element in root.iter():
        if _local_name(element.tag) not in ("entry", "item"):
            continue
        entries.append(
            {
                "title": _child_text(element, {"title"}),
                "id": _child_text(element, {"id", "guid"}),
                "link": _child_text(element, {"link"}),
                "updated": _child_text(element, {"updated", "published", "pubdate", "date"}),
                "summary": _child_text(element, {"summary", "description", "content"}),
            }
        )
    return entries


def parse_atom(xml_text: str) -> list[dict[str, str]]:
    """Atom parsing entry point (also accepts RSS for convenience)."""
    return parse_feed(xml_text)


class _HtmlNode:
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "_HtmlNode | None") -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[_HtmlNode | str] = []
        self.parent = parent


VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}
SKIP_TEXT_TAGS = {"script", "style", "noscript", "template"}
BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
    "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3",
    "h4", "h5", "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre",
    "section", "table", "td", "th", "tr", "ul",
}


class _TreeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _HtmlNode("#document", {}, None)
        self._stack: list[_HtmlNode] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _HtmlNode(
            tag.lower(),
            {str(k).lower(): (v or "") for k, v in attrs},
            self._stack[-1],
        )
        self._stack[-1].children.append(node)
        if node.tag not in VOID_TAGS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = _HtmlNode(
            tag.lower(),
            {str(k).lower(): (v or "") for k, v in attrs},
            self._stack[-1],
        )
        self._stack[-1].children.append(node)

    def handle_endtag(self, tag: str) -> None:
        closing = tag.lower()
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == closing:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if data:
            self._stack[-1].children.append(data)


def parse_html(html_text: str) -> _HtmlNode:
    parser = _TreeParser()
    parser.feed(html_text or "")
    parser.close()
    return parser.root


def _split_selector_list(selector: str) -> list[str]:
    groups: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    for ch in selector:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            groups.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    groups.append("".join(buf))
    return [g.strip() for g in groups if g.strip()]


def _selector_parts(selector: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    for ch in selector:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in "\"'":
            quote = ch
            buf.append(ch)
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth = max(0, depth - 1)
        if ch.isspace() and depth == 0:
            if buf:
                parts.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


def _matches_simple(node: _HtmlNode, simple: str) -> bool:
    if node.tag == "#document":
        return False
    if simple == "*":
        return True
    match = re.match(r"^([a-zA-Z][\w-]*|\*)?", simple)
    tag = match.group(1) if match else None
    pos = match.end() if match else 0
    if tag and tag != "*" and node.tag != tag.lower():
        return False
    rest = simple[pos:]
    idx = 0
    while idx < len(rest):
        ch = rest[idx]
        if ch in ".#":
            m = re.match(r"[.#]([\w-]+)", rest[idx:])
            if not m:
                return False
            value = m.group(1)
            if ch == "#":
                if node.attrs.get("id") != value:
                    return False
            else:
                classes = set(node.attrs.get("class", "").split())
                if value not in classes:
                    return False
            idx += m.end()
        elif ch == "[":
            end = rest.find("]", idx)
            if end == -1:
                return False
            body = rest[idx + 1 : end].strip()
            if "=" in body:
                key, value = body.split("=", 1)
                key = key.strip().lower()
                value = value.strip().strip("\"'")
                if node.attrs.get(key) != value:
                    return False
            else:
                if body.lower() not in node.attrs:
                    return False
            idx = end + 1
        elif ch.isspace():
            idx += 1
        else:
            return False
    return True


def _iter_nodes(root: _HtmlNode):
    yield root
    for child in root.children:
        if isinstance(child, _HtmlNode):
            yield from _iter_nodes(child)


def select_nodes(root: _HtmlNode, selector: str) -> list[_HtmlNode]:
    matched: list[_HtmlNode] = []
    seen: set[int] = set()
    for group in _split_selector_list(selector):
        parts = _selector_parts(group)
        if not parts:
            continue
        for node in _iter_nodes(root):
            if not _matches_simple(node, parts[-1]):
                continue
            ok = True
            ancestor: _HtmlNode | None = node.parent
            for part in reversed(parts[:-1]):
                while ancestor is not None and not _matches_simple(ancestor, part):
                    ancestor = ancestor.parent
                if ancestor is None:
                    ok = False
                    break
                ancestor = ancestor.parent
            if ok and id(node) not in seen:
                seen.add(id(node))
                matched.append(node)
    return matched


def _node_text(node: _HtmlNode | str) -> str:
    if isinstance(node, str):
        return node
    if node.tag in SKIP_TEXT_TAGS:
        return ""
    pieces: list[str] = []
    for child in node.children:
        if isinstance(child, str):
            pieces.append(child)
        else:
            text = _node_text(child)
            if child.tag in BLOCK_TAGS:
                pieces.append(f" {text} ")
            else:
                pieces.append(text)
    return "".join(pieces)


TIMESTAMP_RE = re.compile(
    r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}[T ]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?"
    r"(?:Z|[+-]\d{2}:?\d{2})?\b"
)
TIME_ONLY_RE = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")


def normalize_text(text: Any) -> str:
    """Normalize extracted text: unescape, drop timestamps, collapse whitespace."""
    out = html_lib.unescape("" if text is None else str(text))
    out = TIMESTAMP_RE.sub(" ", out)
    out = TIME_ONLY_RE.sub(" ", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def sha256_text(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def extract_selector_text(html_text: str, selector: str) -> str:
    """Extract normalized text of nodes matching a simple CSS selector."""
    root = parse_html(html_text)
    nodes = select_nodes(root, selector)
    if not nodes:
        raise ValueError(f"CSS selector matched no elements: {selector}")
    combined = " ".join(_node_text(node) for node in nodes)
    return normalize_text(combined)


# ══ State ledger (R43) ═══════════════════════════════════════════════════════

def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _backup_corrupt_state(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    backup = path.with_name(f"{path.name}.bak.{stamp}")
    counter = 1
    while backup.exists():
        backup = path.with_name(f"{path.name}.bak.{stamp}.{counter}")
        counter += 1
    os.replace(path, backup)
    return backup


def empty_state() -> dict[str, Any]:
    return {"schema_version": STATE_SCHEMA_VERSION, "sources": {}}


def load_state(path: Path) -> dict[str, Any]:
    """Load ledger. Corrupt/unreadable state is backed up and rebuilt cleanly."""
    path = Path(path)
    if not path.exists():
        return empty_state()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("state root must be an object")
        if data.get("schema_version") != STATE_SCHEMA_VERSION:
            raise ValueError("unsupported state schema_version")
        raw_sources = data.get("sources")
        if not isinstance(raw_sources, dict):
            raise ValueError("state sources must be an object")
        sources: dict[str, dict[str, Any]] = {}
        for sid, record in raw_sources.items():
            if not isinstance(record, dict):
                raise ValueError("state source record must be an object")
            sources[str(sid)] = {
                "version": record.get("version"),
                "etag": record.get("etag"),
                "hash": record.get("hash"),
                "checked_at": record.get("checked_at"),
            }
        return {"schema_version": STATE_SCHEMA_VERSION, "sources": sources}
    except Exception:
        # Never silently drop corrupt history: back it up first, then rebuild cleanly.
        _backup_corrupt_state(path)
        return empty_state()


def save_state(path: Path, state: dict[str, Any]) -> None:
    """Atomically write state.json via same-directory temp file + os.replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": STATE_SCHEMA_VERSION,
        "sources": state.get("sources", {}),
    }
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# ══ Source checkers ══════════════════════════════════════════════════════════

def _source_id(source: dict[str, Any]) -> str:
    sid = source.get("id")
    if sid:
        return str(sid)
    stype = str(source.get("type") or "source").lower()
    for key in ("repo", "package", "pkg", "name"):
        if source.get(key):
            return f"{stype}:{source[key]}"
    for key in ("url", "feed_url", "endpoint", "manifest_url"):
        if source.get(key):
            return f"{stype}:{sanitize_url(source[key])}"
    return f"{stype}:unnamed"


def _source_public_url(source: dict[str, Any]) -> str:
    stype = str(source.get("type") or "").lower()
    if stype == "github" and source.get("repo"):
        return f"https://github.com/{source['repo']}"
    if stype == "mcp":
        registry = str(source.get("registry") or "").lower()
        pkg = source.get("package") or source.get("pkg")
        if registry == "npm" and pkg:
            return f"https://www.npmjs.com/package/{pkg}"
        if registry == "pypi" and pkg:
            return f"https://pypi.org/project/{pkg}/"
    for key in ("url", "feed_url", "endpoint", "manifest_url"):
        if source.get(key):
            return sanitize_url(source[key])
    return ""


def _check_github_atom(
    source: dict[str, Any],
    prev: dict[str, Any] | None,
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    repo = source.get("repo") or source.get("repository")
    if not repo:
        raise ValueError("github source requires 'repo'")
    branch = str(source.get("branch") or "main")
    prev_etag = prev.get("etag") if prev else None
    public_url = f"https://github.com/{repo}"
    release_url = f"https://github.com/{repo}/releases.atom"
    commit_url = (
        f"https://github.com/{repo}/commits/"
        f"{urllib.parse.quote(branch, safe='')}.atom"
    )

    used = "releases"
    response: HttpResult | None = None
    entries: list[dict[str, str]] = []
    release_error: Exception | None = None

    try:
        response = http_get(release_url, etag=prev_etag, headers=headers, timeout=timeout)
        if response.status == 304:
            return {
                "not_modified": True,
                "etag": prev_etag,
                "url": public_url,
                "message": "304 Not Modified (releases.atom)",
            }
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        entries = parse_feed(response.body)
        if not entries:
            raise RuntimeError("no release entries")
    except Exception as exc:  # noqa: BLE001 - fallback to commits atom
        release_error = exc
        response = None
        entries = []

    if response is None:
        used = "commits"
        try:
            response = http_get(commit_url, etag=prev_etag, headers=headers, timeout=timeout)
            if response.status == 304:
                return {
                    "not_modified": True,
                    "etag": prev_etag,
                    "url": public_url,
                    "message": f"304 Not Modified (commits/{branch}.atom)",
                }
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            entries = parse_feed(response.body)
            if not entries:
                raise RuntimeError("no commit entries")
        except Exception as commit_error:  # noqa: BLE001
            raise RuntimeError(
                f"github atom fetch failed: releases={release_error}; commits={commit_error}"
            )

    latest = entries[0]
    if used == "releases":
        version = _release_version(latest)
    else:
        version = _commit_version(latest)
    return {
        "not_modified": False,
        "version": version,
        "etag": response.etag if response else None,
        "hash": None,
        "url": public_url,
        "message": f"source={used}",
    }


def _release_version(entry: dict[str, str]) -> str | None:
    for key in ("title", "id", "link"):
        text = entry.get(key) or ""
        match = SEMVER_RE.search(text)
        if match:
            return match.group(0)
    for key in ("title", "id", "updated"):
        if entry.get(key):
            return entry[key].strip()
    return None


def _commit_version(entry: dict[str, str]) -> str | None:
    ident = (entry.get("id") or "").strip()
    if ident:
        tail = ident.rstrip("/").rsplit("/", 1)[-1]
        if tail:
            return tail
    title = (entry.get("title") or entry.get("updated") or "").strip()
    if title:
        match = SEMVER_RE.search(title)
        return match.group(0) if match else title
    return None


def _check_mcp(
    source: dict[str, Any],
    prev: dict[str, Any] | None,
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    registry = str(source.get("registry") or source.get("channel") or "").lower()
    pkg = source.get("package") or source.get("pkg")
    prev_etag = prev.get("etag") if prev else None

    if registry == "npm":
        if not pkg:
            raise ValueError("mcp npm source requires 'package'")
        url = (
            "https://registry.npmjs.org/"
            f"{urllib.parse.quote(str(pkg), safe='@')}/latest"
        )
        response = http_get(url, etag=prev_etag, headers=headers, timeout=timeout)
        if response.status == 304:
            return {
                "not_modified": True,
                "etag": prev_etag,
                "url": _source_public_url(source),
                "message": "304 Not Modified",
            }
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        doc = json.loads(response.body)
        version = doc.get("version") if isinstance(doc, dict) else None
        if version is None and isinstance(doc, dict):
            version = (doc.get("dist-tags") or {}).get("latest")
        return {
            "not_modified": False,
            "version": str(version) if version is not None else None,
            "etag": response.etag,
            "hash": None,
            "url": _source_public_url(source),
            "message": "npm latest",
        }

    if registry == "pypi":
        if not pkg:
            raise ValueError("mcp pypi source requires 'package'")
        url = f"https://pypi.org/pypi/{urllib.parse.quote(str(pkg), safe='')}/json"
        response = http_get(url, etag=prev_etag, headers=headers, timeout=timeout)
        if response.status == 304:
            return {
                "not_modified": True,
                "etag": prev_etag,
                "url": _source_public_url(source),
                "message": "304 Not Modified",
            }
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        doc = json.loads(response.body)
        info = doc.get("info") if isinstance(doc, dict) else None
        version = info.get("version") if isinstance(info, dict) else None
        return {
            "not_modified": False,
            "version": str(version) if version is not None else None,
            "etag": response.etag,
            "hash": None,
            "url": _source_public_url(source),
            "message": "pypi latest",
        }

    if registry in ("http", "https", "endpoint"):
        url = source.get("url") or source.get("endpoint")
        if not url:
            raise ValueError("mcp http source requires 'url'")
        response = http_get(url, etag=prev_etag, headers=headers, timeout=timeout)
        if response.status == 304:
            return {
                "not_modified": True,
                "etag": prev_etag,
                "url": sanitize_url(url),
                "message": "304 Not Modified",
            }
        if response.status != 200:
            raise RuntimeError(f"HTTP {response.status}")
        version = None
        try:
            doc = json.loads(response.body)
            if isinstance(doc, dict):
                if doc.get("version") is not None:
                    version = str(doc.get("version"))
                elif isinstance(doc.get("info"), dict) and doc["info"].get("version") is not None:
                    version = str(doc["info"]["version"])
        except Exception:
            version = None
        normalized = normalize_text(response.body)
        return {
            "not_modified": False,
            "version": version,
            "etag": response.etag,
            "hash": sha256_text(normalized),
            "url": sanitize_url(url),
            "message": "endpoint health=ok",
        }

    raise ValueError(f"unsupported mcp registry: {registry or '(missing)'}")


def _check_external_skill(
    source: dict[str, Any],
    prev: dict[str, Any] | None,
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    method = str(source.get("method") or "").lower()
    if not method:
        if source.get("repo"):
            method = "github"
        elif source.get("command"):
            method = "command"
        else:
            method = "npx"

    if method in ("github", "atom"):
        return _check_github_atom(source, prev, headers, timeout)

    if method == "npx":
        command = ["npx", "skills", "check", *[str(a) for a in source.get("args") or []]]
    elif method == "skills-check":
        command = ["skills-check", *[str(a) for a in source.get("args") or []]]
    elif method == "command":
        raw_cmd = source.get("command")
        if isinstance(raw_cmd, str):
            command = [raw_cmd]
        elif isinstance(raw_cmd, list):
            command = [str(part) for part in raw_cmd]
        else:
            raise ValueError("external_skill command method requires 'command'")
    else:
        raise ValueError(f"unsupported external_skill method: {method}")

    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout if timeout > 0 else 30,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"command not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"command timed out: {command[0]}") from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        summary = detail[0] if detail else f"exit code {proc.returncode}"
        raise RuntimeError(f"command failed ({proc.returncode}): {summary}")

    output = (proc.stdout or "").strip()
    match = SEMVER_RE.search(output)
    normalized = normalize_text(output)
    return {
        "not_modified": False,
        "version": match.group(0) if match else None,
        "etag": None,
        "hash": sha256_text(normalized) if normalized else None,
        "url": sanitize_url(source.get("url") or ""),
        "message": f"method={method}",
    }


def _extract_manifest_version(doc: Any, field_path: str | None = None) -> str | None:
    if field_path:
        current = doc
        for part in str(field_path).split("."):
            if isinstance(current, dict):
                current = current.get(part)
            elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
                current = current[int(part)]
            else:
                return None
        return str(current) if current is not None else None
    if not isinstance(doc, dict):
        return None
    if doc.get("version") is not None:
        return str(doc["version"])
    info = doc.get("info")
    if isinstance(info, dict) and info.get("version") is not None:
        return str(info["version"])
    plugins = doc.get("plugins")
    if isinstance(plugins, list):
        parts: list[str] = []
        for item in plugins:
            if isinstance(item, dict) and item.get("version") is not None:
                name = item.get("name") or "plugin"
                parts.append(f"{name}@{item['version']}")
        if parts:
            return ",".join(parts)
    return None


def _check_external_plugin(
    source: dict[str, Any],
    prev: dict[str, Any] | None,
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    url = source.get("url") or source.get("manifest_url")
    if not url:
        raise ValueError("external_plugin source requires 'url'")
    prev_etag = prev.get("etag") if prev else None
    response = http_get(url, etag=prev_etag, headers=headers, timeout=timeout)
    if response.status == 304:
        return {
            "not_modified": True,
            "etag": prev_etag,
            "url": sanitize_url(url),
            "message": "304 Not Modified",
        }
    if response.status != 200:
        raise RuntimeError(f"HTTP {response.status}")
    try:
        doc = json.loads(response.body)
    except Exception as exc:
        raise RuntimeError(f"invalid JSON manifest: {exc}") from exc
    version = _extract_manifest_version(doc, source.get("field"))
    canonical = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return {
        "not_modified": False,
        "version": version,
        "etag": response.etag,
        "hash": sha256_text(canonical),
        "url": sanitize_url(url),
        "message": "manifest fetched",
    }


def _check_web(
    source: dict[str, Any],
    prev: dict[str, Any] | None,
    headers: dict[str, str],
    timeout: float,
) -> dict[str, Any]:
    feed_url = source.get("feed_url") or source.get("feed")
    page_url = source.get("url") or source.get("page_url")
    selector = source.get("selector")
    prev_etag = prev.get("etag") if prev else None
    errors: list[str] = []

    if feed_url:
        try:
            response = http_get(feed_url, etag=prev_etag, headers=headers, timeout=timeout)
            if response.status == 304:
                return {
                    "not_modified": True,
                    "etag": prev_etag,
                    "url": sanitize_url(feed_url),
                    "message": "304 Not Modified (feed)",
                }
            if response.status != 200:
                raise RuntimeError(f"HTTP {response.status}")
            entries = parse_feed(response.body)
            if not entries:
                raise RuntimeError("empty feed")
            blocks: list[str] = []
            for entry in entries:
                parts = [
                    normalize_text(entry.get("title", "")),
                    normalize_text(entry.get("link") or entry.get("id", "")),
                    normalize_text(entry.get("summary", "")),
                ]
                block = " | ".join(part for part in parts if part)
                if block:
                    blocks.append(block)
            normalized = "\n".join(blocks)
            return {
                "not_modified": False,
                "version": None,
                "etag": response.etag,
                "hash": sha256_text(normalized),
                "url": sanitize_url(feed_url),
                "message": "source=feed",
            }
        except Exception as exc:  # noqa: BLE001 - fall back to selector mode
            errors.append(f"feed: {exc}")
            if not (page_url and selector):
                raise RuntimeError("; ".join(errors))

    if not page_url:
        raise ValueError("web source requires 'feed_url' or 'url'")
    if not selector:
        raise ValueError("web source requires 'selector' for HTML mode (R42)")

    response = http_get(page_url, etag=prev_etag, headers=headers, timeout=timeout)
    if response.status == 304:
        return {
            "not_modified": True,
            "etag": prev_etag,
            "url": sanitize_url(page_url),
            "message": "304 Not Modified (html)",
        }
    if response.status != 200:
        raise RuntimeError(f"HTTP {response.status}")
    normalized = extract_selector_text(response.body, str(selector))
    return {
        "not_modified": False,
        "version": None,
        "etag": response.etag,
        "hash": sha256_text(normalized),
        "url": sanitize_url(page_url),
        "message": f"selector={selector}",
    }


def check_source(
    source: dict[str, Any],
    prev: dict[str, Any] | None,
    *,
    no_network: bool = False,
    timeout: float = 8,
    now: str | None = None,
) -> dict[str, Any]:
    """Check a single source. Never raises; returns a result with one of 4 statuses."""
    sid = _source_id(source)
    stype = str(source.get("type") or "").strip().lower()
    checked_at = now or now_iso()
    result: dict[str, Any] = {
        "id": sid,
        "type": stype,
        "status": "error",
        "version": None,
        "previous_version": prev.get("version") if prev else None,
        "etag": None,
        "hash": None,
        "checked_at": checked_at,
        "url": sanitize_url(_source_public_url(source)),
        "message": "",
    }

    if no_network:
        result["status"] = "skipped"
        result["message"] = "offline mode: network disabled"
        return result

    try:
        headers = _build_headers(source)
        source_timeout = float(source.get("timeout") or timeout)
        if stype == "github":
            observed = _check_github_atom(source, prev, headers, source_timeout)
        elif stype == "mcp":
            observed = _check_mcp(source, prev, headers, source_timeout)
        elif stype == "external_skill":
            observed = _check_external_skill(source, prev, headers, source_timeout)
        elif stype == "external_plugin":
            observed = _check_external_plugin(source, prev, headers, source_timeout)
        elif stype == "web":
            observed = _check_web(source, prev, headers, source_timeout)
        else:
            raise ValueError(f"unsupported source type: {stype or '(missing)'}")
    except Exception as exc:  # noqa: BLE001 - single-source isolation (R45)
        result["status"] = "error"
        result["message"] = redact_secrets(str(exc) or exc.__class__.__name__)
        return result

    if observed.get("not_modified"):
        if prev is None:
            result["status"] = "error"
            result["message"] = "304 Not Modified without cached state"
            return result
        result["status"] = "unchanged"
        result["version"] = prev.get("version")
        result["etag"] = prev.get("etag")
        result["hash"] = prev.get("hash")
        result["checked_at"] = prev.get("checked_at") or checked_at
        result["url"] = sanitize_url(observed.get("url") or result["url"])
        result["message"] = redact_secrets(observed.get("message") or "304 Not Modified")
        return result

    version = observed.get("version")
    etag = observed.get("etag")
    digest = observed.get("hash")
    result["version"] = version
    result["etag"] = etag
    result["hash"] = digest
    result["url"] = sanitize_url(observed.get("url") or result["url"])
    result["message"] = redact_secrets(observed.get("message") or "")
    current_version = source.get("current_version") or source.get("current")
    if current_version is not None:
        result["current_version"] = current_version

    changed = (
        prev is None
        or version != prev.get("version")
        or etag != prev.get("etag")
        or digest != prev.get("hash")
    )
    if changed:
        result["status"] = "updated"
        result["checked_at"] = checked_at
    else:
        result["status"] = "unchanged"
        result["checked_at"] = prev.get("checked_at") or checked_at
    return result


def update_state_sources(
    previous_sources: dict[str, dict[str, Any]],
    results: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Merge results into ledger; unchanged/error/skipped preserve prior timestamps/history."""
    merged = {sid: dict(record) for sid, record in previous_sources.items()}
    for result in results:
        sid = result["id"]
        status = result.get("status")
        if status == "updated":
            merged[sid] = {
                "version": result.get("version"),
                "etag": result.get("etag"),
                "hash": result.get("hash"),
                "checked_at": result.get("checked_at"),
            }
        elif status == "unchanged":
            if sid not in merged:
                merged[sid] = {
                    "version": result.get("version"),
                    "etag": result.get("etag"),
                    "hash": result.get("hash"),
                    "checked_at": result.get("checked_at"),
                }
        else:
            # error / skipped: keep prior known good record if present.
            if sid not in merged:
                merged[sid] = {
                    "version": None,
                    "etag": None,
                    "hash": None,
                    "checked_at": result.get("checked_at"),
                }
    return merged


# ══ Config loading ═══════════════════════════════════════════════════════════

def normalize_sources(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, dict) and "sources" in raw:
        raw = raw["sources"]
    if isinstance(raw, dict):
        items: list[dict[str, Any]] = []
        for sid, cfg in raw.items():
            if not isinstance(cfg, dict):
                continue
            item = dict(cfg)
            item.setdefault("id", str(sid))
            items.append(item)
        return items
    if isinstance(raw, list):
        return [dict(item) for item in raw if isinstance(item, dict)]
    raise ValueError("config must contain a list or mapping of sources")


def load_sources_config(path: Path | None) -> list[dict[str, Any]]:
    if path is None:
        return [dict(source) for source in DEFAULT_SOURCES]
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        import yaml  # type: ignore

        data = yaml.safe_load(text)
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            import yaml  # type: ignore

            data = yaml.safe_load(text)
    if data is None:
        return []
    return normalize_sources(data)


# ══ Aggregator runner, renderers, CLI ════════════════════════════════════════

def run_aggregator(
    sources: list[dict[str, Any]],
    state_path: Path,
    *,
    no_network: bool = False,
    timeout: float = 8,
    now: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    state = load_state(state_path)
    previous = state.get("sources", {})
    run_time = now or now_iso()
    results: list[dict[str, Any]] = []
    for source in sources:
        if not isinstance(source, dict):
            continue
        sid = _source_id(source)
        prev = previous.get(sid)
        results.append(
            check_source(
                source,
                prev,
                no_network=no_network,
                timeout=timeout,
                now=run_time,
            )
        )
    state = {
        "schema_version": STATE_SCHEMA_VERSION,
        "sources": update_state_sources(previous, results),
    }
    save_state(state_path, state)
    return results, state


def _counts(results: list[dict[str, Any]]) -> dict[str, int]:
    counts = {status: 0 for status in VALID_STATUSES}
    for result in results:
        status = result.get("status")
        if status in counts:
            counts[status] += 1
    return counts


def render_markdown(
    results: list[dict[str, Any]],
    *,
    counts: dict[str, int] | None = None,
    only_changed: bool = False,
    generated_at: str | None = None,
) -> str:
    summary = counts or _counts(results)
    lines: list[str] = [
        "# Skill Update Check",
        "",
        f"- generated_at: {redact_secrets(generated_at or now_iso())}",
        f"- only_changed: {'yes' if only_changed else 'no'}",
        "- summary: "
        + " ".join(f"{status}={summary.get(status, 0)}" for status in VALID_STATUSES),
    ]
    grouped: dict[str, list[dict[str, Any]]] = {status: [] for status in VALID_STATUSES}
    for result in results:
        status = result.get("status")
        if status in grouped:
            grouped[status].append(result)

    if not results:
        lines.extend(["", "No changes detected." if only_changed else "No sources checked."])
        return "\n".join(lines) + "\n"

    for status in VALID_STATUSES:
        items = grouped[status]
        if not items:
            continue
        lines.extend(["", f"## {status} ({len(items)})"])
        for item in items:
            rid = redact_secrets(item.get("id", ""))
            stype = redact_secrets(item.get("type", ""))
            prev_ver = item.get("previous_version")
            cur_ver = item.get("version")
            version_text = ""
            if prev_ver is not None or cur_ver is not None:
                version_text = f" {prev_ver or '-'} -> {cur_ver or '-'}"
            lines.append(f"- `{rid}` ({stype}){version_text}")
            if item.get("url"):
                lines.append(f"  - url: {sanitize_url(item.get('url'))}")
            if item.get("hash"):
                lines.append(f"  - hash: {redact_secrets(item.get('hash'))}")
            if item.get("etag"):
                lines.append(f"  - etag: {redact_secrets(item.get('etag'))}")
            if item.get("message"):
                lines.append(f"  - message: {redact_secrets(item.get('message'))}")
            if item.get("checked_at"):
                lines.append(f"  - checked_at: {redact_secrets(item.get('checked_at'))}")
    return "\n".join(lines) + "\n"


def render_json(
    results: list[dict[str, Any]],
    *,
    counts: dict[str, int] | None = None,
    only_changed: bool = False,
    generated_at: str | None = None,
) -> str:
    summary = counts or _counts(results)
    safe_results: list[dict[str, Any]] = []
    for item in results:
        safe_item = dict(item)
        for key in ("id", "type", "message", "version", "previous_version", "etag", "hash", "checked_at"):
            if safe_item.get(key) is not None:
                safe_item[key] = redact_secrets(safe_item.get(key))
        if safe_item.get("url"):
            safe_item["url"] = sanitize_url(safe_item.get("url"))
        safe_results.append(safe_item)
    payload = {
        "schema_version": STATE_SCHEMA_VERSION,
        "generated_at": generated_at or now_iso(),
        "only_changed": only_changed,
        "counts": summary,
        "results": safe_results,
        # Alias kept for consumers that name the collection after state.json's "sources".
        "sources": safe_results,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only multi-source update aggregator (Mode 1, R40-R46)"
    )
    parser.add_argument(
        "--only-changed",
        action="store_true",
        help="Only output sources whose version, ETag, or content hash changed",
    )
    parser.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        help="Output format (default: markdown)",
    )
    parser.add_argument(
        "--no-network",
        action="store_true",
        help="Make zero network calls; all sources are reported as skipped",
    )
    parser.add_argument(
        "--state",
        help="Path to state.json ledger (default: XDG state dir)",
    )
    parser.add_argument(
        "--config",
        help="Optional custom sources JSON/YAML file",
    )
    parser.add_argument(
        "--only",
        help="Optional single source id filter",
    )
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    try:
        sources = load_sources_config(Path(args.config) if args.config else None)
    except Exception as exc:  # noqa: BLE001
        print(f"error: failed to load config: {redact_secrets(exc)}", file=sys.stderr)
        return 2

    if args.only:
        sources = [source for source in sources if _source_id(source) == args.only]

    state_path = Path(args.state).expanduser() if args.state else default_state_path()
    try:
        results, _ = run_aggregator(
            sources,
            state_path,
            no_network=args.no_network,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"error: aggregator failed: {redact_secrets(exc)}", file=sys.stderr)
        return 2

    counts = _counts(results)
    filtered = [r for r in results if r.get("status") == "updated"] if args.only_changed else results
    generated_at = now_iso()
    if args.format == "json":
        sys.stdout.write(
            render_json(
                filtered,
                counts=counts,
                only_changed=args.only_changed,
                generated_at=generated_at,
            )
        )
    else:
        sys.stdout.write(
            render_markdown(
                filtered,
                counts=counts,
                only_changed=args.only_changed,
                generated_at=generated_at,
            )
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
