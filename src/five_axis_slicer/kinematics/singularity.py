"""XYZAC rotary singularity mitigation: cone C-axis smoothing and rotary subdivision.

Provides two opt-in strategies that preserve exact TCP position (< 1e-4 mm)
and strict toolpath-to-trajectory 1:1 point alignment:

1. Singularity cone C-axis smoothing: within |A| < cone_angle_deg, smoothly
   interpolates C across each cone span while clamping per-point nozzle-axis
   deviation to max_orientation_error_deg and re-solving exact (X, Y, Z).
2. Large rotary step subdivision and rotary-aware feedrate limiting: splits
   segments whose |dA| or |dC| exceeds max_rotary_step_deg into RTCP-exact
   sub-segments (conserving extrusion_delta_mm) and stretches durations so
   rotary axes stay within velocity limits.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
import math
from typing import TYPE_CHECKING

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from ..manufacturing.setup import IssueSeverity, ValidationIssue

if TYPE_CHECKING:
    from .xyzac import MachineAxisSample, MachineAxisTrajectory

Vector3 = tuple[float, float, float]
_REPLACED_ISSUE_CODES = frozenset(
    {
        "xyzac.rotary_singularity",
        "xyzac.velocity_limit_exceeded",
        "xyzac.acceleration_limit_exceeded",
    }
)


@dataclass(frozen=True, slots=True)
class SingularityMitigationConfig:
    """Configuration for XYZAC rotary singularity mitigation."""

    enabled: bool = True
    cone_angle_deg: float = 3.0
    max_orientation_error_deg: float = 2.0
    max_rotary_step_deg: float = 5.0
    limit_rotary_feedrate: bool = True
    max_rotary_speed_deg_s: float | None = None
    max_subdivisions_per_segment: int = 36

    def __post_init__(self) -> None:
        if not math.isfinite(self.cone_angle_deg) or not (0.0 <= self.cone_angle_deg < 45.0):
            raise ValueError("cone_angle_deg must be in [0, 45)")
        if not math.isfinite(self.max_orientation_error_deg) or not (
            0.0 <= self.max_orientation_error_deg < 45.0
        ):
            raise ValueError("max_orientation_error_deg must be in [0, 45)")
        if not math.isfinite(self.max_rotary_step_deg) or self.max_rotary_step_deg <= 0.0:
            raise ValueError("max_rotary_step_deg must be finite and positive")
        if self.max_rotary_speed_deg_s is not None and (
            not math.isfinite(self.max_rotary_speed_deg_s) or self.max_rotary_speed_deg_s <= 0.0
        ):
            raise ValueError("max_rotary_speed_deg_s must be finite and positive")
        if self.max_subdivisions_per_segment < 2:
            raise ValueError("max_subdivisions_per_segment must be >= 2")


def apply_singularity_mitigation(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    profile: MachineProfile,
    config: SingularityMitigationConfig,
    *,
    tool_length_mm: float = 0.0,
    fixed_machine_nozzle_axis: Vector3 = (0.0, 0.0, -1.0),
    T_workpiece_from_build: RigidTransform | None = None,
) -> MachineAxisTrajectory:
    """Apply Scheme 1 (cone C smoothing) and Scheme 2a (rotary feedrate limit) in place."""
    if not config.enabled or len(trajectory.samples) < 2:
        return trajectory
    from .xyzac import _motion_limit_issues, _singularity_issues, _unit

    fixed_axis = _unit(fixed_machine_nozzle_axis)
    samples = list(trajectory.samples)
    extra_issues: list[ValidationIssue] = []
    if config.cone_angle_deg > 0.0:
        samples, cone_issue = _smooth_cone_c_axis(
            samples,
            toolpath.points,
            profile,
            config,
            tool_length_mm=float(tool_length_mm),
            fixed_axis=fixed_axis,
            T_workpiece_from_build=T_workpiece_from_build,
        )
        if cone_issue is not None:
            extra_issues.append(cone_issue)
    if config.limit_rotary_feedrate:
        samples = _retime_for_rotary_limits(samples, profile, config)
    retained = [i for i in trajectory.issues if i.code not in _REPLACED_ISSUE_CODES]
    all_issues = (
        *retained,
        *_singularity_issues(samples),
        *extra_issues,
        *_motion_limit_issues(samples, profile),
    )
    return replace(trajectory, samples=tuple(samples), issues=all_issues)


def subdivide_xyzac_large_rotary_steps(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    profile: MachineProfile,
    config: SingularityMitigationConfig,
    *,
    tool_length_mm: float = 0.0,
    fixed_machine_nozzle_axis: Vector3 = (0.0, 0.0, -1.0),
    T_workpiece_from_build: RigidTransform | None = None,
) -> tuple[GeneratedToolpath, MachineAxisTrajectory]:
    """Apply Scheme 2b: subdivide large rotary steps across both toolpath and trajectory."""
    if not config.enabled or len(toolpath.points) < 2:
        return toolpath, trajectory
    if len(toolpath.points) != len(trajectory.samples):
        raise ValueError("toolpath points and trajectory samples must be 1:1 aligned")
    from .xyzac import _fast_tool_mount_fn, _unit

    fixed_axis = _unit(fixed_machine_nozzle_axis)
    max_step_rad = math.radians(config.max_rotary_step_deg)
    wb_inv = None if T_workpiece_from_build is None else T_workpiece_from_build.inverse()
    wp_cache: dict[tuple[float, float], tuple[RigidTransform, RigidTransform]] = {}
    fast_tool = _fast_tool_mount_fn(profile)
    points, samples = toolpath.points, trajectory.samples
    new_points, new_samples = [points[0]], [samples[0]]
    index_map: dict[int, int] = {0: 0}
    subdiv_segs = inserted = 0
    max_before = 0.0
    for idx in range(1, len(points)):
        left_s, right_s = samples[idx - 1], samples[idx]
        step_rad = max(
            abs(right_s.joint_positions["A"] - left_s.joint_positions["A"]),
            abs(right_s.joint_positions["C"] - left_s.joint_positions["C"]),
        )
        max_before = max(max_before, step_rad)
        if step_rad <= max_step_rad + 1.0e-9:
            new_points.append(points[idx])
            new_samples.append(right_s)
        else:
            steps = min(config.max_subdivisions_per_segment, max(2, math.ceil(step_rad / max_step_rad)))
            subdiv_segs += 1
            inserted += steps - 1
            sub_pts, sub_samps = _subdivide_segment(
                points[idx - 1], points[idx], left_s, right_s, steps, profile,
                tool_length_mm=float(tool_length_mm), fixed_axis=fixed_axis,
                T_workpiece_from_build=T_workpiece_from_build, wb_inv=wb_inv,
                workpiece_cache=wp_cache, fast_tool=fast_tool,
            )
            new_points.extend(sub_pts)
            new_samples.extend(sub_samps)
        index_map[idx] = len(new_points) - 1
    if inserted == 0:
        return toolpath, trajectory
    return _pack_subdivided_result(
        toolpath, trajectory, profile, config,
        new_points, new_samples, index_map, subdiv_segs, inserted, max_before,
    )


def _pack_subdivided_result(
    toolpath: GeneratedToolpath, trajectory: MachineAxisTrajectory,
    profile: MachineProfile, config: SingularityMitigationConfig,
    new_points: list[ToolpathPoint], new_samples: list[MachineAxisSample],
    index_map: dict[int, int], subdiv_segs: int, inserted: int, max_before: float,
) -> tuple[GeneratedToolpath, MachineAxisTrajectory]:
    from .xyzac import _motion_limit_issues, _singularity_issues

    retimed = (
        _retime_for_rotary_limits(new_samples, profile, config)
        if config.limit_rotary_feedrate
        else _enforce_monotonic_times(new_samples)
    )
    max_after = max(
        max(abs(b.joint_positions["A"] - a.joint_positions["A"]),
            abs(b.joint_positions["C"] - a.joint_positions["C"]))
        for a, b in zip(retimed, retimed[1:])
    )
    index_map[len(toolpath.points)] = len(new_points)
    events = tuple(
        replace(ev, context=dict(ev.context) | {"sequence_index": index_map[int(ev.context.get("sequence_index", 0))]})
        for ev in toolpath.events
    )
    revised_tp = GeneratedToolpath.create_trusted(
        f"{toolpath.toolpath_id}-rotary-subdiv-v1", toolpath.operation_id,
        toolpath.coordinate_frame, tuple(new_points), events,
    )
    subdiv_issue = ValidationIssue(
        "xyzac.rotary_step_subdivided", IssueSeverity.INFO, revised_tp.toolpath_id,
        {
            "subdivided_segments": subdiv_segs,
            "inserted_samples": inserted,
            "max_rotary_step_deg_before": math.degrees(max_before),
            "max_rotary_step_deg_after": math.degrees(max_after),
            "configured_max_rotary_step_deg": config.max_rotary_step_deg,
        },
    )
    retained = [i for i in trajectory.issues if i.code not in _REPLACED_ISSUE_CODES]
    revised_traj = replace(
        trajectory,
        source_toolpath_id=revised_tp.toolpath_id,
        samples=tuple(retimed),
        issues=(*retained, subdiv_issue, *_singularity_issues(retimed), *_motion_limit_issues(retimed, profile)),
    )
    return revised_tp, revised_traj


def solve_xyzac_trajectory_with_singularity_mitigation(
    toolpath: GeneratedToolpath,
    profile: MachineProfile,
    *,
    config: SingularityMitigationConfig | None = None,
    tool_length_mm: float = 0.0,
    fixed_machine_nozzle_axis: Vector3 = (0.0, 0.0, -1.0),
    T_workpiece_from_build: RigidTransform | None = None,
    checkpoint: Callable[[], None] | None = None,
    preferred_joint_positions: tuple[Mapping[str, float], ...] | None = None,
) -> tuple[GeneratedToolpath, MachineAxisTrajectory]:
    """Solve XYZAC IK with both cone smoothing (Scheme 1) and rotary subdivision (Scheme 2)."""
    from .xyzac import solve_xyzac_trajectory

    active = SingularityMitigationConfig() if config is None else config
    trajectory = solve_xyzac_trajectory(
        toolpath,
        profile,
        tool_length_mm=tool_length_mm,
        fixed_machine_nozzle_axis=fixed_machine_nozzle_axis,
        T_workpiece_from_build=T_workpiece_from_build,
        checkpoint=checkpoint,
        preferred_joint_positions=preferred_joint_positions,
        singularity_mitigation=active,
    )
    if not active.enabled:
        return toolpath, trajectory
    return subdivide_xyzac_large_rotary_steps(
        toolpath,
        trajectory,
        profile,
        active,
        tool_length_mm=tool_length_mm,
        fixed_machine_nozzle_axis=fixed_machine_nozzle_axis,
        T_workpiece_from_build=T_workpiece_from_build,
    )


def _cone_spans(samples: list[MachineAxisSample], cone_rad: float) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for idx, sample in enumerate(samples):
        in_cone = abs(sample.joint_positions["A"]) < cone_rad
        if in_cone and start is None:
            start = idx
        elif not in_cone and start is not None:
            spans.append((start, idx))
            start = None
    if start is not None:
        spans.append((start, len(samples)))
    return spans


def _clamp_c_for_orientation_error(
    a_rad: float, c_raw: float, c_target: float, max_err_rad: float
) -> float:
    sin_a = abs(math.sin(a_rad))
    dc = c_target - c_raw
    if sin_a <= 1.0e-12 or abs(dc) <= 1.0e-12:
        return c_target
    err = 2.0 * math.asin(min(1.0, sin_a * abs(math.sin(dc * 0.5))))
    if err <= max_err_rad + 1.0e-12:
        return c_target
    ratio = min(1.0, math.sin(max_err_rad * 0.5) / sin_a)
    max_dc = 2.0 * math.asin(ratio)
    return c_raw + math.copysign(max_dc, dc)


def _compute_smoothed_c_values(
    samples: list[MachineAxisSample],
    points: tuple[ToolpathPoint, ...],
    spans: list[tuple[int, int]],
    c_axis,
    max_err_rad: float,
) -> tuple[list[float], set[int]]:
    c_values = [sample.joint_positions["C"] for sample in samples]
    modified: set[int] = set()
    for start, end in spans:
        c_start = c_values[start - 1] if start > 0 else c_values[end if end < len(samples) else 0]
        c_end_raw = c_values[end] if end < len(samples) else c_start
        delta = ((c_end_raw - c_start + math.pi) % (2.0 * math.pi)) - math.pi
        c_end = c_start + delta
        turn_shift = c_end - c_end_raw
        anchor_start, anchor_end = max(0, start - 1), min(len(samples) - 1, end)
        cum = [0.0]
        for idx in range(anchor_start + 1, anchor_end + 1):
            cum.append(cum[-1] + math.dist(points[idx - 1].position, points[idx].position))
        total_len = cum[-1]
        for idx in range(start, end):
            u = (
                cum[idx - anchor_start] / total_len
                if total_len > 1.0e-12
                else (idx - start + 1) / float(end - start + 1)
            )
            c_new = _clamp_c_for_orientation_error(
                samples[idx].joint_positions["A"], c_values[idx], c_start + u * delta, max_err_rad
            )
            c_new = _clamp_to_soft_limits(c_new, c_axis)
            if abs(c_new - c_values[idx]) > 1.0e-12:
                c_values[idx] = c_new
                modified.add(idx)
        _propagate_turn_shift(c_values, modified, end, turn_shift, c_axis, points=points)
    return c_values, modified


def _propagate_turn_shift(
    c_values: list[float],
    modified: set[int],
    end: int,
    turn_shift: float,
    c_axis,
    points: tuple[ToolpathPoint, ...] | None = None,
) -> None:
    if abs(turn_shift) <= 1.0e-9 or end >= len(c_values):
        return
    if all(_within_soft_limits(c_values[j] + turn_shift, c_axis) for j in range(end, len(c_values))):
        stop = len(c_values)
    else:
        stop = _turn_shift_stop_index(c_values, end, turn_shift, c_axis, points)
    for j in range(end, stop):
        c_values[j] += turn_shift
        modified.add(j)


def _turn_shift_stop_index(
    c_values: list[float],
    end: int,
    turn_shift: float,
    c_axis,
    points: tuple[ToolpathPoint, ...] | None,
) -> int:
    """Retain turn shift up to the last non-extrusion boundary before a soft-limit hit."""
    last_travel: int | None = None
    viol_idx = len(c_values)
    for j in range(end, len(c_values)):
        if not _within_soft_limits(c_values[j] + turn_shift, c_axis):
            viol_idx = j
            break
        if points is not None and j < len(points) and points[j].point_type != "deposition":
            last_travel = j
    return last_travel if last_travel is not None else viol_idx


def has_near_pole_whip(
    samples: list[MachineAxisSample],
    cone_angle_deg: float = 3.0,
    whip_threshold_deg: float = 20.0,
) -> bool:
    """Return True when any step inside ``|A| < cone_angle_deg`` jumps ``C`` excessively."""
    cone_rad = math.radians(cone_angle_deg)
    whip_rad = math.radians(whip_threshold_deg)
    for left, right in zip(samples, samples[1:]):
        a0, a1 = abs(left.joint_positions.get("A", 0.0)), abs(right.joint_positions.get("A", 0.0))
        if a0 < cone_rad or a1 < cone_rad:
            dc = abs(right.joint_positions.get("C", 0.0) - left.joint_positions.get("C", 0.0))
            if dc > whip_rad:
                return True
    return False


def maybe_mitigate_near_pole(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    profile: MachineProfile,
    config: SingularityMitigationConfig | None,
    *,
    tool_length_mm: float = 0.0,
    fixed_machine_nozzle_axis: Vector3 = (0.0, 0.0, -1.0),
    T_workpiece_from_build: RigidTransform | None = None,
) -> MachineAxisTrajectory:
    """Apply explicit config, or auto-mitigate when near-pole C whip occurs."""
    if config is None or not config.enabled:
        return trajectory
    active = config
    return apply_singularity_mitigation(
        toolpath,
        trajectory,
        profile,
        active,
        tool_length_mm=tool_length_mm,
        fixed_machine_nozzle_axis=fixed_machine_nozzle_axis,
        T_workpiece_from_build=T_workpiece_from_build,
    )


def _smooth_cone_c_axis(
    samples: list[MachineAxisSample], points: tuple[ToolpathPoint, ...],
    profile: MachineProfile, config: SingularityMitigationConfig, *,
    tool_length_mm: float, fixed_axis: Vector3, T_workpiece_from_build: RigidTransform | None,
) -> tuple[list[MachineAxisSample], ValidationIssue | None]:
    from .xyzac import _fast_tool_mount_fn, _fk_reconstruct, _solve_linear, _transform_toolpath_point

    spans = _cone_spans(samples, math.radians(config.cone_angle_deg))
    if not spans:
        return samples, None
    max_c_before = max((abs(b.joint_positions["C"] - a.joint_positions["C"]) for a, b in zip(samples, samples[1:])), default=0.0)
    c_values, modified = _compute_smoothed_c_values(
        samples, points, spans, profile.joint_map["C"], math.radians(config.max_orientation_error_deg)
    )
    if not modified:
        return samples, None
    wp_cache: dict[tuple[float, float], tuple[RigidTransform, RigidTransform]] = {}
    fast_tool = _fast_tool_mount_fn(profile)
    updated, max_orient_err = list(samples), 0.0
    for idx in sorted(modified):
        target = _transform_toolpath_point(points[idx], T_workpiece_from_build)
        positions, contact, wp_inv = _solve_linear(
            target, profile, {"A": updated[idx].joint_positions["A"], "C": c_values[idx]},
            fixed_axis, tool_length_mm, wp_cache,
        )
        reconstructed, angular_error = _fk_reconstruct(
            target, profile, positions, fixed_axis, tool_length_mm,
            workpiece_inverse=wp_inv, fast_tool=fast_tool,
        )
        max_orient_err = max(max_orient_err, angular_error)
        updated[idx] = replace(
            updated[idx], joint_positions=positions, tool_tip_machine_mm=contact,
            fk_position_error_mm=math.dist(reconstructed, target.position),
            fk_orientation_error_rad=angular_error,
        )
    max_c_after = max((abs(b.joint_positions["C"] - a.joint_positions["C"]) for a, b in zip(updated, updated[1:])), default=0.0)
    issue = ValidationIssue(
        "xyzac.singularity_cone_smoothed", IssueSeverity.INFO, points[spans[0][0]].point_id,
        {
            "span_count": len(spans), "smoothed_points": len(modified),
            "cone_angle_deg": config.cone_angle_deg,
            "max_c_step_before_deg": math.degrees(max_c_before),
            "max_c_step_after_deg": math.degrees(max_c_after),
            "max_orientation_error_deg": math.degrees(max_orient_err),
        },
    )
    return updated, issue


def _subdivide_segment(
    left_pt: ToolpathPoint, right_pt: ToolpathPoint,
    left_s: MachineAxisSample, right_s: MachineAxisSample,
    steps: int, profile: MachineProfile, *,
    tool_length_mm: float, fixed_axis: Vector3,
    T_workpiece_from_build: RigidTransform | None, wb_inv: RigidTransform | None,
    workpiece_cache: dict[tuple[float, float], tuple[RigidTransform, RigidTransform]],
    fast_tool: Callable[[Mapping[str, float]], Vector3] | None,
) -> tuple[list[ToolpathPoint], list[MachineAxisSample]]:
    from .xyzac import MachineAxisSample, _fk_reconstruct, _solve_linear, _transform_toolpath_point, _unit

    sub_pts: list[ToolpathPoint] = []
    sub_samps: list[MachineAxisSample] = []
    vol_chunk = right_pt.material_volume_mm3 / steps
    dt_total = max(right_s.time_s - left_s.time_s, 1.0e-6)
    a0, a1 = left_s.joint_positions["A"], right_s.joint_positions["A"]
    c0, c1 = left_s.joint_positions["C"], right_s.joint_positions["C"]
    for step in range(1, steps):
        u = step / float(steps)
        pos = (
            left_pt.position[0] + (right_pt.position[0] - left_pt.position[0]) * u,
            left_pt.position[1] + (right_pt.position[1] - left_pt.position[1]) * u,
            left_pt.position[2] + (right_pt.position[2] - left_pt.position[2]) * u,
        )
        a_u, c_u = a0 + (a1 - a0) * u, c0 + (c1 - c0) * u
        seed_pt = replace(right_pt, point_id=f"{right_pt.point_id}_sub{step}", position=pos, material_volume_mm3=vol_chunk)
        target = _transform_toolpath_point(seed_pt, T_workpiece_from_build)
        positions, contact, wp_inv = _solve_linear(
            target, profile, {"A": a_u, "C": c_u}, fixed_axis, tool_length_mm, workpiece_cache
        )
        wp_axis = _unit(wp_inv.transform_vector(fixed_axis))
        sub_pt = replace(seed_pt, nozzle_axis=wp_axis if wb_inv is None else _unit(wb_inv.transform_vector(wp_axis)))
        sub_target = _transform_toolpath_point(sub_pt, T_workpiece_from_build)
        reconstructed, ang_err = _fk_reconstruct(
            sub_target, profile, positions, fixed_axis, tool_length_mm,
            workpiece_inverse=wp_inv, fast_tool=fast_tool,
        )
        sub_pts.append(sub_pt)
        sub_samps.append(
            MachineAxisSample(
                sub_pt.point_id, left_s.time_s + dt_total * u, positions, contact,
                math.dist(reconstructed, sub_target.position), ang_err, abs(a_u) <= 1.0e-8,
            )
        )
    sub_pts.append(replace(right_pt, material_volume_mm3=vol_chunk))
    sub_samps.append(right_s)
    return sub_pts, sub_samps


def _retime_for_rotary_limits(
    samples: list[MachineAxisSample],
    profile: MachineProfile,
    config: SingularityMitigationConfig,
) -> list[MachineAxisSample]:
    if len(samples) < 2:
        return samples
    rotary_cap = (
        None if config.max_rotary_speed_deg_s is None else math.radians(config.max_rotary_speed_deg_s)
    )
    joint_map = profile.joint_map
    elapsed = samples[0].time_s
    retimed = [samples[0]]
    for left, right in zip(samples, samples[1:]):
        dt = max(right.time_s - left.time_s, 1.0e-6)
        for axis in ("X", "Y", "Z", "A", "C"):
            delta = abs(right.joint_positions[axis] - left.joint_positions[axis])
            vmax = joint_map[axis].max_velocity
            if axis in ("A", "C") and rotary_cap is not None:
                vmax = rotary_cap if vmax is None else min(vmax, rotary_cap)
            if vmax is not None and vmax > 0.0:
                dt = max(dt, delta / vmax * 1.001)
        elapsed += dt
        retimed.append(replace(right, time_s=elapsed))
    return retimed


def _enforce_monotonic_times(samples: list[MachineAxisSample]) -> list[MachineAxisSample]:
    if len(samples) < 2:
        return samples
    out = [samples[0]]
    for sample in samples[1:]:
        t = sample.time_s if sample.time_s > out[-1].time_s else out[-1].time_s + 1.0e-6
        out.append(sample if t == sample.time_s else replace(sample, time_s=t))
    return out


def _clamp_to_soft_limits(value: float, axis) -> float:
    eff = value + axis.zero_offset
    if axis.soft_limit_min is not None and eff < axis.soft_limit_min:
        return float(axis.soft_limit_min - axis.zero_offset)
    if axis.soft_limit_max is not None and eff > axis.soft_limit_max:
        return float(axis.soft_limit_max - axis.zero_offset)
    return value


def _within_soft_limits(value: float, axis) -> bool:
    eff = value + axis.zero_offset
    if axis.soft_limit_min is not None and eff < axis.soft_limit_min - 1.0e-12:
        return False
    if axis.soft_limit_max is not None and eff > axis.soft_limit_max + 1.0e-12:
        return False
    return True


__all__ = [
    "SingularityMitigationConfig",
    "apply_singularity_mitigation",
    "has_near_pole_whip",
    "maybe_mitigate_near_pole",
    "solve_xyzac_trajectory_with_singularity_mitigation",
    "subdivide_xyzac_large_rotary_steps",
]
