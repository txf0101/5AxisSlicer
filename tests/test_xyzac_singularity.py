"""Tests for XYZAC rotary singularity cone smoothing and rotary-step subdivision."""

from __future__ import annotations

from dataclasses import replace
import math

import pytest

from five_axis_slicer.kinematics import (
    SingularityMitigationConfig,
    solve_xyzac_trajectory,
    solve_xyzac_trajectory_with_singularity_mitigation,
)
from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import generic_xyzac_reference_profile
from five_axis_slicer.manufacturing.toolpath import (
    GeneratedToolpath,
    ToolpathEvent,
    ToolpathPoint,
)


def _unit(v: tuple[float, float, float]) -> tuple[float, float, float]:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    return (v[0] / n, v[1] / n, v[2] / n)


def _pt(
    point_id: str,
    position: tuple[float, float, float],
    nozzle_axis: tuple[float, float, float],
    *,
    point_type: str = "deposition",
    material_volume_mm3: float = 0.25,
    feedrate_mm_min: float = 1800.0,
) -> ToolpathPoint:
    return ToolpathPoint(
        point_id=point_id,
        position=position,
        tangent=(1.0, 0.0, 0.0),
        nozzle_axis=_unit(nozzle_axis),
        operation_id="op-1",
        stage_id="stage-0",
        layer_id="layer-0",
        region_id="region-0",
        point_type=point_type,
        extrusion_role="thin_wall" if point_type == "deposition" else "none",
        feedrate_mm_min=feedrate_mm_min,
        bead_width_mm=0.4,
        layer_height_mm=0.2,
        material_volume_mm3=material_volume_mm3 if point_type == "deposition" else 0.0,
    )


def _centered_profile(*, one_sided_a: bool = False):
    profile = generic_xyzac_reference_profile()
    joints = []
    for j in profile.joints:
        if j.joint_id in ("X", "Y"):
            joints.append(replace(j, soft_limit_min=-250.0, soft_limit_max=250.0))
        elif j.joint_id == "A" and one_sided_a:
            joints.append(replace(j, soft_limit_min=0.0))
        else:
            joints.append(j)
    return replace(profile, joints=tuple(joints))


