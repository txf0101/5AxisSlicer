"""Cancellation and a replacement seek retain the last completed pose."""
from types import SimpleNamespace

from PyQt5.QtWidgets import QApplication, QPushButton, QSlider, QWidget
from PyQt5.QtCore import QTimer

from five_axis_slicer.simulation.replay_preparation import ReplayPreparation


def test_cancel_replace_and_complete_seek(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    page = QWidget()
    view = SimpleNamespace(built_steps=0)
    calls = []
    def prepare(completed, *, budget_s):
        view.built_steps = min(completed, view.built_steps+1)
        return view.built_steps >= completed
    view.prepare_cache = prepare
    view.needs_preparation = lambda position: int(position) > view.built_steps
    view.prepare_position = lambda position, *, budget_s: prepare(int(position), budget_s=budget_s)
    page._material_view = view
    page.language = "en"
    page.play_timer = QTimer(page)
    page.play_button = QPushButton(page)
    page.slider = QSlider(page)
    page.slider.setRange(0, 10000)
    page.cursor = SimpleNamespace(position=0)
    page._seek_slider = calls.append
    preparation = ReplayPreparation(page)
    try:
        assert preparation.request(9000)
        preparation._tick()
        assert page.cursor.position == 0 and calls == []
        assert "1/9" in preparation.label.text()
        preparation.cancel()
        assert not preparation.timer.isActive()
        assert calls == [0] and view.built_steps == 1
        assert preparation.request(9000)
        assert preparation.request(2000)
        preparation._tick()
        assert calls == [0, 2000]
        assert not preparation.timer.isActive()
        assert preparation.view is None
        assert not preparation.request(1000)
        app.processEvents()
    finally:
        preparation.stop()
        page.close()
