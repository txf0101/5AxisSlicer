"""Directional plane-height bounds for affine, single-axis and multi-axis motion."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

import numpy as np

from ..manufacturing.machine import JointSpec, MachineProfile
from .contracts import SceneInstance
from .curve_jet import Mat3, Point3, _add, _cross, _norm, _rodrigues, _rot_vec
from .geometry import CollisionBody
from .material import DepositedBead


@dataclass(frozen=True, slots=True)
class _WorkpieceJoint:
    rotary: bool
    axis: Point3
    axis_norm: float
    center: Point3
    zero: float
    fixed_rot: Mat3
    fixed_trans: Point3
    q0: float
    dq: float


def _mat_mul(a: Mat3, b: Mat3) -> Mat3:
    return tuple(
        tuple(a[i][0] * b[0][j] + a[i][1] * b[1][j] + a[i][2] * b[2][j] for j in range(3))
        for i in range(3)
    )  # type: ignore[return-value]


def _mat_add(a: Mat3, b: Mat3) -> Mat3:
    return tuple(
        tuple(a[i][j] + b[i][j] for j in range(3)) for i in range(3)
    )  # type: ignore[return-value]


def _skew_mul(w: Point3, m: Mat3) -> Mat3:
    cols = [_cross(w, (m[0][j], m[1][j], m[2][j])) for j in range(3)]
    return tuple((cols[0][i], cols[1][i], cols[2][i]) for i in range(3))  # type: ignore[return-value]


def _compile_workpiece(chain: list[JointSpec], start: Mapping[str, float],
                       end: Mapping[str, float]) -> tuple[_WorkpieceJoint, ...] | None:
    compiled: list[_WorkpieceJoint] = []
    for joint in chain:
        assert joint.T_parent_from_child_zero is not None
        ax: Point3 = (float(joint.axis_direction[0]), float(joint.axis_direction[1]),
                      float(joint.axis_direction[2]))
        ax_norm = _norm(ax)
        dq = float(end[joint.joint_id] - start[joint.joint_id])
        if joint.joint_type == "rotary" and dq != 0.0 and abs(ax_norm - 1.0) > 1e-12:
            return None
        fixed = joint.T_parent_from_child_zero
        rot: Mat3 = tuple(
            (float(fixed.rotation[r][0]), float(fixed.rotation[r][1]), float(fixed.rotation[r][2]))
            for r in range(3)
        )  # type: ignore[assignment]
        if abs( float(np.linalg.norm(np.asarray(rot).T @ np.asarray(rot) - np.eye(3), ord=2)) ) > 1e-9:
            return None
        tr: Point3 = (float(fixed.translation[0]), float(fixed.translation[1]),
                      float(fixed.translation[2]))
        ct: Point3 = (float(joint.rotation_center_mm[0]), float(joint.rotation_center_mm[1]),
                      float(joint.rotation_center_mm[2]))
        compiled.append(_WorkpieceJoint(
            joint.joint_type == "rotary", ax, ax_norm, ct, float(joint.zero_offset),
            rot, tr, float(start[joint.joint_id]), dq,
        ))
    return tuple(compiled)


class NominalPlaneMotion:
    """The caller must establish a constant world normal for the tool plane."""

    def __init__(self, profile: MachineProfile, tool: SceneInstance, material: SceneInstance,
                 start: Mapping[str, float], end: Mapping[str, float]) -> None:
        by_child = {joint.child_link_id: joint for joint in profile.joints}
        chain_rev: list[JointSpec] = []
        active: list[JointSpec] = []
        link = material.link_id
        while link in by_child:
            joint = by_child[link]
            chain_rev.append(joint)
            if start[joint.joint_id] != end[joint.joint_id]:
                active.append(joint)
            link = joint.parent_link_id
        rotary = [joint for joint in active if joint.joint_type == "rotary"]
        self.rotary = bool(rotary)
        self.single_rotary = len(active) == len(rotary) == 1
        chain = list(reversed(chain_rev))
        self._compiled = _compile_workpiece(chain, start, end) if rotary and not self.single_rotary else ()
        self.supported = (not rotary) or self.single_rotary or (self._compiled is not None)
        if not self.supported:
            return
        first, last = (profile.forward_kinematics(q) for q in (start, end))
        self.tool_delta = np.asarray((last[tool.link_id] @ tool.T_link_from_part).translation)
        self.tool_delta -= np.asarray((first[tool.link_id] @ tool.T_link_from_part).translation)
        if not rotary:
            self.relative_delta = np.asarray(last[material.link_id].translation)
            self.relative_delta -= np.asarray(first[material.link_id].translation) + self.tool_delta
            return
        if self.single_rotary:
            joint = rotary[0]
            parent = first[joint.parent_link_id]
            self.axis = np.asarray(parent.rotation) @ np.asarray(joint.axis_direction)
            self.axis /= np.linalg.norm(self.axis)
            self.origin = np.asarray(parent.transform_point(joint.rotation_center_mm))
            self.delta = end[joint.joint_id] - start[joint.joint_id]

    def bound(self, tool: CollisionBody, material: CollisionBody, bead: DepositedBead,
              radius_mm: float, width: float, *,
              lo: float | None = None, hi: float | None = None,
              sample_u: float | None = None,
              direction_world: np.ndarray | None = None) -> float | None:
        if not self.supported or bead.sweep is None:
            return None
        step = width if (lo is None or hi is None or sample_u is None) else max(sample_u - lo, hi - sample_u)
        normal = (np.asarray(tool.T_machine_from_body.rotation)[:, 2]
                  if direction_world is None else direction_world)
        if not self.rotary:
            return abs(float(normal @ self.relative_delta)) * step
        if self.single_rotary:
            return self._single_rotary_bound(material, bead, radius_mm, step, normal)
        if lo is None or hi is None or sample_u is None:
            return self._multi_rotary_worst_case(bead, radius_mm, width, normal)
        return self._multi_rotary_bound(bead, radius_mm, lo, hi, sample_u, step, normal)

    def _single_rotary_bound(self, material: CollisionBody, bead: DepositedBead,
                             radius_mm: float, step: float, normal: np.ndarray) -> float:
        assert bead.sweep is not None
        link = material.T_machine_from_body @ bead.T_link_from_bead().inverse()
        direction = np.cross(normal, self.axis) * self.delta
        local_direction = np.asarray(link.rotation).T @ direction
        constant = float(direction @ (np.asarray(link.translation) - self.origin)
                         - normal @ self.tool_delta)
        upper = constant + bead.sweep.support_bound(tuple(local_direction), bead.u_start, bead.u_end)
        lower = constant - bead.sweep.support_bound(tuple(-local_direction), bead.u_start, bead.u_end)
        velocity = max(abs(upper), abs(lower))
        radius = float(np.linalg.norm(np.asarray(material.T_machine_from_body.translation)
                                      - self.origin)) + radius_mm
        acceleration = float(np.linalg.norm(np.cross(normal, self.axis))) * self.delta**2 * radius
        return (velocity * step + acceleration * step**2 / 2) * (1.0 + 1e-12)

    def _multi_rotary_bound(self, bead: DepositedBead, radius_mm: float,
                            lo: float, hi: float, sample_u: float, step: float,
                            normal_arr: np.ndarray) -> float | None:
        assert bead.sweep is not None and self._compiled is not None
        normal: Point3 = (float(normal_arr[0]), float(normal_arr[1]), float(normal_arr[2]))
        d_rot, d_tr = _chain_derivative(self._compiled, sample_u)
        g: Point3 = (
            d_rot[0][0] * normal[0] + d_rot[1][0] * normal[1] + d_rot[2][0] * normal[2],
            d_rot[0][1] * normal[0] + d_rot[1][1] * normal[1] + d_rot[2][1] * normal[2],
            d_rot[0][2] * normal[0] + d_rot[1][2] * normal[1] + d_rot[2][2] * normal[2],
        )
        td = self.tool_delta
        c0 = (normal[0] * (d_tr[0] - float(td[0])) + normal[1] * (d_tr[1] - float(td[1]))
              + normal[2] * (d_tr[2] - float(td[2])))
        if _norm(g) <= 1e-15:
            velocity = abs(c0)
        else:
            upper = c0 + bead.sweep.support_bound(g, bead.u_start, bead.u_end)
            lower = c0 - bead.sweep.support_bound((-g[0], -g[1], -g[2]), bead.u_start, bead.u_end)
            velocity = max(abs(upper), abs(lower))
        acc = _chain_second_bound(self._compiled, bead.T_link_from_bead().translation,
                                  radius_mm, (lo + hi) / 2.0, hi - lo)
        result = (velocity * step + 0.5 * acc * step * step) * (1.0 + 1e-12)
        return result if math.isfinite(result) else None

    def _multi_rotary_worst_case(self, bead: DepositedBead, radius_mm: float,
                                 width: float, normal_arr: np.ndarray) -> float | None:
        return self._multi_rotary_bound(bead, radius_mm, 0.0, 1.0, 0.5, width, normal_arr)


def _chain_derivative(links: tuple[_WorkpieceJoint, ...], u: float) -> tuple[Mat3, Point3]:
    rot: Mat3 = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    tr: Point3 = (0.0, 0.0, 0.0)
    d_rot: Mat3 = ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    d_tr: Point3 = (0.0, 0.0, 0.0)
    zero_mat: Mat3 = d_rot
    for link in links:
        val = link.q0 + u * link.dq + link.zero
        if link.rotary:
            rm = _rodrigues(link.axis, val)
            r_c = _rot_vec(rm, link.center)
            tm: Point3 = (link.center[0] - r_c[0], link.center[1] - r_c[1], link.center[2] - r_c[2])
            drm = _skew_mul((link.axis[0] * link.dq, link.axis[1] * link.dq, link.axis[2] * link.dq), rm)
            dr_c = _rot_vec(drm, link.center)
            dtm: Point3 = (-dr_c[0], -dr_c[1], -dr_c[2])
        else:
            rm, drm = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), zero_mat
            tm = (link.axis[0] * val, link.axis[1] * val, link.axis[2] * val)
            dtm = (link.axis[0] * link.dq, link.axis[1] * link.dq, link.axis[2] * link.dq)
        rl = _mat_mul(rm, link.fixed_rot)
        tl = _add(_rot_vec(rm, link.fixed_trans), tm)
        drl = _mat_mul(drm, link.fixed_rot)
        dtl = _add(_rot_vec(drm, link.fixed_trans), dtm)
        d_tr = _add(_add(_rot_vec(d_rot, tl), _rot_vec(rot, dtl)), d_tr)
        d_rot = _mat_add(_mat_mul(d_rot, rl), _mat_mul(rot, drl))
        tr = _add(_rot_vec(rot, tl), tr)
        rot = _mat_mul(rot, rl)
    return d_rot, d_tr


def _chain_second_bound(links: tuple[_WorkpieceJoint, ...], center_link: Point3,
                        radius_mm: float, mid: float, width: float) -> float:
    point: Point3 = (float(center_link[0]), float(center_link[1]), float(center_link[2]))
    rad, vel, acc = float(radius_mm), 0.0, 0.0
    for link in reversed(links):
        point = _add(_rot_vec(link.fixed_rot, point), link.fixed_trans)
        val = link.q0 + mid * link.dq + link.zero
        speed = abs(link.dq)
        if link.rotary:
            rel: Point3 = (point[0] - link.center[0], point[1] - link.center[1], point[2] - link.center[2])
            lever = _norm(rel)
            acc += 2.0 * speed * vel + speed * speed * (lever + rad)
            vel += speed * (lever + rad)
            rad += min(2.0, speed * width / 2.0) * lever
            point = _add(_rot_vec(_rodrigues(link.axis, val), rel), link.center)
        else:
            vel += speed * link.axis_norm
            rad += speed * link.axis_norm * width / 2.0
            point = (point[0] + link.axis[0] * val, point[1] + link.axis[1] * val,
                     point[2] + link.axis[2] * val)
    return acc
