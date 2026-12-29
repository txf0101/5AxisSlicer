"""General multi-architecture 5-axis, 4-axis, and 3-axis IK solver.

Supports:
- Table-Table (AC, BC, or general 2-rotary workpiece chains)
- Head-Table (BC, AC, or general 1-tool + 1-workpiece rotary chains)
- Head-Head (AB, BC, or general 2-rotary tool chains)
- 1-rotary (4-axis) and 0-rotary (3-axis Cartesian) fallback with tilt diagnostics
"""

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


def _clamp_joint(val: float, lo: float | None, hi: float | None) -> float:
    if lo is not None and val < lo:
        return lo
    if hi is not None and val > hi:
        return hi
    return val


def _rot_vec(axis: Vector3, v: Vector3, angle: float) -> Vector3:
    ux, uy, uz = axis
    c, s = math.cos(angle), math.sin(angle)
    dot = ux * v[0] + uy * v[1] + uz * v[2]
    cx = uy * v[2] - uz * v[1]
    cy = uz * v[0] - ux * v[2]
    cz = ux * v[1] - uy * v[0]
    om = 1.0 - c
    return (
        v[0] * c + cx * s + ux * dot * om,
        v[1] * c + cy * s + uy * dot * om,
        v[2] * c + cz * s + uz * dot * om,
    )


def _unit_v3(v: Vector3) -> Vector3:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n <= 1.0e-12:
        return (0.0, 0.0, -1.0)
    return (v[0] / n, v[1] / n, v[2] / n)


