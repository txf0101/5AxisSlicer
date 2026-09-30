"""SIM04-06 deterministic timeline, native frames, cancellation and reopen."""

from __future__ import annotations

import csv
import json
import time
from dataclasses import replace

import pytest

pytest.importorskip("fcl")

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.simulation.contracts import (
    SceneAsset, SceneInstance, SimulationScene, SimulationSource, SourceLocation,
)
from five_axis_slicer.simulation.geometry import CollisionGeometry
from five_axis_slicer.simulation.material import DepositStep
from five_axis_slicer.simulation.persistence import save_result
from five_axis_slicer.simulation.replay_render import SceneFrameRenderer
from five_axis_slicer.simulation.replay_timeline import FramePlan, ReplayTimeline
from five_axis_slicer.simulation.service import SimulationSegment, SimulationService
from five_axis_slicer.simulation.video_export import export_video, load_video_export


def _result():
    profile = GENERIC_XYZAC_REFERENCE
    scene = SimulationScene(
        "video-analytic", profile.profile_id,
        (SceneAsset("a", "analytic.stl", "a" * 64, "stl", "mm", "visual"),),
        (SceneInstance("tool", "tool", "tool", "tool", "a", "a", "tool",
                       RigidTransform.identity("tool"), "calibrated"),
         SceneInstance("fixture", "fixture", "fixture", "machine", "a", "a", "fixture",
                       RigidTransform.from_translation((20, 0, 0),
                                                       source_frame="fixture",
                                                       target_frame="machine"), "calibrated")),
        tcp_basis="default_unmeasured",
    )
    source = SimulationSource(
        "generated_toolpath", "b" * 64, "nominal", locations=(
            SourceLocation(0, "base", "L0", nc_line=11),
            SourceLocation(1, "upper", "L1", nc_line=12),
        ),
    )
    segments = (
        SimulationSegment({"X": 0.0}, {"X": 2.0}, nc_line=11,
                          time_start_s=0.0, time_end_s=2.0),
        SimulationSegment({"X": 2.0}, {"X": 4.0}, nc_line=12,
                          time_start_s=2.0, time_end_s=5.0),
    )
    geometries = {key: CollisionGeometry("sphere", (0.6,))
                  for key in ("tool", "fixture")}
    result = SimulationService().run(scene, profile, geometries, source, segments)
    return result, profile, geometries


def test_timeline_range_speed_and_terminal_frame() -> None:
    result, *_ = _result()
    timeline = ReplayTimeline(result)
    assert timeline.time_basis == "nominal"
    assert timeline.position_at(3.5) == pytest.approx(1.5)
    assert timeline.time_at(1.5) == pytest.approx(3.5)
    assert timeline.select("time", "1", "4").start_s == 1
    assert timeline.select("operation", "base", "upper").end_s == 5
    assert timeline.select("layer", "L1", "L1").start_s == 2
    assert timeline.select("nc_line", "11", "11").end_s == 2
    with pytest.raises(ValueError, match="ordered path"):
        timeline.select("operation", "upper", "base")
    with pytest.raises(ValueError, match="no path segments"):
        timeline.select("nc_line", "13", "14")
    plan = FramePlan.create(timeline.select("time", "1", "4"), speed=2, fps=2,
                            width=320, height=240)
    assert plan.count == 4
    assert [plan.sample(i, timeline).source_time_s for i in range(plan.count)] == [1, 2, 3, 4]
    assert plan.sample(plan.count - 1, timeline).position == pytest.approx(1 + 2 / 3)
    for speed in (1, 8, 32, 64, 165, 2.5):
        plan = FramePlan.create(timeline.select(), speed=speed, fps=30)
        assert plan.sample(0, timeline).source_time_s == 0
        assert plan.sample(plan.count - 1, timeline).source_time_s == 5
    with pytest.raises(ValueError, match="exceeds"):
        FramePlan.create(timeline.select(), speed=1, fps=120, max_frames=10)


