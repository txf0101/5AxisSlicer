"""Multi-pattern sparse infill generator emitting continuous multi-vertex polylines.

Supports PrusaSlicer / Bambu Studio standard sparse infill patterns:
- ``grid``: 2-way crossed orthogonal lattice chained into continuous polylines
- ``rectilinear``: alternating single-direction lines linked inside the boundary
- ``triangles``: 3-way 0/60/120 deg triangular truss chained into polylines
- ``honeycomb``: hexagonal cell lattice chained into continuous polylines
- ``gyroid``: true 3D TPMS gyroid marching-squares iso-contours traced continuously
- ``concentric``: inward closed/open contour rings without a low hardcoded cap
"""

from __future__ import annotations

import math

from ...manufacturing.fff_physics import solid_line_spacing_mm
from ...models import Vector3
from .offset import PlanarOffsetError, inset_region
from .region import PlanarRegion

Segment3 = tuple[Vector3, Vector3]
Polyline3 = tuple[Vector3, ...]
Edge2 = tuple[tuple[float, float], tuple[float, float]]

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

_MAX_CONCENTRIC_RINGS = 4096
_EPS = 1.0e-8


def normalize_infill_pattern(raw: str | None) -> str:
    key = str(raw or "grid").strip().lower()
    return key if key in INFILL_PATTERNS else "grid"


def _rotate_xy(x: float, y: float, c: float, s: float) -> tuple[float, float]:
    return (c * x - s * y, s * x + c * y)


def _loop_edges_2d(region: PlanarRegion) -> list[Edge2]:
    edges: list[Edge2] = []
    for loop in (region.outer, *region.holes):
        for a, b in zip(loop, loop[1:], strict=False):
            edges.append(((float(a[0]), float(a[1])), (float(b[0]), float(b[1]))))
    return edges


def _point_in_region_2d(x: float, y: float, edges: list[Edge2]) -> bool:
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
    edges: list[Edge2],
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
        if _point_in_region_2d(p0[0] + dx * tm, p0[1] + dy * tm, edges):
            ax, ay = p0[0] + dx * ta, p0[1] + dy * ta
            bx, by = p0[0] + dx * tb, p0[1] + dy * tb
            if math.hypot(bx - ax, by - ay) > 0.05:
                out.append(((ax, ay, z_mm), (bx, by, z_mm)))
    return out


def _edge_disjoint_from_aabb(
    e: Edge2, sx0: float, sx1: float, sy0: float, sy1: float
) -> bool:
    (x3, y3), (x4, y4) = e
    return (
        max(x3, x4) < sx0 - 1.0e-6
        or min(x3, x4) > sx1 + 1.0e-6
        or max(y3, y4) < sy0 - 1.0e-6
        or min(y3, y4) > sy1 + 1.0e-6
    )


def _chord_inside_region(a: Vector3, b: Vector3, edges: list[Edge2]) -> bool:
    for frac in (0.2, 0.5, 0.8):
        if not _point_in_region_2d(a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac, edges):
            return False
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    sx0, sx1 = (ax, bx) if ax <= bx else (bx, ax)
    sy0, sy1 = (ay, by) if ay <= by else (by, ay)
    dx, dy = bx - ax, by - ay
    for edge in edges:
        if _edge_disjoint_from_aabb(edge, sx0, sx1, sy0, sy1):
            continue
        (x3, y3), (x4, y4) = edge
        ex, ey = x4 - x3, y4 - y3
        denom = dx * ey - dy * ex
        if abs(denom) <= 1.0e-12:
            continue
        qx, qy = x3 - ax, y3 - ay
        t = (qx * ey - qy * ex) / denom
        u = (qx * dy - qy * dx) / denom
        if 1.0e-6 < t < 1.0 - 1.0e-6 and -1.0e-6 <= u <= 1.0 + 1.0e-6:
            return False
    return True


def _pt_key(pt: Vector3, scale: float = 1000.0) -> tuple[int, int]:
    return (round(pt[0] * scale), round(pt[1] * scale))


