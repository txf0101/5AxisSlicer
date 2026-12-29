"""O(L) top-down cumulative overhang support generator (everywhere or buildplate_only).

Angles are radians from the vertical. Layer Z is the deposition plane; a top
contact at Z requires at least ``layer_height + z_gap`` centreline separation.
Supports both ``everywhere`` (part-to-part columns stopping cleanly with a
floor Z-air-gap) and ``buildplate_only`` (strictly plate-connected columns).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
import math

import cadquery as cq

from ...manufacturing.toolpath import GeneratedToolpath
from .medial_thin_wall import is_unprintable_sliver
from .region import PlanarRegion, PlanarSliceLayer
from .support_geometry import (
    AREA_EPSILON,
    PlanarSupportError,
    empty_shape,
    intersect_shape,
    layer_shape,
    offset_shape,
    shape_area,
    shape_regions,
    subtract_shape,
    union_shapes,
)
from .zigzag import ZigzagParameters, _ZigzagBuilder, _hatch_segments

SUPPORT_PLACEMENTS = ("everywhere", "buildplate_only")


@dataclass(frozen=True, slots=True)
class SupportParameters:
    layer_height_mm: float
    overhang_angle_rad: float = math.pi / 4
    xy_gap_mm: float = 0.4
    z_gap_mm: float = 0.2
    interface_layers: int = 2
    line_spacing_mm: float = 2.0
    interface_spacing_mm: float = 0.4
    bead_width_mm: float = 0.4
    pattern: str = "lines"
    placement: str = "buildplate_only"

    def __post_init__(self) -> None:
        positive = (
            self.layer_height_mm,
            self.line_spacing_mm,
            self.interface_spacing_mm,
            self.bead_width_mm,
        )
        if any(not math.isfinite(value) or value <= 0 for value in positive):
            raise PlanarSupportError(
                "planar.support_parameter_invalid", "positive dimensions required"
            )
        if any(not math.isfinite(value) or value < 0 for value in (self.xy_gap_mm, self.z_gap_mm)):
            raise PlanarSupportError("planar.support_parameter_invalid", "gaps must be nonnegative")
        if (
            not math.isfinite(self.overhang_angle_rad)
            or not 0 <= self.overhang_angle_rad < math.pi / 2
        ):
            raise PlanarSupportError(
                "planar.support_parameter_invalid", "angle must be in [0, pi/2)"
            )
        if type(self.interface_layers) is not int or not 0 <= self.interface_layers <= 100:
            raise PlanarSupportError(
                "planar.support_parameter_invalid", "interface layers must be 0..100"
            )
        if self.pattern not in {"lines", "grid"}:
            raise PlanarSupportError(
                "planar.support_parameter_invalid", "pattern must be lines or grid"
            )
        if self.placement not in SUPPORT_PLACEMENTS:
            raise PlanarSupportError(
                "planar.support_parameter_invalid",
                "placement must be 'everywhere' or 'buildplate_only'",
            )


@dataclass(frozen=True, slots=True)
class SupportDiagnostic:
    code: str
    layer_id: str
    detail: str
    area_mm2: float = 0.0


@dataclass(frozen=True, slots=True)
class SupportLayer:
    layer_id: str
    z_mm: float
    body_regions: tuple[PlanarRegion, ...]
    interface_regions: tuple[PlanarRegion, ...]


@dataclass(frozen=True, slots=True)
class SupportPlan:
    layers: tuple[SupportLayer, ...]
    diagnostics: tuple[SupportDiagnostic, ...]
    unsupported_area_mm2: float


def generate_support_plan(
    layers: tuple[PlanarSliceLayer, ...],
    parameters: SupportParameters,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> SupportPlan:
    """Detect overhangs and propagate support columns via a single O(L) top-down sweep."""
    _checkpoint(cancelled)
    _validate_layers(layers, parameters.layer_height_mm)
    try:
        objects: list[cq.Shape] = []
        object_cache: dict[object, cq.Shape] = {}
        for layer in layers:
            _checkpoint(cancelled)
            key = _layer_xy_key(layer)
            if key not in object_cache:
                object_cache[key] = layer_shape(layer)
            objects.append(object_cache[key])
        return _generate_plan(layers, objects, parameters, cancelled)
    except PlanarSupportError:
        raise
    except Exception as error:
        from ...postprocessing.indexed_tube import GenerationCancelled

        if isinstance(error, GenerationCancelled):
            raise
        raise PlanarSupportError("planar.support_kernel_failed", str(error)) from error


def _validate_layers(layers: tuple[PlanarSliceLayer, ...], height: float) -> None:
    if len(layers) < 2:
        raise PlanarSupportError(
            "planar.support_layers_insufficient", "at least two layers required"
        )
    if len({layer.layer_id for layer in layers}) != len(layers):
        raise PlanarSupportError("planar.support_layer_id_duplicate", "layer ids must be unique")
    for index, layer in enumerate(layers):
        if not math.isfinite(layer.z_mm):
            raise PlanarSupportError("planar.support_layer_invalid", layer.layer_id)
        if index and not math.isclose(
            layer.z_mm - layers[index - 1].z_mm, height, rel_tol=1.0e-7, abs_tol=1.0e-7
        ):
            raise PlanarSupportError("planar.support_layer_spacing_invalid", layer.layer_id)


def _compute_contacts(layers, objects, parameters, cancelled):
    allowance = parameters.layer_height_mm * math.tan(parameters.overhang_angle_rad)
    contacts = [empty_shape()]
    allowance_cache: dict[int, cq.Shape] = {}
    contact_cache: dict[tuple[int, int], cq.Shape] = {}
    for index in range(1, len(layers)):
        _checkpoint(cancelled)
        prev_key = id(objects[index - 1])
        if prev_key not in allowance_cache:
            allowance_cache[prev_key] = offset_shape(objects[index - 1], allowance)
        key = (id(objects[index]), prev_key)
        if key not in contact_cache:
            contact_cache[key] = subtract_shape(objects[index], allowance_cache[prev_key])
        contacts.append(contact_cache[key])
    return contacts


def _compute_blockers(objects, xy_gap_mm, cancelled):
    blockers: list[cq.Shape] = []
    cache: dict[int, cq.Shape] = {}
    for shape in objects:
        _checkpoint(cancelled)
        key = id(shape)
        if key not in cache:
            cache[key] = offset_shape(shape, xy_gap_mm)
        blockers.append(cache[key])
    return blockers


def _generate_plan(layers, objects, parameters, cancelled):
    contacts = _compute_contacts(layers, objects, parameters, cancelled)
    total_unsupported = sum(shape_area(shape) for shape in contacts)
    if total_unsupported <= AREA_EPSILON:
        empty_layers = tuple(SupportLayer(layer.layer_id, layer.z_mm, (), ()) for layer in layers)
        return SupportPlan(empty_layers, (), 0.0)
    gap_layers = int(math.ceil(parameters.z_gap_mm / parameters.layer_height_mm - 1.0e-9))
    blockers = _compute_blockers(objects, parameters.xy_gap_mm, cancelled)
    candidates, interfaces = _sweep_contacts_linear(
        contacts, blockers, gap_layers, parameters.interface_layers, cancelled
    )
    if parameters.placement == "everywhere":
        connected = _apply_floor_air_gap(candidates, objects, gap_layers, cancelled)
        diagnostics = []
        for idx, contact in enumerate(contacts):
            if shape_area(contact) > AREA_EPSILON and idx - 1 - gap_layers < 0:
                diagnostics.append(
                    SupportDiagnostic(
                        "planar.support_unreachable_from_buildplate",
                        layers[idx].layer_id,
                        "Contact too close to build plate for configured Z gap",
                        shape_area(contact),
                    )
                )
    else:
        connected = _filter_plate_connected(candidates, cancelled)
        diagnostics = _contact_diagnostics(layers, contacts, connected, blockers, gap_layers)
    output = _build_support_layers(layers, connected, interfaces, cancelled)
    return SupportPlan(tuple(output), tuple(diagnostics), total_unsupported)


def _clip_active_iface(
    active_iface: deque[tuple[cq.Shape, int]],
    blocker: cq.Shape,
) -> deque[tuple[cq.Shape, int]]:
    next_iface: deque[tuple[cq.Shape, int]] = deque()
    for col, remaining in active_iface:
        clipped = subtract_shape(col, blocker)
        if remaining > 0 and clipped.Faces():
            next_iface.append((clipped, remaining))
    return next_iface


def _advance_sweep_step(
    pending_gap: deque[cq.Shape],
    accumulated: cq.Shape,
    active_iface: deque[tuple[cq.Shape, int]],
    blocker: cq.Shape,
    gap_layers: int,
    interface_layers: int,
) -> tuple[deque[cq.Shape], cq.Shape, deque[tuple[cq.Shape, int]]]:
    next_pending = deque(subtract_shape(col, blocker) for col in pending_gap)
    if accumulated.Faces():
        accumulated = subtract_shape(accumulated, blocker)
    if interface_layers > 0 and active_iface:
        active_iface = _clip_active_iface(active_iface, blocker)
    if len(next_pending) > gap_layers:
        released = next_pending.popleft()
        if released.Faces():
            accumulated = union_shapes([accumulated, released])
            if interface_layers > 0:
                active_iface.append((released, interface_layers))
    return next_pending, accumulated, active_iface


def _sweep_contacts_linear(contacts, blockers, gap_layers, interface_layers, cancelled):
    """Single top-down O(L) sweep: accumulated = (accumulated U overhang[L]) \\ blocker[L-1]."""
    n = len(contacts)
    candidates = [empty_shape() for _ in range(n)]
    interfaces = [empty_shape() for _ in range(n)]
    accumulated = empty_shape()
    pending_gap: deque[cq.Shape] = deque()
    active_iface: deque[tuple[cq.Shape, int]] = deque()
    for index in range(n - 1, -1, -1):
        _checkpoint(cancelled)
        pending_gap, accumulated, active_iface = _advance_sweep_step(
            pending_gap, accumulated, active_iface, blockers[index], gap_layers, interface_layers
        )
        candidates[index] = accumulated
        if active_iface:
            interfaces[index] = union_shapes([col for col, _rem in active_iface])
            active_iface = deque((col, rem - 1) for col, rem in active_iface if rem - 1 > 0)
        incoming = contacts[index] if shape_area(contacts[index]) > AREA_EPSILON else empty_shape()
        pending_gap.append(incoming)
    return candidates, interfaces


def _apply_floor_air_gap(candidates, objects, gap_layers, cancelled):
    """Stop every column landing on a lower part surface with a clean floor Z-air-gap."""
    floor_gap = max(1, gap_layers)
    n = len(candidates)
    out = []
    for index in range(n):
        _checkpoint(cancelled)
        col = candidates[index]
        if col.Faces():
            for below in range(max(0, index - floor_gap), index):
                if objects[below].Faces():
                    col = subtract_shape(col, objects[below])
        out.append(col)
    return out


def _filter_plate_connected(candidates, cancelled):
    connected: list[cq.Shape] = []
    for index, candidate in enumerate(candidates):
        _checkpoint(cancelled)
        if index == 0 or candidate is connected[-1]:
            connected.append(candidate)
        else:
            connected.append(intersect_shape(candidate, connected[-1]))
    return connected


def _build_support_layers(layers, connected, interfaces, cancelled):
    output = []
    for index, layer in enumerate(layers):
        _checkpoint(cancelled)
        interface = intersect_shape(connected[index], interfaces[index])
        body = subtract_shape(connected[index], interface)
        output.append(
            SupportLayer(
                layer.layer_id,
                layer.z_mm,
                shape_regions(body, layer.z_mm, "support-body"),
                shape_regions(interface, layer.z_mm, "support-interface"),
            )
        )
    return output


def _layer_xy_key(layer):
    return tuple(
        (
            tuple((round(point[0], 7), round(point[1], 7)) for point in region.outer),
            tuple(
                tuple((round(point[0], 7), round(point[1], 7)) for point in hole)
                for hole in region.holes
            ),
        )
        for region in layer.regions
    )


def _contact_diagnostics(layers, contacts, connected, blockers, gap_layers):
    diagnostics = []
    for index, contact in enumerate(contacts):
        area = shape_area(contact)
        if area <= AREA_EPSILON:
            continue
        top = index - 1 - gap_layers
        service_target = contact
        if top >= 0:
            for blocker_index in range(index - 1, top - 1, -1):
                service_target = subtract_shape(service_target, blockers[blocker_index])
        served = connected[top] if top >= 0 else empty_shape()
        unserved = shape_area(subtract_shape(service_target, served))
        if unserved > AREA_EPSILON:
            diagnostics.append(
                SupportDiagnostic(
                    "planar.support_unreachable_from_buildplate",
                    layers[index].layer_id,
                    "Some contact area has no vertical build-plate route after XY/Z gaps",
                    unserved,
                )
            )
    return diagnostics


def generate_support_toolpath(
    operation_id: str,
    plan: SupportPlan,
    parameters: SupportParameters,
    *,
    deposition_feedrate_mm_min: float = 600.0,
    travel_feedrate_mm_min: float = 1800.0,
    retract_length_mm: float = 1.0,
    skip_micro_slivers: bool = False,
    cancelled: Callable[[], bool] | None = None,
) -> GeneratedToolpath:
    """Hatch inset support domains with optional medial-thin-wall & sliver handling."""
    process = ZigzagParameters(
        parameters.line_spacing_mm,
        parameters.bead_width_mm,
        parameters.layer_height_mm,
        deposition_feedrate_mm_min,
        travel_feedrate_mm_min,
        retract_length_mm,
    )
    builder = _ZigzagBuilder(operation_id, process)
    stages: dict[tuple[str, str], str] = {}
    for index, layer in enumerate(plan.layers):
        _checkpoint(cancelled)
        for regions, interface in ((layer.body_regions, False), (layer.interface_regions, True)):
            spacing = parameters.interface_spacing_mm if interface else parameters.line_spacing_mm
            role = "support_interface" if interface else "support_material"
            stage = "planar_support_interface" if interface else "planar_support"
            for region in regions:
                _checkpoint(cancelled)
                stages[(layer.layer_id, region.region_id)] = stage
                _add_support_region(
                    builder,
                    layer,
                    region,
                    parameters,
                    spacing,
                    role,
                    index,
                    cancelled,
                    skip_micro_slivers=skip_micro_slivers,
                )
    return _stage_toolpath(operation_id, builder, stages)


def _add_support_region(
    builder,
    layer,
    region,
    parameters,
    spacing,
    role,
    index,
    cancelled,
    *,
    skip_micro_slivers: bool = False,
):
    source_layer = PlanarSliceLayer(layer.layer_id, layer.z_mm, (region,))
    inset = offset_shape(layer_shape(source_layer), -0.5 * parameters.bead_width_mm)
    clipped = shape_regions(inset, layer.z_mm, region.region_id)
    count = 0
    for part in clipped:
        _checkpoint(cancelled)
        vertical = parameters.pattern == "grid" and index % 2 == 1
        oriented = _swap_xy(part) if vertical else part
        segments = _hatch_segments(oriented, spacing)
        if not segments:
            height = max(p[1] for p in oriented.outer) - min(p[1] for p in oriented.outer)
            segments = _hatch_segments(oriented, height) if height > 1.0e-8 else ()
        for path_index, segment in enumerate(segments):
            _checkpoint(cancelled)
            points = tuple((point[1], point[0]) if vertical else point for point in segment)
            builder._add_path(
                source_layer,
                region,
                points if path_index % 2 == 0 else points[::-1],
                role,
            )
            count += 1
    if count == 0:
        if not skip_micro_slivers:
            raise PlanarSupportError(
                "planar.support_region_too_narrow",
                f"Support region {region.region_id} on {layer.layer_id} is narrower than bead width",
            )
        _add_narrow_support_fallback(builder, source_layer, region, parameters, role)


def _add_narrow_support_fallback(builder, source_layer, region, parameters, role) -> None:
    """Use medial thin-wall pass for narrow printable regions; skip micro-slivers gracefully."""
    if is_unprintable_sliver(region, parameters.bead_width_mm) is not None:
        builder.warnings.append("planar.micro_sliver_skipped")
        return
    from .thin_wall_fill import thin_wall_medial_paths

    paths, warnings = thin_wall_medial_paths(region, parameters.bead_width_mm, source_layer.z_mm)
    builder.warnings.extend(w.code for w in warnings)
    emitted = 0
    for mpath in paths:
        if len(mpath.points) >= 2:
            builder._add_path(source_layer, region, tuple((mp.x, mp.y) for mp in mpath.points), role)
            emitted += 1
    if emitted == 0:
        builder.warnings.append("planar.micro_sliver_skipped")


def _swap_xy(region):
    def swap(loop):
        return tuple((point[1], point[0], point[2]) for point in loop)

    return PlanarRegion(
        region.region_id, swap(region.outer), tuple(swap(hole) for hole in region.holes)
    )


def _stage_toolpath(operation_id, builder, stages):
    points = tuple(
        replace(point, stage_id=stages[(point.layer_id, point.region_id)])
        for point in builder.points
    )
    events = tuple(
        replace(event, stage_id=stages[(event.layer_id, event.region_id)])
        for event in builder.events
    )
    return GeneratedToolpath(
        f"{operation_id}-support-v1", operation_id, points=points, events=events
    )


def _checkpoint(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        from ...postprocessing.indexed_tube import GenerationCancelled

        raise GenerationCancelled("Planar support generation cancelled")
