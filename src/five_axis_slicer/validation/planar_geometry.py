"""Independent polygon and bead-sweep measurements; no path-generation helpers."""

from __future__ import annotations

import math

import numpy as np

from ..algorithms.planar.region import PlanarRegion


def polygon_area(region: PlanarRegion) -> float:
    def area(loop):
        return abs(sum(a[0] * b[1] - a[1] * b[0] for a, b in zip(loop, loop[1:]))) / 2

    return area(region.outer) - sum(area(hole) for hole in region.holes)


def boundary_edges(region: PlanarRegion):
    edges = [
        (a[:2], b[:2]) for loop in (region.outer, *region.holes) for a, b in zip(loop, loop[1:])
    ]
    values = np.asarray(edges, dtype=float)
    return values[:, 0], values[:, 1]


def point_segment_distances(points, a, b):
    delta = b - a
    length2 = np.sum(delta * delta, axis=-1)
    fraction = np.sum((points - a) * delta, axis=-1) / np.maximum(length2, 1e-30)
    return np.linalg.norm(points - (a + np.clip(fraction, 0, 1)[..., None] * delta), axis=-1)


def inside_points(points, region: PlanarRegion):
    if len(points) == 0:
        return np.zeros(0, dtype=bool)
    result = np.zeros(len(points), dtype=bool)
    on_boundary = np.zeros(len(points), dtype=bool)
    x, y = points[:, 0], points[:, 1]
    for a, b in zip(*boundary_edges(region)):
        ax, ay, bx, by = float(a[0]), float(a[1]), float(b[0]), float(b[1])
        xlo, xhi = (ax, bx) if ax <= bx else (bx, ax)
        ylo, yhi = (ay, by) if ay <= by else (by, ay)
        cand = np.flatnonzero(
            (x >= xlo - 1e-7) & (x <= xhi + 1e-7) & (y >= ylo - 1e-7) & (y <= yhi + 1e-7)
        )
        if cand.size:
            on_boundary[cand] |= point_segment_distances(points[cand], a, b) <= 1e-8
        if ay != by:
            result ^= ((ay > y) != (by > y)) & (x < (bx - ax) * (y - ay) / (by - ay) + ax)
    return result | on_boundary


def segment_clearance(a, b, edges) -> float:
    """Exact minimum XY distance to every polygon boundary segment."""
    a, b = np.asarray(a[:2]), np.asarray(b[:2])
    c, d = edges
    minimum = min(
        float(np.min(point_segment_distances(c, a, b))),
        float(np.min(point_segment_distances(d, a, b))),
        float(np.min(point_segment_distances(a, c, d))),
        float(np.min(point_segment_distances(b, c, d))),
    )
    direction, other = b - a, d - c
    denominator = direction[0] * other[:, 1] - direction[1] * other[:, 0]
    valid = np.abs(denominator) > 1e-14
    difference = c[valid] - a
    t = (difference[:, 0] * other[valid, 1] - difference[:, 1] * other[valid, 0]) / denominator[
        valid
    ]
    u = (difference[:, 0] * direction[1] - difference[:, 1] * direction[0]) / denominator[valid]
    if np.any((t >= 0) & (t <= 1) & (u >= 0) & (u <= 1)):
        return 0.0
    return minimum


def segment_outside(a, b, width, region: PlanarRegion, edges) -> tuple[float, float]:
    samples = np.linspace(np.asarray(a[:2]), np.asarray(b[:2]), 17)
    outside = samples[~inside_points(samples, region)]
    centre_error = 0.0
    for point in outside:
        centre_error = max(centre_error, float(np.min(point_segment_distances(point, *edges))))
    clearance = segment_clearance(a, b, edges)
    bead_error = max(0.0, width / 2 - clearance, centre_error + width / 2 if len(outside) else 0)
    return centre_error, bead_error


def _pack_strokes(segments: list) -> list[tuple]:
    strokes: dict[int, list] = {}
    for segment in segments:
        strokes.setdefault(segment[5], []).append(segment)
    packed: list[tuple] = []
    for stroke in strokes.values():
        a_arr = np.asarray([s[2][:2] for s in stroke], dtype=float)
        b_arr = np.asarray([s[3][:2] for s in stroke], dtype=float)
        r_arr = np.asarray([float(s[4]) * 0.5 + 1e-9 for s in stroke], dtype=float)
        seg_lo = np.minimum(a_arr, b_arr) - r_arr[:, None]
        seg_hi = np.maximum(a_arr, b_arr) + r_arr[:, None]
        packed.append((a_arr, b_arr, r_arr, seg_lo, seg_hi, seg_lo.min(axis=0), seg_hi.max(axis=0)))
    return packed


def _accumulate_stroke_counts(points: np.ndarray, packed: list[tuple]) -> np.ndarray:
    counts = np.zeros(len(points), dtype=np.uint32)
    if len(points) == 0:
        return counts
    px, py = points[:, 0], points[:, 1]
    clo = (float(px.min()), float(py.min()))
    chi = (float(px.max()), float(py.max()))
    for a_arr, b_arr, r_arr, seg_lo, seg_hi, st_lo, st_hi in packed:
        if st_hi[0] < clo[0] or st_lo[0] > chi[0] or st_hi[1] < clo[1] or st_lo[1] > chi[1]:
            continue
        s_idx = np.flatnonzero(
            (px >= st_lo[0]) & (px <= st_hi[0]) & (py >= st_lo[1]) & (py <= st_hi[1])
        )
        if s_idx.size == 0:
            continue
        s_pts = points[s_idx]
        s_mask = np.zeros(s_idx.size, dtype=bool)
        for i in range(len(r_arr)):
            local = np.flatnonzero(
                (~s_mask)
                & (s_pts[:, 0] >= seg_lo[i, 0])
                & (s_pts[:, 0] <= seg_hi[i, 0])
                & (s_pts[:, 1] >= seg_lo[i, 1])
                & (s_pts[:, 1] <= seg_hi[i, 1])
            )
            if local.size:
                s_mask[local] |= (
                    point_segment_distances(s_pts[local], a_arr[i], b_arr[i]) <= r_arr[i]
                )
        counts[s_idx[s_mask]] += 1
    return counts


def sample_region_coverage(region, segments, cell):
    """Count unions of continuous strokes, avoiding false overlap at tessellation joints."""
    outer = np.asarray(region.outer)
    low, high = outer[:, :2].min(axis=0), outer[:, :2].max(axis=0)
    x = np.arange(low[0] + cell / 2, high[0], cell)
    y = np.arange(low[1] + cell / 2, high[1], cell)
    packed = _pack_strokes(segments)
    sampled = covered = overlap = 0
    row_step = max(1, 65536 // max(1, len(x)))
    for row in range(0, len(y), row_step):
        xx, yy = np.meshgrid(x, y[row : row + row_step])
        points = np.column_stack((xx.ravel(), yy.ravel()))
        points = points[inside_points(points, region)]
        counts = _accumulate_stroke_counts(points, packed)
        sampled += len(points)
        covered += int(np.count_nonzero(counts))
        overlap += int(np.count_nonzero(counts > 1))
    return tuple(value * cell * cell for value in (sampled, covered, overlap))


def valid_grid(value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError("planar.measurement_grid_invalid")
    return value
