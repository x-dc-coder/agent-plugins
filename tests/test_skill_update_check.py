"""tests/test_skill_update_check.py — Mode 1 多源更新聚合器测试（R40-R46）。

覆盖：
  1. state.json 原子写入、schema_version: 1、损坏文件备份后重建。
  2. GitHub Atom（releases.atom / commits/<branch>.atom）解析与条件 ETag 304。
  3. CSS selector 规范化文本 SHA-256 去噪与条件 HTTP 哈希变更检测。
  4. 五类来源（github、mcp、external_skill、external_plugin、web）核心行为。
  5. CLI：--only-changed、--format markdown/json、--no-network（skipped）。
  6. 单源错误隔离与秘密脱敏（Token / Cookie / 认证头 / 环境变量值）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture
def update_check(load_script):
    module = load_script("skill-update-check.py", "skill_update_check")
    module._RUNTIME_SECRETS.clear()
    yield module
    module._RUNTIME_SECRETS.clear()


class FakeHttp:
    """记录调用参数并返回脚本化响应的 http_get 替身。"""

    def __init__(self, responder):
        self.calls = []
        self._responder = responder

    def __call__(self, url, *, etag=None, headers=None, timeout=8):
        self.calls.append({"url": url, "etag": etag, "headers": headers, "timeout": timeout})
        return self._responder(url, etag, headers, timeout)


def _record_from_result(result):
    return {
        "version": result.get("version"),
        "etag": result.get("etag"),
        "hash": result.get("hash"),
        "checked_at": result.get("checked_at"),
    }


RELEASES_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Releases</title>
  <entry>
    <title>v2.1.0</title>
    <id>tag:github.com,2008:Repository/1/v2.1.0</id>
    <updated>2026-12-14T08:00:00Z</updated>
    <link rel="alternate" href="https://github.com/acme/widget/releases/tag/v2.1.0"/>
  </entry>
</feed>
"""

COMMITS_ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Commits</title>
  <entry>
    <title>fix: keep atoms fresh</title>
    <id>https://github.com/acme/widget/commit/abc123def4567890</id>
    <updated>2026-12-14T09:30:00Z</updated>
    <link rel="alternate" href="https://github.com/acme/widget/commit/abc123def4567890"/>
  </entry>
</feed>
"""

RSS_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Notices</title>
    <item>
      <title>Announcement One</title>
      <link>https://example.edu/notices/1</link>
      <guid>https://example.edu/notices/1</guid>
      <pubDate>Mon, 15 Dec 2026 08:00:00 GMT</pubDate>
      <description>Details here</description>
    </item>
  </channel>
</rss>
"""

HTML_A = """<!doctype html>
<html><body>
  <nav class="top-nav">Home | About | Login</nav>
  <div class="banner">Advertisement: buy now</div>
  <div class="page-timestamp">2026-12-15 08:30:00</div>
  <section id="notices">
    <article class="notice">
      <h2>Notice A</h2>
      <p>Submit forms by Friday.</p>
      <span class="time">2026-12-15 08:30:00</span>
    </article>
    <article class="notice">
      <h2>Notice B</h2>
      <p>Lab closed on Monday.</p>
    </article>
  </section>
  <footer>Copyright 2026 Example University</footer>
  <script>window.analytics = {{ page: 1 }};</script>
</body></html>
"""

HTML_NOISE = """<!doctype html>
<html><body>
  <nav class="top-nav">Totally different navigation</nav>
  <div class="banner">Advertisement: something else entirely</div>
  <div class="page-timestamp">2026-12-16 11:45:12</div>
  <section id="notices">
    <article class="notice">
      <h2>Notice A</h2>
      <p>Submit forms by Friday.</p>
      <span class="time">2026-12-16 09:00:00</span>
    </article>
    <article class="notice">
      <h2>Notice B</h2>
      <p>Lab closed on Monday.</p>
    </article>
  </section>
  <footer>Different footer and ads</footer>
  <script>window.analytics = {{ page: 2 }};</script>
</body></html>
"""

