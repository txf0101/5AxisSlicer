"""B13-B16 analytic corrections and the nominal illustrative qualification."""

from __future__ import annotations

from dataclasses import replace

import json
import hashlib

import pytest

pytest.importorskip("fcl")

from five_axis_slicer.kinematics.xyzac import MachineAxisSample, MachineAxisTrajectory
from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.manufacturing.resources import NozzleProfile
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from five_axis_slicer.simulation.acceptance import accept_repair
from five_axis_slicer.simulation.contracts import (
    SceneAsset, SceneInstance, SimulationScene, SimulationSource, SourceLocation,
)
from five_axis_slicer.simulation.corrections import (
    air_travel_candidates, operation_order_candidates, placement_candidates,
    posture_candidates,
)
from five_axis_slicer.simulation.geometry import CollisionGeometry
from five_axis_slicer.simulation.illustrative import (
    IllustrativeDimensions, create_illustrative_job,
)
from five_axis_slicer.simulation.job_io import SimulationJobInput, load_job, save_job
from five_axis_slicer.simulation.material import DepositStep
from five_axis_slicer.simulation.service import SimulationSegment, SimulationService
from five_axis_slicer.simulation.source import generated_source


def _q(x: float, z: float = 10.0) -> dict[str, float]:
    return {"X": float(x), "Y": 0.0, "Z": float(z), "A": 0.0, "C": 0.0}


def _job(obstacle_radius: float = 0.5):
    profile = GENERIC_XYZAC_REFERENCE
    asset = SceneAsset("analytic", "analytic.stl", "a" * 64, "stl", "mm", "visual")
    scene = SimulationScene(
        "analytic", profile.profile_id, (asset,), (
            SceneInstance("tool", "tool", "tool", "tool", "analytic", "analytic", "tool",
                          RigidTransform.identity("tool"), "calibrated"),
            SceneInstance("obstacle", "obstacle", "fixture", "machine", "analytic",
                          "analytic", "obstacle",
                          RigidTransform.from_translation((5, 0, 10),
                                                          source_frame="obstacle",
                                                          target_frame="machine"),
                          "calibrated"),
        ),
        T_tool_from_tcp=RigidTransform.from_translation(
            (0, 0, 0), source_frame="tcp", target_frame="tool"
        ), tcp_basis="measured",
    )
    points = tuple(ToolpathPoint(
        f"p{i}", (x, 0.0, 10.0), (1.0, 0.0, 0.0), (0.0, 0.0, -1.0),
        "op", "stage", "layer", "region", "travel", feedrate_mm_min=60.0,
    ) for i, x in enumerate((0.0, 10.0)))
    toolpath = GeneratedToolpath("path", "op", points=points)
    trajectory = MachineAxisTrajectory(
        "trajectory", profile.profile_id, toolpath.toolpath_id,
        (MachineAxisSample("p0", 0.0, _q(0)), MachineAxisSample("p1", 10.0, _q(10))),
    )
    source = generated_source(toolpath, trajectory, initial_positions=_q(0))
    segments = (SimulationSegment(_q(0), _q(0)),
                SimulationSegment(_q(0), _q(10)))
    job = SimulationJobInput(scene, profile, source, segments,
                             {"tool": CollisionGeometry("sphere", (0.5,)),
                              "obstacle": CollisionGeometry("sphere", (obstacle_radius,))},
                             (), ())
    nozzle = NozzleProfile("n", "n", 0.4, 1.75, interface="M6", length_mm=2,
                           outer_profile_rz_mm=((0.2, 0), (1.0, 2)))
    return job, toolpath, trajectory, nozzle


