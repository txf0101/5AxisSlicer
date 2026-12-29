"""Cross-architecture workpiece pose reconstruction and exact target IK.

Converts G-code lines between any pair of supported 5/6-axis architectures:
``corexy_ac``, ``own_ac``, ``generic_xyzac``, ``i3_ac``, ``head_table_bc``,
``robotic_arm_6axis``, and ``cartesian``.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any

from ..models import Vector3


@dataclass(frozen=True, slots=True)
class SourceMetadata:
    """Header-derived source machine geometry metadata."""

    src_arch: str = ""
    tool_length_mm: float = 12.5
    pivot_arm_mm: float | None = None
    has_explicit_arch: bool = False
    has_tool_length: bool = False


def _map_profile_id_to_arch(text: str) -> str:
    low = text.lower()
    if "robot-6axis" in low or "robotic_arm" in low or "6axis" in low or "6r" in low:
        return "robotic_arm_6axis"
    if "head-table-bc" in low or "head_table_bc" in low:
        return "head_table_bc"
    if "i3-ac" in low or "i3_ac" in low:
        return "i3_ac"
    if "corexy-ac" in low or "corexy_ac" in low:
        return "corexy_ac"
    if "generic_xyzac" in low or "generic-xyzac" in low:
        return "generic_xyzac"
    if "own_ac" in low or "own-ac" in low:
        return "own_ac"
    return ""


def _parse_arch_from_profile_comment(payload: str) -> str:
    try:
        data = json.loads(payload)
        if isinstance(data, dict):
            candidates = (
                str(data.get("machine_profile_id", "")),
                str(data.get("id", "")),
                str(data.get("controller_family", "")),
            )
            for cand in candidates:
                arch = _map_profile_id_to_arch(cand)
                if arch:
                    return arch
    except ValueError:
        pass
    return _map_profile_id_to_arch(payload)


def sniff_source_metadata(gcode_text: str) -> SourceMetadata:
    """Extract architecture, tool length, and pivot arm from G-code header comments."""
    src_arch = ""
    tool_len = 12.5
    pivot_arm: float | None = None
    has_tool_len = False
    for line in gcode_text[:16384].splitlines()[:60]:
        s = line.strip()
        if not s.startswith(";"):
            continue
        body = s[1:].strip()
        if body.startswith("MACHINE_ARCHITECTURE "):
            src_arch = body.split(None, 1)[1].strip().lower()
        elif body.startswith(("CONTROLLER_PROFILE ", "MACHINE_PROFILE ")) and not src_arch:
            src_arch = _parse_arch_from_profile_comment(body.split(None, 1)[1].strip())
        elif body.startswith("TOOL_LENGTH_MM "):
            try:
                tool_len = float(body.split(None, 1)[1].strip())
                has_tool_len = True
            except ValueError:
                pass
        elif body.startswith("PIVOT_ARM_MM "):
            try:
                pivot_arm = float(body.split(None, 1)[1].strip())
            except ValueError:
                pass
    return SourceMetadata(
        src_arch=src_arch,
        tool_length_mm=tool_len,
        pivot_arm_mm=pivot_arm,
        has_explicit_arch=bool(src_arch),
        has_tool_length=has_tool_len,
    )


def _rot_x(p: Vector3, ang: float) -> Vector3:
    c, s = math.cos(ang), math.sin(ang)
    return (p[0], c * p[1] - s * p[2], s * p[1] + c * p[2])


def _rot_z(p: Vector3, ang: float) -> Vector3:
    c, s = math.cos(ang), math.sin(ang)
    return (c * p[0] - s * p[1], s * p[0] + c * p[1], p[2])


def canonical_ac_down_wp(a_rad: float, c_rad: float) -> Vector3:
    """Exact workpiece downward nozzle axis for canonical table-table AC ``(A, C)``.

    ``up_wp = Rz(-C) @ Rx(-A) @ (0, 0, 1) = (sin A * sin C, sin A * cos C, cos A)``
    so ``down_wp = (-sin A * sin C, -sin A * cos C, -cos A)``.
    """
    sa = math.sin(a_rad)
    return (-sa * math.sin(c_rad), -sa * math.cos(c_rad), -math.cos(a_rad))


def reconstruct_workpiece_pose(
    src_arch: str,
    x: float,
    y: float,
    z: float,
    tilt_deg: float,
    platter_deg: float,
    tool_length_mm: float,
    pivot_arm_mm: float,
    *,
    has_uvw: bool = False,
    uvw_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    robot_j456_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    machine_profile: Any | None = None,
) -> tuple[Vector3, Vector3]:
    """Invert *src_arch* forward kinematics returning ``(p_workpiece, nozzle_up_wp)``."""
    arch = src_arch or "corexy_ac"
    if arch == "robotic_arm_6axis":
        from ..kinematics.robot_arm import (
            extract_robot_geometry,
            robot_arm_fk_tcp,
            rpy_deg_to_up_axis,
        )

        if has_uvw:
            geom = extract_robot_geometry(machine_profile)
            j_rad = {
                "J1": math.radians(uvw_deg[0]),
                "J2": math.radians(uvw_deg[1]),
                "J3": math.radians(uvw_deg[2]),
                "J4": math.radians(robot_j456_deg[0]),
                "J5": math.radians(robot_j456_deg[1]),
                "J6": math.radians(robot_j456_deg[2]),
            }
            tip, down = robot_arm_fk_tcp(j_rad, geom, tool_length_mm)
            return tip, (-down[0], -down[1], -down[2])
        up = rpy_deg_to_up_axis(robot_j456_deg[0], robot_j456_deg[1], robot_j456_deg[2])
        return (x, y, z), (float(up[0]), float(up[1]), float(up[2]))

    if arch == "head_table_bc":
        b_r = math.radians(tilt_deg)
        c_r = math.radians(platter_deg)
        sb, cb = math.sin(b_r), math.cos(b_r)
        eff = pivot_arm_mm + tool_length_mm
        tip = (
            x - eff * sb,
            y,
            z + pivot_arm_mm * (1.0 - cb) - tool_length_mm * cb,
        )
        return _rot_z(tip, -c_r), _rot_z((sb, 0.0, cb), -c_r)

    a_r = math.radians(tilt_deg)
    c_r = math.radians(platter_deg)
    y_tip = -y if arch == "i3_ac" else y
    tip = (x, y_tip, z - tool_length_mm)
    p_wp = _rot_z(_rot_x(tip, -a_r), -c_r)
    dn = canonical_ac_down_wp(a_r, c_r)
    return p_wp, (-dn[0], -dn[1], -dn[2])


def _pick_continuous_branch(
    branches: tuple[tuple[float, float], ...],
    prev_rotary: tuple[float, float],
) -> tuple[float, float]:
    prev_t, prev_c = prev_rotary
    best_t, best_c = branches[0]
    best_cost = math.inf
    two_pi = 2.0 * math.pi
    for t_b, c_b in branches:
        c_u = c_b + two_pi * round((prev_c - c_b) / two_pi)
        cost = abs(t_b - prev_t) + abs(c_u - prev_c)
        if cost < best_cost:
            best_cost = cost
            best_t, best_c = t_b, c_u
    return best_t, best_c


def solve_target_ac(
    p_wp: Vector3,
    up_wp: Vector3,
    tool_length_mm: float,
    moving_y_bed: bool,
    prev_rotary_deg: tuple[float, float],
) -> tuple[float, float, float, float, float]:
    """Solve exact target AC/i3-AC ``(X, Y, Z, A_deg, C_deg)`` from workpiece pose."""
    ux, uy, uz = up_wp
    uz_c = max(-1.0, min(1.0, uz))
    a_abs = math.acos(uz_c)
    prev_rad = (math.radians(prev_rotary_deg[0]), math.radians(prev_rotary_deg[1]))
    if math.sin(a_abs) <= 1.0e-7:
        a_r, c_r = 0.0, prev_rad[1]
    else:
        branches = ((a_abs, math.atan2(ux, uy)), (-a_abs, math.atan2(-ux, -uy)))
        a_r, c_r = _pick_continuous_branch(branches, prev_rad)
    p_rot = _rot_x(_rot_z(p_wp, c_r), a_r)
    y_out = -p_rot[1] if moving_y_bed else p_rot[1]
    return p_rot[0], y_out, p_rot[2] + tool_length_mm, math.degrees(a_r), math.degrees(c_r)


def solve_target_bc(
    p_wp: Vector3,
    up_wp: Vector3,
    tool_length_mm: float,
    pivot_arm_mm: float,
    prev_rotary_deg: tuple[float, float],
) -> tuple[float, float, float, float, float]:
    """Solve exact target Head-Table BC ``(X, Y, Z, B_deg, C_deg)`` from workpiece pose."""
    ux, uy, uz = up_wp
    uz_c = max(-1.0, min(1.0, uz))
    b_abs = math.acos(uz_c)
    prev_rad = (math.radians(prev_rotary_deg[0]), math.radians(prev_rotary_deg[1]))
    if math.sin(b_abs) <= 1.0e-7:
        b_r, c_r = 0.0, prev_rad[1]
    else:
        branches = ((b_abs, math.atan2(-uy, ux)), (-b_abs, math.atan2(uy, -ux)))
        b_r, c_r = _pick_continuous_branch(branches, prev_rad)
    p_rot = _rot_z(p_wp, c_r)
    eff = pivot_arm_mm + tool_length_mm
    sb, cb = math.sin(b_r), math.cos(b_r)
    x_out = p_rot[0] + eff * sb
    z_out = p_rot[2] + eff * cb - pivot_arm_mm
    return x_out, p_rot[1], z_out, math.degrees(b_r), math.degrees(c_r)


def canonical_arch_key(arch: str) -> str:
    """Normalize aliases so ``own_ac`` / ``generic_xyzac`` map to ``corexy_ac`` table math."""
    low = (arch or "").strip().lower()
    if low in ("own_ac", "generic_xyzac", ""):
        return "corexy_ac"
    return low


def is_cross_arch(src_arch: str, target_arch: str, has_explicit_arch: bool) -> bool:
    """Return True when source and target represent different physical kinematic topologies."""
    if not has_explicit_arch:
        return False
    return canonical_arch_key(src_arch) != canonical_arch_key(target_arch)


def transpile_pose_between_archs(
    src_arch: str,
    target_arch: str,
    x: float,
    y: float,
    z: float,
    tilt_deg: float,
    platter_deg: float,
    src_tool_len_mm: float,
    src_pivot_arm_mm: float,
    dst_pivot_arm_mm: float,
    prev_out_rotary_deg: tuple[float, float],
    *,
    has_uvw: bool = False,
    uvw_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    robot_j456_deg: tuple[float, float, float] = (0.0, 0.0, 0.0),
    machine_profile: Any | None = None,
) -> tuple[float, float, float, float, float]:
    """Convert a single pose from *src_arch* to *target_arch* via exact workpiece frame."""
    p_wp, up_wp = reconstruct_workpiece_pose(
        src_arch, x, y, z, tilt_deg, platter_deg, src_tool_len_mm, src_pivot_arm_mm,
        has_uvw=has_uvw, uvw_deg=uvw_deg, robot_j456_deg=robot_j456_deg,
        machine_profile=machine_profile,
    )
    if target_arch == "head_table_bc":
        return solve_target_bc(p_wp, up_wp, src_tool_len_mm, dst_pivot_arm_mm, prev_out_rotary_deg)
    if target_arch == "i3_ac":
        return solve_target_ac(p_wp, up_wp, src_tool_len_mm, True, prev_out_rotary_deg)
    if target_arch == "cartesian":
        return p_wp[0], p_wp[1], p_wp[2] + src_tool_len_mm, 0.0, 0.0
    return solve_target_ac(p_wp, up_wp, src_tool_len_mm, False, prev_out_rotary_deg)


__all__ = [
    "SourceMetadata",
    "canonical_ac_down_wp",
    "canonical_arch_key",
    "is_cross_arch",
    "reconstruct_workpiece_pose",
    "sniff_source_metadata",
    "solve_target_ac",
    "solve_target_bc",
    "transpile_pose_between_archs",
]
