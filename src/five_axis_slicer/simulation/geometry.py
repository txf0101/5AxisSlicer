"""Collision geometry in source coordinates, with explicit mesh quality."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cadquery as cq

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.resources import NozzleProfile
from ..step_loader import _first_ascii
from ..step_reader import read_root_shape
from .assets import verify_scene_assets
from .contracts import SimulationScene

Point3 = tuple[float, float, float]
Triangle = tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class CollisionGeometry:
    kind: str
    dimensions_mm: tuple[float, ...] = ()
    vertices_mm: tuple[Point3, ...] = ()
    triangles: tuple[Triangle, ...] = ()
    approximation_mm: float = 0.0
    watertight: bool = True
    cad_solid: Any | None = None
    nozzle_profile: NozzleProfile | None = None
    _radius_bound_mm: float = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.nozzle_profile is not None:
            # Match persisted numeric types before computing the input fingerprint.
            object.__setattr__(self, "nozzle_profile",
                               NozzleProfile.from_json(self.nozzle_profile.to_json()))
        required = {"sphere": 1, "box": 3, "cylinder": 2, "mesh": 0}
        if self.kind not in required or len(self.dimensions_mm) != required[self.kind]:
            raise ValueError("unsupported collision geometry dimensions")
        if any(not math.isfinite(x) or x <= 0 for x in self.dimensions_mm):
            raise ValueError("collision dimensions must be positive and finite")
        if self.kind == "mesh" and (not self.vertices_mm or not self.triangles):
            raise ValueError("collision mesh requires vertices and triangles")
        if not math.isfinite(self.approximation_mm) or self.approximation_mm < 0:
            raise ValueError("invalid collision approximation")
        # Source geometry is fixed; repeated interval bounds need only this scalar.
        object.__setattr__(self, "_radius_bound_mm", self._calculate_radius_bound())

    @property
    def radius_bound_mm(self) -> float:
        return self._radius_bound_mm

    def _calculate_radius_bound(self) -> float:
        if self.kind == "sphere":
            return self.dimensions_mm[0]
        if self.kind == "box":
            return math.sqrt(sum((v / 2) ** 2 for v in self.dimensions_mm))
        if self.kind == "cylinder":
            radius, height = self.dimensions_mm
            return math.hypot(radius, height / 2)
        return max(math.sqrt(sum(v * v for v in point)) for point in self.vertices_mm)


@dataclass(frozen=True, slots=True)
class CollisionBody:
    instance_id: str
    link_id: str
    role: str
    geometry: CollisionGeometry
    T_machine_from_body: RigidTransform
    placement_status: str = "calibrated"

    def __post_init__(self) -> None:
        if self.T_machine_from_body.source_frame != self.instance_id:
            raise ValueError("collision body transform source must match instance")
        if self.T_machine_from_body.target_frame != "machine":
            raise ValueError("collision body transform must target machine")


def mesh_from_cad(shape: Any, *, deflection_mm: float = 0.2) -> CollisionGeometry:
    """Tessellate a solid; CAD remains available for containment checks."""

    if not math.isfinite(deflection_mm) or deflection_mm <= 0:
        raise ValueError("mesh deflection must be positive")
    cad = shape if isinstance(shape, cq.Shape) else cq.Shape(shape)
    if cad.ShapeType() == "Compound" and len(cad.Solids()) == 1:
        cad = cad.Solids()[0]
    if cad.ShapeType() != "Solid" or not cad.isValid():
        raise ValueError("collision CAD must be a valid solid")
    vertices, triangles = cad.tessellate(deflection_mm)
    points = tuple((float(p.x), float(p.y), float(p.z)) for p in vertices)
    faces = tuple((int(tri[0]), int(tri[1]), int(tri[2])) for tri in triangles)
    return CollisionGeometry(
        "mesh", vertices_mm=points, triangles=faces,
        approximation_mm=deflection_mm, watertight=mesh_is_watertight(points, faces),
        cad_solid=cad.wrapped,
    )


def mesh_is_watertight(vertices: tuple[Point3, ...], faces: tuple[Triangle, ...]) -> bool:
    """Require each geometric edge twice; CAD face seams may duplicate vertices."""

    rounded = [(round(point[0], 5), round(point[1], 5), round(point[2], 5))
               for point in vertices]
    edges: Counter[tuple[Point3, Point3]] = Counter()
    directed: Counter[tuple[Point3, Point3]] = Counter()
    for a, b, c in faces:
        if (len({a, b, c}) < 3 or max(a, b, c) >= len(vertices)
                or min(a, b, c) < 0
                or len({rounded[a], rounded[b], rounded[c]}) < 3):
            return False
        for left, right in ((a, b), (b, c), (c, a)):
            first, second = rounded[left], rounded[right]
            edges[(first, second) if first < second else (second, first)] += 1
            directed[(first, second)] += 1
    return bool(edges) and all(count == 2 for count in edges.values()) and all(
        count == directed[(right, left)] for (left, right), count in directed.items()
    )


def load_step_collision_geometries(
    scene: SimulationScene, *, deflection_mm: float = 0.2
) -> dict[str, CollisionGeometry]:
    """Resolve every saved XCAF selector against the unchanged STEP assembly."""

    issues = verify_scene_assets(scene)
    if issues:
        raise ValueError("scene assets invalid: " + ", ".join(issues))
    step_assets = [asset for asset in scene.assets if asset.format == "step"]
    if len({asset.path for asset in step_assets}) != 1:
        raise ValueError("one STEP assembly is required for this collision loader")
    path = Path(step_assets[0].path)
    _, _, metadata = read_root_shape(
        path, length_unit_override=None, cancel_check=None, first_ascii=_first_ascii
    )
    if len(metadata) != len(scene.instances):
        raise ValueError("STEP instance count changed")
    result: dict[str, CollisionGeometry] = {}
    for item, entry in zip(scene.instances, metadata, strict=True):
        if item.name != entry.name:
            raise ValueError(f"STEP instance changed: {item.instance_id}")
        result[item.instance_id] = mesh_from_cad(entry.shape, deflection_mm=deflection_mm)
    return result