HTML_CHANGED = HTML_NOISE.replace(
    "Submit forms by Friday.", "Submit forms by next Tuesday."
)


# ══ State ledger tests ═══════════════════════════════════════════════════════

class TestStateLedger:
    def test_atomic_write_schema_version_1(self, update_check, tmp_path, monkeypatch):
        state_file = tmp_path / "state.json"
        replace_calls = []
        real_replace = update_check.os.replace

        def tracked_replace(src, dst):
            replace_calls.append((Path(src), Path(dst)))
            return real_replace(src, dst)

        monkeypatch.setattr(update_check.os, "replace", tracked_replace)
        update_check.save_state(
            state_file,
            {
                "schema_version": 1,
                "sources": {
                    "github:acme/widget": {
                        "version": "1.0.0",
                        "etag": '"etag-1"',
                        "hash": None,
                        "checked_at": "2026-12-15T10:00:00+08:00",
                    }
                },
            },
        )

        payload = json.loads(state_file.read_text(encoding="utf-8"))
        assert payload["schema_version"] == 1
        assert payload["sources"]["github:acme/widget"] == {
            "version": "1.0.0",
            "etag": '"etag-1"',
            "hash": None,
            "checked_at": "2026-12-15T10:00:00+08:00",
        }
        assert replace_calls, "expected os.replace to be used for atomic swap"
        temp_src, final_dst = replace_calls[-1]
        assert final_dst == state_file
        assert temp_src.parent == tmp_path
        assert [p.name for p in tmp_path.iterdir()] == ["state.json"]

    @pytest.mark.parametrize(
        "bad_content",
        [
            "{not valid json",
            json.dumps({"schema_version": 99, "sources": {}}),
            json.dumps({"schema_version": 1, "sources": []}),
        ],
    )
    def test_corrupt_state_backed_up_and_rebuilt(self, update_check, tmp_path, bad_content):
        state_file = tmp_path / "state.json"
        state_file.write_text(bad_content, encoding="utf-8")

        loaded = update_check.load_state(state_file)
        assert loaded == {"schema_version": 1, "sources": {}}
        assert not state_file.exists()

        backups = list(tmp_path.glob("state.json.bak.*"))
        assert len(backups) == 1
        assert backups[0].read_text(encoding="utf-8") == bad_content

        update_check.save_state(state_file, loaded)
        rebuilt = update_check.load_state(state_file)
        assert rebuilt["schema_version"] == 1
        assert rebuilt["sources"] == {}


# ══ GitHub Atom tests ════════════════════════════════════════════════════════

