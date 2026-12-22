"""Lazy nominal-solid narrow phase for a selected nozzle and rounded history.

Mesh bounds screen remote pairs. Only ambiguous or touching samples construct
OCCT solids. A zero intersection never certifies an entire moving interval.
"""
from __future__ import annotations

import math
from functools import lru_cache
from typing import Any

import numpy as np

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.resources import NozzleProfile
from .geometry import CollisionBody
from .material import DepositedBead
from .motion_pose import _fast_rigid, _mul4
from .nominal_rz_distance import rz_bead_lower_bound, top_patch_annulus_distance
from .overlap_witness import minimum_witness_radius, overlap_ball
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
        self._certified_valid = False

    def query(self, first: CollisionBody, second: CollisionBody,
              *, clearance_mm: float = 0) -> StaticQuery:
        fast = self._try_fast(first, second, clearance_mm)
        if fast is not None:
            return fast
        coarse = self.base.query(first, second, clearance_mm=clearance_mm)
        if (coarse.classification == "separated" and coarse.distance_mm is not None
                and coarse.distance_mm > clearance_mm + 2 * coarse.uncertainty_mm):
            return coarse
        if first.instance_id != self.nozzle_id or second.instance_id != self.bead.bead_id:
            return coarse
        return self._query_solids(first, second, coarse, clearance_mm)

    def _try_fast(self, first: CollisionBody, second: CollisionBody,
                  clearance_mm: float) -> StaticQuery | None:
        if (first.instance_id != self.nozzle_id or second.instance_id != self.bead.bead_id
                or not first.geometry.watertight or not second.geometry.watertight):
            return None
        fast, valid = _fast_nominal_query(
            self.profile, self.bead, first.T_machine_from_body,
            second.T_machine_from_body, clearance_mm,
        )
        self._certified_valid |= valid
        return fast

    def _query_solids(self, first: CollisionBody, second: CollisionBody,
                      coarse: StaticQuery, clearance_mm: float) -> StaticQuery:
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
    import cadquery as cq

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
    import cadquery as cq
    from .rounded_loft import rounded_ruled_solid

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
    import cadquery as cq
    from OCP.gp import gp_Trsf

    native = gp_Trsf()
    native.SetValues(*(value for row in transform.matrix[:3] for value in row))
    return shape.moved(cq.Location(native))


def _fast_nominal_query(profile: NozzleProfile, bead: DepositedBead,
                        world_from_tool: RigidTransform,
                        world_from_bead: RigidTransform,
                        clearance_mm: float) -> tuple[StaticQuery | None, bool]:
    """Certify exact nominal separation or under-tip error-band tangency without OCCT."""
    sweep = bead.sweep
    pts = profile.outer_profile_rz_mm
    if (sweep is None or not math.isfinite(clearance_mm) or clearance_mm < 0
            or len(pts) < 2 or pts[0][1] != 0 or pts[-1][1] <= 0):
        return None, False
    r_bore = profile.orifice_diameter_mm / 2
    if (any(z < 0 or r < r_bore for r, z in pts)
            or any(b[1] < a[1] for a, b in zip(pts[:-1], pts[1:]))):
        return None, False
    try:
        return _evaluate_fast_nominal(profile, bead, sweep, world_from_tool,
                                      world_from_bead, clearance_mm)
    except (ValueError, ZeroDivisionError, OverflowError):
        return None, False


def _inv4(m: Any) -> Any:
    r00, r01, r02, tx = m[0]
    r10, r11, r12, ty = m[1]
    r20, r21, r22, tz = m[2]
    return (
        (r00, r10, r20, -(r00 * tx + r10 * ty + r20 * tz)),
        (r01, r11, r21, -(r01 * tx + r11 * ty + r21 * tz)),
        (r02, r12, r22, -(r02 * tx + r12 * ty + r22 * tz)),
        (0.0, 0.0, 0.0, 1.0),
    )


@lru_cache(maxsize=4096)
def _bead_from_link_matrix(bead: DepositedBead) -> Any:
    return _inv4(bead.T_link_from_bead().matrix)


