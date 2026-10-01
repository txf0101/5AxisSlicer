"""Bound unresolved nominal contact without qualifying it as collision free."""
from __future__ import annotations

from typing import Mapping

from ..manufacturing.machine import MachineProfile
from .contracts import SimulationScene
from .geometry import CollisionBody, CollisionGeometry
from .motion_bounds import displacement_bound
from .nominal_material import NominalMaterialBackend
from .nominal_plane_bound import NominalPlaneMotion


class NominalMaterialInterval:
    def __init__(self, scene: SimulationScene, profile: MachineProfile,
                 geometries: Mapping[str, CollisionGeometry],
                 backend: NominalMaterialBackend) -> None:
        self.profile, self.backend = profile, backend
        self.instances = {item.instance_id: item for item in scene.instances}
        self.by_child = {joint.child_link_id: joint for joint in profile.joints}
        self.geometries = geometries
        self._positions: tuple | None = None
        self._plane_motion: NominalPlaneMotion | None = None
        shape = geometries[backend.bead.bead_id]
        # Enclose the continuous nominal loft, including points outside its mesh.
        self.nominal_bound = CollisionGeometry(
            "sphere", (shape.radius_bound_mm + shape.approximation_mm,))

    def __call__(self, start: Mapping[str, float], end: Mapping[str, float],
                 width: float, tool: CollisionBody, material: CollisionBody) -> bool:
        bead = self.backend.bead
        if (tool.instance_id != self.backend.nozzle_id
                or material.instance_id != bead.bead_id or bead.sweep is None
                or bead.curve_error_mm <= 0 or self.backend._solids is None):
            return False
        points = self.backend.profile.outer_profile_rz_mm
        if not points or points[0][1] != 0 or any(z < 0 for _, z in points):
            return False
        instance = self.instances[tool.instance_id]
        link = instance.link_id
        while link in self.by_child:
            joint = self.by_child[link]
            if (joint.joint_type == "rotary"
                    and start[joint.joint_id] != end[joint.joint_id]):
                return False
            link = joint.parent_link_id
        relative = (tool.T_machine_from_body.inverse()
                    @ material.T_machine_from_body @ bead.T_link_from_bead().inverse())
        height = relative.translation[2] + bead.sweep.support_bound(
            relative.rotation[2], bead.u_start, bead.u_end)
        movement = displacement_bound(self.profile, instance,
            self.geometries[tool.instance_id], start, end, width)
        movement += displacement_bound(self.profile, self.instances[bead.bead_id],
            self.nominal_bound, start, end, width)
        positions = (tuple(start.items()), tuple(end.items()))
        if positions != self._positions:
            self._plane_motion = NominalPlaneMotion(self.profile, instance,
                self.instances[bead.bead_id], start, end)
            self._positions = positions
        assert self._plane_motion is not None
        directional = self._plane_motion.bound(tool, material, bead,
            self.nominal_bound.radius_bound_mm, width)
        if directional is not None:
            movement = min(movement, directional)
        # The fixed tool normal bounds plane height by world point displacement.
        # Every common point is above the nozzle's z=0 plane. A +z ray exits the
        # material supporting halfspace within height+movement. Its depth in
        # the material cannot survive subtracting curve_error in overlap_ball.
        # This proves only that the whole interval must remain unresolved.
        return height + movement + 1e-8 < bead.curve_error_mm
