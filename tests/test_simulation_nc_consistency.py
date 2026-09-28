"""B09/B16: generated NC, pure rotary moves and forbidden unknown semantics."""

from __future__ import annotations

import hashlib
import math
from dataclasses import replace

import pytest

pytest.importorskip("fcl")

from five_axis_slicer.kinematics.xyzac import MachineAxisSample, MachineAxisTrajectory
from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.manufacturing.resources import NozzleProfile
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from five_axis_slicer.postprocessing.indexed_tube import postprocess_indexed_gcode
from five_axis_slicer.simulation.contracts import SceneAsset, SceneInstance, SimulationScene
from five_axis_slicer.simulation.geometry import CollisionGeometry
from five_axis_slicer.simulation.nc_consistency import check_generated_nc
from five_axis_slicer.simulation.service import SimulationSegment, SimulationService
from five_axis_slicer.simulation.source import generated_source


def _fixture():
    profile = GENERIC_XYZAC_REFERENCE
    points = tuple(ToolpathPoint(
        f"p{index}", (0, 0, 0), (1, 0, 0), (0, 0, -1), "op", "stage", "layer", "region",
        kind, feedrate_mm_min=60,
    ) for index, kind in ((1, "approach"), (2, "travel")))
    path = GeneratedToolpath("path", "op", points=points)
    trajectory = MachineAxisTrajectory("axes", profile.profile_id, path.toolpath_id, (
        MachineAxisSample("p1", 1, {"X": 0, "Y": 0, "Z": 0, "A": 0, "C": 0}),
        MachineAxisSample("p2", 2, {"X": 0, "Y": 0, "Z": 0, "A": 0, "C": math.pi / 2}),
    ))
    nozzle = NozzleProfile("n", "n", 0.4, 1.75, "M6", length_mm=2)
    asset = SceneAsset("a", "analytic.stl", "a" * 64, "stl", "mm", "visual")
    scene = SimulationScene("scene", profile.profile_id, (asset,), tuple(
        SceneInstance(name, name, role, link, "a", "a", name,
                      RigidTransform.from_translation((x, 0, 0), source_frame=name,
                                                      target_frame=link), "calibrated")
        for name, role, link, x in (
            ("tool", "tool", "tool", 0), ("fixture", "fixture", "machine", 50)
        )
    ), T_tool_from_tcp=RigidTransform.from_translation(
        (0, 0, 0), source_frame="tcp", target_frame="tool"), tcp_basis="measured")
    source = generated_source(path, trajectory,
                              initial_positions={name: 0 for name in ("X", "Y", "Z", "A", "C")})
    segments = tuple(SimulationSegment(
        source.initial_positions if index == 0 else trajectory.samples[index - 1].joint_positions,
        sample.joint_positions,
    ) for index, sample in enumerate(trajectory.samples))
    result = SimulationService().run(scene, profile, {
        "tool": CollisionGeometry("sphere", (0.5,)),
        "fixture": CollisionGeometry("sphere", (0.5,)),
    }, source, segments)
    nc = postprocess_indexed_gcode(path, trajectory, profile, nozzle)
    return nc, path, trajectory, profile, nozzle, result


def test_pure_rotary_and_nonextruding_motion_are_checked() -> None:
    nc, path, trajectory, profile, nozzle, result = _fixture()
    assert result.report.outcome == "passed"
    checked = check_generated_nc(nc, path, trajectory, profile, nozzle, result)
    assert checked.status == "offline_consistent", checked.issues
    assert checked.time_grade == "geometry_only"
    assert checked.nc_sha256 == hashlib.sha256(nc.encode()).hexdigest()
    modified = replace(result, segments=(result.segments[0],
                                         replace(result.segments[1], end_positions={"C": 0})))
    wrong = check_generated_nc(nc, path, trajectory, profile, nozzle, modified)
    assert wrong.status == "rejected"
    assert "segment_end:1:C" in wrong.issues
    modified_path = replace(path, points=(replace(path.points[0], feedrate_mm_min=61),
                                          path.points[1]))
    stale = check_generated_nc(nc, modified_path, trajectory, profile, nozzle, result)
    assert "toolpath_source_changed" in stale.issues


@pytest.mark.parametrize("mutate", [
    lambda nc: nc.replace("G90", "G91", 1),
    lambda nc: nc.replace("M2", "M98 P1\nM2", 1),
    lambda nc: nc.replace("M2", "G1 X99 F60\nM2", 1),
    lambda nc: nc.replace("C90.000000", "W90.000000", 1),
    lambda nc: nc.replace("C90.000000", "C1.570796", 1),
    lambda nc: nc.replace("M2", "G92 X10\nM2", 1),
])
def test_unsupported_or_unmarked_nc_cannot_pass(mutate) -> None:
    nc, path, trajectory, profile, nozzle, result = _fixture()
    checked = check_generated_nc(mutate(nc), path, trajectory, profile, nozzle, result)
    assert checked.status == "rejected"
    assert not checked.stream_matched
