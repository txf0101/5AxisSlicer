"""FK deposition curves with whole-interval center and normal error bounds."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

from ..manufacturing.machine import JointSpec, MachineProfile
from .curve_differential import envelope_from_jets, require_rigid_chain
from .curve_jet import FullJet, compile_chain, evaluate_jet, midpoint_bounds
from .geometry import Point3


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
    """Linear, unwrapped joint commands; half-height center below physical TCP."""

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
        self._links = compile_chain(self.tool, self.workpiece)
        self._known = frozenset(joint.joint_id for joint in machine.joints)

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
        omega = sum(abs(delta[link.joint_id]) for link in self._links if link.rotary)
        knots = {u: self._knot(u, a, delta, heights_mm) for u in (0.0, 1.0)}
        pending = [(0.0, 1.0)]
        intervals: list[CurveInterval] = []
        while pending:
            lo, hi = pending.pop()
            width = hi - lo
            second, mid_jet, *_ = midpoint_bounds(self._links, a, delta, heights_mm, self.length, lo, hi)
            if not math.isfinite(second):
                raise CurveResolutionError("deposition curve derivative bound overflow")
            center_error = second * width**2 / 8
            normal_error = omega**2 * width**2 / 8
            if center_error <= center_tolerance_mm and normal_error <= normal_tolerance:
                intervals.append(CurveInterval(lo, hi, center_error, normal_error))
                continue
            if len(intervals) + len(pending) + 2 > max_intervals:
                raise CurveResolutionError("deposition curve interval budget exhausted")
            mid = (lo + hi) / 2
            if mid in (lo, hi):
                raise CurveResolutionError("deposition curve floating-point resolution exhausted")
            knots[mid] = CurveKnot(mid, mid_jet[0][0], mid_jet[1][0])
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
        if (set(start) | set(end)) - self._known:
            raise ValueError("unknown joint in deposition curve")
        a = {axis: float(start.get(axis, 0.0)) for axis in self._known}
        b = {axis: float(end.get(axis, 0.0)) for axis in self._known}
        return a, {axis: b[axis] - a[axis] for axis in self._known}

    def certify_interval(self, start: Mapping[str, float], end: Mapping[str, float],
                         heights_mm: tuple[float, float], lo: float, hi: float) -> DepositionCurve:
        """One original-command interval; derivatives retain the original u scale."""
        if not 0 <= lo < hi <= 1:
            raise ValueError("invalid deposition curve parameter interval")
        a, delta = self._inputs(start, end, heights_mm, 1, 1, 1)
        return self.certify_interval_cached(a, delta, heights_mm, lo, hi, {})

    def certify_interval_cached(
        self, a: Mapping[str, float], delta: Mapping[str, float],
        heights_mm: tuple[float, float], lo: float, hi: float,
        jets: dict[float, FullJet],
    ) -> DepositionCurve:
        width = hi - lo
        mid = (lo + hi) / 2.0
        has_rotary = any(link.rotary and delta[link.joint_id] != 0.0 for link in self._links)
        second, mid_jet, v, acc, jerk, omega = midpoint_bounds(
            self._links, a, delta, heights_mm, self.length, lo, hi,
        )
        if not math.isfinite(second):
            raise CurveResolutionError("deposition curve derivative bound overflow")
        if mid not in jets:
            jets[mid] = mid_jet
        for u in (lo, hi):
            if u not in jets:
                jets[u] = evaluate_jet(self._links, a, delta, heights_mm, self.length, u)
        jet_lo, jet_hi = jets[lo], jets[hi]
        differential = envelope_from_jets(
            mid_jet, v, acc, jerk, omega, width, has_rotary,
            (jet_lo, jet_hi) if has_rotary else None,
        )
        knots = (CurveKnot(lo, jet_lo[0][0], jet_lo[1][0]),
                 CurveKnot(hi, jet_hi[0][0], jet_hi[1][0]))
        interval = CurveInterval(
            lo, hi, second * width * width / 8.0, omega * omega * width * width / 8.0,
            None if differential is None else differential.projection_speed_bounds_mm,
            None if differential is None else differential.lateral_error,
        )
        return DepositionCurve(knots, (interval,))

    def _knot(self, u: float, start: Mapping[str, float], delta: Mapping[str, float],
              heights: tuple[float, float]) -> CurveKnot:
        point, normal = evaluate_jet(self._links, start, delta, heights, self.length, u)
        return CurveKnot(u, point[0], normal[0])
