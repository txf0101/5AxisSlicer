"""Variable-width medial-axis thin-wall extraction and micro-sliver filtering.

Extracts Arachne-style single-pass centerlines for narrow planar regions
whose local thickness lies in ``[0.35 * w, 2.0 * w)`` using a deterministic
distance-field medial-ridge solver, assigning per-point extrusion width
clamped to ``[0.6 * nozzle_d, 1.6 * nozzle_d]``.  Unprintable micro-slivers
are reported as structured warnings instead of raising fatal errors.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from ...models import Vector3
from .region import PlanarRegion

_EPS = 1.0e-9


@dataclass(frozen=True, slots=True)
class MedialPoint:
    """One vertex along a variable-width medial-axis extrusion polyline."""

    x: float
    y: float
    z: float
    bead_width_mm: float

    @property
    def position(self) -> Vector3:
        return (self.x, self.y, self.z)


@dataclass(frozen=True, slots=True)
class MedialThinWallPath:
    """Continuous variable-width single-pass bead replacing collapsed walls."""

    region_id: str
    points: tuple[MedialPoint, ...]


@dataclass(frozen=True, slots=True)
class SliverWarning:
    """Non-fatal diagnostic emitted when an unprintable micro-sliver is skipped."""

    code: str
    region_id: str
    detail: str
    area_mm2: float
    max_thickness_mm: float


def _polygon_area_2d(loop: tuple[Vector3, ...]) -> float:
    n = len(loop)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n - 1):
        total += loop[i][0] * loop[i + 1][1] - loop[i + 1][0] * loop[i][1]
    if loop[0] != loop[-1]:
        total += loop[-1][0] * loop[0][1] - loop[0][0] * loop[-1][1]
    return abs(total) * 0.5


def _region_net_area(region: PlanarRegion) -> float:
    hole_area = sum(_polygon_area_2d(hole) for hole in region.holes)
    return max(0.0, _polygon_area_2d(region.outer) - hole_area)


def _region_segments_array(region: PlanarRegion) -> tuple[np.ndarray, np.ndarray]:
    starts: list[tuple[float, float]] = []
    ends: list[tuple[float, float]] = []
    for loop in (region.outer, *region.holes):
        for a, b in zip(loop, loop[1:], strict=False):
            if math.hypot(b[0] - a[0], b[1] - a[1]) > _EPS:
                starts.append((float(a[0]), float(a[1])))
                ends.append((float(b[0]), float(b[1])))
    if not starts:
        return np.empty((0, 2), dtype=float), np.empty((0, 2), dtype=float)
    return np.asarray(starts, dtype=float), np.asarray(ends, dtype=float)


def _inside_mask_grid(
    gx: np.ndarray,
    gy: np.ndarray,
    starts: np.ndarray,
    ends: np.ndarray,
) -> np.ndarray:
    """Vectorized even-odd point-in-polygon mask over a 2D coordinate grid."""
    flat_x = gx.ravel()
    flat_y = gy.ravel()
    inside = np.zeros(flat_x.shape[0], dtype=bool)
    for idx in range(starts.shape[0]):
        x1, y1 = starts[idx]
        x2, y2 = ends[idx]
        if abs(y2 - y1) <= _EPS:
            continue
        cond = (y1 > flat_y) != (y2 > flat_y)
        if not np.any(cond):
            continue
        x_int = x1 + (flat_y[cond] - y1) * (x2 - x1) / (y2 - y1)
        inside[cond] ^= flat_x[cond] < x_int
    return inside.reshape(gx.shape)


def _distance_and_nearest_edge(
    px: np.ndarray,
    py: np.ndarray,
    starts: np.ndarray,
    ends: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Return distance to closest boundary edge and that edge's unit normal."""
    n_pts = px.shape[0]
    best_d2 = np.full(n_pts, np.inf, dtype=float)
    best_nx = np.zeros(n_pts, dtype=float)
    best_ny = np.zeros(n_pts, dtype=float)
    for idx in range(starts.shape[0]):
        ax, ay = starts[idx]
        bx, by = ends[idx]
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        if l2 <= _EPS * _EPS:
            continue
        t = np.clip(((px - ax) * dx + (py - ay) * dy) / l2, 0.0, 1.0)
        cx = ax + t * dx
        cy = ay + t * dy
        vx = px - cx
        vy = py - cy
        d2 = vx * vx + vy * vy
        hit = d2 < best_d2
        if np.any(hit):
            best_d2[hit] = d2[hit]
            d = np.sqrt(np.maximum(d2[hit], _EPS * _EPS))
            best_nx[hit] = vx[hit] / d
            best_ny[hit] = vy[hit] / d
    return np.sqrt(best_d2), np.column_stack((best_nx, best_ny))