def _chain_segments(segments: list[Segment3], tol_mm: float = 0.02) -> list[list[Vector3]]:
    """Stitch endpoint-sharing segments into maximal continuous polylines."""
    if not segments:
        return []
    scale = 1.0 / max(tol_mm, 1.0e-4)
    adj: dict[tuple[int, int], list[int]] = {}
    for idx, (a, b) in enumerate(segments):
        adj.setdefault(_pt_key(a, scale), []).append(idx)
        adj.setdefault(_pt_key(b, scale), []).append(idx)
    used = [False] * len(segments)
    chains: list[list[Vector3]] = []
    for start_idx in range(len(segments)):
        if used[start_idx]:
            continue
        used[start_idx] = True
        chain = [segments[start_idx][0], segments[start_idx][1]]
        _extend_chain(chain, segments, adj, used, scale, at_end=True)
        _extend_chain(chain, segments, adj, used, scale, at_end=False)
        chains.append(chain)
    return chains


def _extend_chain(
    chain: list[Vector3],
    segments: list[Segment3],
    adj: dict[tuple[int, int], list[int]],
    used: list[bool],
    scale: float,
    *,
    at_end: bool,
) -> None:
    while True:
        tip = chain[-1] if at_end else chain[0]
        nxt_idx = next((i for i in adj.get(_pt_key(tip, scale), ()) if not used[i]), -1)
        if nxt_idx < 0:
            return
        used[nxt_idx] = True
        a, b = segments[nxt_idx]
        other = b if math.dist(tip, a) <= math.dist(tip, b) else a
        if at_end:
            chain.append(other)
        else:
            chain.insert(0, other)


def _link_polylines(
    chains: list[list[Vector3]],
    edges: list[Edge2],
    max_link_mm: float,
) -> list[Polyline3]:
    """Greedily link nearby polyline endpoints when the connecting chord stays inside."""
    remaining = [list(c) for c in chains if len(c) >= 2]
    if not remaining:
        return []
    out: list[Polyline3] = []
    current = remaining.pop(0)
    while remaining:
        tail = current[-1]
        cands: list[tuple[float, int, bool]] = []
        for idx, cand in enumerate(remaining):
            d0 = math.hypot(cand[0][0] - tail[0], cand[0][1] - tail[1])
            if d0 <= max_link_mm + _EPS:
                cands.append((d0, idx, False))
            d1 = math.hypot(cand[-1][0] - tail[0], cand[-1][1] - tail[1])
            if d1 <= max_link_mm + _EPS:
                cands.append((d1, idx, True))
        cands.sort(key=lambda item: item[0])
        chosen = _pick_valid_link(tail, remaining, cands, edges)
        if chosen is not None:
            best_i, best_rev = chosen
            nxt = remaining.pop(best_i)
            if best_rev:
                nxt.reverse()
            current.extend(nxt[1:] if math.hypot(nxt[0][0] - tail[0], nxt[0][1] - tail[1]) <= 0.02 else nxt)
        else:
            out.append(tuple(current))
            current = remaining.pop(0)
    out.append(tuple(current))
    return out


def _pick_valid_link(
    tail: Vector3,
    remaining: list[list[Vector3]],
    cands: list[tuple[float, int, bool]],
    edges: list[Edge2],
) -> tuple[int, bool] | None:
    for d, idx, rev in cands[:8]:
        end = remaining[idx][-1] if rev else remaining[idx][0]
        if d <= 0.02 or _chord_inside_region(tail, end, edges):
            return idx, rev
    return None


def _parallel_hatch_segments(region: PlanarRegion, spacing_mm: float, angle_deg: float) -> list[Segment3]:
    spacing = max(0.15, float(spacing_mm))
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    z_mm = float(region.outer[0][2])
    rot_loops: list[list[tuple[float, float]]] = []
    ys: list[float] = []
    for loop in (region.outer, *region.holes):
        pts = [_rotate_xy(float(p[0]), float(p[1]), c, -s) for p in loop]
        rot_loops.append(pts)
        ys.extend(pt[1] for pt in pts)
    if not ys:
        return []
    y_min, y_max = min(ys), max(ys)
    out: list[Segment3] = []
    for k in range(math.floor(y_min / spacing), math.ceil(y_max / spacing) + 1):
        y = (k + 0.5) * spacing
        if y <= y_min + 1.0e-7 or y >= y_max - 1.0e-7:
            continue
        xs = [
            x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            for pts in rot_loops
            for (x1, y1), (x2, y2) in zip(pts, pts[1:], strict=False)
            if (y1 <= y < y2) or (y2 <= y < y1)
        ]
        xs.sort()
        for i in range(0, len(xs) - 1, 2):
            if xs[i + 1] - xs[i] > 0.05:
                p0 = _rotate_xy(xs[i], y, c, s)
                p1 = _rotate_xy(xs[i + 1], y, c, s)
                out.append(((p0[0], p0[1], z_mm), (p1[0], p1[1], z_mm)))
    return out


