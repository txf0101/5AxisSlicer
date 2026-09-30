"""Bounded, exact pose reuse across collision pairs in one simulation job."""

from __future__ import annotations

from collections import OrderedDict
from types import MappingProxyType
from typing import Mapping

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from .contracts import SceneInstance, SimulationScene


class MotionPoseCache:
    """Reuse FK for identical joint values; never quantize motion or cache failures.

    The profile is immutable and owned by this cache. Instance transforms are
    keyed by their immutable placement, including baked source registration.
    Bounded caches avoid retaining every pose/bead on a long path.
    """

    def __init__(self, profile: MachineProfile, capacity: int = 256) -> None:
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
            return RigidTransform(scene.T_machine_from_source.matrix,
                                  source_frame=instance.instance_id,
                                  target_frame=self.profile.root_link_id)
        key = (fk[instance.link_id], instance.T_link_from_part)
        if key not in self._parts:
            self._parts[key] = key[0] @ key[1]
            if len(self._parts) > self.capacity * 4:
                self._parts.popitem(last=False)
        self._parts.move_to_end(key)
        return self._parts[key]