def _dot3(a: Vector3, b: Vector3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _classify_rotary_topology(profile: MachineProfile) -> tuple[str, tuple[JointSpec, ...]]:
    rotaries = tuple(j for j in profile.joints if j.joint_type == "rotary")
    n = len(rotaries)
    if n == 0:
        return "cartesian", ()
    if n == 1:
        return "single_rotary", rotaries
    sides = {j.motion_side for j in rotaries[:2]}
    if sides == {"workpiece"}:
        return "table_table", rotaries[:2]
    if sides == {"tool"}:
        return "head_head", rotaries[:2]
    return "head_table", rotaries[:2]


def _axis_kind(joint: JointSpec) -> str:
    ax = _unit_v3(joint.axis_direction)
    vals = (abs(ax[0]), abs(ax[1]), abs(ax[2]))
    idx = vals.index(max(vals))
    return ("x", "y", "z")[idx]


def _solve_head_table_analytic(
    d_wp: Vector3,
    fixed_axis: Vector3,
    j1: JointSpec,
    j2: JointSpec,
    prev_q2: float,
) -> list[tuple[float, float]]:
    tool_j, wp_j = (j1, j2) if j1.motion_side == "tool" else (j2, j1)
    tk, wk = _axis_kind(tool_j), _axis_kind(wp_j)
    if tk == "y" and wk == "z":
        raw = _branches_ht_bc(d_wp, prev_q2)
    elif tk == "x" and wk == "z":
        raw = _branches_ht_ac(d_wp, prev_q2)
    else:
        return _branches_generic_2rot(d_wp, fixed_axis, j1, j2, "head_table", prev_q2)
    return raw if j1.joint_id == tool_j.joint_id else [(q2, q1) for q1, q2 in raw]


def _solve_pair_analytic(
    d_wp: Vector3,
    fixed_axis: Vector3,
    j1: JointSpec,
    j2: JointSpec,
    topology: str,
    prev_q2: float = 0.0,
) -> list[tuple[float, float]]:
    """Return base ``(q1, q2)`` branch pairs for AC/BC/AB table-table, head-table, or head-head."""
    if topology == "head_table":
        return _solve_head_table_analytic(d_wp, fixed_axis, j1, j2, prev_q2)
    k1, k2 = _axis_kind(j1), _axis_kind(j2)
    if topology == "head_head":
        if (k1, k2) == ("x", "y"):
            return _branches_hh_ab(d_wp)
        if (k1, k2) == ("y", "x"):
            return [(q2, q1) for q1, q2 in _branches_hh_ab(d_wp)]
        if (k1, k2) == ("y", "z"):
            return _branches_hh_bc(d_wp)
        return _branches_generic_2rot(d_wp, fixed_axis, j1, j2, topology, prev_q2)
    if (k1, k2) == ("x", "z"):
        return _branches_tt_ac(d_wp, prev_q2)
    if (k1, k2) == ("y", "z"):
        return _branches_tt_bc(d_wp, prev_q2)
    return _branches_generic_2rot(d_wp, fixed_axis, j1, j2, topology, prev_q2)


def _branches_ht_bc(d_wp: Vector3, prev_c: float) -> list[tuple[float, float]]:
    qx, qy, qz = d_wp
    b_abs = math.acos(_clamp(-qz, -1.0, 1.0))
    if math.sin(b_abs) <= 1.0e-6:
        return [(0.0, prev_c)]
    return [(+b_abs, math.atan2(qy, -qx)), (-b_abs, math.atan2(-qy, qx))]


def _branches_ht_ac(d_wp: Vector3, prev_c: float) -> list[tuple[float, float]]:
    qx, qy, qz = d_wp
    a_abs = math.acos(_clamp(-qz, -1.0, 1.0))
    if math.sin(a_abs) <= 1.0e-6:
        return [(0.0, prev_c)]
    return [(+a_abs, math.atan2(-qx, qy)), (-a_abs, math.atan2(qx, -qy))]


def _branches_tt_ac(d_wp: Vector3, prev_c: float) -> list[tuple[float, float]]:
    qx, qy, qz = d_wp
    a_abs = math.acos(_clamp(-qz, -1.0, 1.0))
    if math.sin(a_abs) <= 1.0e-6:
        return [(0.0, prev_c)]
    return [(+a_abs, math.atan2(-qx, -qy)), (-a_abs, math.atan2(qx, qy))]


def _branches_tt_bc(d_wp: Vector3, prev_c: float) -> list[tuple[float, float]]:
    qx, qy, qz = d_wp
    b_abs = math.acos(_clamp(-qz, -1.0, 1.0))
    if math.sin(b_abs) <= 1.0e-6:
        return [(0.0, prev_c)]
    return [(+b_abs, math.atan2(-qy, qx)), (-b_abs, math.atan2(qy, -qx))]


def _branches_hh_ab(d_wp: Vector3) -> list[tuple[float, float]]:
    # Rx(A) @ Ry(B) @ (0, 0, -1) = (-sin B, sin A cos B, -cos A cos B)
    qx, qy, qz = d_wp
    b1 = math.asin(_clamp(-qx, -1.0, 1.0))
    b2 = math.pi - b1 if b1 >= 0.0 else -math.pi - b1
    out: list[tuple[float, float]] = []
    for b in (b1, b2):
        cb = math.cos(b)
        if abs(cb) <= 1.0e-6:
            out.append((0.0, b))
        else:
            a = math.atan2(qy / cb, -qz / cb)
            out.append((a, b))
    return out


def _branches_hh_bc(d_wp: Vector3) -> list[tuple[float, float]]:
    # Ry(B) @ Rz(C) @ (0, 0, -1) -> fallback to numeric when non-trivial
    qx, qy, qz = d_wp
    b_abs = math.acos(_clamp(-qz, -1.0, 1.0))
    if math.sin(b_abs) <= 1.0e-6:
        return [(0.0, 0.0)]
    return [(+b_abs, math.atan2(qy, qx)), (-b_abs, math.atan2(-qy, -qx))]


def _rot_err_2(
    q1: float,
    q2: float,
    d_wp: Vector3,
    fixed_axis: Vector3,
    j1: JointSpec,
    j2: JointSpec,
    topology: str,
) -> float:
    a1, a2 = _unit_v3(j1.axis_direction), _unit_v3(j2.axis_direction)
    if topology == "head_head":
        cur = _rot_vec(a1, _rot_vec(a2, fixed_axis, q2), q1)
        return 1.0 - _clamp(_dot3(cur, d_wp), -1.0, 1.0)
    if topology == "head_table":
        tool_j, wp_j = (j1, j2) if j1.motion_side == "tool" else (j2, j1)
        qt, qw = (q1, q2) if j1.motion_side == "tool" else (q2, q1)
        lhs = _rot_vec(_unit_v3(wp_j.axis_direction), d_wp, qw)
        rhs = _rot_vec(_unit_v3(tool_j.axis_direction), fixed_axis, qt)
        return 1.0 - _clamp(_dot3(lhs, rhs), -1.0, 1.0)
    lhs = _rot_vec(a1, _rot_vec(a2, d_wp, q2), q1)
    return 1.0 - _clamp(_dot3(lhs, fixed_axis), -1.0, 1.0)


def _branches_generic_2rot(
    d_wp: Vector3,
    fixed_axis: Vector3,
    j1: JointSpec,
    j2: JointSpec,
    topology: str,
    prev_q2: float,
) -> list[tuple[float, float]]:
    """Coarse-to-fine grid search fallback for arbitrary non-orthogonal 2-rotary axes."""
    best = (0.0, prev_q2)
    best_e = math.inf
    for g1 in range(-12, 13):
        q1 = g1 * (math.pi / 12.0)
        for g2 in range(-12, 13):
            q2 = g2 * (math.pi / 12.0)
            e = _rot_err_2(q1, q2, d_wp, fixed_axis, j1, j2, topology)
            if e < best_e:
                best_e, best = e, (q1, q2)
    q1, q2 = best
    step = math.pi / 24.0
    for _ in range(18):
        for s1, s2 in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1)):
            c1, c2 = q1 + s1 * step, q2 + s2 * step
            e = _rot_err_2(c1, c2, d_wp, fixed_axis, j1, j2, topology)
            if e < best_e:
                best_e, q1, q2 = e, c1, c2
        step *= 0.5
    return [(q1, q2)]