class TestGithubAtom:
    def test_parse_atom_entry_fields(self, update_check):
        entries = update_check.parse_atom(RELEASES_ATOM)
        assert len(entries) == 1
        assert entries[0]["title"] == "v2.1.0"
        assert "v2.1.0" in entries[0]["id"]
        assert entries[0]["updated"] == "2026-12-14T08:00:00Z"
        assert entries[0]["link"].endswith("/releases/tag/v2.1.0")

    def test_releases_atom_primary_without_rest_api(self, update_check, monkeypatch):
        fake = FakeHttp(
            lambda url, etag, headers, timeout: update_check.HttpResult(
                200, RELEASES_ATOM, '"rel-etag"'
            )
        )
        monkeypatch.setattr(update_check, "http_get", fake)
        result = update_check.check_source(
            {
                "id": "github:acme/widget",
                "type": "github",
                "repo": "acme/widget",
                "branch": "main",
            },
            None,
            now="2026-12-15T10:00:00+08:00",
        )
        assert result["status"] == "updated"
        assert result["version"] == "2.1.0"
        assert result["etag"] == '"rel-etag"'
        assert result["hash"] is None
        assert fake.calls[0]["url"] == "https://github.com/acme/widget/releases.atom"
        assert all("api.github.com" not in call["url"] for call in fake.calls)

    def test_commits_atom_fallback(self, update_check, monkeypatch):
        def handler(url, etag, headers, timeout):
            if url.endswith("/releases.atom"):
                return update_check.HttpResult(404, "")
            if url.endswith("/commits/main.atom"):
                return update_check.HttpResult(200, COMMITS_ATOM, '"commit-etag"')
            raise AssertionError(f"unexpected url: {url}")

        fake = FakeHttp(handler)
        monkeypatch.setattr(update_check, "http_get", fake)
        result = update_check.check_source(
            {
                "id": "github:acme/widget",
                "type": "github",
                "repo": "acme/widget",
                "branch": "main",
            },
            None,
            now="2026-12-15T10:00:00+08:00",
        )
        assert result["status"] == "updated"
        assert result["version"] == "abc123def4567890"
        assert result["etag"] == '"commit-etag"'
        assert [call["url"] for call in fake.calls] == [
            "https://github.com/acme/widget/releases.atom",
            "https://github.com/acme/widget/commits/main.atom",
        ]

    def test_conditional_etag_304_keeps_state(self, update_check, monkeypatch):
        def handler(url, etag, headers, timeout):
            if etag == '"rel-etag"':
                return update_check.HttpResult(304, "", etag=etag)
            return update_check.HttpResult(200, RELEASES_ATOM, '"rel-etag"')

        fake = FakeHttp(handler)
        monkeypatch.setattr(update_check, "http_get", fake)
        previous = {
            "version": "2.1.0",
            "etag": '"rel-etag"',
            "hash": None,
            "checked_at": "2026-12-14T08:00:00+08:00",
        }
        result = update_check.check_source(
            {
                "id": "github:acme/widget",
                "type": "github",
                "repo": "acme/widget",
                "branch": "main",
            },
            previous,
            now="2026-12-15T10:00:00+08:00",
        )
        assert fake.calls[0]["etag"] == '"rel-etag"'
        assert result["status"] == "unchanged"
        assert result["version"] == "2.1.0"
        assert result["checked_at"] == "2026-12-14T08:00:00+08:00"


# ══ Web selector / feed tests ════════════════════════════════════════════════

