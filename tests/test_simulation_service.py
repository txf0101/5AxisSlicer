"""Domain service, replay and report qualification without a Qt dependency."""

from __future__ import annotations

from dataclasses import replace
import hashlib
import time

import pytest

pytest.importorskip("fcl")

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.simulation.contracts import (
    ContactRule, SceneAsset, SceneInstance, SimulationScene, SimulationSource,
)
from five_axis_slicer.simulation.geometry import CollisionGeometry
from five_axis_slicer.simulation.persistence import load_result, save_result
from five_axis_slicer.simulation.job_io import SimulationJobInput, save_job
from five_axis_slicer.simulation.material import DepositStep
from five_axis_slicer.simulation.service import (
    ReplayCursor, SimulationJobOwner, SimulationSegment, SimulationService,
)


def _input(obstacle_x: float = 40):
    profile = GENERIC_XYZAC_REFERENCE
    asset = SceneAsset("fixture", "analytic.stl", "a" * 64, "stl", "mm", "visual")
    scene = SimulationScene(
        "scene", profile.profile_id, (asset,),
        tuple(SceneInstance(
            name, name, role, link, "fixture", "fixture", name,
            RigidTransform.from_translation((x, 0, 0),
                                            source_frame=name, target_frame=link),
            "calibrated",
        ) for name, role, link, x in (
            ("tool_body", "tool", "tool", 0),
            ("fixture_body", "fixture", "machine", obstacle_x),
        )),
        T_tool_from_tcp=RigidTransform.from_translation(
            (0, 0, 0), source_frame="tcp", target_frame="tool"
        ),
        tcp_basis="measured",
    )
    source = SimulationSource("generated_toolpath", "b" * 64, "geometry_only")
    segments = (SimulationSegment({"X": 0}, {"X": 10}, nc_line=9),)
    geometry = {name: CollisionGeometry("sphere", (0.5,))
                for name in ("tool_body", "fixture_body")}
    return scene, profile, geometry, source, segments


def test_service_report_replay_and_stale_state() -> None:
    scene, profile, geometry, source, segments = _input()
    owner = SimulationJobOwner()
    result = owner.run(scene, profile, geometry, source, segments)
    assert result.report.outcome == "passed"
    assert result.report.coverage_fraction == 1
    cursor = ReplayCursor(result, profile)
    assert cursor.seek(0.5).tcp_transform.translation[0] == pytest.approx(5)
    cursor.play()
    assert cursor.playing
    cursor.pause()
    assert cursor.step().tcp_transform.translation[0] == pytest.approx(10)
    assert owner.state(scene, profile, source, segments) == "ready"
    changed_geometry = geometry | {"tool_body": CollisionGeometry("sphere", (0.6,))}
    assert owner.state(scene, profile, source, segments,
                       geometries=changed_geometry) == "stale"
    assert owner.state(scene, profile, source, segments, clearance_mm=0.2) == "stale"
    assert owner.state(scene, profile, source, (
        SimulationSegment({"X": 0}, {"X": 9}),
    )) == "stale"


def test_collision_or_cancelled_check_never_publishes_pass() -> None:
    scene, profile, geometry, source, segments = _input(obstacle_x=5)
    service = SimulationService()
    result = service.run(scene, profile, geometry, source, segments)
    assert result.report.outcome == "collision"
    assert result.report.collision_events == 1
    assert result.report.events[0].nc_line == 9
    cancelled = service.run(scene, profile, geometry, source, segments,
                            cancel=lambda: True)
    assert cancelled.report.job_status == "cancelled"
    assert cancelled.report.outcome == "incomplete"


def test_required_clearance_violation_is_separate_from_hard_collision() -> None:
    scene, profile, geometry, source, _ = _input(obstacle_x=1.5)
    result = SimulationService().run(
        scene, profile, geometry, source,
        (SimulationSegment({"X": 0}, {"X": 0}),), clearance_mm=1,
    )
    assert result.report.outcome == "clearance_violation"
    assert result.report.collision_events == 0
    assert result.report.clearance_events == 1
    assert result.report.events[0].minimum_clearance_mm == pytest.approx(0.5)


def test_nominal_machine_and_missing_geometry_are_not_qualified() -> None:
    scene, profile, geometry, source, segments = _input()
    nominal = replace(scene, tcp_basis="default_unmeasured", T_tool_from_tcp=None)
    result = SimulationService().run(nominal, profile, geometry, source, segments)
    assert result.report.outcome == "indeterminate"
    assert "tcp_default_unmeasured" in result.report.unknown_items
    visual = replace(scene, tcp_basis="visually_set")
    visual_result = SimulationService().run(visual, profile, geometry, source, segments)
    assert visual_result.report.outcome == "indeterminate"
    assert "tcp_visually_set" in visual_result.report.unknown_items
    missing = SimulationService().run(scene, profile, {}, source, segments)
    assert missing.report.outcome == "indeterminate"
    assert missing.report.coverage_fraction == 0
    assert "geometry_missing:tool_body" in missing.report.unknown_items


