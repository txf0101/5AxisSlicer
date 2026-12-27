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
    for idx in range(1, count + 1):
        frac = idx / count
        if delta_rot <= 1.0e-12:
            origin = tuple(first_o[i] + (last_o[i] - first_o[i]) * frac for i in range(3))
            axis = tuple(first_a[i] + (last_a[i] - first_a[i]) * frac for i in range(3))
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

    dep_xy = _side(depart_mode, before["X"], before["Y"])
    arr_xy = _side(approach_mode, after["X"], after["Y"])
    rel_h = min(0.8, max(0.4, safe_z - before["Z"]))
    route: list[tuple[str, dict[str, float]]] = [
        ("release", {"X": before["X"], "Y": before["Y"], "Z": before["Z"] + rel_h, **old})
    ]
    if depart_mode != "direct":
        route.append(("depart_side", {"X": dep_xy[0], "Y": dep_xy[1], "Z": before["Z"] + rel_h, **old}))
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


__all__ = [
    "append_sample_multi",
    "candidate_route_multi",
    "conservative_clearance_z_multi",
    "controller_profile_for_machine",
    "has_xyz_linear_axes",
    "linear_axes_for_machine",
    "machine_tool_pose_wp",
    "point_from_machine_multi",
    "rotary_axes_for_machine",
    "sample_move_general",
]
