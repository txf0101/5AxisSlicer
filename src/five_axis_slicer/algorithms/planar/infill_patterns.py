"""Multi-pattern sparse infill generator clipped to arbitrary 2D planar regions (with holes).

Supports PrusaSlicer / Bambu Studio standard sparse infill patterns:
- ``grid``: 2-way crossed orthogonal lattice every layer
- ``rectilinear``: alternating single-direction lines per layer
- ``triangles``: 3-way 0/60/120 deg triangular truss
- ``honeycomb``: hexagonal cell lattice
- ``gyroid``: 3D sinusoidal gyroid waves phase-shifted by layer height Z
- ``concentric``: inward contour rings matching part silhouette
"""

from __future__ import annotations

import math

from ...models import Vector3
from .offset import PlanarOffsetError, inset_region
from .region import PlanarRegion

Segment3 = tuple[Vector3, Vector3]

INFILL_PATTERNS: tuple[str, ...] = (
    "grid",
    "gyroid",
    "rectilinear",
    "triangles",
    "honeycomb",
    "concentric",
)

INFILL_PATTERN_LABELS_ZH: dict[str, str] = {
    "grid": "网格 (Grid)",
    "gyroid": "螺旋体 (Gyroid)",
    "rectilinear": "直线 (Rectilinear)",
    "triangles": "三角形 (Triangles)",
    "honeycomb": "蜂窝 (Honeycomb)",
    "concentric": "同心圆 (Concentric)",
}

INFILL_PATTERN_LABELS_EN: dict[str, str] = {
    "grid": "Grid",
    "gyroid": "Gyroid",
    "rectilinear": "Rectilinear",
    "triangles": "Triangles",
    "honeycomb": "Honeycomb",
    "concentric": "Concentric",
}


def normalize_infill_pattern(raw: str | None) -> str:
    key = str(raw or "grid").strip().lower()
    return key if key in INFILL_PATTERNS else "grid"


def _rotate_xy(x: float, y: float, c: float, s: float) -> tuple[float, float]:
    return (c * x - s * y, s * x + c * y)


def _loop_edges_2d(region: PlanarRegion) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for loop in (region.outer, *region.holes):
        for a, b in zip(loop, loop[1:], strict=False):
            edges.append(((float(a[0]), float(a[1])), (float(b[0]), float(b[1]))))
    return edges


def _point_in_region_2d(
    x: float,
    y: float,
    edges: list[tuple[tuple[float, float], tuple[float, float]]],
) -> bool:
    inside = False
    for (x1, y1), (x2, y2) in edges:
        if (y1 > y) != (y2 > y):
            x_int = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_int:
                inside = not inside
    return inside


def _clip_segment_to_region(
    p0: tuple[float, float],
    p1: tuple[float, float],
    edges: list[tuple[tuple[float, float], tuple[float, float]]],
    z_mm: float,
) -> list[Segment3]:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    if dx * dx + dy * dy <= 1.0e-12:
        return []
    ts: list[float] = [0.0, 1.0]
    for (x3, y3), (x4, y4) in edges:
        ex, ey = x4 - x3, y4 - y3
        denom = dx * ey - dy * ex
        if abs(denom) <= 1.0e-12:
            continue
        qx, qy = x3 - p0[0], y3 - p0[1]
        t = (qx * ey - qy * ex) / denom
        u = (qx * dy - qy * dx) / denom
        if -1.0e-9 <= t <= 1.0 + 1.0e-9 and -1.0e-9 <= u <= 1.0 + 1.0e-9:
            ts.append(max(0.0, min(1.0, t)))
    ts.sort()
    dedup: list[float] = []
    for t in ts:
        if not dedup or t - dedup[-1] > 1.0e-6:
            dedup.append(t)
    out: list[Segment3] = []
    for ta, tb in zip(dedup, dedup[1:], strict=False):
        if tb - ta <= 1.0e-5:
            continue
        tm = 0.5 * (ta + tb)
        mx, my = p0[0] + dx * tm, p0[1] + dy * tm
        if _point_in_region_2d(mx, my, edges):
            ax, ay = p0[0] + dx * ta, p0[1] + dy * ta
            bx, by = p0[0] + dx * tb, p0[1] + dy * tb
            if math.hypot(bx - ax, by - ay) > 0.05:
                out.append(((ax, ay, z_mm), (bx, by, z_mm)))
    return out