def test_material_contact_rule_can_name_generated_material() -> None:
    scene, *_ = _input()
    rule = ContactRule("tool_body", "deposited_material", 0, True,
                       "local tip contact", "extrude", "tool_body")
    assert replace(scene, contact_rules=(rule,)).contact_rules == (rule,)


def test_events_split_at_layer_and_motion_type_boundaries() -> None:
    scene, profile, geometry, source, _ = _input(obstacle_x=0)
    segments = tuple(SimulationSegment({'X': 0}, {'X': 0}, event, nc_line=i+10)
                     for i, event in enumerate(('extrude', 'extrude', 'travel')))
    steps = tuple(DepositStep(i, (0,0,0), (0,0,0), 'c_table', layer,
                             segment.event_type, 0, 0.5, 0.2)
                  for i, (layer, segment) in enumerate(zip(('L0', 'L1', 'L1'), segments)))
    result = SimulationService().run(scene, profile, geometry, source, segments,
                                     deposit_steps=steps)
    assert result.report.collision_events == 3
    assert [(e.segment_index, e.end_segment_index, e.nc_line)
            for e in result.report.events] == [(0,0,10), (1,1,11), (2,2,12)]
    same_layer = tuple(replace(step, layer_id='L0') for step in steps)
    again = SimulationService().run(scene, profile, geometry, source, segments,
                                    deposit_steps=same_layer)
    assert again.report.collision_events == 2
    assert [(e.segment_index, e.end_segment_index) for e in again.report.events] == [(0,1), (2,2)]


def test_progress_cancellation_retains_previous_owner_result() -> None:
    scene, profile, geometry, source, segments = _input()
    owner = SimulationJobOwner()
    previous = owner.run(scene, profile, geometry, source, segments)
    observed = []

    def progress(checked, total):
        observed.append((checked, total))
        if checked == 1:
            owner.cancel()

    cancelled = owner.run(scene, profile, geometry, source, segments * 3, progress=progress)
    assert cancelled.report.job_status == 'cancelled'
    assert cancelled.report.checked_intervals == 1
    assert observed == [(0,3), (1,3), (1,3)]
    assert owner.current is previous
    finished = []
    again = owner.run(scene, profile, geometry, source, segments,
                      progress=lambda checked, total: finished.append((checked,total)))
    assert again.report.outcome == 'passed'
    assert finished == [(0,1), (1,1)]


def test_generated_nozzle_qualifications_survive_job_reload(tmp_path) -> None:
    from five_axis_slicer.simulation.job_io import load_job

    scene, profile, geometry, source, segments = _input()
    qualifications = ("nozzle_orifice_solid_proxy", "nozzle_profile_unmeasured",
                      "selected_nozzle_envelope_missing")
    source = replace(source, unresolved=qualifications)
    path = tmp_path / "qualified_job.json"
    save_job(path, SimulationJobInput(scene, profile, source, segments, geometry, (), ()))
    reopened = load_job(path)
    result = SimulationService().run(
        reopened.scene, reopened.profile, reopened.geometries, reopened.source,
        reopened.segments,
    )
    assert result.report.outcome == "indeterminate"
    assert set(qualifications).issubset(result.report.unknown_items)


def test_material_is_added_incrementally_and_later_travel_hits_history() -> None:
    scene, profile, geometry, source, _ = _input(obstacle_x=40)
    scene = replace(scene, contact_rules=(ContactRule(
        "tool_body", "deposited_material", 0, True,
        "current bead at nozzle tip", "extrude", "tool_body"
    ),))
    segments = (
        SimulationSegment({"X": 0}, {"X": 4}, event_type="extrude"),
        SimulationSegment({"X": 4}, {"X": 0}, event_type="travel"),
    )
    deposit = DepositStep(0, (0, 0, 0), (4, 0, 0), "c_table", "layer_1",
                          "extrude", 4, 1, 0.4)
    result = SimulationService().run(
        scene, profile, geometry, source, segments,
        deposit_steps=(deposit, None),
    )
    assert result.material_count == 4
    assert result.report.outcome == "collision"
    assert any(event.segment_index == 1 and event.second_instance_id.startswith("bead:")
               for event in result.report.events)
    cursor = ReplayCursor(result, profile)
    cursor.seek(0.5)
    first_half = cursor.material_at_position()
    assert len(first_half) == 2
    cursor.seek(1)
    assert len(cursor.material_at_position()) == 4
    cursor.seek(0.5)
    assert cursor.material_at_position() == first_half