def test_illustrative_assets_reopen_and_clear_result_stays_unqualified(tmp_path) -> None:
    source = SimulationSource("generated_toolpath", "b" * 64, "geometry_only",
                              initial_positions=_q(250, 20))
    path = tmp_path / "quick.json"
    create_illustrative_job(
        path, source, (SimulationSegment(_q(250, 20), _q(255, 20)),),
        dimensions=IllustrativeDimensions(nozzle_radius_mm=0.7),
    )
    job = load_job(path)
    assert not job.asset_issues
    result = SimulationService().run(job.scene, job.profile, job.geometries,
                                     job.source, job.segments)
    assert result.report.outcome == "indeterminate"
    assert "tcp_default_unmeasured" in result.report.unknown_items
    assert "machine_registration_nominal_unverified" in result.report.unknown_items
    assert '"nozzle_radius_mm": 0.7' in path.with_suffix(".illustrative.json").read_text()
    with_model = tmp_path / "quick_with_model.json"
    model = tmp_path / "quick_illustrative_nozzle.stl"
    create_illustrative_job(with_model, source,
                            (SimulationSegment(_q(250, 20), _q(255, 20)),),
                            workpiece_stl=model)
    loaded = load_job(with_model)
    assert "workpiece_model" in loaded.geometries
    assert loaded.geometries["workpiece_model"].watertight
    model.write_text(model.read_text(encoding="ascii") + "\n", encoding="ascii")
    assert load_job(with_model).asset_issues


def test_air_route_whole_path_and_no_solution(tmp_path) -> None:
    job, path, trajectory, nozzle = _job()
    assert SimulationService().run(job.scene, job.profile, job.geometries,
                                   job.source, job.segments).report.outcome == "collision"
    search = air_travel_candidates(job, 1, lifts_mm=(5,), detours_mm=(0,))
    assert search.attempted == 1 and len(search.candidates) == 1, search.reasons
    proposal = search.candidates[0]
    assert proposal.geometrically_clear
    assert proposal.job.segments[0] == job.segments[0]
    with pytest.raises(ValueError, match="retract/prime length"):
        accept_repair(proposal, job, path, trajectory, nozzle, tmp_path / "no_retract")
    accepted = accept_repair(proposal, job, path, trajectory, nozzle, tmp_path,
                             retract_length_mm=0.8)
    assert accepted.nc_consistency.status == "offline_consistent"
    assert accepted.simulation.report.outcome == "passed"
    assert (accepted.directory / "repair_manifest.json").exists()
    manifest = json.loads((accepted.directory / "repair_manifest.json").read_text())
    assert manifest["offline_check_passed"] and not manifest["release_passed"]
    with pytest.raises(ValueError, match="NC readback"):
        accept_repair(proposal, job, path, trajectory, nozzle, tmp_path / "bad",
                      retract_length_mm=0.8,
                      nc_transform=lambda text: text.replace("G90", "G91", 1))
    assert not (tmp_path / "bad" / "current.json").exists()
    blocked, *_ = _job(obstacle_radius=20)
    no_route = air_travel_candidates(blocked, 1, lifts_mm=(5,), detours_mm=(0,))
    assert no_route.attempted == 1 and not no_route.candidates
    assert no_route.reasons


def test_air_corridor_needs_lateral_detour() -> None:
    job, *_ = _job()
    job = replace(job, geometries=job.geometries | {
        "obstacle": CollisionGeometry("box", (2, 4, 30)),
    })
    direct_lift = air_travel_candidates(job, 1, lifts_mm=(5,), detours_mm=(0,))
    assert not direct_lift.candidates
    around = air_travel_candidates(job, 1, lifts_mm=(5,), detours_mm=(15,))
    assert len(around.candidates) == 1, around.reasons
    assert around.candidates[0].geometrically_clear