class TestWebAntiNoise:
    def test_selector_normalized_text_ignores_noise_and_timestamps(self, update_check):
        text_a = update_check.extract_selector_text(HTML_A, "#notices .notice")
        text_b = update_check.extract_selector_text(HTML_NOISE, "#notices .notice")
        text_c = update_check.extract_selector_text(HTML_CHANGED, "#notices .notice")

        assert text_a == text_b
        assert text_a != text_c
        assert "2026-12-15" not in text_a
        assert "Advertisement" not in text_a
        assert "Copyright" not in text_a
        assert "Notice A" in text_a and "Lab closed on Monday." in text_a
        hash_a = update_check.sha256_text(text_a)
        hash_b = update_check.sha256_text(text_b)
        assert hash_a == hash_b
        assert hash_a.startswith("sha256:")
        assert len(hash_a) == len("sha256:") + 64
        assert hash_a != update_check.sha256_text(text_c)

    def test_conditional_hash_diff_over_runs(self, update_check, monkeypatch):
        bodies = iter([HTML_A, HTML_NOISE, HTML_CHANGED])
        fake = FakeHttp(
            lambda url, etag, headers, timeout: update_check.HttpResult(
                200, next(bodies), None
            )
        )
        monkeypatch.setattr(update_check, "http_get", fake)
        source = {
            "id": "web:notices",
            "type": "web",
            "url": "https://example.edu/notices",
            "selector": "#notices .notice",
        }
        first = update_check.check_source(source, None, now="2026-12-15T10:00:00+08:00")
        assert first["status"] == "updated"
        assert first["version"] is None
        assert first["hash"].startswith("sha256:")

        second = update_check.check_source(
            source,
            _record_from_result(first),
            now="2026-12-15T10:05:00+08:00",
        )
        assert second["status"] == "unchanged"
        assert second["hash"] == first["hash"]
        assert second["checked_at"] == "2026-12-15T10:00:00+08:00"

        third = update_check.check_source(
            source,
            _record_from_result(second),
            now="2026-12-15T10:10:00+08:00",
        )
        assert third["status"] == "updated"
        assert third["hash"] != first["hash"]

    def test_web_selector_required_to_avoid_full_page_hash(self, update_check, monkeypatch):
        fake = FakeHttp(
            lambda url, etag, headers, timeout: update_check.HttpResult(200, HTML_A)
        )
        monkeypatch.setattr(update_check, "http_get", fake)
        result = update_check.check_source(
            {"id": "web:bad", "type": "web", "url": "https://example.edu/notices"},
            None,
        )
        assert result["status"] == "error"
        assert "selector" in result["message"].lower()
        assert fake.calls == []

    def test_web_rss_primary_and_selector_fallback(self, update_check, monkeypatch):
        source = {
            "id": "web:notices",
            "type": "web",
            "feed_url": "https://example.edu/feed.xml",
            "url": "https://example.edu/notices",
            "selector": "#notices .notice",
        }

        fake_feed = FakeHttp(
            lambda url, etag, headers, timeout: update_check.HttpResult(200, RSS_FEED)
        )
        monkeypatch.setattr(update_check, "http_get", fake_feed)
        feed_result = update_check.check_source(
            source, None, now="2026-12-15T10:00:00+08:00"
        )
        assert feed_result["status"] == "updated"
        assert feed_result["version"] is None
        assert feed_result["hash"].startswith("sha256:")
        assert fake_feed.calls[0]["url"] == "https://example.edu/feed.xml"

        def fallback_handler(url, etag, headers, timeout):
            if url.endswith("feed.xml"):
                return update_check.HttpResult(503, "")
            if url.endswith("/notices"):
                return update_check.HttpResult(200, HTML_A)
            raise AssertionError(url)

        fake_fallback = FakeHttp(fallback_handler)
        monkeypatch.setattr(update_check, "http_get", fake_fallback)
        fallback_result = update_check.check_source(
            source, None, now="2026-12-15T10:00:00+08:00"
        )
        assert fallback_result["status"] == "updated"
        assert [call["url"] for call in fake_fallback.calls] == [
            "https://example.edu/feed.xml",
            "https://example.edu/notices",
        ]


# ══ Other source types ═══════════════════════════════════════════════════════

