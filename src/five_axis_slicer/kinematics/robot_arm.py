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


def _solve_position_j123_branches(
    p_wc: np.ndarray,
    geom: RobotArmGeometry,
) -> list[tuple[float, float, float, bool]]:
    """Enumerate up to 4 analytic (shoulder x elbow) ``(J1, J2, J3, out_of_reach)`` tuples."""
    dx = float(p_wc[0] - geom.base_x_mm)
    dy = float(p_wc[1] - geom.base_y_mm)
    rho = math.hypot(dx, dy)
    z = float(p_wc[2] - geom.base_z_mm)
    l2, d4 = geom.l2_mm, geom.d4_mm
    max_reach = l2 + d4 - 1.0e-3
    min_reach = abs(l2 - d4) + 1.0e-3
    shoulders = (
        ((math.atan2(dy, dx), rho - geom.a1_mm), (math.atan2(-dy, -dx), -rho - geom.a1_mm))
        if rho > 1.0e-6
        else ((0.0, -geom.a1_mm),)
    )
    branches: list[tuple[float, float, float, bool]] = []
    for j1, r in shoulders:
        dist = math.sqrt(r * r + z * z)
        oor = dist > max_reach or dist < min_reach
        dist_c = max(min_reach, min(max_reach, dist))
        cos_g = max(-1.0, min(1.0, (dist_c * dist_c - l2 * l2 - d4 * d4) / (2.0 * l2 * d4)))
        gamma = math.acos(cos_g)
        alpha = math.atan2(r, z)
        for sign_g in (1.0, -1.0):
            g_s = sign_g * gamma
            delta = math.atan2(d4 * math.sin(g_s), l2 + d4 * math.cos(g_s))
            branches.append((j1, alpha - delta, g_s - math.pi * 0.5, oor))
    return branches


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


def _wrist_branches_j456(
    r_36: np.ndarray,
    prev: Mapping[str, float] | None,
    limits: Mapping[str, tuple[float | None, float | None]],
) -> tuple[list[tuple[float, float, float]], bool]:
    """Enumerate up to 2 exact wrist solutions with smoothstep near ``Rx-Ry-Rz`` singularity."""
    s5 = max(-1.0, min(1.0, float(r_36[0, 2])))
    j5_a = math.asin(s5)
    cos5 = math.cos(j5_a)
    cone_rad = math.radians(3.5)
    # In Rx(J4) @ Ry(J5) @ Rz(J6), J4 and J6 become collinear at |J5| -> 90 deg (cos5 -> 0).
    near_collinear = abs(cos5) < math.sin(cone_rad)
    singular = near_collinear or abs(j5_a) < cone_rad
    if abs(cos5) <= 1.0e-5:
        j4_a = 0.0 if prev is None else float(prev.get("J4", 0.0))
        r_rem = _rx(-j4_a) @ r_36
        j6_a = math.atan2(float(-r_rem[0, 1]), float(r_rem[0, 0]))
        return [(j4_a, j5_a, j6_a)], True
    j4_a = math.atan2(float(-r_36[1, 2]), float(r_36[2, 2]))
    j6_a = math.atan2(float(-r_36[0, 1]), float(r_36[0, 0]))
    j5_b = math.pi - j5_a if j5_a >= 0.0 else -math.pi - j5_a
    return [(j4_a, j5_a, j6_a), (j4_a + math.pi, j5_b, j6_a + math.pi)], singular


def _all_in_limits(
    q: Mapping[str, float],
    limits: Mapping[str, tuple[float | None, float | None]],
) -> bool:
    for jid in _JOINT_IDS:
        lo, hi = limits[jid]
        v = q[jid]
        if (lo is not None and v < lo - 1.0e-6) or (hi is not None and v > hi + 1.0e-6):
            return False
    return True


def enumerate_robot_arm_branches(
    tip_pos_mm: Vector3,
    down_axis: Vector3,
    geom: RobotArmGeometry,
    *,
    tool_length_mm: float = 0.0,
    previous: Mapping[str, float] | None = None,
    limits: Mapping[str, tuple[float | None, float | None]] | None = None,
    ref_x: np.ndarray | None = None,
) -> tuple[list[tuple[dict[str, float], int, bool, bool]], np.ndarray]:
    """Enumerate up to 8 analytical shoulder x elbow x wrist IK branches."""
    lim_map = limits or {jid: (None, None) for jid in _JOINT_IDS}
    tip = np.array([float(tip_pos_mm[0]), float(tip_pos_mm[1]), float(tip_pos_mm[2])], dtype=np.float64)
    down = _unit_vec(down_axis)
    r_tool = build_tool_frame(tip, down, geom, ref_x=ref_x)
    p_wc = tip - (geom.flange_len_mm + float(tool_length_mm)) * down
    pos_branches = _solve_position_j123_branches(p_wc, geom)
    out: list[tuple[dict[str, float], int, bool, bool]] = []
    for p_idx, (j1_r, j2_r, j3_r, oor) in enumerate(pos_branches):
        j1 = _unwrap_angle(j1_r, None if previous is None else previous.get("J1"), *lim_map["J1"])
        r_36 = (_rz(j1) @ _ry(j2_r + j3_r)).T @ r_tool
        w_cands, sing = _wrist_branches_j456(r_36, previous, lim_map)
        for w_idx, raw_w in enumerate(w_cands):
            j4 = _unwrap_angle(raw_w[0], None if previous is None else previous.get("J4"), *lim_map["J4"])
            j5 = _unwrap_angle(raw_w[1], None if previous is None else previous.get("J5"), *lim_map["J5"])
            j6 = _unwrap_angle(raw_w[2], None if previous is None else previous.get("J6"), *lim_map["J6"])
            q = {"J1": j1, "J2": j2_r, "J3": j3_r, "J4": j4, "J5": j5, "J6": j6}
            out.append((q, p_idx * 2 + w_idx, sing, oor))
    return out, r_tool[:, 0]


