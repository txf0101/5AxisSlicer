"""Midpoint bowing-error subdivision for multi-axis joint-linear FFF moves.

Evaluates exact ``MachineProfile`` FK at the midpoint of each extruding move
``(q0 + q1) / 2`` against the workpiece chord midpoint ``(p0 + p1) / 2`` and
recursively subdivides segments whose bowing error exceeds ``0.015 mm`` while
conserving total extrusion volume proportionally to workpiece arc length.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

from ..manufacturing.machine import MachineProfile
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from ..models import Vector3


@dataclass(frozen=True, slots=True)
class BowingSubdivisionConfig:
    """Thresholds controlling adaptive midpoint bowing subdivision."""

    max_bowing_error_mm: float = 0.015
    min_travel_mm: float = 0.25
    min_rotary_step_deg: float = 10.0
    max_depth: int = 6

    def __post_init__(self) -> None:
        if self.max_bowing_error_mm <= 0.0:
            raise ValueError("max_bowing_error_mm must be positive")
        if self.max_depth < 1:
            raise ValueError("max_depth must be >= 1")


def _norm3(v: Vector3) -> Vector3:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n <= 1.0e-12:
        return (0.0, 0.0, -1.0)
    return (v[0] / n, v[1] / n, v[2] / n)


def _midpoint_wp(
    profile: MachineProfile,
    joints: Mapping[str, float],
    tool_length_mm: float,
) -> Vector3:
    assert profile.tool_link_id is not None and profile.workpiece_link_id is not None
    tf = profile.forward_kinematics(joints)
    tip_mach = tf[profile.tool_link_id].transform_point((0.0, 0.0, -float(tool_length_mm)))
    return tf[profile.workpiece_link_id].inverse().transform_point(tip_mach)


def compute_midpoint_bowing_error_mm(
    profile: MachineProfile,
    q0: Mapping[str, float],
    q1: Mapping[str, float],
    p0_wp: Vector3,
    p1_wp: Vector3,
    tool_length_mm: float,
) -> float:
    """Return distance (mm) between exact FK midpoint and workpiece chord midpoint."""
    q_mid = {k: 0.5 * (float(q0[k]) + float(q1[k])) for k in q0}
    try:
        fk_mid = _midpoint_wp(profile, q_mid, tool_length_mm)
    except (ValueError, KeyError):
        return math.inf
    chord_mid = (
        0.5 * (p0_wp[0] + p1_wp[0]),
        0.5 * (p0_wp[1] + p1_wp[1]),
        0.5 * (p0_wp[2] + p1_wp[2]),
    )
    return math.dist(fk_mid, chord_mid)


def _max_rotary_delta_rad(
    profile: MachineProfile, q0: Mapping[str, float], q1: Mapping[str, float]
) -> float:
    worst = 0.0
    for j in profile.joints:
        if j.joint_type == "rotary" and j.joint_id in q0 and j.joint_id in q1:
            worst = max(worst, abs(float(q1[j.joint_id]) - float(q0[j.joint_id])))
    return worst


def _is_extruding_point(pt: ToolpathPoint) -> bool:
    return pt.point_type == "deposition" or float(pt.material_volume_mm3) > 0.0


def _interp_point(
    left: ToolpathPoint, right: ToolpathPoint, u: float, point_id: str
) -> ToolpathPoint:
    pos = (
        left.position[0] + (right.position[0] - left.position[0]) * u,
        left.position[1] + (right.position[1] - left.position[1]) * u,
        left.position[2] + (right.position[2] - left.position[2]) * u,
    )
    axis = _norm3(
        (
            left.nozzle_axis[0] + (right.nozzle_axis[0] - left.nozzle_axis[0]) * u,
            left.nozzle_axis[1] + (right.nozzle_axis[1] - left.nozzle_axis[1]) * u,
            left.nozzle_axis[2] + (right.nozzle_axis[2] - left.nozzle_axis[2]) * u,
        )
    )
    tan = _norm3(
        (
            left.tangent[0] + (right.tangent[0] - left.tangent[0]) * u,
            left.tangent[1] + (right.tangent[1] - left.tangent[1]) * u,
            left.tangent[2] + (right.tangent[2] - left.tangent[2]) * u,
        )
    )
    return replace(right, point_id=point_id, position=pos, nozzle_axis=axis, tangent=tan)


def _needs_split(
    profile: MachineProfile,
    left_pt: ToolpathPoint,
    right_pt: ToolpathPoint,
    q0: Mapping[str, float],
    q1: Mapping[str, float],
    tool_length_mm: float,
    cfg: BowingSubdivisionConfig,
) -> bool:
    travel = math.dist(left_pt.position, right_pt.position)
    d_rot_deg = math.degrees(_max_rotary_delta_rad(profile, q0, q1))
    if travel <= cfg.min_travel_mm and d_rot_deg <= cfg.min_rotary_step_deg:
        return False
    err = compute_midpoint_bowing_error_mm(
        profile, q0, q1, left_pt.position, right_pt.position, tool_length_mm
    )
    return err > cfg.max_bowing_error_mm


def _subdivide_pair(
    left_pt: ToolpathPoint,
    right_pt: ToolpathPoint,
    q0: Mapping[str, float],
    q1: Mapping[str, float],
    profile: MachineProfile,
    tool_length_mm: float,
    cfg: BowingSubdivisionConfig,
    solve_pose_fn: Callable[[ToolpathPoint, Mapping[str, float]], dict[str, float]],
    depth: int = 0,
    tag: str = "",
) -> list[tuple[ToolpathPoint, dict[str, float]]]:
    if depth >= cfg.max_depth or not _needs_split(
        profile, left_pt, right_pt, q0, q1, tool_length_mm, cfg
    ):
        return [(right_pt, dict(q1))]
    mid_pt = _interp_point(left_pt, right_pt, 0.5, f"{right_pt.point_id}_b{tag}m")
    q_mid = solve_pose_fn(mid_pt, q0)
    left_res = _subdivide_pair(
        left_pt, mid_pt, q0, q_mid, profile, tool_length_mm, cfg,
        solve_pose_fn, depth + 1, tag + "0",
    )
    right_res = _subdivide_pair(
        mid_pt, right_pt, q_mid, q1, profile, tool_length_mm, cfg,
        solve_pose_fn, depth + 1, tag + "1",
    )
    return [*left_res, *right_res]


def _reallocate_volume(
    start_pos: Vector3,
    items: list[tuple[ToolpathPoint, dict[str, float]]],
    total_vol: float,
) -> list[ToolpathPoint]:
    if len(items) == 1:
        return [items[0][0]]
    lens: list[float] = []
    prev = start_pos
    for pt, _ in items:
        lens.append(math.dist(prev, pt.position))
        prev = pt.position
    total_len = sum(lens)
    if total_len <= 1.0e-12:
        share = total_vol / len(items)
        return [replace(pt, material_volume_mm3=share) for pt, _ in items]
    return [
        replace(pt, material_volume_mm3=total_vol * (seg_l / total_len))
        for (pt, _), seg_l in zip(items, lens)
    ]


def subdivide_bowing_toolpath(
    toolpath: GeneratedToolpath,
    joint_sequence: Sequence[Mapping[str, float]],
    profile: MachineProfile,
    solve_pose_fn: Callable[[ToolpathPoint, Mapping[str, float]], dict[str, float]],
    *,
    tool_length_mm: float = 0.0,
    config: BowingSubdivisionConfig | None = None,
) -> tuple[GeneratedToolpath, list[dict[str, float]], int]:
    """Recursively subdivide extruding moves whose FK midpoint bows > threshold."""
    cfg = config or BowingSubdivisionConfig()
    points = toolpath.points
    if len(points) < 2 or len(joint_sequence) != len(points):
        return toolpath, [dict(q) for q in joint_sequence], 0
    new_pts: list[ToolpathPoint] = [points[0]]
    new_qs: list[dict[str, float]] = [dict(joint_sequence[0])]
    index_map: dict[int, int] = {0: 0}
    inserted = 0
    for idx in range(1, len(points)):
        left_pt, right_pt = points[idx - 1], points[idx]
        q0, q1 = new_qs[-1], joint_sequence[idx]
        if _is_extruding_point(right_pt):
            pairs = _subdivide_pair(
                left_pt, right_pt, q0, q1, profile, tool_length_mm, cfg, solve_pose_fn
            )
            if len(pairs) > 1:
                inserted += len(pairs) - 1
                alloc_pts = _reallocate_volume(
                    left_pt.position, pairs, float(right_pt.material_volume_mm3)
                )
                new_pts.extend(alloc_pts)
                new_qs.extend(q for _, q in pairs)
            else:
                new_pts.append(right_pt)
                new_qs.append(dict(q1))
        else:
            new_pts.append(right_pt)
            new_qs.append(dict(q1))
        index_map[idx] = len(new_pts) - 1
    if inserted == 0:
        return toolpath, new_qs, 0
    index_map[len(points)] = len(new_pts)
    events = tuple(
        replace(
            ev,
            context=dict(ev.context)
            | {"sequence_index": index_map[int(ev.context.get("sequence_index", 0))]},
        )
        for ev in toolpath.events
    )
    revised = GeneratedToolpath.create_trusted(
        f"{toolpath.toolpath_id}-bow-subdiv-v1",
        toolpath.operation_id,
        toolpath.coordinate_frame,
        tuple(new_pts),
        events,
    )
    return revised, new_qs, inserted


__all__ = [
    "BowingSubdivisionConfig",
    "compute_midpoint_bowing_error_mm",
    "subdivide_bowing_toolpath",
]
