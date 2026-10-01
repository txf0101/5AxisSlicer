"""Static pair queries with mesh containment and explicit uncertainty."""

from __future__ import annotations

import math
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Callable, Protocol

import numpy as np
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.TopAbs import TopAbs_IN, TopAbs_ON
from OCP.gp import gp_Pnt

from ..manufacturing.coordinates import RigidTransform
from .geometry import CollisionBody, CollisionGeometry, Point3, Triangle


@dataclass(frozen=True, slots=True)
class StaticQuery:
    classification: str
    distance_mm: float | None
    uncertainty_mm: float
    reason: str = ""
    contact_point_machine_mm: Point3 | None = None

    def __post_init__(self) -> None:
        if self.classification not in {"separated", "collision", "clearance",
                                       "indeterminate"}:
            raise ValueError("invalid static collision classification")


class CollisionBackend(Protocol):
    backend_id: str

    def query(self, first: CollisionBody, second: CollisionBody,
              *, clearance_mm: float = 0) -> StaticQuery: ...

    def ccd_translation(self, first_start: CollisionBody, first_end: CollisionBody,
                        second_start: CollisionBody, second_end: CollisionBody
                        ) -> float | None: ...


class FCLStaticBackend:
    backend_id = "python-fcl-0.7"

    def __init__(self, *, geometry_cache_limit: int = 4096) -> None:
        if geometry_cache_limit < 2:
            raise ValueError("collision geometry cache needs at least two shapes")
        try:
            import fcl  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("python-fcl is required for collision checks") from exc
        self._fcl: Any = fcl
        self._geometry_cache: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
        self.geometry_cache_limit = geometry_cache_limit
        self._mesh_owners: dict[int, CollisionGeometry] = {}
        self._objects: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
        self._inverses: OrderedDict[RigidTransform, RigidTransform] = OrderedDict()

    def query(
        self, first: CollisionBody, second: CollisionBody, *, clearance_mm: float = 0.0
    ) -> StaticQuery:
        if not math.isfinite(clearance_mm) or clearance_mm < 0:
            raise ValueError("clearance must be finite and non-negative")
        uncertainty = first.geometry.approximation_mm + second.geometry.approximation_mm
        if not first.geometry.watertight or not second.geometry.watertight:
            return StaticQuery("indeterminate", None, uncertainty, "mesh_not_watertight")
        a = self._object(first)
        b = self._object(second)
        collision, point = self._contact_point(a, b)
        if collision:
            return StaticQuery("collision", 0.0, uncertainty,
                               contact_point_machine_mm=point)
        containment, contained_point = _contained(first, second, self._inverse)
        if containment is True:
            return StaticQuery("collision", 0.0, uncertainty,
                               "solid_containment", contained_point)
        if containment is None:
            return StaticQuery("indeterminate", None, uncertainty,
                               "mesh_containment_ambiguous")
        distance = float(
            self._fcl.distance(a, b, self._fcl.DistanceRequest(), self._fcl.DistanceResult())
        )
        return _classify_distance(distance, uncertainty, clearance_mm)

    def _contact_point(self, first: Any, second: Any) -> tuple[bool, Point3 | None]:
        contact_result = self._fcl.CollisionResult()
        collision = self._fcl.collide(
            first, second, self._fcl.CollisionRequest(num_max_contacts=1, enable_contact=True),
            contact_result,
        )
        if not collision or not contact_result.contacts:
            return bool(collision), None
        candidate = tuple(float(x) for x in contact_result.contacts[0].pos)
        if len(candidate) == 3 and all(math.isfinite(x) for x in candidate):
            return True, candidate
        return True, None


    def _object(self, body: CollisionBody) -> Any:
        matrix = body.T_machine_from_body.matrix
        shape = self._shape(body.geometry)
        key = (id(shape), matrix)
        if key in self._objects:
            self._objects.move_to_end(key)
            return self._objects[key]
        transform = self._fcl.Transform(
            np.asarray([row[:3] for row in matrix[:3]], dtype=np.float64),
            np.asarray([row[3] for row in matrix[:3]], dtype=np.float64),
        )
        obj = self._fcl.CollisionObject(shape, transform)
        self._objects[key] = obj
        if len(self._objects) > 1024:
            self._objects.popitem(last=False)
        return obj

    def _inverse(self, transform: RigidTransform) -> RigidTransform:
        if transform not in self._inverses:
            self._inverses[transform] = transform.inverse()
            if len(self._inverses) > 1024:
                self._inverses.popitem(last=False)
        self._inverses.move_to_end(transform)
        return self._inverses[transform]

    def ccd_translation(
        self, first_start: CollisionBody, first_end: CollisionBody,
        second_start: CollisionBody, second_end: CollisionBody,
    ) -> float | None:
        """Positive-contact witness for primitive, fixed-orientation linear motion.

        The caller must establish that all driving rotary joints are constant.
        No negative CCD result is used as proof of safety.
        """

        bodies = (first_start, first_end, second_start, second_end)
        if any(body.geometry.kind == "mesh" for body in bodies):
            return None
        if any(
            any(abs(a - b) > 1e-10 for row_a, row_b in zip(
                start.T_machine_from_body.matrix[:3], end.T_machine_from_body.matrix[:3]
            ) for a, b in zip(row_a[:3], row_b[:3]))
            for start, end in ((first_start, first_end), (second_start, second_end))
        ):
            return None
        try:
            goal_a = self._object(first_end).getTransform()
            goal_b = self._object(second_end).getTransform()
            request = self._fcl.ContinuousCollisionRequest(num_max_iterations=100)
            result = self._fcl.ContinuousCollisionResult()
            self._fcl.continuousCollide(
                self._object(first_start), goal_a,
                self._object(second_start), goal_b, request, result,
            )
            toc = float(result.time_of_contact)
            return toc if result.is_collide and math.isfinite(toc) and 0 <= toc <= 1 else None
        except (RuntimeError, ValueError, TypeError):
            return None

    def _shape(self, geometry: CollisionGeometry) -> Any:
        key: tuple[Any, ...]
        if geometry.kind == "mesh":
            key = ("mesh", id(geometry))
            self._mesh_owners[id(geometry)] = geometry
        else:
            key = (geometry.kind, *geometry.dimensions_mm)
        if key not in self._geometry_cache:
            if geometry.kind == "sphere":
                shape = self._fcl.Sphere(*geometry.dimensions_mm)
            elif geometry.kind == "box":
                shape = self._fcl.Box(*geometry.dimensions_mm)
            elif geometry.kind == "cylinder":
                shape = self._fcl.Cylinder(*geometry.dimensions_mm)
            else:
                shape = self._fcl.BVHModel()
                vertices = np.asarray(geometry.vertices_mm, dtype=np.float64)
                triangles = np.asarray(geometry.triangles, dtype=np.int32)
                shape.beginModel(len(vertices), len(triangles))
                shape.addSubModel(vertices, triangles)
                shape.endModel()
            self._geometry_cache[key] = shape
            if len(self._geometry_cache) > self.geometry_cache_limit:
                discarded, _ = self._geometry_cache.popitem(last=False)
                if discarded[0] == "mesh":
                    self._mesh_owners.pop(discarded[1], None)
                # Cached objects are keyed by Python shape identity. Purge them
                # before an evicted wrapper's identity could be reused.
                self._objects.clear()
        self._geometry_cache.move_to_end(key)
        return self._geometry_cache[key]


