from __future__ import annotations

import os

import pytest


@pytest.fixture(autouse=True)
def isolated_formatter_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("WP_FORMATTER_GLOBAL_DIR", str(tmp_path / "global"))
    monkeypatch.setenv("WP_FORMATTER_PROJECT_DIR", str(tmp_path / "project"))
    monkeypatch.setenv("WP_OUT_ROOT", str(tmp_path / "out"))
    monkeypatch.setenv("WP_AUDIT_INDEX_PATH", str(tmp_path / "audit-index.jsonl"))