def test_accept_rebuilds_tip_for_nonzero_tool_length(tmp_path) -> None:
    job, path, trajectory, nozzle = _job()
    path = replace(path, points=tuple(replace(point, position=(point.position[0], 0.0, 8.0))
                                     for point in path.points))
    trajectory = replace(trajectory, tool_length_mm=2.0)
    job = replace(job, source=generated_source(
        path, trajectory, initial_positions=job.source.initial_positions
    ))
    proposal = air_travel_candidates(job, 1, lifts_mm=(5.0,), detours_mm=(0.0,)).candidates[0]
    accepted = accept_repair(proposal, job, path, trajectory, nozzle, tmp_path,
                             retract_length_mm=0.8)
    assert accepted.nc_consistency.status == "offline_consistent"
    assert all(point.position[2] == pytest.approx(8.0) for point in accepted.toolpath.points[:1])
    changed = replace(path, points=(replace(path.points[0], position=(0.0, 0.0, 9.0)),
                                    *path.points[1:]))
    with pytest.raises(ValueError, match="hash changed"):
        accept_repair(proposal, job, changed, trajectory, nozzle, tmp_path / "changed",
                      retract_length_mm=0.8)


def test_posture_bounds_and_placement_axis_limit() -> None:
    job, *_ = _job()
    search = posture_candidates(job, angular_tolerance_rad=0.05,
                                offsets_rad=(0.0, 0.1))
    assert search.attempted >= 1
    assert not search.candidates  # fixture still blocks every bounded path
    with pytest.raises(ValueError, match="posture tolerance"):
        posture_candidates(job, angular_tolerance_rad=-0.1)
    fixture = SceneInstance(
        "part", "part", "workpiece", "c_table", "analytic", "analytic", "part",
        RigidTransform.from_translation((0, 0, 0), source_frame="part",
                                        target_frame="c_table"), "calibrated",
    )
    scene = replace(job.scene, instances=job.scene.instances + (fixture,))
    placed = replace(job, scene=scene,
                     geometries=job.geometries | {"part": CollisionGeometry("sphere", (0.5,))})
    result = placement_candidates(placed, shifts_mm=((600, 0, 0),))
    assert not result.candidates and "axis limit" in result.reasons[0]
    moved = placement_candidates(placed, shifts_mm=((10, 0, 0),))
    assert len(moved.candidates) == 1, moved.reasons
    assert moved.candidates[0].geometrically_clear


def test_posture_graph_recovers_from_greedy_dead_end() -> None:
    job, *_ = _job()
    obstacle = replace(
        job.scene.instances[1],
        T_link_from_part=RigidTransform.from_translation(
            (258, 0, 10), source_frame="obstacle", target_frame="machine"
        ),
    )
    job = replace(
        job, scene=replace(job.scene, instances=(job.scene.instances[0], obstacle)),
        geometries={"tool": CollisionGeometry("sphere", (0.1,)),
                    "obstacle": CollisionGeometry("sphere", (0.15,))},
        source=replace(job.source, initial_positions=_q(250)),
        segments=(SimulationSegment(_q(250), _q(255)),
                  SimulationSegment(_q(255), _q(260))),
    )
    search = posture_candidates(job, angular_tolerance_rad=0.3,
                                offsets_rad=(0.0, 0.2))
    assert search.comparison["original"] == "collision"
    assert search.comparison["greedy"] == "no_feasible_edge"
    assert search.comparison["graph"] == "candidate", search.reasons
    assert search.candidates and search.candidates[0].geometrically_clear
    assert search.candidates[0].job.segments[0].end_positions["C"] == pytest.approx(0.2)


def test_operation_reorder_rejects_unsupported_first_layer() -> None:
    job, *_ = _job()
    segments = (
        SimulationSegment(_q(0, 0), _q(1, 0), "extrude"),
        SimulationSegment(_q(1, 0), _q(1, 1), "travel"),
        SimulationSegment(_q(1, 1), _q(2, 1), "extrude"),
    )
    deposits = (
        DepositStep(0, (0, 0, 0), (1, 0, 0), "c_table", "base", "extrude", 0.4, 0.4, 0.4),
        None,
        DepositStep(2, (1, 0, 1), (2, 0, 1), "c_table", "upper", "extrude", 0.4, 0.4, 0.4),
    )
    source = replace(job.source, initial_positions=_q(0, 0), locations=(
        SourceLocation(0, "base"), SourceLocation(1, "base"), SourceLocation(2, "upper"),
    ))
    ordered = replace(job, source=source, segments=segments, deposit_steps=deposits)
    search = operation_order_candidates(ordered, dependencies={})
    assert search.attempted == 1 and not search.candidates
    assert "unsupported deposited prefix" in search.reasons[0]


