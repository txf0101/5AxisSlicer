"""A positive-volume overlap ball surviving a material boundary error band."""
from __future__ import annotations

import math
from itertools import product
from typing import Any

import cadquery as cq

from .geometry import Point3


def overlap_ball(tool: Any, material: Any, common: Any, error_mm: float,
                 distance_tolerance_mm: float, minimum_volume_mm3: float) -> Point3 | None:
    """Closed-surface homotopy preserves interior points deeper than its error."""
    tool_boundary = cq.Compound.makeCompound(tool.Shells())
    material_boundary = cq.Compound.makeCompound(material.Shells())
    for solid in common.Solids():
        for point in _candidates(solid):
            if not _inside(tool, point, distance_tolerance_mm) or not _inside(material, point, distance_tolerance_mm):
                continue
            vertex = cq.Vertex.makeVertex(*point)
            radius = min(tool_boundary.distance(vertex)-distance_tolerance_mm,
                         material_boundary.distance(vertex)-error_mm-distance_tolerance_mm)
            if radius > 0 and 4*math.pi*radius**3/3 > minimum_volume_mm3:
                return point
    return None


def _candidates(solid: Any):
    # A hollow or concave intersection can have its centroid outside the solid.
    # This finite search supplies witnesses only; exhaustion proves nothing.
    yield solid.Center().toTuple()
    box = solid.BoundingBox()
    ranges = ((box.xmin, box.xmax), (box.ymin, box.ymax), (box.zmin, box.zmax))
    for fractions in product((0.5, 0.25, 0.75), repeat=3):
        yield tuple(lo + fraction*(hi-lo)
                    for (lo, hi), fraction in zip(ranges, fractions))


def _inside(shape: Any, point: Point3, tolerance: float) -> bool:
    return any(solid.isInside(point, tolerance) for solid in shape.Solids())
