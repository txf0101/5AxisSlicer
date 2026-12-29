"""Accessibility-cone + incremental IPW voxel + bounded build-plate orientation optimizer."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np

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


def _max_nongouging_tilt_deg(
    layer_height_mm: float = 0.2,
    orifice_diameter_mm: float = 0.4,
    flat_outer_diameter_mm: float = 1.0,
) -> float:
    """Compute FFF flat-tip annular land non-gouging tilt limit in degrees."""
    try:
        from ..manufacturing.fff_physics import max_nongouging_tilt_rad  # type: ignore[import-not-found]

        return float(
            math.degrees(
                max_nongouging_tilt_rad(
                    0.5 * float(flat_outer_diameter_mm),
                    0.5 * float(orifice_diameter_mm),
                    float(layer_height_mm),
                )
            )
        )
    except Exception:
        land_mm = max(1.0e-3, 0.5 * (float(flat_outer_diameter_mm) - float(orifice_diameter_mm)))
        return float(math.degrees(math.atan2(max(1.0e-3, float(layer_height_mm)), land_mm)))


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
    tip: Vector3,
    up_z: float,
    rings: tuple[tuple[float, float], ...],
    margin_mm: float = 4.0,
    table_radius_mm: float | None = None,
) -> float:
    """Return max penetration below ``Z = margin_mm`` over the bounded build plate."""
    if table_radius_mm is not None and table_radius_mm > 0.0:
        max_ring_r = max((r for r, _ in rings), default=0.0)
        if math.hypot(tip[0], tip[1]) > table_radius_mm + max_ring_r:
            return 0.0
    sin_tilt = math.sqrt(max(0.0, 1.0 - up_z * up_z))
    worst = 0.0
    for r, h in rings:
        ring_min_z = tip[2] + h * up_z - r * sin_tilt
        pen = margin_mm - ring_min_z
        if pen > worst:
            worst = pen
    return worst


def _ipw_penetration_centers(
    tip: Vector3,
    up: Vector3,
    rings: tuple[tuple[float, float], ...],
    centers: np.ndarray | None,
    voxel_mm: float = 8.0,
) -> float:
    """Vectorized cylindrical axial-slab ring penetration above the nozzle tip base."""
    if centers is None or centers.shape[0] == 0 or not rings:
        return 0.0
    rel: np.ndarray = centers - np.asarray(tip, dtype=np.float64)
    up_arr = np.asarray(up, dtype=np.float64)
    z_ax = rel @ up_arr
    half_v = 0.5 * voxel_mm
    active_rings = [(r, h) for r, h in rings if h >= 12.0]
    if not active_rings:
        return 0.0
    max_h = max(h for _, h in active_rings)
    z_mask = (z_ax > max(half_v, 6.0)) & (z_ax <= max_h + half_v)
    if not bool(np.any(z_mask)):
        return 0.0
    rel_f = rel[z_mask]
    z_f = z_ax[z_mask]
    rad_vec = rel_f - z_f[:, None] * up_arr
    d_rad = np.linalg.norm(rad_vec, axis=1)
    sorted_rings = sorted(active_rings, key=lambda pair: pair[1])
    worst = 0.0
    for idx, (r, h) in enumerate(sorted_rings):
        lo_gap = (h - sorted_rings[idx - 1][1]) if idx > 0 else 8.0
        hi_gap = (sorted_rings[idx + 1][1] - h) if idx + 1 < len(sorted_rings) else 8.0
        slab_half_h = max(half_v, 0.5 * max(lo_gap, hi_gap))
        slab = np.abs(z_f - h) <= slab_half_h + half_v
        if not bool(np.any(slab)):
            continue
        r_chk = r + half_v
        min_d = float(np.min(d_rad[slab]))
        if min_d < r_chk:
            pen = r_chk - min_d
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
    """Return max ring penetration against occupied IPW voxels using full head-radius search."""
    if not ipw_voxels:
        return 0.0
    centers = (np.asarray(tuple(ipw_voxels), dtype=np.float64) + 0.5) * voxel_mm
    return _ipw_penetration_centers(tip, up, rings, centers, voxel_mm)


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
    if max_pitch_deg > 30.0:
        pitches = (*pitches, min(max_pitch_deg, 33.69), 38.0, 46.0)
    yaws = (0.0, -14.0, 14.0, -28.0, 28.0, -45.0, 45.0) if allow_yaw else (0.0,)
    max_rad = math.radians(max_pitch_deg) + 1.0e-6
    out: list[Vector3] = []
    for dp_deg in pitches:
        if dp_deg > max_pitch_deg + 1.0e-6:
            continue
        dp = math.radians(dp_deg)
        cp, sp = math.cos(dp), math.sin(dp)
        for dy_deg in yaws:
            dy = math.radians(dy_deg)
            cy, sy = math.cos(dy), math.sin(dy)
            cand = _norm3(
                (
                    up_nom[0] * cp * cy + t_pitch[0] * sp + t_yaw[0] * cp * sy,
                    up_nom[1] * cp * cy + t_pitch[1] * sp + t_yaw[1] * cp * sy,
                    up_nom[2] * cp * cy + t_pitch[2] * sp + t_yaw[2] * cp * sy,
                )
            )
            if _ang_rad(cand, up_nom) <= max_rad:
                out.append(cand)
    return out


def _choose_best_up(
    tip: Vector3,
    up_nom: Vector3,
    prev_up: Vector3 | None,
    rings: tuple[tuple[float, float], ...],
    centers: np.ndarray | None,
    max_pitch_deg: float,
    allow_yaw: bool,
    voxel_mm: float,
    table_radius_mm: float | None,
) -> tuple[Vector3, bool]:
    tbl0 = _table_penetration(tip, up_nom[2], rings, table_radius_mm=table_radius_mm)
    ipw0 = _ipw_penetration_centers(tip, up_nom, rings, centers, voxel_mm)
    if tbl0 <= 0.0 and ipw0 <= 0.0:
        return up_nom, False
    # Never let a soft nozzle-land cap force the hotend to collide with the build plate or walls.
    eff_pitch = max(max_pitch_deg, 46.0 if allow_yaw else 35.0) if (tbl0 > 0.0 or ipw0 > 0.0) else max_pitch_deg
    best_up, best_cost = up_nom, math.inf
    for cand in _accessibility_candidates(up_nom, eff_pitch, allow_yaw):
        tbl_pen = _table_penetration(tip, cand[2], rings, table_radius_mm=table_radius_mm)
        if 1000.0 * tbl_pen >= best_cost:
            continue
        pen = tbl_pen + _ipw_penetration_centers(tip, cand, rings, centers, voxel_mm)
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
            out[i] = _norm3(
                (
                    0.2 * a[0] + 0.6 * b[0] + 0.2 * c[0],
                    0.2 * a[1] + 0.6 * b[1] + 0.2 * c[1],
                    0.2 * a[2] + 0.6 * b[2] + 0.2 * c[2],
                )
            )
    return out


def _point_pitch_limit(
    pt: Any,
    is_robot: bool,
    explicit_max_pitch_deg: float | None,
    orifice_diameter_mm: float,
    flat_outer_diameter_mm: float,
) -> float:
    if explicit_max_pitch_deg is not None:
        return float(explicit_max_pitch_deg)
    if getattr(pt, "point_type", "") == "deposition":
        lh = float(getattr(pt, "layer_height_mm", None) or 0.2)
        return _max_nongouging_tilt_deg(lh, orifice_diameter_mm, flat_outer_diameter_mm)
    return 46.0 if is_robot else 35.0


def optimize_collision_free_orientations(
    targets: Sequence[Any],
    *,
    architecture: str,
    tool_length_mm: float = 12.5,
    max_pitch_deg: float | None = None,
    voxel_mm: float = 8.0,
    table_radius_mm: float | None = None,
    orifice_diameter_mm: float = 0.4,
    flat_outer_diameter_mm: float = 1.0,
) -> tuple[list[Vector3], int]:
    """Compute smooth collision-free downward nozzle axes across *targets*."""
    if not targets:
        return [], 0
    is_robot = architecture == "robotic_arm_6axis"
    rings = head_clearance_rings(architecture, tool_length_mm)
    ipw_voxels: set[tuple[int, int, int]] = set()
    centers: np.ndarray | None = None
    centers_dirty = False
    inv_v = 1.0 / voxel_mm
    ups: list[Vector3] = []
    adjusted: list[bool] = []
    prev_up: Vector3 | None = None
    last_state: tuple[Vector3, Vector3, float, Vector3, bool] | None = None
    for pt in targets:
        tip: Vector3 = (float(pt.position[0]), float(pt.position[1]), float(pt.position[2]))
        dn = _norm3((float(pt.nozzle_axis[0]), float(pt.nozzle_axis[1]), float(pt.nozzle_axis[2])))
        up_nom = (-dn[0], -dn[1], -dn[2])
        p_lim = _point_pitch_limit(pt, is_robot, max_pitch_deg, orifice_diameter_mm, flat_outer_diameter_mm)
        if (
            last_state is not None
            and math.dist(tip, last_state[0]) < 2.0
            and _dot3(up_nom, last_state[1]) >= 0.9985
            and abs(p_lim - last_state[2]) < 0.1
        ):
            chosen, changed = last_state[3], last_state[4]
        else:
            if centers_dirty:
                centers = (np.asarray(tuple(ipw_voxels), dtype=np.float64) + 0.5) * voxel_mm
                centers_dirty = False
            chosen, changed = _choose_best_up(
                tip, up_nom, prev_up, rings, centers, p_lim, is_robot, voxel_mm, table_radius_mm
            )
            last_state = (tip, up_nom, p_lim, chosen, changed)
        ups.append(chosen)
        adjusted.append(changed)
        prev_up = chosen
        if getattr(pt, "point_type", "") == "deposition":
            key = (int(math.floor(tip[0] * inv_v)), int(math.floor(tip[1] * inv_v)), int(math.floor(tip[2] * inv_v)))
            if key not in ipw_voxels:
                ipw_voxels.add(key)
                centers_dirty = True
    adj_count = sum(adjusted)
    if adj_count > 0:
        ups = _smooth_adjusted_ups(ups, adjusted)
    return [(-u[0], -u[1], -u[2]) for u in ups], adj_count


__all__ = ["head_clearance_rings", "optimize_collision_free_orientations"]