def _classify_distance(distance: float, uncertainty: float,
                       clearance_mm: float) -> StaticQuery:
    if not math.isfinite(distance) or distance < 0:
        return StaticQuery("indeterminate", None, uncertainty, "distance_unavailable")
    if distance <= uncertainty:
        return StaticQuery("indeterminate", distance, uncertainty, "within_error_budget")
    if distance + uncertainty < clearance_mm:
        return StaticQuery("clearance", distance, uncertainty, "below_required_clearance")
    if distance <= clearance_mm + uncertainty:
        return StaticQuery("indeterminate", distance, uncertainty, "within_error_budget")
    return StaticQuery("separated", distance, uncertainty)


def _contained(first: CollisionBody, second: CollisionBody,
               inverse: Callable[[RigidTransform], RigidTransform] | None = None,
               ) -> tuple[bool | None, Point3 | None]:
    uncertain = False
    for container, candidate in ((second, first), (first, second)):
        for point in _sample_points(candidate):
            result = _inside(container, point, inverse)
            if result is True:
                return True, point
            uncertain |= result is None
    return (None if uncertain else False), None


def _sample_points(body: CollisionBody) -> tuple[Point3, ...]:
    points: tuple[Point3, ...] = (
        (body.geometry.vertices_mm[0],)
        if body.geometry.kind == "mesh"
        else ((0.0, 0.0, 0.0),)
    )
    return tuple(body.T_machine_from_body.transform_point(point) for point in points)