def _parallel_hatch(region: PlanarRegion, spacing_mm: float, angle_deg: float) -> list[Segment3]:
    spacing = max(0.15, float(spacing_mm))
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    z_mm = float(region.outer[0][2])

    rot_loops: list[list[tuple[float, float]]] = []
    ys: list[float] = []
    for loop in (region.outer, *region.holes):
        pts = [(_rotate_xy(float(p[0]), float(p[1]), c, -s)) for p in loop]
        rot_loops.append(pts)
        ys.extend(pt[1] for pt in pts)
    if not ys:
        return []
    y_min, y_max = min(ys), max(ys)
    start_k = math.floor(y_min / spacing)
    end_k = math.ceil(y_max / spacing)

    out: list[Segment3] = []
    for k in range(start_k, end_k + 1):
        y = (k + 0.5) * spacing
        if y <= y_min + 1.0e-7 or y >= y_max - 1.0e-7:
            continue
        xs: list[float] = []
        for pts in rot_loops:
            for (x1, y1), (x2, y2) in zip(pts, pts[1:], strict=False):
                if (y1 <= y < y2) or (y2 <= y < y1):
                    xs.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            if xs[i + 1] - xs[i] <= 0.05:
                continue
            p0 = _rotate_xy(xs[i], y, c, s)
            p1 = _rotate_xy(xs[i + 1], y, c, s)
            out.append(((p0[0], p0[1], z_mm), (p1[0], p1[1], z_mm)))
    return out


def _gyroid_infill(
    region: PlanarRegion,
    spacing_mm: float,
    angle_deg: float,
    layer_index: int,
    z_mm: float,
) -> list[Segment3]:
    """Smooth 3D phase-shifted sinusoidal Gyroid lattice clipped to *region*."""
    pitch = max(1.0, float(spacing_mm) * 1.15)
    amp = pitch * 0.36
    period = pitch * 2.0
    phase = (z_mm / max(0.5, period)) * 2.0 * math.pi
    rot_deg = angle_deg + (90.0 if layer_index % 2 else 0.0)
    rad = math.radians(rot_deg)
    c, s = math.cos(rad), math.sin(rad)

    edges = _loop_edges_2d(region)
    rot_pts = [_rotate_xy(float(p[0]), float(p[1]), c, -s) for p in region.outer]
    x_min = min(p[0] for p in rot_pts) - pitch
    x_max = max(p[0] for p in rot_pts) + pitch
    y_min = min(p[1] for p in rot_pts) - pitch
    y_max = max(p[1] for p in rot_pts) + pitch

    step_x = max(0.45, period / 14.0)
    n_x = max(2, int(math.ceil((x_max - x_min) / step_x)))
    xs = [x_min + i * (x_max - x_min) / n_x for i in range(n_x + 1)]
    k_start = math.floor(y_min / pitch)
    k_end = math.ceil(y_max / pitch)

    out: list[Segment3] = []
    for k in range(k_start, k_end + 1):
        y_base = (k + 0.5) * pitch
        sign = 1.0 if (k % 2 == 0) else -1.0
        prev_w: tuple[float, float] | None = None
        for xv in xs:
            yv = y_base + sign * amp * math.sin(2.0 * math.pi * xv / period + phase)
            cur_w = _rotate_xy(xv, yv, c, s)
            if prev_w is not None:
                out.extend(_clip_segment_to_region(prev_w, cur_w, edges, z_mm))
            prev_w = cur_w
    return out


