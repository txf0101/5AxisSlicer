"""Bounded chart polyline reduction before kernel offsets.

Dense nearly collinear cylinder samples can create spurious tiny offset loops.
Reduction is bounded to 0.001 mm in the isometric cylindrical chart; it does
not permit crossing output, empty fallback contours, or unreported missing fill.
"""

from __future__ import annotations

from dataclasses import replace
import math

from ..planar.feature_fill import (
    FeatureFillParameters,
    _LocalSkinCache,
    _apply_local_skin,
    _layer_cache_meta,
    _sparse_region_segments,
    plan_feature_fill,
)


def _scale_u_loop(loop, factor: float):
    return tuple((float(p[0]) * factor, float(p[1]), float(p[2])) for p in loop)


def _scale_u_region(region, factor: float):
    return replace(
        region,
        outer=_scale_u_loop(region.outer, factor),
        holes=tuple(_scale_u_loop(h, factor) for h in region.holes),
    )


def _scale_u_layer(layer, factor: float):
    return replace(layer, regions=tuple(_scale_u_region(r, factor) for r in layer.regions))


def _scale_u_segments(segments, factor: float):
    return tuple(
        ((float(a[0]) * factor, float(a[1]), float(a[2])), (float(b[0]) * factor, float(b[1]), float(b[2])))
        for a, b in segments
    )


def _fill_coherent_radial_region(rplan, mask, parameters, angle, layer_index, z_mm, r_ref, skin_cache):
    if not rplan.internal_regions:
        return rplan
    to_ref, to_iso = r_ref / z_mm, z_mm / r_ref
    ref_internal = tuple(_scale_u_region(reg, to_ref) for reg in rplan.internal_regions)
    if mask is not None and mask.Faces():
        updated = _apply_local_skin(
            replace(rplan, internal_regions=ref_internal),
            mask,
            parameters,
            angle,
            z_mm,
            skin_cache,
            layer_index=layer_index,
        )
        return replace(
            rplan,
            infill_segments=_scale_u_segments(updated.infill_segments, to_iso),
            local_skin_segments=_scale_u_segments(updated.local_skin_segments, to_iso),
            infill_fraction=parameters.infill_fraction,
        )
    sparse = tuple(
        seg
        for island in ref_internal
        for seg in _sparse_region_segments(island, parameters, parameters.infill_fraction, angle, layer_index, z_mm)
    )
    return replace(
        rplan,
        infill_segments=_scale_u_segments(sparse, to_iso),
        local_skin_segments=(),
        infill_fraction=parameters.infill_fraction,
    )


def _coherent_skin_masks(simplified, base_plans, parameters, r_ref: float):
    from ..planar.local_skin import local_skin_masks

    occupied = [i for i, layer in enumerate(simplified) if layer.regions]
    bottom = set(occupied[: parameters.bottom_solid_layers])
    top = set(occupied[-parameters.top_solid_layers :]) if parameters.top_solid_layers else set()
    active_skin = {
        i for i, p in enumerate(base_plans)
        if not (p.is_bottom_skin or p.is_top_skin) and any(r.internal_regions for r in p.regions)
    }
    if not active_skin:
        return [None] * len(simplified)
    ref_layers = tuple(
        _scale_u_layer(layer, r_ref / layer.z_mm) if layer.z_mm > 0.0 else layer
        for layer in simplified
    )
    return local_skin_masks(ref_layers, parameters, bottom | top, active_indices=active_skin)


def _fill_coherent_radial_sparse(simplified, base_plans, parameters, r_ref: float):
    skin_masks = _coherent_skin_masks(simplified, base_plans, parameters, r_ref)
    skin_cache = _LocalSkinCache()
    out = []
    for idx, plan in enumerate(base_plans):
        if plan.is_bottom_skin or plan.is_top_skin or plan.z_mm <= 0.0:
            out.append(plan)
            continue
        angle, _, _ = _layer_cache_meta(simplified[idx], parameters, False, parameters.infill_fraction, idx)
        regions = tuple(
            _fill_coherent_radial_region(
                rplan, skin_masks[idx], parameters, angle, idx, plan.z_mm, r_ref, skin_cache
            )
            for rplan in plan.regions
        )
        out.append(replace(plan, regions=regions))
    return tuple(out)


def radial_feature_fill(layers, parameters: FeatureFillParameters):
    simplified = tuple(
        replace(
            layer,
            regions=tuple(
                replace(
                    region,
                    outer=_closed_reduce(region.outer),
                    holes=tuple(_closed_reduce(hole) for hole in region.holes),
                )
                for region in layer.regions
            ),
        )
        for layer in layers
    )
    radii = [layer.z_mm for layer in simplified if layer.regions and layer.z_mm > 0.0]
    if parameters.infill_fraction < 1.0 and len(radii) >= 2 and (max(radii) - min(radii)) > 1.0e-6:
        r_ref = 0.5 * (min(radii) + max(radii))
        base_plans = plan_feature_fill(
            simplified, replace(parameters, infill_fraction=0.0), enable_local_skin=False
        )
        plans = _fill_coherent_radial_sparse(simplified, base_plans, parameters, r_ref)
    else:
        plans = plan_feature_fill(simplified, parameters)
    for source, plan in zip(simplified, plans, strict=True):
        for region, filled in zip(source.regions, plan.regions, strict=True):
            if filled.wall_contours and filled.wall_contours[0] == region.outer:
                raise ValueError(f"fan.unresolved_chart_fill: {source.layer_id}")
    return plans


def _closed_reduce(loop):
    split = max(range(1, len(loop) - 1), key=lambda i: math.dist(loop[0], loop[i]))
    return tuple(_reduce(loop[: split + 1])[:-1] + _reduce(loop[split:]))


def _reduce(points):
    if len(points) <= 2:
        return list(points)
    a, b = points[0], points[-1]
    delta = tuple(y - x for x, y in zip(a, b))
    length2 = sum(v * v for v in delta)
    distances = []
    for point in points[1:-1]:
        t = (
            min(1.0, max(0.0, sum((p - x) * d for p, x, d in zip(point, a, delta)) / length2))
            if length2
            else 0.0
        )
        distances.append(math.dist(point, tuple(x + t * d for x, d in zip(a, delta))))
    maximum = max(distances)
    if maximum <= 0.001:
        return [a, b]
    split = distances.index(maximum) + 1
    return _reduce(points[: split + 1])[:-1] + _reduce(points[split:])