class TestOtherSourceTypes:
    def test_mcp_npm_pypi_and_http_health(self, update_check, monkeypatch):
        def handler(url, etag, headers, timeout):
            if url == "https://registry.npmjs.org/demo-pkg/latest":
                return update_check.HttpResult(
                    200, json.dumps({"version": "2.0.0"}), '"npm-etag"'
                )
            if url == "https://pypi.org/pypi/demo-lib/json":
                return update_check.HttpResult(
                    200, json.dumps({"info": {"version": "1.5.0"}})
                )
            if url == "https://mcp.example.com/health":
                return update_check.HttpResult(
                    200, json.dumps({"status": "ok", "version": "0.9.1"})
                )
            raise AssertionError(f"unexpected url: {url}")

        fake = FakeHttp(handler)
        monkeypatch.setattr(update_check, "http_get", fake)
        now = "2026-12-15T10:00:00+08:00"

        npm_result = update_check.check_source(
            {"id": "mcp:demo-npm", "type": "mcp", "registry": "npm", "package": "demo-pkg"},
            None,
            now=now,
        )
        assert npm_result["status"] == "updated"
        assert npm_result["version"] == "2.0.0"
        assert npm_result["etag"] == '"npm-etag"'

        pypi_result = update_check.check_source(
            {"id": "mcp:demo-pypi", "type": "mcp", "registry": "pypi", "package": "demo-lib"},
            None,
            now=now,
        )
        assert pypi_result["status"] == "updated"
        assert pypi_result["version"] == "1.5.0"

        http_result = update_check.check_source(
            {
                "id": "mcp:demo-http",
                "type": "mcp",
                "registry": "http",
                "url": "https://mcp.example.com/health",
            },
            None,
            now=now,
        )
        assert http_result["status"] == "updated"
        assert http_result["version"] == "0.9.1"
        assert http_result["hash"].startswith("sha256:")

    def test_external_plugin_conditional_etag_and_version(self, update_check, monkeypatch):
        manifest = {
            "name": "demo-market",
            "version": "3.1.0",
            "plugins": [{"name": "diagram-drawing", "version": "3.1.0"}],
        }

        def handler(url, etag, headers, timeout):
            if etag == '"m-etag"':
                return update_check.HttpResult(304, "", etag=etag)
            return update_check.HttpResult(
                200, json.dumps(manifest), '"m-etag"'
            )

        fake = FakeHttp(handler)
        monkeypatch.setattr(update_check, "http_get", fake)
        source = {
            "id": "plugin:demo-market",
            "type": "external_plugin",
            "url": "https://example.com/marketplace.json",
        }
        first = update_check.check_source(source, None, now="2026-12-15T10:00:00+08:00")
        assert first["status"] == "updated"
        assert first["version"] == "3.1.0"
        assert first["etag"] == '"m-etag"'
        assert first["hash"].startswith("sha256:")

        second = update_check.check_source(
            source,
            _record_from_result(first),
            now="2026-12-15T10:05:00+08:00",
        )
        assert fake.calls[-1]["etag"] == '"m-etag"'
        assert second["status"] == "unchanged"
        assert second["checked_at"] == "2026-12-15T10:00:00+08:00"

    def test_external_skill_npx_command_and_locked_atom(self, update_check, monkeypatch):
        class Completed:
            returncode = 0
            stdout = "skills-check 3.4.5\nall good\n"
            stderr = ""

        calls = []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs))
            return Completed()

        monkeypatch.setattr(update_check.subprocess, "run", fake_run)
        result = update_check.check_source(
            {"id": "skill:demo", "type": "external_skill", "method": "npx"},
            None,
            now="2026-12-15T10:00:00+08:00",
        )
        assert result["status"] == "updated"
        assert result["version"] == "3.4.5"
        assert result["hash"].startswith("sha256:")
        assert calls[0][0][:3] == ["npx", "skills", "check"]

        fake = FakeHttp(
            lambda url, etag, headers, timeout: update_check.HttpResult(
                200, RELEASES_ATOM, '"rel-etag"'
            )
        )
        monkeypatch.setattr(update_check, "http_get", fake)
        atom_result = update_check.check_source(
            {
                "id": "skill:locked",
                "type": "external_skill",
                "method": "github",
                "repo": "acme/widget",
                "branch": "main",
            },
            None,
            now="2026-12-15T10:00:00+08:00",
        )
        assert atom_result["status"] == "updated"
        assert atom_result["version"] == "2.1.0"


# ══ CLI contract tests ═══════════════════════════════════════════════════════

