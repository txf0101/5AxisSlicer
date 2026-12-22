"""Analytic joint-chain derivatives and a local projection-speed enclosure."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

import numpy as np

from ..manufacturing.machine import JointSpec
from .curve_jet import FullJet, Point3, _add, _cross, _norm, compile_chain, evaluate_jet, midpoint_bounds


@dataclass(frozen=True, slots=True)
class DifferentialEnvelope:
    projection_speed_bounds_mm: tuple[float, float]
    lateral_error: float | None


def envelope_from_jets(
    mid_jet: FullJet,
    v: float,
    a: float,
    jerk: float,
    omega: float,
    d: float,
    has_rotary: bool,
    endpoints: tuple[FullJet, FullJet] | None = None,
) -> DifferentialEnvelope | None:
    point, normal = mid_jet
    if not has_rotary:
        speed = _norm(_cross(normal[0], point[1]))
        padding = 1e-10 + 1e-12 * speed
        if not math.isfinite(speed) or speed <= padding:
            return None
        return DifferentialEnvelope((speed - padding, speed + padding), 1e-10)
    z = _cross(normal[0], point[1])
    m = _norm(z)
    z1 = omega * v + a
    low = m - z1 * d / 2.0
    if low <= 0.0 or m == 0.0:
        return None
    deriv = _add(_cross(normal[1], point[1]), _cross(normal[0], point[2]))
    z2 = omega * omega * v + 2.0 * omega * a + jerk
    z_dot_d = z[0] * deriv[0] + z[1] * deriv[1] + z[2] * deriv[2]
    variation = abs(z_dot_d) / m * d / 2.0 + (z2 + z1 * z1 / low) * d * d / 8.0
    padding = 1e-10 + 1e-12 * (m + variation)
    if not math.isfinite(variation) or endpoints is None:
        return None
    lateral = _lateral_error(endpoints, low, z1, z2, d)
    return DifferentialEnvelope((max(0.0, m - variation - padding), m + variation + padding), lateral)


def projection_speed_bounds(tool: tuple[JointSpec, ...], workpiece: tuple[JointSpec, ...],
                            start: Mapping[str, float], delta: Mapping[str, float],
                            heights: tuple[float, float], length: float,
                            lo: float, hi: float) -> DifferentialEnvelope | None:
    links = compile_chain(tool, workpiece)
    has_rotary = any(link.rotary and delta[link.joint_id] != 0.0 for link in links)
    _, mid_jet, v, a, jerk, omega = midpoint_bounds(links, start, delta, heights, length, lo, hi)
    endpoints = (
        (evaluate_jet(links, start, delta, heights, length, lo),
         evaluate_jet(links, start, delta, heights, length, hi))
        if has_rotary else None
    )
    return envelope_from_jets(mid_jet, v, a, jerk, omega, hi - lo, has_rotary, endpoints)


def _lateral_error(endpoints: tuple[FullJet, FullJet],
                   low: float, z1: float, z2: float, d: float) -> float | None:
    p_lo, p_hi = endpoints[0][0][0], endpoints[1][0][0]
    chord: Point3 = (p_hi[0] - p_lo[0], p_hi[1] - p_lo[1], p_hi[2] - p_lo[2])
    mismatch = 0.0
    for point, normal in endpoints:
        actual = _cross(normal[0], point[1])
        act_norm = _norm(actual)
        proxy = _cross(normal[0], chord)
        size = _norm(proxy)
        if size == 0.0 or act_norm == 0.0:
            return None
        diff: Point3 = (
            actual[0] / act_norm - proxy[0] / size,
            actual[1] / act_norm - proxy[1] / size,
            actual[2] / act_norm - proxy[2] / size,
        )
        mismatch = max(mismatch, _norm(diff))
    return min(2.0, mismatch + (z2 / low + 3.0 * z1 * z1 / (low * low)) * d * d / 8.0 + 1e-10)


def require_rigid_chain(joints: tuple[JointSpec, ...]) -> None:
    """Machine import tolerances are wider than the derivative proof permits."""
    for joint in joints:
        if abs(float(np.linalg.norm(joint.axis_direction)) - 1) > 1e-12:
            raise ValueError("deposition derivative bounds require unit joint axes")
        assert joint.T_parent_from_child_zero is not None
        rotation = np.asarray(joint.T_parent_from_child_zero.rotation)
        if float(np.linalg.norm(rotation.T @ rotation - np.eye(3), ord=2)) > 1e-12:
            raise ValueError("deposition derivative bounds require rigid zero frames")
