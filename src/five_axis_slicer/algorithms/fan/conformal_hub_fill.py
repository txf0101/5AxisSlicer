"""Generalized conformal hub slicing, local-axis alignment, and clearance arcs.

Supports cylindrical, conical, curved (dome/ogive), stepped hubs, and
single-body boolean-unioned impellers/blisks for both B-Rep CAD shapes and
tessellated triangle meshes.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Any

import numpy as np

from ...manufacturing.coordinates import RigidTransform
from ...manufacturing.fff_physics import ColdGraftingInterfaceSpec, max_nongouging_tilt_rad
from ...models import CadModel, Vector3

_EPSILON = 1.0e-9
_MIN_RADIUS_MM = 1.0e-3


def is_identity_rigid(transform: RigidTransform | None, tol: float = 1.0e-9) -> bool:
    """Return True when *transform* is None or equal to identity within *tol*."""
    if transform is None:
        return True
    m = transform.matrix
    for r in range(3):
        for c in range(4):
            expected = 1.0 if r == c else 0.0
            if abs(m[r][c] - expected) > tol:
                return False
    return True


def build_axis_alignment_transform(
    axis_origin_mm: Vector3,
    axis_direction: Vector3,
    *,
    source_frame: str = "build",
    target_frame: str = "local",
) -> RigidTransform:
    """Return rigid transform mapping (axis_origin_mm, axis_direction) -> ((0,0,0), +Z)."""
    length = math.sqrt(sum(v * v for v in axis_direction))
    if not math.isfinite(length) or length <= _EPSILON:
        raise ValueError("axis_direction must be finite and non-zero")
    uz = (axis_direction[0] / length, axis_direction[1] / length, axis_direction[2] / length)
    ox, oy, oz = (float(axis_origin_mm[0]), float(axis_origin_mm[1]), float(axis_origin_mm[2]))
    if (
        abs(ox) <= _EPSILON
        and abs(oy) <= _EPSILON
        and abs(oz) <= _EPSILON
        and abs(uz[0]) <= _EPSILON
        and abs(uz[1]) <= _EPSILON
        and abs(uz[2] - 1.0) <= _EPSILON
    ):
        return RigidTransform.identity(source_frame)
    # Build orthonormal basis (ux, uy, uz) with minimal tilt from +X/+Y.
    seed = (1.0, 0.0, 0.0) if abs(uz[0]) < 0.9 else (0.0, 1.0, 0.0)
    proj = seed[0] * uz[0] + seed[1] * uz[1] + seed[2] * uz[2]
    rx, ry, rz = seed[0] - proj * uz[0], seed[1] - proj * uz[1], seed[2] - proj * uz[2]
    rlen = math.sqrt(rx * rx + ry * ry + rz * rz)
    ux = (rx / rlen, ry / rlen, rz / rlen)
    uy = (
        uz[1] * ux[2] - uz[2] * ux[1],
        uz[2] * ux[0] - uz[0] * ux[2],
        uz[0] * ux[1] - uz[1] * ux[0],
    )
    # Rows of R are ux, uy, uz so R @ uz = (0, 0, 1).
    tx = -(ux[0] * ox + ux[1] * oy + ux[2] * oz)
    ty = -(uy[0] * ox + uy[1] * oy + uy[2] * oz)
    tz = -(uz[0] * ox + uz[1] * oy + uz[2] * oz)
    return RigidTransform.from_rotation_translation(
        (ux, uy, uz),
        (tx, ty, tz),
        source_frame=source_frame,
        target_frame=target_frame,
    )


def compose_rigid(first: RigidTransform, second: RigidTransform) -> RigidTransform:
    """Return transform applying *first* then *second*."""
    a = first.matrix
    b = second.matrix
    rot = tuple(
        tuple(sum(b[r][k] * a[k][c] for k in range(3)) for c in range(3))
        for r in range(3)
    )
    trans = tuple(
        sum(b[r][k] * a[k][3] for k in range(3)) + b[r][3]
        for r in range(3)
    )
    return RigidTransform.from_rotation_translation(
        rot,  # type: ignore[arg-type]
        trans,  # type: ignore[arg-type]
        source_frame=first.source_frame,
        target_frame=second.target_frame,
    )


def _to_gp_trsf(transform: RigidTransform) -> Any:
    from OCP.gp import gp_Trsf

    m = transform.matrix
    trsf = gp_Trsf()
    trsf.SetValues(
        m[0][0], m[0][1], m[0][2], m[0][3],
        m[1][0], m[1][1], m[1][2], m[1][3],
        m[2][0], m[2][1], m[2][2], m[2][3],
    )
    return trsf


def _transform_shape(shape: Any, trsf: Any) -> Any:
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform

    builder = BRepBuilderAPI_Transform(shape, trsf, True)
    builder.Build()
    return builder.Shape()


def transform_cad_model_shapes(
    model: CadModel,
    transform: RigidTransform,
) -> CadModel:
    """Return a shallow CadModel copy with OCCT shapes transformed by *transform*."""
    if is_identity_rigid(transform):
        return model
    trsf = _to_gp_trsf(transform)
    new_shapes = {bid: _transform_shape(shp, trsf) for bid, shp in model.shapes.items()}
    new_faces = {fid: _transform_shape(shp, trsf) for fid, shp in model.face_shapes.items()}
    new_edges = {eid: _transform_shape(shp, trsf) for eid, shp in model.edge_shapes.items()}
    return replace(
        model,
        shapes=new_shapes,
        face_shapes=new_faces,
        edge_shapes=new_edges,
    )


@dataclass(frozen=True, slots=True)
class MeridionalProfile:
    """1D meridional hub profile r_hub(z) along local +Z."""

    z_mm: tuple[float, ...]
    r_mm: tuple[float, ...]
    is_cylindrical: bool = False

    def __post_init__(self) -> None:
        if len(self.z_mm) < 2 or len(self.z_mm) != len(self.r_mm):
            raise ValueError("MeridionalProfile requires >= 2 matching (z, r) samples")

    @property
    def z_min(self) -> float:
        return self.z_mm[0]

    @property
    def z_max(self) -> float:
        return self.z_mm[-1]

    @property
    def r_min(self) -> float:
        return min(self.r_mm)

    @property
    def r_max(self) -> float:
        return max(self.r_mm)

    @property
    def is_conical(self) -> bool:
        if self.is_cylindrical or len(self.z_mm) < 2:
            return False
        z0, z1 = self.z_mm[0], self.z_mm[-1]
        r0, r1 = self.r_mm[0], self.r_mm[-1]
        span = max(z1 - z0, _EPSILON)
        return all(
            abs(r - (r0 + (r1 - r0) * (z - z0) / span)) <= 0.05
            for z, r in zip(self.z_mm, self.r_mm, strict=True)
        )

    def radius_at(self, z_val: float) -> float:
        """Linearly interpolate r_hub(z), clamped at ends and >= _MIN_RADIUS_MM."""
        if z_val <= self.z_mm[0]:
            return max(_MIN_RADIUS_MM, self.r_mm[0])
        if z_val >= self.z_mm[-1]:
            return max(_MIN_RADIUS_MM, self.r_mm[-1])
        z_arr = np.asarray(self.z_mm, dtype=np.float64)
        r_arr = np.asarray(self.r_mm, dtype=np.float64)
        return max(_MIN_RADIUS_MM, float(np.interp(z_val, z_arr, r_arr)))

    def normal_rz(self, idx: int) -> tuple[float, float]:
        """Return outward unit meridional normal (nr, nz) at sample *idx*."""
        n = len(self.z_mm)
        lo = max(0, idx - 1)
        hi = min(n - 1, idx + 1)
        dr = self.r_mm[hi] - self.r_mm[lo]
        dz = self.z_mm[hi] - self.z_mm[lo]
        length = math.hypot(dz, dr)
        if length <= _EPSILON:
            return (1.0, 0.0)
        # Tangent is (dr, dz) in (r, z); outward normal pointing +r is (dz, -dr).
        return (dz / length, -dr / length)

    def normal_at_z(self, z_val: float) -> tuple[float, float]:
        """Return outward unit meridional normal (nr, nz) nearest *z_val*."""
        best = min(range(len(self.z_mm)), key=lambda i: abs(self.z_mm[i] - z_val))
        return self.normal_rz(best)

    def offset_shell(self, offset_mm: float) -> "MeridionalProfile":
        """Offset profile along outward meridional normal by *offset_mm* (r >= 1e-3 mm)."""
        new_z: list[float] = []
        new_r: list[float] = []
        for idx, (z_val, r_val) in enumerate(zip(self.z_mm, self.r_mm, strict=True)):
            nr, nz = self.normal_rz(idx)
            new_r.append(max(_MIN_RADIUS_MM, r_val + offset_mm * nr))
            new_z.append(z_val + offset_mm * nz)
        # Ensure monotonically non-decreasing z for stable interpolation.
        order = sorted(range(len(new_z)), key=lambda i: new_z[i])
        oz = tuple(new_z[i] for i in order)
        or_ = tuple(new_r[i] for i in order)
        if len(oz) < 2 or oz[-1] - oz[0] <= _EPSILON:
            return MeridionalProfile(self.z_mm, tuple(max(_MIN_RADIUS_MM, r + offset_mm) for r in self.r_mm), self.is_cylindrical)
        return MeridionalProfile(oz, or_, self.is_cylindrical)


def extract_hub_meridional_profile(
    hub_shape: Any,
    *,
    z_samples: int = 49,
    azimuth_samples: int = 36,
    is_single_body_blisk: bool = False,
) -> MeridionalProfile:
    """Extract 1D meridional profile r_hub(z) from a hub solid or single-body impeller.

    For a single-body boolean-unioned impeller/blisk, computes the axisymmetric
    inscribed core envelope ``r_hub(z) = min_theta r_body(z, theta)`` via
    multi-azimuth radial sampling.
    """
    from .mesh_cylindrical import _get_cached_mesh

    mesh = _get_cached_mesh(hub_shape)
    if len(mesh.verts) == 0:
        raise ValueError("fan.hub_profile_empty_mesh")
    z_arr = mesh.verts[:, 2]
    r_arr = mesh.r_verts
    z_lo = float(z_arr.min())
    z_hi = float(z_arr.max())
    if z_hi - z_lo <= _EPSILON:
        r_const = max(_MIN_RADIUS_MM, float(np.median(r_arr)))
        return MeridionalProfile((z_lo, z_lo + 1.0), (r_const, r_const), is_cylindrical=True)
    n_bins = max(2, int(z_samples))
    edges = np.linspace(z_lo, z_hi, n_bins + 1)
    centers = 0.5 * (edges[:-1] + edges[1:])
    sampled_r = _sample_radial_bins(
        mesh.verts, r_arr, edges, azimuth_samples, is_single_body_blisk
    )
    valid = np.isfinite(sampled_r)
    if int(valid.sum()) < 2:
        r_const = max(_MIN_RADIUS_MM, float(np.percentile(r_arr, 5 if is_single_body_blisk else 50)))
        return MeridionalProfile((z_lo, z_hi), (r_const, r_const), is_cylindrical=True)
    z_out = centers[valid]
    r_out = np.interp(centers, z_out, sampled_r[valid])
    r_out = np.maximum(r_out, _MIN_RADIUS_MM)
    is_cyl = float(r_out.max() - r_out.min()) <= 0.05
    return MeridionalProfile(
        tuple(float(v) for v in centers),
        tuple(float(v) for v in r_out),
        is_cylindrical=is_cyl,
    )


def _sample_radial_bins(
    verts: np.ndarray,
    r_arr: np.ndarray,
    edges: np.ndarray,
    azimuth_samples: int,
    is_single_body_blisk: bool,
) -> np.ndarray:
    n_bins = len(edges) - 1
    out = np.full(n_bins, np.nan, dtype=np.float64)
    z_arr = verts[:, 2]
    theta_arr = np.arctan2(verts[:, 1], verts[:, 0])
    n_az = max(8, int(azimuth_samples))
    for i in range(n_bins):
        lo, hi = edges[i], edges[i + 1]
        mask = (z_arr >= lo) & (z_arr <= hi if i == n_bins - 1 else z_arr < hi)
        if not np.any(mask):
            continue
        r_slice = r_arr[mask]
        if is_single_body_blisk:
            t_slice = theta_arr[mask]
            # Per-azimuth minimum radial envelope, then low percentile rejects inner bore artifacts.
            az_idx = np.clip(
                ((t_slice + math.pi) / math.tau * n_az).astype(np.int32), 0, n_az - 1
            )
            az_mins = [float(r_slice[az_idx == k].min()) for k in range(n_az) if np.any(az_idx == k)]
            out[i] = min(az_mins) if az_mins else float(r_slice.min())
        else:
            out[i] = float(np.median(r_slice))
    return out


def build_conformal_brep_surface(profile: MeridionalProfile) -> Any:
    """Construct an OCCT analytical or revolution surface for *profile* (r >= 1e-3 mm)."""
    from OCP.Geom import (
        Geom_BSplineCurve,
        Geom_ConicalSurface,
        Geom_CylindricalSurface,
        Geom_SurfaceOfRevolution,
    )
    from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
    from OCP.TColgp import TColgp_Array1OfPnt
    from OCP.gp import gp_Ax1, gp_Ax3, gp_Dir, gp_Pnt

    if profile.is_cylindrical:
        radius = max(_MIN_RADIUS_MM, 0.5 * (profile.r_min + profile.r_max))
        return Geom_CylindricalSurface(gp_Ax3(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), radius)
    if profile.is_conical:
        r0 = max(_MIN_RADIUS_MM, profile.r_mm[0])
        r1 = max(_MIN_RADIUS_MM, profile.r_mm[-1])
        dz = max(_EPSILON, profile.z_mm[-1] - profile.z_mm[0])
        semi = math.atan2(r1 - r0, dz)
        if abs(semi) > 1.0e-5 and abs(semi) < math.pi * 0.499:
            return Geom_ConicalSurface(
                gp_Ax3(gp_Pnt(0, 0, profile.z_mm[0]), gp_Dir(0, 0, 1)), semi, r0
            )
    n = len(profile.z_mm)
    poles = TColgp_Array1OfPnt(1, n)
    for idx, (z_val, r_val) in enumerate(zip(profile.z_mm, profile.r_mm, strict=True), 1):
        poles.SetValue(idx, gp_Pnt(max(_MIN_RADIUS_MM, r_val), 0.0, z_val))
    degree = 1
    knots = TColStd_Array1OfReal(1, n)
    mults = TColStd_Array1OfInteger(1, n)
    for idx in range(1, n + 1):
        knots.SetValue(idx, float(idx - 1))
        mults.SetValue(idx, 2 if idx in (1, n) else 1)
    meridian = Geom_BSplineCurve(poles, knots, mults, degree)
    return Geom_SurfaceOfRevolution(meridian, gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)))


def conformal_tool_axis(
    point: Vector3,
    shell_normal_rz: tuple[float, float],
    *,
    blade_lean_rad: float = 0.0,
    max_tilt_rad: float | None = None,
    nozzle_tip_outer_radius_mm: float = 0.6,
    orifice_radius_mm: float = 0.2,
    layer_height_mm: float = 0.2,
    local_curvature_inv_mm: float = 0.0,
) -> Vector3:
    """Return deposition tool axis along -n_shell with bounded blade-lean tilt."""
    r = math.hypot(point[0], point[1])
    if r <= _EPSILON:
        return (0.0, 0.0, -1.0)
    ur = (point[0] / r, point[1] / r, 0.0)
    nr, nz = shell_normal_rz
    nlen = math.hypot(nr, nz)
    nr, nz = (1.0, 0.0) if nlen <= _EPSILON else (nr / nlen, nz / nlen)
    # Outward shell normal is (ur * nr, nz); nozzle points inward along -n_shell.
    nx, ny, nzz = ur[0] * nr, ur[1] * nr, nz
    if abs(blade_lean_rad) > _EPSILON:
        ng_limit = max_nongouging_tilt_rad(
            nozzle_tip_outer_radius_mm, orifice_radius_mm, layer_height_mm, local_curvature_inv_mm
        )
        cap = ng_limit if max_tilt_rad is None else min(ng_limit, max(0.0, float(max_tilt_rad)))
        lean = max(-cap, min(cap, float(blade_lean_rad)))
        # Rotate outward normal toward tangential direction (-sin θ, cos θ, 0).
        ut = (-ur[1], ur[0], 0.0)
        cl, sl = math.cos(lean), math.sin(lean)
        nx, ny, nzz = nx * cl + ut[0] * sl, ny * cl + ut[1] * sl, nzz * cl
    mag = math.sqrt(nx * nx + ny * ny + nzz * nzz)
    if mag <= _EPSILON:
        return (-ur[0], -ur[1], 0.0)
    return (-nx / mag, -ny / mag, -nzz / mag)


def cold_grafting_layer_overrides(
    spec: ColdGraftingInterfaceSpec | None,
    layer_index: int,
    base_feedrate_mm_min: float,
) -> dict[str, Any]:
    """Return feedrate/flow/fan metadata overrides for blade layer *layer_index*."""
    if spec is None or not spec.enabled or layer_index >= spec.interface_layers:
        return {"feedrate_mm_min": base_feedrate_mm_min}
    return {
        "feedrate_mm_min": base_feedrate_mm_min * spec.speed_factor,
        "cold_grafting": spec.to_json(),
    }


def safe_radial_clearance_arc(
    start: Vector3,
    end: Vector3,
    clearance_radius_mm: float,
    *,
    max_angle_deg: float = 10.0,
) -> tuple[Vector3, ...]:
    """Build radial depart + azimuthal arc (<= *max_angle_deg* steps) + radial approach."""
    r0 = math.hypot(start[0], start[1])
    r1 = math.hypot(end[0], end[1])
    r_arc = max(r0, r1, float(clearance_radius_mm))
    a0 = math.atan2(start[1], start[0])
    a1 = math.atan2(end[1], end[0])
    delta = math.remainder(a1 - a0, math.tau)
    step_rad = math.radians(max(1.0, float(max_angle_deg)))
    count = max(1, math.ceil(abs(delta) / step_rad))
    arc = tuple(
        (
            r_arc * math.cos(a0 + delta * i / count),
            r_arc * math.sin(a0 + delta * i / count),
            start[2] + (end[2] - start[2]) * i / count,
        )
        for i in range(count + 1)
    )
    return (start, *arc, end)


def safe_spherical_clearance_arc(
    start: Vector3,
    end: Vector3,
    center: Vector3,
    clearance_radius_mm: float,
    *,
    max_angle_deg: float = 10.0,
) -> tuple[Vector3, ...]:
    """Build spherical clearance arc outside *clearance_radius_mm* (<= *max_angle_deg* steps)."""
    v0 = (start[0] - center[0], start[1] - center[1], start[2] - center[2])
    v1 = (end[0] - center[0], end[1] - center[1], end[2] - center[2])
    n0 = math.sqrt(v0[0] * v0[0] + v0[1] * v0[1] + v0[2] * v0[2])
    n1 = math.sqrt(v1[0] * v1[0] + v1[1] * v1[1] + v1[2] * v1[2])
    r_arc = max(n0, n1, float(clearance_radius_mm))
    if n0 <= _EPSILON or n1 <= _EPSILON:
        return (start, end)
    u0 = (v0[0] / n0, v0[1] / n0, v0[2] / n0)
    u1 = (v1[0] / n1, v1[1] / n1, v1[2] / n1)
    dot = max(-1.0, min(1.0, u0[0] * u1[0] + u0[1] * u1[1] + u0[2] * u1[2]))
    angle = math.acos(dot)
    step_rad = math.radians(max(1.0, float(max_angle_deg)))
    count = max(1, math.ceil(angle / step_rad))
    sin_a = math.sin(angle)
    arc: list[Vector3] = []
    for i in range(count + 1):
        t = i / count
        if sin_a <= 1.0e-6:
            d = (
                u0[0] + (u1[0] - u0[0]) * t,
                u0[1] + (u1[1] - u0[1]) * t,
                u0[2] + (u1[2] - u0[2]) * t,
            )
            dl = math.sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]) or 1.0
            d = (d[0] / dl, d[1] / dl, d[2] / dl)
        else:
            w0 = math.sin((1.0 - t) * angle) / sin_a
            w1 = math.sin(t * angle) / sin_a
            d = (w0 * u0[0] + w1 * u1[0], w0 * u0[1] + w1 * u1[1], w0 * u0[2] + w1 * u1[2])
        arc.append((center[0] + d[0] * r_arc, center[1] + d[1] * r_arc, center[2] + d[2] * r_arc))
    return (start, *arc, end)


def conformal_shell_section(
    shape: Any,
    profile: MeridionalProfile,
    offset_mm: float = 0.0,
    *,
    sample_segments: int = 128,
    seam_center_rad: float = 0.0,
) -> Any:
    """Section *shape* with hub-conformal offset shell (mesh iso-contour + OCCT fallback)."""
    from ..planar.offset import _self_intersects
    from ..planar.region import PlanarSliceLayer, _classify_loops
    from .mesh_cylindrical import mesh_conformal_shell_section

    shell = profile.offset_shell(offset_mm)
    r_ref = max(_MIN_RADIUS_MM, 0.5 * (shell.r_min + shell.r_max))
    mesh_loops = mesh_conformal_shell_section(shape, profile.z_mm, profile.r_mm, offset_mm)
    if mesh_loops is not None:
        charts = _loops_to_conformal_charts(mesh_loops, shell, r_ref, seam_center_rad)
        if charts is not None and not any(_self_intersects(chart) for chart in charts):
            return PlanarSliceLayer(f"shell-{offset_mm:.6f}", r_ref, _classify_loops(charts))
    loops = _brep_conformal_loops(shape, shell, sample_segments, seam_center_rad)
    charts = _loops_to_conformal_charts(loops, shell, r_ref, seam_center_rad)
    if charts is None:
        raise ValueError(f"fan.conformal_section_seam_error: offset={offset_mm}")
    return PlanarSliceLayer(f"shell-{offset_mm:.6f}", r_ref, _classify_loops(charts))


def _loops_to_conformal_charts(
    loops: list[tuple[Vector3, ...]],
    shell: MeridionalProfile,
    r_ref: float,
    seam_center_rad: float,
) -> list[tuple[Vector3, ...]] | None:
    charts: list[tuple[Vector3, ...]] = []
    for loop in loops:
        chart: list[Vector3] = []
        prev_theta: float | None = None
        for x, y, z in loop:
            raw_theta = math.atan2(y, x)
            if prev_theta is None:
                theta = seam_center_rad + math.remainder(raw_theta - seam_center_rad, math.tau)
            else:
                theta = prev_theta + math.remainder(raw_theta - prev_theta, math.tau)
            prev_theta = theta
            chart.append((r_ref * theta, z, shell.radius_at(z)))
        if abs(chart[-1][0] - chart[0][0]) > 1.0e-2 * r_ref:
            return None
        chart[-1] = chart[0]
        charts.append(tuple(chart))
    return charts


def _brep_conformal_loops(
    shape: Any, shell: MeridionalProfile, sample_segments: int, seam_center_rad: float
) -> list[tuple[Vector3, ...]]:
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace

    from ..planar.section_loops import recover_section_loops

    surface = build_conformal_brep_surface(shell)
    v_lo, v_hi = (shell.z_mm[0] - 1.0, shell.z_mm[-1] + 1.0) if (shell.is_cylindrical or shell.is_conical) else (0.0, float(len(shell.z_mm) - 1))
    face = BRepBuilderAPI_MakeFace(
        surface, seam_center_rad - math.pi, seam_center_rad + math.pi, v_lo, v_hi, 1.0e-7
    ).Face()
    sec = BRepAlgoAPI_Section(shape, face, False)
    sec.Build()
    if not sec.IsDone():
        raise ValueError("fan.conformal_brep_section_failed")
    return recover_section_loops(
        sec.Shape(),
        sample_segments,
        max_endpoint_correction_mm=0.005,
        allow_bounded_topology_repair=True,
    )


def local_align_and_restore(
    model: CadModel,
    axis_origin_mm: Vector3,
    axis_direction: Vector3,
) -> tuple[CadModel, RigidTransform, RigidTransform]:
    """Align *model* CAD shapes to local +Z rotary frame; return (local_model, T_local_from_src, T_src_from_local)."""
    t_local = build_axis_alignment_transform(
        axis_origin_mm, axis_direction, source_frame="source", target_frame="local"
    )
    if is_identity_rigid(t_local):
        return model, t_local, RigidTransform.identity("local")
    return transform_cad_model_shapes(model, t_local), t_local, t_local.inverse()


def is_uv_in_face(face_shape: Any, u: float, v: float, tol: float = 1.0e-4) -> bool:
    """Reject UV samples outside the trimmed face domain so NURBS corners never extrapolate."""
    from OCP.BRepClass import BRepClass_FaceClassifier
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON
    from OCP.gp import gp_Pnt2d

    classifier = BRepClass_FaceClassifier(face_shape, gp_Pnt2d(float(u), float(v)), tol)
    return classifier.State() in {TopAbs_IN, TopAbs_ON}


def ray_wall_thickness(solid_shape: Any, point: Vector3, outward_normal: Vector3) -> float | None:
    """Measure local wall thickness t(u, v) along inward ray -n(u, v) using OCCT intersection."""
    from OCP.BRepIntCurveSurface import BRepIntCurveSurface_Inter
    from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

    inward = gp_Dir(-outward_normal[0], -outward_normal[1], -outward_normal[2])
    line = gp_Lin(gp_Pnt(point[0], point[1], point[2]), inward)
    inter = BRepIntCurveSurface_Inter()
    inter.Init(solid_shape, line, 1.0e-5)
    hits: list[float] = []
    while inter.More():
        w = float(inter.W())
        if w > 1.0e-3:
            hits.append(w)
        inter.Next()
    return min(hits) if hits else None


def filter_samples_by_wall_thickness(solid_shape: Any, samples: Any, required_thickness_mm: float) -> Any:
    """Keep contour samples where inward-ray thickness t(u,v) >= (k + 0.5) * h."""
    kept = []
    for sample in samples:
        thick = ray_wall_thickness(solid_shape, sample[0], sample[1])
        if thick is None or thick + 0.02 >= required_thickness_mm:
            kept.append(sample)
    return tuple(kept)


def offset_root_tcp_samples(samples: Any, outward_delta_mm: float) -> Any:
    """Shift root-edge-outward TCP by +0.5*h along growth direction (+1.0*h from layer bottom)."""
    return tuple(
        (
            (
                pt[0] + across[0] * outward_delta_mm,
                pt[1] + across[1] * outward_delta_mm,
                pt[2] + across[2] * outward_delta_mm,
            ),
            normal,
            across,
        )
        for pt, normal, across in samples
    )


def restore_toolpaths_to_build(
    paths: tuple[Any, ...],
    t_src_local: RigidTransform,
    t_build_src: RigidTransform | None,
) -> tuple[Any, ...]:
    """Transform generated toolpaths from local frame back to source / build CS."""
    if is_identity_rigid(t_src_local) and is_identity_rigid(t_build_src):
        return paths
    from ...postprocessing.toolpath_sequence import transform_toolpath

    out = paths
    if not is_identity_rigid(t_src_local):
        out = tuple(transform_toolpath(p, t_src_local, coordinate_frame="source") for p in out)
    if not is_identity_rigid(t_build_src) and t_build_src is not None:
        out = tuple(transform_toolpath(p, t_build_src, coordinate_frame="workpiece_build") for p in out)
    return out


__all__ = [
    "MeridionalProfile",
    "build_axis_alignment_transform",
    "build_conformal_brep_surface",
    "cold_grafting_layer_overrides",
    "compose_rigid",
    "conformal_shell_section",
    "conformal_tool_axis",
    "extract_hub_meridional_profile",
    "filter_samples_by_wall_thickness",
    "is_identity_rigid",
    "is_uv_in_face",
    "local_align_and_restore",
    "offset_root_tcp_samples",
    "ray_wall_thickness",
    "restore_toolpaths_to_build",
    "safe_radial_clearance_arc",
    "safe_spherical_clearance_arc",
    "transform_cad_model_shapes",
]