def _solve_single_rotary(
    d_wp: Vector3, fixed_axis: Vector3, joint: JointSpec
) -> float:
    ax = _unit_v3(joint.axis_direction)
    lo = -math.pi if joint.soft_limit_min is None else joint.soft_limit_min
    hi = math.pi if joint.soft_limit_max is None else joint.soft_limit_max
    best_q, best_e = _clamp_joint(0.0, lo, hi), math.inf
    for i in range(73):
        q = lo + (hi - lo) * (i / 72.0)
        vec = _rot_vec(ax, d_wp, q) if joint.motion_side == "workpiece" else _rot_vec(ax, fixed_axis, q)
        tgt = fixed_axis if joint.motion_side == "workpiece" else d_wp
        err = 1.0 - _clamp(_dot3(vec, tgt), -1.0, 1.0)
        if err < best_e:
            best_e, best_q = err, q
    return best_q


def _linear_joint_ids(profile: MachineProfile) -> tuple[str, ...]:
    ids = tuple(j.joint_id for j in profile.joints if j.joint_type == "linear")
    if {"X", "Y", "Z"}.issubset(ids):
        return ("X", "Y", "Z")
    return ids[:3]


def _solve_bc_linear_fast(
    target_pos: Vector3,
    profile: MachineProfile,
    rotary: Mapping[str, float],
    tool_length_mm: float,
) -> tuple[dict[str, float], Vector3] | None:
    if not is_head_table_bc_profile(profile):
        return None
    jm = profile.joint_map
    if any(jm[ax].motion_side != "tool" for ax in ("X", "Y", "Z")):
        return None
    bx, by, bz = jm["B"].rotation_center_mm
    cx, cy, _cz = jm["C"].rotation_center_mm
    if abs(bx) > 1e-9 or abs(by) > 1e-9 or abs(cx) > 1e-9 or abs(cy) > 1e-9:
        return None
    if any(jm[ax].zero_offset != 0.0 for ax in ("X", "Y", "Z", "B", "C")):
        return None
    b_r, c_r = float(rotary["B"]), float(rotary["C"])
    cc, sc = math.cos(c_r), math.sin(c_r)
    px, py, pz = target_pos
    rx, ry = cc * px - sc * py, sc * px + cc * py
    sb, cb = math.sin(b_r), math.cos(b_r)
    eff = bz + float(tool_length_mm)
    joints = {"X": rx + eff * sb, "Y": ry, "Z": pz + eff * cb - bz, "B": b_r, "C": c_r}
    return joints, (rx, ry, pz)


