"""Single-pass medial centerline fallback for thin blade tips and narrow trailing edges."""

from __future__ import annotations

import math

from ...models import Vector3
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


def thin_wall_centerline_segments(
    region: PlanarRegion,
    bead_width_mm: float,
    z_mm: float,
) -> tuple[Segment3, ...]:
    """Emit a conservative single-bead centerline for sliver regions with collapsed offset.

    When a narrow blade trailing edge or fin has mean thickness ``t = 2 * A / P``
    between ``0.22 * w`` and ``1.05 * w``, wall-inset collapses to empty. Sampling
    the principal axis between opposite extreme vertices yields a clean, non-self-
    intersecting single bead that fills the narrow tip without over-extruding.
    """
    if bead_width_mm <= 0.0 or region.holes:
        return ()
    loop = region.outer
    if len(loop) < 4:
        return ()
    area = _polygon_area(loop)
    perim = _polygon_perimeter(loop)
    if perim <= 1.0e-6:
        return ()
    mean_width = 2.0 * area / perim
    if mean_width < 0.22 * bead_width_mm or mean_width > 1.05 * bead_width_mm:
        return ()

    # Find principal axis endpoints (two farthest vertices along the ribbon).
    best_d = -1.0
    p0 = loop[0]
    p1 = loop[0]
    step = max(1, len(loop) // 48)
    sampled = loop[::step]
    for i, a in enumerate(sampled):
        for b in sampled[i + 1 :]:
            d = _dist2(a, b)
            if d > best_d:
                best_d = d
                p0, p1 = a, b
    if best_d < 1.2 * bead_width_mm:
        return ()
    ux = (p1[0] - p0[0]) / best_d
    uy = (p1[1] - p0[1]) / best_d
    # Trim ends by half bead width so the single bead stays inside the boundary.
    trim = min(0.45 * bead_width_mm, 0.2 * best_d)
    s = (p0[0] + ux * trim, p0[1] + uy * trim, z_mm)
    e = (p1[0] - ux * trim, p1[1] - uy * trim, z_mm)
    if _dist2(s, e) < 0.4 * bead_width_mm:
        return ()
    return ((s, e),)


__all__ = ["thin_wall_centerline_segments"]
