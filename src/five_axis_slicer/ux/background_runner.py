"""Run heavy slicing jobs on a background QThread while keeping the Qt UI responsive.

通用后台线程切片执行器（适用于全部工作台与全部算例）：
- 将同步的切片/运动学/碰撞/G-code 计算移出 Qt 主线程，彻底消除 Windows 窗口变白与“(未响应)”；
- 主线程通过局部 QEventLoop 保持完整事件循环活跃，支持随时拖动窗口、刷新计时器与即时点击取消；
- 后台进度通过 Qt QueuedConnection 信号安全送达主线程 HUD，异常原样回传给调用方。
"""

from __future__ import annotations

from collections.abc import Callable
from threading import Event
from typing import Any, TypeVar

from PyQt5.QtCore import QEventLoop, QObject, Qt, QThread, QTimer, pyqtSignal

T = TypeVar("T")


class _ProgressBridge(QObject):
    progress = pyqtSignal(int, str, str)


class _WorkerThread(QThread):
    def __init__(self, fn: Callable[[], Any], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._fn = fn
        self.result_value: Any = None
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.result_value = self._fn()
        except BaseException as exc:  # noqa: BLE001 - re-raised verbatim on main thread
            self.error = exc


def run_in_background_thread(
    fn: Callable[[], T],
    *,
    parent: QObject | None = None,
    controller: Any | None = None,
    hud: Any | None = None,
) -> T:
    """Execute *fn* on a dedicated QThread without blocking the Qt main event loop.

    If *controller* is provided, its ``generation_event_pump`` is temporarily
    suspended so the worker thread never invokes ``QApplication.processEvents()``,
    and if *hud* is provided alongside ``set_generation_progress_callback``, real
    stage progress is forwarded to the HUD via a thread-safe Qt signal.
    """
    prev_pump = getattr(controller, "_generation_event_pump", None) if controller is not None else None
    has_pump_setter = controller is not None and hasattr(controller, "set_generation_event_pump")
    has_progress_setter = (
        controller is not None and hasattr(controller, "set_generation_progress_callback")
    )

    bridge: _ProgressBridge | None = None
    if hud is not None and has_progress_setter:
        bridge = _ProgressBridge(parent)
        target_slot = getattr(hud, "set_real_progress", None) or getattr(hud, "set_stage", None)
        if callable(target_slot) and controller is not None:
            bridge.progress.connect(target_slot, Qt.QueuedConnection)
            controller.set_generation_progress_callback(bridge.progress.emit)

    entered_checkpoint = Event()
    first_tick_barrier = Event()
    if has_pump_setter:
        # Never call QApplication.processEvents() from a worker thread.
        # On the very first checkpoint (after the controller has cleared any stale
        # cancel flag), coordinate once with the main QEventLoop so queued 0ms
        # timers / pending cancel clicks are dispatched deterministically.
        def _worker_safe_pump() -> None:
            if not entered_checkpoint.is_set():
                entered_checkpoint.set()
                first_tick_barrier.wait(0.05)

        if controller is not None:
            controller.set_generation_event_pump(_worker_safe_pump)

    worker = _WorkerThread(fn, parent)
    loop = QEventLoop(parent)
    worker.finished.connect(loop.quit)
    try:
        worker.start()
        if has_pump_setter:
            # Wait briefly (typically <1 ms) for the worker to reach its first
            # checkpoint after clearing the cancel flag, before pumping 0ms timers.
            entered_checkpoint.wait(0.05)
            QTimer.singleShot(0, first_tick_barrier.set)
        if worker.isRunning():
            loop.exec_()
        worker.wait()
    finally:
        entered_checkpoint.set()
        first_tick_barrier.set()
        if has_pump_setter and controller is not None:
            controller.set_generation_event_pump(prev_pump)
        if has_progress_setter and controller is not None:
            controller.set_generation_progress_callback(None)

    if worker.error is not None:
        raise worker.error
    return worker.result_value


def run_export_with_hud(
    export_fn: Callable[[Callable[[], bool], Callable[[int, str, str], None] | None], T],
    *,
    parent: QObject | None = None,
    target_name: str = "export",
    hud: Any | None = None,
    language: str = "zh",
) -> T:
    """Run an export function in a background QThread with live HUD progress & cancel.

    统一后台导出执行器：所有工作台的导出按钮与顶部另存为按钮共用此逻辑，
    彻底杜绝大文件导出时的主线程卡顿和 Windows "(未响应)"。
    """
    is_en = str(language).lower().startswith("en")
    cancel_event = Event()
    bridge: _ProgressBridge | None = None
    progress_cb: Callable[[int, str, str], None] | None = None
    if hud is not None:
        if hasattr(hud, "set_language"):
            hud.set_language("en" if is_en else "zh")
        if hasattr(hud, "start_export"):
            hud.start_export(target_name, on_cancel=cancel_event.set)
        bridge = _ProgressBridge(parent)
        target_slot = getattr(hud, "set_real_progress", None) or getattr(hud, "set_stage", None)
        if callable(target_slot):
            bridge.progress.connect(target_slot, Qt.QueuedConnection)
            progress_cb = bridge.progress.emit

    try:
        result = run_in_background_thread(
            lambda: export_fn(cancel_event.is_set, progress_cb),
            parent=parent,
        )
        if hud is not None and hasattr(hud, "finish_export_success"):
            hud.finish_export_success(
                (f"Export complete: {target_name}" if is_en else f"导出完成：{target_name}"),
                (f"Saved to: {target_name}" if is_en else f"已保存到：{target_name}"),
            )
        return result
    except BaseException as exc:
        if hud is not None and hasattr(hud, "finish_export_error"):
            if type(exc).__name__ == "GenerationCancelled":
                hud.finish_export_error(
                    "Export cancelled" if is_en else "已取消导出",
                    "Existing files preserved." if is_en else "已保留目标目录原有文件。",
                )
            else:
                hud.finish_export_error(str(exc))
        raise
    finally:
        if bridge is not None:
            bridge.deleteLater()


__all__ = ["run_export_with_hud", "run_in_background_thread"]