def _score_full_branch(
    item: tuple[dict[str, float], int, bool, bool],
    previous: Mapping[str, float] | None,
    limits: Mapping[str, tuple[float | None, float | None]],
) -> float:
    q, _tag, _sing, oor = item
    penalty = (1000.0 if oor else 0.0) + (0.0 if _all_in_limits(q, limits) else 200.0)
    if previous is None:
        return penalty + 1.5 * abs(q["J1"]) + abs(q["J2"]) + abs(q["J3"]) + 0.3 * abs(q["J4"])
    return penalty + sum(abs(q[k] - previous[k]) * w for k, w in (
        ("J1", 1.5), ("J2", 1.2), ("J3", 1.0), ("J4", 0.7), ("J5", 0.7), ("J6", 0.4),
    ))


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
    """Solve closed-form 6R IK over all 8 branches returning ``(joints_rad, wrist_singular, out_of_reach)``."""
    lim_map = limits or {jid: (None, None) for jid in _JOINT_IDS}
    branches, _x_tan = enumerate_robot_arm_branches(
        tip_pos_mm, down_axis, geom,
        tool_length_mm=tool_length_mm, previous=previous, limits=lim_map, ref_x=ref_x,
    )
    best_q, _tag, singular, out_of_reach = min(
        branches, key=lambda item: _score_full_branch(item, previous, lim_map)
    )
    return best_q, singular, out_of_reach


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


def _table_radius_from_profile(profile: MachineProfile) -> float | None:
    for surf in getattr(profile, "build_surfaces", ()) or ():
        d = getattr(surf, "diameter_mm", None)
        if d is not None and float(d) > 0.0:
            return 0.5 * float(d)
    return None


def _select_robot_branch_sequence(
    targets: tuple[ToolpathPoint, ...],
    eff_downs: list[Vector3],
    geom: RobotArmGeometry,
    lim_map: Mapping[str, tuple[float | None, float | None]],
    tool_length_mm: float,
    checkpoint: Callable[[], None] | None,
) -> list[tuple[dict[str, float], bool, bool]]:
    """Use parallel-transported tool X-tangent frame + Viterbi DP over 8 branches."""
    from .viterbi_ik import ViterbiWeights, solve_viterbi_njoint

    cands_seq: list[list[tuple[float, ...]]] = []
    tags_seq: list[list[int]] = []
    meta_seq: list[list[tuple[dict[str, float], bool, bool]]] = []
    ref_x: np.ndarray | None = None
    prev_q: Mapping[str, float] | None = None
    for idx, target in enumerate(targets):
        if checkpoint is not None and (idx & 255) == 0:
            checkpoint()
        raw_branches, ref_x = enumerate_robot_arm_branches(
            target.position, eff_downs[idx], geom,
            tool_length_mm=tool_length_mm, previous=prev_q, limits=lim_map, ref_x=ref_x,
        )
        feasible = [b for b in raw_branches if (not b[3]) and _all_in_limits(b[0], lim_map)]
        active = feasible if feasible else raw_branches
        cands_seq.append([tuple(b[0][k] for k in _JOINT_IDS) for b in active])
        tags_seq.append([b[1] for b in active])
        meta_seq.append([(b[0], b[2], b[3]) for b in active])
        prev_q = min(active, key=lambda item: _score_full_branch(item, prev_q, lim_map))[0]
    weights = ViterbiWeights(
        joint_weights=(1.5, 1.2, 1.0, 0.7, 0.7, 0.4),
        flip_penalty=0.5,
        margin_weight=0.03,
        margin_eps=0.1,
    )
    chosen = solve_viterbi_njoint(
        cands_seq,
        branch_tags_seq=tags_seq,
        limits=[lim_map[k] for k in _JOINT_IDS],
        weights=weights,
    )
    return [meta_seq[t][chosen[t]] for t in range(len(targets))]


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
        targets,
        architecture="robotic_arm_6axis",
        tool_length_mm=tool_length_mm,
        table_radius_mm=_table_radius_from_profile(profile),
    )
    solved = _select_robot_branch_sequence(targets, eff_downs, geom, lim_map, tool_length_mm, checkpoint)
    samples: list[MachineAxisSample] = []
    issues: list[ValidationIssue] = []
    prev_joints: Mapping[str, float] | None = None
    prev_pt: ToolpathPoint | None = None
    elapsed, sing_count = 0.0, 0
    for point, target, (joints, singular, out_of_reach) in zip(toolpath.points, targets, solved):
        fk_tip, fk_down = robot_arm_fk_tcp(joints, geom, tool_length_mm=tool_length_mm)
        pos_err = math.dist(fk_tip, target.position)
        # Never mask unachieved FK orientation error: compare against nominal target.nozzle_axis.
        dot = max(-1.0, min(1.0, sum(a * b for a, b in zip(fk_down, _unit_vec(target.nozzle_axis)))))
        _check_joint_limits(target.point_id, joints, profile, out_of_reach, issues)
        elapsed += _sample_duration(target, prev_pt, joints, prev_joints, profile)
        sing_count += int(singular)
        samples.append(MachineAxisSample(point.point_id, elapsed, joints, fk_tip, pos_err, math.acos(dot), singular))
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
    "enumerate_robot_arm_branches",
    "extract_robot_geometry",
    "is_robot_arm_profile",
    "robot_arm_fk_matrices",
    "robot_arm_fk_tcp",
    "rpy_deg_to_up_axis",
    "solve_robot_arm_pose",
    "solve_robot_arm_trajectory",
    "tool_rpy_deg",
]