def _ms_interp(
    p0: tuple[float, float], p1: tuple[float, float], v0: float, v1: float
) -> tuple[float, float]:
    denom = v1 - v0
    t = 0.5 if abs(denom) <= 1.0e-12 else max(0.0, min(1.0, -v0 / denom))
    return (p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1]))


_MS_EDGE_TABLE: dict[int, tuple[tuple[int, int], ...]] = {
    1: ((3, 0),), 2: ((0, 1),), 3: ((3, 1),), 4: ((1, 2),),
    5: ((3, 2), (0, 1)), 6: ((0, 2),), 7: ((3, 2),), 8: ((2, 3),),
    9: ((0, 2),), 10: ((0, 3), (1, 2)), 11: ((1, 2),), 12: ((1, 3),),
    13: ((0, 1),), 14: ((3, 0),),
}


def _gyroid_cell_segments(
    x0: float, x1: float, y0: float, y1: float,
    vals: tuple[float, float, float, float],
    c: float, s: float,
) -> list[Edge2]:
    v0, v1, v2, v3 = vals
    case = (1 if v0 >= 0.0 else 0) | (2 if v1 >= 0.0 else 0) | (4 if v2 >= 0.0 else 0) | (8 if v3 >= 0.0 else 0)
    pairs = _MS_EDGE_TABLE.get(case)
    if not pairs:
        return []
    edge_pts = (
        _ms_interp((x0, y0), (x1, y0), v0, v1),
        _ms_interp((x1, y0), (x1, y1), v1, v2),
        _ms_interp((x1, y1), (x0, y1), v2, v3),
        _ms_interp((x0, y1), (x0, y0), v3, v0),
    )
    return [(_rotate_xy(*edge_pts[ea], c, s), _rotate_xy(*edge_pts[eb], c, s)) for ea, eb in pairs]


def _build_edge_y_buckets(
    edges: list[Edge2], y_min: float, step_y: float, count: int
) -> list[list[Edge2]]:
    buckets: list[list[Edge2]] = [[] for _ in range(count)]
    inv = 1.0 / max(step_y, 1.0e-9)
    for edge in edges:
        ey0, ey1 = (edge[0][1], edge[1][1]) if edge[0][1] <= edge[1][1] else (edge[1][1], edge[0][1])
        j0 = max(0, int(math.floor((ey0 - y_min) * inv)))
        j1 = min(count - 1, int(math.floor((ey1 - y_min) * inv)))
        for j in range(j0, j1 + 1):
            buckets[j].append(edge)
    return buckets


def _clip_segment_with_bbox(
    p0: tuple[float, float],
    p1: tuple[float, float],
    edges: list[Edge2],
    nearby_edges: list[Edge2],
    z_mm: float,
) -> list[Segment3]:
    sx0, sx1 = (p0[0], p1[0]) if p0[0] <= p1[0] else (p1[0], p0[0])
    sy0, sy1 = (p0[1], p1[1]) if p0[1] <= p1[1] else (p1[1], p0[1])
    hits = [
        e for e in nearby_edges
        if max(e[0][0], e[1][0]) >= sx0 - 1.0e-6 and min(e[0][0], e[1][0]) <= sx1 + 1.0e-6
        and max(e[0][1], e[1][1]) >= sy0 - 1.0e-6 and min(e[0][1], e[1][1]) <= sy1 + 1.0e-6
    ]
    if not hits:
        mx, my = 0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1])
        if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) > 0.05 and _point_in_region_2d(mx, my, nearby_edges):
            return [((p0[0], p0[1], z_mm), (p1[0], p1[1], z_mm))]
        return []
    return _clip_segment_to_region(p0, p1, hits, z_mm) if len(hits) == len(nearby_edges) else _clip_segment_to_region(p0, p1, edges, z_mm)


def _gyroid_field_grid(
    rot_pts: list[tuple[float, float]], period: float, z_mm: float
) -> tuple[list[float], list[float], list[list[float]]]:
    k_wave = 2.0 * math.pi / period
    cz, sz = math.cos(k_wave * z_mm), math.sin(k_wave * z_mm)
    x_min, x_max = min(p[0] for p in rot_pts), max(p[0] for p in rot_pts)
    y_min, y_max = min(p[1] for p in rot_pts), max(p[1] for p in rot_pts)
    step = max(0.45, min(period / 8.0, max(x_max - x_min, y_max - y_min) / 40.0))
    nx = max(2, min(64, int(math.ceil((x_max - x_min) / step))))
    ny = max(2, min(64, int(math.ceil((y_max - y_min) / step))))
    xs = [x_min + i * (x_max - x_min) / nx for i in range(nx + 1)]
    ys = [y_min + j * (y_max - y_min) / ny for j in range(ny + 1)]
    grid = [
        [math.sin(k_wave * xv) * math.cos(k_wave * yv) + math.sin(k_wave * yv) * cz + sz * math.cos(k_wave * xv) for xv in xs]
        for yv in ys
    ]
    return xs, ys, grid


