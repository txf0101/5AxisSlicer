"""Multi-architecture helpers for transitions, sample poses, and offline controller profiles."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ..kinematics.robot_arm import is_robot_arm_profile
from ..manufacturing.controller_profile import ControllerProfile, OWN_AC_OFFLINE_CONTROLLER
from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from ..manufacturing.resources import NozzleProfile


def controller_profile_for_machine(
    machine: MachineProfile,
    template: ControllerProfile = OWN_AC_OFFLINE_CONTROLLER,
) -> ControllerProfile:
    """Adapt an offline template controller profile to match *machine.profile_id*."""
    if template.machine_profile_id == machine.profile_id:
        return template
    if is_robot_arm_profile(machine):
        family = "robot-6axis-am"
    elif "B" in machine.joint_map and machine.joint_map["B"].motion_side == "tool":
        family = "head-table-bc-derived"
    else:
        family = template.controller_family
    return replace(
        template,
        profile_id=f"builtin.controller.offline.{machine.profile_id}",
        machine_profile_id=machine.profile_id,
        controller_family=family,
    )


def rotary_axes_for_machine(machine: MachineProfile) -> tuple[str, ...]:
    """Return primary rotary axis IDs for *machine* (e.g. ('A','C'), ('B','C'), ('J1'..'J6'))."""
    jm = machine.joint_map
    if "B" in jm and jm["B"].joint_type == "rotary" and "C" in jm:
        return ("B", "C")
    if "A" in jm and "C" in jm:
        return ("A", "C")
    return tuple(j.joint_id for j in machine.joints if j.joint_type == "rotary")


def linear_axes_for_machine(machine: MachineProfile) -> tuple[str, ...]:
    """Return linear axis IDs for *machine*."""
    return tuple(j.joint_id for j in machine.joints if j.joint_type == "linear")


def has_xyz_linear_axes(machine: MachineProfile) -> bool:
    """Return True when *machine* exposes Cartesian X, Y, Z linear joints."""
    jm = machine.joint_map
    return all(ax in jm and jm[ax].joint_type == "linear" for ax in ("X", "Y", "Z"))


def machine_tool_pose_wp(
    joints: Mapping[str, float],
    machine: MachineProfile,
    tool_length: float,
    wb_inv: RigidTransform | None = None,
) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float]]:
    """Return ``(tip_origin, up_axis, levers)`` in build/workpiece coordinates."""
    transforms = machine.forward_kinematics(joints)
    assert machine.workpiece_link_id is not None and machine.tool_link_id is not None
    to_wp = transforms[machine.workpiece_link_id].inverse()
    t_tool = transforms[machine.tool_link_id]
    tip_mach = t_tool.transform_point((0.0, 0.0, -float(tool_length)))
    up_mach = t_tool.transform_vector((0.0, 0.0, 1.0))
    origin = to_wp.transform_point(tip_mach)
    axis = to_wp.transform_vector(up_mach)
    if wb_inv is not None:
        origin = wb_inv.transform_point(origin)
        axis = wb_inv.transform_vector(axis)
    levers = (math.sqrt(sum(v * v for v in origin)), math.hypot(origin[0], origin[1]))
    return origin, axis, levers


def _lerp_unit_vec(
    a: tuple[float, float, float], b: tuple[float, float, float], frac: float
) -> tuple[float, float, float]:
    raw = (a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac, a[2] + (b[2] - a[2]) * frac)
    norm = math.sqrt(raw[0] * raw[0] + raw[1] * raw[1] + raw[2] * raw[2]) or 1.0
    return (raw[0] / norm, raw[1] / norm, raw[2] / norm)


def sample_move_general(
    before: Mapping[str, float],
    after: Mapping[str, float],
    machine: MachineProfile,
    tool_length: float,
    sections: tuple[tuple[float, float, float, float], ...],
    T_workpiece_from_build: RigidTransform | None,
    sample_step: float,
    *,
    label: str,
    exempt_recent: bool,
) -> list[Any]:
    """Sample a joint-linear move across arbitrary multi-axis machine architectures."""
    wb_inv = None if T_workpiece_from_build is None else T_workpiece_from_build.inverse()
    first_o, first_a, first_lev = machine_tool_pose_wp(before, machine, tool_length, wb_inv)
    last_o, last_a, last_lev = machine_tool_pose_wp(after, machine, tool_length, wb_inv)
    delta_xyz = math.dist(first_o, last_o)
    reach = max((math.hypot(r, h) for r, h, _l, _u in sections), default=1.0)
    rot_axes = rotary_axes_for_machine(machine)
    delta_rot = sum(abs(after.get(k, 0.0) - before.get(k, 0.0)) for k in rot_axes)
    full_arm = max(first_lev[0], last_lev[0]) + reach
    count = max(1, math.ceil((delta_xyz + delta_rot * full_arm) / max(0.05, sample_step)))
    joint_keys = tuple(before.keys())
    samples: list[Any] = []
    cartesian_linear = delta_rot <= 1.0e-12 or is_robot_arm_profile(machine)
    for idx in range(1, count + 1):
        frac = idx / count
        if cartesian_linear:
            origin = (
                first_o[0] + (last_o[0] - first_o[0]) * frac,
                first_o[1] + (last_o[1] - first_o[1]) * frac,
                first_o[2] + (last_o[2] - first_o[2]) * frac,
            )
            axis = _lerp_unit_vec(first_a, last_a, frac)
        else:
            q = {k: before[k] + (after[k] - before[k]) * frac for k in joint_keys}
            origin, axis, _ = machine_tool_pose_wp(q, machine, tool_length, wb_inv)
        for radius, height, lower_step, upper_step in sections:
            ctr = tuple(origin[i] + axis[i] * height for i in range(3))
            samples.append(
                (
                    ctr,
                    radius,
                    axis,
                    lower_step,
                    upper_step,
                    label,
                    exempt_recent and idx == 1,
                    height,
                    delta_xyz * (1.0 - frac),
                )
            )
    return samples


def conservative_clearance_z_multi(
    toolpath: Any,
    sequence: int,
    machine: MachineProfile,
    nozzle: NozzleProfile,
    tool_length: float,
    before: Mapping[str, float],
    after: Mapping[str, float],
    clearance: float,
    max_radius: float,
    error_cls: Any,
) -> float:
    """Compute safe machine-Z reorientation plane for AC or BC 5-axis machines."""
    assert machine.workpiece_link_id is not None
    rot_axes = rotary_axes_for_machine(machine)
    wp_rot_axes = tuple(ax for ax in rot_axes if machine.joint_map[ax].motion_side == "workpiece")
    center_z = -math.inf
    for idx in range(33):
        frac = idx / 32.0
        rotations = {ax: before[ax] + frac * (after[ax] - before[ax]) for ax in wp_rot_axes}
        center_z = max(
            center_z,
            machine.link_transform(machine.workpiece_link_id, rotations).translation[2],
        )
    parents = {j.child_link_id: j for j in machine.joints}
    link = machine.workpiece_link_id
    bound = 0.0
    while link != machine.root_link_id:
        joint = parents[link]
        assert joint.T_parent_from_child_zero is not None
        bound += math.sqrt(sum(v * v for v in joint.T_parent_from_child_zero.translation))
        if joint.joint_type == "rotary":
            bound += 2.0 * math.sqrt(sum(v * v for v in joint.rotation_center_mm))
        link = joint.parent_link_id
    center_z = max(center_z, bound)
    noz_h = max((s[1] for s in nozzle.outer_profile_rz_mm), default=0.0)
    noz_r = max((s[0] for s in nozzle.outer_profile_rz_mm), default=nozzle.orifice_diameter_mm / 2)
    safe_z = max(
        before["Z"] + clearance,
        after["Z"] + clearance,
        center_z + max_radius + noz_h + noz_r + tool_length + clearance,
    )
    z_axis = machine.joint_map["Z"]
    try:
        z_axis.effective_position(safe_z)
    except ValueError as exc:
        raise error_cls(
            toolpath.points[sequence].point_id,
            "rotary-sweep clearance exceeds Z limit",
            context={"required_machine_z_mm": safe_z, "z_soft_limit_max_mm": z_axis.soft_limit_max},
        ) from exc
    return safe_z


def candidate_route_multi(
    before: Mapping[str, float],
    after: Mapping[str, float],
    safe_z: float,
    offset: float,
    depart_mode: str,
    approach_mode: str,
    rot_axes: tuple[str, ...],
) -> tuple[tuple[str, dict[str, float]], ...]:
    """Build depart/traverse/orient/arrival route preserving arbitrary rotary axis names."""
    old = {ax: before[ax] for ax in rot_axes}
    new = {ax: after[ax] for ax in rot_axes}

    def _side(mode: str, x: float, y: float) -> tuple[float, float]:
        if mode == "direct":
            return x, y
        axis, direction = mode.split("_")
        amt = offset if direction == "plus" else -offset
        return (x + amt, y) if axis == "x" else (x, y + amt)

    rel_h = min(0.8, max(0.4, safe_z - before["Z"]))
    if "B" in before:
        b_rad = float(before["B"])
        rel_x, rel_z = before["X"] + math.sin(b_rad) * rel_h, before["Z"] + math.cos(b_rad) * rel_h
    else:
        rel_x, rel_z = before["X"], before["Z"] + rel_h
    dep_xy = _side(depart_mode, rel_x, before["Y"])
    arr_xy = _side(approach_mode, after["X"], after["Y"])
    route: list[tuple[str, dict[str, float]]] = [
        ("release", {"X": rel_x, "Y": before["Y"], "Z": rel_z, **old})
    ]
    if depart_mode != "direct":
        route.append(("depart_side", {"X": dep_xy[0], "Y": dep_xy[1], "Z": rel_z, **old}))
    route.append(("depart", {"X": dep_xy[0], "Y": dep_xy[1], "Z": safe_z, **old}))
    route.append(("traverse", {"X": arr_xy[0], "Y": arr_xy[1], "Z": safe_z, **old}))
    route.append(("orient", {"X": arr_xy[0], "Y": arr_xy[1], "Z": safe_z, **new}))
    if approach_mode != "direct":
        route.append(("approach_side", {"X": arr_xy[0], "Y": arr_xy[1], "Z": after["Z"], **new}))
    route.append(("arrival", dict(after)))
    return tuple(route)


def point_from_machine_multi(
    template: Any,
    label: str,
    joints: Mapping[str, float],
    machine: MachineProfile,
    tool_length: float,
    transform: RigidTransform | None,
) -> Any:
    """Project a machine joint pose back into a workpiece ToolpathPoint."""
    assert machine.tool_link_id is not None and machine.workpiece_link_id is not None
    transforms = machine.forward_kinematics(joints)
    t_tool = transforms[machine.tool_link_id]
    tip = t_tool.transform_point((0.0, 0.0, -tool_length))
    down_mach = t_tool.transform_vector((0.0, 0.0, -1.0))
    wp_inv = transforms[machine.workpiece_link_id].inverse()
    position = wp_inv.transform_point(tip)
    nozzle_axis = wp_inv.transform_vector(down_mach)
    if transform is not None:
        inv = transform.inverse()
        position = inv.transform_point(position)
        nozzle_axis = inv.transform_vector(nozzle_axis)
    return replace(
        template,
        point_id=f"{template.point_id}-{label}",
        position=position,
        nozzle_axis=nozzle_axis,
        surface_normal=None,
        point_type=(
            "depart"
            if label in {"release", "depart", "depart_side"}
            else "approach" if label == "arrival" else "travel"
        ),
        extrusion_role="none",
        bead_width_mm=None,
        layer_height_mm=None,
        material_volume_mm3=0.0,
        material_id=None,
        channel_id=None,
        issue_ids=(),
    )


def append_sample_multi(
    samples: list[Any],
    point: Any,
    joints: Mapping[str, float],
    machine: MachineProfile,
    tool_length: float,
    sample_cls: type[Any],
    *,
    singular: bool = False,
    fk_position_error: float = 0.0,
    fk_orientation_error: float = 0.0,
    tool_tip_machine_mm: tuple[float, float, float] | None = None,
) -> None:
    """Append a timed MachineAxisSample supporting AC, BC, and 6R joint maps."""
    duration = 0.0
    if samples:
        prev = samples[-1].joint_positions
        lin_ax = linear_axes_for_machine(machine)
        rot_ax = rotary_axes_for_machine(machine)
        dist = math.dist([prev[a] for a in lin_ax], [joints[a] for a in lin_ax]) if lin_ax else 0.0
        ang = sum(abs(joints[a] - prev[a]) for a in rot_ax)
        wp_r = max(1.0, math.sqrt(sum(v * v for v in point.position)))
        duration = max(1.0e-6, 60.0 * (dist + ang * wp_r) / (point.feedrate_mm_min or 60.0))
        for ax in rot_ax:
            vel = machine.joint_map[ax].max_velocity
            if vel is not None:
                duration = max(duration, abs(joints[ax] - prev[ax]) / vel)
    if tool_tip_machine_mm is None:
        tf = machine.forward_kinematics(joints)
        assert machine.tool_link_id is not None
        tool_tip_machine_mm = tf[machine.tool_link_id].transform_point((0.0, 0.0, -tool_length))
    samples.append(
        sample_cls(
            point.point_id,
            (samples[-1].time_s if samples else 0.0) + duration,
            dict(joints),
            tool_tip_machine_mm,
            fk_position_error,
            fk_orientation_error,
            singular,
        )
    )


def _robot_arm_transition_waypoints(
    dep_pt: Any,
    trv_pt: Any,
    safe_top_z: float,
) -> tuple[tuple[str, Any], ...]:
    lift = replace(
        dep_pt,
        point_id=f"{dep_pt.point_id}-lift",
        point_type="travel",
        position=(dep_pt.position[0], dep_pt.position[1], safe_top_z),
    )
    traverse = replace(
        dep_pt,
        point_id=f"{dep_pt.point_id}-traverse",
        point_type="travel",
        position=(trv_pt.position[0], trv_pt.position[1], safe_top_z),
    )
    orient = replace(
        trv_pt,
        point_id=f"{dep_pt.point_id}-orient",
        point_type="travel",
        position=(trv_pt.position[0], trv_pt.position[1], safe_top_z),
    )
    return (
        ("retract", dep_pt),
        ("safe_depart", lift),
        ("traverse", traverse),
        ("operation_change", orient),
        ("safe_approach", trv_pt),
    )


def _append_robot_sample(
    samples: list[Any],
    point: Any,
    machine: MachineProfile,
    geom: Any,
    lim_map: Mapping[str, tuple[float | None, float | None]],
    tool_length: float,
    transform: RigidTransform | None,
    sample_cls: type[Any],
) -> None:
    from ..kinematics.robot_arm import robot_arm_fk_tcp, solve_robot_arm_pose

    pos = point.position if transform is None else transform.transform_point(point.position)
    axis = point.nozzle_axis if transform is None else transform.transform_vector(point.nozzle_axis)
    prev = samples[-1].joint_positions if samples else None
    joints, singular, _ = solve_robot_arm_pose(
        pos,
        axis,
        geom,
        tool_length_mm=tool_length,
        previous=prev,
        limits=lim_map,
    )
    fk_tip, fk_down = robot_arm_fk_tcp(joints, geom, tool_length_mm=tool_length)
    pos_err = math.dist(fk_tip, pos)
    nrm = math.sqrt(sum(v * v for v in axis)) or 1.0
    dot = max(-1.0, min(1.0, sum(a * (b / nrm) for a, b in zip(fk_down, axis))))
    append_sample_multi(
        samples,
        point,
        joints,
        machine,
        tool_length,
        sample_cls,
        singular=singular,
        fk_position_error=pos_err,
        fk_orientation_error=math.acos(dot),
        tool_tip_machine_mm=fk_tip,
    )


def _append_robot_group(
    new_points: list[Any],
    new_samples: list[Any],
    dep_pt: Any,
    trv_pt: Any,
    max_printed_z: float,
    nozzle: NozzleProfile,
    machine: MachineProfile,
    geom: Any,
    lim_map: Mapping[str, tuple[float | None, float | None]],
    tool_length: float,
    transform: RigidTransform | None,
    safe_clearance_mm: float,
    sample_cls: type[Any],
) -> dict[str, int]:
    lift_pad = max(2.0, 2.0 * nozzle.orifice_diameter_mm)
    base_z = max_printed_z if math.isfinite(max_printed_z) else dep_pt.position[2]
    safe_top_z = max(base_z + safe_clearance_mm + lift_pad, dep_pt.position[2], trv_pt.position[2])
    first = len(new_points)
    for _kind, wp in _robot_arm_transition_waypoints(dep_pt, trv_pt, safe_top_z):
        new_points.append(wp)
        _append_robot_sample(new_samples, wp, machine, geom, lim_map, tool_length, transform, sample_cls)
    return {"retract": first, "safe_depart": first + 1, "operation_change": first + 3, "safe_approach": len(new_points) - 1}


def _rebuild_robot_transition_result(
    toolpath: Any,
    trajectory: Any,
    machine: MachineProfile,
    new_points: list[Any],
    new_samples: list[Any],
    index_map: Mapping[int, int],
    event_positions: Mapping[int, Mapping[str, int]],
    groups: tuple[tuple[int, int], ...] | list[tuple[int, int]],
    *,
    suffix: str = "-machine-transition-v1",
) -> tuple[Any, Any]:
    from ..kinematics.xyzac import _motion_limit_issues
    from ..manufacturing.setup import IssueSeverity, ValidationIssue
    from ..manufacturing.toolpath import GeneratedToolpath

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
        f"{toolpath.toolpath_id}{suffix}",
        toolpath.operation_id,
        toolpath.coordinate_frame,
        tuple(new_points),
        tuple(new_events),
    )
    dropped = {"robot.wrist_singularity", "xyzac.velocity_limit_exceeded", "xyzac.acceleration_limit_exceeded"}
    retained = tuple(issue for issue in trajectory.issues if issue.code not in dropped)
    sing_count = sum(1 for sample in new_samples if sample.singular)
    sing_issues = (
        (
            ValidationIssue(
                "robot.wrist_singularity", IssueSeverity.WARNING,
                f"Detected {sing_count} wrist singularity step(s) near |J5| < 3.5 deg",
                {"count": sing_count},
            ),
        )
        if sing_count else ()
    )
    revised_trajectory = replace(
        trajectory,
        trajectory_id=f"{trajectory.trajectory_id}{suffix}",
        source_toolpath_id=revised_path.toolpath_id,
        samples=tuple(new_samples),
        issues=(*retained, *sing_issues, *_motion_limit_issues(new_samples, machine)),
    )
    return revised_path, revised_trajectory


def plan_robot_arm_operation_transitions(
    toolpath: Any,
    trajectory: Any,
    machine: MachineProfile,
    nozzle: NozzleProfile,
    groups: tuple[tuple[int, int], ...] | list[tuple[int, int]],
    *,
    safe_clearance_mm: float,
    T_workpiece_from_build: RigidTransform | None = None,
    checkpoint: Any = None,
) -> tuple[Any, Any]:
    """Insert vertical-lift/traverse/orient safe clearance bridges for 6R arms."""
    from ..kinematics.robot_arm import _joint_limits_map, extract_robot_geometry
    from ..kinematics.xyzac import MachineAxisSample

    geom, lim_map, points = extract_robot_geometry(machine), _joint_limits_map(machine), toolpath.points
    group_by_start = {start: end for start, end in groups}
    new_points: list[Any] = []
    new_samples: list[Any] = []
    index_map: dict[int, int] = {}
    event_positions: dict[int, dict[str, int]] = {}
    max_printed_z, time_shift, just_crossed, old_index = -math.inf, 0.0, False, 0
    while old_index < len(points):
        if checkpoint is not None and (old_index & 4095) == 0:
            checkpoint()
        if old_index in group_by_start:
            end = group_by_start[old_index]
            ev_map = _append_robot_group(
                new_points, new_samples, points[old_index], points[end - 1], max_printed_z,
                nozzle, machine, geom, lim_map, trajectory.tool_length_mm,
                T_workpiece_from_build, safe_clearance_mm, MachineAxisSample,
            )
            index_map[old_index] = ev_map["retract"]
            for skipped in range(old_index + 1, end):
                index_map[skipped] = ev_map["safe_approach"]
            event_positions[old_index], old_index, just_crossed = ev_map, end, True
            continue
        index_map[old_index] = len(new_points)
        point, old_sample = points[old_index], trajectory.samples[old_index]
        new_points.append(point)
        if point.point_type == "deposition":
            max_printed_z = max(max_printed_z, float(point.position[2]))
        if just_crossed:
            append_sample_multi(
                new_samples, point, old_sample.joint_positions, machine, trajectory.tool_length_mm,
                MachineAxisSample, singular=old_sample.singular,
                fk_position_error=old_sample.fk_position_error_mm,
                fk_orientation_error=old_sample.fk_orientation_error_rad,
                tool_tip_machine_mm=old_sample.tool_tip_machine_mm,
            )
            time_shift, just_crossed = new_samples[-1].time_s - old_sample.time_s, False
        else:
            new_samples.append(old_sample if time_shift == 0.0 else replace(old_sample, time_s=old_sample.time_s + time_shift))
        old_index += 1
    index_map[len(points)] = len(new_points)
    return _rebuild_robot_transition_result(
        toolpath, trajectory, machine, new_points, new_samples, index_map, event_positions, groups,
    )


def _robot_air_move_collides(
    toolpath: Any,
    index: int,
    prev_pt: Any,
    point: Any,
    trajectory: Any,
    machine: MachineProfile,
    nozzle: NozzleProfile,
    sections: tuple[tuple[float, float, float, float], ...],
    radius: float,
    profile: tuple[tuple[float, float], ...],
    printed_index: Any,
    transform: RigidTransform | None,
    sample_step_mm: float,
    checkpoint: Any,
) -> bool:
    from .tool_change_service import ToolChangeCollisionError, _check_printed_part, _sample_move

    before, after = trajectory.samples[index - 1].joint_positions, trajectory.samples[index].joint_positions
    samples = _sample_move(
        before, after, machine, trajectory.tool_length_mm, sections, transform,
        sample_step_mm, label=f"same_operation_direct:{prev_pt.point_id}->{point.point_id}", exempt_recent=False,
    )
    points = toolpath.points
    bond_w = (
        2.0 * nozzle.orifice_diameter_mm
        if index + 1 < len(points) and points[index + 1].point_type == "deposition" else 0.0
    )
    dep_w = 2.0 * nozzle.orifice_diameter_mm if prev_pt.point_type == "deposition" else 0.0
    try:
        _check_printed_part(
            toolpath, index, samples, radius, checkpoint=checkpoint,
            error_code="motion.non_deposition_travel_collision",
            bond_tip_window_mm=bond_w, depart_tip_window_mm=dep_w,
            move_length_mm=math.dist(prev_pt.position, point.position),
            bond_tip_max_overlap_mm=nozzle.orifice_diameter_mm / 4.0,
            nozzle_profile=profile, printed_index=printed_index,
        )
        return False
    except ToolChangeCollisionError:
        return True


def _robot_hop_waypoint(template: Any, point_id: str, clearance_mm: float) -> Any:
    pos = tuple(c - a * clearance_mm for c, a in zip(template.position, template.nozzle_axis))
    return replace(
        template, point_id=point_id, point_type="travel", position=pos,
        extrusion_role="none", bead_width_mm=None, layer_height_mm=None,
        material_volume_mm3=0.0, material_id=None, channel_id=None, issue_ids=(),
    )


def _append_robot_hop_pair(
    new_points: list[Any],
    new_samples: list[Any],
    prev_pt: Any,
    point: Any,
    safe_clearance_mm: float,
    machine: MachineProfile,
    geom: Any,
    lim_map: Mapping[str, tuple[float | None, float | None]],
    tool_length: float,
    transform: RigidTransform | None,
    sample_cls: type[Any],
) -> None:
    for wp in (
        _robot_hop_waypoint(prev_pt, f"{point.point_id}-hop-lift", safe_clearance_mm),
        _robot_hop_waypoint(point, f"{point.point_id}-hop-over", safe_clearance_mm),
    ):
        new_points.append(wp)
        _append_robot_sample(new_samples, wp, machine, geom, lim_map, tool_length, transform, sample_cls)


def plan_robot_arm_non_deposition_travels(
    toolpath: Any,
    trajectory: Any,
    machine: MachineProfile,
    nozzle: NozzleProfile,
    *,
    safe_clearance_mm: float,
    T_workpiece_from_build: RigidTransform | None = None,
    sample_step_mm: float = 0.5,
    checkpoint: Any = None,
) -> tuple[Any, Any]:
    """Insert outward-lifted Cartesian air-hops for colliding 6R same-op moves."""
    from ..kinematics.robot_arm import _joint_limits_map, extract_robot_geometry
    from ..kinematics.xyzac import MachineAxisSample
    from .printed_segment_index import _PrintedSegmentIndex
    from .tool_change_service import _nozzle_sections

    profile = nozzle.outer_profile_rz_mm or ((nozzle.orifice_diameter_mm / 2.0, 0.0),)
    sections = _nozzle_sections(profile)
    radius = max(s[0] for s in sections)
    printed_index = _PrintedSegmentIndex(toolpath, radius, checkpoint=checkpoint)
    geom, lim_map, points = extract_robot_geometry(machine), _joint_limits_map(machine), toolpath.points
    new_points: list[Any] = []
    new_samples: list[Any] = []
    index_map: dict[int, int] = {}
    have_dep, changed, time_shift = False, False, 0.0
    for index, point in enumerate(points):
        if checkpoint is not None and (index & 127) == 0:
            checkpoint()
        is_air = have_dep and point.point_type != "deposition" and "operation-transition" not in (points[index - 1].stage_id, point.stage_id)
        if is_air and _robot_air_move_collides(
            toolpath, index, points[index - 1], point, trajectory, machine, nozzle,
            sections, radius, profile, printed_index, T_workpiece_from_build, sample_step_mm, checkpoint,
        ):
            if not changed:
                changed = True
                new_points, new_samples = list(points[:index]), list(trajectory.samples[:index])
                index_map = {k: k for k in range(index)}
            _append_robot_hop_pair(
                new_points, new_samples, points[index - 1], point, safe_clearance_mm,
                machine, geom, lim_map, trajectory.tool_length_mm, T_workpiece_from_build, MachineAxisSample,
            )
            time_shift = new_samples[-1].time_s - trajectory.samples[index - 1].time_s
        if changed:
            index_map[index] = len(new_points)
            new_points.append(point)
            new_samples.append(replace(trajectory.samples[index], time_s=trajectory.samples[index].time_s + time_shift))
        have_dep = have_dep or point.point_type == "deposition"
    if not changed:
        return toolpath, trajectory
    index_map[len(points)] = len(new_points)
    return _rebuild_robot_transition_result(
        toolpath, trajectory, machine, new_points, new_samples, index_map, {}, (), suffix="-machine-air-v1",
    )


__all__ = [
    "append_sample_multi",
    "candidate_route_multi",
    "conservative_clearance_z_multi",
    "controller_profile_for_machine",
    "has_xyz_linear_axes",
    "linear_axes_for_machine",
    "machine_tool_pose_wp",
    "plan_robot_arm_non_deposition_travels",
    "plan_robot_arm_operation_transitions",
    "point_from_machine_multi",
    "rotary_axes_for_machine",
    "sample_move_general",
]
