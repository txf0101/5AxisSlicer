"""Yield long desktop material preparation between original commands."""
from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from .i18n import sim_text
from .replay_material import MaterialReplayView

if TYPE_CHECKING:
    from .page import SimulationPage


class ReplayPreparation:
    def __init__(self, page: SimulationPage) -> None:
        self.page = page
        self.view: MaterialReplayView | None = None
        self.value = 0
        self.resume_playback = False
        self.timer = QTimer(page)
        self.timer.setInterval(1)
        self.timer.timeout.connect(self._tick)
        self.label = QLabel(page)
        self.label.setWordWrap(True)
        self.button = QPushButton(page)
        self.button.clicked.connect(self.cancel)
        self.label.hide()
        self.button.hide()

    def build(self, layout: QVBoxLayout) -> None:
        row = QHBoxLayout()
        row.addWidget(self.label, 1)
        row.addWidget(self.button)
        layout.addLayout(row)

    def request(self, value: int) -> bool:
        view = self.page._material_view
        if view is None or not view.needs_preparation(value/1000):
            self.stop()
            return False
        self.view, self.value = view, value
        self.resume_playback = self.resume_playback or self.page.play_timer.isActive()
        self.page.play_timer.stop()
        self.page.play_button.setText(sim_text(self.page.language, "play"))
        self._show_progress()
        self.timer.start()
        return True

    def _show_progress(self) -> None:
        assert self.view is not None
        self.label.setText(sim_text(self.page.language, "material_preparing",
            checked=self.view.built_steps, total=(self.value+999)//1000))
        self.button.setText(sim_text(self.page.language, "cancel_material"))
        self.label.show()
        self.button.show()

    def _tick(self) -> None:
        view = self.view
        if view is None or view is not self.page._material_view:
            self.stop()
            return
        try:
            ready = view.prepare_position(self.value/1000, budget_s=.015)
        except (ValueError, RuntimeError) as exc:
            self.cancel()
            self.label.setText(sim_text(self.page.language, "material_failed", error=str(exc)))
            self.label.show()
            return
        self._show_progress()
        if ready:
            value = self.value
            resume = self.resume_playback
            self.stop()
            self.page._seek_slider(value)
            if resume:
                self._resume_playback()

    def _resume_playback(self) -> None:
        page = self.page
        if page.cursor is None or page.video.timeline is None:
            return
        try:
            selected = page.video.selected_range()
        except ValueError as exc:
            page.video.status.setText(str(exc))
            return
        # Reanchor at the committed frame; reaching the end must not restart the range.
        now = page.video.timeline.time_at(page.cursor.position)
        if selected.start_s <= now < selected.end_s:
            page._toggle_play()

    def cancel(self) -> None:
        self.stop()
        if self.page.cursor is not None:
            value = round(self.page.cursor.position*1000)
            self.page.slider.blockSignals(True)
            self.page.slider.setValue(value)
            self.page.slider.blockSignals(False)
            self.page._seek_slider(value)

    def finish_seek(self, value: int) -> None:
        page = self.page
        cursor = page.cursor
        assert cursor is not None
        pose = cursor.seek(value/1000)
        index = min(int(cursor.position), len(cursor.result.segments)-1)
        line = cursor.result.segments[index].nc_line
        axes = " ".join(f"{key}={position:.3f}" for key, position
                        in sorted(pose.joint_positions.items()))
        page._update_actors(pose.instance_transforms, pose.joint_positions)
        count = (page._material_view.bead_count if page._material_view is not None
                 else len(cursor.material_at_position()))
        page.position_label.setText(sim_text(page.language, "replay",
            index=index, line=line or "?", material=count, axes=axes))
        focused = cursor.focused_events()
        if focused:
            page.events.setCurrentRow(cursor.result.report.events.index(focused[0]))

    def stop(self) -> None:
        self.timer.stop()
        self.view = None
        self.resume_playback = False
        self.label.hide()
        self.button.hide()
