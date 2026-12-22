"""Bounded, exact pose reuse across collision pairs in one simulation job."""

from __future__ import annotations

from collections import OrderedDict
from types import MappingProxyType
from typing import Mapping

from ..manufacturing.coordinates import Matrix4, RigidTransform
from ..manufacturing.machine import MachineProfile
from ..manufacturing.machine_helpers import (
    fast_rigid_transform as _fast_rigid,
    mul_matrix4 as _mul4,
)
from .contracts import SceneInstance, SimulationScene

__all__ = ["MotionPoseCache", "_fast_rigid", "_mul4"]


class MotionPoseCache:
    """Reuse FK for identical joint values; never quantize motion or cache failures."""

    def __init__(self, profile: MachineProfile, capacity: int = 2048) -> None:
        if capacity < 1:
            raise ValueError("pose cache capacity must be positive")
        self.profile = profile
        self.capacity = capacity
        self._fk: OrderedDict[tuple[tuple[str, float], ...], Mapping[str, RigidTransform]] = OrderedDict()
        self._parts: OrderedDict[tuple[RigidTransform, RigidTransform], RigidTransform] = OrderedDict()

    def fk(self, positions: Mapping[str, float]) -> Mapping[str, RigidTransform]:
        key = tuple(sorted(positions.items()))
        if key not in self._fk:
            value = self.profile.forward_kinematics(positions)
            self._fk[key] = MappingProxyType(value)
            if len(self._fk) > self.capacity:
                self._fk.popitem(last=False)
        self._fk.move_to_end(key)
        return self._fk[key]

    def transform(self, scene: SimulationScene, instance: SceneInstance,
                  fk: Mapping[str, RigidTransform]) -> RigidTransform:
        if instance.placement_status == "baked_source" and scene.T_machine_from_source is not None:
            mat: Matrix4 = scene.T_machine_from_source.matrix
            return _fast_rigid(mat, instance.instance_id.strip(), self.profile.root_link_id.strip())
        left = fk[instance.link_id]
        right = instance.T_link_from_part
        key = (left, right)
        if key not in self._parts:
            if left.source_frame and right.target_frame and left.source_frame != right.target_frame:
                self._parts[key] = left @ right
            else:
                self._parts[key] = _fast_rigid(
                    _mul4(left.matrix, right.matrix), right.source_frame, left.target_frame,
                )
            if len(self._parts) > self.capacity * 4:
                self._parts.popitem(last=False)
        self._parts.move_to_end(key)
        return self._parts[key]