def _solve_general_linear(
    target_pos: Vector3,
    profile: MachineProfile,
    rotary: Mapping[str, float],
    tool_length_mm: float,
) -> tuple[dict[str, float], Vector3]:
    """Solve linear joints via exact 3x3 Jacobian honoring ``rotation_center_mm`` and offsets."""
    fast = _solve_bc_linear_fast(target_pos, profile, rotary, tool_length_mm)
    if fast is not None:
        return fast
    assert profile.workpiece_link_id is not None and profile.tool_link_id is not None
    lin_ids = _linear_joint_ids(profile)
    zero_lin = {**rotary, **{ax: 0.0 for ax in lin_ids}}
    tf0 = profile.forward_kinematics(zero_lin)
    p_wp0 = np.array(tf0[profile.workpiece_link_id].transform_point(target_pos), dtype=np.float64)
    p_tip0 = np.array(tf0[profile.tool_link_id].transform_point((0.0, 0.0, -tool_length_mm)), dtype=np.float64)
    rhs = p_wp0 - p_tip0
    if not lin_ids:
        contact = tf0[profile.tool_link_id].transform_point((0.0, 0.0, -tool_length_mm))
        return dict(rotary), contact
    mat = np.zeros((3, len(lin_ids)), dtype=np.float64)
    for col, ax in enumerate(lin_ids):
        probe = dict(zero_lin)
        probe[ax] = 1.0
        tf1 = profile.forward_kinematics(probe)
        d_wp = np.array(tf1[profile.workpiece_link_id].transform_point(target_pos)) - p_wp0
        d_tip = np.array(tf1[profile.tool_link_id].transform_point((0.0, 0.0, -tool_length_mm))) - p_tip0
        mat[:, col] = d_tip - d_wp
    q_lin = np.linalg.solve(mat, rhs) if len(lin_ids) == 3 else np.linalg.lstsq(mat, rhs, rcond=None)[0]
    joints = {**rotary, **{ax: float(q_lin[i]) for i, ax in enumerate(lin_ids)}}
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
    na = _unit_v3(target.nozzle_axis)
    dot = _clamp(_dot3(_unit_v3(axis_wp), na), -1.0, 1.0)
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


def _table_radius(profile: MachineProfile) -> float | None:
    for surf in getattr(profile, "build_surfaces", ()) or ():
        d = getattr(surf, "diameter_mm", None)
        if d is not None and float(d) > 0.0:
            return 0.5 * float(d)
    return None


def _smooth_2rot_pole_cone(
    rotary_seq: list[tuple[float, float]],
    cone_rad: float = math.radians(3.0),
    whip_rad: float = math.radians(20.0),
) -> list[tuple[float, float]]:
    if len(rotary_seq) < 3:
        return rotary_seq
    need = any(
        (abs(a[0]) < cone_rad or abs(b[0]) < cone_rad) and abs(b[1] - a[1]) > whip_rad
        for a, b in zip(rotary_seq, rotary_seq[1:])
    )
    if not need:
        return rotary_seq
    out = list(rotary_seq)
    i = 0
    while i < len(out):
        if abs(out[i][0]) >= cone_rad:
            i += 1
            continue
        start = i
        while i < len(out) and abs(out[i][0]) < cone_rad:
            i += 1
        end = i
        c0 = out[start - 1][1] if start > 0 else out[min(end, len(out) - 1)][1]
        c1 = out[end][1] if end < len(out) else c0
        delta = ((c1 - c0 + math.pi) % (2.0 * math.pi)) - math.pi
        for k in range(start, end):
            u = (k - start + 1) / float(end - start + 1)
            out[k] = (out[k][0], c0 + u * delta)
    return out


