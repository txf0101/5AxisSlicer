"""Conservative joint-space interval checking over the registered machine FK.

Distances at a sample certify a whole interval only when the sum of rigorous
per-body point-displacement bounds is below the available clearance. Rotary
travel is kept unwrapped, including complete revolutions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Mapping

from ..manufacturing.machine import MachineProfile
from .contracts import SimulationScene
from .geometry import CollisionBody, CollisionGeometry
from .motion_pose import MotionPoseCache
from .motion_bounds import displacement_bound
from .static_collision import CollisionBackend, FCLStaticBackend, StaticQuery

IntervalUncertainty = Callable[[Mapping[str, float], Mapping[str, float], float,
                                CollisionBody, CollisionBody], bool]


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
    witness_only: bool = False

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
        backend: CollisionBackend | None = None,
        minimum_u_span: float = 1 / 4096,
        max_queries: int = 20000,
        pose_cache: MotionPoseCache | None = None,
        stop_at_first_collision: bool = False,
        interval_uncertainty: IntervalUncertainty | None = None,
    ) -> None:
        if scene.machine_profile_id != profile.profile_id:
            raise ValueError("scene and machine profile differ")
        if not 0 < minimum_u_span <= 1 or max_queries < 1:
            raise ValueError("invalid interval budget")
        self.scene = scene
        self.profile = profile
        self.geometries = geometries
        self.backend = backend or FCLStaticBackend()
        self.stop_at_first_collision = stop_at_first_collision
        self.interval_uncertainty = interval_uncertainty
        self.minimum_u_span = minimum_u_span
        self.max_queries = max_queries
        self._instance = {item.instance_id: item for item in scene.instances}
        if pose_cache is not None and pose_cache.profile is not profile:
            raise ValueError("pose cache belongs to a different machine profile")
        self.pose_cache = pose_cache or MotionPoseCache(profile)
        links = {profile.root_link_id, *(joint.child_link_id for joint in profile.joints)}
        self._invalid_pose = (any(item.link_id not in links for item in scene.instances)
                              or (profile.tool_link_id is not None
                                  and scene.T_tool_from_tcp is not None
                                  and scene.T_tool_from_tcp.target_frame != profile.tool_link_id))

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
        return displacement_bound(self.profile, self._instance[instance_id],
                                  self.geometries[instance_id], start, end, width)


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
        self.static_queries: dict[float, StaticQuery] = {}
        self.queries = 0
        self.leaves: list[MotionCell] = []
        self.cancelled = False
        self.bounds: dict[float, float] = {}

    def _cell(self, lo: float, hi: float, kind: str, distance: float | None,
              reason: str, point: tuple[float, float, float] | None = None) -> None:
        self.leaves.append(MotionCell(self.first, self.second, lo, hi, kind, distance,
                                      reason, point))

    def _bodies(self, u: float) -> dict[str, CollisionBody]:
        if u not in self.poses:
            v = self.validator
            if v._invalid_pose:
                raise ValueError("scene pose has an unknown link or invalid TCP target")
            q = {key: self.start[key] + u * (self.end[key] - self.start[key])
                 for key in v.profile.joint_map}
            fk = v.pose_cache.fk(q)
            self.poses[u] = {
                key: CollisionBody(
                    key, v._instance[key].link_id, v._instance[key].role,
                    v.geometries[key], v.pose_cache.transform(v.scene, v._instance[key], fk),
                    v._instance[key].placement_status,
                ) for key in (self.first, self.second)
            }
        return self.poses[u]

    def _bound(self, width: float) -> float:
        if width not in self.bounds:
            self.bounds[width] = sum(self.validator._displacement_bound(
                key, self.start, self.end, width) for key in (self.first, self.second))
        return self.bounds[width]

    def _query(self, u: float) -> StaticQuery:
        if u not in self.static_queries:
            pair = self._bodies(u)
            self.static_queries[u] = self.validator.backend.query(
                pair[self.first], pair[self.second], clearance_mm=self.clearance
            )
            self.queries += 1
        return self.static_queries[u]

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

    def _certify(self, lo: float, hi: float, query: StaticQuery,
                 bound: float, sample_u: float) -> bool:
        if (query.classification == "separated" and query.distance_mm is not None
                and query.distance_mm > self.clearance + query.uncertainty_mm + bound):
            self._cell(lo, hi, "separated", query.distance_mm, "interval_bound")
            return True
        if (query.classification == "indeterminate" and query.distance_mm is not None
                and query.distance_mm > bound
                and query.distance_mm + bound <= query.uncertainty_mm):
            # The proxy bodies cannot touch anywhere in this interval, yet
            # the entire distance range stays inside the geometry error
            # budget. Refining time cannot qualify that uncertainty.
            self._cell(lo, hi, "indeterminate", query.distance_mm,
                       "interval_within_uncertainty")
            return True
        return self._certify_uncertainty(lo, hi, sample_u, query)

    def _certify_uncertainty(self, lo: float, hi: float, sample_u: float,
                             query: StaticQuery) -> bool:
        certificate = self.validator.interval_uncertainty
        if query.classification != "indeterminate" or certificate is None or self.clearance != 0:
            return False
        pair = self._bodies(sample_u)
        certify_at = getattr(certificate, "certify_at", None)
        ok = (certify_at(self.start, self.end, lo, hi, sample_u, pair[self.first], pair[self.second])
              if certify_at is not None
              else certificate(self.start, self.end, hi - lo, pair[self.first], pair[self.second]))
        if not ok:
            return False
        self._cell(lo, hi, "indeterminate", query.distance_mm, "geometry_uncertainty_interval")
        return True

    def _visit(self, lo: float, hi: float) -> None:
        if self.validator.stop_at_first_collision and any(
                cell.classification == "collision" for cell in self.leaves):
            return
        if self.cancel is not None and self.cancel():
            self.cancelled = True
            self._cell(lo, hi, "indeterminate", None, "cancelled")
            return
        if self.queries >= self.validator.max_queries:
            self._cell(lo, hi, "indeterminate", None, "query_budget")
            return
        try:
            left = self._query(lo)
            bound = self._bound(hi - lo)
            if self._certify(lo, hi, left, bound, lo):
                return
            middle = self._query((lo + hi) / 2)
            if self.validator.stop_at_first_collision:
                for u, query in ((lo, left), ((lo + hi) / 2, middle)):
                    if query.classification == "collision":
                        self._cell(u, u, "collision", 0.0, "positive_collision_witness",
                                   query.contact_point_machine_mm)
                        return
            half_bound = self._bound((hi - lo) / 2)
            if self._certify(lo, hi, middle, half_bound, (lo + hi) / 2):
                return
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
        self._visit(0.0, 1.0)
        # A distance greater than the entire interval's conservative motion
        # bound already certifies separation; CCD cannot add a contact there.
        witnessed = self.validator.stop_at_first_collision and any(
            cell.classification == "collision" for cell in self.leaves)
        if not witnessed and not (len(self.leaves) == 1
                and self.leaves[0].classification == "separated"
                and self.leaves[0].reason == "interval_bound"):
            self._ccd_witness()
        return MotionCheck(tuple(self.leaves), self.queries, self.cancelled, witnessed)
