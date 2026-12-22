"""Analytic inverse kinematics for the registered XYZAC reference topology.

The workpiece transform is evaluated by ``MachineProfile`` rather than copied
into this module. The analytic orientation solve assumes the registered A-then-C
workpiece chain and a fixed machine nozzle axis. FK reconstruction closes every
accepted sample and includes both the configured rotary centres and tool length.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from collections.abc import Callable
import math
from types import MappingProxyType
from typing import Any, Mapping

import numpy as np

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import JointSpec, MachineProfile
from ..manufacturing.setup import IssueSeverity, ValidationIssue
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from ..models import Vector3

_ORIENTATION_TOLERANCE_RAD = math.radians(0.01)
_POSITION_TOLERANCE_MM = 0.01


class XYZACInverseKinematicsError(ValueError):
    def __init__(self, code: str, point_id: str, detail: str = "") -> None:
        self.code = str(code)
        self.point_id = str(point_id)
        self.detail = str(detail)
        super().__init__(f"{self.code} at {self.point_id}: {self.detail}")


@dataclass(frozen=True, slots=True)
class MachineAxisSample:
    source_point_id: str
    time_s: float
    joint_positions: Mapping[str, float] = field(hash=False)
    tool_tip_machine_mm: Vector3 = (0.0, 0.0, 0.0)
    fk_position_error_mm: float = 0.0
    fk_orientation_error_rad: float = 0.0
    singular: bool = False

    def __post_init__(self) -> None:
        positions = {str(key): float(value) for key, value in self.joint_positions.items()}
        if not positions or any(not math.isfinite(value) for value in positions.values()):
            raise ValueError("joint_positions must contain finite values")
        if not math.isfinite(self.time_s) or self.time_s < 0.0:
            raise ValueError("time_s must be finite and non-negative")
        object.__setattr__(self, "joint_positions", MappingProxyType(positions))

    @classmethod
    def _fast_create(
        cls,
        source_point_id: str,
        time_s: float,
        joint_positions: dict[str, float],
        tool_tip_machine_mm: Vector3,
        fk_position_error_mm: float,
        fk_orientation_error_rad: float,
        singular: bool,
    ) -> MachineAxisSample:
        sample = object.__new__(cls)
        sa = object.__setattr__
        sa(sample, "source_point_id", source_point_id)
        sa(sample, "time_s", time_s)
        sa(sample, "joint_positions", MappingProxyType(joint_positions))
        sa(sample, "tool_tip_machine_mm", tool_tip_machine_mm)
        sa(sample, "fk_position_error_mm", fk_position_error_mm)
        sa(sample, "fk_orientation_error_rad", fk_orientation_error_rad)
        sa(sample, "singular", singular)
        return sample

    def to_json(self) -> dict[str, Any]:
        return {
            "source_point_id": self.source_point_id,
            "time_s": self.time_s,
            "joint_positions": dict(self.joint_positions),
            "tool_tip_machine_mm": list(self.tool_tip_machine_mm),
            "fk_position_error_mm": self.fk_position_error_mm,
            "fk_orientation_error_rad": self.fk_orientation_error_rad,
            "singular": self.singular,
        }

    @classmethod
    def from_json(cls, payload: Mapping[str, Any]) -> MachineAxisSample:
        return cls(
            str(payload["source_point_id"]), float(payload["time_s"]),
            dict(payload["joint_positions"]),
            tuple(payload.get("tool_tip_machine_mm", (0.0, 0.0, 0.0))),
            float(payload.get("fk_position_error_mm", 0.0)),
            float(payload.get("fk_orientation_error_rad", 0.0)),
            bool(payload.get("singular", False)),
        )


@dataclass(frozen=True, slots=True)
class MachineAxisTrajectory:
    trajectory_id: str
    machine_profile_id: str
    source_toolpath_id: str
    samples: tuple[MachineAxisSample, ...]
    issues: tuple[ValidationIssue, ...] = ()
    tool_length_mm: float = 0.0

    def __post_init__(self) -> None:
        samples, issues = tuple(self.samples), tuple(self.issues)
        if any(not isinstance(item, MachineAxisSample) for item in samples):
            raise TypeError("samples must contain MachineAxisSample")
        if any(not isinstance(item, ValidationIssue) for item in issues):
            raise TypeError("issues must contain ValidationIssue")
        if not math.isfinite(self.tool_length_mm) or self.tool_length_mm < 0.0:
            raise ValueError("tool_length_mm must be finite and non-negative")
        if any(right.time_s <= left.time_s for left, right in zip(samples, samples[1:])):
            raise ValueError("trajectory sample time must be strictly increasing")
        object.__setattr__(self, "samples", samples)
        object.__setattr__(self, "issues", issues)

    @classmethod
    def _fast_create(
        cls,
        trajectory_id: str,
        machine_profile_id: str,
        source_toolpath_id: str,
        samples: tuple[MachineAxisSample, ...],
        issues: tuple[ValidationIssue, ...],
        tool_length_mm: float,
    ) -> MachineAxisTrajectory:
        traj = object.__new__(cls)
        sa = object.__setattr__
        sa(traj, "trajectory_id", trajectory_id)
        sa(traj, "machine_profile_id", machine_profile_id)
        sa(traj, "source_toolpath_id", source_toolpath_id)
        sa(traj, "samples", samples)
        sa(traj, "issues", issues)
        sa(traj, "tool_length_mm", tool_length_mm)
        return traj

    @property
    def has_errors(self) -> bool:
        return any(issue.severity is IssueSeverity.ERROR for issue in self.issues)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "trajectory_id": self.trajectory_id,
            "machine_profile_id": self.machine_profile_id,
            "source_toolpath_id": self.source_toolpath_id,
            "tool_length_mm": self.tool_length_mm,
            "samples": [sample.to_json() for sample in self.samples],
            "issues": [issue.to_json() for issue in self.issues],
        }

    @classmethod
    def from_json(cls, payload: Mapping[str, Any]) -> MachineAxisTrajectory:
        if payload.get("schema_version") != 1:
            raise ValueError("unsupported axis trajectory schema")
        return cls(
            str(payload["trajectory_id"]), str(payload["machine_profile_id"]),
            str(payload["source_toolpath_id"]),
            tuple(MachineAxisSample.from_json(item) for item in payload["samples"]),
            tuple(ValidationIssue.from_json(item) for item in payload.get("issues", ())),
            float(payload.get("tool_length_mm", 0.0)),
        )


def solve_xyzac_trajectory(
    toolpath: GeneratedToolpath,
    profile: MachineProfile,
    *,
    tool_length_mm: float = 0.0,
    fixed_machine_nozzle_axis: Vector3 = (0.0, 0.0, -1.0),
    T_workpiece_from_build: RigidTransform | None = None,
    checkpoint: Callable[[], None] | None = None,
    preferred_joint_positions: tuple[Mapping[str, float], ...] | None = None,
    singularity_mitigation: Any | None = None,
) -> MachineAxisTrajectory:
    """Solve XYZAC samples and report motion-limit violations."""

    axes = _xyzac_axes(profile)
    if preferred_joint_positions is not None and len(preferred_joint_positions) != len(toolpath.points):
        raise ValueError("preferred joint count differs from toolpath points")
    fixed_axis = _unit(fixed_machine_nozzle_axis)
    if (
        len(toolpath.points) >= 64
        and math.dist(fixed_axis, (0.0, 0.0, -1.0)) <= 1.0e-9
    ):
        fast_result = _try_solve_xyzac_vectorized(
            toolpath,
            profile,
            axes,
            tool_length_mm=float(tool_length_mm),
            fixed_axis=fixed_axis,
            T_workpiece_from_build=T_workpiece_from_build,
            checkpoint=checkpoint,
            preferred_joint_positions=preferred_joint_positions,
        )
        if fast_result is not None:
            return _maybe_mitigate(
                toolpath, fast_result, profile, singularity_mitigation,
                tool_length_mm, fixed_axis, T_workpiece_from_build,
            )
    samples: list[MachineAxisSample] = []
    issues: list[ValidationIssue] = []
    previous: Mapping[str, float] | None = None
    workpiece_cache: dict[tuple[float, float], tuple[RigidTransform, RigidTransform]] = {}
    fast_tool = _fast_tool_mount_fn(profile)
    elapsed = 0.0
    for point_index, point in enumerate(toolpath.points):
        _trajectory_checkpoint(checkpoint, point_index)
        target = _transform_toolpath_point(point, T_workpiece_from_build)
        preferred = None if preferred_joint_positions is None else preferred_joint_positions[point_index]
        rotary, singular = _solve_rotary(target, axes["A"], axes["C"], fixed_axis, previous,
                                         preferred_positions=preferred)
        positions, contact, wp_inv = _solve_linear(
            target, profile, rotary, fixed_axis, tool_length_mm, workpiece_cache)
        if previous is not None:
            elapsed += _requested_duration(point, positions, previous)
        reconstructed, angular_error = _fk_reconstruct(
            target, profile, positions, fixed_axis, tool_length_mm,
            workpiece_inverse=wp_inv, fast_tool=fast_tool)
        position_error = math.dist(reconstructed, target.position)
        _require_fk_round_trip(point.point_id, position_error, angular_error)
        samples.append(
            MachineAxisSample(
                point.point_id,
                elapsed,
                positions,
                contact,
                position_error,
                angular_error,
                singular,
            )
        )
        previous = positions
    issues.extend(_singularity_issues(samples))
    issues.extend(_motion_limit_issues(samples, profile))
    result = MachineAxisTrajectory(
        f"{toolpath.toolpath_id}-xyzac-v1",
        profile.profile_id,
        toolpath.toolpath_id,
        tuple(samples),
        tuple(issues),
        float(tool_length_mm),
    )
    return _maybe_mitigate(
        toolpath, result, profile, singularity_mitigation,
        tool_length_mm, fixed_axis, T_workpiece_from_build,
    )


def _maybe_mitigate(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    profile: MachineProfile,
    config: Any | None,
    tool_length_mm: float,
    fixed_axis: Vector3,
    T_workpiece_from_build: RigidTransform | None,
) -> MachineAxisTrajectory:
    if config is None or not config.enabled:
        return trajectory
    from .singularity import apply_singularity_mitigation

    return apply_singularity_mitigation(
        toolpath, trajectory, profile, config,
        tool_length_mm=tool_length_mm,
        fixed_machine_nozzle_axis=fixed_axis,
        T_workpiece_from_build=T_workpiece_from_build,
    )


def _trajectory_checkpoint(checkpoint: Callable[[], None] | None, point_index: int) -> None:
    if checkpoint is not None and point_index % 64 == 0:
        checkpoint()


def _rodrigues_batch(
    axis: Vector3,
    center: Vector3,
    angles: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized 3D rotation matrices R (N, 3, 3) and translations t (N, 3) about an axis & center."""
    ux, uy, uz = axis
    norm = math.sqrt(ux * ux + uy * uy + uz * uz)
    ux, uy, uz = ux / norm, uy / norm, uz / norm
    c = np.cos(angles)
    s = np.sin(angles)
    omc = 1.0 - c
    n = angles.shape[0]
    R = np.empty((n, 3, 3), dtype=np.float64)
    R[:, 0, 0] = c + ux * ux * omc
    R[:, 0, 1] = ux * uy * omc - uz * s
    R[:, 0, 2] = ux * uz * omc + uy * s
    R[:, 1, 0] = uy * ux * omc + uz * s
    R[:, 1, 1] = c + uy * uy * omc
    R[:, 1, 2] = uy * uz * omc - ux * s
    R[:, 2, 0] = uz * ux * omc - uy * s
    R[:, 2, 1] = uz * uy * omc + ux * s
    R[:, 2, 2] = c + uz * uz * omc
    cx, cy, cz = center
    if cx == 0.0 and cy == 0.0 and cz == 0.0:
        t = np.zeros((n, 3), dtype=np.float64)
    else:
        c_vec = np.array([cx, cy, cz], dtype=np.float64)
        t = c_vec - np.einsum("nij,j->ni", R, c_vec)
    return R, t