def _solve_2rotary_sequence(
    targets: tuple[ToolpathPoint, ...],
    eff_downs: list[Vector3] | None,
    j1: JointSpec,
    j2: JointSpec,
    topology: str,
    fixed_axis: Vector3,
    prescribed_angles_rad: Mapping[str, float] | None,
) -> tuple[list[tuple[float, float]], list[bool]]:
    from .viterbi_ik import ViterbiWeights, solve_viterbi_2rotary

    branches_seq: list[list[tuple[float, float]]] = []
    pref_q2: list[float | None] = []
    singular_flags: list[bool] = []
    prev_q2 = 0.0
    for idx, target in enumerate(targets):
        axis = _unit_v3(target.nozzle_axis) if eff_downs is None else eff_downs[idx]
        p_ang = None if prescribed_angles_rad is None else float(prescribed_angles_rad[target.point_id])
        ref2 = prev_q2 if p_ang is None else p_ang
        branches = _solve_pair_analytic(axis, fixed_axis, j1, j2, topology, ref2)
        branches_seq.append(branches)
        pref_q2.append(p_ang)
        singular_flags.append(len(branches) == 1 and abs(branches[0][0]) <= 1.0e-5)
        prev_q2 = ref2
    has_pref = any(v is not None for v in pref_q2)
    solved = solve_viterbi_2rotary(
        branches_seq,
        (j1.soft_limit_min, j1.soft_limit_max),
        (j2.soft_limit_min, j2.soft_limit_max),
        preferred_q2_seq=pref_q2 if has_pref else None,
        weights=ViterbiWeights(joint_weights=(1.0, 1.0), flip_penalty=0.25, margin_weight=0.04),
    )
    if not has_pref:
        solved = _smooth_2rot_pole_cone(solved)
    return solved, singular_flags


def _solve_cartesian_trajectory(
    toolpath: GeneratedToolpath,
    targets: tuple[ToolpathPoint, ...],
    profile: MachineProfile,
    tool_length_mm: float,
    fixed_axis: Vector3,
    checkpoint: Callable[[], None] | None,
) -> Any:
    from .xyzac import MachineAxisSample, MachineAxisTrajectory

    samples: list[MachineAxisSample] = []
    issues: list[ValidationIssue] = []
    prev_j: Mapping[str, float] | None = None
    prev_p: ToolpathPoint | None = None
    elapsed = 0.0
    tilt_limit = math.radians(1.0)
    for idx, (point, target) in enumerate(zip(toolpath.points, targets)):
        if checkpoint is not None and (idx & 127) == 0:
            checkpoint()
        joints, contact = _solve_general_linear(target.position, profile, {}, tool_length_mm)
        pos_err, ang_err = _fk_check_general(target, profile, joints, tool_length_mm)
        if ang_err > tilt_limit:
            issues.append(
                ValidationIssue(
                    "kinematics.cartesian_tilt_unsupported",
                    IssueSeverity.ERROR,
                    f"Non-vertical nozzle tilt ({math.degrees(ang_err):.1f} deg) unsupported on 3-axis Cartesian machine at {point.point_id}",
                    {"point_id": point.point_id, "tilt_deg": math.degrees(ang_err)},
                )
            )
        elapsed += _sample_dt(target, prev_p, joints, prev_j, profile)
        _check_axis_limits(point.point_id, joints, profile, issues)
        samples.append(MachineAxisSample(point.point_id, elapsed, joints, contact, pos_err, ang_err, False))
        prev_j, prev_p = joints, target
    del fixed_axis
    return MachineAxisTrajectory._fast_create(
        f"{toolpath.toolpath_id}-cart-v1",
        profile.profile_id,
        toolpath.toolpath_id,
        tuple(samples),
        tuple(issues),
        float(tool_length_mm),
    )


