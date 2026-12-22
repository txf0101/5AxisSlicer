"""Bound unresolved nominal contact without qualifying it as collision free."""
from __future__ import annotations

import math
from typing import Any, Mapping

import numpy as np

from ..manufacturing.machine import MachineProfile
from .contracts import SimulationScene
from .geometry import CollisionBody, CollisionGeometry
from .material import DepositedBead
from .motion_bounds import displacement_bound
from .nominal_material import DISTANCE_TOLERANCE_MM, OVERLAP_TOLERANCE_MM3, NominalMaterialBackend
from .nominal_plane_bound import NominalPlaneMotion
from .overlap_witness import minimum_witness_radius
from .screen_geometry import _meridian_hull

_WITNESS_MARGIN_MM = 2.0 * (minimum_witness_radius(OVERLAP_TOLERANCE_MM3) + DISTANCE_TOLERANCE_MM)


def _profile_halfspaces(points: tuple[tuple[float, float], ...]) -> list[tuple[float, float, float]]:
    """Outward (alpha_r, beta_z, c) supporting halfspaces of the revolved nozzle."""
    pts = np.asarray([(r, z) for r, z in points] + [(0.0, z) for _, z in points], dtype=float)
    hull = _meridian_hull(pts)
    if len(hull) < 3:
        return []
    out: list[tuple[float, float, float]] = []
    edges = np.roll(hull, -1, axis=0) - hull
    for edge in edges:
        norm = float(math.hypot(edge[0], edge[1]))
        if norm <= 1e-12:
            continue
        alpha, beta = float(edge[1] / norm), float(-edge[0] / norm)
        if alpha < -1e-12:
            continue
        alpha = max(0.0, alpha)
        c = float((alpha * pts[:, 0] + beta * pts[:, 1]).max()) + 1e-12
        out.append((alpha, beta, c))
    return out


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
        self.nominal_bound = CollisionGeometry(
            "sphere", (shape.radius_bound_mm + shape.approximation_mm,))
        self._halfspaces = _profile_halfspaces(backend.profile.outer_profile_rz_mm)

    def __call__(self, start: Mapping[str, float], end: Mapping[str, float],
                 width: float, tool: CollisionBody, material: CollisionBody) -> bool:
        return self._certify(start, end, width, tool, material, None, None, None)

    def certify_at(self, start: Mapping[str, float], end: Mapping[str, float],
                   lo: float, hi: float, sample_u: float,
                   tool: CollisionBody, material: CollisionBody) -> bool:
        return self._certify(start, end, hi - lo, tool, material, lo, hi, sample_u)

    def _certify(self, start: Mapping[str, float], end: Mapping[str, float],
                 width: float, tool: CollisionBody, material: CollisionBody,
                 lo: float | None, hi: float | None, sample_u: float | None) -> bool:
        bead = self.backend.bead
        if (tool.instance_id != self.backend.nozzle_id
                or material.instance_id != bead.bead_id or bead.sweep is None
                or bead.curve_error_mm <= 0
                or (self.backend._solids is None and not self.backend._certified_valid)):
            return False
        points = self.backend.profile.outer_profile_rz_mm
        if not points or points[0][1] != 0 or any(z < 0 for _, z in points):
            return False
        instance = self.instances[tool.instance_id]
        if self._tool_rotates(instance.link_id, start, end):
            return False
        limit = bead.curve_error_mm + _WITNESS_MARGIN_MM
        isotropic = self._isotropic_movement(instance, bead.bead_id, start, end, width)
        plane_motion = self._motion(instance, bead.bead_id, start, end)
        relative = (tool.T_machine_from_body.inverse()
                    @ material.T_machine_from_body @ bead.T_link_from_bead().inverse())
        tool_rot = np.asarray(tool.T_machine_from_body.rotation)
        rel_rot = np.asarray(relative.rotation)
        rel_tr = np.asarray(relative.translation)
        # First test the nozzle bottom plane u = (0, 0, -1), c = 0 (ray direction +z).
        if self._halfspace_certified(np.array([0.0, 0.0, 1.0]), 0.0, rel_rot, rel_tr,
                                     tool_rot, tool, material, bead, isotropic, plane_motion,
                                     width, lo, hi, sample_u, limit):
            return True
        return self._radial_certified(rel_rot, rel_tr, tool_rot, tool, material, bead,
                                      isotropic, plane_motion, width, lo, hi, sample_u, limit)

    def _tool_rotates(self, link: str, start: Mapping[str, float],
                      end: Mapping[str, float]) -> bool:
        while link in self.by_child:
            joint = self.by_child[link]
            if joint.joint_type == "rotary" and start[joint.joint_id] != end[joint.joint_id]:
                return True
            link = joint.parent_link_id
        return False

    def _isotropic_movement(self, instance: Any, bead_id: str, start: Mapping[str, float],
                            end: Mapping[str, float], width: float) -> float:
        movement = displacement_bound(self.profile, instance,
                                      self.geometries[instance.instance_id], start, end, width)
        return movement + displacement_bound(self.profile, self.instances[bead_id],
                                             self.nominal_bound, start, end, width)

    def _motion(self, instance: Any, bead_id: str, start: Mapping[str, float],
                end: Mapping[str, float]) -> NominalPlaneMotion:
        positions = (tuple(start.items()), tuple(end.items()))
        if positions != self._positions:
            self._plane_motion = NominalPlaneMotion(
                self.profile, instance, self.instances[bead_id], start, end,
            )
            self._positions = positions
        assert self._plane_motion is not None
        return self._plane_motion

    def _halfspace_certified(
        self, inward_tool: np.ndarray, c_tool: float, rel_rot: np.ndarray, rel_tr: np.ndarray,
        tool_rot: np.ndarray, tool: CollisionBody, material: CollisionBody,
        bead: DepositedBead, isotropic: float, plane_motion: NominalPlaneMotion,
        width: float, lo: float | None, hi: float | None, sample_u: float | None, limit: float,
    ) -> bool:
        assert bead.sweep is not None
        d_link = rel_rot.T @ inward_tool
        depth = c_tool + float(inward_tool @ rel_tr) + bead.sweep.support_bound(
            (float(d_link[0]), float(d_link[1]), float(d_link[2])), bead.u_start, bead.u_end,
        )
        if depth + 1e-8 >= limit:
            return False
        movement = isotropic
        directional = plane_motion.bound(
            tool, material, bead, self.nominal_bound.radius_bound_mm, width,
            lo=lo, hi=hi, sample_u=sample_u, direction_world=tool_rot @ inward_tool,
        )
        if directional is not None:
            movement = min(movement, directional)
        return depth + movement + 1e-8 < limit

    def _radial_certified(
        self, rel_rot: np.ndarray, rel_tr: np.ndarray, tool_rot: np.ndarray,
        tool: CollisionBody, material: CollisionBody, bead: DepositedBead,
        isotropic: float, plane_motion: NominalPlaneMotion, width: float,
        lo: float | None, hi: float | None, sample_u: float | None, limit: float,
    ) -> bool:
        assert bead.sweep is not None
        s_pt = rel_rot @ np.asarray(bead.sweep.start_mm) + rel_tr
        e_pt = rel_rot @ np.asarray(bead.sweep.end_mm) + rel_tr
        a_xy = (1.0 - bead.u_start) * s_pt[:2] + bead.u_start * e_pt[:2]
        b_xy = (1.0 - bead.u_end) * s_pt[:2] + bead.u_end * e_pt[:2]
        d_xy = b_xy - a_xy
        denom = max(float(d_xy @ d_xy), 1e-30)
        tau = min(1.0, max(0.0, -float(a_xy @ d_xy) / denom))
        p_xy = a_xy + tau * d_xy
        norm = float(math.hypot(p_xy[0], p_xy[1]))
        if norm <= 1e-12:
            return False
        ux, uy = float(p_xy[0] / norm), float(p_xy[1] / norm)
        for alpha, beta, c_tool in self._halfspaces:
            if alpha <= 1e-6:
                continue
            inward = np.array([-alpha * ux, -alpha * uy, -beta], dtype=float)
            if self._halfspace_certified(inward, c_tool, rel_rot, rel_tr, tool_rot, tool,
                                         material, bead, isotropic, plane_motion, width,
                                         lo, hi, sample_u, limit):
                return True
        return False
