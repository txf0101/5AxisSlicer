"""Single-pass medial centerline fallback for thin blade tips and narrow trailing edges."""

from __future__ import annotations

import math

from ...models import Vector3
from .medial_thin_wall import (
    MedialThinWallPath,
    SliverWarning,
    extract_medial_thin_wall_paths,
)
from .region import PlanarRegion

Segment3 = tuple[Vector3, Vector3]


def _dist2(a: Vector3, b: Vector3) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _polygon_area(loop: tuple[Vector3, ...]) -> float:
    n = len(loop)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x0, y0 = loop[i][0], loop[i][1]
        x1, y1 = loop[(i + 1) % n][0], loop[(i + 1) % n][1]
        total += x0 * y1 - x1 * y0
    return abs(total) * 0.5


def _polygon_perimeter(loop: tuple[Vector3, ...]) -> float:
    n = len(loop)
    if n < 2:
        return 0.0
    total = 0.0
    for i in range(n - 1):
        total += _dist2(loop[i], loop[i + 1])
    if loop[0] != loop[-1]:
        total += _dist2(loop[-1], loop[0])
    return total


def thin_wall_medial_paths(
    region: PlanarRegion,
    bead_width_mm: float,
    z_mm: float,
    *,
    nozzle_diameter_mm: float | None = None,
) -> tuple[tuple[MedialThinWallPath, ...], tuple[SliverWarning, ...]]:
    """Extract variable-width medial-axis thin-wall polylines and micro-sliver warnings."""
    return extract_medial_thin_wall_paths(
        region, bead_width_mm, z_mm, nozzle_diameter_mm=nozzle_diameter_mm
    )


def _fallback_axis_segment(
    region: PlanarRegion, bead_width_mm: float, z_mm: float
) -> tuple[Segment3, ...]:
    if bead_width_mm <= 0.0 or region.holes or len(region.outer) < 4:
        return ()
    loop = region.outer
    perim = _polygon_perimeter(loop)
    if perim <= 1.0e-6:
        return ()
    mean_width = 2.0 * _polygon_area(loop) / perim
    if mean_width < 0.35 * bead_width_mm or mean_width > 1.05 * bead_width_mm:
        return ()
    best_d = -1.0
    p0: Vector3 = loop[0]
    p1: Vector3 = loop[0]
    sampled = loop[:: max(1, len(loop) // 48)]
    for i, a in enumerate(sampled):
        for b in sampled[i + 1 :]:
            d = _dist2(a, b)
            if d > best_d:
                best_d, p0, p1 = d, a, b
    if best_d < 1.2 * bead_width_mm:
        return ()
    ux, uy = (p1[0] - p0[0]) / best_d, (p1[1] - p0[1]) / best_d
    trim = min(0.45 * bead_width_mm, 0.2 * best_d)
    s: Vector3 = (p0[0] + ux * trim, p0[1] + uy * trim, z_mm)
    e: Vector3 = (p1[0] - ux * trim, p1[1] - uy * trim, z_mm)
    return ((s, e),) if _dist2(s, e) >= 0.4 * bead_width_mm else ()


def thin_wall_centerline_segments(
    region: PlanarRegion,
    bead_width_mm: float,
    z_mm: float,
) -> tuple[Segment3, ...]:
    """Emit conservative centerline segments for narrow regions with collapsed offset."""
    paths, _warnings = extract_medial_thin_wall_paths(region, bead_width_mm, z_mm)
    if paths:
        segs = tuple(
            (a.position, b.position)
            for path in paths
            for a, b in zip(path.points, path.points[1:], strict=False)
        )
        if segs:
            return segs
    return _fallback_axis_segment(region, bead_width_mm, z_mm)


__all__ = ["thin_wall_centerline_segments", "thin_wall_medial_paths"]
