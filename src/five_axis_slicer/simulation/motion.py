"""Conservative joint-space interval checking over the registered machine FK.

Distances at a sample certify a whole interval only when the sum of rigorous
per-body point-displacement bounds is below the available clearance. Rotary
travel is kept unwrapped, including complete revolutions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Mapping

from ..manufacturing.machine import JointSpec, MachineProfile
from .contracts import SimulationScene
from .geometry import CollisionBody, CollisionGeometry
from .kinematics import evaluate_scene_pose
from .static_collision import FCLStaticBackend, StaticQuery


@dataclass(frozen=True, slots=True)
class MotionCell:
    first_instance_id: str
    second_instance_id: str
    u_start: float
    u_end: float
    classification: str
    distance_mm: float | None
    reason: str = ""
    contact_point_machine_mm: tuple[float, float, float] | None = None


@dataclass(frozen=True, slots=True)
class MotionCheck:
    cells: tuple[MotionCell, ...]
    queries: int
    cancelled: bool = False

    @property
    def outcome(self) -> str:
        if self.cancelled:
            return "incomplete"
        if any(cell.classification == "collision" for cell in self.cells):
            return "collision"
        if any(cell.classification == "clearance" for cell in self.cells):
            return "clearance"
        if any(cell.classification == "indeterminate" for cell in self.cells):
            return "indeterminate"
        return "passed" if self.cells else "incomplete"


class MotionValidator:
    def __init__(
        self,
        scene: SimulationScene,
        profile: MachineProfile,
        geometries: Mapping[str, CollisionGeometry],
        *,
        backend: FCLStaticBackend | None = None,
        minimum_u_span: float = 1 / 4096,
        max_queries: int = 20000,
    ) -> None:
        if scene.machine_profile_id != profile.profile_id:
            raise ValueError("scene and machine profile differ")
        if not 0 < minimum_u_span <= 1 or max_queries < 1:
            raise ValueError("invalid interval budget")
        self.scene = scene
        self.profile = profile
        self.geometries = geometries
        self.backend = backend or FCLStaticBackend()
        self.minimum_u_span = minimum_u_span
        self.max_queries = max_queries
        self._instance = {item.instance_id: item for item in scene.instances}

    def check_pair(
        self,
        first_id: str,
        second_id: str,
        start: Mapping[str, float],
        end: Mapping[str, float],
        *,
        clearance_mm: float = 0.0,
        cancel: Callable[[], bool] | None = None,
    ) -> MotionCheck:
        if first_id == second_id or first_id not in self._instance or second_id not in self._instance:
            raise ValueError("pair requires two scene instances")
        if first_id not in self.geometries or second_id not in self.geometries:
            return MotionCheck((MotionCell(first_id, second_id, 0, 1, "indeterminate", None,
                                           "collision_geometry_missing"),), 0)
        if not math.isfinite(clearance_mm) or clearance_mm < 0:
            raise ValueError("invalid required clearance")
        joints = self.profile.joint_map
        if any(key not in joints for key in set(start) | set(end)):
            raise ValueError("unknown joint in motion")
        a = {key: float(start.get(key, 0.0)) for key in joints}
        b = {key: float(end.get(key, 0.0)) for key in joints}
        if any(not math.isfinite(value) for value in (*a.values(), *b.values())):
            raise ValueError("nonfinite joint position")
        check = _PairCheck(self, first_id, second_id, a, b, clearance_mm, cancel)
        return check.run()

    def _displacement_bound(
        self, instance_id: str, start: Mapping[str, float], end: Mapping[str, float], width: float
    ) -> float:
        instance = self._instance[instance_id]
        radius = self.geometries[instance_id].radius_bound_mm
        radius += _translation_norm(instance.T_link_from_part.matrix)
        child = instance.link_id
        total = 0.0
        by_child = {joint.child_link_id: joint for joint in self.profile.joints}
        while child in by_child:
            joint: JointSpec = by_child[child]
            assert joint.T_parent_from_child_zero is not None
            radius += _translation_norm(joint.T_parent_from_child_zero.matrix)
            delta = abs(end[joint.joint_id] - start[joint.joint_id]) * width
            if joint.joint_type == "rotary":
                centre = math.sqrt(sum(v * v for v in joint.rotation_center_mm))
                total += delta * (radius + centre)
                radius += 2 * centre
            else:
                axis_norm = math.sqrt(sum(v * v for v in joint.axis_direction))
                total += delta * axis_norm
                radius += max(abs(start[joint.joint_id] + joint.zero_offset),
                              abs(end[joint.joint_id] + joint.zero_offset)) * axis_norm
            child = joint.parent_link_id
        return total + 1e-9


def _translation_norm(matrix: tuple[tuple[float, float, float, float], ...]) -> float:
    return math.sqrt(sum(row[3] * row[3] for row in matrix[:3]))


class _PairCheck:
    def __init__(self, validator: MotionValidator, first: str, second: str,
                 start: Mapping[str, float], end: Mapping[str, float], clearance: float,
                 cancel: Callable[[], bool] | None) -> None:
        self.validator = validator
        self.first = first
        self.second = second
        self.start = start
        self.end = end
        self.clearance = clearance
        self.cancel = cancel
        self.poses: dict[float, dict[str, CollisionBody]] = {}
        self.queries = 0
        self.leaves: list[MotionCell] = []
        self.cancelled = False

    def _cell(self, lo: float, hi: float, kind: str, distance: float | None,
              reason: str, point: tuple[float, float, float] | None = None) -> None:
        self.leaves.append(MotionCell(self.first, self.second, lo, hi, kind, distance,
                                      reason, point))

    def _bodies(self, u: float) -> dict[str, CollisionBody]:
        if u not in self.poses:
            v = self.validator
            q = {key: self.start[key] + u * (self.end[key] - self.start[key])
                 for key in v.profile.joint_map}
            pose = evaluate_scene_pose(v.scene, v.profile, q)
            self.poses[u] = {
                key: CollisionBody(
                    key, v._instance[key].link_id, v._instance[key].role,
                    v.geometries[key], pose.instance_transforms[key],
                    v._instance[key].placement_status,
                ) for key in (self.first, self.second)
            }
        return self.poses[u]

    def _query(self, u: float) -> StaticQuery:
        self.queries += 1
        pair = self._bodies(u)
        return self.validator.backend.query(pair[self.first], pair[self.second],
                                            clearance_mm=self.clearance)

    def _leaf(self, lo: float, hi: float, left: StaticQuery,
              middle: StaticQuery) -> None:
        if left.classification == "collision" or middle.classification == "collision":
            point = (left.contact_point_machine_mm if left.classification == "collision"
                     else middle.contact_point_machine_mm)
            self._cell(lo, hi, "collision", 0.0, "sampled_contact", point)
        elif left.classification == "clearance" or middle.classification == "clearance":
            distance = min(value for value in (left.distance_mm, middle.distance_mm)
                           if value is not None)
            self._cell(lo, hi, "clearance", distance, "below_required_clearance")
        else:
            self._cell(lo, hi, "indeterminate", middle.distance_mm, "minimum_interval")

    def _visit(self, lo: float, hi: float) -> None:
        if self.cancel is not None and self.cancel():
            self.cancelled = True
            self._cell(lo, hi, "indeterminate", None, "cancelled")
            return
        if self.queries >= self.validator.max_queries:
            self._cell(lo, hi, "indeterminate", None, "query_budget")
            return
        try:
            left = self._query(lo)
            bound = sum(self.validator._displacement_bound(key, self.start, self.end,
                                                            hi - lo)
                        for key in (self.first, self.second))
            if (left.classification == "separated" and left.distance_mm is not None
                    and left.distance_mm > self.clearance + left.uncertainty_mm + bound):
                self._cell(lo, hi, "separated", left.distance_mm, "interval_bound")
                return
            middle = self._query((lo + hi) / 2)
        except (ValueError, RuntimeError, OverflowError) as exc:
            self._cell(lo, hi, "indeterminate", None,
                       f"query_failed:{type(exc).__name__}")
            return
        if hi - lo <= self.validator.minimum_u_span:
            self._leaf(lo, hi, left, middle)
            return
        midpoint = (lo + hi) / 2
        self._visit(lo, midpoint)
        self._visit(midpoint, hi)

    def _ccd_witness(self) -> None:
        if any(joint.joint_type == "rotary" and
               self.start[joint.joint_id] != self.end[joint.joint_id]
               for joint in self.validator.profile.joints):
            return
        try:
            first_start, second_start = (self._bodies(0.0)[key]
                                         for key in (self.first, self.second))
            first_end, second_end = (self._bodies(1.0)[key]
                                     for key in (self.first, self.second))
            toc = self.validator.backend.ccd_translation(first_start, first_end,
                                                          second_start, second_end)
            if toc is not None:
                witness = self._query(toc)
                if witness.classification == "collision":
                    self._cell(toc, toc, "collision", 0.0, "fcl_ccd",
                               witness.contact_point_machine_mm)
        except (ValueError, RuntimeError):
            pass

    def run(self) -> MotionCheck:
        self._ccd_witness()
        self._visit(0.0, 1.0)
        return MotionCheck(tuple(self.leaves), self.queries, self.cancelled)