def _honeycomb_infill(
    region: PlanarRegion,
    spacing_mm: float,
    angle_deg: float,
    z_mm: float,
) -> list[Segment3]:
    """Hexagonal honeycomb lattice clipped to *region*."""
    cell = max(1.2, float(spacing_mm) * 1.45)
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    edges = _loop_edges_2d(region)
    rot_pts = [_rotate_xy(float(p[0]), float(p[1]), c, -s) for p in region.outer]
    x_min, x_max = min(p[0] for p in rot_pts) - cell, max(p[0] for p in rot_pts) + cell
    y_min, y_max = min(p[1] for p in rot_pts) - cell, max(p[1] for p in rot_pts) + cell

    dx_step = 1.5 * cell
    dy_step = math.sqrt(3.0) * cell
    cols = range(math.floor(x_min / dx_step) - 1, math.ceil(x_max / dx_step) + 2)
    rows = range(math.floor(y_min / dy_step) - 1, math.ceil(y_max / dy_step) + 2)

    out: list[Segment3] = []
    # Emit 3 unique edges per hex center (0->1, 1->2, 2->3) so no internal edge duplicates!
    hex_offsets = tuple(
        (cell * math.cos(math.radians(60.0 * k)), cell * math.sin(math.radians(60.0 * k)))
        for k in range(4)
    )
    for col in cols:
        cx = col * dx_step
        y_off = 0.5 * dy_step if (col % 2) else 0.0
        for row in rows:
            cy = row * dy_step + y_off
            verts = [_rotate_xy(cx + ox, cy + oy, c, s) for ox, oy in hex_offsets]
            for a, b in zip(verts, verts[1:], strict=False):
                out.extend(_clip_segment_to_region(a, b, edges, z_mm))
    return out


def _concentric_infill(region: PlanarRegion, spacing_mm: float) -> list[Segment3]:
    spacing = max(0.2, float(spacing_mm))
    out: list[Segment3] = []
    dist = 0.5 * spacing
    for _ in range(48):
        try:
            islands = inset_region(region, dist)
        except PlanarOffsetError:
            break
        if not islands:
            break
        for island in islands:
            for loop in (island.outer, *island.holes):
                for a, b in zip(loop, loop[1:], strict=False):
                    out.append((a, b))
        dist += spacing
    return out


def generate_pattern_infill(
    region: PlanarRegion,
    *,
    bead_width_mm: float,
    infill_fraction: float,
    pattern: str,
    base_angle_deg: float,
    alternate_angle_deg: float,
    layer_index: int,
    z_mm: float,
) -> list[Segment3]:
    """Generate sparse or solid infill segments for one internal *region*."""
    if infill_fraction <= 0.0:
        return []
    pat = normalize_infill_pattern(pattern)
    if infill_fraction >= 1.0:
        angle = base_angle_deg + (alternate_angle_deg if layer_index % 2 else 0.0)
        return _parallel_hatch(region, bead_width_mm, angle)

    base_spacing = bead_width_mm / max(0.02, infill_fraction)
    if pat == "rectilinear":
        angle = base_angle_deg + (alternate_angle_deg if layer_index % 2 else 0.0)
        return _parallel_hatch(region, base_spacing, angle)
    if pat == "grid":
        sp = base_spacing * 2.0
        return _parallel_hatch(region, sp, base_angle_deg) + _parallel_hatch(
            region, sp, base_angle_deg + 90.0
        )
    if pat == "triangles":
        sp = base_spacing * 3.0
        return (
            _parallel_hatch(region, sp, base_angle_deg)
            + _parallel_hatch(region, sp, base_angle_deg + 60.0)
            + _parallel_hatch(region, sp, base_angle_deg + 120.0)
        )
    if pat == "gyroid":
        return _gyroid_infill(region, base_spacing, base_angle_deg, layer_index, z_mm)
    if pat == "honeycomb":
        return _honeycomb_infill(region, base_spacing, base_angle_deg, z_mm)
    return _concentric_infill(region, base_spacing)


__all__ = [
    "INFILL_PATTERNS",
    "INFILL_PATTERN_LABELS_EN",
    "INFILL_PATTERN_LABELS_ZH",
    "generate_pattern_infill",
    "normalize_infill_pattern",
]
