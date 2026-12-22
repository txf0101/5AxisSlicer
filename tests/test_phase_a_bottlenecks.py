"""Tests for Phase A engineering bottlenecks:
- Planar zig-zag hatch linking, Z-hop travel, and IPW collision check
- Freeform deposition-phase nozzle-body IPW collision check
- SimulationService fast FCL screening mode
- XYZAC cached/fast FK exact equivalence

阶段 A 工程瓶颈回归测试：平面蛇形连线与 Z 抬刀、自由曲面沉积期 IPW 干涉、
快速 FCL 筛查模式，以及 XYZAC 快速正运动学等价性。
"""

from __future__ import annotations

import math

import pytest

from five_axis_slicer.algorithms.planar.region import PlanarRegion, PlanarSliceLayer
from five_axis_slicer.algorithms.planar.zigzag import ZigzagParameters, generate_zigzag_toolpath
from five_axis_slicer.kinematics.xyzac import solve_xyzac_trajectory
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.manufacturing.resources import NozzleProfile
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from five_axis_slicer.postprocessing.freeform_product import _deposition_ipw_issues
from five_axis_slicer.simulation.service import SimulationService
from five_axis_slicer.validation.planar_travel import planar_ipw_collision_issues


def _test_nozzle() -> NozzleProfile:
    return NozzleProfile(
        "test-nozzle",
        "Test Nozzle",
        0.4,
        1.75,
        length_mm=18.0,
        outer_profile_rz_mm=((0.4, 0.0), (2.5, 4.0), (5.0, 12.0)),
    )


def _square_layer(z_mm: float = 0.2, size_mm: float = 12.0) -> tuple[PlanarSliceLayer, ...]:
    outer = (
        (0.0, 0.0, z_mm),
        (size_mm, 0.0, z_mm),
        (size_mm, size_mm, z_mm),
        (0.0, size_mm, z_mm),
        (0.0, 0.0, z_mm),
    )
    region = PlanarRegion("r0", outer, ())
    return (PlanarSliceLayer("layer_0", z_mm, (region,)),)


def test_planar_zigzag_hatch_linking_reduces_travels_and_zhop_lifts():
    layers = _square_layer()
    unlinked = generate_zigzag_toolpath(
        "op-unlinked",
        layers,
        ZigzagParameters(
            line_spacing_mm=1.6,
            bead_width_mm=0.8,
            layer_height_mm=0.2,
            link_adjacent_hatches=False,
            z_hop_mm=1.2,
        ),
    )
    linked = generate_zigzag_toolpath(
        "op-linked",
        layers,
        ZigzagParameters(
            line_spacing_mm=1.6,
            bead_width_mm=0.8,
            layer_height_mm=0.2,
            link_adjacent_hatches=True,
            z_hop_mm=1.2,
        ),
    )

    unlinked_travels = sum(1 for pt in unlinked.points if pt.point_type == "travel")
    linked_travels = sum(1 for pt in linked.points if pt.point_type == "travel")
    assert linked_travels < unlinked_travels
    # Z-hop lifts travel moves above layer Z (0.2 + 1.2 = 1.4 mm).
    assert any(
        pt.point_type == "travel" and pt.position[2] >= 1.39
        for pt in unlinked.points
    )


def _pt(
    point_id: str,
    op_id: str,
    layer_id: str,
    pos: tuple[float, float, float],
    axis: tuple[float, float, float],
    point_type: str,
    feed: float,
    width: float | None = None,
    height: float | None = None,
) -> ToolpathPoint:
    return ToolpathPoint(
        point_id=point_id,
        position=pos,
        tangent=(1.0, 0.0, 0.0),
        nozzle_axis=axis,
        operation_id=op_id,
        stage_id="test",
        layer_id=layer_id,
        region_id="r0",
        point_type=point_type,
        extrusion_role="skin" if point_type == "deposition" else "none",
        feedrate_mm_min=feed,
        bead_width_mm=width,
        layer_height_mm=height,
        material_volume_mm3=0.5 if point_type == "deposition" else 0.0,
    )


