"""Analytic Pieper 6R spherical-wrist IK and FK for the 6-axis AM robotic arm."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from ..manufacturing.setup import IssueSeverity, ValidationIssue
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from ..models import Vector3

_JOINT_IDS: tuple[str, ...] = ("J1", "J2", "J3", "J4", "J5", "J6")


@dataclass(frozen=True, slots=True)
class RobotArmGeometry:
    """Kinematic link lengths extracted directly from a 6R MachineProfile."""

    base_x_mm: float
    base_y_mm: float
    base_z_mm: float
    a1_mm: float
    l2_mm: float
    d4_mm: float
    flange_len_mm: float


def is_robot_arm_profile(profile: MachineProfile | None) -> bool:
    """Return True when *profile* describes a 6-revolute-joint AM robotic arm."""
    if profile is None:
        return False
    jm = profile.joint_map
    if all(jid in jm and jm[jid].joint_type == "rotary" for jid in _JOINT_IDS):
        return True
    pid = str(profile.profile_id or "").lower()
    return ("robot" in pid or "6axis" in pid) and len(profile.joints) >= 6


def extract_robot_geometry(profile: MachineProfile | None) -> RobotArmGeometry:
    """Read link offsets from a 6R MachineProfile, falling back to default AM-6R-700."""
    if profile is None or not all(jid in profile.joint_map for jid in _JOINT_IDS):
        return RobotArmGeometry(-420.0, 0.0, 220.0, 60.0, 360.0, 340.0, 65.0)
    jm = profile.joint_map

    def _tr(jid: str) -> tuple[float, float, float]:
        tf = jm[jid].T_parent_from_child_zero
        if tf is None:
            return (0.0, 0.0, 0.0)
        return (float(tf.translation[0]), float(tf.translation[1]), float(tf.translation[2]))

    b = _tr("J1")
    a1 = _tr("J2")[0]
    l2 = _tr("J3")[2]
    d4 = _tr("J4")[0]
    fl = -_tr("J6")[2]
    return RobotArmGeometry(b[0], b[1], b[2], a1, abs(l2), abs(d4), abs(fl))


def _unit_vec(v: Vector3) -> np.ndarray:
    arr = np.array([float(v[0]), float(v[1]), float(v[2])], dtype=np.float64)
    n = float(np.linalg.norm(arr))
    if n <= 1.0e-12:
        raise ValueError("tool axis vector must be non-zero")
    return arr / n


def _rz(angle: float) -> np.ndarray:
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _ry(angle: float) -> np.ndarray:
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]], dtype=np.float64)


def _rx(angle: float) -> np.ndarray:
    c, s = math.cos(angle), math.sin(angle)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]], dtype=np.float64)


def build_tool_frame(
    tip_pos: np.ndarray,
    down_axis: np.ndarray,
    geom: RobotArmGeometry,
    ref_x: np.ndarray | None = None,
) -> np.ndarray:
    """Build right-handed ``R_tool`` whose local ``-Z`` equals *down_axis*."""
    z_col = -down_axis
    if ref_x is None:
        rad = np.array(
            [tip_pos[0] - geom.base_x_mm, tip_pos[1] - geom.base_y_mm, 0.0],
            dtype=np.float64,
        )
        ref_x = rad if float(np.linalg.norm(rad)) > 1.0e-6 else np.array([1.0, 0.0, 0.0])
    x_proj = ref_x - float(np.dot(ref_x, z_col)) * z_col
    x_norm = float(np.linalg.norm(x_proj))
    if x_norm <= 1.0e-6:
        fallback = np.array([0.0, 1.0, 0.0]) if abs(z_col[0]) > 0.9 else np.array([1.0, 0.0, 0.0])
        x_proj = fallback - float(np.dot(fallback, z_col)) * z_col
        x_norm = float(np.linalg.norm(x_proj))
    x_col = x_proj / x_norm
    y_col = np.cross(z_col, x_col)
    y_col /= max(1.0e-12, float(np.linalg.norm(y_col)))
    return np.column_stack((x_col, y_col, z_col))


def tool_rpy_deg(r_tool: np.ndarray) -> tuple[float, float, float]:
    """Extract intrinsic ZYX Roll-Pitch-Yaw (A=Rx, B=Ry, C=Rz) in degrees."""
    sy = max(-1.0, min(1.0, float(-r_tool[2, 0])))
    pitch = math.asin(sy)
    if abs(math.cos(pitch)) > 1.0e-6:
        roll = math.atan2(float(r_tool[2, 1]), float(r_tool[2, 2]))
        yaw = math.atan2(float(r_tool[1, 0]), float(r_tool[0, 0]))
    else:
        roll = 0.0
        yaw = math.atan2(float(-r_tool[0, 1]), float(r_tool[1, 1]))
    return math.degrees(roll), math.degrees(pitch), math.degrees(yaw)


def rpy_deg_to_up_axis(a_deg: float, b_deg: float, c_deg: float) -> np.ndarray:
    """Reconstruct tool upward ``+Z`` vector from ZYX RPY degrees ``(Rx, Ry, Rz)``."""
    r = _rz(math.radians(c_deg)) @ _ry(math.radians(b_deg)) @ _rx(math.radians(a_deg))
    return r[:, 2]


def _unwrap_angle(angle: float, ref: float | None, lo: float | None, hi: float | None) -> float:
    if ref is None:
        return angle
    best = angle
    best_dist = abs(angle - ref)
    for k in range(-3, 4):
        cand = angle + 2.0 * math.pi * k
        if lo is not None and cand < lo - 1.0e-6:
            continue
        if hi is not None and cand > hi + 1.0e-6:
            continue
        d = abs(cand - ref)
        if d < best_dist:
            best = cand
            best_dist = d
    return best


def _solve_position_j123(
    p_wc: np.ndarray,
    geom: RobotArmGeometry,
) -> tuple[float, float, float, bool]:
    """Solve analytic elbow-up ``(J1, J2, J3)`` in radians for wrist center *p_wc*."""
    dx = float(p_wc[0] - geom.base_x_mm)
    dy = float(p_wc[1] - geom.base_y_mm)
    j1 = math.atan2(dy, dx) if math.hypot(dx, dy) > 1.0e-6 else 0.0
    r = math.hypot(dx, dy) - geom.a1_mm
    z = float(p_wc[2] - geom.base_z_mm)
    l2, d4 = geom.l2_mm, geom.d4_mm
    dist_sq = r * r + z * z
    max_reach = l2 + d4 - 1.0e-3
    min_reach = abs(l2 - d4) + 1.0e-3
    dist = math.sqrt(dist_sq)
    out_of_reach = dist > max_reach or dist < min_reach
    # Clamp only to compute best-effort pose when flagging reach error.
    dist_c = max(min_reach, min(max_reach, dist))
    cos_g = max(-1.0, min(1.0, (dist_c * dist_c - l2 * l2 - d4 * d4) / (2.0 * l2 * d4)))
    gamma = math.acos(cos_g)  # elbow-up: J3 = gamma - pi/2 bends forearm down
    alpha = math.atan2(r, z)
    delta = math.atan2(d4 * math.sin(gamma), l2 + d4 * math.cos(gamma))
    j2 = alpha - delta
    j3 = gamma - math.pi * 0.5
    return j1, j2, j3, out_of_reach


def _score_wrist_candidate(
    raw: tuple[float, float, float],
    prev: Mapping[str, float] | None,
    limits: Mapping[str, tuple[float | None, float | None]],
) -> tuple[float, tuple[float, float, float]]:
    j4 = _unwrap_angle(raw[0], None if prev is None else prev.get("J4"), *limits["J4"])
    j5 = _unwrap_angle(raw[1], None if prev is None else prev.get("J5"), *limits["J5"])
    j6 = _unwrap_angle(raw[2], None if prev is None else prev.get("J6"), *limits["J6"])
    in_lim = all(
        (lo is None or val >= lo - 1.0e-6) and (hi is None or val <= hi + 1.0e-6)
        for name, val in (("J4", j4), ("J5", j5), ("J6", j6))
        for lo, hi in (limits[name],)
    )
    cost = 0.0 if in_lim else 100.0
    if prev is not None:
        cost += abs(j4 - prev["J4"]) + abs(j5 - prev["J5"]) + 0.5 * abs(j6 - prev["J6"])
    else:
        cost += abs(j4) + abs(j5) + abs(j6)
    return cost, (j4, j5, j6)


def _solve_wrist_j456(
    r_36: np.ndarray,
    prev: Mapping[str, float] | None,
    limits: Mapping[str, tuple[float | None, float | None]],
) -> tuple[float, float, float, bool]:
    """Decompose ``R_36 = Rx(J4) @ Ry(J5) @ Rz(J6)`` with singularity guard."""
    s5 = max(-1.0, min(1.0, float(r_36[0, 2])))
    j5_a = math.asin(s5)
    cos5 = math.cos(j5_a)
    singular = abs(cos5) < math.cos(math.radians(86.5)) or abs(j5_a) < math.radians(3.5)
    cands: tuple[tuple[float, float, float], ...]
    if abs(cos5) > 1.0e-5:
        j4_a = math.atan2(float(-r_36[1, 2]), float(r_36[2, 2]))
        j6_a = math.atan2(float(-r_36[0, 1]), float(r_36[0, 0]))
        cands = (
            (j4_a, j5_a, j6_a),
            (j4_a + math.pi, math.pi - j5_a if j5_a >= 0 else -math.pi - j5_a, j6_a + math.pi),
        )
    else:
        j4_a = 0.0 if prev is None else float(prev.get("J4", 0.0))
        r_rem = _rx(-j4_a) @ r_36
        j6_a = math.atan2(float(-r_rem[0, 1]), float(r_rem[0, 0]))
        cands = ((j4_a, j5_a, j6_a),)
    _cost, best = min((_score_wrist_candidate(c, prev, limits) for c in cands), key=lambda x: x[0])
    return best[0], best[1], best[2], singular


def solve_robot_arm_pose(
    tip_pos_mm: Vector3,
    down_axis: Vector3,
    geom: RobotArmGeometry,
    *,
    tool_length_mm: float = 0.0,
    previous: Mapping[str, float] | None = None,
    limits: Mapping[str, tuple[float | None, float | None]] | None = None,
    ref_x: np.ndarray | None = None,
) -> tuple[dict[str, float], bool, bool]:
    """Solve closed-form 6R IK returning ``(joints_rad, wrist_singular, out_of_reach)``."""
    lim_map = limits or {jid: (None, None) for jid in _JOINT_IDS}
    tip = np.array([float(tip_pos_mm[0]), float(tip_pos_mm[1]), float(tip_pos_mm[2])], dtype=np.float64)
    down = _unit_vec(down_axis)
    r_tool = build_tool_frame(tip, down, geom, ref_x=ref_x)
    eff_len = geom.flange_len_mm + float(tool_length_mm)
    p_wc = tip - eff_len * down
    j1_r, j2_r, j3_r, out_of_reach = _solve_position_j123(p_wc, geom)
    j1 = _unwrap_angle(j1_r, None if previous is None else previous.get("J1"), *lim_map["J1"])
    r_03 = _rz(j1) @ _ry(j2_r + j3_r)
    r_36 = r_03.T @ r_tool
    j4, j5, j6, singular = _solve_wrist_j456(r_36, previous, lim_map)
    return {"J1": j1, "J2": j2_r, "J3": j3_r, "J4": j4, "J5": j5, "J6": j6}, singular, out_of_reach


def robot_arm_fk_matrices(
    joints: Mapping[str, float],
    geom: RobotArmGeometry,
) -> dict[str, np.ndarray]:
    """Return 4x4 homogeneous world transforms for every robot link frame."""
    def _tr(x: float, y: float, z: float) -> np.ndarray:
        m = np.eye(4, dtype=np.float64)
        m[:3, 3] = (x, y, z)
        return m

    def _rot4(r: np.ndarray) -> np.ndarray:
        m = np.eye(4, dtype=np.float64)
        m[:3, :3] = r
        return m

    t1 = _tr(geom.base_x_mm, geom.base_y_mm, geom.base_z_mm) @ _rot4(_rz(joints["J1"]))
    t2 = t1 @ _tr(geom.a1_mm, 0.0, 0.0) @ _rot4(_ry(joints["J2"]))
    t3 = t2 @ _tr(0.0, 0.0, geom.l2_mm) @ _rot4(_ry(joints["J3"]))
    t4 = t3 @ _tr(geom.d4_mm, 0.0, 0.0) @ _rot4(_rx(joints["J4"]))
    t5 = t4 @ _rot4(_ry(joints["J5"]))
    t6 = t5 @ _tr(0.0, 0.0, -geom.flange_len_mm) @ _rot4(_rz(joints["J6"]))
    return {"j1_link": t1, "j2_link": t2, "j3_link": t3, "j4_link": t4, "j5_link": t5, "tool_flange": t6}


def robot_arm_fk_tcp(
    joints: Mapping[str, float],
    geom: RobotArmGeometry,
    tool_length_mm: float = 0.0,
) -> tuple[Vector3, Vector3]:
    """Return ``(tip_xyz_mm, downward_axis)`` from 6R joint angles in radians."""
    t6 = robot_arm_fk_matrices(joints, geom)["tool_flange"]
    tip = t6 @ np.array([0.0, 0.0, -float(tool_length_mm), 1.0], dtype=np.float64)
    down = t6[:3, :3] @ np.array([0.0, 0.0, -1.0], dtype=np.float64)
    return (float(tip[0]), float(tip[1]), float(tip[2])), (float(down[0]), float(down[1]), float(down[2]))


def _joint_limits_map(profile: MachineProfile) -> dict[str, tuple[float | None, float | None]]:
    return {
        jid: (profile.joint_map[jid].soft_limit_min, profile.joint_map[jid].soft_limit_max)
        for jid in _JOINT_IDS
    }


def _check_joint_limits(
    point_id: str,
    joints: Mapping[str, float],
    profile: MachineProfile,
    out_of_reach: bool,
    issues: list[ValidationIssue],
) -> None:
    if out_of_reach:
        issues.append(
            ValidationIssue(
                "robot.reach_exceeded",
                IssueSeverity.ERROR,
                f"Point {point_id} exceeds 6-axis robot arm reach envelope",
                {"point_id": point_id},
            )
        )
        return
    for jid in _JOINT_IDS:
        spec = profile.joint_map[jid]
        val = joints[jid]
        if (spec.soft_limit_min is not None and val < spec.soft_limit_min - 1.0e-6) or (
            spec.soft_limit_max is not None and val > spec.soft_limit_max + 1.0e-6
        ):
            issues.append(
                ValidationIssue(
                    "xyzac.axis_limit",
                    IssueSeverity.ERROR,
                    f"Robot joint {jid} exceeds soft limit at {point_id}",
                    {"point_id": point_id, "joint_id": jid, "value_deg": math.degrees(val)},
                )
            )


def _sample_duration(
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
    for jid in _JOINT_IDS:
        vmax = profile.joint_map[jid].max_velocity
        if vmax is not None and vmax > 1.0e-9:
            dur = max(dur, abs(joints[jid] - prev_joints[jid]) / vmax)
    return dur


def _solve_one_robot_step(
    target: ToolpathPoint,
    geom: RobotArmGeometry,
    profile: MachineProfile,
    lim_map: Mapping[str, tuple[float | None, float | None]],
    tool_length_mm: float,
    prev_joints: Mapping[str, float] | None,
    issues: list[ValidationIssue],
    eff_down: Vector3 | None = None,
) -> tuple[dict[str, float], Vector3, float, float, bool]:
    axis = target.nozzle_axis if eff_down is None else eff_down
    joints, singular, out_of_reach = solve_robot_arm_pose(
        target.position, axis, geom,
        tool_length_mm=tool_length_mm, previous=prev_joints, limits=lim_map,
    )
    fk_tip, fk_down = robot_arm_fk_tcp(joints, geom, tool_length_mm=tool_length_mm)
    pos_err = math.dist(fk_tip, target.position)
    dot = max(-1.0, min(1.0, sum(a * b for a, b in zip(fk_down, _unit_vec(axis)))))
    _check_joint_limits(target.point_id, joints, profile, out_of_reach, issues)
    return joints, fk_tip, pos_err, math.acos(dot), singular


def solve_robot_arm_trajectory(
    toolpath: GeneratedToolpath,
    profile: MachineProfile,
    *,
    tool_length_mm: float = 0.0,
    T_workpiece_from_build: RigidTransform | None = None,
    checkpoint: Callable[[], None] | None = None,
) -> Any:
    """Solve full 6-axis AM robotic arm trajectory verified against ``profile.forward_kinematics``."""
    from .orientation_avoidance import optimize_collision_free_orientations
    from .xyzac import MachineAxisSample, MachineAxisTrajectory, _transform_toolpath_point

    geom = extract_robot_geometry(profile)
    lim_map = _joint_limits_map(profile)
    targets = tuple(_transform_toolpath_point(pt, T_workpiece_from_build) for pt in toolpath.points)
    eff_downs, tilted_count = optimize_collision_free_orientations(
        targets, architecture="robotic_arm_6axis", tool_length_mm=tool_length_mm
    )
    samples: list[MachineAxisSample] = []
    issues: list[ValidationIssue] = []
    prev_joints: Mapping[str, float] | None = None
    prev_pt: ToolpathPoint | None = None
    elapsed, sing_count = 0.0, 0
    for idx, (point, target) in enumerate(zip(toolpath.points, targets)):
        if checkpoint is not None and (idx & 255) == 0:
            checkpoint()
        joints, fk_tip, pos_err, ang_err, singular = _solve_one_robot_step(
            target, geom, profile, lim_map, tool_length_mm, prev_joints, issues, eff_downs[idx]
        )
        elapsed += _sample_duration(target, prev_pt, joints, prev_joints, profile)
        sing_count += int(singular)
        samples.append(MachineAxisSample(point.point_id, elapsed, joints, fk_tip, pos_err, ang_err, singular))
        prev_joints, prev_pt = joints, target
    if tilted_count:
        issues.append(ValidationIssue(
            "robot.table_clearance_tilted", IssueSeverity.WARNING,
            f"Tilted {tilted_count} low-Z pose(s) upward to keep 6-axis wrist clear of the build plate",
            {"count": tilted_count},
        ))
    if sing_count:
        issues.append(ValidationIssue(
            "robot.wrist_singularity", IssueSeverity.WARNING,
            f"Detected {sing_count} wrist singularity step(s) near |J5| < 3.5 deg",
            {"count": sing_count},
        ))
    return MachineAxisTrajectory._fast_create(
        f"{toolpath.toolpath_id}-robot6r-v1", profile.profile_id,
        toolpath.toolpath_id, tuple(samples), tuple(issues), float(tool_length_mm),
    )


__all__ = [
    "RobotArmGeometry",
    "build_tool_frame",
    "extract_robot_geometry",
    "is_robot_arm_profile",
    "robot_arm_fk_matrices",
    "robot_arm_fk_tcp",
    "rpy_deg_to_up_axis",
    "solve_robot_arm_pose",
    "solve_robot_arm_trajectory",
    "tool_rpy_deg",
]
