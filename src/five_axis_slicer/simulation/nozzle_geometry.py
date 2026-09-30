"""Build a closed collision mesh from a selected nozzle's R-Z envelope."""

from __future__ import annotations

import math

from ..manufacturing.nozzle_envelope import is_consistent_outer_profile
from ..manufacturing.resources import NozzleProfile
from .geometry import CollisionGeometry, Point3, Triangle, mesh_is_watertight


def nozzle_collision_geometry(profile: NozzleProfile, *, sides: int = 96) -> CollisionGeometry:
    """Revolve the outer envelope; the orifice remains a disclosed solid proxy."""
    points = profile.outer_profile_rz_mm
    if not is_consistent_outer_profile(points, profile.length_mm,
                                       profile.orifice_diameter_mm):
        raise ValueError("selected nozzle has no consistent R-Z envelope")
    if sides < 16:
        raise ValueError("nozzle mesh requires at least 16 angular sides")
    vertices: list[Point3] = []
    rings: list[tuple[int, ...]] = []
    for radius, z in points:
        if radius == 0:
            rings.append((len(vertices),))
            vertices.append((0.0, 0.0, z))
        else:
            ring = tuple(range(len(vertices), len(vertices) + sides))
            rings.append(ring)
            vertices.extend((radius * math.cos(2 * math.pi * i / sides),
                             radius * math.sin(2 * math.pi * i / sides), z)
                            for i in range(sides))
    triangles = _wall_faces(rings, sides)
    if len(rings[0]) > 1:
        center = len(vertices)
        vertices.append((0.0, 0.0, points[0][1]))
        triangles.extend((center, rings[0][(i + 1) % sides], rings[0][i])
                         for i in range(sides))
    if len(rings[-1]) > 1:
        center = len(vertices)
        vertices.append((0.0, 0.0, points[-1][1]))
        triangles.extend((center, rings[-1][i], rings[-1][(i + 1) % sides])
                         for i in range(sides))
    mesh_vertices, mesh_faces = tuple(vertices), tuple(triangles)
    if not mesh_is_watertight(mesh_vertices, mesh_faces):
        raise ValueError("selected nozzle envelope does not form a closed mesh")
    error = max(radius for radius, _ in points) * (1 - math.cos(math.pi / sides))
    return CollisionGeometry("mesh", vertices_mm=mesh_vertices,
                             triangles=mesh_faces, approximation_mm=error,
                             nozzle_profile=profile)


def _wall_faces(rings: list[tuple[int, ...]], sides: int) -> list[Triangle]:
    triangles: list[Triangle] = []
    for lower, upper in zip(rings, rings[1:], strict=False):
        if len(lower) == len(upper) == 1:
            raise ValueError("nozzle envelope has a zero-radius wall")
        for i in range(sides):
            j = (i + 1) % sides
            if len(lower) == 1:
                triangles.append((lower[0], upper[j], upper[i]))
            elif len(upper) == 1:
                triangles.append((lower[i], lower[j], upper[0]))
            else:
                triangles.extend(((lower[i], lower[j], upper[j]),
                                  (lower[i], upper[j], upper[i])))
    return triangles


def nozzle_stl(geometry: CollisionGeometry) -> bytes:
    """Serialize the exact collision triangles for the matching visual asset."""
    lines = ["solid selected_nozzle"]
    for face in geometry.triangles:
        lines.extend(("facet normal 0 0 0", "outer loop",
                      *("vertex " + " ".join(format(v, ".17g")
                        for v in geometry.vertices_mm[index]) for index in face),
                      "endloop", "endfacet"))
    lines.append("endsolid selected_nozzle")
    return ("\n".join(lines) + "\n").encode("ascii")
