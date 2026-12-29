"""Lightweight CAD source file watcher and 1-click Reload & Rebind banner."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PyQt5.QtCore import QFileSystemWatcher, QObject, QTimer, pyqtSignal
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget


def _file_signature(path: Path | None) -> tuple[int, int] | None:
    if path is None:
        return None
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


class CadReloadWatcher(QObject):
    """Watch ``model.source_path`` via QFileSystemWatcher with mtime fallback polling."""

    source_changed = pyqtSignal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        poll_interval_ms: int = 1500,
    ) -> None:
        super().__init__(parent)
        self._path: Path | None = None
        self._last_sig: tuple[int, int] | None = None
        self._watcher = QFileSystemWatcher(self)
        self._watcher.fileChanged.connect(self._on_fs_event)
        self._watcher.directoryChanged.connect(self._on_fs_event)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(max(250, int(poll_interval_ms)))
        self._poll_timer.timeout.connect(self.check_now)
        self._pending_path: str | None = None
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(200)
        self._debounce.timeout.connect(self._emit_pending)

    @property
    def watched_path(self) -> Path | None:
        return self._path

    def watch_model(self, model_or_path: Any | None) -> None:
        """Start watching *model_or_path* (CadModel or filesystem path)."""
        raw = (
            getattr(model_or_path, "source_path", model_or_path)
            if model_or_path is not None
            else None
        )
        new_path = Path(str(raw)).expanduser().resolve() if raw else None
        if new_path == self._path:
            self._last_sig = _file_signature(new_path)
            return
        self.clear()
        if new_path is None:
            return
        self._path = new_path
        self._last_sig = _file_signature(new_path)
        if new_path.is_file():
            self._watcher.addPath(str(new_path))
        if new_path.parent.is_dir():
            self._watcher.addPath(str(new_path.parent))
        self._poll_timer.start()

    def clear(self) -> None:
        self._poll_timer.stop()
        self._debounce.stop()
        self._pending_path = None
        files = self._watcher.files()
        if files:
            self._watcher.removePaths(files)
        dirs = self._watcher.directories()
        if dirs:
            self._watcher.removePaths(dirs)
        self._path = None
        self._last_sig = None

    def acknowledge_current(self) -> None:
        """Mark the current on-disk signature as already loaded."""
        if self._path is None:
            return
        self._last_sig = _file_signature(self._path)
        if self._path.is_file() and str(self._path) not in self._watcher.files():
            self._watcher.addPath(str(self._path))

    def check_now(self) -> bool:
        """Synchronously check whether the watched source file changed on disk."""
        if self._path is None:
            return False
        sig = _file_signature(self._path)
        if sig is None or sig == self._last_sig:
            return False
        self._last_sig = sig
        self._pending_path = str(self._path)
        self._debounce.start()
        return True

    def _on_fs_event(self, _changed: str) -> None:
        self.check_now()

    def _emit_pending(self) -> None:
        if self._pending_path is None:
            return
        target = self._pending_path
        self._pending_path = None
        if self._path is not None and self._path.is_file():
            if str(self._path) not in self._watcher.files():
                self._watcher.addPath(str(self._path))
        self.source_changed.emit(target)


class CadReloadBanner(QFrame):
    """Inline 1-click banner surfacing when the active STEP/CAD file changed on disk."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        on_reload: Callable[[], None] | None = None,
        language: str = "zh",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("cadReloadBanner")
        self._language = "en" if str(language).lower().startswith("en") else "zh"
        self._on_reload = on_reload
        self._changed_path = ""
        self.setStyleSheet(
            "QFrame#cadReloadBanner {"
            "  background: #FFF8EB; border: 1px solid #111418; border-radius: 0px;"
            "}"
            "QFrame#cadReloadBanner QLabel { color: #111418; font-size: 12px; font-weight: 600; }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 10, 4)
        lay.setSpacing(8)
        self.message_label = QLabel("", self)
        self.reload_button = QPushButton("", self)
        self.reload_button.setObjectName("primaryButton")
        self.reload_button.clicked.connect(self._handle_reload)
        self.dismiss_button = QPushButton("×", self)
        self.dismiss_button.setFixedWidth(26)
        self.dismiss_button.clicked.connect(self.hide)
        lay.addWidget(self.message_label, 1)
        lay.addWidget(self.reload_button, 0)
        lay.addWidget(self.dismiss_button, 0)
        self.hide()
        self.set_language(self._language)

    def set_language(self, language: str) -> None:
        self._language = "en" if str(language).lower().startswith("en") else "zh"
        is_en = self._language == "en"
        name = Path(self._changed_path).name if self._changed_path else ""
        if is_en:
            self.message_label.setText(
                f"Source CAD updated on disk: {name}" if name else "Source CAD updated on disk"
            )
            self.reload_button.setText("Reload & Rebind CAD")
        else:
            self.message_label.setText(
                f"检测到源文件已更新：{name}" if name else "检测到源文件已更新"
            )
            self.reload_button.setText("重新加载并自动重绑定")

    def notify_changed(self, path: str) -> None:
        self._changed_path = str(path)
        self.set_language(self._language)
        self.show()

    def _handle_reload(self) -> None:
        self.hide()
        if self._on_reload is not None:
            self._on_reload()


def attach_cad_reload_watcher(
    window: Any,
    *,
    on_reload: Callable[[], None] | None = None,
) -> CadReloadWatcher:
    """Attach a CadReloadWatcher + CadReloadBanner onto *window* with minimal host code."""
    existing = getattr(window, "cad_reload_watcher", None)
    if isinstance(existing, CadReloadWatcher):
        return existing
    watcher = CadReloadWatcher(window)
    callback = on_reload or getattr(window, "_update_model_from_source_ui", None)
    banner = CadReloadBanner(
        window,
        on_reload=callback,
        language=str(getattr(window, "language", "zh")),
    )
    watcher.source_changed.connect(banner.notify_changed)
    stepper = getattr(window, "workflow_stepper", None)
    if stepper is not None and stepper.layout() is not None:
        stepper.layout().addWidget(banner)
    elif hasattr(window, "statusBar") and callable(window.statusBar):
        window.statusBar().addPermanentWidget(banner)
    window.cad_reload_watcher = watcher
    window.cad_reload_banner = banner
    if getattr(window, "model", None) is not None:
        watcher.watch_model(window.model)
    return watcher


__all__ = [
    "CadReloadBanner",
    "CadReloadWatcher",
    "attach_cad_reload_watcher",
]
