"""FK deposition curves with whole-interval center and normal error bounds."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

import numpy as np

from ..manufacturing.machine import JointSpec, MachineProfile
from .geometry import Point3
from .curve_differential import projection_speed_bounds, require_rigid_chain


class CurveResolutionError(ValueError):
    """The interval budget cannot certify the requested geometry resolution."""


@dataclass(frozen=True, slots=True)
class CurveKnot:
    u: float
    center_mm: Point3
    normal: Point3


@dataclass(frozen=True, slots=True)
class CurveInterval:
    lo: float
    hi: float
    center_error_mm: float
    normal_error: float
    projection_speed_bounds_mm: tuple[float, float] | None = None
    lateral_error_bound: float | None = None


@dataclass(frozen=True, slots=True)
class DepositionCurve:
    knots: tuple[CurveKnot, ...]
    intervals: tuple[CurveInterval, ...]


class DepositionCurveSampler:
    """Linear, unwrapped joint commands; half-height center below physical TCP.

    Bounds certify the entire interval, not just sampled midpoint agreement.
    Normal bounds refer to unnormalized linear interpolation of endpoint vectors.
    Finite-width cross-section and collision bounds are separate obligations.
    """

    def __init__(self, machine: MachineProfile, tool_length_mm: float) -> None:
        machine.validate()
        require_rigid_chain(machine.joints)
        if machine.tool_link_id is None or machine.workpiece_link_id is None:
            raise ValueError("deposition curve requires tool and workpiece links")
        if not math.isfinite(tool_length_mm) or tool_length_mm < 0:
            raise ValueError("invalid deposition tool length")
        self.machine, self.length = machine, tool_length_mm
        tool = self._chain(machine.tool_link_id)
        workpiece = self._chain(machine.workpiece_link_id)
        common = 0
        for a, b in zip(tool, workpiece):
            if a.joint_id != b.joint_id:
                break
            common += 1
        self.tool, self.workpiece = tool[common:], workpiece[common:]

    def _chain(self, link: str) -> tuple[JointSpec, ...]:
        by_child = {joint.child_link_id: joint for joint in self.machine.joints}
        result = []
        while link != self.machine.root_link_id:
            joint = by_child[link]
            result.append(joint)
            link = joint.parent_link_id
        return tuple(reversed(result))

    def sample(self, start: Mapping[str, float], end: Mapping[str, float],
               heights_mm: tuple[float, float], *, center_tolerance_mm: float = 0.001,
               normal_tolerance: float = 1e-4, max_intervals: int = 4096) -> DepositionCurve:
        a, delta = self._inputs(start, end, heights_mm, center_tolerance_mm,
                                normal_tolerance, max_intervals)
        omega = sum(abs(delta[j.joint_id]) for j in (*self.tool, *self.workpiece)
                    if j.joint_type == "rotary")
        knots = {u: self._knot(u, a, delta, heights_mm) for u in (0.0, 1.0)}
        pending = [(0.0, 1.0)]
        intervals: list[CurveInterval] = []
        while pending:
            lo, hi = pending.pop()
            width = hi - lo
            center_error = self._second_bound(a, delta, heights_mm, lo, hi) * width**2 / 8
            normal_error = omega**2 * width**2 / 8
            if center_error <= center_tolerance_mm and normal_error <= normal_tolerance:
                intervals.append(CurveInterval(lo, hi, center_error, normal_error))
                continue
            if len(intervals) + len(pending) + 2 > max_intervals:
                raise CurveResolutionError("deposition curve interval budget exhausted")
            mid = (lo + hi) / 2
            if mid in (lo, hi):
                raise CurveResolutionError("deposition curve floating-point resolution exhausted")
            knots[mid] = self._knot(mid, a, delta, heights_mm)
            pending.extend(((mid, hi), (lo, mid)))
        intervals.sort(key=lambda item: item.lo)
        return DepositionCurve(tuple(knots[u] for u in sorted(knots)), tuple(intervals))

    def _inputs(self, start: Mapping[str, float], end: Mapping[str, float],
                heights_mm: tuple[float, float], center_tolerance_mm: float,
                normal_tolerance: float, max_intervals: int
                ) -> tuple[dict[str, float], dict[str, float]]:
        values = (*start.values(), *end.values(), *heights_mm,
                  center_tolerance_mm, normal_tolerance)
        if any(not math.isfinite(v) for v in values) or min(
                *heights_mm, center_tolerance_mm, normal_tolerance) <= 0:
            raise ValueError("deposition curve dimensions and tolerances must be finite and positive")
        if isinstance(max_intervals, bool) or not isinstance(max_intervals, int) or max_intervals < 1:
            raise ValueError("invalid deposition curve interval budget")
        known = {joint.joint_id for joint in self.machine.joints}
        if (set(start) | set(end)) - known:
            raise ValueError("unknown joint in deposition curve")
        a = {axis: float(start.get(axis, 0)) for axis in known}
        b = {axis: float(end.get(axis, 0)) for axis in known}
        delta = {axis: b[axis] - a[axis] for axis in known}
        return a, delta

    def certify_interval(self, start: Mapping[str, float], end: Mapping[str, float],
                         heights_mm: tuple[float, float], lo: float, hi: float) -> DepositionCurve:
        """One original-command interval; derivatives retain the original u scale."""
        if not 0 <= lo < hi <= 1:
            raise ValueError("invalid deposition curve parameter interval")
        a, delta = self._inputs(start, end, heights_mm, 1, 1, 1)
        width = hi-lo
        omega = sum(abs(delta[j.joint_id]) for j in (*self.tool, *self.workpiece)
                    if j.joint_type == "rotary")
        error = self._second_bound(a, delta, heights_mm, lo, hi)*width**2/8
        differential = projection_speed_bounds(self.tool, self.workpiece, a, delta, heights_mm,
                                               self.length, lo, hi)
        return DepositionCurve(tuple(self._knot(u, a, delta, heights_mm) for u in (lo, hi)),
            (CurveInterval(lo, hi, error, omega**2*width**2/8,
                None if differential is None else differential.projection_speed_bounds_mm,
                None if differential is None else differential.lateral_error),))

    def _knot(self, u: float, start: Mapping[str, float], delta: Mapping[str, float],
              heights: tuple[float, float]) -> CurveKnot:
        fk = self.machine.forward_kinematics({axis: value + u * delta[axis]
                                              for axis, value in start.items()})
        assert self.machine.tool_link_id is not None and self.machine.workpiece_link_id is not None
        transform = fk[self.machine.workpiece_link_id].inverse() @ fk[self.machine.tool_link_id]
        height = (1-u)*heights[0] + u*heights[1]
        return CurveKnot(u, transform.transform_point((0, 0, -self.length-height/2)),
                         transform.transform_vector((0, 0, 1)))

    def _second_bound(self, start: Mapping[str, float], delta: Mapping[str, float],
                      heights: tuple[float, float], lo: float, hi: float) -> float:
        if all(j.joint_type != "rotary" or delta[j.joint_id] == 0
               for j in (*self.tool, *self.workpiece)):
            return 0.0
        mid, width = (lo+hi)/2, hi-lo
        h = (1-mid)*heights[0] + mid*heights[1]
        point = np.array((0.0, 0.0, -self.length-h/2))
        velocity, acceleration = abs(heights[1]-heights[0])/2, 0.0
        radius = velocity*width/2
        for joint, inverse in ((*((j, False) for j in reversed(self.tool)),
                                *((j, True) for j in self.workpiece))):
            assert joint.T_parent_from_child_zero is not None
            fixed = joint.T_parent_from_child_zero
            if not inverse:
                point = np.asarray(fixed.transform_point(point))
            q = start[joint.joint_id]+mid*delta[joint.joint_id]
            motion = joint.motion_transform(q)
            speed = abs(delta[joint.joint_id])
            if joint.joint_type == "rotary":
                lever = float(np.linalg.norm(point-np.asarray(joint.rotation_center_mm)))
                acceleration += 2*speed*velocity + speed**2*(lever+radius)
                velocity += speed*(lever+radius)
                radius += min(2.0, speed*width/2)*lever
            else:
                velocity += speed
                radius += speed*width/2
            point = np.asarray((motion.inverse() if inverse else motion).transform_point(point))
            if inverse:
                point = np.asarray(fixed.inverse().transform_point(point))
        # Round upward to retain the bound through ordinary floating operations.
        result = acceleration*(1+1e-12)
        if not math.isfinite(result):
            raise CurveResolutionError("deposition curve derivative bound overflow")
        return result
