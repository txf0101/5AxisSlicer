"""6-axis AM robotic arm reach, joint-limit, and wrist-singularity simulation check."""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from ..kinematics.robot_arm import extract_robot_geometry, solve_robot_arm_pose


def _extract_limits(machine_profile: Any | None) -> dict[str, tuple[float | None, float | None]]:
    jm = getattr(machine_profile, "joint_map", None) or {}
    return {
        f"J{i}": (
            None if f"J{i}" not in jm else jm[f"J{i}"].soft_limit_min,
            None if f"J{i}" not in jm else jm[f"J{i}"].soft_limit_max,
        )
        for i in range(1, 7)
    }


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
    """Verify reach envelope, J1..J6 soft limits, and J5 wrist singularities."""
    n = int(ends.shape[0])
    if n == 0:
        return [], [], set()
    geom = extract_robot_geometry(machine_profile)
    limits = _extract_limits(machine_profile)
    stride = max(1, n // 4_000)
    indices = sorted(set(range(0, n, stride)) | {n - 1})
    sing_issues: list[Any] = []
    limit_issues: list[Any] = []
    alerts: set[int] = set()
    prev_j: dict[str, float] | None = None
    last_sing, last_lim = -20, -20
    for idx in indices:
        tip = (float(ends[idx, 0]), float(ends[idx, 1]), float(ends[idx, 2]))
        down = (float(-up_axes[idx, 0]), float(-up_axes[idx, 1]), float(-up_axes[idx, 2]))
        joints, singular, out_of_reach = solve_robot_arm_pose(
            tip, down, geom, tool_length_mm=tool_length_mm, previous=prev_j, limits=limits
        )
        bad_jid = None if out_of_reach else _find_violated_joint(joints, limits)
        if out_of_reach or bad_jid is not None:
            alerts.add(idx)
            if idx - last_lim >= 10:
                last_lim = idx
                limit_issues.append(_make_limit_issue(issue_cls, idx, int(lines[idx]), int(layers[idx]), tip, joints, bad_jid))
        if singular and bool(is_dep[idx]):
            s_iss = _check_wrist_singularity(issue_cls, idx, int(lines[idx]), int(layers[idx]), tip, joints, prev_j)
            if s_iss is not None:
                alerts.add(idx)
                if idx - last_sing >= 12:
                    last_sing = idx
                    sing_issues.append(s_iss)
        prev_j = joints
    return sing_issues, limit_issues, alerts


__all__ = ["check_robot_arm_motion"]