class TestCliContract:
    def _write_config(self, tmp_path: Path, sources: list[dict]) -> Path:
        config = tmp_path / "sources.json"
        config.write_text(json.dumps({"sources": sources}), encoding="utf-8")
        return config

    def test_formats_only_changed_and_preserved_timestamps(
        self, update_check, monkeypatch, tmp_path, capsys
    ):
        clock = {"now": "2026-12-15T10:00:00+08:00"}
        monkeypatch.setattr(update_check, "now_iso", lambda: clock["now"])
        npm_state = {"version": "1.2.3"}
        version_requests = []

        def handler(url, etag, headers, timeout):
            if url.endswith("/releases.atom"):
                return update_check.HttpResult(200, RELEASES_ATOM, '"rel-1"')
            if url == "https://registry.npmjs.org/demo-pkg/latest":
                version_requests.append(url)
                return update_check.HttpResult(
                    200, json.dumps({"version": npm_state["version"]})
                )
            raise AssertionError(f"unexpected url: {url}")

        monkeypatch.setattr(update_check, "http_get", FakeHttp(handler))
        config = self._write_config(
            tmp_path,
            [
                {
                    "id": "github:acme/widget",
                    "type": "github",
                    "repo": "acme/widget",
                    "branch": "main",
                },
                {
                    "id": "mcp:demo",
                    "type": "mcp",
                    "registry": "npm",
                    "package": "demo-pkg",
                },
            ],
        )
        state_path = tmp_path / "state.json"

        rc = update_check.main(
            ["--config", str(config), "--state", str(state_path), "--format", "json"]
        )
        assert rc == 0
        first = json.loads(capsys.readouterr().out)
        assert first["counts"] == {
            "updated": 2,
            "unchanged": 0,
            "error": 0,
            "skipped": 0,
        }
        assert {item["id"] for item in first["results"]} == {
            "github:acme/widget",
            "mcp:demo",
        }
        state_after_first = json.loads(state_path.read_text(encoding="utf-8"))
        assert state_after_first["schema_version"] == 1
        assert state_after_first["sources"]["github:acme/widget"]["checked_at"] == (
            "2026-12-15T10:00:00+08:00"
        )
        assert set(state_after_first["sources"]["github:acme/widget"]) == {
            "version",
            "etag",
            "hash",
            "checked_at",
        }

        # Second run: no changes; markdown reports unchanged and state timestamps stay put.
        clock["now"] = "2026-12-15T11:00:00+08:00"
        rc = update_check.main(
            ["--config", str(config), "--state", str(state_path), "--format", "markdown"]
        )
        assert rc == 0
        markdown = capsys.readouterr().out
        assert "## unchanged (2)" in markdown
        assert "updated=0 unchanged=2 error=0 skipped=0" in markdown
        state_after_second = json.loads(state_path.read_text(encoding="utf-8"))
        assert state_after_second["sources"]["github:acme/widget"]["checked_at"] == (
            "2026-12-15T10:00:00+08:00"
        )
        assert state_after_second["sources"]["mcp:demo"]["checked_at"] == (
            "2026-12-15T10:00:00+08:00"
        )

        # Third run: only npm changes -> --only-changed JSON emits just that source.
        npm_state["version"] = "1.3.0"
        clock["now"] = "2026-12-15T12:00:00+08:00"
        rc = update_check.main(
            [
                "--config",
                str(config),
                "--state",
                str(state_path),
                "--only-changed",
                "--format",
                "json",
            ]
        )
        assert rc == 0
        third = json.loads(capsys.readouterr().out)
        assert third["only_changed"] is True
        assert len(third["results"]) == 1
        assert third["results"][0]["id"] == "mcp:demo"
        assert third["results"][0]["status"] == "updated"
        assert third["results"][0]["version"] == "1.3.0"
        assert third["counts"] == {
            "updated": 1,
            "unchanged": 1,
            "error": 0,
            "skipped": 0,
        }
        final_state = json.loads(state_path.read_text(encoding="utf-8"))
        assert final_state["sources"]["github:acme/widget"]["checked_at"] == (
            "2026-12-15T10:00:00+08:00"
        )
        assert final_state["sources"]["mcp:demo"]["checked_at"] == (
            "2026-12-15T12:00:00+08:00"
        )

    def test_no_network_makes_zero_calls_and_marks_skipped(
        self, update_check, monkeypatch, tmp_path, capsys
    ):
        def fail_network(*args, **kwargs):
            raise AssertionError("network call attempted in --no-network mode")

        monkeypatch.setattr(update_check, "http_get", fail_network)
        monkeypatch.setattr(update_check.subprocess, "run", fail_network)
        config = self._write_config(
            tmp_path,
            [
                {
                    "id": "github:acme/widget",
                    "type": "github",
                    "repo": "acme/widget",
                    "branch": "main",
                },
                {
                    "id": "web:notices",
                    "type": "web",
                    "url": "https://example.edu/notices",
                    "selector": "#notices .notice",
                },
            ],
        )
        state_path = tmp_path / "state.json"
        update_check.save_state(
            state_path,
            {
                "schema_version": 1,
                "sources": {
                    "github:acme/widget": {
                        "version": "2.1.0",
                        "etag": '"rel-1"',
                        "hash": None,
                        "checked_at": "2026-12-14T08:00:00+08:00",
                    }
                },
            },
        )

        rc = update_check.main(
            [
                "--config",
                str(config),
                "--state",
                str(state_path),
                "--no-network",
                "--format",
                "json",
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["counts"]["skipped"] == 2
        assert {item["status"] for item in payload["results"]} == {"skipped"}
        state = json.loads(state_path.read_text(encoding="utf-8"))
        assert state["sources"]["github:acme/widget"]["checked_at"] == (
            "2026-12-14T08:00:00+08:00"
        )
        assert state["sources"]["github:acme/widget"]["version"] == "2.1.0"

    def test_single_source_error_isolation_and_secret_redaction(
        self, update_check, monkeypatch, tmp_path, capsys
    ):
        monkeypatch.setenv("DEMO_TOKEN", "env-secret-value-999")

        def handler(url, etag, headers, timeout):
            if "acme/missing/releases.atom" in url:
                raise RuntimeError(
                    f"boom Authorization: Bearer env-secret-value-999 url={url}"
                )
            if url == "https://registry.npmjs.org/demo-pkg/latest":
                return update_check.HttpResult(200, json.dumps({"version": "4.5.6"}))
            if "plugin.json" in url:
                raise RuntimeError(f"failed {url} Bearer header-secret-xyz")
            raise AssertionError(f"unexpected url: {url}")

        monkeypatch.setattr(update_check, "http_get", FakeHttp(handler))
        config = self._write_config(
            tmp_path,
            [
                {
                    "id": "github:failing",
                    "type": "github",
                    "repo": "acme/missing",
                    "branch": "main",
                },
                {
                    "id": "mcp:ok",
                    "type": "mcp",
                    "registry": "npm",
                    "package": "demo-pkg",
                },
                {
                    "id": "plugin:secret",
                    "type": "external_plugin",
                    "url": "https://example.com/plugin.json?token=urlsecret123",
                    "headers": {"Authorization": "Bearer header-secret-xyz"},
                },
            ],
        )
        state_path = tmp_path / "state.json"
        rc = update_check.main(
            ["--config", str(config), "--state", str(state_path), "--format", "json"]
        )
        assert rc == 0
        raw_out = capsys.readouterr().out
        payload = json.loads(raw_out)
        assert payload["counts"] == {
            "updated": 1,
            "unchanged": 0,
            "error": 2,
            "skipped": 0,
        }
        status_by_id = {item["id"]: item["status"] for item in payload["results"]}
        assert status_by_id == {
            "github:failing": "error",
            "mcp:ok": "updated",
            "plugin:secret": "error",
        }
        for secret in ("env-secret-value-999", "header-secret-xyz", "urlsecret123"):
            assert secret not in raw_out
            assert secret not in state_path.read_text(encoding="utf-8")
        assert "[REDACTED]" in raw_out

    def test_redact_secrets_and_sanitize_url_units(self, update_check, monkeypatch):
        monkeypatch.setenv("PRIVATE_TOKEN", "unit-env-secret-42")
        text = (
            "Authorization: Bearer ghp_SUPERSECRET123 "
            "Cookie: s=abc123 "
            "https://user:pass@example.com/x?token=abc999&keep=yes "
            "env=unit-env-secret-42"
        )
        redacted = update_check.redact_secrets(text)
        for forbidden in (
            "ghp_SUPERSECRET123",
            "abc123",
            "user:pass",
            "abc999",
            "unit-env-secret-42",
        ):
            assert forbidden not in redacted
        assert "Authorization: [REDACTED]" in redacted
        assert "[REDACTED]" in redacted

        safe_url = update_check.sanitize_url(
            "https://user:pass@example.com/path?token=abc999&keep=yes"
        )
        assert "pass" not in safe_url
        assert "abc999" not in safe_url
        assert "keep=yes" in safe_url
