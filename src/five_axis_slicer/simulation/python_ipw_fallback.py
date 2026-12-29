"""Vectorized NumPy 3D voxel-hashed IPW, AC U-cradle, and custom-link collision checks.

Used as the pure-Python fallback whenever the C++17 native kernel
``five_axis_slicer_native`` is unavailable, and for supplemental geometry
envelopes (AC U-cradle arms and custom user-supplied machine link STLs).
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Any

import numpy as np

_CELL_SIZE = 4.0
_INV_CELL = 1.0 / _CELL_SIZE
_MAX_SAMPLES_PER_SEG = 64
_OFF_Y = 1 << 20
_OFF_Z = 1 << 20
_SHIFT_Y = 21
_SHIFT_X = 42


def _pack_voxel(ix: int, iy: int, iz: int) -> int:
    return ((ix + _OFF_Z) << _SHIFT_X) | ((iy + _OFF_Y) << _SHIFT_Y) | (iz + _OFF_Z)


def _cell_range(bmin: np.ndarray, bmax: np.ndarray) -> tuple[int, int, int, int, int, int]:
    return (
        int(math.floor((float(bmin[0]) - 1e-6) * _INV_CELL)),
        int(math.floor((float(bmax[0]) + 1e-6) * _INV_CELL)),
        int(math.floor((float(bmin[1]) - 1e-6) * _INV_CELL)),
        int(math.floor((float(bmax[1]) + 1e-6) * _INV_CELL)),
        int(math.floor((float(bmin[2]) - 1e-6) * _INV_CELL)),
        int(math.floor((float(bmax[2]) + 1e-6) * _INV_CELL)),
    )


def _insert_bead(
    grid: dict[int, list[int]],
    dep_id: int,
    p0: np.ndarray,
    p1: np.ndarray,
    rad: float,
) -> tuple[np.ndarray, np.ndarray]:
    bmin = np.minimum(p0, p1) - rad
    bmax = np.maximum(p0, p1) + rad
    x0, x1, y0, y1, z0, z1 = _cell_range(bmin, bmax)
    if (x1 - x0 + 1) * (y1 - y0 + 1) * (z1 - z0 + 1) > 512:
        return bmin, bmax
    for ix in range(x0, x1 + 1):
        for iy in range(y0, y1 + 1):
            for iz in range(z0, z1 + 1):
                grid.setdefault(_pack_voxel(ix, iy, iz), []).append(dep_id)
    return bmin, bmax


def _gather_candidates(
    grid: dict[int, list[int]],
    center: np.ndarray,
    span_r: float,
) -> set[int]:
    cmin = center - span_r
    cmax = center + span_r
    x0, x1, y0, y1, z0, z1 = _cell_range(cmin, cmax)
    if (x1 - x0 + 1) * (y1 - y0 + 1) * (z1 - z0 + 1) > 256:
        return set()
    cands: set[int] = set()
    for ix in range(x0, x1 + 1):
        for iy in range(y0, y1 + 1):
            for iz in range(z0, z1 + 1):
                bucket = grid.get(_pack_voxel(ix, iy, iz))
                if bucket:
                    cands.update(bucket)
    return cands


def _point_to_segments_dist2(
    point: np.ndarray,
    starts: np.ndarray,
    ends: np.ndarray,
) -> np.ndarray:
    """Vectorized squared distance from one 3D point to ``(K, 3)`` line segments."""
    ab = ends - starts
    ap = point[None, :] - starts
    denom = np.einsum("ij,ij->i", ab, ab)
    t = np.where(denom > 1e-12, np.einsum("ij,ij->i", ap, ab) / np.maximum(denom, 1e-12), 0.0)
    t = np.clip(t, 0.0, 1.0)
    diff = ap - ab * t[:, None]
    return np.einsum("ij,ij->i", diff, diff)


def _check_obstacles_at_ring(
    center: np.ndarray,
    rad: float,
    obs_bounds: np.ndarray,
    obs_is_sub: np.ndarray,
    exempt_sub: bool,
) -> int | None:
    if obs_bounds.shape[0] == 0:
        return None
    near = np.clip(center[None, :], obs_bounds[:, 0:3], obs_bounds[:, 3:6])
    diff = center[None, :] - near
    d2 = np.einsum("ij,ij->i", diff, diff)
    hits = d2 <= rad * rad
    if exempt_sub:
        hits &= obs_is_sub == 0
    idx = np.flatnonzero(hits)
    return int(idx[0]) if idx.size else None


def _is_exempt_active_annulus(
    z_ring: float,
    layer_h: float,
    bead_w: float,
    step_gap: np.ndarray,
    dist_arr: np.ndarray,
) -> np.ndarray:
    """Exempt only the bottom orifice annulus touching the immediately preceding bead."""
    if z_ring > 1.2 * max(layer_h, 0.05):
        return np.zeros(step_gap.shape, dtype=bool)
    return (step_gap <= 2) & (dist_arr <= 1.5 * max(bead_w, 0.1))


def _check_ipw_at_ring(
    center: np.ndarray,
    rad: float,
    z_ring: float,
    grid: dict[int, list[int]],
    dep_starts: np.ndarray,
    dep_ends: np.ndarray,
    dep_rads: np.ndarray,
    dep_steps: np.ndarray,
    cur_step: int,
    layer_h: float,
    bead_w: float,
) -> int | None:
    max_r = float(np.max(dep_rads)) if dep_rads.size else 0.5
    cands = _gather_candidates(grid, center, rad + max_r + 0.05)
    if not cands:
        return None
    ids = np.fromiter(cands, dtype=np.int32, count=len(cands))
    s_arr = dep_starts[ids]
    e_arr = dep_ends[ids]
    r_arr = dep_rads[ids]
    d2 = _point_to_segments_dist2(center, s_arr, e_arr)
    limit = rad + r_arr
    hit_mask = d2 < (limit * limit - 1e-6)
    if not bool(np.any(hit_mask)):
        return None
    hit_ids = ids[hit_mask]
    hit_dist = np.sqrt(np.maximum(0.0, d2[hit_mask]))
    step_gap = cur_step - dep_steps[hit_ids]
    exempt = _is_exempt_active_annulus(z_ring, layer_h, bead_w, step_gap, hit_dist)
    real_hits = hit_ids[~exempt]
    return int(real_hits[0]) if real_hits.size else None


def _sample_motion_poses(
    lp: np.ndarray,
    rp: np.ndarray,
    la: np.ndarray,
    ra: np.ndarray,
    reach: float,
    sample_error: float,
) -> tuple[np.ndarray, np.ndarray]:
    dot = float(np.clip(np.dot(la, ra), -1.0, 1.0))
    angle = 0.0 if dot >= 1.0 - 1e-12 else math.acos(dot)
    dist = float(np.linalg.norm(rp - lp))
    bound = dist if angle == 0.0 else dist + angle * reach
    n_samp = max(1, min(_MAX_SAMPLES_PER_SEG, int(math.ceil(bound / max(sample_error, 0.05)))))
    frac = np.linspace(0.0, 1.0, n_samp + 1, dtype=np.float64)[:, None]
    pos = lp[None, :] + (rp - lp)[None, :] * frac
    ax = la[None, :] * (1.0 - frac) + ra[None, :] * frac
    norms = np.linalg.norm(ax, axis=1, keepdims=True)
    ax = np.where(norms > 1e-12, ax / np.maximum(norms, 1e-12), la[None, :])
    return pos, ax


def _check_segment_rings(
    positions: np.ndarray,
    axes: np.ndarray,
    profile: np.ndarray,
    obs_bounds: np.ndarray,
    obs_is_sub: np.ndarray,
    grid: dict[int, list[int]],
    dep_buf: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int],
    right_idx: int,
    seg_idx: int,
    is_dep_flag: bool,
    layer_h: float,
    bead_w: float,
    table_z_limit: float | None,
    stop_on_collision: bool,
) -> tuple[list[tuple[int, int, int, int]], int]:
    dep_starts, dep_ends, dep_rads, dep_steps, dep_count = dep_buf
    hits: list[tuple[int, int, int, int]] = []
    checked = 0
    for m in range(positions.shape[0]):
        pos = positions[m]
        down_ax = axes[m]
        checked += 1
        for pi in range(profile.shape[0]):
            rad = float(profile[pi, 0])
            zv = float(profile[pi, 1])
            ctr = pos - down_ax * zv
            if table_z_limit is not None:
                sin_tilt = math.sqrt(max(0.0, 1.0 - float(down_ax[2]) * float(down_ax[2])))
                if float(ctr[2]) - rad * sin_tilt < table_z_limit:
                    hits.append((2, right_idx, -1, seg_idx))
                    if stop_on_collision:
                        return hits, checked
            obs_hit = _check_obstacles_at_ring(
                ctr, rad, obs_bounds, obs_is_sub, bool(pi == 0 and is_dep_flag)
            )
            if obs_hit is not None:
                hits.append((0, right_idx, obs_hit, seg_idx))
                if stop_on_collision:
                    return hits, checked
            if dep_count > 0:
                ipw_hit = _check_ipw_at_ring(
                    ctr, rad, zv, grid,
                    dep_starts[:dep_count], dep_ends[:dep_count],
                    dep_rads[:dep_count], dep_steps[:dep_count],
                    right_idx, layer_h, bead_w,
                )
                if ipw_hit is not None:
                    hits.append((1, right_idx, int(dep_steps[ipw_hit]), seg_idx))
                    if stop_on_collision:
                        return hits, checked
    return hits, checked


def python_ipw_collisions(
    tp_pos: np.ndarray,
    tp_axis: np.ndarray,
    mot_pos: np.ndarray,
    mot_axis: np.ndarray,
    is_dep: np.ndarray,
    bead_rad: np.ndarray,
    profile: np.ndarray,
    obs_bounds: np.ndarray,
    obs_is_sub: np.ndarray,
    sample_error: float,
    check_ipw: bool,
    stop_on_collision: bool,
    checkpoint: Callable[[], None] | None = None,
    *,
    layer_heights: np.ndarray | None = None,
    bead_widths: np.ndarray | None = None,
    table_z_limit: float | None = -0.05,
) -> tuple[int, list[tuple[int, int, int, int]]]:
    """Pure-Python vectorized voxel-hashed swept-frustum IPW and table collision check."""
    n_pts = int(tp_pos.shape[0])
    if n_pts < 2 or profile.shape[0] == 0:
        return 0, []
    reach = float(np.max(np.hypot(profile[:, 0], profile[:, 1])))
    dep_starts = np.empty((n_pts, 3), dtype=np.float64)
    dep_ends = np.empty((n_pts, 3), dtype=np.float64)
    dep_rads = np.empty(n_pts, dtype=np.float64)
    dep_steps = np.empty(n_pts, dtype=np.int32)
    dep_count, checked = 0, 0
    grid: dict[int, list[int]] = {}
    hits: list[tuple[int, int, int, int]] = []
    for seg_idx in range(n_pts - 1):
        if checkpoint is not None and (seg_idx & 2047) == 0:
            checkpoint()
        r_idx = seg_idx + 1
        positions, axes = _sample_motion_poses(
            mot_pos[seg_idx], mot_pos[r_idx], mot_axis[seg_idx], mot_axis[r_idx], reach, sample_error
        )
        lh = float(layer_heights[r_idx] if layer_heights is not None else 2.0 * bead_rad[r_idx])
        bw = float(bead_widths[r_idx] if bead_widths is not None else 2.0 * bead_rad[r_idx])
        seg_hits, n_chk = _check_segment_rings(
            positions, axes, profile, obs_bounds, obs_is_sub, grid,
            (dep_starts, dep_ends, dep_rads, dep_steps, dep_count if check_ipw else 0),
            r_idx, seg_idx, bool(is_dep[r_idx]), lh, bw, table_z_limit, stop_on_collision,
        )
        checked += n_chk
        if seg_hits:
            hits.extend(seg_hits)
            if stop_on_collision:
                return checked, hits
        if check_ipw and bool(is_dep[r_idx]):
            dep_starts[dep_count], dep_ends[dep_count] = tp_pos[seg_idx], tp_pos[r_idx]
            dep_rads[dep_count], dep_steps[dep_count] = float(bead_rad[r_idx]), r_idx
            _insert_bead(grid, dep_count, tp_pos[seg_idx], tp_pos[r_idx], float(bead_rad[r_idx]))
            dep_count += 1
    return checked, hits


def _cradle_penetrations(
    ends: np.ndarray,
    a_deg: np.ndarray,
    c_deg: np.ndarray,
    rings: np.ndarray,
    table_radius_mm: float,
    wall_clearance_mm: float,
    wall_thickness_mm: float,
    wall_half_y_mm: float,
    pivot_z_mm: float,
) -> np.ndarray:
    ar, cr = np.deg2rad(a_deg), np.deg2rad(c_deg)
    cc, sc, sa, ca = np.cos(cr), np.sin(cr), np.sin(ar), np.cos(ar)
    px = cc * ends[:, 0] - sc * ends[:, 1]
    py = sc * ends[:, 0] + cc * ends[:, 1]
    pz = ends[:, 2]
    x_in = table_radius_mm + wall_clearance_mm
    x_out = x_in + wall_thickness_mm
    z_lo, z_hi = pivot_z_mm - 18.0, pivot_z_mm + max(24.0, table_radius_mm * 0.42)
    worst = np.zeros(int(ends.shape[0]), dtype=np.float64)
    steep = np.abs(a_deg) >= 35.0
    for r_ring, z_ring in rings:
        cy = py + z_ring * sa
        cz = pz + z_ring * ca
        in_x = (np.abs(px) + r_ring >= x_in) & (np.abs(px) - r_ring <= x_out)
        in_y = np.abs(cy) - r_ring <= wall_half_y_mm
        in_z = (cz + r_ring * np.abs(sa) >= z_lo) & (cz - r_ring * np.abs(sa) <= z_hi)
        pen = np.where(steep & in_x & in_y & in_z, (np.abs(px) + r_ring) - x_in, 0.0)
        worst = np.maximum(worst, pen)
    return worst


def check_ac_cradle_collisions(
    ends: np.ndarray,
    a_deg: np.ndarray,
    c_deg: np.ndarray,
    layers: np.ndarray,
    lines: np.ndarray,
    rings: np.ndarray,
    table_radius_mm: float,
    issue_cls: type[Any],
    *,
    wall_clearance_mm: float = 12.0,
    wall_thickness_mm: float = 26.0,
    wall_half_y_mm: float = 28.0,
    pivot_z_mm: float = 0.0,
) -> tuple[list[Any], set[int]]:
    """Detect nozzle/printhead collisions against AC U-cradle side arms at high ``|A|``."""
    if ends.shape[0] == 0 or rings.shape[0] == 0:
        return [], set()
    worst_pen = _cradle_penetrations(
        ends, a_deg, c_deg, rings, table_radius_mm,
        wall_clearance_mm, wall_thickness_mm, wall_half_y_mm, pivot_z_mm,
    )
    issues: list[Any] = []
    alerts: set[int] = set()
    last = -20
    for idx in np.flatnonzero(worst_pen > 0.15):
        step = int(idx)
        alerts.add(step)
        if step - last < 12 and len(issues) >= 15:
            continue
        last = step
        pen_v = float(worst_pen[step])
        issues.append(issue_cls(
            step_index=step, line_number=int(lines[step]), layer=int(layers[step]),
            kind="collision", severity="error",
            title_zh="打印头/喷嘴与 A 轴 U 型摇篮碰撞",
            title_en="Printhead/Nozzle-AC Cradle Collision",
            detail_zh=f"侵入 U 型摇篮侧臂约 {pen_v:.2f} mm (A={float(a_deg[step]):.1f}°)",
            detail_en=f"Penetrates AC U-cradle arm by ~{pen_v:.2f} mm (A={float(a_deg[step]):.1f}°)",
            tcp_xyz=(float(ends[step, 0]), float(ends[step, 1]), float(ends[step, 2])),
            a_deg=float(a_deg[step]), c_deg=float(c_deg[step]),
        ))
    return issues, alerts


def _mesh_aabb(arr: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    if arr.size == 0 or arr.ndim != 2 or arr.shape[1] < 3:
        return None
    pts = arr[:, :3].astype(np.float64, copy=False)
    return np.min(pts, axis=0), np.max(pts, axis=0)


def _aabb_overlap(
    a_min: np.ndarray,
    a_max: np.ndarray,
    b_min: np.ndarray,
    b_max: np.ndarray,
    margin: float = 0.0,
) -> bool:
    return bool(np.all(a_min <= b_max + margin) and np.all(b_min <= a_max + margin))


def _rotate_aabb_around_x_z(
    bmin: np.ndarray,
    bmax: np.ndarray,
    a_rad: float,
    c_rad: float,
) -> tuple[np.ndarray, np.ndarray]:
    corners = np.array(
        [[x, y, z] for x in (bmin[0], bmax[0]) for y in (bmin[1], bmax[1]) for z in (bmin[2], bmax[2])],
        dtype=np.float64,
    )
    cc, sc = math.cos(c_rad), math.sin(c_rad)
    ca, sa = math.cos(a_rad), math.sin(a_rad)
    rz = np.array([[cc, -sc, 0.0], [sc, cc, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    rx = np.array([[1.0, 0.0, 0.0], [0.0, ca, -sa], [0.0, sa, ca]], dtype=np.float64)
    rot_pts = (corners @ rz.T) @ rx.T
    return np.min(rot_pts, axis=0), np.max(rot_pts, axis=0)


def check_custom_link_aabb_collisions(
    ends: np.ndarray,
    a_deg: np.ndarray,
    c_deg: np.ndarray,
    layers: np.ndarray,
    lines: np.ndarray,
    custom_meshes: Mapping[str, np.ndarray] | None,
    issue_cls: type[Any],
) -> tuple[list[Any], set[int]]:
    """Check transformed AABBs of custom user link STLs against head/workpiece envelopes."""
    if not custom_meshes or ends.shape[0] == 0:
        return [], set()
    head_box = _mesh_aabb(custom_meshes.get("head", np.empty((0, 9))))
    cradle_box = _mesh_aabb(custom_meshes.get("a_cradle", np.empty((0, 9))))
    table_box = _mesh_aabb(custom_meshes.get("c_table", np.empty((0, 9))))
    static_boxes = [(name, box) for name, box in (("a_cradle", cradle_box), ("c_table", table_box)) if box is not None]
    if head_box is None or not static_boxes:
        return [], set()
    h_min, h_max = head_box
    n = int(ends.shape[0])
    stride = max(1, n // 2000)
    issues: list[Any] = []
    alerts: set[int] = set()
    last = -20
    for step in range(0, n, stride):
        ar, cr = math.radians(float(a_deg[step])), math.radians(float(c_deg[step]))
        t_min, t_max = h_min + ends[step], h_max + ends[step]
        for slot, (s_min, s_max) in static_boxes:
            r_min, r_max = _rotate_aabb_around_x_z(s_min, s_max, ar, cr if slot == "c_table" else 0.0)
            if _aabb_overlap(t_min, t_max, r_min, r_max, margin=-0.1):
                alerts.add(step)
                if step - last >= 12 or len(issues) < 15:
                    last = step
                    issues.append(issue_cls(
                        step_index=step, line_number=int(lines[step]), layer=int(layers[step]),
                        kind="collision", severity="error",
                        title_zh=f"自定义打印头与 {slot} 干涉",
                        title_en=f"Custom Head-{slot} Envelope Collision",
                        detail_zh=f"自定义 STL 零件包围盒重叠 (A={float(a_deg[step]):.1f}°)",
                        detail_en=f"Custom link STL AABBs overlap (A={float(a_deg[step]):.1f}°)",
                        tcp_xyz=(float(ends[step, 0]), float(ends[step, 1]), float(ends[step, 2])),
                        a_deg=float(a_deg[step]), c_deg=float(c_deg[step]),
                    ))
                break
    return issues, alerts


__all__ = [
    "check_ac_cradle_collisions",
    "check_custom_link_aabb_collisions",
    "python_ipw_collisions",
]
