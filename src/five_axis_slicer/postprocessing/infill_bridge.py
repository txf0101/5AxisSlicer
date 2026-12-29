"""Shared bridge propagating PrintCraftPanel shell & sparse-infill settings to all workbenches.

Uses thread-local storage (never a global raceable slot) as a fallback shim for
legacy callers while allowing explicit ``settings=`` arguments on every helper.
Also hosts compact planar product helpers (support+part layer interleaving and
``ProcessGCodeSettings`` wiring) to keep ``planar_product.py`` under its legacy
module-size ceiling.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
import math
import threading
from typing import Any

from ..algorithms.planar.feature_fill import FeatureFillParameters, plan_feature_fill
from ..algorithms.planar.feature_toolpath import FeatureToolpathParameters, generate_feature_toolpath
from ..algorithms.planar.infill_patterns import normalize_infill_pattern
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathEvent, ToolpathPoint
from .process_gcode import (
    ProcessGCodeSettings,
    apply_process_settings,
    unwrap_checked_process_gcode,
    wrap_process_gcode,
)


@dataclass(frozen=True, slots=True)
class ActiveInfillSettings:
    wall_loops: int = 2
    top_shell_layers: int = 4
    bottom_shell_layers: int = 3
    infill_density_percent: int = 20
    infill_pattern: str = "grid"
    infill_angle_deg: float = 45.0
    infill_wall_overlap_percent: int = 15
    link_zigzag: bool = True

    def to_feature_fill_parameters(
        self, bead_width_mm: float, *, layer_height_mm: float | None = None
    ) -> FeatureFillParameters:
        return FeatureFillParameters(
            bead_width_mm=float(bead_width_mm),
            wall_count=max(1, int(self.wall_loops)),
            infill_fraction=max(0.0, min(1.0, float(self.infill_density_percent) / 100.0)),
            top_solid_layers=max(0, int(self.top_shell_layers)),
            bottom_solid_layers=max(0, int(self.bottom_shell_layers)),
            infill_pattern=normalize_infill_pattern(self.infill_pattern),
            infill_angle_deg=float(self.infill_angle_deg),
            infill_overlap_fraction=max(0.0, min(0.5, float(self.infill_wall_overlap_percent) / 100.0)),
            layer_height_mm=layer_height_mm,
        )


_THREAD_LOCAL = threading.local()


def _get_thread_settings() -> ActiveInfillSettings | None:
    return getattr(_THREAD_LOCAL, "active_settings", None)


def _set_thread_settings(value: ActiveInfillSettings | None) -> None:
    _THREAD_LOCAL.active_settings = value


def settings_from_planar_parameters(params: Any) -> ActiveInfillSettings:
    """Build explicit infill settings directly from ``PlanarProcessParameters``."""
    return ActiveInfillSettings(
        wall_loops=max(1, int(getattr(params, "wall_count", 2))),
        top_shell_layers=max(0, int(getattr(params, "top_shell_layers", 3))),
        bottom_shell_layers=max(0, int(getattr(params, "bottom_shell_layers", 3))),
        infill_density_percent=max(0, min(100, round(float(getattr(params, "infill_density", 0.20)) * 100.0))),
        infill_pattern=normalize_infill_pattern(getattr(params, "infill_pattern", "grid")),
        infill_angle_deg=45.0,
        infill_wall_overlap_percent=max(0, min(50, round(float(getattr(params, "infill_overlap_ratio", 0.15)) * 100.0))),
        link_zigzag=True,
    )


def set_active_infill_settings(raw: Mapping[str, Any] | ActiveInfillSettings | None) -> None:
    """Update the current thread's active shell/infill settings from PrintCraftPanel."""
    if raw is None:
        _set_thread_settings(None)
        return
    if isinstance(raw, ActiveInfillSettings):
        _set_thread_settings(raw)
        return
    _set_thread_settings(
        ActiveInfillSettings(
            wall_loops=max(1, int(raw.get("wall_loops", 2))),
            top_shell_layers=max(0, int(raw.get("top_shell_layers", 4))),
            bottom_shell_layers=max(0, int(raw.get("bottom_shell_layers", 3))),
            infill_density_percent=max(0, min(100, int(raw.get("infill_density_percent", 20)))),
            infill_pattern=normalize_infill_pattern(raw.get("infill_pattern", "grid")),
            infill_angle_deg=float(raw.get("infill_angle_deg", 45.0)),
            infill_wall_overlap_percent=max(0, min(50, int(raw.get("infill_wall_overlap_percent", 15)))),
            link_zigzag=bool(raw.get("link_zigzag", True)),
        )
    )


