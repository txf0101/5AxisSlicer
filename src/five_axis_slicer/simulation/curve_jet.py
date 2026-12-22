"""Compiled scalar kinematic jets for fast, exact deposition-curve bounds."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

from ..manufacturing.machine import JointSpec

Point3 = tuple[float, float, float]
Mat3 = tuple[Point3, Point3, Point3]
Jet3 = tuple[Point3, Point3, Point3]
FullJet = tuple[Jet3, Jet3]
_LIMIT_EPS = 1.0e-9


@dataclass(frozen=True, slots=True)
class CompiledLink:
    joint_id: str
    inverse: bool
    rotary: bool
    axis: Point3
    center: Point3
    zero_offset: float
    low: float | None
    high: float | None
    fixed_rot: Mat3
    fixed_trans: Point3


def compile_chain(tool: tuple[JointSpec, ...],
                  workpiece: tuple[JointSpec, ...]) -> tuple[CompiledLink, ...]:
    links: list[CompiledLink] = []
    for joint, inverse in (*((j, False) for j in reversed(tool)), *((j, True) for j in workpiece)):
        assert joint.T_parent_from_child_zero is not None
        fixed = joint.T_parent_from_child_zero.inverse() if inverse else joint.T_parent_from_child_zero
        rot = tuple((float(fixed.rotation[r][0]), float(fixed.rotation[r][1]),
                     float(fixed.rotation[r][2])) for r in range(3))
        tr = (float(fixed.translation[0]), float(fixed.translation[1]), float(fixed.translation[2]))
        ax = (float(joint.axis_direction[0]), float(joint.axis_direction[1]),
              float(joint.axis_direction[2]))
        ct = (float(joint.rotation_center_mm[0]), float(joint.rotation_center_mm[1]),
              float(joint.rotation_center_mm[2]))
        links.append(CompiledLink(
            joint.joint_id, inverse, joint.joint_type == "rotary", ax, ct,
            float(joint.zero_offset), joint.soft_limit_min, joint.soft_limit_max,
            rot, tr,  # type: ignore[arg-type]
        ))
    return tuple(links)


def _rot_vec(m: Mat3, v: Point3) -> Point3:
    return (
        m[0][0] * v[0] + m[0][1] * v[1] + m[0][2] * v[2],
        m[1][0] * v[0] + m[1][1] * v[1] + m[1][2] * v[2],
        m[2][0] * v[0] + m[2][1] * v[1] + m[2][2] * v[2],
    )


def _cross(a: Point3, b: Point3) -> Point3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _add(a: Point3, b: Point3) -> Point3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _norm(v: Point3) -> float:
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


def _rodrigues(axis: Point3, angle: float) -> Mat3:
    x, y, z = axis
    c, s = math.cos(angle), math.sin(angle)
    k = 1.0 - c
    return (
        (c + x * x * k, x * y * k - z * s, x * z * k + y * s),
        (y * x * k + z * s, c + y * y * k, y * z * k - x * s),
        (z * x * k - y * s, z * y * k + x * s, c + z * z * k),
    )


def _effective(link: CompiledLink, commanded: float) -> float:
    value = float(commanded) + link.zero_offset
    if not math.isfinite(value):
        raise ValueError(f"joint position must be finite: {link.joint_id}")
    if link.low is not None and value < link.low - _LIMIT_EPS:
        raise ValueError(f"joint position below soft limit: {link.joint_id}")
    if link.high is not None and value > link.high + _LIMIT_EPS:
        raise ValueError(f"joint position above soft limit: {link.joint_id}")
    return value


def _apply_fixed(jet: Jet3, rot: Mat3, trans: Point3, is_point: bool) -> Jet3:
    p0 = _rot_vec(rot, jet[0])
    if is_point:
        p0 = _add(p0, trans)
    return (p0, _rot_vec(rot, jet[1]), _rot_vec(rot, jet[2]))


def _apply_motion(jet: Jet3, link: CompiledLink, q: float, dq: float, is_point: bool) -> Jet3:
    val = _effective(link, q)
    if link.inverse:
        val, dq = -val, -dq
    ax = link.axis
    if not link.rotary:
        if not is_point:
            return jet
        return (
            (jet[0][0] + ax[0] * val, jet[0][1] * 1.0 + ax[1] * val, jet[0][2] + ax[2] * val),
            (jet[1][0] + ax[0] * dq, jet[1][1] + ax[1] * dq, jet[1][2] + ax[2] * dq),
            jet[2],
        )
    rot = _rodrigues(ax, val)
    cx, cy, cz = link.center if is_point else (0.0, 0.0, 0.0)
    rel = (jet[0][0] - cx, jet[0][1] - cy, jet[0][2] - cz)
    r_rel = _rot_vec(rot, rel)
    p0 = (r_rel[0] + cx, r_rel[1] + cy, r_rel[2] + cz)
    if dq == 0.0:
        return (p0, _rot_vec(rot, jet[1]), _rot_vec(rot, jet[2]))
    w = (ax[0] * dq, ax[1] * dq, ax[2] * dq)
    wx0 = _cross(w, rel)
    wx1 = _cross(w, jet[1])
    wxw = _cross(w, wx0)
    p1 = _rot_vec(rot, _add(jet[1], wx0))
    p2 = _rot_vec(rot, (jet[2][0] + 2 * wx1[0] + wxw[0],
                        jet[2][1] + 2 * wx1[1] + wxw[1],
                        jet[2][2] + 2 * wx1[2] + wxw[2]))
    return (p0, p1, p2)


def evaluate_jet(links: tuple[CompiledLink, ...], start: Mapping[str, float],
                 delta: Mapping[str, float], heights: tuple[float, float],
                 length: float, u: float) -> FullJet:
    h = (1.0 - u) * heights[0] + u * heights[1]
    dh = -(heights[1] - heights[0]) / 2.0
    point: Jet3 = ((0.0, 0.0, -length - h / 2.0), (0.0, 0.0, dh), (0.0, 0.0, 0.0))
    normal: Jet3 = ((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    for link in links:
        if not link.inverse:
            point = _apply_fixed(point, link.fixed_rot, link.fixed_trans, True)
            normal = _apply_fixed(normal, link.fixed_rot, link.fixed_trans, False)
        dq = delta[link.joint_id]
        q = start[link.joint_id] + u * dq
        point = _apply_motion(point, link, q, dq, True)
        normal = _apply_motion(normal, link, q, dq, False)
        if link.inverse:
            point = _apply_fixed(point, link.fixed_rot, link.fixed_trans, True)
            normal = _apply_fixed(normal, link.fixed_rot, link.fixed_trans, False)
    return point, normal


def midpoint_bounds(links: tuple[CompiledLink, ...], start: Mapping[str, float],
                    delta: Mapping[str, float], heights: tuple[float, float],
                    length: float, lo: float, hi: float
                    ) -> tuple[float, FullJet, float, float, float, float]:
    """Return (second_bound, mid_jet, v, a, jerk, omega) in one pass over links."""
    mid, d = (lo + hi) / 2.0, hi - lo
    h = (1.0 - mid) * heights[0] + mid * heights[1]
    dh = -(heights[1] - heights[0]) / 2.0
    point: Jet3 = ((0.0, 0.0, -length - h / 2.0), (0.0, 0.0, dh), (0.0, 0.0, 0.0))
    normal: Jet3 = ((0.0, 0.0, 1.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    v = abs(dh)
    a = jerk = omega = 0.0
    radius = v * d / 2.0
    has_rotary = False
    for link in links:
        if not link.inverse:
            point = _apply_fixed(point, link.fixed_rot, link.fixed_trans, True)
            normal = _apply_fixed(normal, link.fixed_rot, link.fixed_trans, False)
        dq = delta[link.joint_id]
        q = start[link.joint_id] + mid * dq
        speed = abs(dq)
        if link.rotary:
            if dq != 0.0:
                has_rotary = True
            lever = _norm((point[0][0] - link.center[0], point[0][1] - link.center[1],
                           point[0][2] - link.center[2]))
            jerk += 3.0 * speed * a + 3.0 * speed * speed * v + speed**3 * (lever + radius)
            a += 2.0 * speed * v + speed * speed * (lever + radius)
            v += speed * (lever + radius)
            radius += min(2.0, speed * d / 2.0) * lever
            omega += speed
        else:
            v += speed
            radius += speed * d / 2.0
        point = _apply_motion(point, link, q, dq, True)
        normal = _apply_motion(normal, link, q, dq, False)
        if link.inverse:
            point = _apply_fixed(point, link.fixed_rot, link.fixed_trans, True)
            normal = _apply_fixed(normal, link.fixed_rot, link.fixed_trans, False)
    second = (a * (1.0 + 1e-12)) if has_rotary else 0.0
    return second, (point, normal), v, a, jerk, omega
