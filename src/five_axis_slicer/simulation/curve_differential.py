"""Analytic joint-chain derivatives and a local projection-speed enclosure."""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping

import numpy as np

from ..manufacturing.machine import JointSpec


@dataclass(frozen=True, slots=True)
class DifferentialEnvelope:
    projection_speed_bounds_mm: tuple[float, float]
    lateral_error: float | None


def projection_speed_bounds(tool: tuple[JointSpec, ...], workpiece: tuple[JointSpec, ...],
                            start: Mapping[str, float], delta: Mapping[str, float],
                            heights: tuple[float, float], length: float,
                            lo: float, hi: float) -> DifferentialEnvelope | None:
    mid, d = (lo+hi)/2, hi-lo
    if all(j.joint_type != "rotary" or delta[j.joint_id] == 0 for j in (*tool, *workpiece)):
        # Fixed rotations and commanded translations form an affine curve,
        # including the linear layer-height offset along its constant normal.
        point, normal = _evaluate(tool, workpiece, start, delta, heights, length, mid)
        speed = float(np.linalg.norm(np.cross(normal[0], point[1])))
        padding = 1e-10+1e-12*speed
        if not math.isfinite(speed) or speed <= padding:
            return None
        return DifferentialEnvelope((speed-padding, speed+padding), 1e-10)
    h = (1-mid)*heights[0]+mid*heights[1]
    point = np.array(((0, 0, -length-h/2), (0, 0, -(heights[1]-heights[0])/2), (0, 0, 0)), dtype=float)
    normal = np.array(((0, 0, 1), (0, 0, 0), (0, 0, 0)), dtype=float)
    v, a, jerk = float(np.linalg.norm(point[1])), 0.0, 0.0
    radius, omega = v*d/2, 0.0
    chain = (*((j, False) for j in reversed(tool)), *((j, True) for j in workpiece))
    for joint, inverse in chain:
        assert joint.T_parent_from_child_zero is not None
        fixed = joint.T_parent_from_child_zero
        if not inverse:
            point, normal = _fixed(point, fixed, True), _fixed(normal, fixed, False)
        q, speed = start[joint.joint_id]+mid*delta[joint.joint_id], abs(delta[joint.joint_id])
        if joint.joint_type == "rotary":
            lever = float(np.linalg.norm(point[0]-np.asarray(joint.rotation_center_mm)))
            jerk += 3*speed*a+3*speed**2*v+speed**3*(lever+radius)
            a += 2*speed*v+speed**2*(lever+radius)
            v += speed*(lever+radius)
            radius += min(2.0, speed*d/2)*lever
            omega += speed
        else:
            v += speed
            radius += speed*d/2
        point = _motion(point, joint, q, delta[joint.joint_id], inverse, True)
        normal = _motion(normal, joint, q, delta[joint.joint_id], inverse, False)
        if inverse:
            point, normal = _fixed(point, fixed.inverse(), True), _fixed(normal, fixed.inverse(), False)
    z = np.cross(normal[0], point[1])
    derivative = np.cross(normal[1], point[1])+np.cross(normal[0], point[2])
    m = float(np.linalg.norm(z))
    z1, z2 = omega*v+a, omega**2*v+2*omega*a+jerk
    low = m-z1*d/2
    if low <= 0:
        return None
    # For m=||z||: |m''| <= ||z''|| + ||z'||² / min ||z||.
    variation = abs(float(z@derivative))/m*d/2+(z2+z1*z1/low)*d*d/8
    padding = 1e-10+1e-12*(m+variation)
    if not math.isfinite(variation):
        return None
    endpoints = [_evaluate(tool, workpiece, start, delta, heights, length, u) for u in (lo, hi)]
    lateral = _lateral_error(endpoints, low, z1, z2, d)
    return DifferentialEnvelope((max(0.0, m-variation-padding), m+variation+padding), lateral)


def _evaluate(tool, workpiece, start, delta, heights, length, u):
    h = (1-u)*heights[0]+u*heights[1]
    point = np.array(((0, 0, -length-h/2), (0, 0, -(heights[1]-heights[0])/2), (0, 0, 0)), dtype=float)
    normal = np.array(((0, 0, 1), (0, 0, 0), (0, 0, 0)), dtype=float)
    for joint, inverse in (*((j, False) for j in reversed(tool)), *((j, True) for j in workpiece)):
        fixed = joint.T_parent_from_child_zero
        if not inverse:
            point, normal = _fixed(point, fixed, True), _fixed(normal, fixed, False)
        point = _motion(point, joint, start[joint.joint_id]+u*delta[joint.joint_id], delta[joint.joint_id], inverse, True)
        normal = _motion(normal, joint, start[joint.joint_id]+u*delta[joint.joint_id], delta[joint.joint_id], inverse, False)
        if inverse:
            point, normal = _fixed(point, fixed.inverse(), True), _fixed(normal, fixed.inverse(), False)
    return point, normal


def _lateral_error(endpoints, low: float, z1: float, z2: float, d: float) -> float | None:
    chord = endpoints[1][0][0]-endpoints[0][0][0]
    mismatch = 0.0
    for point, normal in endpoints:
        actual = np.cross(normal[0], point[1])
        proxy = np.cross(normal[0], chord)
        size = float(np.linalg.norm(proxy))
        if size == 0:
            return None
        mismatch = max(mismatch, float(np.linalg.norm(actual/np.linalg.norm(actual)-proxy/size)))
    # The second derivative of z/||z|| is bounded by Z2/m + 3*Z1²/m².
    return min(2.0, mismatch+(z2/low+3*z1*z1/(low*low))*d*d/8+1e-10)


def _fixed(jet: np.ndarray, transform, point: bool) -> np.ndarray:
    result = jet@np.asarray(transform.rotation).T
    if point:
        result[0] += np.asarray(transform.translation)
    return result


def _motion(jet: np.ndarray, joint: JointSpec, q: float, dq: float,
            inverse: bool, point: bool) -> np.ndarray:
    transform = joint.motion_transform(q)
    if inverse:
        transform = transform.inverse()
        dq = -dq
    if joint.joint_type == "linear":
        result = jet.copy()
        if point:
            result[0] += np.asarray(transform.translation)
            result[1] += np.asarray(joint.axis_direction)*dq
        return result
    rotation = np.asarray(transform.rotation)
    center = np.asarray(joint.rotation_center_mm) if point else np.zeros(3)
    if dq == 0:
        result = jet@rotation.T
        result[0] += center-rotation@center
        return result
    w = np.asarray(joint.axis_direction)*dq
    relative = jet[0]-center
    return np.array((rotation@relative+center,
        rotation@(jet[1]+np.cross(w, relative)),
        rotation@(jet[2]+2*np.cross(w, jet[1])+np.cross(w, np.cross(w, relative)))))


def require_rigid_chain(joints: tuple[JointSpec, ...]) -> None:
    """Machine import tolerances are wider than the derivative proof permits."""
    for joint in joints:
        if abs(float(np.linalg.norm(joint.axis_direction))-1) > 1e-12:
            raise ValueError("deposition derivative bounds require unit joint axes")
        assert joint.T_parent_from_child_zero is not None
        rotation = np.asarray(joint.T_parent_from_child_zero.rotation)
        if float(np.linalg.norm(rotation.T@rotation-np.eye(3), ord=2)) > 1e-12:
            raise ValueError("deposition derivative bounds require rigid zero frames")
