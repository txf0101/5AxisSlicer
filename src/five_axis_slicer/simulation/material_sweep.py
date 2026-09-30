"""Swept tool bounds in the material link, including rotary motion and error."""

from __future__ import annotations

from dataclasses import replace
from typing import Mapping

from ..manufacturing.machine import MachineProfile
from .contracts import SceneInstance, SimulationScene
from .geometry import CollisionGeometry, Point3
from .kinematics import evaluate_scene_pose
from .motion_bounds import displacement_bound


def collision_tools(scene: SimulationScene, geometries: Mapping[str, CollisionGeometry],
                    ) -> list[SceneInstance]:
    tools = [item for item in scene.instances if item.role == "tool"]
    for item in tools:
        geometry = geometries.get(item.instance_id)
        if geometry is None or not geometry.watertight:
            return []
    return tools


def rotary_sweep_bounds(
    scene: SimulationScene, profile: MachineProfile,
    geometries: Mapping[str, CollisionGeometry], tools: list[SceneInstance],
    start: Mapping[str, float], end: Mapping[str, float], link_id: str,
    material_margin_mm: float,
) -> tuple[Point3, Point3]:
    start = {joint.joint_id: start.get(joint.joint_id, 0.0) for joint in profile.joints}
    end = {joint.joint_id: end.get(joint.joint_id, 0.0) for joint in profile.joints}
    pose = evaluate_scene_pose(scene, profile, start)
    link_from_world = profile.forward_kinematics(start)[link_id].inverse()
    minimum, maximum = [float("inf")] * 3, [float("-inf")] * 3
    for tool in tools:
        geometry = geometries[tool.instance_id]
        local = link_from_world @ pose.instance_transforms[tool.instance_id]
        reference = replace(tool, link_id=link_id, T_link_from_part=local)
        # A virtual copy follows the material link and coincides with the tool
        # initially. The sum of their world displacement bounds encloses every
        # relative point displacement, since a rigid inverse preserves distance.
        bound = displacement_bound(profile, reference, geometry, start, end, 1.0)
        if tool.placement_status != "baked_source" or scene.T_machine_from_source is None:
            bound += displacement_bound(profile, tool, geometry, start, end, 1.0)
        pad = bound + geometry.radius_bound_mm + geometry.approximation_mm
        pad += material_margin_mm + 1e-6
        for axis in range(3):
            minimum[axis] = min(minimum[axis], local.translation[axis] - pad)
            maximum[axis] = max(maximum[axis], local.translation[axis] + pad)
    return (minimum[0], minimum[1], minimum[2]), (maximum[0], maximum[1], maximum[2])