def test_operation_reorder_inserts_checked_connections() -> None:
    job, *_ = _job()
    far = replace(
        job.scene.instances[1],
        T_link_from_part=RigidTransform.from_translation(
            (100, 0, 10), source_frame="obstacle", target_frame="machine"
        ),
    )
    segments = (SimulationSegment(_q(0), _q(1)),
                SimulationSegment(_q(1), _q(2)))
    source = replace(job.source, locations=(SourceLocation(0, "first"),
                                             SourceLocation(1, "second")))
    ordered = replace(job, scene=replace(job.scene, instances=(job.scene.instances[0], far)),
                      source=source, segments=segments)
    search = operation_order_candidates(ordered, dependencies={})
    assert search.attempted == 1 and len(search.candidates) == 1, search.reasons
    candidate = search.candidates[0]
    assert candidate.origin_segment_indices == (None, 1, None, 0)
    assert candidate.geometrically_clear


def test_cli_propose_accept_and_illustrative_share_saved_job(tmp_path, capsys) -> None:
    from five_axis_slicer.simulation.cli import main
    from five_axis_slicer.simulation.illustrative import _stl_box_or_cylinder

    job, path, trajectory, nozzle = _job()
    asset_path = tmp_path / "analytic.stl"
    data = _stl_box_or_cylinder("analytic", "box", (1, 1, 1))
    asset_path.write_bytes(data)
    scene = replace(job.scene, assets=(replace(
        job.scene.assets[0], path=str(asset_path),
        sha256=hashlib.sha256(data).hexdigest(),
    ),))
    job = replace(job, scene=scene)
    job_path = tmp_path / "source_job.json"
    save_job(job_path, job)
    for name, payload in (("toolpath.json", path.to_json()),
                          ("trajectory.json", trajectory.to_json()),
                          ("nozzle.json", nozzle.to_json())):
        (tmp_path / name).write_text(json.dumps(payload), encoding="utf-8")
    proposals = tmp_path / "proposals"
    assert main(["propose", str(job_path), "--kind", "air", "--segment-index", "1",
                 "--output", str(proposals)]) == 0
    assert json.loads((proposals / "repair_proposals.json").read_text(encoding="utf-8"))[
        "candidates"
    ]
    result_dir = tmp_path / "accepted"
    assert main([
        "accept", str(proposals), "--index", "0", "--original-job", str(job_path),
        "--toolpath", str(tmp_path / "toolpath.json"),
        "--trajectory", str(tmp_path / "trajectory.json"),
        "--nozzle", str(tmp_path / "nozzle.json"), "--retract-mm", "0.8",
        "--output", str(result_dir),
    ]) == 0
    assert (result_dir / "current.json").exists()
    candidate_path = proposals / "candidate_0.json"
    tampered = json.loads(candidate_path.read_text(encoding="utf-8"))
    tampered["segments"][0]["event_type"] = "extrude"
    candidate_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="saved proposal input changed"):
        main([
            "accept", str(proposals), "--index", "0", "--original-job", str(job_path),
            "--toolpath", str(tmp_path / "toolpath.json"),
            "--trajectory", str(tmp_path / "trajectory.json"),
            "--nozzle", str(tmp_path / "nozzle.json"), "--retract-mm", "0.8",
            "--output", str(tmp_path / "tampered"),
        ])
    quick = tmp_path / "cli_illustrative.json"
    assert main(["illustrative", str(job_path), "--output", str(quick)]) == 0
    assert load_job(quick).scene.setup_basis == "nominal_unverified"
    capsys.readouterr()