def _solve_general_rotary_step(
    target: ToolpathPoint,
    profile: MachineProfile,
    is_bc: bool,
    fixed_axis: Vector3,
    prev_j: Mapping[str, float] | None,
    pref_c: float | None,
    eff_down: Vector3 | None = None,
) -> tuple[dict[str, float], bool, float, bool]:
    """Legacy single-step helper kept for callers expecting per-point BC/i3-AC solves."""
    from .xyzac import _solve_rotary

    if is_bc:
        nom = _unit_v3(target.nozzle_axis)
        axis = nom if eff_down is None else eff_down
        branches = _branches_ht_bc(axis, 0.0 if prev_j is None else float(prev_j.get("C", 0.0)))
        from .viterbi_ik import solve_viterbi_2rotary

        b_j, c_j = profile.joint_map["B"], profile.joint_map["C"]
        b_v, c_v = solve_viterbi_2rotary(
            [branches],
            (b_j.soft_limit_min, b_j.soft_limit_max),
            (c_j.soft_limit_min, c_j.soft_limit_max),
            preferred_q2_seq=[pref_c] if pref_c is not None else None,
        )[0]
        tilted = math.dist(axis, nom) > 1.0e-4
        return {"B": b_v, "C": c_v}, len(branches) == 1 and abs(b_v) < 1e-6, b_v, tilted
    rotary, singular = _solve_rotary(
        target, profile.joint_map["A"], profile.joint_map["C"], fixed_axis, prev_j,
        preferred_c=pref_c,
    )
    return rotary, singular, rotary["A"], False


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
    """Solve exact IK for 0-, 1-, and all 2-rotary 5-axis machine topologies."""
    from .orientation_avoidance import optimize_collision_free_orientations
    from .xyzac import MachineAxisTrajectory, _transform_toolpath_point

    fixed_axis = _unit_v3(fixed_machine_nozzle_axis)
    targets = tuple(_transform_toolpath_point(pt, T_workpiece_from_build) for pt in toolpath.points)
    topology, rot_specs = _classify_rotary_topology(profile)
    if topology == "cartesian":
        return _solve_cartesian_trajectory(toolpath, targets, profile, tool_length_mm, fixed_axis, checkpoint)

    is_bc = is_head_table_bc_profile(profile)
    eff_downs = (
        optimize_collision_free_orientations(
            targets,
            architecture="head_table_bc",
            tool_length_mm=tool_length_mm,
            table_radius_mm=_table_radius(profile),
        )[0]
        if is_bc
        else None
    )
    rot_dicts, sing_flags = _compute_rotary_sequence(
        targets, eff_downs, topology, rot_specs, fixed_axis, prescribed_angles_rad
    )
    samples, issues, clamped_count, first_clamped_id = _build_general_samples(
        toolpath.points, targets, eff_downs, rot_dicts, sing_flags,
        profile, tool_length_mm, prescribed_angles_rad, angular_velocity_rad_s, checkpoint,
    )
    if clamped_count > 0:
        code = "bc.tilt_clamped_to_limit" if is_bc else "kinematics.tilt_clamped_to_limit"
        issues.append(ValidationIssue(code, IssueSeverity.WARNING, first_clamped_id, {"count": clamped_count}))
    tag = "bc" if is_bc else topology
    return MachineAxisTrajectory._fast_create(
        f"{toolpath.toolpath_id}-{tag}-v1",
        profile.profile_id, toolpath.toolpath_id, tuple(samples), tuple(issues), float(tool_length_mm),
    )