def get_active_infill_settings() -> ActiveInfillSettings | None:
    """Return active shell/infill settings for the current thread."""
    return _get_thread_settings()


@contextmanager
def use_infill_settings(raw: Mapping[str, Any] | ActiveInfillSettings | None) -> Iterator[None]:
    """Temporarily override active shell/infill settings within the current thread."""
    prev = _get_thread_settings()
    set_active_infill_settings(raw)
    try:
        yield
    finally:
        _set_thread_settings(prev)


def try_build_planar_feature_toolpath(
    operation: Any,
    layers: Any,
    *,
    settings: ActiveInfillSettings | None = None,
) -> Any | None:
    """Build a wall + top/bottom shell + multi-pattern sparse infill toolpath when active."""
    active = settings if settings is not None else _get_thread_settings()
    if active is None:
        return None
    p = operation.parameters
    fill_params = active.to_feature_fill_parameters(
        p.bead_width_mm, layer_height_mm=p.layer_height_mm
    )
    filled = plan_feature_fill(layers, fill_params)
    wipe_mm = float(getattr(p, "wipe_distance_mm", 0.0)) if getattr(p, "wipe_on_retract", False) else 0.0
    z_hop = float(getattr(p, "z_hop_mm", max(0.4, 2.0 * p.layer_height_mm)))
    return generate_feature_toolpath(
        operation.operation_id,
        filled,
        FeatureToolpathParameters(
            bead_width_mm=p.bead_width_mm,
            layer_height_mm=p.layer_height_mm,
            deposition_feedrate_mm_min=p.feedrate_mm_min,
            travel_feedrate_mm_min=p.travel_feedrate_mm_min,
            retract_length_mm=p.retract_length_mm,
            z_hop_mm=z_hop,
            seam_position=str(getattr(p, "seam_position", "default")),
            wipe_distance_mm=wipe_mm,
        ),
        stage_prefix="planar",
    )


def radial_infill_kwargs(*, settings: ActiveInfillSettings | None = None) -> dict[str, Any]:
    """Return optional RadialSolidFillParameters infill overrides when craft settings are active."""
    active = settings if settings is not None else _get_thread_settings()
    if active is None:
        return {}
    return {
        "wall_count": active.wall_loops,
        "infill_fraction": active.infill_density_percent / 100.0,
        "top_solid_layers": active.top_shell_layers,
        "bottom_solid_layers": active.bottom_shell_layers,
        "infill_pattern": active.infill_pattern,
        "infill_angle_deg": active.infill_angle_deg,
        "infill_overlap_fraction": active.infill_wall_overlap_percent / 100.0,
    }


def active_substrate_fill_params(
    bead_width_mm: float,
    *,
    settings: ActiveInfillSettings | None = None,
) -> FeatureFillParameters | None:
    """Return FeatureFillParameters for hub/substrate cylinders when craft settings are active."""
    active = settings if settings is not None else _get_thread_settings()
    return None if active is None else active.to_feature_fill_parameters(bead_width_mm)