def _evaluate_fast_nominal(profile: NozzleProfile, bead: DepositedBead, sweep: Any,
                           world_from_tool: RigidTransform,
                           world_from_bead: RigidTransform,
                           clearance_mm: float) -> tuple[StaticQuery | None, bool]:
    vx = sweep.end_mm[0] - sweep.start_mm[0]
    vy = sweep.end_mm[1] - sweep.start_mm[1]
    vz = sweep.end_mm[2] - sweep.start_mm[2]
    vlen = math.sqrt(vx * vx + vy * vy + vz * vz)
    if vlen <= 1e-6:
        return None, False
    t = (vx / vlen, vy / vlen, vz / vlen)
    n0, n1 = _unit_vec(sweep.start_normal), _unit_vec(sweep.end_normal)
    if math.dist(n0, n1) >= 0.2:
        return None, False
    l0, l1 = _unit_vec(_cross_vec(n0, t)), _unit_vec(_cross_vec(n1, t))
    corr = sweep.nominal_width_adjustment()
    if min(sweep.start_width_mm + corr - sweep.start_height_mm,
           sweep.end_width_mm + corr - sweep.end_height_mm) < -1e-10:
        return None, False
    rmat = _mul4(_mul4(_inv4(world_from_tool.matrix), world_from_bead.matrix),
                 _bead_from_link_matrix(bead))
    rel = _fast_rigid(rmat, bead.link_id, world_from_tool.source_frame)
    uncertainty = bead.curve_error_mm + DISTANCE_TOLERANCE_MM
    need_sep = max(clearance_mm, 0.0) + uncertainty + 1e-9
    height = rmat[2][3] + sweep.support_bound(rmat[2][:3], bead.u_start, bead.u_end)
    r_bore = profile.orifice_diameter_mm / 2
    d_rz = max(-height, rz_bead_lower_bound(profile, sweep, corr, l0, n0, l1, n1, rel,
                                            bead.u_start, bead.u_end, need_sep))
    if d_rz > need_sep:
        return StaticQuery("separated", d_rz - 1e-9, uncertainty, "nominal_solid_distance"), True
    if not _cannot_overlap(bead, sweep, corr, vlen, height, clearance_mm):
        return None, False
    r_out = max(r_bore, profile.outer_profile_rz_mm[0][0] - 1e-8)
    r_in = min(r_out, r_bore + 1e-8)
    d_ann = top_patch_annulus_distance(sweep, corr, l0, n0, l1, n1, rel, rmat[2][:3],
                                       r_in, r_out, bead.u_start, bead.u_end, uncertainty)
    if d_ann is None:
        return None, False
    return StaticQuery("indeterminate", d_ann, uncertainty, "nominal_curve_annulus_error_band"), True


def _cannot_overlap(bead: DepositedBead, sweep: Any, corr: float,
                    vlen: float, height: float, clearance_mm: float) -> bool:
    if clearance_mm != 0:
        return False
    if bead.curve_error_mm > 0:
        limit = bead.curve_error_mm + 2.0 * (minimum_witness_radius(OVERLAP_TOLERANCE_MM3)
                                             + DISTANCE_TOLERANCE_MM)
        return height + 1e-8 < limit
    w_bound = max(sweep.start_width_mm, sweep.end_width_mm) + abs(corr) + 1e-6
    l_bound = vlen * (bead.u_end - bead.u_start) + max(sweep.start_height_mm, sweep.end_height_mm)
    return max(0.0, height + 1e-9) * w_bound * l_bound < 0.25 * OVERLAP_TOLERANCE_MM3


def _unit_vec(v: tuple[float, ...]) -> tuple[float, float, float]:
    norm = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if not math.isfinite(norm) or norm <= 1e-10:
        raise ValueError("degenerate section vector")
    return (v[0] / norm, v[1] / norm, v[2] / norm)


def _cross_vec(a: tuple[float, float, float],
               b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
