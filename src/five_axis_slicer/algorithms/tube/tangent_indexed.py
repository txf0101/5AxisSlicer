"""Actual-tangent bounded layer candidates; manufacturing checks stay downstream."""

from collections.abc import Callable
import math

from ...manufacturing.setup import TubeProcessParameters
from ...manufacturing.toolpath import GeneratedToolpath
from ...models import CadModel
from .bounded_indexed import BoundedIndexedSlicePlan, _append_path, _band_paths, _checkpoint
from .geometry import TubeFeature
from .indexed import TubePlanningError, TubeRegion, TubeSliceLayer, _PathBuilder
from .wedge_layers import LayerBand
from .wedge_material import _vector
from .wedge_plan import WedgeBoundaryPlane, WedgeRegionBoundary


def plan_tangent_bands(
    feature: TubeFeature,
    parameters: TubeProcessParameters,
) -> tuple[tuple[TubeRegion, ...], tuple[LayerBand, ...]]:
    """Share actual tangent planes and distribute the exact length without a tail.

    A circular exit section gives the full column-height extrema between the
    two planes. This is a layer-domain check, not a bead coverage certificate.
    Each domain must fit one terminal column under the existing 0.5--1.5 height
    contract; unsupported curvature is rejected rather than silently split.
    """
    height = parameters.layer_height_mm
    length = feature.centerline_length_mm
    count = max(1, round(length / height))
    if count > 1_000_000:
        raise TubePlanningError("tube.tangent_allocation_exceeded", str(count))
    regions, bands = [], []
    walked = 0.0
    primitives = []
    for primitive in feature.centerline:
        walked += primitive.length_mm
        primitives.append((walked, primitive.source_face_id))
    for index in range(count):
        start, end = length * index / count, length * (index + 1) / count
        p0, n0 = feature.point_tangent_at(start)
        p1, n1 = feature.point_tangent_at(end)
        cosine = math.fsum(a * b for a, b in zip(n0, n1))
        if cosine <= 1e-12:
            raise TubePlanningError("tube.tangent_planes_crossed", str(index))
        cosine = min(1.0, cosine)
        central = math.fsum(n * (b - a) for n, a, b in zip(n0, p0, p1)) / cosine
        spread = feature.outer_radius_mm * math.sqrt(max(0.0, 1 - cosine * cosine)) / cosine
        low, high = central - spread, central + spread
        if low < height * 0.5 - 1e-8 or high > height * 1.5 + 1e-8:
            raise TubePlanningError(
                "tube.tangent_column_height_out_of_range",
                f"domain {index}: {low:.9g}..{high:.9g} mm",
            )
        middle, _ = feature.point_tangent_at((start + end) / 2)
        error = math.dist(middle, tuple((a + b) / 2 for a, b in zip(p0, p1)))
        face = next(face for stop, face in primitives if stop >= (start + end) / 2)
        region_id = f"tangent-region-{index + 1:05d}"
        region = TubeRegion(region_id, start, end, n1, math.acos(cosine), error, face)
        boundary = WedgeRegionBoundary(
            region_id, WedgeBoundaryPlane(p0, n0), WedgeBoundaryPlane(p1, n1)
        )
        regions.append(region)
        bands.append(LayerBand(region_id, 0, p0, n1, 0, height, boundary))
    return tuple(regions), tuple(bands)


def generate_tangent_bounded_toolpath(
    operation_id: str,
    model: CadModel,
    feature: TubeFeature,
    parameters: TubeProcessParameters,
    *,
    checkpoint: Callable[[], None] | None = None,
) -> tuple[BoundedIndexedSlicePlan, GeneratedToolpath, int]:
    """Generate an explicit candidate using the shared Tube paths and connections.

    The current default generator is unaffected. Export qualification requires
    independent coverage, support, axis/NC and full chronological collision
    checks of this changed layer family and its new connections.
    """
    if parameters.safe_clearance_mm < max(parameters.bead_width_mm, parameters.layer_height_mm):
        raise TubePlanningError(
            "tube.safe_connection_clearance_insufficient",
            "clearance must cover at least one deposited bead envelope",
        )
    _checkpoint(checkpoint)
    regions, bands = plan_tangent_bands(feature, parameters)
    builder = _PathBuilder(operation_id, parameters)
    layers, layer_bands, residual_count = _build_layers(
        builder, model, feature, regions, bands, checkpoint
    )
    _checkpoint(checkpoint)
    plan = BoundedIndexedSlicePlan(
        regions,
        tuple(layers),
        feature.centerline_length_mm,
        parameters.layer_height_mm,
        parameters.contour_chord_error_mm,
        generation_strategy="tangent_bounded_wall_tracks_v1",
        residual_task_count=residual_count,
        maximum_track_width_mm=parameters.bead_width_mm,
        band_records=bands,
        layer_bands=tuple(layer_bands),
    )
    toolpath = GeneratedToolpath(
        f"{operation_id}-tangent-bounded-v1",
        operation_id,
        points=tuple(builder.points),
        events=tuple(builder.events),
    )
    return plan, toolpath, residual_count


def _build_layers(
    builder: _PathBuilder,
    model: CadModel,
    feature: TubeFeature,
    regions: tuple[TubeRegion, ...],
    bands: tuple[LayerBand, ...],
    checkpoint: Callable[[], None] | None,
) -> tuple[list[TubeSliceLayer], list[tuple[str, LayerBand]], int]:
    parameters = builder.parameters
    layers: list[TubeSliceLayer] = []
    layer_bands: list[tuple[str, LayerBand]] = []
    residual_count = 0
    previous_axis = None
    for region, band in zip(regions, bands, strict=True):
        _checkpoint(checkpoint)
        paths, residuals = _band_paths(model, feature, band, parameters, checkpoint)
        if not paths:
            raise TubePlanningError("tube.empty_region", region.region_id)
        residual_count += residuals
        origin = _vector(
            tuple(p + band.center_mm * n for p, n in zip(band.origin, band.build_axis)), "origin"
        )
        layer = TubeSliceLayer(
            f"layer-{len(layers) + 1:05d}",
            region.region_id,
            (region.start_distance_mm + region.end_distance_mm) / 2,
            origin,
            band.build_axis,
            parameters.layer_height_mm,
            "bounded_columns",
        )
        layers.append(layer)
        layer_bands.append((layer.layer_id, band))
        for path in paths:
            _checkpoint(checkpoint)
            indexed = (
                previous_axis is not None and math.dist(previous_axis, band.build_axis) > 1e-10
            )
            _append_path(builder, layer, path, indexed)
            previous_axis = band.build_axis
    return layers, layer_bands, residual_count
