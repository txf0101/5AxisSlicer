"""Small implementation helpers for immutable MachineProfile values."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import replace
from types import MappingProxyType
from typing import Any

from .coordinates import RigidTransform

_LIMIT_EPS = 1.0e-9
_IDENTITY_4: Matrix4 = (
    (1.0, 0.0, 0.0, 0.0),
    (0.0, 1.0, 0.0, 0.0),
    (0.0, 0.0, 1.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
)
_FK_PLANS: dict[int, tuple[Any, Any]] = {}

Vector3 = tuple[float, float, float]
Matrix4 = tuple[
    tuple[float, float, float, float],
    tuple[float, float, float, float],
    tuple[float, float, float, float],
    tuple[float, float, float, float],
]

RESERVED_POST_WORDS = frozenset({"E", "F", "G", "M", "N", "P", "S", "T"})


def rotary_axis_words(profile: Any, error_type: type[ValueError]) -> Mapping[str, str]:
    """Return a read-only, complete rotary joint-to-controller address map."""

    profile.validate()
    result: dict[str, str] = {}
    for joint in profile.joints:
        if joint.joint_type != "rotary":
            continue
        if joint.post_axis_map is None:
            raise error_type((f"joint:{joint.joint_id}.post_axis.missing",))
        result[joint.joint_id] = joint.post_axis_map.word
    return MappingProxyType(result)


def with_rotary_axis_words(profile: Any, words: Mapping[str, str]) -> Any:
    """Atomically update controller words while preserving all kinematic fields."""

    if not isinstance(words, Mapping):
        raise TypeError("rotary axis words must be a mapping")
    if not words:
        raise ValueError("rotary axis words must not be empty")
    updates: dict[str, str] = {}
    for raw_joint_id, word in words.items():
        joint_id = str(raw_joint_id).strip()
        if joint_id in updates:
            raise ValueError(f"duplicate rotary joint mapping: {joint_id}")
        joint = profile.joint_map.get(joint_id)
        if joint is None:
            raise KeyError(f"unknown machine joint: {joint_id}")
        if joint.joint_type != "rotary":
            raise ValueError(f"joint is not rotary: {joint_id}")
        if joint.post_axis_map is None:
            raise ValueError(f"rotary joint has no post-axis mapping: {joint_id}")
        updates[joint_id] = str(word)
    candidate = replace(
        profile,
        joints=tuple(
            replace(
                joint,
                post_axis_map=replace(joint.post_axis_map, word=updates[joint.joint_id]),
            )
            if joint.joint_id in updates
            else joint
            for joint in profile.joints
        ),
    )
    return candidate.validate()


def chain_errors(root_link_id: str, joints: Iterable[Any]) -> list[str]:
    child_to_parent = {
        joint.child_link_id: joint.parent_link_id for joint in joints if joint.child_link_id
    }
    errors: list[str] = []
    for child in sorted(child_to_parent):
        path: set[str] = set()
        current = child
        while current != root_link_id:
            if current in path:
                errors.append(f"joint.cycle:{current}")
                break
            path.add(current)
            parent = child_to_parent.get(current)
            if parent is None:
                break
            current = parent
    return errors


def translation_matrix(axis: Vector3, distance: float) -> Matrix4:
    return (
        (1.0, 0.0, 0.0, axis[0] * distance),
        (0.0, 1.0, 0.0, axis[1] * distance),
        (0.0, 0.0, 1.0, axis[2] * distance),
        (0.0, 0.0, 0.0, 1.0),
    )


def rotation_about_axis_matrix(axis: Vector3, center: Vector3, angle_rad: float) -> Matrix4:
    x, y, z = axis
    cosine = math.cos(angle_rad)
    sine = math.sin(angle_rad)
    one_minus_cosine = 1.0 - cosine
    rotation = (
        (
            cosine + x * x * one_minus_cosine,
            x * y * one_minus_cosine - z * sine,
            x * z * one_minus_cosine + y * sine,
        ),
        (
            y * x * one_minus_cosine + z * sine,
            cosine + y * y * one_minus_cosine,
            y * z * one_minus_cosine - x * sine,
        ),
        (
            z * x * one_minus_cosine - y * sine,
            z * y * one_minus_cosine + x * sine,
            cosine + z * z * one_minus_cosine,
        ),
    )
    cx, cy, cz = center
    translation = (
        cx - (rotation[0][0] * cx + rotation[0][1] * cy + rotation[0][2] * cz),
        cy - (rotation[1][0] * cx + rotation[1][1] * cy + rotation[1][2] * cz),
        cz - (rotation[2][0] * cx + rotation[2][1] * cy + rotation[2][2] * cz),
    )
    return (
        (*rotation[0], translation[0]),
        (*rotation[1], translation[1]),
        (*rotation[2], translation[2]),
        (0.0, 0.0, 0.0, 1.0),
    )


def fast_rigid_transform(matrix: Matrix4, source_frame: str, target_frame: str) -> RigidTransform:
    obj = object.__new__(RigidTransform)
    object.__setattr__(obj, "T_target_from_source", matrix)
    object.__setattr__(obj, "source_frame", source_frame)
    object.__setattr__(obj, "target_frame", target_frame)
    return obj


def mul_matrix4(a: Matrix4, b: Matrix4) -> Matrix4:
    r0, r1, r2 = a[0], a[1], a[2]
    b0, b1, b2 = b[0], b[1], b[2]
    return (
        (r0[0] * b0[0] + r0[1] * b1[0] + r0[2] * b2[0],
         r0[0] * b0[1] + r0[1] * b1[1] + r0[2] * b2[1],
         r0[0] * b0[2] + r0[1] * b1[2] + r0[2] * b2[2],
         r0[0] * b0[3] + r0[1] * b1[3] + r0[2] * b2[3] + r0[3]),
        (r1[0] * b0[0] + r1[1] * b1[0] + r1[2] * b2[0],
         r1[0] * b0[1] + r1[1] * b1[1] + r1[2] * b2[1],
         r1[0] * b0[2] + r1[1] * b1[2] + r1[2] * b2[2],
         r1[0] * b0[3] + r1[1] * b1[3] + r1[2] * b2[3] + r1[3]),
        (r2[0] * b0[0] + r2[1] * b1[0] + r2[2] * b2[0],
         r2[0] * b0[1] + r2[1] * b1[1] + r2[2] * b2[1],
         r2[0] * b0[2] + r2[1] * b1[2] + r2[2] * b2[2],
         r2[0] * b0[3] + r2[1] * b1[3] + r2[2] * b2[3] + r2[3]),
        (0.0, 0.0, 0.0, 1.0),
    )


def _compile_fk_plan(profile: Any, error_cls: Any) -> Any:
    profile.validate()
    root_raw = profile.root_link_id
    root_frame = str(root_raw).strip()
    root_tf = fast_rigid_transform(_IDENTITY_4, root_frame, root_frame)
    known = {root_raw}
    ordered = []
    pending = list(profile.joints)
    while pending:
        remaining = []
        for j in pending:
            if j.parent_link_id not in known:
                remaining.append(j)
                continue
            if j.joint_type not in {"linear", "rotary"}:
                raise ValueError(f"unsupported joint type: {j.joint_type}")
            ordered.append((
                j.joint_id, j.parent_link_id, j.child_link_id, str(j.child_link_id).strip(),
                j.joint_type == "rotary", j.axis_direction, j.rotation_center_mm,
                j.zero_offset, j.soft_limit_min, j.soft_limit_max,
                j.T_parent_from_child_zero.matrix,
            ))
            known.add(j.child_link_id)
        if len(remaining) == len(pending):
            raise error_cls(("machine.kinematic_chain_not_resolvable",))
        pending = remaining
    known_ids = frozenset(j.joint_id for j in profile.joints)
    return root_raw, root_frame, root_tf, known_ids, tuple(ordered)


def compiled_forward_kinematics(
    profile: Any,
    joint_positions: Mapping[str, float] | None,
    error_cls: Any,
) -> dict[str, RigidTransform]:
    entry = _FK_PLANS.get(id(profile))
    if entry is not None and entry[0] is profile:
        plan = entry[1]
    else:
        plan = _compile_fk_plan(profile, error_cls)
        if len(_FK_PLANS) >= 64:
            _FK_PLANS.clear()
        _FK_PLANS[id(profile)] = (profile, plan)
    root_raw, root_frame, root_tf, known_ids, ordered = plan
    if joint_positions:
        for key in joint_positions:
            if key not in known_ids:
                unknown = sorted(set(joint_positions) - known_ids)
                raise KeyError(f"unknown joint position(s): {', '.join(unknown)}")
    matrices: dict[str, Matrix4] = {root_raw: _IDENTITY_4}
    transforms: dict[str, RigidTransform] = {root_raw: root_tf}
    for jid, parent, child_raw, child_frame, rotary, axis, center, zero, low, high, zmat in ordered:
        raw_val = 0.0 if not joint_positions else joint_positions.get(jid, 0.0)
        val = float(raw_val) + zero
        if not math.isfinite(val):
            raise ValueError(f"joint position must be finite: {jid}")
        if low is not None and val < low - _LIMIT_EPS:
            raise ValueError(f"joint position below soft limit: {jid}")
        if high is not None and val > high + _LIMIT_EPS:
            raise ValueError(f"joint position above soft limit: {jid}")
        mmat = rotation_about_axis_matrix(axis, center, val) if rotary else translation_matrix(axis, val)
        cmat = mul_matrix4(matrices[parent], mul_matrix4(mmat, zmat))
        matrices[child_raw] = cmat
        transforms[child_raw] = fast_rigid_transform(cmat, child_frame, root_frame)
    return transforms


__all__ = [
    "RESERVED_POST_WORDS",
    "chain_errors",
    "compiled_forward_kinematics",
    "fast_rigid_transform",
    "mul_matrix4",
    "rotary_axis_words",
    "rotation_about_axis_matrix",
    "translation_matrix",
    "with_rotary_axis_words",
]
