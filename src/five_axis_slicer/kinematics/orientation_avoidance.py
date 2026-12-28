"""Accessibility-cone + incremental IPW voxel + build-plate orientation optimizer."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from ..models import Vector3


def _norm3(v: Vector3) -> Vector3:
    n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if n <= 1.0e-12:
        return (0.0, 0.0, 1.0)
    return (v[0] / n, v[1] / n, v[2] / n)


def _dot3(a: Vector3, b: Vector3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross3(a: Vector3, b: Vector3) -> Vector3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _ang_rad(a: Vector3, b: Vector3) -> float:
    return math.acos(max(-1.0, min(1.0, _dot3(a, b))))


def head_clearance_rings(architecture: str, tool_length_mm: float = 12.5) -> tuple[tuple[float, float], ...]:
    """Return conservative ``(radius_mm, height_mm)`` rings along upward tool axis."""
    if architecture == "robotic_arm_6axis":
        return (
            (10.0, 14.5),
            (14.0, 26.0),
            (22.0, 42.0),
            (38.0, 65.0 + float(tool_length_mm)),
        )
    return ((9.5, 14.5), (14.0, 24.0))


def _table_penetration(
    tip_z: float,
    up_z: float,
    rings: tuple[tuple[float, float], ...],
    margin_mm: float = 4.0,
) -> float:
    """Return max penetration below ``Z = margin_mm`` across all head clearance rings."""
    sin_tilt = math.sqrt(max(0.0, 1.0 - up_z * up_z))
    worst = 0.0
    for r, h in rings:
        ring_min_z = tip_z + h * up_z - r * sin_tilt
        pen = margin_mm - ring_min_z
        if pen > worst:
            worst = pen
    return worst


def _ipw_penetration(
    tip: Vector3,
    up: Vector3,
    rings: tuple[tuple[float, float], ...],
    ipw_voxels: set[tuple[int, int, int]],
    voxel_mm: float = 8.0,
) -> float:
    """Return max ring penetration against occupied IPW voxels (excluding tip vicinity)."""
    if not ipw_voxels:
        return 0.0
    inv_v = 1.0 / voxel_mm
    worst = 0.0
    for r, h in rings:
        if h < 12.0:
            continue
        cx, cy, cz = tip[0] + h * up[0], tip[1] + h * up[1], tip[2] + h * up[2]
        if math.sqrt((cx - tip[0]) ** 2 + (cy - tip[1]) ** 2 + (cz - tip[2]) ** 2) < 10.0:
            continue
        ix0, iy0, iz0 = int(math.floor(cx * inv_v)), int(math.floor(cy * inv_v)), int(math.floor(cz * inv_v))
        r_chk = r + 0.5 * voxel_mm
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    key = (ix0 + dx, iy0 + dy, iz0 + dz)
                    if key not in ipw_voxels:
                        continue
                    vx, vy, vz = (key[0] + 0.5) * voxel_mm, (key[1] + 0.5) * voxel_mm, (key[2] + 0.5) * voxel_mm
                    if (vx - tip[0]) ** 2 + (vy - tip[1]) ** 2 + (vz - tip[2]) ** 2 < 64.0:
                        continue
                    d = math.sqrt((vx - cx) ** 2 + (vy - cy) ** 2 + (vz - cz) ** 2)
                    if d < r_chk:
                        pen = r_chk - d
                        if pen > worst:
                            worst = pen
    return worst


def _accessibility_basis(up_nom: Vector3) -> tuple[Vector3, Vector3]:
    """Return ``(t_yaw, t_pitch)`` orthonormal basis with ``t_pitch`` tilted toward +Z."""
    world_z = (0.0, 0.0, 1.0)
    raw_yaw = _cross3(world_z, up_nom)
    if math.sqrt(_dot3(raw_yaw, raw_yaw)) <= 1.0e-6:
        raw_yaw = _cross3((0.0, 1.0, 0.0), up_nom)
    t_yaw = _norm3(raw_yaw)
    t_pitch = _norm3(_cross3(t_yaw, up_nom))
    if t_pitch[2] < 0.0:
        t_pitch = (-t_pitch[0], -t_pitch[1], -t_pitch[2])
    return t_yaw, t_pitch


def _accessibility_candidates(
    up_nom: Vector3,
    max_pitch_deg: float,
    allow_yaw: bool,
) -> list[Vector3]:
    """Sample candidate upward tool vectors inside the local accessibility cone."""
    t_yaw, t_pitch = _accessibility_basis(up_nom)
    pitches: tuple[float, ...] = (0.0, 6.0, 12.0, 18.0, 24.0, 30.0)
    if max_pitch_deg >= 40.0:
        pitches = (*pitches, 38.0, 46.0)
    yaws = (0.0, -14.0, 14.0, -28.0, 28.0) if allow_yaw else (0.0,)
    out: list[Vector3] = []
    for dp_deg in pitches:
        if dp_deg > max_pitch_deg + 1.0e-6:
            continue
        dp = math.radians(dp_deg)
        cp, sp = math.cos(dp), math.sin(dp)
        for dy_deg in yaws:
            dy = math.radians(dy_deg)
            cy, sy = math.cos(dy), math.sin(dy)
            cand = (
                up_nom[0] * cp * cy + t_pitch[0] * sp + t_yaw[0] * cp * sy,
                up_nom[1] * cp * cy + t_pitch[1] * sp + t_yaw[1] * cp * sy,
                up_nom[2] * cp * cy + t_pitch[2] * sp + t_yaw[2] * cp * sy,
            )
            out.append(_norm3(cand))
    return out


def _choose_best_up(
    tip: Vector3,
    up_nom: Vector3,
    prev_up: Vector3 | None,
    rings: tuple[tuple[float, float], ...],
    ipw_voxels: set[tuple[int, int, int]],
    max_pitch_deg: float,
    allow_yaw: bool,
    voxel_mm: float,
) -> tuple[Vector3, bool]:
    tbl0 = _table_penetration(tip[2], up_nom[2], rings)
    ipw0 = _ipw_penetration(tip, up_nom, rings, ipw_voxels, voxel_mm)
    if tbl0 <= 0.0 and ipw0 <= 0.0:
        return up_nom, False
    best_up, best_cost = up_nom, math.inf
    for cand in _accessibility_candidates(up_nom, max_pitch_deg, allow_yaw):
        tbl_pen = _table_penetration(tip[2], cand[2], rings)
        if 1000.0 * tbl_pen >= best_cost:
            continue
        pen = tbl_pen + _ipw_penetration(tip, cand, rings, ipw_voxels, voxel_mm)
        dev = _ang_rad(cand, up_nom)
        smooth = 0.0 if prev_up is None else _ang_rad(cand, prev_up)
        cost = 1000.0 * pen + dev * dev + 1.5 * smooth * smooth
        if cost < best_cost:
            best_cost, best_up = cost, cand
    return best_up, (_ang_rad(best_up, up_nom) > 1.0e-4)


def _smooth_adjusted_ups(ups: list[Vector3], adjusted: list[bool]) -> list[Vector3]:
    """Apply light 3-point smoothing on adjusted spans to keep transitions continuous."""
    n = len(ups)
    if n < 3:
        return ups
    out = list(ups)
    for i in range(1, n - 1):
        if adjusted[i]:
            a, b, c = ups[i - 1], ups[i], ups[i + 1]
            out[i] = _norm3((0.2 * a[0] + 0.6 * b[0] + 0.2 * c[0], 0.2 * a[1] + 0.6 * b[1] + 0.2 * c[1], 0.2 * a[2] + 0.6 * b[2] + 0.2 * c[2]))
    return out


def optimize_collision_free_orientations(
    targets: Sequence[Any],
    *,
    architecture: str,
    tool_length_mm: float = 12.5,
    max_pitch_deg: float | None = None,
    voxel_mm: float = 8.0,
) -> tuple[list[Vector3], int]:
    """Compute smooth collision-free downward nozzle axes across *targets*."""
    if not targets:
        return [], 0
    is_robot = architecture == "robotic_arm_6axis"
    pitch_lim = (46.0 if is_robot else 30.0) if max_pitch_deg is None else float(max_pitch_deg)
    rings = head_clearance_rings(architecture, tool_length_mm)
    ipw_voxels: set[tuple[int, int, int]] = set()
    inv_v = 1.0 / voxel_mm
    ups: list[Vector3] = []
    adjusted: list[bool] = []
    prev_up: Vector3 | None = None
    last_tip: Vector3 | None = None
    last_nom: Vector3 = (0.0, 0.0, 1.0)
    last_chosen: Vector3 = (0.0, 0.0, 1.0)
    last_changed = False
    for pt in targets:
        tip: Vector3 = (float(pt.position[0]), float(pt.position[1]), float(pt.position[2]))
        dn = _norm3((float(pt.nozzle_axis[0]), float(pt.nozzle_axis[1]), float(pt.nozzle_axis[2])))
        up_nom = (-dn[0], -dn[1], -dn[2])
        if last_tip is not None and math.dist(tip, last_tip) < 2.0 and _dot3(up_nom, last_nom) >= 0.9985:
            chosen, changed = last_chosen, last_changed
        else:
            chosen, changed = _choose_best_up(
                tip, up_nom, prev_up, rings, ipw_voxels, pitch_lim, is_robot, voxel_mm
            )
            last_tip, last_nom, last_chosen, last_changed = tip, up_nom, chosen, changed
        ups.append(chosen)
        adjusted.append(changed)
        prev_up = chosen
        if getattr(pt, "point_type", "") == "deposition":
            ipw_voxels.add((int(math.floor(tip[0] * inv_v)), int(math.floor(tip[1] * inv_v)), int(math.floor(tip[2] * inv_v))))
    adj_count = sum(adjusted)
    if adj_count > 0:
        ups = _smooth_adjusted_ups(ups, adjusted)
    return [(-u[0], -u[1], -u[2]) for u in ups], adj_count


__all__ = ["head_clearance_rings", "optimize_collision_free_orientations"]
