"""IsolatedWordRuntime：专用 STA worker 线程 + 五层防线。

COM 对象全程归属 worker 线程，绝不跨线程传递；任何失配场景都只报错而不清理，
严禁按进程名强杀 Word（绝不调用 taskkill）。
"""
from __future__ import annotations

import queue
import threading
import time
import uuid
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable

from formatter.errors import FormatterError
from formatter.runtime import process as word_process
from formatter.runtime.lease import LeaseRegistry, WordLease

_STOP = object()


def _co_initialize() -> None:
    import pythoncom

    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)


def _co_uninitialize() -> None:
    import pythoncom

    pythoncom.CoUninitialize()


def _dispatch_ex(prog_id: str) -> Any:
    import win32com.client

    return win32com.client.DispatchEx(prog_id)


def save_as_staging(doc: Any, staging_path: str | Path) -> str:
    """统一只读保存封装：检查 ReadOnly，始终 SaveAs2 到 staging，绝不调用 Save()。"""
    if doc is None:
        raise FormatterError("INVALID_INPUT", "文档句柄为空")
    # 明确检查只读标记；只读文档同样通过 SaveAs2 写 staging，避免 Save() 触发异常或污染原件。
    _read_only = bool(getattr(doc, "ReadOnly", False))
    target = str(Path(staging_path))
    doc.SaveAs2(target, FileFormat=16)  # wdFormatDocumentDefault
    return target