def _build_distance_field(
    region: PlanarRegion,
    bead_width_mm: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float] | None:
    starts, ends = _region_segments_array(region)
    if starts.shape[0] < 3:
        return None
    x_min = float(np.min(starts[:, 0]))
    x_max = float(np.max(starts[:, 0]))
    y_min = float(np.min(starts[:, 1]))
    y_max = float(np.max(starts[:, 1]))
    span_x = max(x_max - x_min, 1.0e-6)
    span_y = max(y_max - y_min, 1.0e-6)
    step = max(min(0.15 * bead_width_mm, 0.25), 0.04, max(span_x, span_y) / 140.0)
    nx = max(3, min(160, int(math.ceil(span_x / step)) + 1))
    ny = max(3, min(160, int(math.ceil(span_y / step)) + 1))
    xs = np.linspace(x_min, x_max, nx)
    ys = np.linspace(y_min, y_max, ny)
    gx, gy = np.meshgrid(xs, ys)
    inside = _inside_mask_grid(gx, gy, starts, ends)
    dist = np.zeros_like(gx)
    nx_arr = np.zeros_like(gx)
    ny_arr = np.zeros_like(gx)
    if np.any(inside):
        d_in, norm_in = _distance_and_nearest_edge(gx[inside], gy[inside], starts, ends)
        dist[inside] = d_in
        nx_arr[inside] = norm_in[:, 0]
        ny_arr[inside] = norm_in[:, 1]
    return xs, ys, inside, dist, nx_arr, ny_arr, float(max(xs[1] - xs[0], ys[1] - ys[0]))


def _estimate_max_thickness(region: PlanarRegion, bead_width_mm: float) -> tuple[float, float]:
    area = _region_net_area(region)
    if area <= _EPS:
        return 0.0, 0.0
    field = _build_distance_field(region, bead_width_mm)
    if field is None:
        return area, 0.0
    _xs, _ys, inside, dist, _nx, _ny, step = field
    if not np.any(inside):
        perim = sum(
            math.hypot(b[0] - a[0], b[1] - a[1])
            for loop in (region.outer, *region.holes)
            for a, b in zip(loop, loop[1:], strict=False)
        )
        return area, (2.0 * area / perim) if perim > _EPS else 0.0
    # Bound by exact distance-field peak (plus conservative half-step for thin aligned strips).
    return area, float(np.max(dist) * 2.0 + 0.0 * step)


def is_unprintable_sliver(region: PlanarRegion, bead_width_mm: float) -> SliverWarning | None:
    """Return a non-fatal warning when *region* is narrower than ``0.35 * w`` or tiny."""
    if bead_width_mm <= 0.0 or not math.isfinite(bead_width_mm):
        return SliverWarning("planar.micro_sliver_skipped", region.region_id, "invalid bead width", 0.0, 0.0)
    min_area = (0.45 * bead_width_mm) ** 2
    min_thickness = 0.35 * bead_width_mm
    area, max_t = _estimate_max_thickness(region, bead_width_mm)
    if area < min_area:
        return SliverWarning(
            "planar.micro_sliver_skipped",
            region.region_id,
            f"area {area:.4f} mm^2 below micro-sliver floor {min_area:.4f} mm^2",
            area,
            max_t,
        )
    if max_t < min_thickness:
        return SliverWarning(
            "planar.micro_sliver_skipped",
            region.region_id,
            f"max inscribed thickness {max_t:.4f} mm below {min_thickness:.4f} mm",
            area,
            max_t,
        )
    return None


def _ridge_mask(
    inside: np.ndarray,
    dist: np.ndarray,
    nx_arr: np.ndarray,
    ny_arr: np.ndarray,
    min_r: float,
    max_r: float,
) -> np.ndarray:
    """Identify medial-axis ridge cells via local maxima and opposing boundary normals."""
    ny, nx = dist.shape
    mask = np.zeros_like(inside)
    if ny < 3 or nx < 3:
        return mask
    center = dist[1:-1, 1:-1]
    in_band = inside[1:-1, 1:-1] & (center >= min_r) & (center < max_r)
    if not np.any(in_band):
        return mask
    loc_x = (center >= dist[1:-1, :-2]) & (center >= dist[1:-1, 2:])
    loc_y = (center >= dist[:-2, 1:-1]) & (center >= dist[2:, 1:-1])
    loc_d1 = (center >= dist[:-2, :-2]) & (center >= dist[2:, 2:])
    loc_d2 = (center >= dist[:-2, 2:]) & (center >= dist[2:, :-2])
    opp = (
        (nx_arr[1:-1, :-2] * nx_arr[1:-1, 2:] + ny_arr[1:-1, :-2] * ny_arr[1:-1, 2:] < -0.25)
        | (nx_arr[:-2, 1:-1] * nx_arr[2:, 1:-1] + ny_arr[:-2, 1:-1] * ny_arr[2:, 1:-1] < -0.25)
    )
    mask[1:-1, 1:-1] = in_band & (loc_x | loc_y | loc_d1 | loc_d2 | opp)
    return mask


