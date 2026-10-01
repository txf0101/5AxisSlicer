"""Cache preparation preserves playback intent without looping at the end."""
from types import SimpleNamespace

from PyQt5.QtWidgets import QApplication

from five_axis_slicer.simulation.page import SimulationPage


def _page(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    page = SimulationPage(enable_vtk=False)
    ready = {0.0}
    page.cursor = SimpleNamespace(position=0.0)
    page._material_view = SimpleNamespace(built_steps=0,
        needs_preparation=lambda position: position not in ready,
        prepare_position=lambda position, **_: ready.add(position) is None)
    page.video.timeline = SimpleNamespace(time_at=lambda position: position,
                                          position_at=lambda seconds: seconds)
    monkeypatch.setattr(page.video, 'selected_range', lambda: SimpleNamespace(start_s=0.0, end_s=1.0))
    monkeypatch.setattr(page.video, 'selected_speed', lambda: 1.0)
    monkeypatch.setattr(page.material_preparation, 'finish_seek',
                        lambda value: setattr(page.cursor, 'position', value/1000))
    return app, page


def test_playback_resumes_after_preparation_and_stops_at_range_end(monkeypatch):
    app, page = _page(monkeypatch)
    try:
        page._toggle_play()
        assert page.play_timer.isActive()
        page._seek_slider(500)
        assert not page.play_timer.isActive() and page.cursor.position == 0
        page.material_preparation._tick()
        assert page.cursor.position == .5
        assert page.play_timer.isActive(), 'Playback stopped permanently after preparing a curved frame'
        assert page._play_origin_source_s == .5
        page._seek_slider(1000)
        page.material_preparation._tick()
        assert page.cursor.position == 1
        assert not page.play_timer.isActive()
        app.processEvents()
    finally:
        page.play_timer.stop()
        page.material_preparation.stop()
        page.close()


def test_cancel_and_manual_seek_do_not_restart_playback(monkeypatch):
    _, page = _page(monkeypatch)
    try:
        page._toggle_play()
        page._seek_slider(500)
        page.material_preparation.cancel()
        assert not page.play_timer.isActive() and page.cursor.position == 0
        page._seek_slider(750)
        page.material_preparation._tick()
        assert page.cursor.position == .75 and not page.play_timer.isActive()
    finally:
        page.play_timer.stop()
        page.material_preparation.stop()
        page.close()
