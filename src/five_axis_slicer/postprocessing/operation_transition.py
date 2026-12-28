"""Plan inter-operation travel in machine axes and retain it in the toolpath.

An XYZAC table can rotate a completed part under a stationary nozzle.  A
clearance specified only in workpiece Z therefore does not describe a safe
machine move.  This planner checks the actual joint interpolation and stores
the selected route as ordinary non-depositing path points for NC/readback.
"""

from __future__ import annotations

from dataclasses import replace
from collections.abc import Callable, Mapping
import math
from typing import Any

from ..kinematics.xyzac import (
    MachineAxisSample,
    MachineAxisTrajectory,
    _motion_limit_issues,
    _singularity_issues,
)
from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from ..manufacturing.resources import NozzleProfile
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from .tool_change_service import (
    ToolChangeCollisionError,
    _PrintedSegmentIndex,
    _bond_tip_limits,
    _check_printed_part,
    _nozzle_sections,
    _sample_move,
)


class OperationTransitionError(ValueError):
    """No verified route exists for a particular operation boundary."""

    def __init__(
        self, point_id: str, reason: str, *, context: Mapping | None = None,
        code: str = "motion.transition_route_unavailable",
    ):
        self.code = code
        self.point_id = point_id
        self.context = {"reason": reason, **dict(context or {})}
        super().__init__(f"{self.code}:{point_id}:{reason}")


def _transition_groups_for_machine(machine: MachineProfile, points: tuple[ToolpathPoint, ...]):
    from .transition_multi_arch import has_xyz_linear_axes

    return () if not has_xyz_linear_axes(machine) else _transition_groups(points)


def _check_robot_or_groups(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    machine: MachineProfile,
    nozzle: NozzleProfile,
    *,
    safe_clearance_mm: float,
    T_workpiece_from_build: RigidTransform | None,
    checkpoint: Callable[[], None] | None,
):
    from ..kinematics.robot_arm import is_robot_arm_profile
    from .transition_multi_arch import plan_robot_arm_operation_transitions

    if is_robot_arm_profile(machine):
        groups = _transition_groups(toolpath.points)
        if not groups:
            return (toolpath, trajectory), ()
        return (
            plan_robot_arm_operation_transitions(
                toolpath, trajectory, machine, nozzle, groups,
                safe_clearance_mm=safe_clearance_mm,
                T_workpiece_from_build=T_workpiece_from_build,
                checkpoint=checkpoint,
            ),
            (),
        )
    groups = _transition_groups_for_machine(machine, toolpath.points)
    return (None if groups else (toolpath, trajectory)), groups