class IsolatedWordRuntime:
    """独立 Word 实例运行时。

    五层防线：
    L1 DispatchEx + 隐藏/告警/宏安全基线；
    L2 Caption nonce + Win32 反查唯一 OpusApp 窗口与 PID（绝不读取窗口句柄）；
    L3 仅创建且反查成功才 owned=True，not_owned 零 Quit/零 taskkill；
    L4 退出前五项租约复核，失配报 WORD_LEASE_MISMATCH 且零清理；
    L5 退出前 NormalTemplate.Saved=True，发现未知模态框报 WORD_MODAL_BLOCKED。
    """

    def __init__(
        self,
        *,
        runtime_id: str | None = None,
        nonce: str | None = None,
        registry: LeaseRegistry | None = None,
        lease_path: str | Path | None = None,
        identity_retries: int = 20,
        identity_interval: float = 0.1,
        worker_start_timeout: float = 30.0,
    ) -> None:
        self.runtime_id = runtime_id or f"rt-{uuid.uuid4().hex}"
        self.nonce = nonce or f"wpf-word-runtime-{uuid.uuid4().hex[:16]}"
        self.registry = registry or LeaseRegistry(lease_path)
        self.identity_retries = max(1, int(identity_retries))
        self.identity_interval = max(0.0, float(identity_interval))
        self.worker_start_timeout = float(worker_start_timeout)

        self._app: Any = None
        self._lease: WordLease | None = None
        self._pid = 0
        self._hwnd = 0
        self._owned = False
        self._started = False
        self._closed = False
        self.quit_calls = 0
        self.taskkill_calls = 0
        self.diagnostics: list[str] = []

        self._queue: queue.Queue[Any] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._init_error: BaseException | None = None

    @property
    def owned(self) -> bool:
        return self._owned

    @property
    def pid(self) -> int:
        return self._pid

    @property
    def hwnd(self) -> int:
        return self._hwnd

    @property
    def lease(self) -> WordLease | None:
        return self._lease

    def __enter__(self) -> "IsolatedWordRuntime":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.close()
        return False

    # ------------------------------------------------------------------ worker
    def _worker_main(self) -> None:
        try:
            _co_initialize()
        except BaseException as exc:  # pragma: no cover - 环境异常分支
            self._init_error = exc
            self._ready.set()
            return
        self._ready.set()
        try:
            while True:
                item = self._queue.get()
                if item is _STOP:
                    return
                fn, args, kwargs, future = item
                if future.cancelled():
                    continue
                try:
                    result = fn(*args, **kwargs)
                except BaseException as exc:
                    future.set_exception(exc)
                else:
                    future.set_result(result)
        finally:
            try:
                _co_uninitialize()
            except BaseException:
                pass

    def _ensure_worker(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._init_error = None
        self._thread = threading.Thread(
            target=self._worker_main,
            name=f"word-sta-{self.runtime_id}",
            daemon=True,
        )
        self._thread.start()
        if not self._ready.wait(self.worker_start_timeout):
            raise FormatterError(
                "WORD_CREATE_FAILED",
                "Word STA worker 初始化超时",
                details={"runtime_id": self.runtime_id},
            )
        if self._init_error is not None:
            raise FormatterError(
                "WORD_CREATE_FAILED",
                "COM STA 初始化失败",
                details={
                    "runtime_id": self.runtime_id,
                    "cause": f"{type(self._init_error).__name__}: {self._init_error}",
                },
            )

    def _stop_worker(self) -> None:
        thread = self._thread
        if thread is None:
            return
        if thread.is_alive():
            self._queue.put(_STOP)
            thread.join(timeout=10.0)
        self._thread = None

    def submit(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """将闭包任务提交到专用 STA worker 线程并同步取回结果。"""
        thread = self._thread
        if thread is None or not thread.is_alive():
            raise FormatterError(
                "WORD_CREATE_FAILED",
                "Word STA worker 未运行",
                details={"runtime_id": self.runtime_id},
            )
        future: Future[Any] = Future()
        self._queue.put((fn, args, kwargs, future))
        return future.result()

    # ------------------------------------------------------------------ start
    def start(self) -> WordLease:
        if self._started and self._lease is not None:
            return self._lease
        self._ensure_worker()
        try:
            lease = self.submit(self._create_app_in_worker)
        except BaseException:
            # 创建失败路径：零 Quit / 零 taskkill，仅停止 worker 线程。
            self._stop_worker()
            raise
        self._lease = lease
        self._started = True
        return lease

    def _create_app_in_worker(self) -> WordLease:
        # L1：独立 Word 实例与安全基线。
        try:
            app = _dispatch_ex("Word.Application")
        except Exception as exc:
            raise FormatterError(
                "WORD_CREATE_FAILED",
                "创建独立 Word 实例失败",
                details={
                    "runtime_id": self.runtime_id,
                    "cause": f"{type(exc).__name__}: {exc}",
                },
            ) from exc
        try:
            app.Visible = False
            app.DisplayAlerts = 0
            app.AutomationSecurity = 3  # msoAutomationSecurityForceDisable
        except Exception as exc:
            self._app = None
            raise FormatterError(
                "WORD_CREATE_FAILED",
                "初始化 Word 实例属性失败",
                details={
                    "runtime_id": self.runtime_id,
                    "cause": f"{type(exc).__name__}: {exc}",
                },
            ) from exc
        self._app = app

        # L2：Caption nonce + Win32 反查唯一窗口与 PID；绝不读取窗口句柄。
        hwnd = 0
        pid = 0
        last_error = ""
        for attempt in range(self.identity_retries):
            try:
                app.Caption = self.nonce
            except Exception as exc:
                last_error = f"caption set failed: {type(exc).__name__}: {exc}"
            try:
                hwnd, pid = word_process.find_word_window(self.nonce)
            except Exception as exc:
                hwnd, pid = 0, 0
                last_error = f"window lookup failed: {type(exc).__name__}: {exc}"
            if hwnd > 0 and pid > 0:
                break
            if attempt + 1 < self.identity_retries:
                time.sleep(self.identity_interval)

        if hwnd <= 0 or pid <= 0:
            lease = WordLease(
                pid=pid,
                process_created_at=0,
                hwnd=hwnd,
                nonce=self.nonce,
                runtime_id=self.runtime_id,
                owned=False,
            )
            self._lease = lease
            self._pid = pid
            self._hwnd = hwnd
            self._owned = False
            self._app = None
            try:
                self.registry.record(lease)
            except OSError as exc:
                self.diagnostics.append(f"lease record failed: {exc}")
            raise FormatterError(
                "WORD_IDENTITY_UNRESOLVED",
                "未能唯一定位独立 Word 窗口",
                details={
                    "runtime_id": self.runtime_id,
                    "nonce": self.nonce,
                    "hwnd": hwnd,
                    "pid": pid,
                    "last_error": last_error,
                },
            )

        try:
            process_created_at = word_process.get_process_creation_time(pid)
        except Exception as exc:
            lease = WordLease(
                pid=pid,
                process_created_at=0,
                hwnd=hwnd,
                nonce=self.nonce,
                runtime_id=self.runtime_id,
                owned=False,
            )
            self._lease = lease
            self._pid = pid
            self._hwnd = hwnd
            self._owned = False
            self._app = None
            try:
                self.registry.record(lease)
            except OSError as record_exc:
                self.diagnostics.append(f"lease record failed: {record_exc}")
            raise FormatterError(
                "WORD_IDENTITY_UNRESOLVED",
                "无法读取独立 Word 进程创建时间",
                details={
                    "runtime_id": self.runtime_id,
                    "nonce": self.nonce,
                    "pid": pid,
                    "cause": f"{type(exc).__name__}: {exc}",
                },
            ) from exc

        # L3：仅创建且反查成功才标记 owned=True。
        lease = WordLease(
            pid=pid,
            process_created_at=process_created_at,
            hwnd=hwnd,
            nonce=self.nonce,
            runtime_id=self.runtime_id,
            owned=True,
        )
        try:
            self.registry.record(lease)
        except Exception as exc:
            self._app = None
            self._owned = False
            self._lease = lease
            raise FormatterError(
                "WORD_CREATE_FAILED",
                "Word 租约登记失败",
                details={
                    "runtime_id": self.runtime_id,
                    "cause": f"{type(exc).__name__}: {exc}",
                },
            ) from exc
        self._lease = lease
        self._pid = pid
        self._hwnd = hwnd
        self._owned = True
        return lease

    # ------------------------------------------------------------------ close
    def close(self) -> None:
        if self._closed:
            return
        thread = self._thread
        if thread is None or not thread.is_alive():
            # 未拥有实例：零清理。
            if not self._owned:
                self._app = None
                self._closed = True
            return
        try:
            self.submit(self._close_in_worker)
        except FormatterError:
            # 租约失配 / 模态框阻断：零清理，保留实例与 worker 供调用方处置。
            raise
        except BaseException:
            self._stop_worker()
            raise
        if self._closed:
            self._stop_worker()

    def _close_in_worker(self) -> None:
        if self._closed:
            return
        # L3：not_owned 分支零 Quit、零 taskkill。
        if not self._owned or self._lease is None:
            self.diagnostics.append("not_owned: Quit suppressed by design")
            self._app = None
            self._closed = True
            return

        # L4：退出前五项租约复核；失配直接抛错且零清理。
        self.registry.verify_lease(self._lease)

        # L5：检测未知模态框，存在则阻断清理。
        try:
            modals = word_process.detect_modal_windows(self._lease.pid)
        except Exception as exc:
            raise FormatterError(
                "WORD_MODAL_BLOCKED",
                "无法检测 Word 模态对话框",
                details={
                    "runtime_id": self.runtime_id,
                    "pid": self._lease.pid,
                    "cause": f"{type(exc).__name__}: {exc}",
                },
            ) from exc
        if modals:
            raise FormatterError(
                "WORD_MODAL_BLOCKED",
                "检测到未知 Word 模态对话框，禁止退出清理",
                details={
                    "runtime_id": self.runtime_id,
                    "pid": self._lease.pid,
                    "modal_hwnds": list(modals),
                },
            )

        # L5：NormalTemplate.Saved = True 后 Quit。
        app = self._app
        if app is None:
            raise FormatterError(
                "WORD_LEASE_MISMATCH",
                "Word 实例引用缺失，无法安全退出",
                details={"runtime_id": self.runtime_id},
            )
        try:
            app.NormalTemplate.Saved = True
        except Exception as exc:
            self.diagnostics.append(
                f"NormalTemplate.Saved failed: {type(exc).__name__}: {exc}"
            )
        self.quit_calls += 1
        try:
            app.Quit(SaveChanges=0)
        except Exception as exc:
            self.diagnostics.append(f"Quit failed: {type(exc).__name__}: {exc}")
        self._app = None
        self._closed = True
