"""Deterministic scene pose and single-axis trial motion over MachineProfile FK."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Mapping

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from .contracts import SimulationScene


@dataclass(frozen=True, slots=True)
class ScenePose:
    joint_positions: Mapping[str, float]
    instance_transforms: Mapping[str, RigidTransform]
    tcp_transform: RigidTransform | None
    tcp_basis: str


def attach_tcp(
    scene: SimulationScene,
    profile: MachineProfile,
    T_tool_from_tcp: RigidTransform,
    *,
    basis: str = "visually_set",
) -> SimulationScene:
    if scene.machine_profile_id != profile.profile_id or profile.tool_link_id is None:
        raise ValueError("TCP requires the scene's machine tool link")
    if (T_tool_from_tcp.source_frame, T_tool_from_tcp.target_frame) != (
        "tcp",
        profile.tool_link_id,
    ):
        raise ValueError("TCP transform frames must be tcp -> tool link")
    return replace(scene, T_tool_from_tcp=T_tool_from_tcp, tcp_basis=basis)


def evaluate_scene_pose(
    scene: SimulationScene, profile: MachineProfile, positions: Mapping[str, float]
) -> ScenePose:
    if scene.machine_profile_id != profile.profile_id:
        raise ValueError("scene and machine profile differ")
    fk = profile.forward_kinematics(positions)
    instance_transforms: dict[str, RigidTransform] = {}
    for item in scene.instances:
        if item.link_id not in fk:
            raise ValueError(f"instance has unknown link: {item.instance_id}")
        if item.placement_status == "baked_source" and scene.T_machine_from_source is not None:
            instance_transforms[item.instance_id] = RigidTransform(
                scene.T_machine_from_source.matrix,
                source_frame=item.instance_id,
                target_frame=profile.root_link_id,
            )
        else:
            instance_transforms[item.instance_id] = fk[item.link_id] @ item.T_link_from_part
    tcp: RigidTransform | None = None
    if profile.tool_link_id is not None:
        datum = scene.T_tool_from_tcp or RigidTransform(
            RigidTransform.identity(profile.tool_link_id).matrix,
            source_frame="tcp",
            target_frame=profile.tool_link_id,
        )
        if datum.target_frame != profile.tool_link_id:
            raise ValueError("TCP transform target must match tool link")
        tcp = fk[profile.tool_link_id] @ datum
    return ScenePose(dict(positions), instance_transforms, tcp, scene.tcp_basis)


def trial_jog(
    scene: SimulationScene,
    profile: MachineProfile,
    initial_positions: Mapping[str, float],
    joint_id: str,
    delta: float,
) -> ScenePose:
    """Return a trial pose without changing the saved scene or prior pose."""

    if not math.isfinite(delta):
        raise ValueError("jog increment must be finite")
    if joint_id not in profile.joint_map:
        raise KeyError(f"unknown joint: {joint_id}")
    positions = dict(initial_positions)
    positions[joint_id] = positions.get(joint_id, 0.0) + delta
    return evaluate_scene_pose(scene, profile, positions)