def test_native_frames_reopen_tamper_and_cancel_preserves_previous(tmp_path,
                                                                  monkeypatch) -> None:
    result, profile, geometries = _result()
    timeline = ReplayTimeline(result)
    plan = FramePlan.create(timeline.select("time", "0", "1"), speed=8, fps=5,
                            width=320, height=240)
    monkeypatch.setattr("five_axis_slicer.simulation.video_export._find_ffmpeg",
                        lambda _path: None)
    root = tmp_path / "video"
    exported = export_video(root, result, profile, geometries, plan)
    assert exported.frame_count == 2 and exported.video_status == "unavailable"
    assert exported.manifest["report_outcome"] == result.report.outcome
    assert exported.manifest["time_basis"] == "nominal"
    assert (exported.directory / "frames" / "frame_000000.png").read_bytes()[:8] == (
        b"\x89PNG\r\n\x1a\n"
    )
    with (exported.directory / "frame_times.csv").open(
        encoding="utf-8", newline=""
    ) as stream:
        rows = list(csv.DictReader(stream))
    assert [float(row["source_time_s"]) for row in rows] == [0.0, 1.0]
    assert load_video_export(root).directory == exported.directory
    repeated = export_video(root, result, profile, geometries, plan)
    assert repeated.directory == exported.directory
    assert repeated.manifest["files"] == exported.manifest["files"]
    before = (root / "current_export.json").read_bytes()
    with pytest.raises(InterruptedError, match="cancelled"):
        export_video(root, result, profile, geometries, plan, cancelled=lambda: True)
    assert (root / "current_export.json").read_bytes() == before
    late_cancel = False

    def progress(done: int, total: int) -> None:
        nonlocal late_cancel
        late_cancel = done == total

    with pytest.raises(InterruptedError, match="cancelled"):
        export_video(root, result, profile, geometries, plan,
                     cancelled=lambda: late_cancel, progress=progress)
    assert (root / "current_export.json").read_bytes() == before
    assert not list(root.glob(".video_*"))
    frame = exported.directory / "frames" / "frame_000001.png"
    frame.write_bytes(frame.read_bytes() + b"tampered")
    with pytest.raises(ValueError, match="file changed"):
        load_video_export(root)