def plan_machine_operation_transitions(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    machine: MachineProfile,
    nozzle: NozzleProfile,
    *,
    safe_clearance_mm: float,
    T_workpiece_from_build: RigidTransform | None = None,
    sample_step_mm: float = 0.5,
    checkpoint: Callable[[], None] | None = None,
) -> tuple[GeneratedToolpath, MachineAxisTrajectory]:
    """Replace geometric transition guesses with sampled XYZAC routes.

    Previously deposited beads are obstacles.  The first move leaves the last
    printed point at fixed A/C; reorientation only occurs at a machine-Z plane
    above a conservative rotary sweep bound.  Each candidate is checked over
    its full joint interpolation before it is accepted.
    """

    if len(toolpath.points) != len(trajectory.samples):
        raise ValueError("transition planning requires aligned points and axes")
    if not math.isfinite(safe_clearance_mm) or safe_clearance_mm <= 0:
        raise ValueError("safe_clearance_mm must be finite and positive")
    if not math.isfinite(sample_step_mm) or sample_step_mm <= 0:
        raise ValueError("sample_step_mm must be finite and positive")
    points = toolpath.points
    done, groups = _check_robot_or_groups(
        toolpath, trajectory, machine, nozzle,
        safe_clearance_mm=safe_clearance_mm,
        T_workpiece_from_build=T_workpiece_from_build,
        checkpoint=checkpoint,
    )
    if done is not None:
        return done
    sections = _nozzle_sections(
        nozzle.outer_profile_rz_mm or ((nozzle.orifice_diameter_mm / 2, 0.0),)
    )
    radius = max(section[0] for section in sections)
    printed_index = _PrintedSegmentIndex(toolpath, radius, checkpoint=checkpoint)
    bond_limits = _bond_tip_limits(nozzle, trajectory)
    new_points: list[ToolpathPoint] = []
    new_samples: list[MachineAxisSample] = []
    index_map: dict[int, int] = {}
    event_positions: dict[int, dict[str, int]] = {}
    old_index = 0
    deposited_radius = 0.0
    group_by_start = {start: end for start, end in groups}
    time_shift = 0.0
    just_crossed = False
    while old_index < len(points):
        if checkpoint is not None and (old_index & 4095) == 0:
            checkpoint()
        if old_index in group_by_start:
            end = group_by_start[old_index]
            previous = trajectory.samples[old_index - 1].joint_positions
            target = trajectory.samples[end].joint_positions
            clearance_z = _conservative_clearance_z(
                toolpath, old_index, machine, nozzle, trajectory.tool_length_mm,
                previous, target, safe_clearance_mm, deposited_radius,
            )
            route = _find_route(
                toolpath, old_index, previous, target, clearance_z,
                machine, nozzle, trajectory.tool_length_mm, sections, radius,
                T_workpiece_from_build, sample_step_mm, checkpoint, printed_index,
                source_deposition=points[old_index - 1].point_type == "deposition",
                bond_tip_max_overlap_mm=bond_limits[0], bond_tip_max_height_mm=bond_limits[1],
            )
            first = len(new_points)
            for label, joints in route:
                route_point = _point_from_machine(
                    points[old_index], label, joints, machine,
                    trajectory.tool_length_mm, T_workpiece_from_build,
                )
                new_points.append(route_point)
                _append_sample(new_samples, route_point, joints, machine, trajectory.tool_length_mm)
            index_map[old_index] = first
            for skipped in range(old_index + 1, end):
                index_map[skipped] = len(new_points) - 1
            event_positions[old_index] = {
                "retract": first,
                "safe_depart": first + 1,
                "operation_change": next(
                    first + index for index, (label, _) in enumerate(route)
                    if label == "orient"
                ),
                "safe_approach": len(new_points) - 1,
            }
            old_index = end
            just_crossed = True
            continue
        index_map[old_index] = len(new_points)
        point = points[old_index]
        old_sample = trajectory.samples[old_index]
        new_points.append(point)
        if point.point_type == "deposition":
            pos = (
                point.position if T_workpiece_from_build is None
                else T_workpiece_from_build.transform_point(point.position)
            )
            r_pt = math.sqrt(pos[0] * pos[0] + pos[1] * pos[1] + pos[2] * pos[2])
            if r_pt > deposited_radius:
                deposited_radius = r_pt
        if just_crossed:
            _append_sample(
                new_samples, point, old_sample.joint_positions,
                machine, trajectory.tool_length_mm,
                tool_tip_machine_mm=old_sample.tool_tip_machine_mm,
                singular=old_sample.singular,
                fk_position_error=old_sample.fk_position_error_mm,
                fk_orientation_error=old_sample.fk_orientation_error_rad,
            )
            time_shift = new_samples[-1].time_s - old_sample.time_s
            just_crossed = False
        elif time_shift == 0.0:
            new_samples.append(old_sample)
        else:
            new_samples.append(replace(old_sample, time_s=old_sample.time_s + time_shift))
        old_index += 1
    index_map[len(points)] = len(new_points)
    new_events = []
    for event in toolpath.events:
        original = int(event.context.get("sequence_index", 0))
        event_index = index_map[original]
        if original in event_positions:
            event_index = event_positions[original].get(event.event_type, event_index)
        else:
            for start, end in groups:
                if start < original <= end:
                    event_index = event_positions[start].get(event.event_type, event_index)
                    break
        new_events.append(replace(event, context=dict(event.context) | {"sequence_index": event_index}))
    revised_path = GeneratedToolpath.create_trusted(
        f"{toolpath.toolpath_id}-machine-transition-v1",
        toolpath.operation_id,
        toolpath.coordinate_frame,
        tuple(new_points),
        tuple(new_events),
    )
    retained_issues = tuple(
        issue for issue in trajectory.issues
        if issue.code not in {
            "xyzac.rotary_singularity", "xyzac.velocity_limit_exceeded",
            "xyzac.acceleration_limit_exceeded",
        }
    )
    revised_issues = (
        *retained_issues,
        *_singularity_issues(new_samples),
        *_motion_limit_issues(new_samples, machine),
    )
    revised_trajectory = replace(
        trajectory,
        trajectory_id=f"{trajectory.trajectory_id}-machine-transition-v1",
        source_toolpath_id=revised_path.toolpath_id,
        samples=tuple(new_samples), issues=tuple(revised_issues),
    )
    return revised_path, revised_trajectory