def test_hot_block_is_not_covered_by_tip_material_exception() -> None:
    scene, profile, geometry, source, _ = _input(obstacle_x=40)
    hot_block = SceneInstance(
        "hot_block", "hot_block", "tool", "tool", "fixture", "fixture", "hot_block",
        RigidTransform.from_translation((0, 0, 0.8),
                                        source_frame="hot_block", target_frame="tool"),
        "calibrated",
    )
    scene = replace(scene, instances=scene.instances + (hot_block,), contact_rules=(
        ContactRule("tool_body", "deposited_material", 0, True,
                    "current bead at nozzle tip", "extrude", "tool_body"),
    ))
    geometry = geometry | {"hot_block": CollisionGeometry("sphere", (0.7,))}
    segments = (SimulationSegment({"X": 0}, {"X": 2}, event_type="extrude"),)
    deposit = DepositStep(0, (0, 0, 0), (2, 0, 0), "c_table", "layer_1",
                          "extrude", 2, 1, 0.4)
    result = SimulationService().run(
        scene, profile, geometry, source, segments, deposit_steps=(deposit,)
    )
    assert result.report.outcome == "collision"
    assert any(event.first_instance_id == "hot_block" for event in result.report.events)


def test_bundle_reopen_and_hash_change_is_rejected(tmp_path) -> None:
    scene, profile, geometry, source, segments = _input()
    result = SimulationService().run(scene, profile, geometry, source, segments)
    bundle = save_result(tmp_path, result, profile, geometry)
    reopened, machine, shapes = load_result(tmp_path)
    assert reopened.report == result.report
    assert machine.profile_id == profile.profile_id
    assert shapes == geometry
    (bundle / "simulation_report.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="file changed"):
        load_result(tmp_path)


def test_qt_page_uses_same_service_and_marks_setting_change_stale(tmp_path,
                                                               monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PyQt5.QtWidgets import QApplication
    from five_axis_slicer.automation_routes import AutomationRouter
    from five_axis_slicer.simulation.page import SimulationPage

    app = QApplication.instance() or QApplication([])
    scene, profile, geometry, source, segments = _input()
    asset_file = tmp_path / "fixture.stl"
    asset_file.write_bytes(b"analytic")
    asset = replace(scene.assets[0], path=str(asset_file),
                    sha256=hashlib.sha256(b"analytic").hexdigest())
    scene = replace(scene, assets=(asset,))
    job = SimulationJobInput(scene, profile, source, segments, geometry, (), ())
    path = tmp_path / "simulation_job.json"
    save_job(path, job)
    page = SimulationPage(enable_vtk=False)
    class Host:
        simulation_page = page

        def open_simulation_page(self):
            return page

    router = AutomationRouter(Host())
    try:
        router.dispatch("/simulation/open", {"path": str(path)})
        router.dispatch("/simulation/run", {})
        deadline = time.monotonic() + 10
        while page.state_json()["running"] and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        assert page.result is not None
        assert page.result.report.outcome == "passed"
        router.dispatch("/simulation/seek", {"position": 0.5})
        assert page.cursor is not None and page.cursor.position == 0.5
        router.dispatch("/simulation/clearance", {"clearance_mm": 0.2})
        assert router.dispatch("/simulation/state", {})["simulation"]["stale"]
        assert router.dispatch("/simulation/report", {})["report"]["outcome"] == "passed"
        assert (tmp_path / "simulation_results" / "current.json").exists()
        router.dispatch("/simulation/propose", {"kind": "air", "segment_index": 0})
        deadline = time.monotonic() + 10
        while router.dispatch("/simulation/candidates", {})["running"] and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        assert router.dispatch("/simulation/candidates", {})["candidates"]
        illustrative = tmp_path / "illustrative_job.json"
        router.dispatch("/simulation/illustrative", {"output": str(illustrative)})
        assert page.job is not None and page.job.scene.setup_basis == "nominal_unverified"
        assert illustrative.exists()
        assert page.cursor is None and page.result is None
        assert page.slider.maximum() == page.slider.value() == 0
        assert page.position_label.text() == "路径 0"
        assert page.play_button.text() == "播放"
    finally:
        assert page.shutdown(1000)
        page.close()


def test_script_cli_uses_same_result_bundle(tmp_path, capsys) -> None:
    from five_axis_slicer.simulation.cli import main

    scene, profile, geometry, source, segments = _input()
    asset_file = tmp_path / "fixture.stl"
    asset_file.write_bytes(b"analytic")
    scene = replace(scene, assets=(replace(
        scene.assets[0], path=str(asset_file),
        sha256=hashlib.sha256(b"analytic").hexdigest(),
    ),))
    job = SimulationJobInput(scene, profile, source, segments, geometry, (), ())
    path = tmp_path / "job.json"
    save_job(path, job)
    output = tmp_path / "result"
    assert main(["run", str(path), "--output", str(output)]) == 0
    assert load_result(output)[0].report.outcome == "passed"
    assert main(["inspect", str(output)]) == 0