def test_planar_ipw_collision_check_passes_valid_and_catches_intrusion():
    nozzle = _test_nozzle()
    valid_tp = generate_zigzag_toolpath(
        "op-valid",
        _square_layer(),
        ZigzagParameters(line_spacing_mm=1.6, bead_width_mm=0.8, layer_height_mm=0.2),
    )
    assert planar_ipw_collision_issues(valid_tp, nozzle) == ()

    pts = (
        _pt("p0", "op-1", "layer_0", (0.0, 0.0, 6.0), (0.0, 0.0, -1.0), "travel", 3000.0),
        _pt("p1", "op-1", "layer_0", (4.0, 0.0, 6.0), (0.0, 0.0, -1.0), "deposition", 1200.0, 0.8, 0.8),
        _pt("p1b", "op-1", "layer_0", (6.0, 0.0, 6.0), (0.0, 0.0, -1.0), "deposition", 1200.0, 0.8, 0.8),
        _pt("p1c", "op-1", "layer_0", (8.0, 0.0, 6.0), (0.0, 0.0, -1.0), "deposition", 1200.0, 0.8, 0.8),
        _pt("p2", "op-1", "layer_1", (2.0, 0.0, 0.2), (0.0, 0.0, -1.0), "travel", 3000.0),
        _pt("p3", "op-1", "layer_1", (2.5, 0.0, 0.2), (0.0, 0.0, -1.0), "deposition", 1200.0, 0.4, 0.2),
    )
    bad_tp = GeneratedToolpath("bad-planar", "op-1", points=pts, events=())
    issues = planar_ipw_collision_issues(bad_tp, nozzle)
    assert any("ipw" in issue.code and issue.code.startswith("planar.") for issue in issues)


def test_freeform_deposition_ipw_issues_detects_nozzle_body_collision():
    nozzle = _test_nozzle()
    pts = (
        _pt("f0", "op-ff", "layer_0", (0.0, 0.0, 5.0), (0.0, 0.0, -1.0), "travel", 3000.0),
        _pt("f1", "op-ff", "layer_0", (5.0, 0.0, 5.0), (0.0, 0.0, -1.0), "deposition", 1200.0, 0.8, 0.8),
        _pt("f1b", "op-ff", "layer_0", (7.0, 0.0, 5.0), (0.0, 0.0, -1.0), "deposition", 1200.0, 0.8, 0.8),
        _pt("f1c", "op-ff", "layer_0", (9.0, 0.0, 5.0), (0.0, 0.0, -1.0), "deposition", 1200.0, 0.8, 0.8),
        _pt("f2", "op-ff", "layer_1", (2.5, 0.0, 0.5), (0.0, 0.0, -1.0), "travel", 3000.0),
        _pt("f3", "op-ff", "layer_1", (3.0, 0.0, 0.5), (0.0, 0.0, -1.0), "deposition", 1200.0, 0.4, 0.2),
    )
    bad_tp = GeneratedToolpath("bad-freeform", "op-ff", points=pts, events=())
    issues = _deposition_ipw_issues(bad_tp, nozzle, None, None, None)
    assert any("ipw" in issue.code and issue.code.startswith("freeform.") for issue in issues)


def test_simulation_service_fast_screening_flags_mode():
    svc = SimulationService.fast_screening()
    assert svc.fast_fcl is True
    assert svc.max_queries_per_pair <= 256
    assert svc.minimum_u_span >= 0.02


def test_xyzac_fast_fk_matches_exact_profile_fk():
    machine = own_ac_profile()
    nozzle = _test_nozzle()
    pts = []
    for idx in range(12):
        angle = math.radians(idx * 15.0)
        tilt = math.radians(20.0)
        axis = (
            math.sin(tilt) * math.cos(angle),
            math.sin(tilt) * math.sin(angle),
            -math.cos(tilt),
        )
        pts.append(
            _pt(
                f"pt_{idx}",
                "op-ik",
                "layer_0",
                (10.0 * math.cos(angle), 10.0 * math.sin(angle), 5.0 + 0.2 * idx),
                axis,
                "travel" if idx == 0 else "deposition",
                1200.0,
                0.4 if idx > 0 else None,
                0.2 if idx > 0 else None,
            )
        )
    tp = GeneratedToolpath("xyzac-equiv", "op-ik", points=tuple(pts), events=())
    traj = solve_xyzac_trajectory(tp, machine, tool_length_mm=nozzle.length_mm or 0.0)
    assert not traj.has_errors
    assert len(traj.samples) == len(pts)
    for pt, sample in zip(pts, traj.samples):
        fk = machine.forward_kinematics(sample.joint_positions)
        fk_tool = fk[machine.tool_link_id]
        fk_wp = fk[machine.workpiece_link_id]
        tip_machine = fk_tool.transform_point((0.0, 0.0, -(nozzle.length_mm or 0.0)))
        tip_wp = fk_wp.inverse().transform_point(tip_machine)
        assert math.dist(tip_wp, pt.position) == pytest.approx(0.0, abs=1e-6)
