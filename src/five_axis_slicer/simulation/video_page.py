"""Desktop range, speed, and versioned video export controls."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import (
    QComboBox, QDoubleSpinBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from .replay_timeline import FramePlan, ReplayRange, ReplayTimeline
from .i18n import sim_text
from .video_export import VideoExportResult, export_video, load_video_export

if TYPE_CHECKING:
    from .page import SimulationPage


class _VideoThread(QThread):
    completed = pyqtSignal(object, object)
    advanced = pyqtSignal(int, int)

    def __init__(self, host: SimulationPage, output: Path, plan: FramePlan,
                 parent: QWidget) -> None:
        super().__init__(parent)
        assert host.result is not None and host.job is not None
        self.result = host.result
        self.profile = host.job.profile
        self.geometries = host.job.geometries
        self.output = output
        self.plan = plan
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            exported = export_video(
                self.output, self.result, self.profile, self.geometries, self.plan,
                cancelled=self.cancel_event.is_set,
                progress=lambda done, total: self.advanced.emit(done, total),
            )
            self.completed.emit(exported, None)
        except Exception as exc:
            self.completed.emit(None, f"{type(exc).__name__}: {exc}")


class SimulationVideoPanel(QWidget):
    def __init__(self, host: SimulationPage) -> None:
        super().__init__(host)
        self.host = host
        self.language = "zh"
        self.worker: _VideoThread | None = None
        self.exported: VideoExportResult | None = None
        self.timeline: ReplayTimeline | None = None
        self._build_ui()

    @property
    def running(self) -> bool:
        try:
            return self.worker is not None and self.worker.isRunning()
        except RuntimeError:
            return False

    def set_result(self) -> None:
        self.timeline = ReplayTimeline(self.host.result) if self.host.result is not None else None
        self.exported = None
        self.progress.setValue(0)
        self.preview.clear()
        self.status.setText(sim_text(self.language, "video_empty"))

    def set_language(self, language: str) -> None:
        self.language = language
        for index, kind in enumerate(("all", "time", "operation", "layer", "nc_line")):
            self.range_kind.setItemText(index, sim_text(language, f"range_{kind}"))
        self.first.setPlaceholderText(sim_text(language, "first"))
        self.last.setPlaceholderText(sim_text(language, "last"))
        self.speed.setItemText(5, sim_text(language, "custom"))
        self.width.setSuffix(sim_text(language, "width"))
        self.height.setSuffix(sim_text(language, "height"))
        self.export_button.setText(sim_text(language, "export"))
        self.cancel_button.setText(sim_text(language, "cancel_export"))
        self.reopen_button.setText(sim_text(language, "reopen_video"))
        if self.running:
            self.status.setText(sim_text(language, "video_running"))
        elif self.exported is not None:
            self.status.setText(sim_text(
                language, "video_reopened", count=self.exported.frame_count,
                status=sim_text(language, f"mp4_{self.exported.video_status}"),
            ))
        else:
            self.status.setText(sim_text(language, "video_empty"))

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        range_row = QHBoxLayout()
        self.range_kind = QComboBox(self)
        for label, kind in (("全程", "all"), ("时间", "time"), ("工序", "operation"),
                            ("层", "layer"), ("NC 行", "nc_line")):
            self.range_kind.addItem(label, kind)
        self.first = QLineEdit(self)
        self.first.setPlaceholderText("起点")
        self.last = QLineEdit(self)
        self.last.setPlaceholderText("终点")
        self.speed = QComboBox(self)
        for speed in (1, 8, 32, 64, 165):
            self.speed.addItem(f"{speed}×", float(speed))
        self.speed.addItem("自定义", None)
        self.speed.currentIndexChanged.connect(self._speed_changed)
        self.custom_speed = QDoubleSpinBox(self)
        self.custom_speed.setRange(0.1, 1000)
        self.custom_speed.setDecimals(1)
        self.custom_speed.setValue(1)
        self.custom_speed.setSuffix("×")
        self.custom_speed.hide()
        self.fps = QSpinBox(self)
        self.fps.setRange(1, 120)
        self.fps.setValue(30)
        self.fps.setSuffix(" fps")
        self.width = QSpinBox(self)
        self.width.setRange(64, 8192)
        self.width.setValue(1280)
        self.width.setSuffix(" px 宽")
        self.height = QSpinBox(self)
        self.height.setRange(64, 8192)
        self.height.setValue(720)
        self.height.setSuffix(" px 高")
        self.export_button = QPushButton("导出帧/视频", self)
        self.export_button.clicked.connect(self._choose_export)
        self.cancel_button = QPushButton("取消导出", self)
        self.cancel_button.clicked.connect(self.cancel_export)
        self.reopen_button = QPushButton("重开视频包", self)
        self.reopen_button.clicked.connect(self._choose_reopen)
        for control in (self.range_kind, self.first, self.last, self.speed,
                        self.custom_speed, self.fps):
            range_row.addWidget(control)
        layout.addLayout(range_row)
        output_row = QHBoxLayout()
        for control in (self.width, self.height, self.export_button,
                        self.cancel_button, self.reopen_button):
            output_row.addWidget(control)
        layout.addLayout(output_row)
        self.progress = QProgressBar(self)
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)
        self.status = QLabel("视频尚未导出", self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.preview = QLabel(self)
        self.preview.setMinimumSize(320, 180)
        layout.addWidget(self.preview)

    def _speed_changed(self) -> None:
        self.custom_speed.setVisible(self.speed.currentData() is None)

    def selected_speed(self) -> float:
        value = self.speed.currentData()
        return self.custom_speed.value() if value is None else float(value)

    def selected_range(self) -> ReplayRange:
        if self.timeline is None:
            raise ValueError("check or reopen a simulation result first")
        return self.timeline.select(str(self.range_kind.currentData()),
                                    self.first.text().strip(), self.last.text().strip())

    def _choose_export(self) -> None:
        output = QFileDialog.getExistingDirectory(self, sim_text(self.language, "video_dir"))
        if output:
            try:
                self.start_export(output)
            except (ValueError, RuntimeError) as exc:
                self.status.setText(str(exc))

    def start_export(self, output: str, *, kind: str | None = None,
                     first: str | None = None, last: str | None = None,
                     speed: float | None = None, fps: int | None = None,
                     width: int | None = None, height: int | None = None) -> dict[str, object]:
        if self.host.result is None or self.host.job is None or self.timeline is None:
            raise ValueError("check or reopen a simulation result first")
        if self.host.repairs.running or self.host._worker is not None:
            raise RuntimeError("simulation or correction is still running")
        if self.host.state_json()["stale"]:
            raise ValueError("settings changed; check the path again before export")
        if self.running:
            raise RuntimeError("video export is already running")
        selected = self.timeline.select(kind or str(self.range_kind.currentData()),
                                        self.first.text().strip() if first is None else first,
                                        self.last.text().strip() if last is None else last)
        plan = FramePlan.create(selected,
                                speed=self.selected_speed() if speed is None else speed,
                                fps=self.fps.value() if fps is None else fps,
                                width=self.width.value() if width is None else width,
                                height=self.height.value() if height is None else height)
        worker = _VideoThread(self.host, Path(output), plan, self)
        self.worker = worker
        worker.completed.connect(self._on_completed)
        worker.advanced.connect(self._on_progress)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(lambda: setattr(self, "worker", None))
        self.export_button.setEnabled(False)
        self.progress.setValue(0)
        self.status.setText(sim_text(self.language, "video_running"))
        worker.start()
        return self.state_json()

    def _on_progress(self, done: int, total: int) -> None:
        self.progress.setValue(round(done / total * 100))

    def _on_completed(self, result: object, error: object) -> None:
        self.export_button.setEnabled(True)
        if error is not None:
            self.status.setText(sim_text(self.language, "video_failed", error=error))
            return
        assert isinstance(result, VideoExportResult)
        self.exported = result
        self.progress.setValue(100)
        self.status.setText(sim_text(self.language, "video_done", count=result.frame_count,
                                     status=sim_text(self.language, f"mp4_{result.video_status}"),
                                     path=result.directory))
        self._show_preview()

    def _show_preview(self) -> None:
        if self.exported is None:
            return
        image = self.exported.directory / "frames" / "frame_000000.png"
        self.preview.setPixmap(QPixmap(str(image)).scaledToWidth(320))

    def cancel_export(self) -> dict[str, object]:
        if self.worker is not None:
            self.worker.cancel_event.set()
        return self.state_json()

    def _choose_reopen(self) -> None:
        path = QFileDialog.getExistingDirectory(self, sim_text(self.language, "video_reopen_dir"))
        if path:
            try:
                self.open_export(path)
            except (OSError, ValueError) as exc:
                self.status.setText(sim_text(self.language, "video_reopen_failed", error=exc))

    def open_export(self, path: str) -> dict[str, object]:
        if self.running:
            raise RuntimeError("video export is still running")
        self.exported = load_video_export(path)
        self.progress.setValue(100)
        self.status.setText(sim_text(self.language, "video_reopened",
                                     count=self.exported.frame_count,
                                     status=sim_text(self.language,
                                                     f"mp4_{self.exported.video_status}")))
        self._show_preview()
        return self.state_json()

    def shutdown(self, timeout_ms: int) -> bool:
        if self.worker is None:
            return True
        self.worker.cancel_event.set()
        return self.worker.wait(timeout_ms)

    def state_json(self) -> dict[str, object]:
        return {"running": self.running,
                "progress": self.progress.value(),
                "export": str(self.exported.directory) if self.exported else None,
                "video_status": self.exported.video_status if self.exported else None,
                "time_basis": self.timeline.time_basis if self.timeline else None}