def _gyroid_polylines(
    region: PlanarRegion,
    spacing_mm: float,
    angle_deg: float,
    z_mm: float,
) -> list[Polyline3]:
    """Marching-squares 3D TPMS gyroid iso-contours traced into continuous polylines."""
    period = max(2.0, float(spacing_mm) * 2.2)
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    edges = _loop_edges_2d(region)
    rot_pts = [_rotate_xy(float(p[0]), float(p[1]), c, -s) for p in region.outer]
    w_x_min, w_x_max = min(p[0] for p in region.outer), max(p[0] for p in region.outer)
    w_y_min, w_y_max = min(p[1] for p in region.outer), max(p[1] for p in region.outer)
    xs, ys, grid = _gyroid_field_grid(rot_pts, period, z_mm)
    bucket_step = max(0.5, (w_y_max - w_y_min) / 64.0)
    y_buckets = _build_edge_y_buckets(edges, w_y_min, bucket_step, 65)
    clipped: list[Segment3] = []
    for j in range(len(ys) - 1):
        for i in range(len(xs) - 1):
            vals = (grid[j][i], grid[j][i + 1], grid[j + 1][i + 1], grid[j + 1][i])
            for a2, b2 in _gyroid_cell_segments(xs[i], xs[i + 1], ys[j], ys[j + 1], vals, c, s):
                if max(a2[0], b2[0]) < w_x_min or min(a2[0], b2[0]) > w_x_max:
                    continue
                bj = max(0, min(64, int((0.5 * (a2[1] + b2[1]) - w_y_min) / bucket_step)))
                clipped.extend(_clip_segment_with_bbox(a2, b2, edges, y_buckets[bj], z_mm))
    return [tuple(chain) for chain in _chain_segments(clipped, tol_mm=0.05) if len(chain) >= 2]


def _honeycomb_segments(
    region: PlanarRegion, spacing_mm: float, angle_deg: float, z_mm: float
) -> list[Segment3]:
    cell = max(1.2, float(spacing_mm) * 1.45)
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    edges = _loop_edges_2d(region)
    rot_pts = [_rotate_xy(float(p[0]), float(p[1]), c, -s) for p in region.outer]
    x_min, x_max = min(p[0] for p in rot_pts) - cell, max(p[0] for p in rot_pts) + cell
    y_min, y_max = min(p[1] for p in rot_pts) - cell, max(p[1] for p in rot_pts) + cell
    w_y_min, w_y_max = min(p[1] for p in region.outer), max(p[1] for p in region.outer)
    bucket_step = max(0.5, (w_y_max - w_y_min) / 64.0)
    y_buckets = _build_edge_y_buckets(edges, w_y_min, bucket_step, 65)
    dx_step, dy_step = 1.5 * cell, math.sqrt(3.0) * cell
    hex_offsets = tuple(
        (cell * math.cos(math.radians(60.0 * k)), cell * math.sin(math.radians(60.0 * k)))
        for k in range(4)
    )
    out: list[Segment3] = []
    for col in range(math.floor(x_min / dx_step) - 1, math.ceil(x_max / dx_step) + 2):
        cx = col * dx_step
        y_off = 0.5 * dy_step if (col % 2) else 0.0
        for row in range(math.floor(y_min / dy_step) - 1, math.ceil(y_max / dy_step) + 2):
            cy = row * dy_step + y_off
            verts = [_rotate_xy(cx + ox, cy + oy, c, s) for ox, oy in hex_offsets]
            for a, b in zip(verts, verts[1:], strict=False):
                bj = max(0, min(64, int((0.5 * (a[1] + b[1]) - w_y_min) / bucket_step)))
                out.extend(_clip_segment_with_bbox(a, b, edges, y_buckets[bj], z_mm))
    return out


