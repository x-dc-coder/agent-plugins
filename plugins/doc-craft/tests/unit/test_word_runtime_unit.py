from __future__ import annotations

import os
import subprocess
import types

import pytest

from formatter.errors import FormatterError
from formatter.runtime import process, word
from formatter.runtime.lease import LeaseRegistry, WordLease
from formatter.runtime.word import IsolatedWordRuntime, save_as_staging

pytestmark = pytest.mark.phases


class FakeApp:
    def __init__(self) -> None:
        self._caption = ""
        self.Visible = True
        self.DisplayAlerts = 1
        self.AutomationSecurity = 3
        self.NormalTemplate = types.SimpleNamespace(Saved=False)
        self.quit_calls = 0
        self.quit_arguments: list[dict] = []
        self.hwnd_reads = 0

    @property
    def Caption(self) -> str:
        return self._caption

    @Caption.setter
    def Caption(self, value: str) -> None:
        self._caption = value

    @property
    def Hwnd(self):
        self.hwnd_reads += 1
        raise AssertionError("不得读取 app.Hwnd")

    def Quit(self, **kwargs):
        self.quit_calls += 1
        self.quit_arguments.append(kwargs)


class DocStub:
    def __init__(self, readonly: bool) -> None:
        self.ReadOnly = readonly
        self.save_calls = 0
        self.saveas2_calls: list[tuple[str, int]] = []

    def Save(self) -> None:
        self.save_calls += 1

    def SaveAs2(self, path: str, FileFormat: int = 0) -> None:
        self.saveas2_calls.append((path, FileFormat))


@pytest.fixture
def fake_com(monkeypatch):
    app = FakeApp()
    calls = {"co_init": 0, "co_uninit": 0, "dispatch": 0}

    def co_init() -> None:
        calls["co_init"] += 1

    def co_uninit() -> None:
        calls["co_uninit"] += 1

    def dispatch(prog_id: str):
        if prog_id != "Word.Application":
            raise AssertionError(f"unexpected prog_id: {prog_id}")
        calls["dispatch"] += 1
        return app

    monkeypatch.setattr(word, "_co_initialize", co_init)
    monkeypatch.setattr(word, "_co_uninitialize", co_uninit)
    monkeypatch.setattr(word, "_dispatch_ex", dispatch)
    return app, calls


@pytest.fixture
def kill_guard(monkeypatch):
    recorded: list[str] = []
    real_run = subprocess.run

    def guarded_run(command, *args, **kwargs):
        text = (
            command
            if isinstance(command, str)
            else " ".join(str(part) for part in command)
        )
        lowered = text.lower()
        if "taskkill" in lowered or "winword" in lowered:
            recorded.append(text)
            raise AssertionError(f"严禁按进程名强杀 Word: {text}")
        return real_run(command, *args, **kwargs)

    real_system = os.system

    def guarded_system(command):
        lowered = str(command).lower()
        if "taskkill" in lowered or "winword" in lowered:
            recorded.append(str(command))
            raise AssertionError(f"严禁按进程名强杀 Word: {command}")
        return real_system(command)

    monkeypatch.setattr(subprocess, "run", guarded_run)
    monkeypatch.setattr(os, "system", guarded_system)
    return recorded


def install_process_mocks(monkeypatch, **overrides):
    state = {
        "identity": (1234, 4321),
        "created": 111111,
        "modals": [],
        "window_ok": True,
        "window_pid": 4321,
        "window_class": "OpusApp",
        "nonce": "",
    }
    state.update(overrides)

    def find_word_window(nonce: str) -> tuple[int, int]:
        state["nonce"] = nonce
        identity = state["identity"]
        if identity is None:
            return 0, 0
        return identity

    monkeypatch.setattr(process, "find_word_window", find_word_window)
    monkeypatch.setattr(
        process, "get_process_creation_time", lambda pid: state["created"]
    )
    monkeypatch.setattr(
        process, "detect_modal_windows", lambda pid: list(state["modals"])
    )
    monkeypatch.setattr(process, "window_exists", lambda hwnd: state["window_ok"])
    monkeypatch.setattr(process, "get_window_pid", lambda hwnd: state["window_pid"])
    monkeypatch.setattr(process, "get_window_class", lambda hwnd: state["window_class"])
    monkeypatch.setattr(process, "get_window_text", lambda hwnd: state["nonce"])
    return state


def test_save_as_staging_readonly_only_calls_saveas2(tmp_path):
    staging = tmp_path / "staging" / "v001.docx"
    for readonly in (True, False):
        doc = DocStub(readonly)
        result = save_as_staging(doc, staging)
        assert result == str(staging)
        assert doc.saveas2_calls == [(str(staging), 16)]
        assert doc.save_calls == 0


