"""6-axis AM robotic arm reach, joint-limit, jump, pedestal, and wrist simulation check."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from ..kinematics.robot_arm import (
    RobotArmGeometry,
    extract_robot_geometry,
    robot_arm_fk_matrices,
    solve_robot_arm_pose,
)

_JOINT_IDS: tuple[str, ...] = ("J1", "J2", "J3", "J4", "J5", "J6")
_DEP_JUMP_RAD = math.radians(20.0)
_AIR_JUMP_RAD = math.radians(45.0)
_LINK_CAPSULES: tuple[tuple[str, str, str, float], ...] = (
    ("j2_link", "j3_link", "upper_arm", 36.0),
    ("j3_link", "j4_link", "forearm", 28.0),
    ("j5_link", "tool_flange", "wrist", 22.0),
)


def _extract_limits(machine_profile: Any | None) -> dict[str, tuple[float | None, float | None]]:
    jm = getattr(machine_profile, "joint_map", None) or {}
    return {
        jid: (
            None if jid not in jm else jm[jid].soft_limit_min,
            None if jid not in jm else jm[jid].soft_limit_max,
        )
        for jid in _JOINT_IDS
    }


def _pedestal_cylinder(machine_profile: Any | None) -> tuple[float, float]:
    for bs in getattr(machine_profile, "build_surfaces", ()) or ():
        diam = getattr(bs, "diameter_mm", None)
        if isinstance(diam, (int, float)) and diam > 0.0:
            thick = float(getattr(bs, "thickness_mm", None) or 12.0)
            return 0.5 * float(diam), max(12.0, thick + 180.0)
    return 160.0, 220.0


def _find_violated_joint(
    joints: dict[str, float],
    limits: dict[str, tuple[float | None, float | None]],
) -> str | None:
    for jid, (lo, hi) in limits.items():
        val = joints[jid]
        if (lo is not None and val < lo - 1.0e-5) or (hi is not None and val > hi + 1.0e-5):
            return jid
    return None


def _make_limit_issue(
    issue_cls: type[Any],
    idx: int,
    line_no: int,
    layer: int,
    tip: tuple[float, float, float],
    joints: dict[str, float],
    violated_jid: str | None,
) -> Any:
    if violated_jid is None:
        return issue_cls(
            step_index=idx, line_number=line_no, layer=layer, kind="limit", severity="error",
            title_zh="机械臂工作空间超限", title_en="Robot Arm Reach Exceeded",
            detail_zh=f"TCP ({tip[0]:.1f}, {tip[1]:.1f}, {tip[2]:.1f}) 超出臂展包络",
            detail_en=f"TCP ({tip[0]:.1f}, {tip[1]:.1f}, {tip[2]:.1f}) outside reach",
            tcp_xyz=tip, a_deg=math.degrees(joints["J5"]), c_deg=math.degrees(joints["J6"]),
        )
    deg = math.degrees(joints[violated_jid])
    return issue_cls(
        step_index=idx, line_number=line_no, layer=layer, kind="limit", severity="error",
        title_zh=f"机械臂关节 {violated_jid} 超限",
        title_en=f"Robot Joint {violated_jid} Limit Exceeded",
        detail_zh=f"{violated_jid}={deg:.1f}° 超出允许行程",
        detail_en=f"{violated_jid}={deg:.1f}° outside joint limit",
        tcp_xyz=tip, a_deg=math.degrees(joints["J5"]), c_deg=math.degrees(joints["J6"]),
    )


def _check_joint_jump(
    issue_cls: type[Any],
    idx: int,
    line_no: int,
    layer: int,
    tip: tuple[float, float, float],
    joints: dict[str, float],
    prev_j: dict[str, float] | None,
    is_extrude: bool,
) -> Any | None:
    if prev_j is None:
        return None
    worst_jid, worst_dj = max(
        ((jid, abs(joints[jid] - prev_j[jid])) for jid in _JOINT_IDS),
        key=lambda item: item[1],
    )
    thresh = _DEP_JUMP_RAD if is_extrude else _AIR_JUMP_RAD
    if worst_dj <= thresh:
        return None
    dj_deg = math.degrees(worst_dj)
    sev = "error" if (is_extrude and dj_deg > 45.0) else "warning"
    if is_extrude:
        t_zh, t_en = "机械臂挤出关节突变", "Robot Extrusion Joint Jump"
    else:
        t_zh, t_en = "机械臂空移关节跨步过大", "Large Robot Air-Travel Joint Jump"
    return issue_cls(
        step_index=idx, line_number=line_no, layer=layer, kind="singularity", severity=sev,
        title_zh=t_zh, title_en=t_en,
        detail_zh=f"{worst_jid} 跳变 Δ={dj_deg:.1f}°",
        detail_en=f"{worst_jid} jump d={dj_deg:.1f}°",
        tcp_xyz=tip, a_deg=math.degrees(joints["J5"]), c_deg=math.degrees(joints["J6"]),
    )


def _check_wrist_singularity(
    issue_cls: type[Any],
    idx: int,
    line_no: int,
    layer: int,
    tip: tuple[float, float, float],
    joints: dict[str, float],
    prev_j: dict[str, float] | None,
) -> Any | None:
    if prev_j is None:
        return None
    dw = abs(joints["J4"] - prev_j["J4"]) + abs(joints["J6"] - prev_j["J6"])
    if dw <= math.radians(25.0):
        return None
    j5_deg = math.degrees(joints["J5"])
    return issue_cls(
        step_index=idx, line_number=line_no, layer=layer, kind="singularity", severity="warning",
        title_zh="机械臂腕部奇异 (J5≈0°)", title_en="Robot Wrist Singularity (J5≈0°)",
        detail_zh=f"J5={j5_deg:.1f}°, ΔJ4+ΔJ6={math.degrees(dw):.1f}°",
        detail_en=f"J5={j5_deg:.1f}°, dJ4+dJ6={math.degrees(dw):.1f}°",
        tcp_xyz=tip, a_deg=j5_deg, c_deg=math.degrees(joints["J6"]),
    )


def _seg_hits_pedestal(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    cap_r: float,
    ped_r: float,
    ped_h: float,
) -> bool:
    for f in (0.0, 0.25, 0.5, 0.75, 1.0):
        x = p0[0] + (p1[0] - p0[0]) * f
        y = p0[1] + (p1[1] - p0[1]) * f
        z = p0[2] + (p1[2] - p0[2]) * f
        if -ped_h <= z <= cap_r and math.hypot(x, y) < ped_r + cap_r:
            return True
    return False


def _seg_hits_aabb(
    p0: tuple[float, float, float],
    p1: tuple[float, float, float],
    bmin: tuple[float, float, float],
    bmax: tuple[float, float, float],
    cap_r: float,
) -> bool:
    for f in (0.0, 0.25, 0.5, 0.75, 1.0):
        x = p0[0] + (p1[0] - p0[0]) * f
        y = p0[1] + (p1[1] - p0[1]) * f
        z = p0[2] + (p1[2] - p0[2]) * f
        nx = min(bmax[0], max(bmin[0], x))
        ny = min(bmax[1], max(bmin[1], y))
        nz = min(bmax[2], max(bmin[2], z))
        dx, dy, dz = x - nx, y - ny, z - nz
        if dx * dx + dy * dy + dz * dz < cap_r * cap_r:
            return True
    return False


def _check_arm_capsules(
    joints: dict[str, float],
    geom: RobotArmGeometry,
    ped_r: float,
    ped_h: float,
    part_box: tuple[tuple[float, float, float], tuple[float, float, float]] | None,
) -> str | None:
    mats = robot_arm_fk_matrices(joints, geom)
    pts = {k: (float(m[0, 3]), float(m[1, 3]), float(m[2, 3])) for k, m in mats.items()}
    for a_key, b_key, label, cap_r in _LINK_CAPSULES:
        pa, pb = pts[a_key], pts[b_key]
        if _seg_hits_pedestal(pa, pb, cap_r, ped_r, ped_h):
            return f"{label}:pedestal"
        if part_box is not None and _seg_hits_aabb(pa, pb, part_box[0], part_box[1], cap_r):
            return f"{label}:part"
    return None


def _update_part_box(
    part_box: tuple[list[float], list[float]] | None,
    tip: tuple[float, float, float],
) -> tuple[list[float], list[float]]:
    if part_box is None:
        return [tip[0], tip[1], tip[2]], [tip[0], tip[1], tip[2]]
    lo, hi = part_box
    for ax in range(3):
        if tip[ax] < lo[ax]:
            lo[ax] = tip[ax]
        if tip[ax] > hi[ax]:
            hi[ax] = tip[ax]
    return lo, hi


def _make_capsule_issue(
    issue_cls: type[Any],
    idx: int,
    line_no: int,
    layer: int,
    tip: tuple[float, float, float],
    joints: dict[str, float],
    hit_tag: str,
) -> Any:
    link_name, target = hit_tag.split(":", 1)
    is_ped = target == "pedestal"
    return issue_cls(
        step_index=idx, line_number=line_no, layer=layer, kind="collision", severity="error",
        title_zh=f"机械臂连杆与{'固定热床底座' if is_ped else '已沉积工件'}碰撞",
        title_en=f"Robot {link_name}-{'Pedestal' if is_ped else 'Part'} Collision",
        detail_zh=f"{link_name} 包络干涉{'热床立柱' if is_ped else '已打印零件包围盒'}",
        detail_en=f"{link_name} capsule interferes with {'stationary pedestal' if is_ped else 'deposited part AABB'}",
        tcp_xyz=tip, a_deg=math.degrees(joints["J5"]), c_deg=math.degrees(joints["J6"]),
    )


def _record_step_issues(
    issue_cls: type[Any],
    idx: int,
    line_no: int,
    layer: int,
    tip: tuple[float, float, float],
    joints: dict[str, float],
    prev_j: dict[str, float] | None,
    is_extrude: bool,
    singular: bool,
    out_of_reach: bool,
    limits: dict[str, tuple[float | None, float | None]],
    geom: RobotArmGeometry,
    ped_r: float,
    ped_h: float,
    part_box: tuple[tuple[float, float, float], tuple[float, float, float]] | None,
    state: list[int],
    sing_issues: list[Any],
    limit_issues: list[Any],
    alerts: set[int],
) -> None:
    bad_jid = None if out_of_reach else _find_violated_joint(joints, limits)
    if out_of_reach or bad_jid is not None:
        alerts.add(idx)
        if idx - state[1] >= 10:
            state[1] = idx
            limit_issues.append(_make_limit_issue(issue_cls, idx, line_no, layer, tip, joints, bad_jid))
    jump_iss = _check_joint_jump(issue_cls, idx, line_no, layer, tip, joints, prev_j, is_extrude)
    if jump_iss is not None:
        alerts.add(idx)
        if idx - state[0] >= 12:
            state[0] = idx
            sing_issues.append(jump_iss)
    elif singular and is_extrude:
        s_iss = _check_wrist_singularity(issue_cls, idx, line_no, layer, tip, joints, prev_j)
        if s_iss is not None:
            alerts.add(idx)
            if idx - state[0] >= 12:
                state[0] = idx
                sing_issues.append(s_iss)
    cap_hit = _check_arm_capsules(joints, geom, ped_r, ped_h, part_box)
    if cap_hit is not None:
        alerts.add(idx)
        if idx - state[2] >= 12:
            state[2] = idx
            limit_issues.append(_make_capsule_issue(issue_cls, idx, line_no, layer, tip, joints, cap_hit))


def check_robot_arm_motion(
    ends: np.ndarray,
    up_axes: np.ndarray,
    is_dep: np.ndarray,
    layers: np.ndarray,
    lines: np.ndarray,
    machine_profile: Any | None,
    issue_cls: type[Any],
    *,
    tool_length_mm: float = 12.5,
) -> tuple[list[Any], list[Any], set[int]]:
    """Verify every step sequentially for reach, J1..J6 limits, jumps, wrist singularity, and links."""
    n = int(ends.shape[0])
    if n == 0:
        return [], [], set()
    geom = extract_robot_geometry(machine_profile)
    limits = _extract_limits(machine_profile)
    ped_r, ped_h = _pedestal_cylinder(machine_profile)
    sing_issues: list[Any] = []
    limit_issues: list[Any] = []
    alerts: set[int] = set()
    prev_j: dict[str, float] | None = None
    part_box: tuple[list[float], list[float]] | None = None
    state = [-20, -20, -20]  # last_sing, last_lim, last_cap
    for idx in range(n):
        tip = (float(ends[idx, 0]), float(ends[idx, 1]), float(ends[idx, 2]))
        down = (float(-up_axes[idx, 0]), float(-up_axes[idx, 1]), float(-up_axes[idx, 2]))
        joints, singular, out_of_reach = solve_robot_arm_pose(
            tip, down, geom, tool_length_mm=tool_length_mm, previous=prev_j, limits=limits
        )
        frozen_box = (
            None
            if part_box is None
            else ((part_box[0][0], part_box[0][1], part_box[0][2]),
                  (part_box[1][0], part_box[1][1], part_box[1][2]))
        )
        _record_step_issues(
            issue_cls, idx, int(lines[idx]), int(layers[idx]), tip, joints, prev_j,
            bool(is_dep[idx]), singular, out_of_reach, limits, geom, ped_r, ped_h,
            frozen_box, state, sing_issues, limit_issues, alerts,
        )
        if bool(is_dep[idx]):
            part_box = _update_part_box(part_box, tip)
        prev_j = joints
    return sing_issues, limit_issues, alerts


__all__ = ["check_robot_arm_motion"]
