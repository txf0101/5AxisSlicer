"""Multi-architecture 5-axis IK solver for Head-Table BC and Moving-Y i3 AC."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import JointSpec, MachineProfile
from ..manufacturing.setup import IssueSeverity, ValidationIssue
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from ..models import Vector3


def is_standard_xyzac_tool_linear(profile: MachineProfile) -> bool:
    """Return True only when X/Y/Z are tool-side linear and A/C are workpiece-side rotary."""
    jm = profile.joint_map
    if not {"X", "Y", "Z", "A", "C"}.issubset(jm):
        return False
    if any(jm[ax].joint_type != "linear" or jm[ax].motion_side != "tool" for ax in ("X", "Y", "Z")):
        return False
    return all(
        jm[ax].joint_type == "rotary" and jm[ax].motion_side == "workpiece" for ax in ("A", "C")
    )


def is_head_table_bc_profile(profile: MachineProfile) -> bool:
    """Return True for a tool-side B-tilting head + workpiece-side C rotary table."""
    jm = profile.joint_map
    return (
        {"X", "Y", "Z", "B", "C"}.issubset(jm)
        and jm["B"].joint_type == "rotary"
        and jm["B"].motion_side == "tool"
        and jm["C"].joint_type == "rotary"
        and jm["C"].motion_side == "workpiece"
    )


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _in_limits(val: float, lo: float | None, hi: float | None) -> bool:
    if lo is not None and val < lo - 1.0e-6:
        return False
    return hi is None or val <= hi + 1.0e-6


def _best_bc_candidate(
    branches: tuple[tuple[float, float], ...],
    b_joint: JointSpec,
    c_joint: JointSpec,
    ref_b: float,
    ref_c: float,
    preferred_c: float | None,
) -> tuple[float, float] | None:
    b_lo, b_hi = b_joint.soft_limit_min, b_joint.soft_limit_max
    c_lo, c_hi = c_joint.soft_limit_min, c_joint.soft_limit_max
    best: tuple[float, float] | None = None
    best_cost = math.inf
    for b_cand, c_base in branches:
        if not _in_limits(b_cand, b_lo, b_hi):
            continue
        k_center = round((ref_c - c_base) / (2.0 * math.pi))
        for k in range(k_center - 2, k_center + 3):
            c_cand = c_base + 2.0 * math.pi * k
            if not _in_limits(c_cand, c_lo, c_hi):
                continue
            cost = abs(b_cand - ref_b) + abs(c_cand - ref_c)
            if preferred_c is not None:
                cost += 50.0 * abs(c_cand - preferred_c)
            if cost < best_cost:
                best_cost = cost
                best = (b_cand, c_cand)
    return best


def _solve_bc_rotary(
    down_axis: Vector3,
    b_joint: JointSpec,
    c_joint: JointSpec,
    prev: Mapping[str, float] | None,
    *,
    preferred_c: float | None = None,
    pole_tol: float = 1.0e-6,
) -> tuple[dict[str, float], bool, bool]:
    """Solve ``Rz(C) @ n_wp == Ry(B) @ (0, 0, -1) = (-sin B, 0, -cos B)``."""
    qx, qy, qz = down_axis
    b_abs = math.acos(_clamp(-qz, -1.0, 1.0))
    if math.sin(b_abs) <= pole_tol:
        c_val = preferred_c if preferred_c is not None else (0.0 if prev is None else prev["C"])
        return {"B": 0.0, "C": float(c_val)}, prev is not None, False
    branches = ((+b_abs, math.atan2(qy, -qx)), (-b_abs, math.atan2(-qy, qx)))
    ref_b = 0.0 if prev is None else float(prev["B"])
    ref_c = preferred_c if preferred_c is not None else (0.0 if prev is None else float(prev["C"]))
    best = _best_bc_candidate(branches, b_joint, c_joint, ref_b, ref_c, preferred_c)
    if best is not None:
        return {"B": best[0], "C": best[1]}, False, False
    b_raw, c_base = min(branches, key=lambda pair: abs(pair[0] - ref_b))
    b_val = _clamp_joint(b_raw, b_joint.soft_limit_min, b_joint.soft_limit_max)
    c_unwrapped = c_base + 2.0 * math.pi * round((ref_c - c_base) / (2.0 * math.pi))
    c_val = _clamp_joint(c_unwrapped, c_joint.soft_limit_min, c_joint.soft_limit_max)
    return {"B": b_val, "C": c_val}, False, True


def _clamp_joint(val: float, lo: float | None, hi: float | None) -> float:
    if lo is not None and val < lo:
        return lo
    if hi is not None and val > hi:
        return hi
    return val


def _solve_general_linear(
    target_pos: Vector3,
    profile: MachineProfile,
    rotary: Mapping[str, float],
    tool_length_mm: float,
) -> tuple[dict[str, float], Vector3]:
    """Solve linear X/Y/Z accounting for arbitrary ``motion_side`` (tool vs workpiece)."""
    assert profile.workpiece_link_id is not None and profile.tool_link_id is not None
    zero_lin = {**rotary, "X": 0.0, "Y": 0.0, "Z": 0.0}
    tf0 = profile.forward_kinematics(zero_lin)
    t_wp0 = tf0[profile.workpiece_link_id]
    t_tool0 = tf0[profile.tool_link_id]
    p_wp0 = np.array(t_wp0.transform_point(target_pos), dtype=np.float64)
    p_tip0 = np.array(t_tool0.transform_point((0.0, 0.0, -tool_length_mm)), dtype=np.float64)
    rhs = p_wp0 - p_tip0

    mat = np.zeros((3, 3), dtype=np.float64)
    for col, ax in enumerate(("X", "Y", "Z")):
        probe = dict(zero_lin)
        probe[ax] = 1.0
        tf1 = profile.forward_kinematics(probe)
        d_wp = np.array(tf1[profile.workpiece_link_id].transform_point(target_pos)) - p_wp0
        d_tip = np.array(tf1[profile.tool_link_id].transform_point((0.0, 0.0, -tool_length_mm))) - p_tip0
        mat[:, col] = d_tip - d_wp

    q_lin = np.linalg.solve(mat, rhs)
    joints = {**rotary, "X": float(q_lin[0]), "Y": float(q_lin[1]), "Z": float(q_lin[2])}
    tf_final = profile.forward_kinematics(joints)
    contact = tf_final[profile.tool_link_id].transform_point((0.0, 0.0, -tool_length_mm))
    return joints, contact


def _fk_check_general(
    target: ToolpathPoint,
    profile: MachineProfile,
    joints: Mapping[str, float],
    tool_length_mm: float,
) -> tuple[float, float]:
    assert profile.workpiece_link_id is not None and profile.tool_link_id is not None
    tf = profile.forward_kinematics(joints)
    t_tool = tf[profile.tool_link_id]
    tip_mach = t_tool.transform_point((0.0, 0.0, -tool_length_mm))
    axis_mach = t_tool.transform_vector((0.0, 0.0, -1.0))
    wp_inv = tf[profile.workpiece_link_id].inverse()
    tip_wp = wp_inv.transform_point(tip_mach)
    axis_wp = wp_inv.transform_vector(axis_mach)
    pos_err = math.dist(tip_wp, target.position)
    na = target.nozzle_axis
    n_len = max(1.0e-12, math.sqrt(na[0] * na[0] + na[1] * na[1] + na[2] * na[2]))
    dot = _clamp(sum(a * b / n_len for a, b in zip(axis_wp, na)), -1.0, 1.0)
    return pos_err, math.acos(dot)


def _check_axis_limits(
    point_id: str,
    joints: Mapping[str, float],
    profile: MachineProfile,
    issues: list[ValidationIssue],
) -> None:
    for jid, val in joints.items():
        spec = profile.joint_map.get(jid)
        if spec is None:
            continue
        if (spec.soft_limit_min is not None and val < spec.soft_limit_min - 1.0e-6) or (
            spec.soft_limit_max is not None and val > spec.soft_limit_max + 1.0e-6
        ):
            issues.append(
                ValidationIssue(
                    "xyzac.axis_limit",
                    IssueSeverity.ERROR,
                    f"Axis {jid} exceeds soft limit at {point_id}",
                    {"point_id": point_id, "joint_id": jid, "value": val},
                )
            )


def _sample_dt(
    point: ToolpathPoint,
    prev_point: ToolpathPoint | None,
    joints: Mapping[str, float],
    prev_joints: Mapping[str, float] | None,
    profile: MachineProfile,
) -> float:
    if prev_point is None or prev_joints is None:
        return 0.0
    dist = math.dist(prev_point.position, point.position)
    feed = max(1.0, float(point.feedrate_mm_min or 60.0))
    dur = max(1.0e-6, dist / feed * 60.0)
    for jid, val in joints.items():
        vmax = profile.joint_map[jid].max_velocity
        if vmax is not None and vmax > 1.0e-9:
            dur = max(dur, abs(val - prev_joints[jid]) / vmax)
    return dur


def _update_phase_state(
    phase: float | None,
    singular: bool,
    tilt_val: float,
    c_val: float,
    state: dict[str, float | None],
) -> None:
    if phase is None or singular or abs(tilt_val) <= 1.0e-8:
        return
    if state["phase_ref"] is None or state["c_ref"] is None:
        state["phase_ref"], state["c_ref"] = phase, c_val
    elif state["phase_sign"] is None and abs(phase - state["phase_ref"]) > 1.0e-10:
        state["phase_sign"] = 1.0 if (c_val - state["c_ref"]) * (phase - state["phase_ref"]) > 0.0 else -1.0


def _solve_general_rotary_step(
    target: ToolpathPoint,
    profile: MachineProfile,
    is_bc: bool,
    fixed_axis: Vector3,
    prev_j: Mapping[str, float] | None,
    pref_c: float | None,
    eff_down: Vector3 | None = None,
) -> tuple[dict[str, float], bool, float, bool]:
    from .xyzac import _solve_rotary, _unit

    if is_bc:
        nom = _unit(target.nozzle_axis)
        axis = nom if eff_down is None else eff_down
        rotary, singular, clamped = _solve_bc_rotary(
            axis, profile.joint_map["B"], profile.joint_map["C"],
            prev_j, preferred_c=pref_c,
        )
        tilted = math.dist(axis, nom) > 1.0e-4
        return rotary, singular, rotary["B"], clamped or tilted
    rotary, singular = _solve_rotary(
        target, profile.joint_map["A"], profile.joint_map["C"], fixed_axis, prev_j,
        preferred_c=pref_c,
    )
    return rotary, singular, rotary["A"], False


def _preferred_c_for_phase(phase: float | None, state: dict[str, float | None]) -> float | None:
    sign, p_ref, c_ref = state["phase_sign"], state["phase_ref"], state["c_ref"]
    if phase is None or sign is None or p_ref is None or c_ref is None:
        return None
    return c_ref + sign * (phase - p_ref)


def solve_general_5axis_trajectory(
    toolpath: GeneratedToolpath,
    profile: MachineProfile,
    *,
    tool_length_mm: float = 0.0,
    fixed_machine_nozzle_axis: Vector3 = (0.0, 0.0, -1.0),
    T_workpiece_from_build: RigidTransform | None = None,
    checkpoint: Callable[[], None] | None = None,
    prescribed_angles_rad: Mapping[str, float] | None = None,
    angular_velocity_rad_s: float | None = None,
) -> Any:
    """Solve exact 5-axis IK for ``head_table_bc`` or workpiece-linear ``i3_ac``."""
    from .orientation_avoidance import optimize_collision_free_orientations
    from .xyzac import MachineAxisSample, MachineAxisTrajectory, _transform_toolpath_point, _unit

    is_bc = is_head_table_bc_profile(profile)
    fixed_axis = _unit(fixed_machine_nozzle_axis)
    targets = tuple(_transform_toolpath_point(pt, T_workpiece_from_build) for pt in toolpath.points)
    eff_downs = optimize_collision_free_orientations(targets, architecture="head_table_bc", tool_length_mm=tool_length_mm)[0] if is_bc else None
    samples: list[MachineAxisSample] = []
    issues: list[ValidationIssue] = []
    pstate: dict[str, float | None] = {"phase_ref": None, "c_ref": None, "phase_sign": None}
    prev_j: Mapping[str, float] | None = None
    prev_p: ToolpathPoint | None = None
    prev_phase: float | None = None
    elapsed, clamped_count, first_clamped_id = 0.0, 0, ""
    for idx, (point, target) in enumerate(zip(toolpath.points, targets)):
        if checkpoint is not None and (idx & 127) == 0:
            checkpoint()
        phase = None if prescribed_angles_rad is None else float(prescribed_angles_rad[point.point_id])
        rotary, singular, tilt_val, clamped = _solve_general_rotary_step(
            target, profile, is_bc, fixed_axis, prev_j, _preferred_c_for_phase(phase, pstate),
            None if eff_downs is None else eff_downs[idx],
        )
        if clamped:
            clamped_count += 1
            first_clamped_id = first_clamped_id or point.point_id
        _update_phase_state(phase, singular, tilt_val, rotary["C"], pstate)
        joints, contact = _solve_general_linear(target.position, profile, rotary, tool_length_mm)
        pos_err, ang_err = _fk_check_general(target, profile, joints, tool_length_mm)
        dt = _sample_dt(target, prev_p, joints, prev_j, profile)
        if phase is not None and prev_phase is not None and angular_velocity_rad_s:
            dt = max(dt, abs(phase - prev_phase) / angular_velocity_rad_s, 1.0e-6)
        elapsed += dt
        _check_axis_limits(point.point_id, joints, profile, issues)
        samples.append(MachineAxisSample(point.point_id, elapsed, joints, contact, pos_err, ang_err, singular))
        prev_j, prev_p, prev_phase = joints, target, phase
    if clamped_count > 0:
        issues.append(ValidationIssue("bc.tilt_clamped_to_limit", IssueSeverity.WARNING, first_clamped_id, {"count": clamped_count}))
    return MachineAxisTrajectory._fast_create(
        f"{toolpath.toolpath_id}-{'bc' if is_bc else 'i3ac'}-v1",
        profile.profile_id, toolpath.toolpath_id, tuple(samples), tuple(issues), float(tool_length_mm),
    )


def dispatch_non_standard_trajectory(
    toolpath: GeneratedToolpath,
    profile: MachineProfile,
    *,
    tool_length_mm: float = 0.0,
    fixed_machine_nozzle_axis: Vector3 = (0.0, 0.0, -1.0),
    T_workpiece_from_build: RigidTransform | None = None,
    checkpoint: Callable[[], None] | None = None,
    prescribed_angles_rad: Mapping[str, float] | None = None,
    angular_velocity_rad_s: float | None = None,
) -> Any | None:
    """Return a solved trajectory for robot/BC/i3-AC profiles, or None for standard XYZAC."""
    from .robot_arm import is_robot_arm_profile, solve_robot_arm_trajectory

    if is_robot_arm_profile(profile):
        return solve_robot_arm_trajectory(
            toolpath,
            profile,
            tool_length_mm=tool_length_mm,
            T_workpiece_from_build=T_workpiece_from_build,
            checkpoint=checkpoint,
        )
    if is_head_table_bc_profile(profile) or _is_workpiece_linear_xyzac(profile):
        return solve_general_5axis_trajectory(
            toolpath,
            profile,
            tool_length_mm=tool_length_mm,
            fixed_machine_nozzle_axis=fixed_machine_nozzle_axis,
            T_workpiece_from_build=T_workpiece_from_build,
            checkpoint=checkpoint,
            prescribed_angles_rad=prescribed_angles_rad,
            angular_velocity_rad_s=angular_velocity_rad_s,
        )
    return None


def _is_workpiece_linear_xyzac(profile: MachineProfile) -> bool:
    jm = profile.joint_map
    if not {"X", "Y", "Z", "A", "C"}.issubset(jm):
        return False
    if not all(jm[ax].joint_type == "linear" for ax in ("X", "Y", "Z")):
        return False
    if not all(
        jm[ax].joint_type == "rotary" and jm[ax].motion_side == "workpiece" for ax in ("A", "C")
    ):
        return False
    return any(jm[ax].motion_side == "workpiece" for ax in ("X", "Y", "Z"))


__all__ = [
    "dispatch_non_standard_trajectory",
    "is_head_table_bc_profile",
    "is_standard_xyzac_tool_linear",
    "solve_general_5axis_trajectory",
]