def _check_robot_or_air_moves(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    machine: MachineProfile,
    nozzle: NozzleProfile,
    safe_clearance_mm: float,
    T_workpiece_from_build: RigidTransform | None,
    sample_step_mm: float,
    checkpoint: Callable[[], None] | None,
):
    from ..kinematics.robot_arm import is_robot_arm_profile
    from .transition_multi_arch import plan_robot_arm_non_deposition_travels

    if is_robot_arm_profile(machine):
        return plan_robot_arm_non_deposition_travels(
            toolpath, trajectory, machine, nozzle,
            safe_clearance_mm=safe_clearance_mm,
            T_workpiece_from_build=T_workpiece_from_build,
            sample_step_mm=sample_step_mm,
            checkpoint=checkpoint,
        )
    return None if _has_same_op_air_moves(machine, toolpath.points) else (toolpath, trajectory)


def _has_same_op_air_moves(machine: MachineProfile, points: tuple[ToolpathPoint, ...]) -> bool:
    from .transition_multi_arch import has_xyz_linear_axes

    if not has_xyz_linear_axes(machine):
        return False
    return any(
        points[i].point_type != "deposition"
        and points[i - 1].stage_id != "operation-transition"
        and points[i].stage_id != "operation-transition"
        for i in range(1, len(points))
    )