def test_dispatch_failure_reports_error_without_cleanup(tmp_path, fake_com, kill_guard, monkeypatch):
    app, calls = fake_com

    def failing_dispatch(prog_id: str):
        raise OSError("dispatch boom")

    monkeypatch.setattr(word, "_dispatch_ex", failing_dispatch)
    runtime = IsolatedWordRuntime(
        registry=LeaseRegistry(tmp_path / "word-leases.jsonl"),
        identity_retries=1,
        identity_interval=0,
    )
    with pytest.raises(FormatterError) as exc_info:
        runtime.start()
    assert exc_info.value.code == "WORD_CREATE_FAILED"
    assert app.quit_calls == 0
    assert app.hwnd_reads == 0
    assert runtime.taskkill_calls == 0
    assert kill_guard == []
    assert calls["co_uninit"] == 1


def test_identity_unresolved_reports_error_and_zero_cleanup(
    tmp_path, fake_com, kill_guard, monkeypatch
):
    app, calls = fake_com
    install_process_mocks(monkeypatch, identity=None)
    registry_path = tmp_path / "runtime" / "word-leases.jsonl"
    runtime = IsolatedWordRuntime(
        registry=LeaseRegistry(registry_path),
        identity_retries=1,
        identity_interval=0,
    )
    with pytest.raises(FormatterError) as exc_info:
        runtime.start()
    assert exc_info.value.code == "WORD_IDENTITY_UNRESOLVED"
    assert app.quit_calls == 0
    assert app.hwnd_reads == 0
    assert runtime.taskkill_calls == 0
    assert kill_guard == []
    assert calls["co_uninit"] == 1
    assert runtime.owned is False
    leases = LeaseRegistry(registry_path).entries()
    assert len(leases) == 1
    assert leases[0].owned is False


def test_not_owned_close_is_noop_without_quit(tmp_path, fake_com, kill_guard, monkeypatch):
    app, calls = fake_com
    install_process_mocks(monkeypatch)
    runtime = IsolatedWordRuntime(
        registry=LeaseRegistry(tmp_path / "word-leases.jsonl"),
        identity_retries=1,
        identity_interval=0,
    )
    runtime.start()
    runtime._owned = False
    runtime.close()
    assert app.quit_calls == 0
    assert app.hwnd_reads == 0
    assert app.NormalTemplate.Saved is False
    assert runtime.taskkill_calls == 0
    assert kill_guard == []
    assert calls["co_uninit"] == 1


def test_pid_reuse_lease_mismatch_zero_cleanup(tmp_path, fake_com, kill_guard, monkeypatch):
    app, calls = fake_com
    state = install_process_mocks(monkeypatch)
    runtime = IsolatedWordRuntime(
        registry=LeaseRegistry(tmp_path / "word-leases.jsonl"),
        identity_retries=1,
        identity_interval=0,
    )
    lease = runtime.start()
    assert runtime.owned is True
    assert lease.pid == 4321
    assert app.hwnd_reads == 0

    # 模拟 PID 被复用：同一 PID 的进程创建时间发生变化。
    state["created"] = 222222
    with pytest.raises(FormatterError) as exc_info:
        runtime.close()
    assert exc_info.value.code == "WORD_LEASE_MISMATCH"
    assert "process_created_at" in exc_info.value.details["mismatches"]
    assert app.quit_calls == 0
    assert app.NormalTemplate.Saved is False
    assert runtime.taskkill_calls == 0
    assert kill_guard == []

    state["created"] = 111111
    runtime.close()
    assert app.quit_calls == 1
    assert app.NormalTemplate.Saved is True
    assert calls["co_uninit"] == 1
    assert kill_guard == []


def test_modal_blocked_zero_cleanup(tmp_path, fake_com, kill_guard, monkeypatch):
    app, calls = fake_com
    state = install_process_mocks(monkeypatch)
    runtime = IsolatedWordRuntime(
        registry=LeaseRegistry(tmp_path / "word-leases.jsonl"),
        identity_retries=1,
        identity_interval=0,
    )
    runtime.start()

    state["modals"] = [777]
    with pytest.raises(FormatterError) as exc_info:
        runtime.close()
    assert exc_info.value.code == "WORD_MODAL_BLOCKED"
    assert app.quit_calls == 0
    assert app.NormalTemplate.Saved is False
    assert kill_guard == []

    state["modals"] = []
    runtime.close()
    assert app.quit_calls == 1
    assert app.NormalTemplate.Saved is True
    assert calls["co_uninit"] == 1
    assert kill_guard == []


def test_owned_close_graceful_and_lease_recorded(tmp_path, fake_com, kill_guard, monkeypatch):
    app, calls = fake_com
    install_process_mocks(monkeypatch)
    registry_path = tmp_path / "word-leases.jsonl"
    registry = LeaseRegistry(registry_path)
    runtime = IsolatedWordRuntime(
        registry=registry,
        identity_retries=1,
        identity_interval=0,
    )
    lease = runtime.start()
    assert isinstance(lease, WordLease)
    assert registry.latest_for_runtime(lease.runtime_id) == lease
    runtime.close()
    assert app.quit_calls == 1
    assert app.quit_arguments == [{"SaveChanges": 0}]
    assert app.NormalTemplate.Saved is True
    assert app.hwnd_reads == 0
    assert runtime.taskkill_calls == 0
    assert kill_guard == []
    assert calls["co_uninit"] == 1
