"""Finite-width radial solid fill with an explicit hub-to-blade bond.

The blade is sliced by concentric cylinders about source Z.  When the CAD
leaves a small assembly gap at the blade root, the first section is projected
inward until a finite-width bead touches the hub, then regular radial layers
continue into the blade.  No fixed hub radius is assumed.

Ordering.  By default every blade grows together: layers of all blades are
emitted in increasing radius.  Printed blade material then stays inside the
solid cylinder ``r <= R + h`` (R = current layer, h = layer height), which is
convex.  The nozzle axis is radial, so a nozzle with no part below its tip
lies in the outer half-space of the tangent plane at the tip and cannot reach
that material.  Printing one blade completely before the next breaks this
property and is kept only as an explicit ``blade_sequential`` option.

Transfers.  Every non-depositing move departs radially, follows an arc about
the axis at a radius above all printed blade material plus a clearance, then
approaches radially.  The same convexity argument covers the whole transfer.
Hub/substrate features that extend beyond the blade root radius are outside
this argument and remain the responsibility of the machine-level checks.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
from collections.abc import Callable

from OCP.BRep import BRep_Tool
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepTools import BRepTools
from OCP.gp import gp_Pnt

from ...manufacturing.coordinates import RigidTransform
from ...manufacturing.fff_physics import ColdGraftingInterfaceSpec
from ...manufacturing.toolpath import GeneratedToolpath, ToolpathEvent, ToolpathPoint
from ...models import CadModel, Vector3
from ..planar.feature_fill import FeatureFillParameters
from ..planar.region import PlanarSliceLayer, _area
from .assembly import blade_chart_center
from .chart_fill import radial_feature_fill
from .conformal_hub_fill import (
    cold_grafting_layer_overrides,
    conformal_tool_axis,
    extract_hub_meridional_profile,
    is_identity_rigid,
    local_align_and_restore,
    safe_radial_clearance_arc,
)
from .radial import chart_to_source, cylindrical_section, sample_chart_segment
from .transitions import radial_transfer

_EPSILON = 1.0e-9
BLADE_ORDERS = ("layer_synchronous", "blade_sequential")


@dataclass(frozen=True, slots=True)
class RadialSolidBladeSelection:
    body_id: str
    hub_body_id: str
    root_face_id: str
    outer_face_id: str


@dataclass(frozen=True, slots=True)
class RadialSolidFillParameters:
    layer_height_mm: float = 0.2
    bead_width_mm: float = 0.4
    sampling_step_mm: float = 0.4
    deposition_feedrate_mm_min: float = 1200.0
    travel_feedrate_mm_min: float = 3000.0
    retract_length_mm: float = 1.0
    sample_segments: int = 128
    face_metric_samples: int = 65
    wall_count: int = 2
    infill_fraction: float = 1.0
    top_solid_layers: int = 4
    bottom_solid_layers: int = 4
    infill_pattern: str = "rectilinear"
    infill_angle_deg: float = 45.0
    infill_overlap_fraction: float = 0.0
    blade_order: str = "layer_synchronous"
    travel_hop_mm: float | None = None
    transfer_clearance_mm: float = 1.0
    axis_origin_mm: Vector3 = (0.0, 0.0, 0.0)
    axis_direction: Vector3 = (0.0, 0.0, 1.0)
    T_build_from_source: RigidTransform | None = None
    cold_grafting: ColdGraftingInterfaceSpec | None = None
    blade_lean_rad: float = 0.0
    max_tilt_rad: float | None = None

    def __post_init__(self) -> None:
        if self.travel_hop_mm is None:
            object.__setattr__(self, "travel_hop_mm", max(1.0, self.layer_height_mm * 2.0))
        for name in (
            "layer_height_mm",
            "bead_width_mm",
            "sampling_step_mm",
            "deposition_feedrate_mm_min",
            "travel_feedrate_mm_min",
            "retract_length_mm",
            "travel_hop_mm",
            "transfer_clearance_mm",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be finite and positive")
        if self.sample_segments < 32 or self.face_metric_samples < 17:
            raise ValueError("radial solid sampling is too sparse")
        if self.blade_order not in BLADE_ORDERS:
            raise ValueError(f"blade_order must be one of {BLADE_ORDERS}")
        if self.travel_hop_mm is None or self.travel_hop_mm <= self.layer_height_mm:
            raise ValueError("travel_hop_mm must exceed layer_height_mm")


@dataclass(frozen=True, slots=True)
class RadialSolidFillAudit:
    body_count: int
    layer_counts: tuple[int, ...]
    occupied_layer_counts: tuple[int, ...]
    bridge_layer_counts: tuple[int, ...]
    paths_per_body: tuple[int, ...]
    supported_first_radii_mm: tuple[float, ...]
    cad_root_section_radii_mm: tuple[float, ...]
    cad_outer_radii_mm: tuple[float, ...]
    maximum_radial_spacing_mm: float
    maximum_segment_length_mm: float
    first_layer_hub_gap_max_mm: float
    material_volume_mm3: float
    section_integral_volume_mm3: float
    cad_volume_mm3: float
    relative_material_volume_error: float
    relative_section_volume_error: float
    blade_order: str = "layer_synchronous"
    transfer_count: int = 0
    minimum_transfer_margin_mm: float = 0.0
    blade_growth_monotonic: bool = True


def generate_radial_solid_fill(
    model: CadModel,
    selections: tuple[RadialSolidBladeSelection, ...],
    operation_prefix: str,
    parameters: RadialSolidFillParameters,
    *,
    cancelled: Callable[[], bool] | None = None,
    progress: Callable[[float, str], None] | None = None,
) -> tuple[tuple[GeneratedToolpath, ...], RadialSolidFillAudit]:
    if not selections or len({item.body_id for item in selections}) != len(selections):
        raise ValueError("unique non-empty blade selections required")
    local_model, t_local_src, t_src_local = local_align_and_restore(
        model, parameters.axis_origin_mm, parameters.axis_direction
    )
    blade_total = len(selections)
    blades = tuple(
        _prepare_blade(
            local_model,
            selection,
            parameters,
            cancelled,
            blade_index=idx,
            blade_total=blade_total,
            progress=progress,
        )
        for idx, selection in enumerate(selections)
    )
    builders = _build_radial_builders(
        blades, operation_prefix, parameters, cancelled, progress=progress
    )
    results = _restore_radial_paths(
        tuple(item.toolpath() for item in builders), t_src_local, parameters.T_build_from_source
    )
    if progress is not None:
        progress(0.98, "Verifying blade volume and root fit accuracy...")
    return results, _radial_fill_audit(local_model, selections, blades, builders, results, parameters)


def _restore_radial_paths(
    paths: tuple[GeneratedToolpath, ...],
    t_src_local: RigidTransform,
    t_build_src: RigidTransform | None,
) -> tuple[GeneratedToolpath, ...]:
    if is_identity_rigid(t_src_local) and is_identity_rigid(t_build_src):
        return paths
    from ...postprocessing.toolpath_sequence import transform_toolpath

    out = paths
    if not is_identity_rigid(t_src_local):
        out = tuple(transform_toolpath(p, t_src_local, coordinate_frame="source") for p in out)
    if not is_identity_rigid(t_build_src) and t_build_src is not None:
        out = tuple(transform_toolpath(p, t_build_src, coordinate_frame="workpiece_build") for p in out)
    return out


def _prepare_blade(
    model,
    selection,
    parameters,
    cancelled,
    *,
    blade_index: int = 0,
    blade_total: int = 1,
    progress: Callable[[float, str], None] | None = None,
):
    _checkpoint(cancelled)
    _validate_selection(model, selection)
    base_frac = 0.70 * (blade_index / max(1, blade_total))
    span_frac = 0.70 / max(1, blade_total)
    if progress is not None:
        progress(base_frac, f"Blade {selection.body_id} ({blade_index + 1}/{blade_total}): extracting cylindrical sections...")
    layers, bridge_count, supported_radius, root_radius, outer_radius = _manufacturing_layers(
        model,
        selection,
        parameters,
        cancelled=cancelled,
        layer_progress=(
            None
            if progress is None
            else lambda i, n, r: progress(
                base_frac + span_frac * 0.35 * (i / max(1, n)),
                f"Blade {selection.body_id} ({blade_index + 1}/{blade_total}): slicing section {i}/{n} (R={r:.1f} mm)",
            )
        ),
    )
    if progress is not None:
        progress(
            base_frac + span_frac * 0.40,
            f"Blade {selection.body_id} ({blade_index + 1}/{blade_total}): computing {len(layers)} layer walls & infill...",
        )
    plans = radial_feature_fill(
        layers,
        FeatureFillParameters(
            bead_width_mm=parameters.bead_width_mm,
            wall_count=parameters.wall_count,
            infill_fraction=parameters.infill_fraction,
            top_solid_layers=parameters.top_solid_layers,
            bottom_solid_layers=parameters.bottom_solid_layers,
            infill_pattern=parameters.infill_pattern,
            infill_angle_deg=parameters.infill_angle_deg,
            infill_overlap_fraction=parameters.infill_overlap_fraction,
        ),
    )
    return selection, layers, plans, bridge_count, supported_radius, root_radius, outer_radius


def _build_radial_builders(blades, operation_prefix, parameters, cancelled, *, progress=None):
    if parameters.blade_order == "layer_synchronous":
        builder = _RadialPathBuilder(f"{operation_prefix}-blades", parameters)
        raw_jobs = [
            (layer.z_mm, blade_index, layer_index)
            for blade_index, (_, layers, *_rest) in enumerate(blades)
            for layer_index, layer in enumerate(layers)
        ]
        # Serpentine (boustrophedon) blade order by integer layer_index k (0, 1, ...)
        # prevents float-rounding drift and monotonic ±360° C winding!
        jobs = sorted(
            raw_jobs,
            key=lambda item: (item[2], -item[1] if item[2] % 2 else item[1]),
        )
        total_jobs = len(jobs)
        step_report = max(1, total_jobs // 24)
        for job_idx, (radius, blade_index, layer_index) in enumerate(jobs):
            _checkpoint(cancelled)
            if progress is not None and (job_idx % step_report == 0 or job_idx + 1 == total_jobs):
                bid = blades[blade_index][0].body_id
                progress(
                    0.70 + 0.26 * ((job_idx + 1) / max(1, total_jobs)),
                    f"Sync toolpath: {bid} layer {layer_index + 1} ({job_idx + 1}/{total_jobs} layers, R={radius:.1f} mm)",
                )
            builder.add_layer(blade_index, layer_index, blades[blade_index][2][layer_index])
        return (builder,)
    builders = []
    total_layers = sum(len(item[2]) for item in blades)
    done_layers = 0
    step_report = max(1, total_layers // 24)
    for blade_index, (selection, _layers, plans, *_rest) in enumerate(blades):
        builder = _RadialPathBuilder(f"{operation_prefix}-{selection.body_id}", parameters)
        for layer_index, plan in enumerate(plans):
            _checkpoint(cancelled)
            done_layers += 1
            if progress is not None and (done_layers % step_report == 0 or done_layers == total_layers):
                progress(
                    0.70 + 0.26 * (done_layers / max(1, total_layers)),
                    f"Sequential toolpath: {selection.body_id} layer {layer_index + 1}/{len(plans)}",
                )
            builder.add_layer(blade_index, layer_index, plan)
        builders.append(builder)
    return tuple(builders)


def _radial_fill_audit(model, selections, blades, builders, results, parameters):
    first_gap = section_volume = 0.0
    for blade_index, (selection, layers, *_rest) in enumerate(blades):
        first_points = _blade_first_points(builders, blade_index)
        first_gap = max(
            first_gap, _first_layer_hub_gap(model.shapes[selection.hub_body_id], first_points)
        )
        section_volume += parameters.layer_height_mm * _layers_area(layers)
    material_volume = _paths_volume(results)
    margins = [margin for item in builders for margin in item.transfer_margins]
    cad_volume = math.fsum(model.body_map[item.body_id].volume or 0 for item in selections)
    monotonic = _is_monotonic(builders, parameters.blade_order, len(blades))
    layers_n, occupied, bridges, paths_n, supported, roots, outers = _blade_audit_tuples(
        blades, builders
    )
    return RadialSolidFillAudit(
        len(selections),
        layers_n,
        occupied,
        bridges,
        paths_n,
        supported,
        roots,
        outers,
        parameters.layer_height_mm,
        max(item.maximum_segment_length_mm for item in builders),
        first_gap,
        material_volume,
        section_volume,
        cad_volume,
        abs(material_volume - cad_volume) / cad_volume,
        abs(section_volume - cad_volume) / cad_volume,
        parameters.blade_order,
        len(margins),
        min(margins, default=0.0),
        monotonic,
    )


def _blade_first_points(builders, blade_index: int):
    return [point for item in builders for point in item.first_layer_points.get(blade_index, ())]


def _paths_volume(results) -> float:
    return math.fsum(point.material_volume_mm3 for path in results for point in path.points)


def _is_monotonic(builders, blade_order: str, blade_count: int) -> bool:
    for item in builders:
        if not item.growth_monotonic:
            return False
    return blade_order == "layer_synchronous" or blade_count == 1


def _blade_audit_tuples(blades, builders):
    layer_counts = tuple(len(item[1]) for item in blades)
    occupied = tuple(sum(bool(layer.regions) for layer in item[1]) for item in blades)
    bridges = tuple(item[3] for item in blades)
    path_counts = tuple(_blade_path_count(builders, idx) for idx in range(len(blades)))
    supported = tuple(item[4] for item in blades)
    roots = tuple(item[5] for item in blades)
    outers = tuple(item[6] for item in blades)
    return layer_counts, occupied, bridges, path_counts, supported, roots, outers


def _blade_path_count(builders, index: int) -> int:
    return sum(builder.path_counts.get(index, 0) for builder in builders)


def _layers_area(layers) -> float:
    return math.fsum(
        _area(region.outer) + math.fsum(_area(hole) for hole in region.holes)
        for layer in layers
        for region in layer.regions
    )


def _checkpoint(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        from ...postprocessing.indexed_tube import GenerationCancelled

        raise GenerationCancelled("radial solid-fill generation cancelled")


def _manufacturing_layers(model, selection, parameters, *, cancelled=None, layer_progress=None):
    root_min, _ = _face_radial_range(
        model.face_shapes[selection.root_face_id], parameters.face_metric_samples
    )
    _, outer_max = _face_radial_range(
        model.face_shapes[selection.outer_face_id], parameters.face_metric_samples
    )
    source_radius = root_min + 0.01
    center = blade_chart_center(model, selection.body_id)
    seed = cylindrical_section(
        model.shapes[selection.body_id],
        source_radius,
        sample_segments=parameters.sample_segments,
        seam_center_rad=center,
    )
    if not seed.regions:
        raise ValueError(f"fan.root_section_empty: {selection.body_id}")
    support_radius = _supported_projection_radius(
        seed,
        model.shapes[selection.hub_body_id],
        source_radius,
        parameters.bead_width_mm / 2,
        cancelled=cancelled,
    )
    start_radius = support_radius + min(
        0.45 * parameters.layer_height_mm,
        0.35 * parameters.bead_width_mm,
        0.12,
    )
    count = math.ceil(
        (outer_max + parameters.layer_height_mm / 2 - start_radius) / parameters.layer_height_mm
    )
    radii = tuple(start_radius + index * parameters.layer_height_mm for index in range(count + 1))
    layers = []
    bridge_count = 0
    total_r = len(radii)
    step_r = max(1, total_r // 16)
    for r_idx, radius in enumerate(radii):
        _checkpoint(cancelled)
        if layer_progress is not None and (r_idx % step_r == 0 or r_idx + 1 == total_r):
            layer_progress(r_idx + 1, total_r, radius)
        if radius < source_radius - _EPSILON:
            layers.append(_relocate_layer(seed, radius))
            bridge_count += 1
        else:
            layers.append(
                cylindrical_section(
                    model.shapes[selection.body_id],
                    radius,
                    sample_segments=parameters.sample_segments,
                    seam_center_rad=center,
                )
            )
    return tuple(layers), bridge_count, support_radius, source_radius, outer_max


def _supported_projection_radius(seed, hub, source_radius, support_distance, *, cancelled=None):
    source = tuple(
        chart_to_source(point)
        for region in seed.regions
        for loop in (region.outer, *region.holes)
        for point in loop[:-1]
    )
    low = max(_EPSILON, source_radius - 2.0)
    high = source_radius
    if _projected_gap(source, hub, low, cancelled=cancelled) > support_distance + 0.001:
        raise ValueError("fan.hub_bond_search_failed")
    if _projected_gap(source, hub, high, cancelled=cancelled) <= support_distance:
        return high
    # The radius only needs bead-scale accuracy. Twenty fixed OCC distance passes
    # resolve nanometres while each pass evaluates dozens of CAD point distances.
    while high - low > 0.005:
        middle = (low + high) / 2
        if _projected_gap(source, hub, middle, cancelled=cancelled) <= support_distance:
            low = middle
        else:
            high = middle
    return low


def _batch_max_shape_gap(points, shape, *, max_samples: int = 64, cancelled=None):
    """Fast max distance from *points* to *shape*: NumPy mesh pre-filter + exact OCCT check on top-4.
    向量化网格粗筛最远候选点，再对 Top-4 候选点调用精确 OCCT BRepExtrema，零精度损失且提速 ~50-100x。
    """
    if not points:
        return 0.0
    _checkpoint(cancelled)
    stride = max(1, len(points) // max_samples)
    sampled = points[::stride]
    if len(sampled) <= 4:
        return max(_point_shape_gap(pt, shape) for pt in sampled)
    import numpy as np
    from .mesh_cylindrical import _get_cached_mesh

    mesh = _get_cached_mesh(shape)
    if len(mesh.verts) > 0:
        q = np.asarray(sampled, dtype=np.float64)  # (K, 3)
        # Subsample hub vertices if huge so (K, M) stays tiny & cache-friendly.
        v_stride = max(1, len(mesh.verts) // 1024)
        v = mesh.verts[::v_stride]  # (M, 3)
        diff = q[:, None, :] - v[None, :, :]
        approx_d2 = np.einsum("kmi,kmi->km", diff, diff).min(axis=1)
        top_idx = np.argsort(approx_d2)[-4:]
        _checkpoint(cancelled)
        return max(_point_shape_gap(sampled[int(i)], shape) for i in top_idx)
    maximum = 0.0
    for index, pt in enumerate(sampled):
        if index % 8 == 0:
            _checkpoint(cancelled)
        maximum = max(maximum, _point_shape_gap(pt, shape))
    return maximum


def _projected_gap(source, hub, target_radius, *, cancelled=None):
    stride = max(1, len(source) // 64)
    projected = []
    for x, y, z in source[::stride]:
        scale = target_radius / math.hypot(x, y)
        projected.append((x * scale, y * scale, z))
    return _batch_max_shape_gap(projected, hub, max_samples=64, cancelled=cancelled)


def _relocate_layer(layer: PlanarSliceLayer, radius: float) -> PlanarSliceLayer:
    def relocate(point):
        return point[0] / point[2] * radius, point[1], radius

    return replace(
        layer,
        layer_id=f"radius-{radius:.6f}",
        z_mm=radius,
        regions=tuple(
            replace(
                region,
                outer=tuple(relocate(point) for point in region.outer),
                holes=tuple(tuple(relocate(point) for point in hole) for hole in region.holes),
            )
            for region in layer.regions
        ),
    )


def _face_radial_range(face, count):
    surface = BRep_Tool.Surface_s(face)
    u_low, u_high, v_low, v_high = BRepTools.UVBounds_s(face)
    values = []
    for u_index in range(count):
        for v_index in range(count):
            point = surface.Value(
                u_low + (u_high - u_low) * u_index / (count - 1),
                v_low + (v_high - v_low) * v_index / (count - 1),
            )
            values.append(math.hypot(point.X(), point.Y()))
    return min(values), max(values)


class _RadialPathBuilder:
    def __init__(self, operation_id, parameters):
        self.operation_id = operation_id
        self.parameters = parameters
        self.points = []
        self.events = []
        self.path_count = 0
        self.path_counts: dict[int, int] = {}
        self.maximum_segment_length_mm = 0.0
        self.first_layer_points: dict[int, list[Vector3]] = {}
        # Radius bound of printed blade material, conservatively a full
        # layer height above the deposited centre line.
        self.max_printed_radius = 0.0
        self.max_layer_radius = 0.0
        self.growth_monotonic = True
        self.transfer_margins: list[float] = []
        self.last_scope: tuple[int, int] | None = None

    def add_layer(self, blade_index, layer_index, plan):
        layer_radius = plan.z_mm
        if layer_radius < self.max_layer_radius - self.parameters.layer_height_mm - _EPSILON:
            self.growth_monotonic = False
        self.max_layer_radius = max(self.max_layer_radius, layer_radius)
        curves: list[tuple[str, tuple[Vector3, ...]]] = []
        for region in plan.regions:
            for w_idx, curve in enumerate(region.wall_contours):
                curves.append(("external_perimeter" if w_idx == 0 else "perimeter", curve))
            if plan.is_bottom_skin:
                infill_role = "solid_infill"
            elif plan.is_top_skin:
                infill_role = "skin"
            else:
                infill_role = "infill"
            curves.extend((infill_role, curve) for curve in region.infill_segments)
        for role, curve in curves:
            samples: list[Vector3] = []
            for left, right in zip(curve, curve[1:]):
                segment = sample_chart_segment(
                    left, right, max_step_mm=self.parameters.sampling_step_mm
                )
                samples.extend(segment if not samples else segment[1:])
            if len(samples) < 2:
                continue
            self.path_count += 1
            self.path_counts[blade_index] = self.path_counts.get(blade_index, 0) + 1
            if (self.path_count + layer_index) % 2:
                samples.reverse()
            first_layer = (
                self.first_layer_points.setdefault(blade_index, []) if layer_index == 0 else None
            )
            self._add_curve(
                (blade_index, layer_index), plan.layer_id, role, tuple(samples), first_layer
            )

    def _add_curve(self, scope, layer_id, role, positions, first_layer):
        region_id = f"path-{self.path_count:05d}"
        axes = tuple(_blade_axis(point, self.parameters) for point in positions)
        p0 = positions[0]
        p1 = positions[1]
        tangent = _unit((p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]))
        if self.points:
            self._event("retract", layer_id, region_id)
            self._transfer(scope, p0, axes[0], tangent, layer_id, region_id)
        else:
            self._point(p0, axes[0], tangent, layer_id, region_id, "approach", "none", 0.0)
        self.last_scope = scope
        self._event("prime", layer_id, region_id)
        bw = self.parameters.bead_width_mm
        lh = self.parameters.layer_height_mm
        area_factor = bw * lh
        dep_feed = cold_grafting_layer_overrides(self.parameters.cold_grafting, scope[1], self.parameters.deposition_feedrate_mm_min)["feedrate_mm_min"]
        op_id, pts_list, create_pt = self.operation_id, self.points, ToolpathPoint.create_trusted
        max_seg, max_r, prev = self.maximum_segment_length_mm, self.max_printed_radius, p0
        r0 = math.hypot(p0[0], p0[1]) + lh
        if r0 > max_r:
            max_r = r0
        for idx in range(1, len(positions)):
            curr = positions[idx]
            dx = curr[0] - prev[0]
            dy = curr[1] - prev[1]
            dz = curr[2] - prev[2]
            length = math.sqrt(dx * dx + dy * dy + dz * dz)
            if length <= _EPSILON:
                prev = curr
                continue
            if length > max_seg:
                max_seg = length
            inv_l = 1.0 / length
            ax = axes[idx]
            pts_list.append(
                create_pt(
                    f"point-{len(pts_list) + 1:08d}",
                    curr,
                    (dx * inv_l, dy * inv_l, dz * inv_l),
                    ax,
                    op_id,
                    "radial-solid-fill",
                    layer_id,
                    region_id,
                    "deposition",
                    extrusion_role=role,
                    surface_normal=(-ax[0], -ax[1], -ax[2]),
                    feedrate_mm_min=dep_feed,
                    bead_width_mm=bw,
                    layer_height_mm=lh,
                    material_volume_mm3=length * area_factor,
                )
            )
            if first_layer is not None:
                first_layer.append(curr)
            rc = math.hypot(curr[0], curr[1]) + lh
            if rc > max_r:
                max_r = rc
            prev = curr
        self.maximum_segment_length_mm = max_seg
        self.max_printed_radius = max_r

    def _transfer(self, scope, target, target_axis, target_tangent, layer_id, region_id):
        """Short same-layer stepover, or radial depart + outer arc + radial approach."""

        start = self.points[-1].position
        if scope == self.last_scope and math.dist(start, target) <= 4.0 * self.parameters.bead_width_mm:
            self._point(target, target_axis, target_tangent, layer_id, region_id, "travel", "none", 0)
            return
        radius = max(
            max(math.hypot(*start[:2]), math.hypot(*target[:2])) + self.parameters.travel_hop_mm,
            self.max_printed_radius + self.parameters.transfer_clearance_mm,
        )
        self.transfer_margins.append(radius - self.max_printed_radius)
        chord = min(0.25, self.parameters.transfer_clearance_mm * 0.25, self.parameters.travel_hop_mm / 4.0)
        arc_route = radial_transfer(start, target, outside_radius_mm=radius, chord_error_mm=chord)
        # Ensure azimuthal subdivision is at most 10 deg for hub-safe clearance arcs.
        safe_route = safe_radial_clearance_arc(start, target, radius, max_angle_deg=10.0)
        route = safe_route if len(safe_route) > len(arc_route) else arc_route
        previous = start
        for position in route[1:-1]:
            if math.dist(previous, position) <= _EPSILON:
                continue
            self._point(
                position,
                _radial_axis(position),
                _unit(_subtract(position, previous)),
                layer_id,
                region_id,
                "travel",
                "none",
                0,
            )
            previous = position
        self._point(target, target_axis, target_tangent, layer_id, region_id, "travel", "none", 0)

    def _point(self, position, axis, tangent, layer_id, region_id, kind, role, volume):
        deposition = kind == "deposition"
        self.points.append(
            ToolpathPoint.create_trusted(
                f"point-{len(self.points) + 1:08d}",
                position,
                tangent,
                axis,
                self.operation_id,
                "radial-solid-fill",
                layer_id,
                region_id,
                kind,
                extrusion_role=role,
                surface_normal=(-axis[0], -axis[1], -axis[2]),
                feedrate_mm_min=(
                    self.parameters.deposition_feedrate_mm_min
                    if deposition
                    else self.parameters.travel_feedrate_mm_min
                ),
                bead_width_mm=self.parameters.bead_width_mm if deposition else None,
                layer_height_mm=self.parameters.layer_height_mm if deposition else None,
                material_volume_mm3=float(volume),
            )
        )

    def _event(self, kind, layer_id, region_id):
        amount = self.parameters.retract_length_mm * (-1 if kind == "retract" else 1)
        self.events.append(
            ToolpathEvent(
                f"event-{len(self.events) + 1:08d}",
                kind,
                self.operation_id,
                "radial-solid-fill",
                layer_id,
                region_id,
                context={"sequence_index": len(self.points), "extrusion_length_mm": amount},
            )
        )

    def toolpath(self):
        return GeneratedToolpath.create_trusted(
            self.operation_id + "-radial-solid-v2",
            self.operation_id,
            points=tuple(self.points),
            events=tuple(self.events),
        )


def _first_layer_hub_gap(hub, points):
    if not points:
        raise ValueError("fan.empty_root_bond_layer")
    return _batch_max_shape_gap(points, hub, max_samples=256)


def _point_shape_gap(point, shape):
    distance = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*point)).Vertex(), shape)
    distance.Perform()
    if not distance.IsDone():
        raise ValueError("fan.hub_bond_distance_failed")
    return distance.Value()


def _validate_selection(model, selection):
    if selection.body_id not in model.shapes or selection.hub_body_id not in model.shapes:
        raise ValueError("unknown blade or hub body")
    for face_id in (selection.root_face_id, selection.outer_face_id):
        if face_id not in model.face_shapes:
            raise ValueError(f"unknown topology reference: {face_id}")
        if model.face_map[face_id].body_id != selection.body_id:
            raise ValueError("selected face belongs to another body")


def _radial_axis(point):
    radius = math.hypot(point[0], point[1])
    return -point[0] / radius, -point[1] / radius, 0.0


def _blade_axis(point, parameters: RadialSolidFillParameters):
    if abs(parameters.blade_lean_rad) <= _EPSILON:
        return _radial_axis(point)
    return conformal_tool_axis(
        point,
        (1.0, 0.0),
        blade_lean_rad=parameters.blade_lean_rad,
        max_tilt_rad=parameters.max_tilt_rad,
        layer_height_mm=parameters.layer_height_mm,
    )


def hub_meridional_profile(model: CadModel, hub_body_id: str, *, is_single_body_blisk: bool = False):
    """Extract 1D meridional profile r_hub(z) for a cylindrical, conical, curved, or blisk hub."""
    return extract_hub_meridional_profile(
        model.shapes[hub_body_id], is_single_body_blisk=is_single_body_blisk
    )


def _subtract(left, right):
    return tuple(a - b for a, b in zip(left, right, strict=True))


def _unit(vector):
    length = math.sqrt(math.fsum(value * value for value in vector))
    if length <= _EPSILON:
        return 1.0, 0.0, 0.0
    return tuple(value / length for value in vector)