def test_cli_exports_same_saved_result_and_qualification(tmp_path, monkeypatch, capsys) -> None:
    from five_axis_slicer.simulation.cli import main

    result, profile, geometries = _result()
    bundle = tmp_path / "result"
    save_result(bundle, result, profile, geometries)
    monkeypatch.setattr("five_axis_slicer.simulation.video_export._find_ffmpeg",
                        lambda _path: None)
    output = tmp_path / "video"
    assert main(["video", str(bundle), "--output", str(output), "--range", "nc_line",
                 "--from", "12", "--to", "12", "--speed", "165", "--fps", "5",
                 "--width", "320", "--height", "240"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["time_basis"] == "nominal"
    assert payload["video_status"] == "unavailable"
    manifest = load_video_export(output).manifest
    assert manifest["range"]["start_s"] == 2.0
    assert manifest["range"]["end_s"] == 5.0
    assert manifest["source_sha256"] == result.source.source_sha256
    assert main(["video-inspect", str(output)]) == 0
    assert json.loads(capsys.readouterr().out)["source_sha256"] == result.source.source_sha256


def test_native_frame_material_seek_and_rewind() -> None:
    result, profile, geometries = _result()
    step = DepositStep(0, (0, 0, 0), (2, 0, 0), profile.workpiece_link_id,
                       "L0", "extrude", 2, 0.5, 0.3)
    result = replace(result, segments=(replace(result.segments[0], event_type="extrude"),
                                       result.segments[1]), deposit_steps=(step, None))
    renderer = SceneFrameRenderer(result, profile, geometries, 320, 240)
    try:
        assembly = renderer.material_assemblies[profile.workpiece_link_id]
        renderer.render_position(0.5, 1.0)
        assert assembly.GetParts().GetNumberOfItems() > 0
        renderer.render_position(1.0, 2.0)
        complete = assembly.GetParts().GetNumberOfItems()
        assert complete > 0
        renderer.render_position(0.0, 0.0)
        assert assembly.GetParts().GetNumberOfItems() == 0
        renderer.render_position(1.0, 2.0)
        assert assembly.GetParts().GetNumberOfItems() == complete
    finally:
        renderer.window.Finalize()


def test_native_curved_material_partial_frame_uses_original_command_prefix():
    from test_simulation_curved_ledger import _step
    from test_simulation_curved_deposit import _sampler
    from five_axis_slicer.simulation.material import MaterialLedger
    result, _, geometries = _result()
    profile = _sampler().machine
    step = replace(_step(), segment_index=0)
    result = replace(result, scene=replace(result.scene, machine_profile_id=profile.profile_id),
        segments=(replace(result.segments[0], event_type="extrude"), result.segments[1]),
        deposit_steps=(step, None))
    renderer = SceneFrameRenderer(result, profile, geometries, 320, 240)
    try:
        renderer.render_position(0.5, 1)
        expected = MaterialLedger().apply(step, up_to_u=0.5)
        assert len(renderer._partial_actors) == len(expected)
        for (_, actor), bead in zip(renderer._partial_actors, expected, strict=True):
            mapper = actor.GetMapper()
            mapper.Update()
            assert mapper.GetInput().GetNumberOfPoints() == len(bead.collision_geometry().vertices_mm)
        renderer.render_position(0, 0)
        assert renderer.material_assemblies[step.link_id].GetParts().GetNumberOfItems() == 0
    finally:
        renderer.window.Finalize()


def test_desktop_material_partial_rewind_highlight_and_jog(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication
    from five_axis_slicer.simulation.page import SimulationPage
    from five_axis_slicer.simulation.material import MaterialLedger
    from types import SimpleNamespace
    from vtkmodules.vtkRenderingCore import vtkRenderer, vtkRenderWindow

    app = QApplication.instance() or QApplication([])
    result, profile, geometries = _result()
    step = DepositStep(0, (0, 0, 0), (2, 0, 0), profile.workpiece_link_id,
                       "L0", "extrude", 0.2, 0.5, 0.3,
                       normal_link=(0, 0, 1), geometry_version="rounded_ruled_v3")
    result = replace(result, segments=(replace(result.segments[0], event_type="extrude"),
                                       result.segments[1]), deposit_steps=(step, None))
    save_result(tmp_path / "result", result, profile, geometries)
    page = SimulationPage(enable_vtk=False)
    window = vtkRenderWindow()
    window.SetOffScreenRendering(1)
    page._renderer = vtkRenderer()
    window.AddRenderer(page._renderer)
    page._vtk_view = SimpleNamespace(GetRenderWindow=lambda: window)
    try:
        page.open_result(str(tmp_path / "result"))
        view = page._material_view
        assert view is not None
        assembly = view.assemblies[step.link_id]
        assert assembly.GetParts().GetNumberOfItems() == 0
        page.slider.setValue(500)
        expected = MaterialLedger(machine=profile).apply(step, up_to_u=0.5)
        assert view.bead_count == len(expected) > 0
        actor = view.partial_actors[0][1]
        actor.GetMapper().Update()
        assert actor.GetMapper().GetInput().GetNumberOfPoints() == len(
            expected[0].collision_geometry().vertices_mm)
        view.highlight(expected[0].bead_id)
        assert actor.GetProperty().GetColor() == pytest.approx((1, 0.25, 0.18))
        page.slider.setValue(1000)
        assert page.material_preparation.timer.isActive()
        page.material_preparation._tick()
        complete_count = view.bead_count
        page.slider.setValue(0)
        assert assembly.GetParts().GetNumberOfItems() == view.bead_count == 0
        page.slider.setValue(1000)
        assert view.bead_count == complete_count
        page.joint_selector.setCurrentText("A")
        page.jog_delta.setValue(0.25)
        page._jog()
        expected_transform = profile.forward_kinematics(page._jog_positions)[step.link_id]
        matrix = assembly.GetUserMatrix()
        for row in range(4):
            for column in range(4):
                assert matrix.GetElement(row, column) == pytest.approx(
                    expected_transform.matrix[row][column])
        app.processEvents()
    finally:
        page.close()
        window.Finalize()


def test_qt_http_video_export_and_english_controls(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr("five_axis_slicer.simulation.video_export._find_ffmpeg",
                        lambda _path: None)
    from PyQt5.QtWidgets import QApplication
    from five_axis_slicer.automation_routes import AutomationRouter
    from five_axis_slicer.simulation.page import SimulationPage

    app = QApplication.instance() or QApplication([])
    result, profile, geometries = _result()
    bundle = tmp_path / "result"
    save_result(bundle, result, profile, geometries)
    page = SimulationPage(enable_vtk=False)

    class Host:
        simulation_page = page

        def open_simulation_page(self):
            return page

    router = AutomationRouter(Host())
    try:
        router.dispatch("/simulation/reopen", {"path": str(bundle)})
        page.set_language("en")
        assert page.run_button.text() == "Check"
        assert page.video.export_button.text() == "Export frames/video"
        page.video.speed.setCurrentIndex(4)
        assert page.video.selected_speed() == 165
        page.video.range_kind.setCurrentIndex(4)
        page.video.first.setText("12")
        page.video.last.setText("12")
        assert page.video.selected_range().start_s == 2.0
        output = tmp_path / "video"
        router.dispatch("/simulation/video/export", {
            "output": str(output), "range": "time", "from": "0", "to": "1",
            "speed": 165, "fps": 5, "width": 320, "height": 240,
        })
        with pytest.raises(RuntimeError, match="already running"):
            page.start_check()
        with pytest.raises(RuntimeError, match="video export is still running"):
            page.video.open_export(str(output))
        deadline = time.monotonic() + 15
        while page.video.exported is None and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        assert page.video.exported is not None, page.video.status.text()
        assert router.dispatch("/simulation/video/state", {})["video"]["video_status"] == (
            "unavailable"
        )
        assert router.dispatch("/simulation/video/reopen", {"path": str(output)})[
            "video"
        ]["export"] == str(page.video.exported.directory)
        page.set_language("zh")
        assert "不可用" in page.video.status.text()
        page.set_language("en")
        assert "unavailable" in page.video.status.text()
        assert page.result is not None and page.result.report == result.report
    finally:
        assert page.shutdown(1000)
        page.close()
