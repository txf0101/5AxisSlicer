"""Convert shared shell/skin/infill feature plans to the public Toolpath contract."""

from __future__ import annotations

from dataclasses import dataclass, replace
import math

from ...manufacturing.toolpath import GeneratedToolpath
from .feature_fill import FeatureLayerPlan, FeatureRegionPlan
from .medial_thin_wall import MedialThinWallPath
from .region import PlanarRegion, PlanarSliceLayer
from .seam_wipe import SEAM_POSITIONS, rotate_loop_to_seam
from .zigzag import ZigzagParameters, _ZigzagBuilder


@dataclass(frozen=True, slots=True)
class FeatureToolpathParameters:
    bead_width_mm: float = 0.4
    layer_height_mm: float = 0.2
    deposition_feedrate_mm_min: float = 1200.0
    travel_feedrate_mm_min: float = 3000.0
    retract_length_mm: float = 1.0
    z_hop_mm: float = 0.0
    seam_position: str = "default"
    wipe_distance_mm: float = 0.0

    def __post_init__(self) -> None:
        for name in (
            "bead_width_mm",
            "layer_height_mm",
            "deposition_feedrate_mm_min",
            "travel_feedrate_mm_min",
            "retract_length_mm",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0.0:
                raise ValueError(f"{name} must be finite and positive")
        if not math.isfinite(self.z_hop_mm) or self.z_hop_mm < 0.0:
            raise ValueError("z_hop_mm must be finite and non-negative")
        if self.seam_position not in SEAM_POSITIONS:
            raise ValueError(f"seam_position must be one of {SEAM_POSITIONS}")
        if not math.isfinite(self.wipe_distance_mm) or self.wipe_distance_mm < 0.0:
            raise ValueError("wipe_distance_mm must be finite and non-negative")


def generate_feature_toolpath(
    operation_id: str,
    layers: tuple[FeatureLayerPlan, ...],
    parameters: FeatureToolpathParameters,
    *,
    stage_prefix: str,
) -> GeneratedToolpath:
    """Generate perimeter-first paths while retaining feature provenance and polylines."""
    if not operation_id.strip() or not stage_prefix.strip():
        raise ValueError("operation_id and stage_prefix must not be empty")
    process = ZigzagParameters(
        parameters.bead_width_mm,
        parameters.bead_width_mm,
        parameters.layer_height_mm,
        parameters.deposition_feedrate_mm_min,
        parameters.travel_feedrate_mm_min,
        parameters.retract_length_mm,
        z_hop_mm=parameters.z_hop_mm,
        seam_position=parameters.seam_position,
        wipe_distance_mm=parameters.wipe_distance_mm,
    )
    builder = _ZigzagBuilder(operation_id, process)
    for layer_idx, layer in enumerate(layers):
        source_layer = PlanarSliceLayer(layer.layer_id, layer.z_mm, ())
        for region in layer.regions:
            _emit_region_plan(builder, source_layer, layer, region, parameters, stage_prefix, layer_idx)
    if not builder.points:
        raise ValueError("feature plan contains no printable paths")
    return GeneratedToolpath(
        f"{operation_id}-features-v1",
        operation_id,
        points=tuple(builder.points),
        events=tuple(builder.events),
    )


def _emit_region_plan(
    builder: _ZigzagBuilder,
    source_layer: PlanarSliceLayer,
    layer: FeatureLayerPlan,
    region: FeatureRegionPlan,
    parameters: FeatureToolpathParameters,
    stage_prefix: str,
    layer_idx: int,
) -> None:
    source_region = _source_region(region)
    if source_region is None:
        return
    for wall_idx, contour in enumerate(region.wall_contours):
        wall_role = "external_perimeter" if wall_idx == 0 else "perimeter"
        loop_2d = rotate_loop_to_seam(
            tuple(point[:2] for point in contour),
            parameters.seam_position,
            layer_index=layer_idx,
        )
        builder._add_path(
            source_layer,
            source_region,
            loop_2d,
            wall_role,
            f"{stage_prefix}_shell",
            wipe_loop=loop_2d if parameters.wipe_distance_mm > 0.0 else None,
        )
    stage, role = _infill_semantics(layer, region, stage_prefix)
    _add_segments(
        builder, source_layer, source_region, region.local_skin_segments, "skin", f"{stage_prefix}_local_skin"
    )
    if region.thin_wall_paths:
        _add_thin_wall_paths(builder, source_layer, source_region, region.thin_wall_paths, f"{stage_prefix}_thin_wall")
    elif region.infill_polylines:
        _add_polylines(builder, source_layer, source_region, region.infill_polylines, role, stage)
    else:
        _add_segments(builder, source_layer, source_region, region.infill_segments, role, stage)


def _add_thin_wall_paths(
    builder: _ZigzagBuilder,
    layer: PlanarSliceLayer,
    region: PlanarRegion,
    paths: tuple[MedialThinWallPath, ...],
    stage: str,
) -> None:
    for mpath in paths:
        if len(mpath.points) < 2:
            continue
        start_idx = len(builder.points)
        pts_2d = tuple((mp.x, mp.y) for mp in mpath.points)
        builder._add_path(layer, region, pts_2d, "thin_wall", stage)
        # Apply per-point variable bead width and volume along the newly appended deposition points.
        dep_idx = 0
        for idx in range(start_idx, len(builder.points)):
            pt = builder.points[idx]
            if pt.point_type != "deposition":
                continue
            dep_idx = min(dep_idx + 1, len(mpath.points) - 1)
            prev_w = mpath.points[dep_idx - 1].bead_width_mm
            curr_w = mpath.points[dep_idx].bead_width_mm
            avg_w = 0.5 * (prev_w + curr_w)
            seg_len = math.dist(builder.points[idx - 1].position, pt.position) if idx > 0 else 0.0
            vol = seg_len * avg_w * (pt.layer_height_mm or builder.parameters.layer_height_mm)
            builder.points[idx] = replace(pt, bead_width_mm=avg_w, material_volume_mm3=vol)


def _add_polylines(builder, layer, region, polylines, role, stage):
    for polyline in polylines:
        if len(polyline) >= 2:
            builder._add_path(layer, region, tuple(point[:2] for point in polyline), role, stage)


def _add_segments(builder, layer, region, segments, role, stage):
    for segment in segments:
        builder._add_path(layer, region, tuple(point[:2] for point in segment), role, stage)


def _source_region(region: FeatureRegionPlan) -> PlanarRegion | None:
    if region.source_region is not None:
        return region.source_region
    if region.wall_contours:
        return PlanarRegion(region.region_id, region.wall_contours[0])
    if region.internal_regions:
        internal = region.internal_regions[0]
        return PlanarRegion(region.region_id, internal.outer, internal.holes)
    return None


def _infill_semantics(layer, region: FeatureRegionPlan, prefix: str) -> tuple[str, str]:
    if layer.is_bottom_skin:
        return f"{prefix}_bottom_skin", "solid_infill"
    if layer.is_top_skin:
        return f"{prefix}_top_skin", "skin"
    if region.feature_type == "sparse_infill":
        return f"{prefix}_sparse_infill", "infill"
    return f"{prefix}_solid_infill", "solid_infill"


__all__ = ["FeatureToolpathParameters", "generate_feature_toolpath"]
