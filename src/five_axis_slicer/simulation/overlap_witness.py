"""A positive-volume overlap ball surviving a material boundary error band."""
from __future__ import annotations

import math
from itertools import product
from typing import Any

from .geometry import Point3


def minimum_witness_radius(minimum_volume_mm3: float) -> float:
    if minimum_volume_mm3 <= 0:
        return 0.0
    return (3.0 * minimum_volume_mm3 / (4.0 * math.pi)) ** (1.0 / 3.0)


def overlap_ball(tool: Any, material: Any, common: Any, error_mm: float,
                 distance_tolerance_mm: float, minimum_volume_mm3: float) -> Point3 | None:
    """Closed-surface homotopy preserves interior points deeper than its error."""
    import cadquery as cq

    r_min = minimum_witness_radius(minimum_volume_mm3)
    need_tool = r_min + distance_tolerance_mm
    # Bnd_Box can be padded slightly outward; allow a conservative 1e-5 mm slack.
    min_span = max(0.0, 2.0 * need_tool - 2.0e-5)
    tool_boundary: Any | None = None
    material_boundary: Any | None = None
    for solid in common.Solids():
        box = solid.BoundingBox()
        if (box.xmax - box.xmin < min_span or box.ymax - box.ymin < min_span
                or box.zmax - box.zmin < min_span):
            continue
        for point in _candidates(solid, box):
            if (not _inside(tool, point, distance_tolerance_mm)
                    or not _inside(material, point, distance_tolerance_mm)):
                continue
            if tool_boundary is None:
                tool_boundary = cq.Compound.makeCompound(tool.Shells())
            vertex = cq.Vertex.makeVertex(*point)
            d_tool = tool_boundary.distance(vertex) - distance_tolerance_mm
            if d_tool <= r_min:
                continue
            if material_boundary is None:
                material_boundary = cq.Compound.makeCompound(material.Shells())
            d_mat = material_boundary.distance(vertex) - error_mm - distance_tolerance_mm
            radius = min(d_tool, d_mat)
            if radius > 0 and 4 * math.pi * radius**3 / 3 > minimum_volume_mm3:
                return point
    return None


def _candidates(solid: Any, box: Any):
    # A hollow or concave intersection can have its centroid outside the solid.
    # This finite search supplies witnesses only; exhaustion proves nothing.
    yield solid.Center().toTuple()
    ranges = ((box.xmin, box.xmax), (box.ymin, box.ymax), (box.zmin, box.zmax))
    for fractions in product((0.5, 0.25, 0.75), repeat=3):
        yield tuple(lo + fraction * (hi - lo)
                    for (lo, hi), fraction in zip(ranges, fractions))


def _inside(shape: Any, point: Point3, tolerance: float) -> bool:
    return any(solid.isInside(point, tolerance) for solid in shape.Solids())