def _group_points_by_z(
    toolpath: GeneratedToolpath,
) -> dict[int, tuple[list[tuple[int, ToolpathPoint]], list[ToolpathEvent]]]:
    groups: dict[int, tuple[list[tuple[int, ToolpathPoint]], list[ToolpathEvent]]] = {}
    point_bucket: dict[int, int] = {}
    for idx, pt in enumerate(toolpath.points):
        key = round(pt.position[2] * 1000.0)
        bucket = groups.setdefault(key, ([], []))
        bucket[0].append((idx + 1, pt))
        point_bucket[idx + 1] = key
    for ev in toolpath.events:
        seq = int(ev.context.get("sequence_index", 1))
        key = point_bucket.get(seq, next(iter(groups), 0))
        groups.setdefault(key, ([], []))[1].append(ev)
    return groups


def _append_chunk(
    out_pts: list[ToolpathPoint],
    out_evs: list[ToolpathEvent],
    chunk_pts: list[tuple[int, ToolpathPoint]],
    chunk_evs: list[ToolpathEvent],
    *,
    retract_length_mm: float,
    z_hop_mm: float,
) -> None:
    if not chunk_pts:
        return
    if out_pts:
        prev = out_pts[-1]
        first = chunk_pts[0][1]
        out_evs.append(
            ToolpathEvent(
                f"event-{len(out_evs) + 1:07d}",
                "retract",
                first.operation_id,
                first.stage_id,
                first.layer_id,
                first.region_id,
                context={"sequence_index": len(out_pts), "extrusion_length_mm": -retract_length_mm},
            )
        )
        if z_hop_mm > 0.0 and math.hypot(first.position[0] - prev.position[0], first.position[1] - prev.position[1]) > 1.0e-6:
            hop_z = max(prev.position[2], first.position[2]) + z_hop_mm
            for pos in ((prev.position[0], prev.position[1], hop_z), (first.position[0], first.position[1], hop_z)):
                out_pts.append(replace(first, point_id=f"point-{len(out_pts) + 1:07d}", position=pos, point_type="travel", extrusion_role="none", material_volume_mm3=0.0))
    offset = len(out_pts)
    local_map: dict[int, int] = {}
    for local_i, (orig_seq, pt) in enumerate(chunk_pts):
        new_seq = offset + local_i + 1
        local_map[orig_seq] = new_seq
        out_pts.append(replace(pt, point_id=f"point-{new_seq:07d}"))
    for ev in chunk_evs:
        ctx = dict(ev.context)
        old_seq = int(ctx.get("sequence_index", 0))
        ctx["sequence_index"] = local_map.get(old_seq, offset)
        out_evs.append(replace(ev, event_id=f"event-{len(out_evs) + 1:07d}", context=ctx))


def interleave_support_and_part_toolpaths(
    support_toolpath: GeneratedToolpath,
    part_toolpath: GeneratedToolpath,
    *,
    retract_length_mm: float = 1.0,
    z_hop_mm: float = 0.4,
) -> GeneratedToolpath:
    """Interleave support and part toolpaths per Z layer (support k -> part k)."""
    if not support_toolpath.points:
        return part_toolpath
    if not part_toolpath.points:
        return support_toolpath
    sup_groups = _group_points_by_z(support_toolpath)
    part_groups = _group_points_by_z(part_toolpath)
    out_pts: list[ToolpathPoint] = []
    out_evs: list[ToolpathEvent] = []
    for z_key in sorted(set(sup_groups) | set(part_groups)):
        for tp_groups in (sup_groups, part_groups):
            if z_key not in tp_groups:
                continue
            pts, evs = tp_groups[z_key]
            _append_chunk(
                out_pts, out_evs, pts, evs,
                retract_length_mm=retract_length_mm, z_hop_mm=z_hop_mm,
            )
    return GeneratedToolpath(
        f"{part_toolpath.toolpath_id}-interleaved",
        part_toolpath.operation_id,
        points=tuple(out_pts),
        events=tuple(out_evs),
    )