def plan_machine_non_deposition_travels(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    machine: MachineProfile,
    nozzle: NozzleProfile,
    *,
    safe_clearance_mm: float,
    T_workpiece_from_build: RigidTransform | None = None,
    sample_step_mm: float = 0.5,
    checkpoint: Callable[[], None] | None = None,
    _stats: dict[str, Any] | None = None,
    progress: Callable[[float, str], None] | None = None,
) -> tuple[GeneratedToolpath, MachineAxisTrajectory]:
    """Replace colliding same-operation air moves with checked machine hops.

    A direct air move is retained when its full nozzle envelope clears the
    printed prefix. Otherwise the target pose is checked, then a retract,
    high machine-Z traverse, and approach are sampled before being inserted
    into the exported path. Depositing points and event order are preserved.
    """

    if len(toolpath.points) != len(trajectory.samples):
        raise ValueError("air-move planning requires aligned points and axes")
    if safe_clearance_mm <= 0 or not math.isfinite(safe_clearance_mm):
        raise ValueError("safe_clearance_mm must be finite and positive")
    if sample_step_mm <= 0 or not math.isfinite(sample_step_mm):
        raise ValueError("sample_step_mm must be finite and positive")
    points = toolpath.points
    if (done := _check_robot_or_air_moves(
        toolpath, trajectory, machine, nozzle, safe_clearance_mm,
        T_workpiece_from_build, sample_step_mm, checkpoint,
    )) is not None:
        return done
    profile = nozzle.outer_profile_rz_mm or ((nozzle.orifice_diameter_mm / 2.0, 0.0),)
    sections = _nozzle_sections(profile)
    radius = max(section[0] for section in sections)
    if progress is not None:
        progress(0.02, f"Building deposited-path spatial index ({len(points):,} pts)...")
    printed_index = _PrintedSegmentIndex(toolpath, radius, checkpoint=checkpoint)
    bond_overlap_mm, bond_height_mm = _bond_tip_limits(nozzle, trajectory)
    total_air_moves = sum(
        1
        for i in range(1, len(points))
        if points[i].point_type != "deposition"
        and points[i - 1].stage_id != "operation-transition"
        and points[i].stage_id != "operation-transition"
    )
    air_checked = 0
    air_report_step = max(1, total_air_moves // 24)
    new_points: list[ToolpathPoint] = []
    new_samples: list[MachineAxisSample] = []
    index_map: dict[int, int] = {}
    deposited_radius = 0.0
    have_deposition = False
    changed = False
    allowed_tip_contacts = 0
    for index, point in enumerate(points):
        if checkpoint is not None and index % 128 == 0:
            checkpoint()
        old_sample = trajectory.samples[index]
        if (
            have_deposition and index > 0 and point.point_type != "deposition"
            and points[index - 1].stage_id != "operation-transition"
            and point.stage_id != "operation-transition"
        ):
            air_checked += 1
            if progress is not None and (air_checked % air_report_step == 0 or air_checked == total_air_moves):
                progress(
                    0.08 + 0.90 * (air_checked / max(1, total_air_moves)),
                    f"Air-move collision check: {air_checked:,} / {total_air_moves:,} segments ({point.layer_id})",
                )
            before = trajectory.samples[index - 1].joint_positions
            after = old_sample.joint_positions
            # O(1) exact separating-plane pre-check before expensive _sample_move:
            # skips thousands of safe moves strictly above printed Z or outside printed cylinder.
            prev_pt = points[index - 1]
            la = prev_pt.nozzle_axis
            ra = point.nozzle_axis
            pref_idx = index - 1
            pref_r = float(printed_index.prefix_max_r_xy[pref_idx])
            pref_z = float(printed_index.prefix_max_z[pref_idx])
            if (
                abs(la[0]) <= 1.0e-6 and abs(la[1]) <= 1.0e-6 and la[2] <= -1.0 + 1.0e-6
                and abs(ra[0]) <= 1.0e-6 and abs(ra[1]) <= 1.0e-6 and ra[2] <= -1.0 + 1.0e-6
                and prev_pt.position[2] > pref_z + 1.0e-6
                and point.position[2] > pref_z + 1.0e-6
            ):
                pass
            elif (
                abs(la[2]) <= 1.0e-6 and abs(ra[2]) <= 1.0e-6
                and (la[0] * ra[0] + la[1] * ra[1]) >= 0.0
                and min(
                    -(prev_pt.position[0] * la[0] + prev_pt.position[1] * la[1]),
                    -(point.position[0] * ra[0] + point.position[1] * ra[1]),
                )
                * math.sqrt(max(0.0, 0.5 * (1.0 + max(-1.0, min(1.0, la[0] * ra[0] + la[1] * ra[1])))))
                >= pref_r - 0.01
            ):
                pass
            else:
                travel_length = math.dist(
                    tuple(before[axis] for axis in ("X", "Y", "Z")),
                    tuple(after[axis] for axis in ("X", "Y", "Z")),
                )
                samples = _sample_move(
                    before, after, machine, trajectory.tool_length_mm,
                    sections, T_workpiece_from_build, sample_step_mm,
                    label=f"same_operation_direct:{prev_pt.point_id}->{point.point_id}",
                    exempt_recent=False,
                )
                target_tip_bond = (
                    index + 1 < len(points) and points[index + 1].point_type == "deposition"
                )
                try:
                    allowed_tip_contacts += _check_printed_part(
                        toolpath, index, samples, radius,
                        checkpoint=checkpoint,
                        error_code="motion.non_deposition_travel_collision",
                        bond_tip_window_mm=(
                            2.0 * nozzle.orifice_diameter_mm if target_tip_bond else 0.0
                        ),
                        depart_tip_window_mm=(
                            2.0 * nozzle.orifice_diameter_mm
                            if prev_pt.point_type == "deposition" else 0.0
                        ),
                        move_length_mm=travel_length,
                        bond_tip_max_overlap_mm=bond_overlap_mm, bond_tip_max_height_mm=bond_height_mm,
                        nozzle_profile=profile, printed_index=printed_index,
                    )
                except ToolChangeCollisionError:
                    local_z = max(before["Z"], after["Z"]) + safe_clearance_mm
                    try:
                        machine.joint_map["Z"].effective_position(local_z)
                        route = _find_route(
                            toolpath, index, before, after, local_z,
                            machine, nozzle, trajectory.tool_length_mm, sections, radius,
                            T_workpiece_from_build, sample_step_mm, checkpoint, printed_index,
                            source_deposition=prev_pt.point_type == "deposition",
                            target_tip_bond=target_tip_bond, route_kind="same_operation_hop",
                            bond_tip_max_overlap_mm=bond_overlap_mm, bond_tip_max_height_mm=bond_height_mm,
                        )
                    except (OperationTransitionError, ValueError) as local_error:
                        if (
                            isinstance(local_error, OperationTransitionError)
                            and local_error.context["reason"]
                            == "target nozzle pose intersects previously printed material"
                        ):
                            raise OperationTransitionError(
                                point.point_id, local_error.context["reason"],
                                context=local_error.context,
                                code="motion.non_deposition_route_unavailable",
                            ) from local_error
                        clearance_z = _conservative_clearance_z(
                            toolpath, index, machine, nozzle, trajectory.tool_length_mm,
                            before, after, safe_clearance_mm, deposited_radius,
                        )
                        try:
                            route = _find_route(
                                toolpath, index, before, after, clearance_z,
                                machine, nozzle, trajectory.tool_length_mm, sections, radius,
                                T_workpiece_from_build, sample_step_mm, checkpoint,
                                printed_index, source_deposition=prev_pt.point_type == "deposition",
                                target_tip_bond=target_tip_bond, route_kind="same_operation_hop",
                                bond_tip_max_overlap_mm=bond_overlap_mm, bond_tip_max_height_mm=bond_height_mm,
                            )
                        except OperationTransitionError as exc:
                            raise OperationTransitionError(
                                point.point_id, exc.context["reason"], context=exc.context,
                                code="motion.non_deposition_route_unavailable",
                            ) from exc
                    if not route:
                        raise OperationTransitionError(
                            point.point_id, "empty safe air route",
                            code="motion.non_deposition_route_unavailable",
                        )
                    if not changed:
                        changed = True
                        new_points = list(points[:index])
                        new_samples = list(trajectory.samples[:index])
                        index_map = {prev_i: prev_i for prev_i in range(index)}
                    index_map[index] = len(new_points)
                    for label, joints in route[:-1]:
                        route_point = _point_from_machine(
                            point, f"air-hop-{label}", joints, machine,
                            trajectory.tool_length_mm, T_workpiece_from_build,
                        )
                        new_points.append(route_point)
                        _append_sample(
                            new_samples, route_point, joints, machine,
                            trajectory.tool_length_mm,
                        )
        if changed:
            index_map.setdefault(index, len(new_points))
            new_points.append(point)
            _append_sample(
                new_samples, point, old_sample.joint_positions,
                machine, trajectory.tool_length_mm,
                tool_tip_machine_mm=old_sample.tool_tip_machine_mm,
                singular=old_sample.singular,
                fk_position_error=old_sample.fk_position_error_mm,
                fk_orientation_error=old_sample.fk_orientation_error_rad,
            )
        if point.point_type == "deposition":
            have_deposition = True
            position = (
                point.position if T_workpiece_from_build is None
                else T_workpiece_from_build.transform_point(point.position)
            )
            deposited_radius = max(
                deposited_radius, math.sqrt(sum(value * value for value in position)),
            )
    if _stats is not None:
        _stats["changed"] = 1 if changed else 0
        _stats["allowed_tip_contacts"] = allowed_tip_contacts
        if not changed:
            _stats["printed_index"] = printed_index
    if not changed:
        return toolpath, trajectory
    index_map[len(points)] = len(new_points)
    revised_path = GeneratedToolpath.create_trusted(
        f"{toolpath.toolpath_id}-machine-air-v1",
        toolpath.operation_id,
        toolpath.coordinate_frame,
        tuple(new_points),
        tuple(replace(
            event,
            context=dict(event.context) | {
                "sequence_index": index_map[int(event.context.get("sequence_index", 0))]
            },
        ) for event in toolpath.events),
    )
    retained_issues = tuple(
        issue for issue in trajectory.issues
        if issue.code not in {
            "xyzac.rotary_singularity", "xyzac.velocity_limit_exceeded",
            "xyzac.acceleration_limit_exceeded",
        }
    )
    revised_trajectory = replace(
        trajectory,
        trajectory_id=f"{trajectory.trajectory_id}-machine-air-v1",
        source_toolpath_id=revised_path.toolpath_id,
        samples=tuple(new_samples),
        issues=(
            *retained_issues, *_singularity_issues(new_samples),
            *_motion_limit_issues(new_samples, machine),
        ),
    )
    return revised_path, revised_trajectory


def _transition_groups(points):
    groups = []
    index = 0
    while index < len(points):
        if points[index].stage_id != "operation-transition":
            index += 1
            continue
        end = index + 1
        while end < len(points) and points[end].stage_id == "operation-transition":
            end += 1
        if index == 0 or end == len(points) or end - index != 2:
            raise OperationTransitionError(
                points[index].point_id, "unsupported transition point sequence",
                context={"start_index": index, "point_count": end - index},
            )
        groups.append((index, end))
        index = end
    return groups


def _conservative_clearance_z(
    toolpath, sequence, machine, nozzle, tool_length, before, after,
    clearance, max_radius,
):
    from .transition_multi_arch import conservative_clearance_z_multi
    return conservative_clearance_z_multi(
        toolpath, sequence, machine, nozzle, tool_length, before, after,
        clearance, max_radius, OperationTransitionError,
    )


def _route_bond_kw(nozzle, overlap_mm, height_mm):
    return {
        "bond_tip_max_overlap_mm": nozzle.orifice_diameter_mm / 4.0 if overlap_mm is None else overlap_mm,
        "bond_tip_max_height_mm": height_mm,
    }


def _find_route(
    toolpath, sequence, before, after, safe_z, machine, nozzle, tool_length,
    sections, radius, transform, sample_step, checkpoint, printed_index, *,
    source_deposition, target_tip_bond=True, route_kind="transition",
    bond_tip_max_overlap_mm=None, bond_tip_max_height_mm=0.30,
):
    bond_kw = _route_bond_kw(nozzle, bond_tip_max_overlap_mm, bond_tip_max_height_mm)
    endpoint_samples = _sample_move(
        after, after, machine, tool_length, sections, transform,
        sample_step, label=f"{route_kind}:target_pose", exempt_recent=False,
    )
    try:
        _check_printed_part(
            toolpath, sequence, endpoint_samples, radius,
            checkpoint=checkpoint, error_code="motion.printed_part_collision",
            bond_tip_window_mm=(2.0 * nozzle.orifice_diameter_mm if target_tip_bond else 0.0),
            nozzle_profile=nozzle.outer_profile_rz_mm, printed_index=printed_index, **bond_kw,
        )
    except ToolChangeCollisionError as exc:
        raise OperationTransitionError(
            toolpath.points[sequence].point_id,
            "target nozzle pose intersects previously printed material",
            context={
                "required_machine_z_mm": safe_z,
                "target_joints": dict(after),
                **exc.context,
            },
        ) from exc
    offset = max(10.0, 4.0 * radius)
    modes = ("direct", "x_plus", "x_minus", "y_plus", "y_minus")
    last_error = None
    attempted = 0
    failures = []
    for depart_mode in modes:
        for approach_mode in modes:
            route = _candidate_route(before, after, safe_z, offset, depart_mode, approach_mode)
            attempted += 1
            try:
                samples_before_final = []
                previous = before
                release_label, release_joint = route[0]
                for axis, value in release_joint.items():
                    machine.joint_map[axis].effective_position(value)
                release_samples = _sample_move(
                    previous, release_joint, machine, tool_length, sections, transform,
                    sample_step, label=f"{route_kind}:{release_label}", exempt_recent=False,
                )
                release_length = math.dist(
                    tuple(previous[axis] for axis in ("X", "Y", "Z")),
                    tuple(release_joint[axis] for axis in ("X", "Y", "Z")),
                )
                _check_printed_part(
                    toolpath, sequence, release_samples, radius,
                    checkpoint=checkpoint, error_code="motion.printed_part_collision",
                    depart_tip_window_mm=(
                        2.0 * nozzle.orifice_diameter_mm if source_deposition else 0.0
                    ),
                    move_length_mm=release_length,
                    nozzle_profile=nozzle.outer_profile_rz_mm, printed_index=printed_index, **bond_kw,
                )
                previous = release_joint
                for label, joints in route[1:-1]:
                    for axis, value in joints.items():
                        machine.joint_map[axis].effective_position(value)
                    samples_before_final.extend(_sample_move(
                        previous, joints, machine, tool_length, sections, transform,
                        sample_step, label=f"{route_kind}:{label}",
                        exempt_recent=False,
                    ))
                    previous = joints
                _check_printed_part(
                    toolpath, sequence, samples_before_final, radius,
                    checkpoint=checkpoint, error_code="motion.printed_part_collision",
                    nozzle_profile=nozzle.outer_profile_rz_mm,
                    printed_index=printed_index,
                )
                label, joints = route[-1]
                for axis, value in joints.items():
                    machine.joint_map[axis].effective_position(value)
                final_samples = _sample_move(
                    previous, joints, machine, tool_length, sections, transform,
                    sample_step, label=f"{route_kind}:{label}", exempt_recent=False,
                )
                _check_printed_part(
                    toolpath, sequence, final_samples, radius,
                    checkpoint=checkpoint, error_code="motion.printed_part_collision",
                    bond_tip_window_mm=(2.0 * nozzle.orifice_diameter_mm if target_tip_bond else 0.0),
                    nozzle_profile=nozzle.outer_profile_rz_mm, printed_index=printed_index, **bond_kw,
                )
                return route
            except (ToolChangeCollisionError, ValueError) as exc:
                last_error = exc
                if isinstance(exc, ToolChangeCollisionError):
                    failures.append({
                        "depart_mode": depart_mode,
                        "approach_mode": approach_mode,
                        "move": exc.label,
                        "overlap_mm": exc.clearance - exc.distance,
                        "nozzle_section_height_mm": exc.section_height_mm,
                        "remaining_travel_mm": exc.remaining_travel_mm,
                    })
                else:
                    failures.append({
                        "depart_mode": depart_mode,
                        "approach_mode": approach_mode,
                        "reason": str(exc),
                    })
                if checkpoint is not None:
                    checkpoint()
    context = {"attempted_routes": attempted, "required_machine_z_mm": safe_z,
               "candidate_failures": failures}
    if isinstance(last_error, ToolChangeCollisionError):
        context.update(last_error.context)
    elif last_error is not None:
        context["last_error"] = str(last_error)
    raise OperationTransitionError(
        toolpath.points[sequence].point_id, "all sampled XYZAC routes rejected",
        context=context,
    )


def _candidate_route(before, after, safe_z, offset, depart_mode, approach_mode):
    from .transition_multi_arch import candidate_route_multi
    rot_axes = ("B", "C") if ("B" in before and "C" in before) else ("A", "C")
    return candidate_route_multi(
        before, after, safe_z, offset, depart_mode, approach_mode, rot_axes,
    )


def _point_from_machine(template, label, joints, machine, tool_length, transform):
    from .transition_multi_arch import point_from_machine_multi
    return point_from_machine_multi(template, label, joints, machine, tool_length, transform)


def _append_sample(
    samples, point, joints, machine, tool_length, *, singular=False,
    fk_position_error=0.0, fk_orientation_error=0.0,
    tool_tip_machine_mm=None,
):
    from .transition_multi_arch import append_sample_multi
    append_sample_multi(
        samples, point, joints, machine, tool_length, MachineAxisSample,
        singular=singular, fk_position_error=fk_position_error,
        fk_orientation_error=fk_orientation_error,
        tool_tip_machine_mm=tool_tip_machine_mm,
    )


__all__ = [
    "OperationTransitionError", "plan_machine_non_deposition_travels",
    "plan_machine_operation_transitions",
]
