"""Shared shell, skin, and internal-fill classification for planar layer domains."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ...models import Vector3
from ..parallel import parallel_map
from .infill_patterns import Polyline3, generate_pattern_polylines, normalize_infill_pattern
from .medial_thin_wall import MedialThinWallPath
from .offset import PlanarOffsetError, inset_region, inset_region_multi
from .region import PlanarRegion, PlanarSliceLayer
from .zigzag import _hatch_segments

_DEFAULT_INSET_REGION = inset_region
Segment3 = tuple[Vector3, Vector3]


@dataclass(frozen=True, slots=True)
class FeatureFillParameters:
    bead_width_mm: float = 0.4
    wall_count: int = 2
    infill_fraction: float = 0.2
    top_solid_layers: int = 4
    bottom_solid_layers: int = 4
    alternate_angle_deg: float = 90.0
    infill_pattern: str = "rectilinear"
    infill_angle_deg: float = 0.0
    infill_overlap_fraction: float = 0.0
    layer_height_mm: float | None = None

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
        if not math.isfinite(self.infill_overlap_fraction) or not 0.0 <= self.infill_overlap_fraction <= 0.6:
            raise ValueError("infill_overlap_fraction must be between 0.0 and 0.6")
        if self.layer_height_mm is not None and (not math.isfinite(self.layer_height_mm) or self.layer_height_mm <= 0.0):
            raise ValueError("layer_height_mm must be finite and positive")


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
    source_region: PlanarRegion | None = None
    infill_polylines: tuple[Polyline3, ...] = ()
    thin_wall_paths: tuple[MedialThinWallPath, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FeatureLayerPlan:
    layer_id: str
    z_mm: float
    regions: tuple[FeatureRegionPlan, ...]
    is_bottom_skin: bool
    is_top_skin: bool


def _layer_cache_meta(
    layer: PlanarSliceLayer, parameters: FeatureFillParameters, is_skin: bool, fraction: float, index: int
) -> tuple[float, str, float]:
    angle = parameters.infill_angle_deg + (0.0 if index % 2 == 0 else parameters.alternate_angle_deg)
    pat_key = normalize_infill_pattern(parameters.infill_pattern)
    gyroid_z = round(layer.z_mm, 3) if (pat_key == "gyroid" and not is_skin and fraction < 1.0) else 0.0
    return angle, pat_key, gyroid_z


def plan_feature_fill(
    layers: tuple[PlanarSliceLayer, ...],
    parameters: FeatureFillParameters,
    *,
    enable_local_skin: bool = True,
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
    unique_regions: dict[object, PlanarRegion] = {
        _region_xy_key(region): region for layer in layers for region in layer.regions
    }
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
        angle, pat_key, gyroid_z = _layer_cache_meta(layer, parameters, is_skin, fraction, index)
        plans = []
        for region in layer.regions:
            geometry_key = _region_xy_key(region)
            key = (geometry_key, fraction, angle, is_skin, pat_key, gyroid_z)
            template = cache.get(key)
            if template is None:
                partition = geometry_cache.get(geometry_key) or _partition_region(region, parameters)
                geometry_cache[geometry_key] = partition
                template = _plan_region(
                    layer, region, partition, parameters, fraction, angle, is_skin, layer_index=index
                )
                cache[key] = template
            plans.append(_relocate_plan(template, layer, region))
        if not is_skin and fraction < 1.0 and any(p.internal_regions for p in plans):
            active_skin_indices.add(index)
        staged.append((index, layer, plans, angle, fraction))

    skin_masks = (
        local_skin_masks(layers, parameters, bottom | top, active_indices=active_skin_indices)
        if active_skin_indices and enable_local_skin
        else [None] * len(layers)
    )
    skin_cache = _LocalSkinCache()
    return tuple(
        FeatureLayerPlan(
            layer.layer_id,
            layer.z_mm,
            tuple(_local_plans(plans, skin_masks[index], parameters, angle, layer.z_mm, fraction, skin_cache, layer_index=index)),
            index in bottom,
            index in top,
        )
        for index, layer, plans, angle, fraction in staged
    )


class _LocalSkinCache:
    """Decoupled XY cache for internal faces, OCCT skin/sparse Booleans, and angled hatches."""

    def __init__(self) -> None:
        self.internal_shapes: dict[object, object] = {}
        self.bool_regions: dict[object, tuple[tuple[PlanarRegion, ...], tuple[PlanarRegion, ...]]] = {}
        self.hatches: dict[object, tuple[tuple[tuple[tuple[float, float], tuple[float, float]], ...], tuple[tuple[tuple[float, float], tuple[float, float]], ...]]] = {}


def _local_plans(plans, mask, parameters, angle, z_mm, fraction, skin_cache=None, *, layer_index: int = 0):
    if mask is None or not mask.Faces() or fraction >= 1.0:
        return plans
    return [_apply_local_skin(plan, mask, parameters, angle, z_mm, skin_cache, layer_index=layer_index) for plan in plans]


def _compute_skin_sparse_xy(plan, ikey, mask, parameters, angle, layer_index, z_mm, skin_cache):
    skin_regs, sparse_regs = _cached_skin_regions(plan, ikey, mask, z_mm, skin_cache)
    dense_xy = tuple(
        ((a[0], a[1]), (b[0], b[1]))
        for region in skin_regs
        for a, b in _angled_hatch(region, parameters.bead_width_mm, angle)
    )
    if parameters.infill_fraction <= 0:
        return (), dense_xy, ()
    sparse_polys_xy = tuple(
        tuple((pt[0], pt[1]) for pt in poly)
        for region in sparse_regs
        for poly in _sparse_region_polylines(region, parameters, parameters.infill_fraction, angle, layer_index, z_mm)
        if len(poly) >= 2
    )
    sparse_xy = tuple((a, b) for poly in sparse_polys_xy for a, b in zip(poly, poly[1:], strict=False))
    return sparse_xy, dense_xy, sparse_polys_xy


def _apply_local_skin(plan, mask, parameters, angle, z_mm, skin_cache=None, *, layer_index: int = 0):
    from dataclasses import replace

    if not plan.internal_regions:
        return plan
    cache = skin_cache if skin_cache is not None else _LocalSkinCache()
    ikey = tuple(_region_xy_key(region) for region in plan.internal_regions)
    pat = normalize_infill_pattern(parameters.infill_pattern)
    gz = round(z_mm, 3) if pat == "gyroid" else 0.0
    hkey = (ikey, id(mask), angle, parameters.bead_width_mm, parameters.infill_fraction, pat, gz)
    cached_segs = cache.hatches.get(hkey)
    if cached_segs is None:
        sparse_xy, dense_xy, sparse_polys_xy = _compute_skin_sparse_xy(
            plan, ikey, mask, parameters, angle, layer_index, z_mm, cache
        )
        cached_segs = (sparse_xy, dense_xy)
        cache.hatches[hkey] = cached_segs
        cache.hatches[(hkey, "polys")] = sparse_polys_xy  # type: ignore[assignment]
    sparse_xy, dense_xy = cached_segs
    sparse_polys_raw = cache.hatches.get((hkey, "polys"), ())
    sparse_segs = tuple(((a[0], a[1], z_mm), (b[0], b[1], z_mm)) for a, b in sparse_xy)
    sparse_polys = tuple(tuple((pt[0], pt[1], z_mm) for pt in poly) for poly in sparse_polys_raw)
    return replace(
        plan,
        infill_segments=sparse_segs,
        infill_polylines=sparse_polys if sparse_polys else sparse_segs,
        local_skin_segments=tuple(((a[0], a[1], z_mm), (b[0], b[1], z_mm)) for a, b in dense_xy),
    )


def _cached_skin_regions(plan, ikey, mask, z_mm, skin_cache):
    from .local_skin import partition_skin_and_sparse
    from .support_geometry import layer_shape, shape_regions

    bkey = (ikey, id(mask))
    cached = skin_cache.bool_regions.get(bkey)
    if cached is not None:
        return cached
    internal = skin_cache.internal_shapes.get(ikey)
    if internal is None:
        internal = layer_shape(PlanarSliceLayer(plan.layer_id, z_mm, plan.internal_regions))
        skin_cache.internal_shapes[ikey] = internal
    skin, sparse = partition_skin_and_sparse(internal, mask)
    result = (
        shape_regions(skin, 0.0, f"{plan.region_id}-skin"),
        shape_regions(sparse, 0.0, f"{plan.region_id}-sparse"),
    )
    skin_cache.bool_regions[bkey] = result
    return result


def _polygon_area_perimeter(loop: tuple[Vector3, ...]) -> tuple[float, float]:
    n = len(loop)
    if n < 3:
        return 0.0, 0.0
    area2 = 0.0
    perim = 0.0
    for i in range(n - 1):
        x0, y0 = float(loop[i][0]), float(loop[i][1])
        x1, y1 = float(loop[i + 1][0]), float(loop[i + 1][1])
        area2 += x0 * y1 - x1 * y0
        perim += math.hypot(x1 - x0, y1 - y0)
    if loop[0] != loop[-1]:
        x0, y0 = float(loop[-1][0]), float(loop[-1][1])
        x1, y1 = float(loop[0][0]), float(loop[0][1])
        area2 += x0 * y1 - x1 * y0
        perim += math.hypot(x1 - x0, y1 - y0)
    return abs(area2) * 0.5, perim


def _is_viable_sparse_island(region: PlanarRegion, bead_width_mm: float) -> bool:
    """Reject sliver pockets pinched between converging inner walls for sparse infill."""
    outer_a, perim = _polygon_area_perimeter(region.outer)
    hole_a = 0.0
    for hole in region.holes:
        ha, hp = _polygon_area_perimeter(hole)
        hole_a += ha
        perim += hp
    net_area = max(0.0, outer_a - hole_a)
    if net_area < (1.6 * bead_width_mm) ** 2:
        return False
    return (net_area / max(perim, 1.0e-6)) >= 0.30 * bead_width_mm


def _filter_short_sparse_segments(segments: list[Segment3], bead_width_mm: float) -> list[Segment3]:
    """Drop micro sparse-infill crumbs shorter than ~2.4x bead width (min 1.0 mm)."""
    min_len = max(1.0, 2.4 * bead_width_mm)
    min_sq = min_len * min_len
    return [
        seg
        for seg in segments
        if (
            (seg[1][0] - seg[0][0]) ** 2
            + (seg[1][1] - seg[0][1]) ** 2
            + (seg[1][2] - seg[0][2]) ** 2
        )
        >= min_sq
    ]


def _flatten_polylines_3d(polylines: list[Polyline3]) -> list[Segment3]:
    return [(a, b) for poly in polylines for a, b in zip(poly, poly[1:], strict=False)]


def _flatten_sparse_segments(
    polylines: list[Polyline3],
    parameters: FeatureFillParameters,
    fraction: float,
    is_skin: bool,
) -> list[Segment3]:
    flat = _flatten_polylines_3d(polylines)
    if not is_skin and fraction < 1.0 and normalize_infill_pattern(parameters.infill_pattern) != "gyroid":
        return _filter_short_sparse_segments(flat, parameters.bead_width_mm)
    return flat


def _sparse_region_polylines(
    island: PlanarRegion,
    parameters: FeatureFillParameters,
    fraction: float,
    angle_deg: float,
    layer_index: int,
    z_mm: float,
) -> list[Polyline3]:
    pat = normalize_infill_pattern(parameters.infill_pattern)
    if fraction >= 1.0:
        from ...manufacturing.fff_physics import solid_line_spacing_mm

        spacing = (
            solid_line_spacing_mm(parameters.bead_width_mm, parameters.layer_height_mm)
            if parameters.layer_height_mm is not None and parameters.layer_height_mm > 0.0
            else parameters.bead_width_mm
        )
        return list(_angled_hatch(island, spacing, angle_deg))
    if not _is_viable_sparse_island(island, parameters.bead_width_mm):
        return []
    if pat == "rectilinear" and parameters.infill_angle_deg == 0.0:
        spacing = parameters.bead_width_mm / fraction
        return list(_angled_hatch(island, spacing, angle_deg))
    raw_polys = generate_pattern_polylines(
        island,
        bead_width_mm=parameters.bead_width_mm,
        infill_fraction=fraction,
        pattern=pat,
        base_angle_deg=parameters.infill_angle_deg,
        alternate_angle_deg=parameters.alternate_angle_deg,
        layer_index=layer_index,
        z_mm=z_mm,
        layer_height_mm=parameters.layer_height_mm,
    )
    if pat == "gyroid":
        return raw_polys
    min_len = max(1.0, 2.4 * parameters.bead_width_mm)
    return [
        poly
        for poly in raw_polys
        if sum(math.dist(a, b) for a, b in zip(poly, poly[1:], strict=False)) >= min_len
    ]


def _sparse_region_segments(
    island: PlanarRegion,
    parameters: FeatureFillParameters,
    fraction: float,
    angle_deg: float,
    layer_index: int,
    z_mm: float,
) -> list[Segment3]:
    segs = _flatten_polylines_3d(
        _sparse_region_polylines(island, parameters, fraction, angle_deg, layer_index, z_mm)
    )
    if fraction < 1.0 and normalize_infill_pattern(parameters.infill_pattern) != "gyroid":
        return _filter_short_sparse_segments(segs, parameters.bead_width_mm)
    return segs


def _plan_region(
    layer: PlanarSliceLayer,
    region: PlanarRegion,
    partition: tuple[tuple[tuple[Vector3, ...], ...], tuple[PlanarRegion, ...]],
    parameters: FeatureFillParameters,
    fraction: float,
    angle_deg: float,
    is_skin: bool,
    *,
    layer_index: int = 0,
) -> FeatureRegionPlan:
    walls, internal = partition
    polylines: list[Polyline3] = []
    segments: list[Segment3] = []
    thin_paths: tuple[MedialThinWallPath, ...] = ()
    warnings: list[str] = []
    if internal and fraction > 0.0:
        for island in internal:
            polys = _sparse_region_polylines(island, parameters, fraction, angle_deg, layer_index, layer.z_mm)
            polylines.extend(polys)
            segments.extend(_flatten_sparse_segments(polys, parameters, fraction, is_skin))
    if not internal:
        feature_type = "thin_wall"
        if not walls:
            from .thin_wall_fill import thin_wall_medial_paths

            thin_paths, sliver_warnings = thin_wall_medial_paths(
                region, parameters.bead_width_mm, layer.z_mm
            )
            warnings.extend(w.code for w in sliver_warnings)
            for mpath in thin_paths:
                pts = tuple(mp.position for mp in mpath.points)
                if len(pts) >= 2:
                    polylines.append(pts)
                    segments.extend(zip(pts, pts[1:], strict=False))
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
        source_region=region,
        infill_polylines=tuple(polylines),
        thin_wall_paths=thin_paths,
        warnings=tuple(warnings),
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
    internal_dist = max(
        0.5 * parameters.bead_width_mm,
        (parameters.wall_count - parameters.infill_overlap_fraction) * parameters.bead_width_mm,
    )
    if inset_region is _DEFAULT_INSET_REGION:
        distances = tuple(
            (pass_index + 0.5) * parameters.bead_width_mm
            for pass_index in range(parameters.wall_count)
        ) + (internal_dist,)
        outcomes = inset_region_multi(region, distances)
        return _collect_partition_outcomes(outcomes, parameters.wall_count, _INNER_VANISH_CODES)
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
        internal = inset_region(region, internal_dist)
    except PlanarOffsetError as err:
        if walls and err.code in _INNER_VANISH_CODES:
            internal = ()
        else:
            raise
    if not walls and not internal:
        return (), ()
    return tuple(walls), tuple(internal)


def _collect_partition_outcomes(
    outcomes: list[tuple[tuple[PlanarRegion, ...] | None, tuple[str, str] | None]],
    wall_count: int,
    inner_vanish_codes: frozenset[str],
) -> tuple[tuple[tuple[Vector3, ...], ...], tuple[PlanarRegion, ...]]:
    walls: list[tuple[Vector3, ...]] = []
    for pass_index in range(wall_count):
        islands, err = outcomes[pass_index]
        if err is not None:
            if pass_index > 0 and err[0] in inner_vanish_codes:
                break
            raise PlanarOffsetError(*err)
        assert islands is not None
        for island in islands:
            walls.extend((island.outer, *island.holes))
    int_islands, int_err = outcomes[-1]
    if int_err is not None:
        if walls and int_err[0] in inner_vanish_codes:
            internal: tuple[PlanarRegion, ...] = ()
        else:
            raise PlanarOffsetError(*int_err)
    else:
        assert int_islands is not None
        internal = int_islands
    if not walls and not internal:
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
    from dataclasses import replace as _replace

    moved_thin = tuple(
        MedialThinWallPath(
            source_region.region_id,
            tuple(_replace(pt, z=layer.z_mm) for pt in mp.points),
        )
        for mp in template.thin_wall_paths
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
        source_region=source_region,
        infill_polylines=tuple(move_loop(poly) for poly in template.infill_polylines),
        thin_wall_paths=moved_thin,
        warnings=template.warnings,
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