def _compose_rt_const_left(M: np.ndarray, R: np.ndarray, t: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    Rm = M[:3, :3]
    tm = M[:3, 3]
    return np.einsum("ij,njk->nik", Rm, R), np.einsum("ij,nj->ni", Rm, t) + tm


def _compose_rt_const_right(R: np.ndarray, t: np.ndarray, M: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    Rm = M[:3, :3]
    tm = M[:3, 3]
    return np.einsum("nij,jk->nik", R, Rm), np.einsum("nij,j->ni", R, tm) + t


def _compose_rt_batch(
    R1: np.ndarray, t1: np.ndarray, R2: np.ndarray, t2: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    return np.einsum("nij,njk->nik", R1, R2), np.einsum("nij,nj->ni", R1, t2) + t1


def _build_fast_workpiece_ac_evaluator(
    profile: MachineProfile,
) -> Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]] | None:
    """Build a self-verified vectorized (A, C) -> (R_wp, t_wp) evaluator for the workpiece chain."""
    if profile.workpiece_link_id is None:
        return None
    by_child = {joint.child_link_id: joint for joint in profile.joints}
    chain: list[JointSpec] = []
    cursor = profile.workpiece_link_id
    visited: set[str] = set()
    while cursor in by_child:
        if cursor in visited:
            return None
        visited.add(cursor)
        joint = by_child[cursor]
        chain.append(joint)
        cursor = joint.parent_link_id
    chain.reverse()
    if not chain:
        return None
    for joint in chain:
        if joint.joint_id in {"A", "C"}:
            if joint.joint_type != "rotary":
                return None
        elif joint.joint_type not in {"linear", "rotary"}:
            return None

    def _eval(a_vals: np.ndarray, c_vals: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        n = a_vals.shape[0]
        R = np.broadcast_to(np.eye(3, dtype=np.float64), (n, 3, 3)).copy()
        t = np.zeros((n, 3), dtype=np.float64)
        for joint in chain:
            zero_tf = joint.T_parent_from_child_zero
            zero_m = (
                np.eye(4, dtype=np.float64)
                if zero_tf is None
                else np.asarray(zero_tf.matrix, dtype=np.float64)
            )
            if joint.joint_id == "A":
                Rj, tj = _rodrigues_batch(joint.axis_direction, joint.rotation_center_mm, a_vals + joint.zero_offset)
                R, t = _compose_rt_batch(R, t, Rj, tj)
                R, t = _compose_rt_const_right(R, t, zero_m)
            elif joint.joint_id == "C":
                Rj, tj = _rodrigues_batch(joint.axis_direction, joint.rotation_center_mm, c_vals + joint.zero_offset)
                R, t = _compose_rt_batch(R, t, Rj, tj)
                R, t = _compose_rt_const_right(R, t, zero_m)
            else:
                local_m = np.asarray(joint.local_transform(0.0).matrix, dtype=np.float64)
                R, t = _compose_rt_const_right(R, t, local_m)
        return R, t

    # Self-verify against exact MachineProfile.link_transform on 3 probe poses.
    a_axis = profile.joint_map["A"]
    c_axis = profile.joint_map["C"]
    probes = [(0.0, 0.0)]
    for da, dc in ((0.35, -0.65), (-0.25, 0.95)):
        if _within(a_axis, da) and _within(c_axis, dc):
            probes.append((da, dc))
    a_probe = np.array([p[0] for p in probes], dtype=np.float64)
    c_probe = np.array([p[1] for p in probes], dtype=np.float64)
    try:
        R_p, t_p = _eval(a_probe, c_probe)
        for idx, (pa, pc) in enumerate(probes):
            exact = np.asarray(
                profile.link_transform(profile.workpiece_link_id, {"A": pa, "C": pc}).matrix,
                dtype=np.float64,
            )
            if (
                float(np.max(np.abs(R_p[idx] - exact[:3, :3]))) > 1.0e-9
                or float(np.max(np.abs(t_p[idx] - exact[:3, 3]))) > 1.0e-9
            ):
                return None
    except Exception:
        return None
    return _eval


def _fast_tool_mount_coeffs(
    profile: MachineProfile,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Return (base_3, M_3x3) such that mount = base + [X, Y, Z] @ M.T, or None."""
    if profile.tool_link_id is None:
        return None
    zero = {joint.joint_id: 0.0 for joint in profile.joints}
    try:
        base = np.asarray(profile.forward_kinematics(zero)[profile.tool_link_id].translation, dtype=np.float64)
        cols = []
        for axis in ("X", "Y", "Z"):
            probe = dict(zero)
            probe[axis] = 1.0
            moved = np.asarray(profile.forward_kinematics(probe)[profile.tool_link_id].translation, dtype=np.float64)
            cols.append(moved - base)
        M = np.column_stack(cols)
        combined = {**zero, "X": 2.0, "Y": 3.0, "Z": 4.0}
        actual = np.asarray(profile.forward_kinematics(combined)[profile.tool_link_id].translation, dtype=np.float64)
    except (ValueError, KeyError):
        return None
    expected = base + M @ np.array([2.0, 3.0, 4.0], dtype=np.float64)
    if float(np.linalg.norm(actual - expected)) > 1.0e-9:
        return None
    return base, M


def _try_solve_xyzac_vectorized(
    toolpath: GeneratedToolpath,
    profile: MachineProfile,
    axes: dict[str, JointSpec],
    *,
    tool_length_mm: float,
    fixed_axis: Vector3,
    T_workpiece_from_build: RigidTransform | None,
    checkpoint: Callable[[], None] | None,
    preferred_joint_positions: tuple[Mapping[str, float], ...] | None,
) -> MachineAxisTrajectory | None:
    """Vectorized NumPy XYZAC IK+FK solver; falls back cleanly to scalar path on exotic machines."""
    wp_eval = _build_fast_workpiece_ac_evaluator(profile)
    tool_coeffs = _fast_tool_mount_coeffs(profile)
    if wp_eval is None or tool_coeffs is None:
        return None
    points = toolpath.points
    n = len(points)
    if checkpoint is not None:
        checkpoint()

    # 1. Extract positions & nozzle axes into contiguous float64 arrays
    pos = np.empty((n, 3), dtype=np.float64)
    nax = np.empty((n, 3), dtype=np.float64)
    feeds = np.empty(n, dtype=np.float64)
    for i, pt in enumerate(points):
        pos[i] = pt.position
        nax[i] = pt.nozzle_axis
        feeds[i] = pt.feedrate_mm_min or 60.0

    if T_workpiece_from_build is not None:
        m = np.asarray(T_workpiece_from_build.matrix, dtype=np.float64)
        if float(np.max(np.abs(m - np.eye(4)))) > 1.0e-12:
            R_wb = m[:3, :3]
            t_wb = m[:3, 3]
            pos[:, :] = pos @ R_wb.T + t_wb
            nax[:, :] = nax @ R_wb.T

    # Normalize nozzle axes
    nax_norm = np.linalg.norm(nax, axis=1)
    if bool(np.any(nax_norm <= 1.0e-12)):
        raise ValueError("zero-length vector")
    nax /= nax_norm[:, None]

    # 2. Analytic rotary solve (A, C) with exact limit checking and continuous C unwrapping
    a_axis = axes["A"]
    c_axis = axes["C"]
    eps = 1.0e-12
    a_off = a_axis.zero_offset
    a_lo = -math.inf if a_axis.soft_limit_min is None else a_axis.soft_limit_min - eps
    a_hi = math.inf if a_axis.soft_limit_max is None else a_axis.soft_limit_max + eps
    c_off = c_axis.zero_offset
    c_lo = -math.inf if c_axis.soft_limit_min is None else c_axis.soft_limit_min - eps
    c_hi = math.inf if c_axis.soft_limit_max is None else c_axis.soft_limit_max + eps
    c_eq_lo = -2.0 * math.pi if c_axis.soft_limit_min is None else c_axis.soft_limit_min
    c_eq_hi = 2.0 * math.pi if c_axis.soft_limit_max is None else c_axis.soft_limit_max
    two_pi = 2.0 * math.pi

    qx = nax[:, 0]
    qy = nax[:, 1]
    qz = nax[:, 2]
    radial = np.hypot(qx, qy)
    singular_mask = radial <= 1.0e-8
    angles = np.arccos(np.clip(-qz, -1.0, 1.0))
    c_pos = np.arctan2(-qx, -qy)
    c_neg = np.arctan2(qx, qy)

    a_arr = np.empty(n, dtype=np.float64)
    c_arr = np.empty(n, dtype=np.float64)

    prev_a = 0.0
    prev_c = 0.0
    has_prev = False
    has_pref = preferred_joint_positions is not None
    singular_list = singular_mask.tolist()
    qz_list = qz.tolist()
    ang_list = angles.tolist()
    cpos_list = c_pos.tolist()
    cneg_list = c_neg.tolist()

    for i in range(n):
        if checkpoint is not None and (i & 8191) == 0:
            checkpoint()
        if singular_list[i]:
            if qz_list[i] > 0.0:
                raise XYZACInverseKinematicsError("xyzac.orientation_unreachable", points[i].point_id)
            if has_pref:
                cv = float(preferred_joint_positions[i]["C"])  # type: ignore[index]
            else:
                cv = prev_c if has_prev else 0.0
            eff_c = cv + c_off
            if not math.isfinite(eff_c) or eff_c < c_lo or eff_c > c_hi:
                raise XYZACInverseKinematicsError("xyzac.axis_limit", points[i].point_id, "C")
            a_arr[i] = 0.0
            c_arr[i] = cv
            prev_a = 0.0
            prev_c = cv
            has_prev = True
            continue

        if has_pref:
            pref_i = preferred_joint_positions[i]  # type: ignore[index]
            seed_a = float(pref_i["A"])
            seed_c = float(pref_i["C"])
        elif has_prev:
            seed_a = prev_a
            seed_c = prev_c
        else:
            seed_a = 0.0
            seed_c = 0.0

        ang = ang_list[i]
        best_cost = math.inf
        best_a = 0.0
        best_c = 0.0
        found = False
        for a_cand, base_c in ((ang, cpos_list[i]), (-ang, cneg_list[i])):
            eff_a = a_cand + a_off
            if eff_a < a_lo or eff_a > a_hi:
                continue
            da = abs(a_cand - seed_a)
            # Pick nearest turn to seed_c within C limits (same set as _angle_equivalents)
            k_min = math.floor((c_eq_lo - base_c) / two_pi) - 1
            k_max = math.ceil((c_eq_hi - base_c) / two_pi) + 1
            # Nearest integer turn to seed_c
            k_near = round((seed_c - base_c) / two_pi)
            k_candidates: tuple[int, ...]
            if k_min <= k_near <= k_max:
                k_candidates = (k_near, k_near - 1, k_near + 1)
            else:
                k_candidates = (k_min, k_max)
            local_found = False
            for k in k_candidates:
                if k < k_min or k > k_max:
                    continue
                cv = base_c + k * two_pi
                eff_c = cv + c_off
                if c_lo <= eff_c <= c_hi:
                    cost = da + abs(cv - seed_c)
                    if cost < best_cost:
                        best_cost = cost
                        best_a = a_cand
                        best_c = cv
                        found = True
                    local_found = True
            if not local_found:
                for k in range(k_min, k_max + 1):
                    cv = base_c + k * two_pi
                    eff_c = cv + c_off
                    if c_lo <= eff_c <= c_hi:
                        cost = da + abs(cv - seed_c)
                        if cost < best_cost:
                            best_cost = cost
                            best_a = a_cand
                            best_c = cv
                            found = True
        if not found:
            raise XYZACInverseKinematicsError("xyzac.orientation_unreachable", points[i].point_id)
        a_arr[i] = best_a
        c_arr[i] = best_c
        prev_a = best_a
        prev_c = best_c
        has_prev = True

    if checkpoint is not None:
        checkpoint()

    # 3. Vectorized workpiece FK + linear axis solve (X, Y, Z)
    R_wp, t_wp = wp_eval(a_arr, c_arr)
    contact = np.einsum("nij,nj->ni", R_wp, pos) + t_wp
    # fixed_axis = (0, 0, -1), so mount = contact - fixed_axis * tool_length = contact + (0, 0, tool_length)
    fx, fy, fz = fixed_axis
    mount = contact.copy()
    mount[:, 0] -= fx * tool_length_mm
    mount[:, 1] -= fy * tool_length_mm
    mount[:, 2] -= fz * tool_length_mm

    # Check linear soft limits
    for idx_axis, name in enumerate(("X", "Y", "Z")):
        j = axes[name]
        eff = mount[:, idx_axis] + j.zero_offset
        if not bool(np.all(np.isfinite(eff))):
            bad = int(np.flatnonzero(~np.isfinite(eff))[0])
            raise XYZACInverseKinematicsError("xyzac.axis_limit", points[bad].point_id, name)
        if j.soft_limit_min is not None:
            bad_mask = eff < j.soft_limit_min - eps
            if bool(np.any(bad_mask)):
                bad = int(np.flatnonzero(bad_mask)[0])
                raise XYZACInverseKinematicsError("xyzac.axis_limit", points[bad].point_id, name)
        if j.soft_limit_max is not None:
            bad_mask = eff > j.soft_limit_max + eps
            if bool(np.any(bad_mask)):
                bad = int(np.flatnonzero(bad_mask)[0])
                raise XYZACInverseKinematicsError("xyzac.axis_limit", points[bad].point_id, name)

    # 4. Vectorized FK round-trip verification
    base_tool, M_tool = tool_coeffs
    fk_mount = mount @ M_tool.T + base_tool
    fk_tip = fk_mount.copy()
    fk_tip[:, 0] += fx * tool_length_mm
    fk_tip[:, 1] += fy * tool_length_mm
    fk_tip[:, 2] += fz * tool_length_mm
    # inv(R_wp, t_wp)(p) = R_wp.T @ (p - t_wp)
    reconstructed = np.einsum("nji,nj->ni", R_wp, fk_tip - t_wp)
    pos_err = np.linalg.norm(reconstructed - pos, axis=1)
    # inv_rot @ fixed_axis = R_wp.T @ fixed_axis
    rec_axis = np.einsum("nji,j->ni", R_wp, np.array([fx, fy, fz], dtype=np.float64))
    rec_axis_norm = np.linalg.norm(rec_axis, axis=1)
    rec_axis /= rec_axis_norm[:, None]
    dots = np.clip(np.einsum("ni,ni->n", rec_axis, nax), -1.0, 1.0)
    ang_err = np.arccos(dots)

    bad_fk = (pos_err > _POSITION_TOLERANCE_MM) | (ang_err > _ORIENTATION_TOLERANCE_RAD)
    if bool(np.any(bad_fk)):
        bad = int(np.flatnonzero(bad_fk)[0])
        _require_fk_round_trip(points[bad].point_id, float(pos_err[bad]), float(ang_err[bad]))

    # 5. Vectorized timestamps
    times = np.zeros(n, dtype=np.float64)
    if n > 1:
        dists = np.linalg.norm(mount[1:] - mount[:-1], axis=1)
        durs = np.maximum(dists / feeds[1:] * 60.0, 1.0e-6)
        times[1:] = np.cumsum(durs)

    if checkpoint is not None:
        checkpoint()

    # 6. Vectorized motion-limit issues
    issues: list[ValidationIssue] = []
    # Singularity spans
    if bool(np.any(singular_mask)):
        start_idx: int | None = None
        for idx in range(n + 1):
            is_s = idx < n and singular_list[idx]
            if is_s and start_idx is None:
                start_idx = idx
            elif not is_s and start_idx is not None:
                c_slice = c_arr[start_idx:idx]
                issues.append(
                    ValidationIssue(
                        "xyzac.rotary_singularity",
                        IssueSeverity.WARNING,
                        points[start_idx].point_id,
                        {
                            "point_count": idx - start_idx,
                            "first_point_id": points[start_idx].point_id,
                            "last_point_id": points[idx - 1].point_id,
                            "retained_c_min_rad": float(c_slice.min()),
                            "retained_c_max_rad": float(c_slice.max()),
                        },
                    )
                )
                start_idx = None

    issues.extend(
        _motion_limit_issues_arrays(
            times,
            {"X": mount[:, 0], "Y": mount[:, 1], "Z": mount[:, 2], "A": a_arr, "C": c_arr},
            profile,
        )
    )

    # 7. Fast sample packing
    x_list = mount[:, 0].tolist()
    y_list = mount[:, 1].tolist()
    z_list = mount[:, 2].tolist()
    a_list = a_arr.tolist()
    c_list = c_arr.tolist()
    cx_list = contact[:, 0].tolist()
    cy_list = contact[:, 1].tolist()
    cz_list = contact[:, 2].tolist()
    t_list = times.tolist()
    pe_list = pos_err.tolist()
    ae_list = ang_err.tolist()
    fast_sample = MachineAxisSample._fast_create
    samples = tuple(
        fast_sample(
            points[i].point_id,
            t_list[i],
            {"X": x_list[i], "Y": y_list[i], "Z": z_list[i], "A": a_list[i], "C": c_list[i]},
            (cx_list[i], cy_list[i], cz_list[i]),
            pe_list[i],
            ae_list[i],
            singular_list[i],
        )
        for i in range(n)
    )
    return MachineAxisTrajectory._fast_create(
        f"{toolpath.toolpath_id}-xyzac-v1",
        profile.profile_id,
        toolpath.toolpath_id,
        samples,
        tuple(issues),
        float(tool_length_mm),
    )


def _motion_limit_issues_arrays(
    times: np.ndarray,
    axis_arrays: Mapping[str, np.ndarray],
    profile: MachineProfile,
) -> list[ValidationIssue]:
    n = times.shape[0]
    if n < 2:
        return []
    dt = times[1:] - times[:-1]
    vel_issues: list[tuple[int, ValidationIssue]] = []
    acc_issues: list[tuple[int, ValidationIssue]] = []
    boundary_issues: list[ValidationIssue] = []
    joint_map = profile.joint_map
    vel_map: dict[str, np.ndarray] = {}
    for name, arr in axis_arrays.items():
        j = joint_map[name]
        if j.max_velocity is None and j.max_acceleration is None:
            continue
        vel = (arr[1:] - arr[:-1]) / dt
        vel_map[name] = vel
        if j.max_velocity is not None:
            bad = np.flatnonzero(np.abs(vel) > j.max_velocity + 1.0e-9)
            for idx in bad.tolist():
                vel_issues.append((idx, _limit_issue("velocity", name, idx + 1, float(vel[idx]), j.max_velocity)))
    if n >= 3:
        dt2 = (times[2:] - times[:-2]) * 0.5
        for name, vel in vel_map.items():
            limit = joint_map[name].max_acceleration
            if limit is None:
                continue
            acc = (vel[1:] - vel[:-1]) / dt2
            bad = np.flatnonzero(np.abs(acc) > limit + 1.0e-9)
            for idx in bad.tolist():
                acc_issues.append((idx, _limit_issue("acceleration", name, idx + 1, float(acc[idx]), limit)))
    start_dt = float(dt[0])
    end_dt = float(dt[-1])
    for boundary, v_idx, dur, s_idx in (("start", 0, start_dt, 1), ("end", -1, end_dt, n - 1)):
        for name, vel in vel_map.items():
            limit = joint_map[name].max_acceleration
            if limit is None:
                continue
            speed = float(vel[v_idx])
            val = speed / dur if boundary == "start" else -speed / dur
            if abs(val) > limit + 1.0e-9:
                issue = _limit_issue("acceleration", name, s_idx, val, limit)
                boundary_issues.append(
                    replace(
                        issue,
                        context=MappingProxyType(dict(issue.context) | {"boundary": boundary}),
                    )
                )
    vel_issues.sort(key=lambda item: item[0])
    acc_issues.sort(key=lambda item: item[0])
    return [item[1] for item in vel_issues] + [item[1] for item in acc_issues] + boundary_issues


def _singularity_issues(samples) -> tuple[ValidationIssue, ...]:
    """Summarise contiguous singular spans instead of emitting one issue per point."""

    result = []
    start = None
    for index in range(len(samples) + 1):
        singular = index < len(samples) and samples[index].singular
        if singular and start is None:
            start = index
        if not singular and start is not None:
            group = samples[start:index]
            retained = [sample.joint_positions["C"] for sample in group]
            result.append(
                ValidationIssue(
                    "xyzac.rotary_singularity",
                    IssueSeverity.WARNING,
                    group[0].source_point_id,
                    {
                        "point_count": len(group),
                        "first_point_id": group[0].source_point_id,
                        "last_point_id": group[-1].source_point_id,
                        "retained_c_min_rad": min(retained),
                        "retained_c_max_rad": max(retained),
                    },
                )
            )
            start = None
    return tuple(result)


def _require_fk_round_trip(point_id: str, position_error: float, angular_error: float) -> None:
    if position_error > _POSITION_TOLERANCE_MM or angular_error > _ORIENTATION_TOLERANCE_RAD:
        raise XYZACInverseKinematicsError(
            "xyzac.fk_round_trip_failed", point_id, f"{position_error}, {angular_error}"
        )


def _transform_toolpath_point(
    point: ToolpathPoint,
    transform: RigidTransform | None,
) -> ToolpathPoint:
    if transform is None:
        return point
    return replace(
        point,
        position=transform.transform_point(point.position),
        tangent=transform.transform_vector(point.tangent),
        nozzle_axis=transform.transform_vector(point.nozzle_axis),
        surface_normal=(
            None
            if point.surface_normal is None
            else transform.transform_vector(point.surface_normal)
        ),
    )


def _xyzac_axes(profile: MachineProfile) -> dict[str, JointSpec]:
    profile.validate()
    axes = profile.joint_map
    required = {"X": "linear", "Y": "linear", "Z": "linear", "A": "rotary", "C": "rotary"}
    if any(name not in axes or axes[name].joint_type != kind for name, kind in required.items()):
        raise ValueError("profile does not provide the required XYZAC axes")
    if axes["A"].motion_side != "workpiece" or axes["C"].motion_side != "workpiece":
        raise ValueError("A and C must be workpiece-side axes")
    if profile.workpiece_link_id is None:
        raise ValueError("profile requires a workpiece endpoint")
    return {name: axes[name] for name in required}


def _solve_rotary(
    point: ToolpathPoint,
    a_axis: JointSpec,
    c_axis: JointSpec,
    fixed_axis: Vector3,
    previous: Mapping[str, float] | None,
    *,
    preferred_c: float | None = None,
    preferred_positions: Mapping[str, float] | None = None,
) -> tuple[dict[str, float], bool]:
    if math.dist(fixed_axis, (0.0, 0.0, -1.0)) > 1.0e-9:
        raise ValueError("the analytic XYZAC solver requires fixed machine nozzle axis (0,0,-1)")
    qx, qy, qz = _unit(point.nozzle_axis)
    radial = math.hypot(qx, qy)
    if radial <= 1.0e-8:
        return _singular_rotary(point, c_axis, qz, previous, preferred_positions)
    angle = math.acos(max(-1.0, min(1.0, -qz)))
    candidates = (
        (angle, math.atan2(-qx, -qy)),
        (-angle, math.atan2(qx, qy)),
    )
    feasible: list[tuple[float, float]] = []
    for a_value, base_c in candidates:
        if not _within(a_axis, a_value):
            continue
        feasible.extend(
            (a_value, c_value)
            for c_value in _angle_equivalents(base_c, c_axis)
            if _within(c_axis, c_value)
        )
    if not feasible:
        raise XYZACInverseKinematicsError("xyzac.orientation_unreachable", point.point_id)
    seed_a, seed_c = _rotary_seed(previous, preferred_c, preferred_positions)
    a_value, c_value = min(
        feasible,
        key=lambda item: abs(item[0] - seed_a) + abs(item[1] - seed_c),
    )
    return {"A": a_value, "C": c_value}, False


def _singular_rotary(point: ToolpathPoint, c_axis: JointSpec, qz: float,
                     previous: Mapping[str, float] | None,
                     preferred: Mapping[str, float] | None
                     ) -> tuple[dict[str, float], bool]:
    if qz > 0.0:
        raise XYZACInverseKinematicsError("xyzac.orientation_unreachable", point.point_id)
    c_value = (preferred["C"] if preferred is not None
               else 0.0 if previous is None else previous["C"])
    if not _within(c_axis, c_value):
        raise XYZACInverseKinematicsError("xyzac.axis_limit", point.point_id, "C")
    return {"A": 0.0, "C": c_value}, True


def _rotary_seed(previous: Mapping[str, float] | None, preferred_c: float | None,
                 preferred: Mapping[str, float] | None) -> tuple[float, float]:
    if preferred is not None:
        return preferred["A"], preferred["C"]
    seed_a = 0.0 if previous is None else previous["A"]
    seed_c = ((0.0 if previous is None else previous["C"])
              if preferred_c is None else float(preferred_c))
    return seed_a, seed_c


def _solve_linear(
    point: ToolpathPoint,
    profile: MachineProfile,
    rotary: Mapping[str, float],
    fixed_axis: Vector3,
    tool_length_mm: float,
    workpiece_cache: dict[tuple[float, float], tuple[RigidTransform, RigidTransform]] | None = None,
) -> tuple[dict[str, float], Vector3, RigidTransform]:
    assert profile.workpiece_link_id is not None
    transform, inverse = _cached_workpiece_transform(
        profile, rotary, {} if workpiece_cache is None else workpiece_cache
    )
    contact = transform.transform_point(point.position)
    mount = _subtract(contact, _scale(fixed_axis, float(tool_length_mm)))
    positions = {"X": mount[0], "Y": mount[1], "Z": mount[2], **rotary}
    for name, value in positions.items():
        axis = profile.joint_map[name]
        try:
            axis.effective_position(value)
        except ValueError as exc:
            raise XYZACInverseKinematicsError("xyzac.axis_limit", point.point_id, name) from exc
    return positions, contact, inverse


def _cached_workpiece_transform(profile, rotary, cache):
    key = (rotary["A"], rotary["C"])
    if key not in cache:
        if len(cache) >= 256:
            cache.clear()
        transform = profile.link_transform(profile.workpiece_link_id, rotary)
        cache[key] = (transform, transform.inverse())
    return cache[key]


def _fast_tool_mount_fn(
    profile: MachineProfile,
) -> Callable[[Mapping[str, float]], Vector3] | None:
    """Precompute O(1) linear tool-mount FK when X/Y/Z are pure orthogonal tool axes.
    当 X/Y/Z 为标准刀具侧线性轴时预计算 O(1) 正解函数，消除长路径每点重复矩阵校验。
    """
    if profile.tool_link_id is None:
        return None
    zero = {joint.joint_id: 0.0 for joint in profile.joints}
    try:
        base = profile.forward_kinematics(zero)[profile.tool_link_id].translation
        axes_vec = {}
        for axis in ("X", "Y", "Z"):
            probe = dict(zero)
            probe[axis] = 1.0
            moved = profile.forward_kinematics(probe)[profile.tool_link_id].translation
            axes_vec[axis] = _subtract(moved, base)
        combined = {**zero, "X": 2.0, "Y": 3.0, "Z": 4.0}
        actual = profile.forward_kinematics(combined)[profile.tool_link_id].translation
    except (ValueError, KeyError):
        return None
    expected = (
        base[0] + 2.0 * axes_vec["X"][0] + 3.0 * axes_vec["Y"][0] + 4.0 * axes_vec["Z"][0],
        base[1] + 2.0 * axes_vec["X"][1] + 3.0 * axes_vec["Y"][1] + 4.0 * axes_vec["Z"][1],
        base[2] + 2.0 * axes_vec["X"][2] + 3.0 * axes_vec["Y"][2] + 4.0 * axes_vec["Z"][2],
    )
    if math.dist(actual, expected) > 1.0e-9:
        return None
    bx, by, bz = base
    xx, xy, xz = axes_vec["X"]
    yx, yy, yz = axes_vec["Y"]
    zx, zy, zz = axes_vec["Z"]

    def mount(pos: Mapping[str, float]) -> Vector3:
        x, y, z = pos["X"], pos["Y"], pos["Z"]
        return (
            bx + x * xx + y * yx + z * zx,
            by + x * xy + y * yy + z * zy,
            bz + x * xz + y * yz + z * zz,
        )

    return mount


def _fk_reconstruct(
    point: ToolpathPoint,
    profile: MachineProfile,
    positions: Mapping[str, float],
    fixed_axis: Vector3,
    tool_length_mm: float,
    *,
    workpiece_inverse: RigidTransform | None = None,
    fast_tool: Callable[[Mapping[str, float]], Vector3] | None = None,
) -> tuple[Vector3, float]:
    assert profile.tool_link_id is not None and profile.workpiece_link_id is not None
    if workpiece_inverse is not None and fast_tool is not None:
        mount = fast_tool(positions)
        inv = workpiece_inverse
    else:
        transforms = profile.forward_kinematics(positions)
        mount = transforms[profile.tool_link_id].translation
        inv = transforms[profile.workpiece_link_id].inverse()
    tip = _add(mount, _scale(fixed_axis, float(tool_length_mm)))
    reconstructed = inv.transform_point(tip)
    reconstructed_axis = inv.transform_vector(fixed_axis)
    angular_error = math.acos(
        max(-1.0, min(1.0, _dot(_unit(reconstructed_axis), _unit(point.nozzle_axis))))
    )
    return reconstructed, angular_error


def _requested_duration(
    point: ToolpathPoint,
    positions: Mapping[str, float],
    previous: Mapping[str, float],
) -> float:
    distance = math.dist(
        (positions["X"], positions["Y"], positions["Z"]),
        (previous["X"], previous["Y"], previous["Z"]),
    )
    feed = point.feedrate_mm_min or 60.0
    return max(distance / feed * 60.0, 1.0e-6)


def _motion_limit_issues(
    samples: list[MachineAxisSample], profile: MachineProfile
) -> list[ValidationIssue]:
    if len(samples) >= 256:
        names = tuple(samples[0].joint_positions.keys())
        times = np.fromiter((s.time_s for s in samples), dtype=np.float64, count=len(samples))
        arrays = {
            name: np.fromiter(
                (s.joint_positions[name] for s in samples), dtype=np.float64, count=len(samples)
            )
            for name in names
        }
        return _motion_limit_issues_arrays(times, arrays, profile)
    issues: list[ValidationIssue] = []
    velocities: list[dict[str, float]] = []
    for index, (left, right) in enumerate(zip(samples, samples[1:])):
        duration = right.time_s - left.time_s
        velocity = {
            name: (right.joint_positions[name] - left.joint_positions[name]) / duration
            for name in left.joint_positions
        }
        velocities.append(velocity)
        for name, value in velocity.items():
            limit = profile.joint_map[name].max_velocity
            if limit is not None and abs(value) > limit + 1.0e-9:
                issues.append(_limit_issue("velocity", name, index + 1, value, limit))
    for index, (left_velocity, right_velocity) in enumerate(zip(velocities, velocities[1:])):
        duration = (samples[index + 2].time_s - samples[index].time_s) * 0.5
        for name in left_velocity:
            value = (right_velocity[name] - left_velocity[name]) / duration
            limit = profile.joint_map[name].max_acceleration
            if limit is not None and abs(value) > limit + 1.0e-9:
                issues.append(_limit_issue("acceleration", name, index + 1, value, limit))
    if velocities:
        start_duration = samples[1].time_s - samples[0].time_s
        end_duration = samples[-1].time_s - samples[-2].time_s
        for boundary, velocity, duration, sample_index in (
            ("start", velocities[0], start_duration, 1),
            ("end", velocities[-1], end_duration, len(samples) - 1),
        ):
            for name, speed in velocity.items():
                value = speed / duration if boundary == "start" else -speed / duration
                limit = profile.joint_map[name].max_acceleration
                if limit is not None and abs(value) > limit + 1.0e-9:
                    issue = _limit_issue("acceleration", name, sample_index, value, limit)
                    issues.append(
                        replace(
                            issue,
                            context=MappingProxyType(dict(issue.context) | {"boundary": boundary}),
                        )
                    )
    return issues


def _limit_issue(kind: str, axis: str, index: int, value: float, limit: float) -> ValidationIssue:
    return ValidationIssue(
        f"xyzac.{kind}_limit_exceeded",
        IssueSeverity.ERROR,
        f"sample-{index}",
        {"axis": axis, "value": value, "limit": limit},
    )


def _angle_equivalents(value: float, axis: JointSpec) -> tuple[float, ...]:
    low = -2.0 * math.pi if axis.soft_limit_min is None else axis.soft_limit_min
    high = 2.0 * math.pi if axis.soft_limit_max is None else axis.soft_limit_max
    minimum = math.floor((low - value) / (2.0 * math.pi)) - 1
    maximum = math.ceil((high - value) / (2.0 * math.pi)) + 1
    return tuple(value + turn * 2.0 * math.pi for turn in range(minimum, maximum + 1))


def _within(axis: JointSpec, value: float) -> bool:
    try:
        axis.effective_position(value)
    except ValueError:
        return False
    return True


def _unit(value: Vector3) -> Vector3:
    length = math.sqrt(_dot(value, value))
    if length <= 1.0e-12:
        raise ValueError("zero-length vector")
    return _scale(value, 1.0 / length)


def _add(left: Vector3, right: Vector3) -> Vector3:
    return tuple(a + b for a, b in zip(left, right))  # type: ignore[return-value]


def _subtract(left: Vector3, right: Vector3) -> Vector3:
    return tuple(a - b for a, b in zip(left, right))  # type: ignore[return-value]


def _scale(value: Vector3, factor: float) -> Vector3:
    return tuple(item * factor for item in value)  # type: ignore[return-value]


def _dot(left: Vector3, right: Vector3) -> float:
    return sum(a * b for a, b in zip(left, right))


__all__ = [
    "MachineAxisSample",
    "MachineAxisTrajectory",
    "XYZACInverseKinematicsError",
    "solve_xyzac_trajectory",
    "retime_xyzac_trajectory",
]


def retime_xyzac_trajectory(
    trajectory: MachineAxisTrajectory, profile: MachineProfile,
) -> MachineAxisTrajectory:
    """Scale generated durations until velocity and acceleration limits pass."""

    samples = list(trajectory.samples)
    if len(samples) < 2:
        return trajectory
    durations = [max(right.time_s - left.time_s, 1.0e-6)
                 for left, right in zip(samples, samples[1:])]
    for index, (left, right) in enumerate(zip(samples, samples[1:])):
        for joint in profile.joints:
            delta = abs(right.joint_positions[joint.joint_id]
                        - left.joint_positions[joint.joint_id])
            if joint.max_velocity is not None:
                durations[index] = max(durations[index], 1.05 * delta / joint.max_velocity)
            if joint.max_acceleration is not None:
                durations[index] = max(durations[index],
                                       math.sqrt(4.2 * delta / joint.max_acceleration))
    retained = tuple(issue for issue in trajectory.issues
                     if issue.code not in {"xyzac.velocity_limit_exceeded",
                                           "xyzac.acceleration_limit_exceeded"})
    for _ in range(16):
        elapsed = samples[0].time_s
        retimed = [replace(samples[0], time_s=elapsed)]
        for sample, duration in zip(samples[1:], durations):
            elapsed += duration
            retimed.append(replace(sample, time_s=elapsed))
        dynamic = tuple(_motion_limit_issues(retimed, profile))
        if not dynamic:
            return replace(trajectory, samples=tuple(retimed), issues=retained)
        durations = [value * 2 for value in durations]
    return replace(trajectory, samples=tuple(retimed), issues=retained + dynamic)
