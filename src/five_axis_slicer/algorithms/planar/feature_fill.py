"""Shared shell, skin, and internal-fill classification for planar layer domains."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ...models import Vector3
from ..parallel import parallel_map
from .offset import PlanarOffsetError, inset_region
from .region import PlanarRegion, PlanarSliceLayer
from .zigzag import _hatch_segments

Segment3 = tuple[Vector3, Vector3]


@dataclass(frozen=True, slots=True)
class FeatureFillParameters:
    bead_width_mm: float = 0.4
    wall_count: int = 2
    infill_fraction: float = 0.2
    top_solid_layers: int = 4
    bottom_solid_layers: int = 4
    alternate_angle_deg: float = 90.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.bead_width_mm) or self.bead_width_mm <= 0.0:
            raise ValueError("bead_width_mm must be finite and positive")
        if isinstance(self.wall_count, bool) or self.wall_count < 1:
            raise ValueError("wall_count must be a positive integer")
        if not math.isfinite(self.infill_fraction) or not 0.0 <= self.infill_fraction <= 1.0:
            raise ValueError("infill_fraction must be between zero and one")
        for name in ("top_solid_layers", "bottom_solid_layers"):
            value = getattr(self, name)
            if isinstance(value, bool) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class FeatureRegionPlan:
    layer_id: str
    region_id: str
    feature_type: str
    wall_contours: tuple[tuple[Vector3, ...], ...]
    internal_regions: tuple[PlanarRegion, ...]
    infill_segments: tuple[Segment3, ...]
    infill_fraction: float
    local_skin_segments: tuple[Segment3, ...] = ()


@dataclass(frozen=True, slots=True)
class FeatureLayerPlan:
    layer_id: str
    z_mm: float
    regions: tuple[FeatureRegionPlan, ...]
    is_bottom_skin: bool
    is_top_skin: bool


def plan_feature_fill(
    layers: tuple[PlanarSliceLayer, ...], parameters: FeatureFillParameters
) -> tuple[FeatureLayerPlan, ...]:
    """Partition every layer into walls, solid skin, and remaining infill.

    Empty section layers stay in the result.  A region consumed by its walls is
    explicitly classified as ``thin_wall`` and receives no intersecting hatch.
    """

    if not layers:
        raise ValueError("at least one layer is required")
    occupied = [index for index, layer in enumerate(layers) if layer.regions]
    if not occupied:
        return tuple(
            FeatureLayerPlan(layer.layer_id, layer.z_mm, (), False, False) for layer in layers
        )
    bottom = set(occupied[: parameters.bottom_solid_layers])
    top = set(occupied[-parameters.top_solid_layers :]) if parameters.top_solid_layers else set()
    from .local_skin import local_skin_masks

    cache: dict[object, FeatureRegionPlan] = {}
    unique_regions: dict[object, PlanarRegion] = {}
    for layer in layers:
        for region in layer.regions:
            gkey = _region_xy_key(region)
            if gkey not in unique_regions:
                unique_regions[gkey] = region

    unique_keys = list(unique_regions.keys())
    partition_results = parallel_map(
        _partition_region_task,
        [(unique_regions[gkey], parameters) for gkey in unique_keys],
        min_items=16,
    )
    geometry_cache: dict[
        object, tuple[tuple[tuple[Vector3, ...], ...], tuple[PlanarRegion, ...]]
    ] = dict(zip(unique_keys, partition_results, strict=True))
    staged: list[tuple[int, PlanarSliceLayer, list[FeatureRegionPlan], float, float]] = []
    active_skin_indices: set[int] = set()
    for index, layer in enumerate(layers):
        is_skin = index in bottom or index in top
        fraction = 1.0 if is_skin else parameters.infill_fraction
        angle = 0.0 if index % 2 == 0 else parameters.alternate_angle_deg
        plans = []
        for region in layer.regions:
            geometry_key = _region_xy_key(region)
            key = (geometry_key, fraction, angle, is_skin)
            template = cache.get(key)
            if template is None:
                partition = geometry_cache.get(geometry_key)
                if partition is None:
                    partition = _partition_region(region, parameters)
                    geometry_cache[geometry_key] = partition
                template = _plan_region(
                    layer, region, partition, parameters, fraction, angle, is_skin
                )
                cache[key] = template
            plans.append(_relocate_plan(template, layer, region))
        if not is_skin and fraction < 1.0 and any(p.internal_regions for p in plans):
            active_skin_indices.add(index)
        staged.append((index, layer, plans, angle, fraction))

    skin_masks = (
        local_skin_masks(layers, parameters, bottom | top, active_indices=active_skin_indices)
        if active_skin_indices
        else [None] * len(layers)
    )
    result = [
        FeatureLayerPlan(
            layer.layer_id,
            layer.z_mm,
            tuple(_local_plans(plans, skin_masks[index], parameters, angle, layer.z_mm, fraction)),
            index in bottom,
            index in top,
        )
        for index, layer, plans, angle, fraction in staged
    ]
    return tuple(result)


def _local_plans(plans, mask, parameters, angle, z_mm, fraction):
    if mask is None or not mask.Faces() or fraction >= 1.0:
        return plans
    return [_apply_local_skin(plan, mask, parameters, angle, z_mm) for plan in plans]


def _apply_local_skin(plan, mask, parameters, angle, z_mm):
    from dataclasses import replace
    import cadquery as cq
    from .local_skin import _repair_or_fallback
    from .support_geometry import layer_shape, shape_regions

    if not plan.internal_regions:
        return plan
    internal = layer_shape(PlanarSliceLayer(plan.layer_id, z_mm, plan.internal_regions))
    skin = _repair_or_fallback(internal.intersect(mask), internal)
    sparse = _repair_or_fallback(internal.cut(mask), cq.Compound.makeCompound([]))
    dense_segments = tuple(
        segment
        for region in shape_regions(skin, z_mm, f"{plan.region_id}-skin")
        for segment in _angled_hatch(region, parameters.bead_width_mm, angle)
    )
    sparse_segments: tuple[Segment3, ...] = ()
    if parameters.infill_fraction > 0:
        sparse_segments = tuple(
            segment
            for region in shape_regions(sparse, z_mm, f"{plan.region_id}-sparse")
            for segment in _angled_hatch(
                region, parameters.bead_width_mm / parameters.infill_fraction, angle
            )
        )
    return replace(plan, infill_segments=sparse_segments, local_skin_segments=dense_segments)


def _plan_region(
    layer: PlanarSliceLayer,
    region: PlanarRegion,
    partition: tuple[tuple[tuple[Vector3, ...], ...], tuple[PlanarRegion, ...]],
    parameters: FeatureFillParameters,
    fraction: float,
    angle_deg: float,
    is_skin: bool,
) -> FeatureRegionPlan:
    walls, internal = partition
    segments: list[Segment3] = []
    if internal and fraction > 0.0:
        spacing = (
            parameters.bead_width_mm if fraction >= 1.0 else parameters.bead_width_mm / fraction
        )
        for island in internal:
            segments.extend(_angled_hatch(island, spacing, angle_deg))
    if not internal:
        feature_type = "thin_wall"
    elif fraction <= 0.0:
        feature_type = "shell_only"
    elif fraction >= 1.0:
        feature_type = "solid_skin" if is_skin else "solid_infill"
    else:
        feature_type = "sparse_infill"
    return FeatureRegionPlan(
        layer.layer_id,
        region.region_id,
        feature_type,
        walls,
        internal,
        tuple(segments),
        fraction,
    )


def _partition_region_task(
    args: tuple[PlanarRegion, FeatureFillParameters],
) -> tuple[tuple[tuple[Vector3, ...], ...], tuple[PlanarRegion, ...]]:
    """Top-level picklable worker entry for multi-core region wall/infill partitioning."""
    region, parameters = args
    return _partition_region(region, parameters)


def _partition_region(
    region: PlanarRegion, parameters: FeatureFillParameters
) -> tuple[tuple[tuple[Vector3, ...], ...], tuple[PlanarRegion, ...]]:
    _INNER_VANISH_CODES = frozenset(
        {"planar.offset_output_self_intersection", "planar.offset_kernel_failed"}
    )
    walls: list[tuple[Vector3, ...]] = []
    for pass_index in range(parameters.wall_count):
        distance = (pass_index + 0.5) * parameters.bead_width_mm
        try:
            islands = inset_region(region, distance)
        except PlanarOffsetError as err:
            if pass_index > 0 and err.code in _INNER_VANISH_CODES:
                break
            raise
        for island in islands:
            walls.extend((island.outer, *island.holes))
    try:
        internal = inset_region(region, parameters.wall_count * parameters.bead_width_mm)
    except PlanarOffsetError as err:
        if walls and err.code in _INNER_VANISH_CODES:
            internal = ()
        else:
            raise
    if not walls and not internal:
        # Sub-nozzle thin tip sliver (< bead_width): skip cleanly instead of aborting the whole part.
        return (), ()
    return tuple(walls), tuple(internal)


def _relocate_plan(template, layer, source_region):
    def move_loop(loop):
        return tuple((point[0], point[1], layer.z_mm) for point in loop)

    internal = tuple(
        PlanarRegion(
            f"{source_region.region_id}-internal-{index:04d}",
            move_loop(region.outer),
            tuple(move_loop(hole) for hole in region.holes),
        )
        for index, region in enumerate(template.internal_regions, 1)
    )
    return FeatureRegionPlan(
        layer.layer_id,
        source_region.region_id,
        template.feature_type,
        tuple(move_loop(loop) for loop in template.wall_contours),
        internal,
        tuple(
            (move_loop((left,))[0], move_loop((right,))[0])
            for left, right in template.infill_segments
        ),
        template.infill_fraction,
    )


def _region_xy_key(region):
    return (
        tuple((round(point[0], 7), round(point[1], 7)) for point in region.outer),
        tuple(
            tuple((round(point[0], 7), round(point[1], 7)) for point in hole)
            for hole in region.holes
        ),
    )


def _angled_hatch(region: PlanarRegion, spacing: float, angle_deg: float) -> tuple[Segment3, ...]:
    angle = math.radians(angle_deg % 180.0)
    cosine, sine = math.cos(angle), math.sin(angle)

    def into(point: Vector3) -> Vector3:
        return (
            cosine * point[0] + sine * point[1],
            -sine * point[0] + cosine * point[1],
            point[2],
        )

    def out(point: tuple[float, float]) -> Vector3:
        return (
            cosine * point[0] - sine * point[1],
            sine * point[0] + cosine * point[1],
            region.outer[0][2],
        )

    rotated = PlanarRegion(
        region.region_id,
        tuple(into(point) for point in region.outer),
        tuple(tuple(into(point) for point in hole) for hole in region.holes),
    )
    return tuple((out(left), out(right)) for left, right in _hatch_segments(rotated, spacing))


__all__ = [
    "FeatureFillParameters",
    "FeatureLayerPlan",
    "FeatureRegionPlan",
    "plan_feature_fill",
]