def _inside(body: CollisionBody, point_machine: Point3,
            inverse: Callable[[RigidTransform], RigidTransform] | None = None) -> bool | None:
    transform = (body.T_machine_from_body.inverse() if inverse is None
                 else inverse(body.T_machine_from_body))
    point = transform.transform_point(point_machine)
    geometry = body.geometry
    if geometry.kind == "sphere":
        return math.sqrt(sum(v * v for v in point)) < geometry.dimensions_mm[0] - 1e-8
    if geometry.kind == "box":
        return all(abs(v) < edge / 2 - 1e-8 for v, edge in zip(point, geometry.dimensions_mm))
    if geometry.kind == "cylinder":
        radius, height = geometry.dimensions_mm
        return math.hypot(point[0], point[1]) < radius - 1e-8 and abs(point[2]) < height / 2 - 1e-8
    if geometry.cad_solid is not None:
        classifier = BRepClass3d_SolidClassifier(geometry.cad_solid, gp_Pnt(*point), 1e-7)
        return classifier.State() in {TopAbs_IN, TopAbs_ON}
    return _mesh_contains_point(geometry, point)


@lru_cache(maxsize=128)
def _mesh_ray_data(vertices_mm: tuple[Point3, ...], triangles: tuple[Triangle, ...]
                   ) -> tuple[np.ndarray, np.ndarray, np.ndarray, tuple[Any, ...]]:
    """Reuse immutable local mesh/ray data, retaining at most 128 meshes."""
    vertices = np.asarray(vertices_mm, dtype=np.float64)
    faces = np.asarray(triangles, dtype=np.int32)
    a, b, c = vertices[faces[:, 0]], vertices[faces[:, 1]], vertices[faces[:, 2]]
    edge1, edge2 = b - a, c - a
    rays = []
    for direction in ((1.0, 0.371, 0.127), (0.211, 1.0, 0.483),
                      (0.311, 0.139, 1.0)):
        ray = np.asarray(direction, dtype=np.float64)
        h = np.cross(ray, edge2)
        det = np.einsum("ij,ij->i", edge1, h)
        valid = np.abs(det) > 1e-10
        inv = np.divide(1.0, det, out=np.zeros_like(det), where=valid)
        rays.append((ray, h, valid, inv))
    for array in (a, edge1, edge2, *(array for ray in rays for array in ray)):
        array.flags.writeable = False
    return a, edge1, edge2, tuple(rays)


def _mesh_contains_point(geometry: CollisionGeometry, point: Point3) -> bool | None:
    """Vote over independent rays; edge-near or discordant votes are unknown."""
    a, edge1, edge2, rays = _mesh_ray_data(geometry.vertices_mm, geometry.triangles)
    s = np.asarray(point, dtype=np.float64) - a
    q = np.cross(s, edge1)
    votes: list[bool] = []
    for ray, h, valid, inv in rays:
        u = inv * np.einsum("ij,ij->i", s, h)
        v = inv * np.einsum("ij,j->i", q, ray)
        distance = inv * np.einsum("ij,ij->i", edge2, q)
        on_face = valid & (distance > 1e-8) & (u >= -1e-8) & (v >= -1e-8) & (
            u + v <= 1 + 1e-8
        )
        near_edge = on_face & ((u <= 1e-8) | (v <= 1e-8) | (u + v >= 1 - 1e-8))
        if np.any(near_edge):
            continue
        votes.append(bool(np.count_nonzero(on_face) % 2))
    return votes[0] if votes and all(vote == votes[0] for vote in votes) else None