def _compute_rotary_sequence(
    targets: tuple[ToolpathPoint, ...],
    eff_downs: list[Vector3] | None,
    topology: str,
    rot_specs: tuple[JointSpec, ...],
    fixed_axis: Vector3,
    prescribed_angles_rad: Mapping[str, float] | None,
) -> tuple[list[dict[str, float]], list[bool]]:
    if topology == "single_rotary":
        j0 = rot_specs[0]
        return [
            {j0.joint_id: _solve_single_rotary(_unit_v3(t.nozzle_axis), fixed_axis, j0)}
            for t in targets
        ], [False] * len(targets)
    j1, j2 = rot_specs[0], rot_specs[1]
    pairs, flags = _solve_2rotary_sequence(
        targets, eff_downs, j1, j2, topology, fixed_axis, prescribed_angles_rad
    )
    return [{j1.joint_id: q1, j2.joint_id: q2} for q1, q2 in pairs], flags


def _build_general_samples(
    orig_points: tuple[ToolpathPoint, ...],
    targets: tuple[ToolpathPoint, ...],
    eff_downs: list[Vector3] | None,
    rot_dicts: list[dict[str, float]],
    sing_flags: list[bool],
    profile: MachineProfile,
    tool_length_mm: float,
    prescribed_angles_rad: Mapping[str, float] | None,
    angular_velocity_rad_s: float | None,
    checkpoint: Callable[[], None] | None,
) -> tuple[list[Any], list[ValidationIssue], int, str]:
    from .xyzac import MachineAxisSample

    samples: list[Any] = []
    issues: list[ValidationIssue] = []
    prev_j: Mapping[str, float] | None = None
    prev_p: ToolpathPoint | None = None
    prev_phase: float | None = None
    elapsed, clamped_count, first_clamped_id = 0.0, 0, ""
    for idx, (point, target, rotary, singular) in enumerate(
        zip(orig_points, targets, rot_dicts, sing_flags)
    ):
        if checkpoint is not None and (idx & 127) == 0:
            checkpoint()
        phase = None if prescribed_angles_rad is None else float(prescribed_angles_rad[point.point_id])
        if eff_downs is not None and math.dist(eff_downs[idx], _unit_v3(target.nozzle_axis)) > 1.0e-4:
            clamped_count += 1
            first_clamped_id = first_clamped_id or point.point_id
        joints, contact = _solve_general_linear(target.position, profile, rotary, tool_length_mm)
        pos_err, ang_err = _fk_check_general(target, profile, joints, tool_length_mm)
        if ang_err > math.radians(0.5):
            clamped_count += 1
            first_clamped_id = first_clamped_id or point.point_id
        dt = _sample_dt(target, prev_p, joints, prev_j, profile)
        if phase is not None and prev_phase is not None and angular_velocity_rad_s:
            dt = max(dt, abs(phase - prev_phase) / angular_velocity_rad_s, 1.0e-6)
        elapsed += dt
        _check_axis_limits(point.point_id, joints, profile, issues)
        samples.append(MachineAxisSample(point.point_id, elapsed, joints, contact, pos_err, ang_err, singular))
        prev_j, prev_p, prev_phase = joints, target, phase
    return samples, issues, clamped_count, first_clamped_id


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
    """Return a solved trajectory for robot, BC, head-head, 4-axis, or 3-axis profiles."""
    from .robot_arm import is_robot_arm_profile, solve_robot_arm_trajectory

    if is_robot_arm_profile(profile):
        return solve_robot_arm_trajectory(
            toolpath,
            profile,
            tool_length_mm=tool_length_mm,
            T_workpiece_from_build=T_workpiece_from_build,
            checkpoint=checkpoint,
        )
    if not is_standard_xyzac_tool_linear(profile):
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


__all__ = [
    "dispatch_non_standard_trajectory",
    "is_head_table_bc_profile",
    "is_standard_xyzac_tool_linear",
    "solve_general_5axis_trajectory",
]