def _concentric_polylines(region: PlanarRegion, spacing_mm: float) -> list[Polyline3]:
    """Emit full concentric closed contour rings up to ``_MAX_CONCENTRIC_RINGS``.

    Offsets from the original clean *region* (never iteratively re-offsetting
    discretised arcs) so vertex count stays bounded and runs in milliseconds.
    """
    spacing = max(0.2, float(spacing_mm))
    xs = [p[0] for p in region.outer]
    ys = [p[1] for p in region.outer]
    if not xs or not ys:
        return []
    max_possible = min(_MAX_CONCENTRIC_RINGS, max(1, math.ceil(0.5 * max(max(xs) - min(xs), max(ys) - min(ys)) / spacing) + 1))
    out: list[Polyline3] = []
    for ring in range(max_possible):
        dist = (ring + 0.5) * spacing
        try:
            islands = inset_region(region, dist)
        except PlanarOffsetError:
            break
        if not islands:
            break
        for island in islands:
            for loop in (island.outer, *island.holes):
                if len(loop) >= 2:
                    out.append(tuple(loop))
    return out


def _flatten_polylines(polylines: list[Polyline3]) -> list[Segment3]:
    return [(a, b) for poly in polylines for a, b in zip(poly, poly[1:], strict=False)]


def generate_pattern_polylines(
    region: PlanarRegion,
    *,
    bead_width_mm: float,
    infill_fraction: float,
    pattern: str,
    base_angle_deg: float,
    alternate_angle_deg: float,
    layer_index: int,
    z_mm: float,
    layer_height_mm: float | None = None,
) -> list[Polyline3]:
    """Generate continuous multi-vertex sparse or solid infill polylines for *region*."""
    if infill_fraction <= 0.0:
        return []
    pat = normalize_infill_pattern(pattern)
    edges = _loop_edges_2d(region)
    if infill_fraction >= 1.0:
        solid_pitch = (
            solid_line_spacing_mm(bead_width_mm, layer_height_mm)
            if layer_height_mm is not None and layer_height_mm > 0.0
            else bead_width_mm
        )
        angle = base_angle_deg + (alternate_angle_deg if layer_index % 2 else 0.0)
        segs = _parallel_hatch_segments(region, solid_pitch, angle)
        return _link_polylines(_chain_segments(segs), edges, max(solid_pitch * 1.85, bead_width_mm * 2.1))
    base_spacing = bead_width_mm / max(0.02, infill_fraction)
    if pat == "gyroid":
        return _gyroid_polylines(region, base_spacing, base_angle_deg, z_mm)
    if pat == "concentric":
        return _concentric_polylines(region, base_spacing)
    if pat == "rectilinear":
        angle = base_angle_deg + (alternate_angle_deg if layer_index % 2 else 0.0)
        segs = _parallel_hatch_segments(region, base_spacing, angle)
        return _link_polylines(_chain_segments(segs), edges, base_spacing * 1.8)
    if pat == "grid":
        sp = base_spacing * 2.0
        segs = _parallel_hatch_segments(region, sp, base_angle_deg) + _parallel_hatch_segments(
            region, sp, base_angle_deg + 90.0
        )
        return _link_polylines(_chain_segments(segs), edges, sp * 1.8)
    if pat == "triangles":
        sp = base_spacing * 3.0
        segs = (
            _parallel_hatch_segments(region, sp, base_angle_deg)
            + _parallel_hatch_segments(region, sp, base_angle_deg + 60.0)
            + _parallel_hatch_segments(region, sp, base_angle_deg + 120.0)
        )
        return _link_polylines(_chain_segments(segs), edges, sp * 1.8)
    segs = _honeycomb_segments(region, base_spacing, base_angle_deg, z_mm)
    return _link_polylines(_chain_segments(segs), edges, base_spacing * 1.8)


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
    layer_height_mm: float | None = None,
) -> list[Segment3]:
    """Segment-level compatibility wrapper over :func:`generate_pattern_polylines`."""
    polylines = generate_pattern_polylines(
        region,
        bead_width_mm=bead_width_mm,
        infill_fraction=infill_fraction,
        pattern=pattern,
        base_angle_deg=base_angle_deg,
        alternate_angle_deg=alternate_angle_deg,
        layer_index=layer_index,
        z_mm=z_mm,
        layer_height_mm=layer_height_mm,
    )
    return _flatten_polylines(polylines)


__all__ = [
    "INFILL_PATTERNS",
    "INFILL_PATTERN_LABELS_EN",
    "INFILL_PATTERN_LABELS_ZH",
    "Polyline3",
    "generate_pattern_infill",
    "generate_pattern_polylines",
    "normalize_infill_pattern",
]
