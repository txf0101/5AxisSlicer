"""Least-squares rotary pivot eccentricity calibration from touch-probe samples.

Given N >= 4 measurements touching a fixed reference pin mounted on a rotary
platter at distinct rotary angles q_i, solves the linear system:

    (I - R_i) @ p_pivot + R_i @ p_pin = X_i - d_tool(q_i)

for the 3D pivot offset ``p_pivot`` and zero-angle reference-pin location
``p_pin`` in machine coordinates.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np

from .coordinates import Matrix4, RigidTransform
from .machine import JointSpec, MachineProfile

Vector3 = tuple[float, float, float]
AxisSpecInput = JointSpec | tuple[str, Vector3]
ToolOffsetFn = Callable[[Mapping[str, float]], Sequence[float]]


@dataclass(frozen=True, slots=True)
class PivotProbeSample:
    """One touch-probe reading on a fixed platter pin at known rotary angles."""

    machine_xyz_mm: Vector3
    rotary_angles_deg: Mapping[str, float]


@dataclass(frozen=True, slots=True)
class PivotCalibrationResult:
    """Solved pivot eccentricity, reference-pin coordinate, and fit residuals."""

    pivot_offset_mm: Vector3
    pin_local_mm: Vector3
    rms_error_mm: float
    max_error_mm: float
    residuals_mm: tuple[float, ...]
    sample_count: int


def _normalise_axis_specs(rotary_axes: Sequence[AxisSpecInput]) -> list[tuple[str, np.ndarray]]:
    axes: list[tuple[str, np.ndarray]] = []
    for entry in rotary_axes:
        if isinstance(entry, tuple) and len(entry) == 2:
            joint_id, raw_dir = entry
        elif hasattr(entry, "joint_id") and hasattr(entry, "axis_direction"):
            joint_id, raw_dir = entry.joint_id, entry.axis_direction
        else:
            raise TypeError("rotary_axes entries must be JointSpec or (joint_id, axis_direction)")
        vec = np.asarray(raw_dir, dtype=np.float64)
        if vec.shape != (3,) or not np.all(np.isfinite(vec)):
            raise ValueError(f"invalid axis direction for {joint_id!r}")
        norm = float(np.linalg.norm(vec))
        if norm <= 1.0e-12:
            raise ValueError(f"zero-length axis direction for {joint_id!r}")
        axes.append((str(joint_id), vec / norm))
    if not axes:
        raise ValueError("rotary_axes must not be empty")
    return axes


def _rodrigues_matrix(unit_axis: np.ndarray, angle_rad: float) -> np.ndarray:
    c = math.cos(angle_rad)
    s = math.sin(angle_rad)
    x, y, z = float(unit_axis[0]), float(unit_axis[1]), float(unit_axis[2])
    skew = np.array(
        [[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]],
        dtype=np.float64,
    )
    outer = np.outer(unit_axis, unit_axis)
    return c * np.eye(3, dtype=np.float64) + s * skew + (1.0 - c) * outer


def _chain_rotation(
    axes: Sequence[tuple[str, np.ndarray]],
    angles_deg: Mapping[str, float],
) -> np.ndarray:
    rot = np.eye(3, dtype=np.float64)
    for joint_id, unit_axis in axes:
        deg = float(angles_deg.get(joint_id, 0.0))
        if not math.isfinite(deg):
            raise ValueError(f"non-finite rotary angle for {joint_id!r}")
        rot = rot @ _rodrigues_matrix(unit_axis, math.radians(deg))
    return rot


def _tool_offset_vector(
    tool_offset_fn: ToolOffsetFn | None,
    angles_deg: Mapping[str, float],
) -> np.ndarray:
    if tool_offset_fn is None:
        return np.zeros(3, dtype=np.float64)
    vec = np.asarray(tool_offset_fn(angles_deg), dtype=np.float64)
    if vec.shape != (3,) or not np.all(np.isfinite(vec)):
        raise ValueError("tool_offset_fn must return a finite 3-element vector")
    return vec


def solve_pivot_eccentricity_from_probes(
    probes: Sequence[PivotProbeSample],
    rotary_axes: Sequence[AxisSpecInput],
    tool_offset_fn: ToolOffsetFn | None = None,
) -> PivotCalibrationResult:
    """Solve linear least-squares pivot offset from ``N >= 4`` platter-pin probes.

    Raises ``ValueError`` when fewer than 4 probes are provided or when the
    normal matrix is rank-deficient (for example, varying only one axis).
    """
    sample_count = len(probes)
    if sample_count < 4:
        raise ValueError(f"pivot calibration requires at least 4 probes, got {sample_count}")
    axes = _normalise_axis_specs(rotary_axes)

    design = np.zeros((3 * sample_count, 6), dtype=np.float64)
    rhs = np.zeros(3 * sample_count, dtype=np.float64)
    eye3 = np.eye(3, dtype=np.float64)

    for idx, probe in enumerate(probes):
        xyz = np.asarray(probe.machine_xyz_mm, dtype=np.float64)
        if xyz.shape != (3,) or not np.all(np.isfinite(xyz)):
            raise ValueError(f"probe[{idx}].machine_xyz_mm must be a finite 3-vector")
        rot = _chain_rotation(axes, probe.rotary_angles_deg)
        d_tool = _tool_offset_vector(tool_offset_fn, probe.rotary_angles_deg)
        row = 3 * idx
        design[row : row + 3, 0:3] = eye3 - rot
        design[row : row + 3, 3:6] = rot
        rhs[row : row + 3] = xyz - d_tool

    singular_values = np.linalg.svd(design, compute_uv=False)
    if singular_values.size < 6 or singular_values[-1] <= 1.0e-8 * max(1.0, singular_values[0]):
        raise ValueError(
            "pivot calibration probes are rank-deficient; sample distinct angles on both rotary axes"
        )

    solution, _residuals, _rank, _sv = np.linalg.lstsq(design, rhs, rcond=None)
    p_pivot = solution[0:3]
    p_pin = solution[3:6]
    err_vecs = (design @ solution - rhs).reshape(sample_count, 3)
    per_sample = np.linalg.norm(err_vecs, axis=1)
    rms_error = float(np.sqrt(np.mean(per_sample * per_sample)))
    max_error = float(np.max(per_sample))
    return PivotCalibrationResult(
        pivot_offset_mm=(float(p_pivot[0]), float(p_pivot[1]), float(p_pivot[2])),
        pin_local_mm=(float(p_pin[0]), float(p_pin[1]), float(p_pin[2])),
        rms_error_mm=rms_error,
        max_error_mm=max_error,
        residuals_mm=tuple(float(v) for v in per_sample),
        sample_count=sample_count,
    )


def _shift_transform(transform: RigidTransform, delta: Vector3) -> RigidTransform:
    m = transform.matrix
    dx, dy, dz = delta
    shifted: Matrix4 = (
        (m[0][0], m[0][1], m[0][2], m[0][3] + dx),
        (m[1][0], m[1][1], m[1][2], m[1][3] + dy),
        (m[2][0], m[2][1], m[2][2], m[2][3] + dz),
        (m[3][0], m[3][1], m[3][2], m[3][3]),
    )
    return RigidTransform(
        shifted,
        source_frame=transform.source_frame,
        target_frame=transform.target_frame,
    )


def apply_pivot_calibration_to_machine(
    profile: MachineProfile,
    result: PivotCalibrationResult,
) -> MachineProfile:
    """Clone *profile* with calibrated pivot offset applied to workpiece rotary joint(s)."""
    dx, dy, dz = result.pivot_offset_mm
    delta: Vector3 = (float(dx), float(dy), float(dz))
    if not all(math.isfinite(c) for c in delta):
        raise ValueError("pivot_offset_mm must be finite")

    updated_joints: list[JointSpec] = []
    modified = False
    for joint in profile.joints:
        if joint.joint_type == "rotary" and joint.motion_side == "workpiece":
            cx, cy, cz = joint.rotation_center_mm
            new_center: Vector3 = (cx + delta[0], cy + delta[1], cz + delta[2])
            new_zero = (
                _shift_transform(joint.T_parent_from_child_zero, delta)
                if joint.T_parent_from_child_zero is not None
                else None
            )
            updated_joints.append(
                replace(
                    joint,
                    rotation_center_mm=new_center,
                    T_parent_from_child_zero=new_zero,
                )
            )
            modified = True
        else:
            updated_joints.append(joint)

    if not modified:
        raise ValueError("machine profile contains no workpiece rotary joints to calibrate")
    return replace(profile, joints=tuple(updated_joints)).validate()


__all__ = [
    "PivotCalibrationResult",
    "PivotProbeSample",
    "apply_pivot_calibration_to_machine",
    "solve_pivot_eccentricity_from_probes",
]
