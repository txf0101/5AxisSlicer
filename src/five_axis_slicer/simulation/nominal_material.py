"""Lazy nominal-solid narrow phase for a selected nozzle and rounded history.

Mesh bounds screen remote pairs. Only ambiguous or touching samples construct
OCCT solids. A zero intersection never certifies an entire moving interval.
"""
from __future__ import annotations

import math
from functools import lru_cache
from typing import Any

import cadquery as cq
import numpy as np
from OCP.gp import gp_Trsf

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.resources import NozzleProfile
from .geometry import CollisionBody
from .material import DepositedBead
from .rounded_loft import rounded_ruled_solid
from .overlap_witness import overlap_ball
from .static_collision import CollisionBackend, StaticQuery

DISTANCE_TOLERANCE_MM = 1e-7
OVERLAP_TOLERANCE_MM3 = 1e-9


class NominalMaterialBackend:
    """Scoped to one material pair; preserves the shared FCL broad query cache."""

    backend_id = "occt-7.8-nominal-material-v3"

    def __init__(self, base: CollisionBackend, nozzle_id: str,
                 profile: NozzleProfile, bead: DepositedBead) -> None:
        self.base, self.nozzle_id = base, nozzle_id
        self.profile, self.bead = profile, bead
        self._solids: tuple[Any, Any] | None = None

    def query(self, first: CollisionBody, second: CollisionBody,
              *, clearance_mm: float = 0) -> StaticQuery:
        coarse = self.base.query(first, second, clearance_mm=clearance_mm)
        if (coarse.classification == "separated" and coarse.distance_mm is not None
                and coarse.distance_mm > clearance_mm + 2 * coarse.uncertainty_mm):
            return coarse
        if first.instance_id != self.nozzle_id or second.instance_id != self.bead.bead_id:
            return coarse
        try:
            if self._solids is None:
                self._solids = nozzle_solid(self.profile), rounded_bead_solid(self.bead)
            tool = moved(self._solids[0], first.T_machine_from_body)
            material = moved(self._solids[1], second.T_machine_from_body)
            distance = float(tool.distance(material))
            if not math.isfinite(distance) or distance < 0:
                raise ValueError("nominal solid distance unavailable")
            uncertainty = self.bead.curve_error_mm+DISTANCE_TOLERANCE_MM
            if distance > max(clearance_mm, 0) + uncertainty:
                return StaticQuery("separated", distance, uncertainty,
                                   "nominal_solid_distance")
            common = tool.intersect(material)
            if not common.isValid():
                raise ValueError("nominal solid intersection invalid")
            volume = sum(s.Volume(1e-10) for s in common.Solids())
            if volume > OVERLAP_TOLERANCE_MM3:
                return self._positive_overlap(tool, material, common, uncertainty)
            return StaticQuery("indeterminate", distance, uncertainty,
                               "nominal_touch_or_subthreshold_overlap")
        except (ValueError, RuntimeError, TypeError):
            return StaticQuery("indeterminate", None, coarse.uncertainty_mm,
                               "nominal_solid_refinement_unavailable")

    def _positive_overlap(self, tool: Any, material: Any, common: Any,
                          uncertainty: float) -> StaticQuery:
        if self.bead.curve_error_mm > 0:
            point = overlap_ball(tool, material, common, self.bead.curve_error_mm,
                                 DISTANCE_TOLERANCE_MM, OVERLAP_TOLERANCE_MM3)
            if point is None:
                return StaticQuery("indeterminate", 0, uncertainty,
                                   "nominal_curve_overlap_inside_error_band")
            return StaticQuery("collision", 0, uncertainty,
                               "nominal_curve_robust_overlap_ball", point)
        return StaticQuery("collision", 0, DISTANCE_TOLERANCE_MM,
                           "nominal_positive_solid_overlap", common.Center().toTuple())

    def ccd_translation(self, first_start: CollisionBody, first_end: CollisionBody,
                        second_start: CollisionBody, second_end: CollisionBody) -> None:
        # Primitive FCL CCD cannot certify motion of these nominal solids.
        return None


@lru_cache(maxsize=32)
def nozzle_solid(profile: NozzleProfile) -> Any:
    points = profile.outer_profile_rz_mm
    if not points or points[0][1] != 0:
        raise ValueError("nominal nozzle requires the saved tip-based R-Z profile")
    wire = [(0, points[0][1]), *points, (0, points[-1][1])]
    outer = cq.Workplane("XZ").polyline(wire).close().revolve(360, (0, 0), (0, 1)).val()
    assert isinstance(outer, cq.Shape)
    # The project's nominal CAD oracle uses a straight orifice. This assumption
    # remains a source qualification; it does not supply measured internal CAD.
    bore = cq.Solid.makeCylinder(profile.orifice_diameter_mm / 2, points[-1][1])
    solid = outer.cut(bore)
    if not solid.isValid():
        raise ValueError("nominal nozzle solid is invalid")
    return solid


@lru_cache(maxsize=256)
def rounded_bead_solid(bead: DepositedBead) -> Any:
    sweep = bead.sweep
    if sweep is None:
        raise ValueError("legacy bead has no nominal rounded definition")
    n0, n1 = np.asarray(sweep.start_normal), np.asarray(sweep.end_normal)
    n0, n1 = n0 / np.linalg.norm(n0), n1 / np.linalg.norm(n1)
    if sweep.nominal_material_mm3 is not None or np.linalg.norm(n0-n1) > 1e-8:
        return moved(rounded_ruled_solid(sweep, bead.u_start, bead.u_end),
                     bead.T_link_from_bead().inverse())
    correction = sweep.nominal_width_adjustment()
    vector = np.asarray(sweep.end_mm) - np.asarray(sweep.start_mm)
    length = float(np.linalg.norm(vector))
    lateral = np.cross(n0, vector / length)
    lateral /= np.linalg.norm(lateral)
    cap_normal = np.cross(lateral, n0)
    h0, h1 = sweep.start_height_mm, sweep.end_height_mm
    w0, w1 = sweep.start_width_mm, sweep.end_width_mm
    wires: list[cq.Wire] = []
    for u in (bead.u_start, bead.u_end):
        center = np.asarray(sweep.start_mm) + u * vector
        height, width = (1-u)*h0 + u*h1, (1-u)*w0 + u*w1 + correction
        plane = cq.Plane(origin=tuple(center), xDir=tuple(lateral), normal=tuple(cap_normal))
        section = cq.Workplane(plane)
        wire = (section.circle(height/2) if abs(width-height) < 1e-10 else
                section.slot2D(width, height)).val()
        assert isinstance(wire, cq.Wire)
        wires.append(wire)
    solid = cq.Solid.makeLoft(wires, True)
    if not solid.isValid():
        raise ValueError("nominal rounded bead is invalid")
    return moved(solid, bead.T_link_from_bead().inverse())


def moved(shape: Any, transform: RigidTransform) -> Any:
    native = gp_Trsf()
    native.SetValues(*(value for row in transform.matrix[:3] for value in row))
    return shape.moved(cq.Location(native))
