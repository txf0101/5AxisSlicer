"""Directional plane-height bounds for affine and single-axis rigid motion."""
from __future__ import annotations

from typing import Mapping

import numpy as np

from ..manufacturing.machine import MachineProfile
from .contracts import SceneInstance
from .geometry import CollisionBody
from .material import DepositedBead


class NominalPlaneMotion:
    """The caller must establish a constant world normal for the tool plane."""

    def __init__(self, profile: MachineProfile, tool: SceneInstance, material: SceneInstance,
                 start: Mapping[str, float], end: Mapping[str, float]) -> None:
        by_child = {joint.child_link_id: joint for joint in profile.joints}
        active = []
        link = material.link_id
        while link in by_child:
            joint = by_child[link]
            if start[joint.joint_id] != end[joint.joint_id]:
                active.append(joint)
            link = joint.parent_link_id
        rotary = [joint for joint in active if joint.joint_type == "rotary"]
        self.supported = not rotary or len(active) == len(rotary) == 1
        self.rotary = bool(rotary)
        if not self.supported:
            return
        first, last = (profile.forward_kinematics(q) for q in (start, end))
        self.tool_delta = np.asarray((last[tool.link_id] @ tool.T_link_from_part).translation)
        self.tool_delta -= np.asarray((first[tool.link_id] @ tool.T_link_from_part).translation)
        if not rotary:
            self.relative_delta = np.asarray(last[material.link_id].translation)
            self.relative_delta -= np.asarray(first[material.link_id].translation) + self.tool_delta
            return
        joint = rotary[0]
        parent = first[joint.parent_link_id]
        self.axis = np.asarray(parent.rotation) @ np.asarray(joint.axis_direction)
        self.axis /= np.linalg.norm(self.axis)
        self.origin = np.asarray(parent.transform_point(joint.rotation_center_mm))
        self.delta = end[joint.joint_id] - start[joint.joint_id]

    def bound(self, tool: CollisionBody, material: CollisionBody, bead: DepositedBead,
              radius_mm: float, width: float) -> float | None:
        if not self.supported or bead.sweep is None:
            return None
        normal = np.asarray(tool.T_machine_from_body.rotation)[:, 2]
        if not self.rotary:
            return abs(float(normal @ self.relative_delta)) * width
        link = material.T_machine_from_body @ bead.T_link_from_bead().inverse()
        direction = np.cross(normal, self.axis) * self.delta
        local_direction = np.asarray(link.rotation).T @ direction
        constant = float(direction @ (np.asarray(link.translation) - self.origin)
                         - normal @ self.tool_delta)
        upper = constant + bead.sweep.support_bound(tuple(local_direction), bead.u_start, bead.u_end)
        lower = constant - bead.sweep.support_bound(tuple(-local_direction), bead.u_start, bead.u_end)
        velocity = max(abs(upper), abs(lower))
        radius = float(np.linalg.norm(np.asarray(material.T_machine_from_body.translation)
                                      - self.origin)) + radius_mm
        acceleration = float(np.linalg.norm(np.cross(normal, self.axis))) * self.delta**2 * radius
        # Taylor's bound applies to every fixed material point. Its first
        # derivative is enclosed by loft supports; its second derivative is
        # enclosed by the radius about the fixed world rotary axis. Using the
        # full interval width is conservative for endpoint and midpoint samples.
        return velocity * width + acceleration * width**2 / 2