def _make_near_pole_grazing_toolpath(
    count: int = 21,
    *,
    lateral_tilt_deg: float = 0.5,
    span_tilt_deg: float = 12.0,
) -> GeneratedToolpath:
    """Build a deposition path whose nozzle axis grazes near the A=0 pole."""
    points: list[ToolpathPoint] = []
    tan_lat = math.tan(math.radians(lateral_tilt_deg))
    tan_span = math.tan(math.radians(span_tilt_deg))
    for i in range(count):
        u = -1.0 + 2.0 * i / (count - 1)
        nx = u * tan_span
        ny = tan_lat
        nz = -1.0
        points.append(
            _pt(
                f"p{i:03d}",
                (u * 20.0, 0.0, 25.0),
                (nx, ny, nz),
                point_type="deposition" if i > 0 else "travel",
                material_volume_mm3=0.25 if i > 0 else 0.0,
            )
        )
    events = (
        ToolpathEvent("ev-start", "start", "op-1", "stage-0", context={"sequence_index": 0}),
        ToolpathEvent("ev-mid", "mid", "op-1", "stage-0", context={"sequence_index": count // 2}),
        ToolpathEvent("ev-end", "end", "op-1", "stage-0", context={"sequence_index": count - 1}),
    )
    return GeneratedToolpath("tp-near-pole", "op-1", "build", tuple(points), events)


def _max_c_step_deg(trajectory) -> float:
    return max(
        math.degrees(abs(b.joint_positions["C"] - a.joint_positions["C"]))
        for a, b in zip(trajectory.samples, trajectory.samples[1:])
    )


def _max_rotary_step_deg(trajectory) -> float:
    return max(
        max(
            math.degrees(abs(b.joint_positions["A"] - a.joint_positions["A"])),
            math.degrees(abs(b.joint_positions["C"] - a.joint_positions["C"])),
        )
        for a, b in zip(trajectory.samples, trajectory.samples[1:])
    )


def test_default_strict_mode_unchanged() -> None:
    profile = _centered_profile()
    tp = _make_near_pole_grazing_toolpath(21)

    baseline = solve_xyzac_trajectory(tp, profile)
    disabled = solve_xyzac_trajectory(
        tp, profile, singularity_mitigation=SingularityMitigationConfig(enabled=False)
    )

    assert len(baseline.samples) == len(disabled.samples) == len(tp.points)
    for left, right in zip(baseline.samples, disabled.samples):
        assert left.joint_positions == right.joint_positions
        assert left.time_s == right.time_s
        assert left.fk_position_error_mm <= 1.0e-4
        assert left.fk_orientation_error_rad <= 1.0e-4


def test_scheme1_cone_smoothing_reduces_c_whip_with_bounded_error() -> None:
    # Restrict A to [0, 90 deg] so the path cannot flip to -A across the pole.
    one_sided_profile = _centered_profile(one_sided_a=True)
    tp = _make_near_pole_grazing_toolpath(24, lateral_tilt_deg=0.15, span_tilt_deg=10.0)

    raw = solve_xyzac_trajectory(tp, one_sided_profile)
    cfg = SingularityMitigationConfig(
        enabled=True,
        cone_angle_deg=4.0,
        max_orientation_error_deg=2.5,
        limit_rotary_feedrate=True,
    )
    smoothed = solve_xyzac_trajectory(tp, one_sided_profile, singularity_mitigation=cfg)

    raw_max_dc = _max_c_step_deg(raw)
    smooth_max_dc = _max_c_step_deg(smoothed)
    assert raw_max_dc > 90.0
    assert smooth_max_dc < raw_max_dc * 0.5

    # Exact TCP position is preserved everywhere; orientation error stays within bound.
    assert max(s.fk_position_error_mm for s in smoothed.samples) < 1.0e-5
    assert max(math.degrees(s.fk_orientation_error_rad) for s in smoothed.samples) <= 2.5 + 1.0e-3
    assert any(issue.code == "xyzac.singularity_cone_smoothed" for issue in smoothed.issues)
    assert not any(issue.code == "xyzac.velocity_limit_exceeded" for issue in smoothed.issues)


def test_scheme2_subdivision_conserves_extrusion_and_limits_rotary_steps() -> None:
    profile = _centered_profile()
    # Large 90-degree rotary jump in a single segment
    tp = GeneratedToolpath(
        "tp-large-rotary",
        "op-1",
        "build",
        (
            _pt("p0", (10.0, 0.0, 25.0), (0.3, 0.0, -1.0), point_type="travel", material_volume_mm3=0.0),
            _pt("p1", (10.0, 10.0, 25.0), (0.0, 0.3, -1.0), point_type="deposition", material_volume_mm3=1.2),
            _pt("p2", (0.0, 10.0, 25.0), (-0.3, 0.0, -1.0), point_type="deposition", material_volume_mm3=1.2),
        ),
        (
            ToolpathEvent("ev-start", "start", "op-1", "stage-0", context={"sequence_index": 0}),
            ToolpathEvent("ev-end", "end", "op-1", "stage-0", context={"sequence_index": 2}),
        ),
    )

    cfg = SingularityMitigationConfig(
        enabled=True,
        cone_angle_deg=3.0,
        max_orientation_error_deg=2.0,
        max_rotary_step_deg=5.0,
        limit_rotary_feedrate=True,
        max_rotary_speed_deg_s=60.0,
    )
    revised_tp, revised_traj = solve_xyzac_trajectory_with_singularity_mitigation(
        tp, profile, config=cfg
    )

    assert len(revised_tp.points) == len(revised_traj.samples)
    assert len(revised_tp.points) > len(tp.points)
    assert _max_rotary_step_deg(revised_traj) <= 5.0 + 1.0e-5

    # Extrusion volume is strictly conserved
    orig_vol = sum(p.material_volume_mm3 for p in tp.points)
    new_vol = sum(p.material_volume_mm3 for p in revised_tp.points)
    assert new_vol == pytest.approx(orig_vol, abs=1.0e-9)

    # Events remapped cleanly to start and end
    assert revised_tp.events[0].context["sequence_index"] == 0
    assert revised_tp.events[-1].context["sequence_index"] == len(revised_tp.points) - 1

    # FK exact on all subdivided points and no velocity limit violations
    assert max(s.fk_position_error_mm for s in revised_traj.samples) < 1.0e-5
    assert not any(i.code == "xyzac.velocity_limit_exceeded" for i in revised_traj.issues)
    assert any(i.code == "xyzac.rotary_step_subdivided" for i in revised_traj.issues)


def test_vectorized_fast_path_and_workpiece_transform() -> None:
    one_sided_profile = _centered_profile(one_sided_a=True)
    # >= 64 points triggers the vectorized fast-path in solve_xyzac_trajectory
    tp = _make_near_pole_grazing_toolpath(81, lateral_tilt_deg=0.4, span_tilt_deg=10.0)
    tf = RigidTransform.from_translation((5.0, -3.0, 2.0))

    cfg = SingularityMitigationConfig(
        enabled=True,
        cone_angle_deg=3.5,
        max_orientation_error_deg=2.0,
        max_rotary_step_deg=6.0,
        limit_rotary_feedrate=True,
    )
    revised_tp, revised_traj = solve_xyzac_trajectory_with_singularity_mitigation(
        tp, one_sided_profile, config=cfg, T_workpiece_from_build=tf
    )

    assert len(revised_tp.points) == len(revised_traj.samples)
    assert _max_rotary_step_deg(revised_traj) <= 6.0 + 1.0e-5
    assert max(s.fk_position_error_mm for s in revised_traj.samples) < 1.0e-5
    assert not any(i.code == "xyzac.velocity_limit_exceeded" for i in revised_traj.issues)
