"""Kinematic preview reconstruction for multi-architecture exported NC headers."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from ..kinematics.robot_arm import rpy_deg_to_up_axis

MULTI_ARCH_PREVIEW_TRANSFORMS: dict[str, str] = {
    "arch.corexy_ac.v1": "corexy_ac_inverse",
    "arch.i3_ac.v1": "i3_ac_inverse",
    "arch.head_table_bc.v1": "head_table_bc_inverse",
    "arch.robotic_arm_6axis.v1": "robot_6axis_tcp_rpy",
}
MULTI_ARCH_KEYS: frozenset[str] = frozenset(
    {"corexy_ac", "i3_ac", "head_table_bc", "robotic_arm_6axis"}
)


def _rot_z_inv(p: tuple[float, float, float], c_rad: float) -> tuple[float, float, float]:
    cs, sn = math.cos(c_rad), math.sin(c_rad)
    return (cs * p[0] + sn * p[1], -sn * p[0] + cs * p[1], p[2])


def _rot_x_inv(p: tuple[float, float, float], a_rad: float) -> tuple[float, float, float]:
    cs, sn = math.cos(a_rad), math.sin(a_rad)
    return (p[0], cs * p[1] + sn * p[2], -sn * p[1] + cs * p[2])


def _reconstruct_point_ac(
    p: tuple[float, float, float],
    rot: Mapping[str, float],
    tool_length_mm: float,
    moving_y_bed: bool,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    a_r = math.radians(float(rot.get("A", rot.get("U", 0.0))))
    c_r = math.radians(float(rot.get("C", rot.get("V", 0.0))))
    tip = (p[0], -p[1] if moving_y_bed else p[1], p[2] - tool_length_mm)
    wp = _rot_z_inv(_rot_x_inv(tip, a_r), c_r)
    down = _rot_z_inv(_rot_x_inv((0.0, 0.0, -1.0), a_r), c_r)
    return wp, down


def _reconstruct_point_bc(
    p: tuple[float, float, float],
    rot: Mapping[str, float],
    tool_length_mm: float,
    pivot_arm_mm: float = 42.0,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    b_r = math.radians(float(rot.get("B", rot.get("A", 0.0))))
    c_r = math.radians(float(rot.get("C", 0.0)))
    sb, cb = math.sin(b_r), math.cos(b_r)
    # Exact inverse of MachineProfile FK with B.rotation_center_mm = (0, 0, pivot_arm_mm):
    # tip_mach = (X - (P + L)*sin(B), Y, Z + P*(1 - cos(B)) - L*cos(B))
    arm = float(pivot_arm_mm)
    eff = arm + float(tool_length_mm)
    tip = (p[0] - eff * sb, p[1], p[2] + arm * (1.0 - cb) - float(tool_length_mm) * cb)
    wp = _rot_z_inv(tip, c_r)
    down = _rot_z_inv((-sb, 0.0, -cb), c_r)
    return wp, down


def _reconstruct_point_robot(
    p: tuple[float, float, float],
    rot: Mapping[str, float],
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    # robot_6axis_am writes workpiece TCP directly in X/Y/Z and tool RPY in A/B/C deg.
    a_d = float(rot.get("A", 0.0))
    b_d = float(rot.get("B", 0.0))
    c_d = float(rot.get("C", 0.0))
    up = rpy_deg_to_up_axis(a_d, b_d, c_d)
    return p, (float(-up[0]), float(-up[1]), float(-up[2]))


def reconstruct_multi_arch_motion(
    start: tuple[float, float, float],
    end: tuple[float, float, float],
    rot_start: Mapping[str, float],
    rot_end: Mapping[str, float],
    semantics_id: str | None,
    tool_length_mm: float,
    motion_cls: type[Any],
    *,
    pivot_arm_mm: float = 42.0,
) -> Any | None:
    """Reconstruct workpiece motion for ``arch.*`` exported NC headers, else None."""
    if semantics_id not in MULTI_ARCH_PREVIEW_TRANSFORMS:
        return None
    if semantics_id == "arch.robotic_arm_6axis.v1":
        sp, sa = _reconstruct_point_robot(start, rot_start)
        ep, ea = _reconstruct_point_robot(end, rot_end)
        tf = "robot_6axis_tcp_rpy"
    elif semantics_id == "arch.head_table_bc.v1":
        sp, sa = _reconstruct_point_bc(start, rot_start, tool_length_mm, pivot_arm_mm)
        ep, ea = _reconstruct_point_bc(end, rot_end, tool_length_mm, pivot_arm_mm)
        tf = "head_table_bc_inverse"
    else:
        moving_y = semantics_id == "arch.i3_ac.v1"
        sp, sa = _reconstruct_point_ac(start, rot_start, tool_length_mm, moving_y)
        ep, ea = _reconstruct_point_ac(end, rot_end, tool_length_mm, moving_y)
        tf = "i3_ac_inverse" if moving_y else "corexy_ac_inverse"
    return motion_cls(sp, ep, sa, ea, tf)


def _sample_rotary_deg(joints: Mapping[str, float], geom: Any) -> tuple[float, float, float]:
    """Convert solved joint positions (AC, BC, or 6R) to ``(A_or_B_or_Rx, B_or_Ry, C_or_Rz)`` deg."""
    if "J1" in joints and "J6" in joints:
        from ..kinematics.robot_arm import robot_arm_fk_matrices, tool_rpy_deg

        r_tool = robot_arm_fk_matrices(joints, geom)["tool_flange"][:3, :3]
        return tool_rpy_deg(r_tool)
    if "B" in joints:
        return (0.0, math.degrees(float(joints["B"])), math.degrees(float(joints.get("C", 0.0))))
    return (math.degrees(float(joints.get("A", 0.0))), 0.0, math.degrees(float(joints.get("C", 0.0))))


def _rotary_dict_for_sample(joints: Mapping[str, float], deg3: tuple[float, float, float]) -> dict[str, float]:
    if "J1" in joints and "J6" in joints:
        return {"A": deg3[0], "B": deg3[1], "C": deg3[2]}
    if "B" in joints:
        return {"B": deg3[1], "C": deg3[2]}
    return {"A": deg3[0], "C": deg3[2]}


def _write_timeline_rotary_arrays(ta: Any, samples: Any, geom: Any) -> None:
    import numpy as np

    pts = np.asarray([_sample_rotary_deg(s.joint_positions, geom) for s in samples], dtype=np.float32)
    cols = min(3, int(ta.rotary_starts.shape[1])) if ta.rotary_starts.ndim == 2 else 0
    if cols != 3:
        return
    ta.rotary_starts[:, :3] = pts[:-1]
    ta.rotary_ends[:, :3] = pts[1:]
    if ta.rotary_starts.shape[1] > 3:
        ta.rotary_starts[:, 3:] = 0.0
        ta.rotary_ends[:, 3:] = 0.0


def _rotary_axes_for_sample(joints: Mapping[str, float]) -> list[str]:
    if "J1" in joints and "J6" in joints:
        return ["A", "B", "C"]
    return ["B", "C"] if "B" in joints else ["A", "C"]


def apply_trajectory_rotary_to_preview(
    preview: Any,
    trajectory: Any | None,
    *,
    machine_profile: Any | None = None,
) -> Any:
    """Populate exact solved rotary angles on *preview* from a ``MachineAxisTrajectory``."""
    samples = getattr(trajectory, "samples", None)
    if not samples or len(samples) < 2:
        return preview
    first_j = samples[0].joint_positions
    is_robot = "J1" in first_j and "J6" in first_j
    geom = None
    if is_robot:
        from ..kinematics.robot_arm import extract_robot_geometry

        geom = extract_robot_geometry(machine_profile)
    rot_axes = _rotary_axes_for_sample(first_j)
    ta = getattr(preview, "timeline_arrays", None)
    if ta is not None and ta.count == len(samples) - 1:
        _write_timeline_rotary_arrays(ta, samples, geom)
        preview.rotary_axes = rot_axes
        return preview
    segs = getattr(preview, "segments", ())
    if segs and len(segs) == len(samples) - 1:
        pts_d = [_sample_rotary_deg(s.joint_positions, geom) for s in samples]
        for idx, seg in enumerate(segs):
            seg.rotary_start = _rotary_dict_for_sample(samples[idx].joint_positions, pts_d[idx])
            seg.rotary_end = _rotary_dict_for_sample(samples[idx + 1].joint_positions, pts_d[idx + 1])
        preview.rotary_axes = rot_axes
    return preview


__all__ = ["apply_trajectory_rotary_to_preview", "reconstruct_multi_arch_motion"]
