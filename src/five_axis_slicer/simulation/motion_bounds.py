"""Conservative point displacement along an unwrapped machine joint interval."""

from __future__ import annotations

import math
from typing import Mapping

from ..manufacturing.machine import MachineProfile
from .contracts import SceneInstance
from .geometry import CollisionGeometry


def displacement_bound(profile: MachineProfile, instance: SceneInstance,
                       geometry: CollisionGeometry, start: Mapping[str, float],
                       end: Mapping[str, float], width: float) -> float:
    radius = geometry.radius_bound_mm
    radius += _translation_norm(instance.T_link_from_part.matrix)
    child = instance.link_id
    total = 0.0
    by_child = {joint.child_link_id: joint for joint in profile.joints}
    while child in by_child:
        joint = by_child[child]
        assert joint.T_parent_from_child_zero is not None
        radius += _translation_norm(joint.T_parent_from_child_zero.matrix)
        delta = abs(end[joint.joint_id] - start[joint.joint_id]) * width
        if joint.joint_type == "rotary":
            centre = math.sqrt(sum(v * v for v in joint.rotation_center_mm))
            total += delta * (radius + centre)
            radius += 2 * centre
        else:
            axis_norm = math.sqrt(sum(v * v for v in joint.axis_direction))
            total += delta * axis_norm
            radius += max(abs(start[joint.joint_id] + joint.zero_offset),
                          abs(end[joint.joint_id] + joint.zero_offset)) * axis_norm
        child = joint.parent_link_id
    return total + 1e-9


def _translation_norm(matrix: tuple[tuple[float, float, float, float], ...]) -> float:
    return math.sqrt(sum(row[3] * row[3] for row in matrix[:3]))
