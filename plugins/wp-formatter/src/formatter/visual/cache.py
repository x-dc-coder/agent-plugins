"""绑定五项内容身份的 PDF 缓存与跨进程锁。"""
from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from formatter.io.fs import atomic_write_json, read_json


def cache_key(*, docx_sha256: str, spec_sha256: str, word_version: str,
              word_build: str, formatter_fingerprint: str) -> str:
    payload = "\0".join(("wp.fmt-visual-cache/1", docx_sha256, spec_sha256,
                         word_version, word_build, formatter_fingerprint))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class PdfCache:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def base_dir(self, base_key: str) -> Path:
        target = self.root / base_key[:2] / base_key
        target.mkdir(parents=True, exist_ok=True)
        return target

    def read_metadata(self, base_key: str) -> dict[str, Any] | None:
        path = self.base_dir(base_key) / "cache.json"
        if not path.is_file():
            return None
        try:
            value = read_json(path)
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def lookup(self, key: str) -> dict[str, Any] | None:
        path = self.root / key[:2] / key / "cache.json"
        if not path.is_file():
            return None
        try:
            value = read_json(path)
        except (OSError, ValueError):
            return None
        if value.get("cache_key") != key or not Path(value.get("pdf_path", "")).is_file():
            return None
        return value

    def store(self, key: str, base_key: str, value: dict[str, Any]) -> dict[str, Any]:
        target = self.base_dir(base_key)
        atomic_write_json(target / "cache.json", {**value, "cache_key": key})
        atomic_write_json(self.root / key[:2] / key / "cache.json", {**value, "cache_key": key})
        return value

    @contextmanager
    def lock(self, base_key: str) -> Iterator[None]:
        target = self.base_dir(base_key) / "export.lock"
        started = time.perf_counter()
        handle = None
        try:
            while handle is None:
                try:
                    handle = os.open(target, os.O_CREAT | os.O_EXCL | os.O_RDWR)
                except FileExistsError:
                    if time.perf_counter() - started > 30:
                        raise TimeoutError("PDF 导出锁等待超时")
                    time.sleep(0.02)
            os.write(handle, str(os.getpid()).encode("ascii"))
            os.close(handle)
            handle = None
            yield
        finally:
            if handle is not None:
                os.close(handle)
            target.unlink(missing_ok=True)
