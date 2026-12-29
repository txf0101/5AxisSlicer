"""Conservative CAD-region footprints, isolated against U-bend opposite legs."""

from __future__ import annotations

from dataclasses import dataclass
import itertools
import math

from OCP.Bnd import Bnd_Box
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeHalfSpace
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.gp import gp_Ax2, gp_Dir, gp_Pln, gp_Pnt

from ...models import CadModel, Vector3
from .wedge_material import _dot, _unit, _vector
from .wedge_plan import WedgeRegionBoundary


@dataclass(frozen=True, slots=True)
class WedgeFootprint:
    vertices: tuple[Vector3, ...]
    origin: Vector3
    build_axis: Vector3
    width_axis: Vector3
    transverse_axis: Vector3
    positive_boundary_columns: bool
    limitations: tuple[str, ...] = (
        "world_aabb_projection_overbounds_clipped_cad",
        "rectangle_may_include_columns_outside_actual_wedge",
        "not_a_deposited_material_or_support_certificate",
    )


def cad_wedge_footprint(
    model: CadModel,
    body_id: str,
    boundary: WedgeRegionBoundary,
    build_axis: Vector3,
    *,
    local_radius_mm: float | None = None,
) -> WedgeFootprint:
    """Clip BRep locally around the active sub-arc, then to both wedge planes.

    When *local_radius_mm* is given, first intersects the solid with a local
    cylinder of radius ``1.6 * local_radius_mm`` centered on the active region
    so >= 180 deg U-bends and coils never slice through an opposite pipe leg.
    If plane clipping still yields disconnected solids, retains only the solid
    closest to the active centerline sub-arc midpoint.
    """
    shape = model.shapes.get(body_id)
    if shape is None or shape.IsNull():
        raise ValueError("selected CAD body is missing")
    axis = _unit(build_axis, "build_axis")
    limits = _clipped_bounds(shape, boundary, axis, local_radius_mm)
    u, v = _section_basis(axis)
    origin = boundary.entry_plane.origin
    vertices = _project_rectangle(limits, origin, u, v)
    positive = _positive_columns(vertices, axis, boundary)
    return WedgeFootprint(vertices, origin, axis, u, v, positive)


def _clipped_bounds(
    shape, boundary: WedgeRegionBoundary, axis: Vector3, local_radius_mm: float | None
):
    midpoint = _midpoint(boundary.entry_plane.origin, boundary.exit_plane.origin)
    if local_radius_mm is not None and math.isfinite(local_radius_mm) and local_radius_mm > 0.0:
        shape = _clip_local_cylinder(shape, boundary, axis, midpoint, float(local_radius_mm))
    for halfspace in (boundary.entry_halfspace, boundary.exit_halfspace):
        face = BRepBuilderAPI_MakeFace(
            gp_Pln(gp_Pnt(*halfspace.origin), gp_Dir(*halfspace.normal))
        ).Face()
        reference = _vector(
            tuple(a + b for a, b in zip(halfspace.origin, halfspace.normal, strict=True)),
            "half-space reference",
        )
        solid = BRepPrimAPI_MakeHalfSpace(face, gp_Pnt(*reference)).Solid()
        common = BRepAlgoAPI_Common(shape, solid)
        common.Build()
        if not common.IsDone():
            raise ValueError("CAD wedge intersection failed")
        shape = common.Shape()
    shape = _nearest_solid(shape, midpoint)
    bounds = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, bounds, False, True)
    if bounds.IsVoid() or bounds.IsOpen():
        raise ValueError("CAD wedge has empty or unbounded geometry")
    return bounds.Get()


def _clip_local_cylinder(
    shape,
    boundary: WedgeRegionBoundary,
    axis: Vector3,
    midpoint: Vector3,
    local_radius_mm: float,
):
    radius = 1.6 * local_radius_mm
    span = math.dist(boundary.entry_plane.origin, boundary.exit_plane.origin)
    half_len = max(span, radius) + radius
    base = tuple(m - half_len * a for m, a in zip(midpoint, axis, strict=True))
    cyl_axis = gp_Ax2(gp_Pnt(*base), gp_Dir(*axis))
    cylinder = BRepPrimAPI_MakeCylinder(cyl_axis, radius, 2.0 * half_len).Solid()
    common = BRepAlgoAPI_Common(shape, cylinder)
    common.Build()
    if not common.IsDone():
        raise ValueError("local cylinder pre-clip failed")
    return common.Shape()


def _nearest_solid(shape, target: Vector3):
    solids = []
    explorer = TopExp_Explorer(shape, TopAbs_SOLID)
    while explorer.More():
        solids.append(explorer.Current())
        explorer.Next()
    if len(solids) <= 1:
        return shape
    return min(solids, key=lambda solid: _solid_distance_to_point(solid, target))


def _solid_distance_to_point(solid, target: Vector3) -> float:
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(solid, box, False, True)
    if box.IsVoid():
        return math.inf
    xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)
    cz = 0.5 * (zmin + zmax)
    return math.dist((cx, cy, cz), target)


def _midpoint(left: Vector3, right: Vector3) -> Vector3:
    return (
        0.5 * (left[0] + right[0]),
        0.5 * (left[1] + right[1]),
        0.5 * (left[2] + right[2]),
    )


def _section_basis(axis: Vector3) -> tuple[Vector3, Vector3]:
    reference_axis: Vector3 = (1.0, 0.0, 0.0) if abs(axis[0]) < 0.8 else (0.0, 1.0, 0.0)
    projection = _dot(reference_axis, axis)
    u = _unit(
        tuple(a - projection * n for a, n in zip(reference_axis, axis, strict=True)),  # type: ignore[arg-type]
        "width axis",
    )
    v: Vector3 = (
        axis[1] * u[2] - axis[2] * u[1],
        axis[2] * u[0] - axis[0] * u[2],
        axis[0] * u[1] - axis[1] * u[0],
    )
    return u, v


def _project_rectangle(limits, origin: Vector3, u: Vector3, v: Vector3):
    corners = itertools.product(*[(limits[i], limits[i + 3]) for i in range(3)])
    coordinates = []
    for point in corners:
        delta = _vector(tuple(a - b for a, b in zip(point, origin, strict=True)), "box offset")
        coordinates.append((_dot(delta, u), _dot(delta, v)))
    low_u, high_u = min(p[0] for p in coordinates), max(p[0] for p in coordinates)
    low_v, high_v = min(p[1] for p in coordinates), max(p[1] for p in coordinates)
    return tuple(
        _vector(
            tuple(origin[i] + a * u[i] + b * v[i] for i in range(3)),
            "footprint vertex",
        )
        for a, b in ((low_u, low_v), (high_u, low_v), (high_u, high_v), (low_u, high_v))
    )


def _positive_columns(vertices, axis: Vector3, boundary: WedgeRegionBoundary) -> bool:
    entry_slope = _dot(axis, boundary.entry_plane.normal)
    exit_slope = _dot(axis, boundary.exit_plane.normal)
    if min(entry_slope, exit_slope) <= 1.0e-12:
        raise ValueError("build axis must advance through wedge planes")
    return all(
        boundary.exit_halfspace.signed_distance(p) / exit_slope
        > -boundary.entry_halfspace.signed_distance(p) / entry_slope
        for p in vertices
    )


__all__ = ["WedgeFootprint", "cad_wedge_footprint"]