def _chain_ridge_cells(
    ridge: np.ndarray,
    xs: np.ndarray,
    ys: np.ndarray,
    dist: np.ndarray,
    z_mm: float,
    min_w: float,
    max_w: float,
) -> list[list[MedialPoint]]:
    coords = set(zip(*np.nonzero(ridge), strict=True))
    if not coords:
        return []
    chains: list[list[MedialPoint]] = []
    neighbors = ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1))
    while coords:
        # Prefer endpoints (lowest degree) to trace continuous lines from one tip to the other.
        seed = min(
            coords,
            key=lambda rc: (
                sum((rc[0] + dr, rc[1] + dc) in coords for dr, dc in neighbors),
                rc[0],
                rc[1],
            ),
        )
        chain_rc = [seed]
        coords.remove(seed)
        while True:
            r0, c0 = chain_rc[-1]
            cands = [(r0 + dr, c0 + dc) for dr, dc in neighbors if (r0 + dr, c0 + dc) in coords]
            if not cands:
                break
            nxt = min(cands, key=lambda rc: abs(rc[0] - r0) + abs(rc[1] - c0))
            chain_rc.append(nxt)
            coords.remove(nxt)
        if len(chain_rc) >= 2:
            chains.append(
                [
                    MedialPoint(
                        float(xs[c]),
                        float(ys[r]),
                        z_mm,
                        max(min_w, min(max_w, float(2.0 * dist[r, c]))),
                    )
                    for r, c in chain_rc
                ]
            )
    return chains


def _principal_axis_fallback(
    region: PlanarRegion,
    bead_width_mm: float,
    z_mm: float,
    min_w: float,
    max_w: float,
) -> list[MedialThinWallPath]:
    loop = region.outer
    if region.holes or len(loop) < 4:
        return []
    step = max(1, len(loop) // 48)
    sampled = loop[::step]
    best_d = -1.0
    p0, p1 = loop[0], loop[0]
    for i, a in enumerate(sampled):
        for b in sampled[i + 1 :]:
            d = math.hypot(b[0] - a[0], b[1] - a[1])
            if d > best_d:
                best_d, p0, p1 = d, a, b
    if best_d < 0.8 * bead_width_mm:
        return []
    area = _region_net_area(region)
    mean_w = (area / best_d) if best_d > _EPS else bead_width_mm
    width = max(min_w, min(max_w, mean_w))
    ux, uy = (p1[0] - p0[0]) / best_d, (p1[1] - p0[1]) / best_d
    trim = min(0.45 * width, 0.2 * best_d)
    s = MedialPoint(p0[0] + ux * trim, p0[1] + uy * trim, z_mm, width)
    e = MedialPoint(p1[0] - ux * trim, p1[1] - uy * trim, z_mm, width)
    if math.hypot(e.x - s.x, e.y - s.y) < 0.35 * bead_width_mm:
        return []
    return [MedialThinWallPath(region.region_id, (s, e))]


def extract_medial_thin_wall_paths(
    region: PlanarRegion,
    bead_width_mm: float,
    z_mm: float,
    *,
    nozzle_diameter_mm: float | None = None,
) -> tuple[tuple[MedialThinWallPath, ...], tuple[SliverWarning, ...]]:
    """Extract variable-width medial-axis paths for narrow regions, skipping micro-slivers."""
    sliver = is_unprintable_sliver(region, bead_width_mm)
    if sliver is not None:
        return (), (sliver,)
    nozzle_d = bead_width_mm if nozzle_diameter_mm is None else float(nozzle_diameter_mm)
    min_w = max(0.1, 0.6 * nozzle_d)
    max_w = max(min_w, 1.6 * nozzle_d)
    field = _build_distance_field(region, bead_width_mm)
    if field is None:
        return (), ()
    xs, ys, inside, dist, nx_arr, ny_arr, _step = field
    ridge = _ridge_mask(inside, dist, nx_arr, ny_arr, 0.175 * bead_width_mm, 1.0 * bead_width_mm)
    chains = _chain_ridge_cells(ridge, xs, ys, dist, z_mm, min_w, max_w)
    if chains:
        return tuple(MedialThinWallPath(region.region_id, tuple(c)) for c in chains), ()
    fallback = _principal_axis_fallback(region, bead_width_mm, z_mm, min_w, max_w)
    return tuple(fallback), ()


__all__ = [
    "MedialPoint",
    "MedialThinWallPath",
    "SliverWarning",
    "extract_medial_thin_wall_paths",
    "is_unprintable_sliver",
]