def resolve_process_gcode_settings(parameters: Any) -> ProcessGCodeSettings | None:
    """Construct ``ProcessGCodeSettings`` from ``PlanarProcessParameters.process_gcode``."""
    raw = getattr(parameters, "process_gcode", None)
    if not isinstance(raw, Mapping):
        return None
    allowed = {name for name in ProcessGCodeSettings.__dataclass_fields__ if name != "grafting_interface"}
    return ProcessGCodeSettings(**{k: v for k, v in raw.items() if k in allowed})


def apply_planar_process_toolpath(toolpath: GeneratedToolpath, parameters: Any) -> GeneratedToolpath:
    """Apply flow, first-layer, Q_max cap, and min-layer-time settings when configured."""
    settings = resolve_process_gcode_settings(parameters)
    return toolpath if settings is None else apply_process_settings(toolpath, settings)


def wrap_planar_process_gcode(gcode: str, toolpath: GeneratedToolpath, parameters: Any) -> str:
    """Inject thermal/fan/template blocks when ``process_gcode`` is configured."""
    settings = resolve_process_gcode_settings(parameters)
    return gcode if settings is None else wrap_process_gcode(gcode, toolpath, settings)


def unwrap_planar_process_gcode(gcode: str, parameters: Any) -> str:
    """Unwrap injected process blocks prior to strict motion readback verification."""
    settings = resolve_process_gcode_settings(parameters)
    return gcode if settings is None else unwrap_checked_process_gcode(gcode)


def build_support_geometry_with_placement(
    operation: Any,
    layers: Any,
    *,
    cancelled: Any = None,
) -> tuple[Any, Any, Any]:
    """Run planar support geometry respecting ``parameters.support_placement``."""
    from ..algorithms.planar.region import PlanarSliceLayer
    from ..algorithms.planar.support import (
        SupportParameters,
        generate_support_plan,
        generate_support_toolpath,
    )
    from .planar_support_product import _raise_empty_plan, _require_buildplate_first_layer

    values = operation.parameters
    _require_buildplate_first_layer(values)
    placement = str(getattr(values, "support_placement", "buildplate_only"))
    params = SupportParameters(
        layer_height_mm=values.layer_height_mm,
        overhang_angle_rad=math.radians(values.support_overhang_angle_deg),
        xy_gap_mm=values.support_xy_gap_mm,
        z_gap_mm=values.support_z_gap_mm,
        interface_layers=values.support_interface_layers,
        line_spacing_mm=values.support_line_spacing_mm,
        interface_spacing_mm=values.support_interface_spacing_mm,
        bead_width_mm=values.bead_width_mm,
        pattern=values.support_pattern,
        placement=placement,
    )
    plan = generate_support_plan(layers, params, cancelled=cancelled)
    tp = generate_support_toolpath(
        operation.operation_id,
        plan,
        params,
        deposition_feedrate_mm_min=values.feedrate_mm_min,
        travel_feedrate_mm_min=values.travel_feedrate_mm_min,
        retract_length_mm=values.retract_length_mm,
        skip_micro_slivers=(placement == "everywhere"),
        cancelled=cancelled,
    )
    if not tp.points:
        _raise_empty_plan(plan)
    m_layers = tuple(
        PlanarSliceLayer(layer.layer_id, layer.z_mm, (*layer.body_regions, *layer.interface_regions))
        for layer in plan.layers
    )
    return tp, plan.diagnostics, m_layers


__all__ = [
    "ActiveInfillSettings",
    "active_substrate_fill_params",
    "apply_planar_process_toolpath",
    "build_support_geometry_with_placement",
    "get_active_infill_settings",
    "interleave_support_and_part_toolpaths",
    "radial_infill_kwargs",
    "resolve_process_gcode_settings",
    "set_active_infill_settings",
    "settings_from_planar_parameters",
    "try_build_planar_feature_toolpath",
    "unwrap_planar_process_gcode",
    "use_infill_settings",
    "wrap_planar_process_gcode",
]
