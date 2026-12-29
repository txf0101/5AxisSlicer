"""Shared viewport, picking, camera-continuity, ghost-CAD, and craft-routing helpers.

Keeps legacy UI/viewer modules within strict context-budget ceilings while adding:
- Strategy-aware PrintCraftPanel applicability (disable/tooltip inapplicable fields)
- Unified transpiled G-code export routing & guided-mode duplicate button gating
- Camera continuity across Step 1-3 <-> Step 4 <-> Step 5 viewer switches
- Ghost Reference CAD overlay toggle API
- Throttled (~30 Hz) hover pre-highlight summary without mutating selection
- Multi-edge empty-click stability
- Tube port face <-> boundary-edge bidirectional pick resolution
- Workbench cancel-button discovery (including Tube's operation_cancel_button)
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import numpy as np
from PyQt5.QtCore import QPoint
from PyQt5.QtWidgets import QPushButton, QWidget

from ..models import CadModel, PickHit, PickRequest

# ---------------------------------------------------------------------------
# 1. Unified Craft Panel Applicability & Transpiled Export Routing
# ---------------------------------------------------------------------------

_INFILL_WIDGETS: tuple[str, ...] = (
    "density_spin",
    "infill_pattern_combo",
    "infill_angle_spin",
    "infill_overlap_spin",
    "link_zigzag_chk",
)
_SHELL_WIDGETS: tuple[str, ...] = ("top_shells_spin", "bottom_shells_spin")
_ADHESION_WIDGETS: tuple[str, ...] = ("adhesion_combo", "adhesion_lines_spin", "skirt_dist_spin")

_ALL_CRAFT_KEYS: tuple[str, ...] = (
    "layer_height_mm",
    "first_layer_height_mm",
    "bead_width_mm",
    "seam_position",
    "wipe_distance_mm",
    "wall_loops",
    "top_shell_layers",
    "bottom_shell_layers",
    "infill_density_percent",
    "infill_pattern",
    "infill_angle_deg",
    "infill_wall_overlap_percent",
    "link_zigzag",
    "print_speed_mm_s",
    "travel_speed_mm_s",
    "first_layer_speed_factor",
    "z_hop_mm",
    "adhesion_type",
    "adhesion_lines",
    "skirt_distance_mm",
    "fan_speed_percent",
    "first_layer_fan_off",
    "min_layer_time_s",
    "flow_ratio",
    "max_volumetric_flow_mm3_s",
)


_INAPPLICABLE_RULES: dict[tuple[str, str], tuple[tuple[str, ...], tuple[str, str]]] = {
    ("tube", "tube_continuous"): (
        (*_INFILL_WIDGETS, *_SHELL_WIDGETS),
        (
            "连续螺旋弯管不生成稀疏填充与顶底封口壳体。",
            "Continuous helical tube does not use sparse infill or top/bottom shells.",
        ),
    ),
    ("tube", "tube_thin_wall_indexed"): (
        _INFILL_WIDGETS,
        (
            "分度薄壁弯管仅打印壁环，不适用稀疏填充参数。",
            "Indexed thin-wall tube prints wall rings only; sparse infill is unused.",
        ),
    ),
    ("tube", "tube_buildup"): (
        _INFILL_WIDGETS,
        (
            "弯管加厚实体按径向多道填充，不使用稀疏填充图案。",
            "Tube buildup uses radial wall passes rather than sparse infill patterns.",
        ),
    ),
    ("curve", "*"): (
        (*_INFILL_WIDGETS, *_SHELL_WIDGETS, *_ADHESION_WIDGETS),
        (
            "曲线沉积沿导引边叠加，不使用稀疏填充与顶底壳层。",
            "Curve deposition follows guide edges without sparse infill or top/bottom shells.",
        ),
    ),
    ("rotary", "rotary_spiral"): (
        (*_INFILL_WIDGETS, *_SHELL_WIDGETS),
        (
            "回转螺旋/薄壁策略沿回转面扫掠，不适用稀疏填充。",
            "Rotary spiral/thin-wall sweeps along the surface without sparse infill.",
        ),
    ),
    ("rotary", "rotary_thin_wall"): (
        (*_INFILL_WIDGETS, *_SHELL_WIDGETS),
        (
            "回转螺旋/薄壁策略沿回转面扫掠，不适用稀疏填充。",
            "Rotary spiral/thin-wall sweeps along the surface without sparse infill.",
        ),
    ),
    ("planar", "planar_thin_wall"): (
        _INFILL_WIDGETS,
        (
            "当前平面薄壁/螺旋/支撑策略不使用稀疏填充图案。",
            "Sparse infill settings do not apply to thin-wall, spiral, or support modes.",
        ),
    ),
    ("planar", "planar_spiral"): (
        _INFILL_WIDGETS,
        (
            "当前平面薄壁/螺旋/支撑策略不使用稀疏填充图案。",
            "Sparse infill settings do not apply to thin-wall, spiral, or support modes.",
        ),
    ),
    ("planar", "planar_support"): (
        _INFILL_WIDGETS,
        (
            "当前平面薄壁/螺旋/支撑策略不使用稀疏填充图案。",
            "Sparse infill settings do not apply to thin-wall, spiral, or support modes.",
        ),
    ),
    ("freeform", "freeform_thin_wall"): (
        (*_INFILL_WIDGETS, *_SHELL_WIDGETS),
        (
            "曲面贴合/薄壁模式不适用内部稀疏填充。",
            "Surface/thin-wall freeform modes do not use internal sparse infill.",
        ),
    ),
    ("freeform", "freeform_surface"): (
        (*_INFILL_WIDGETS, *_SHELL_WIDGETS),
        (
            "曲面贴合/薄壁模式不适用内部稀疏填充。",
            "Surface/thin-wall freeform modes do not use internal sparse infill.",
        ),
    ),
}


def strategy_inapplicable_fields(
    workbench_key: str,
    strategy_key: str | None = None,
) -> dict[str, tuple[str, str]]:
    """Return ``{panel_widget_attr: (reason_zh, reason_en)}`` inapplicable to the strategy."""
    wb = str(workbench_key or "").lower()
    st = str(strategy_key or "").lower()
    rule = _INAPPLICABLE_RULES.get((wb, st)) or _INAPPLICABLE_RULES.get((wb, "*"))
    if rule is None:
        return {}
    attrs, msg = rule
    return {attr: msg for attr in attrs}


def apply_craft_field_applicability(
    panel: Any,
    workbench_key: str,
    strategy_key: str | None = None,
    *,
    language: str = "zh",
) -> dict[str, tuple[str, str]]:
    """Enable/disable PrintCraftPanel widgets based on the active workbench strategy."""
    if panel is None:
        return {}
    is_en = str(language).lower().startswith("en")
    disabled_map = strategy_inapplicable_fields(workbench_key, strategy_key)
    all_controlled = (*_INFILL_WIDGETS, *_SHELL_WIDGETS, *_ADHESION_WIDGETS)
    for attr in all_controlled:
        widget = getattr(panel, attr, None)
        if widget is None or not hasattr(widget, "setEnabled"):
            continue
        reason = disabled_map.get(attr)
        if reason is not None:
            widget.setEnabled(False)
            widget.setToolTip(reason[1] if is_en else reason[0])
        else:
            widget.setEnabled(True)
            widget.setToolTip("")
    return disabled_map


def extract_applicable_craft_payload(
    panel_or_params: Any,
    workbench_key: str,
    strategy_key: str | None = None,
) -> dict[str, Any]:
    """Extract all applicable craft fields from a PrintCraftPanel or parameter dict."""
    if isinstance(panel_or_params, Mapping):
        raw = dict(panel_or_params)
    elif hasattr(panel_or_params, "current_params_dict"):
        raw = dict(panel_or_params.current_params_dict())
    else:
        raw = {}
    disabled = strategy_inapplicable_fields(workbench_key, strategy_key)
    skip_keys: set[str] = set()
    if "infill_pattern_combo" in disabled:
        skip_keys.update(
            {
                "infill_density_percent",
                "infill_pattern",
                "infill_angle_deg",
                "infill_wall_overlap_percent",
                "link_zigzag",
            }
        )
    if "top_shells_spin" in disabled:
        skip_keys.update({"top_shell_layers", "bottom_shell_layers"})
    if "adhesion_combo" in disabled:
        skip_keys.update({"adhesion_type", "adhesion_lines", "skirt_distance_mm"})
    return {k: raw[k] for k in _ALL_CRAFT_KEYS if k in raw and k not in skip_keys}


def active_strategy_for_page(page: Any, wb_key: str) -> str:
    """Resolve the currently selected strategy key on a workbench page."""
    if wb_key == "tube":
        picker = getattr(page, "tube_picker", None)
        if picker is not None and hasattr(picker, "selected_strategy"):
            return str(picker.selected_strategy() or "")
        return str(getattr(page, "_selected_operation_type", "") or "")
    combo = getattr(page, "operation_type_combo", None)
    if combo is not None and hasattr(combo, "currentData"):
        return str(combo.currentData() or "")
    return ""


def bind_craft_panel_strategy_sync(page: Any, wb_key: str) -> None:
    """Keep a workbench's docked PrintCraftPanel field states synced with strategy changes."""
    panel = getattr(page, "craft_panel", None)
    if panel is None:
        return

    def _sync() -> None:
        lang = str(getattr(page, "language", "zh"))
        apply_craft_field_applicability(
            panel, wb_key, active_strategy_for_page(page, wb_key), language=lang
        )

    _sync()
    combo = getattr(page, "operation_type_combo", None)
    if combo is not None and hasattr(combo, "currentIndexChanged"):
        combo.currentIndexChanged.connect(lambda _idx=0: _sync())
    picker = getattr(page, "tube_picker", None)
    strat_combo = getattr(picker, "strategy_combo", None) if picker is not None else None
    if strat_combo is not None and hasattr(strat_combo, "currentIndexChanged"):
        strat_combo.currentIndexChanged.connect(lambda _idx=0: _sync())


def export_transpiled_gcode_for_window(
    window: Any,
    target_path: str | Path,
    raw_gcode: str,
) -> Path:
    """Write *raw_gcode* through ``transpile_gcode_for_hardware`` using active hardware config."""
    from ..postprocessing.firmware_post import write_transpiled_gcode_streaming
    from .step5_handoff import _resolve_active_hardware, get_hardware_output_config

    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    mach, _nozzle = _resolve_active_hardware(window)
    cfg = get_hardware_output_config(window)
    write_transpiled_gcode_streaming(dest, raw_gcode, mach, cfg)
    return dest


def sync_legacy_export_buttons_for_guided_mode(window: Any, *, guided: bool = True) -> None:
    """Hide duplicate raw untranspiled workbench export buttons inside guided workflow mode."""
    for wb_key in ("planar", "curve", "freeform", "rotary", "tube"):
        page = getattr(window, f"{wb_key}_page", None)
        if page is None:
            continue
        for attr in ("export_button", "operation_export_button", "step4_export_button"):
            btn = getattr(page, attr, None)
            if btn is not None and hasattr(btn, "setVisible"):
                btn.setVisible(not guided)


# ---------------------------------------------------------------------------
# 2. Camera Continuity Across Step 1-3 <-> Step 4 <-> Step 5
# ---------------------------------------------------------------------------


def capture_camera_state(viewer: Any) -> dict[str, Any] | None:
    """Capture ``(azimuth, elevation, distance, target, view_up)`` from an OpenGL viewer."""
    if viewer is None or not all(
        hasattr(viewer, attr) for attr in ("_yaw", "_pitch", "_distance", "_center", "_pan")
    ):
        return None
    center = np.asarray(viewer._center, dtype=np.float32)
    pan = np.asarray(viewer._pan, dtype=np.float32)
    target = center + pan
    up = np.asarray(getattr(viewer, "_view_up", (0.0, 0.0, 1.0)), dtype=np.float32)
    return {
        "azimuth": float(viewer._yaw),
        "elevation": float(viewer._pitch),
        "distance": float(viewer._distance),
        "target": tuple(float(v) for v in target),
        "view_up": tuple(float(v) for v in up),
    }


def apply_camera_state(viewer: Any, state: Mapping[str, Any] | None) -> bool:
    """Apply captured camera parameters without snapping to a default preset view."""
    if viewer is None or not state:
        return False
    if not all(
        hasattr(viewer, attr) for attr in ("_yaw", "_pitch", "_distance", "_center", "_pan")
    ):
        return False
    viewer._yaw = float(state["azimuth"])
    viewer._pitch = max(math.radians(1.0), min(math.radians(179.0), float(state["elevation"])))
    viewer._distance = max(1.0, float(state["distance"]))
    target = np.asarray(state["target"], dtype=np.float32)
    viewer._center = target.copy()
    viewer._pan = np.zeros(3, dtype=np.float32)
    if "view_up" in state:
        viewer._view_up = np.asarray(state["view_up"], dtype=np.float32)
    if hasattr(viewer, "update"):
        viewer.update()
    return True


def sync_camera_across_viewers(source_viewer: Any, target_viewer: Any) -> bool:
    """Copy camera orientation, distance, and target from *source_viewer* to *target_viewer*."""
    if source_viewer is None or target_viewer is None or source_viewer is target_viewer:
        return False
    state = capture_camera_state(source_viewer)
    return apply_camera_state(target_viewer, state)


# ---------------------------------------------------------------------------
# 3. Ghost Reference CAD Overlay
# ---------------------------------------------------------------------------


def set_ghost_reference_visible(viewer: Any, enabled: bool, alpha: float = 0.22) -> None:
    """Toggle translucent ghost reference CAD rendering over toolpaths."""
    clamped = max(0.05, min(0.85, float(alpha)))
    viewer._ghost_reference_enabled = bool(enabled)
    viewer._ghost_reference_alpha = clamped
    if enabled:
        viewer._model_visible = True
    if hasattr(viewer, "_refresh_body_buffer"):
        viewer._refresh_body_buffer()
    if hasattr(viewer, "update"):
        viewer.update()


def ghost_body_color(
    viewer: Any, base_rgb: tuple[float, float, float]
) -> tuple[float, float, float, float]:
    """Return RGBA color for an unselected CAD body honoring ghost overlay state."""
    if getattr(viewer, "_ghost_reference_enabled", False):
        alpha = float(getattr(viewer, "_ghost_reference_alpha", 0.22))
        return (0.62, 0.68, 0.76, max(0.05, min(0.85, alpha)))
    return (*base_rgb, 0.92)


def create_ghost_cad_toggle_button(
    viewer: Any,
    parent: QWidget | None = None,
    *,
    language: str = "zh",
) -> QPushButton:
    """Create a checkable ``[显示参考模型叠对 / Ghost CAD]`` button wired to *viewer*."""
    is_en = str(language).lower().startswith("en")
    btn = QPushButton("Ghost CAD" if is_en else "显示参考模型叠对", parent)
    btn.setObjectName("ghostCadToggleButton")
    btn.setCheckable(True)
    btn.setChecked(bool(getattr(viewer, "_ghost_reference_enabled", False)))
    btn.toggled.connect(lambda checked: set_ghost_reference_visible(viewer, checked, alpha=0.22))
    return btn


# ---------------------------------------------------------------------------
# 4. Hover Pre-Highlight (Throttled ~30 Hz) & Multi-Edge Empty Click Stability
# ---------------------------------------------------------------------------


def _format_entity_detail(entity: Any, type_attr: str, fallback: str) -> str:
    kind_name = str(getattr(entity, type_attr, fallback) or fallback)
    radius = getattr(entity, "radius", None)
    return f"{kind_name} R={float(radius):.1f}mm" if radius is not None else kind_name


def format_entity_hover_summary(
    model: CadModel | None,
    kind: str,
    entity_id: str,
    *,
    language: str = "zh",
) -> str:
    """Format a concise geometric hover label (e.g. ``Face #3 (cylinder R=12.0mm)``)."""
    is_en = str(language).lower().startswith("en")
    short_id = entity_id.split("_")[-1].lstrip("0") or entity_id
    if kind == "face":
        face = None if model is None else model.face_map.get(entity_id)
        label = "Face" if is_en else "面"
        return f"{label} #{short_id}" if face is None else f"{label} #{short_id} ({_format_entity_detail(face, 'surface_type', 'face')})"
    if kind == "edge":
        edge = None if model is None else model.edge_map.get(entity_id)
        label = "Edge" if is_en else "边"
        return f"{label} #{short_id}" if edge is None else f"{label} #{short_id} ({_format_entity_detail(edge, 'curve_type', 'edge')})"
    if kind == "body":
        body = None if model is None else model.body_map.get(entity_id)
        nf = len(body.face_ids) if body is not None else 0
        return f"Body #{short_id} ({nf} faces)" if is_en else f"实体 #{short_id} ({nf} 个面)"
    return f"Vertex #{short_id}" if is_en else f"顶点 #{short_id}"


class HoverPickController:
    """Throttled (~30 Hz) hover pre-highlight state holder attached to a viewer."""

    def __init__(
        self,
        viewer: Any,
        *,
        min_interval_s: float = 1.0 / 30.0,
        on_hover: Callable[[str | None, str | None, str], None] | None = None,
    ) -> None:
        self._viewer = viewer
        self._min_interval_s = max(0.01, float(min_interval_s))
        self._last_time = 0.0
        self._on_hover = on_hover
        self.hovered_entity: tuple[str, str] | None = None
        self.hovered_summary = ""

    def handle_move(self, pos: QPoint) -> str | None:
        """Perform throttled hover pick when not dragging/orbiting; never alters selection."""
        viewer = self._viewer
        gesture = getattr(viewer, "_view_gesture", None)
        if gesture is not None and getattr(gesture, "button", None) is not None:
            return None
        now = time.monotonic()
        if now - self._last_time < self._min_interval_s:
            return self.hovered_summary or None
        self._last_time = now
        if getattr(viewer, "model", None) is None or not getattr(viewer, "_model_visible", False):
            self._publish(None, None, "")
            return None
        hit = viewer._pick(pos) if hasattr(viewer, "_pick") else None
        if hit is None:
            self._publish(None, None, "")
            return None
        win = viewer.window() if hasattr(viewer, "window") else None
        lang = str(getattr(win, "language", "en")) if win is not None else "en"
        summary = format_entity_hover_summary(viewer.model, hit.kind, hit.entity_id, language=lang)
        self._publish(hit.kind, hit.entity_id, summary)
        return summary

    def clear(self) -> None:
        self._publish(None, None, "")

    def _publish(self, kind: str | None, entity_id: str | None, summary: str) -> None:
        prev = self.hovered_entity
        self.hovered_entity = None if (kind is None or entity_id is None) else (kind, entity_id)
        self.hovered_summary = summary
        if self._on_hover is not None and prev != self.hovered_entity:
            self._on_hover(kind, entity_id, summary)
        viewer = self._viewer
        win = viewer.window() if hasattr(viewer, "window") else None
        bar = getattr(win, "statusBar", None) if win is not None else None
        if summary and callable(bar):
            bar().showMessage(summary, 1500)


def should_clear_on_empty_click(request: PickRequest | None) -> bool:
    """Keep accumulated edges intact when clicking background in multi-edge pick mode."""
    if request is None:
        return True
    return not (request.kind == "edge" and bool(request.multiple))


def handle_empty_viewer_click(viewer: Any) -> bool:
    """Return True if selection was cleared, False if preserved (multi-edge mode)."""
    req = getattr(viewer, "pick_request", None)
    sel = getattr(viewer, "selection", None)
    if not should_clear_on_empty_click(req) and sel is not None and sel.edge_ids:
        return False
    viewer.clear_selection()
    cb = getattr(viewer, "selection_callback", None)
    if cb is not None:
        cb(None, None)
    return True


# ---------------------------------------------------------------------------
# 5. Tube Port Face/Edge Bidirectional Picking
# ---------------------------------------------------------------------------


def resolve_tube_port_pick(
    model: CadModel | None,
    hit: PickHit,
    allowed_ids: set[str] | frozenset[str],
) -> str | None:
    """Resolve either a port boundary edge OR its planar/annular port face to an allowed ID."""
    if hit.entity_id in allowed_ids:
        return hit.entity_id
    if model is None:
        return None
    if hit.kind == "face":
        face = model.face_map.get(hit.entity_id)
        if face is None:
            return None
        matches = [eid for eid in getattr(face, "edge_ids", ()) if eid in allowed_ids]
        if not matches:
            return None
        # Prefer the largest-radius circular edge (outer port boundary) when multiple match.
        def _edge_radius(eid: str) -> float:
            edge = model.edge_map.get(eid)
            return float(getattr(edge, "radius", None) or 0.0) if edge is not None else 0.0

        matches.sort(key=_edge_radius, reverse=True)
        return matches[0]
    if hit.kind == "edge":
        edge = model.edge_map.get(hit.entity_id)
        if edge is None:
            return None
        for fid in getattr(edge, "face_ids", ()):
            if fid in allowed_ids:
                return fid
            face = model.face_map.get(fid)
            if face is None:
                continue
            for sibling in getattr(face, "edge_ids", ()):
                if sibling in allowed_ids:
                    return sibling
    return None


def tube_port_allowed_entities(
    model: CadModel | None,
    allowed_edge_ids: set[str] | frozenset[str],
) -> tuple[frozenset[str], frozenset[str]]:
    """Return ``(allowed_edges, adjacent_port_faces)`` for bidirectional tube port picking."""
    edges = frozenset(allowed_edge_ids)
    if model is None:
        return edges, frozenset()
    faces: set[str] = set()
    for eid in edges:
        edge = model.edge_map.get(eid)
        if edge is None:
            continue
        for fid in getattr(edge, "face_ids", ()):
            face = model.face_map.get(fid)
            if face is not None and str(getattr(face, "surface_type", "")).lower() == "plane":
                faces.add(fid)
    return edges, frozenset(faces)


# ---------------------------------------------------------------------------
# 6. Workbench Cancel Button Lookup
# ---------------------------------------------------------------------------

_CANCEL_ATTRS: tuple[str, ...] = (
    "cancel_button",
    "operation_cancel_button",
    "step4_cancel_button",
    "cancel_generation_button",
)


def init_viewer_ux_state(viewer: Any) -> None:
    """Initialize persistent picking FBO, ghost CAD overlay, and hover controller."""
    from .. import opengl_picking as _picking

    viewer._picking_fbo = _picking.PersistentPickingFBO()
    viewer._ghost_reference_enabled = False
    viewer._ghost_reference_alpha = 0.22
    viewer._dual_pick_alt_face_ids = None
    viewer._hover_controller = HoverPickController(viewer)


def enable_tube_port_dual_pick(
    viewer: Any,
    model: CadModel | None,
    allowed_edge_ids: set[str] | frozenset[str],
) -> tuple[frozenset[str], frozenset[str]]:
    """Allow picking either circular port edges OR adjacent planar/annular port faces."""
    edges, faces = tube_port_allowed_entities(model, allowed_edge_ids)
    viewer._dual_pick_alt_face_ids = faces if faces else None
    if hasattr(viewer, "set_pick_request"):
        viewer.set_pick_request(PickRequest("edge", allowed_ids=edges, multiple=False))
    return edges, faces


def clear_tube_port_dual_pick(viewer: Any) -> None:
    if hasattr(viewer, "_dual_pick_alt_face_ids"):
        viewer._dual_pick_alt_face_ids = None


def handle_tube_page_port_pick(
    page: Any,
    hit: PickHit,
    accept_fn: Callable[[Any, PickHit], bool],
) -> bool:
    """Resolve Tube port face/edge picks bidirectionally before calling accept_pick."""
    field = getattr(page, "_operation_pick_field", None)
    if field is None or not str(field).endswith("port_id"):
        return accept_fn(page, hit)
    combo = page._operation_geometry_combos.get(field)
    if combo is None:
        return accept_fn(page, hit)
    allowed = frozenset(str(combo.itemData(i)) for i in range(1, combo.count()))
    resolved_id = resolve_tube_port_pick(getattr(page, "model", None), hit, allowed)
    if resolved_id is not None and resolved_id != hit.entity_id:
        hit = PickHit("edge", resolved_id, hit.position_source)
    accepted = accept_fn(page, hit)
    if accepted and getattr(page, "_operation_pick_field", None) is None:
        clear_tube_port_dual_pick(getattr(page, "viewer", None))
    return accepted


def navigate_with_camera_continuity(window: Any, target_widget: QWidget) -> None:
    """Switch ``window.stack`` to *target_widget* while preserving active viewer camera pose."""
    stack = getattr(window, "stack", None)
    if stack is None or target_widget is None:
        return
    prev_page = stack.currentWidget()
    prev_viewer = getattr(prev_page, "viewer", None) if prev_page is not None else None
    next_viewer = getattr(target_widget, "viewer", None)
    cam_state = capture_camera_state(prev_viewer)
    stack.setCurrentWidget(target_widget)
    if cam_state is not None and next_viewer is not None and next_viewer is not prev_viewer:
        apply_camera_state(next_viewer, cam_state)


def passive_view_coordinate_node(page: Any, node: str) -> None:
    """Display coordinate node values WITHOUT calling ``begin_coordinate_draft`` passively."""
    page._coordinate_node = node
    try:
        draft = page.controller.coordinate_draft(node)
    except Exception:
        draft = None
    has_draft = draft is not None
    page.coordinate_help.setText(
        page._t("coordinate_help_model" if node == "model_cs" else "coordinate_help_build")
    )
    frame = (
        page.controller.setup.model_coordinate_system
        if node == "model_cs"
        else page.controller.setup.build_coordinate_system
    )
    if has_draft:
        page.coordinate_feedback.setText(
            page._t("coordinate_confirmed").format(
                origin="✓" if draft.origin_reference else "—",
                z="✓" if draft.z_direction_reference else "—",
                x="✓" if draft.x_direction_reference else "—",
            )
        )
    else:
        ok = "✓" if (frame is not None and frame.is_valid) else "—"
        page.coordinate_feedback.setText(
            page._t("coordinate_confirmed").format(origin=ok, z=ok, x=ok)
        )
    page._coordinate_control_dirty.clear()
    page._populate_coordinate_candidates()
    if has_draft:
        page._sync_coordinate_controls_from_draft(draft)
    elif frame is not None:
        from types import SimpleNamespace

        pseudo = SimpleNamespace(
            node=node,
            origin_reference=frame.origin_reference,
            z_direction_reference=frame.z_direction_reference,
            x_direction_reference=frame.x_direction_reference,
        )
        page._sync_coordinate_controls_from_draft(pseudo)
    page.refresh()


def passive_view_placement_node(page: Any) -> None:
    """Display placement node values WITHOUT calling ``begin_placement_draft`` passively."""
    import math

    page._populate_mounts()
    try:
        draft = page.controller.placement_draft()
    except Exception:
        draft = None
    mount_id = (
        draft.mount_datum_id
        if draft is not None
        else getattr(page.controller.setup, "mount_datum_id", None)
    )
    if mount_id and page.mount_combo.findData(mount_id) >= 0:
        page.mount_combo.setCurrentIndex(page.mount_combo.findData(mount_id))
    adj = (
        draft.adjustment
        if draft is not None
        else getattr(page.controller.setup, "placement_adjustment", None)
    )
    if adj is not None:
        page._updating_placement_controls = True
        try:
            for key, value in zip(("dx", "dy", "dz"), adj.translation_mm, strict=False):
                page.placement_spins[key].setValue(value)
            for key, value in zip(("rx", "ry", "rz"), adj.euler_xyz_rad, strict=False):
                page.placement_spins[key].setValue(math.degrees(value))
        finally:
            page._updating_placement_controls = False
    page.refresh()


def export_workbench_dir_with_transpiled_gcode(
    page: Any,
    destination: str | Path,
    op_id: str,
) -> None:
    """Also emit hardware-transpiled G-code alongside workbench directory exports."""
    win = page.window() if hasattr(page, "window") else None
    ctrl = getattr(page, "controller", None)
    if win is None or ctrl is None or not hasattr(ctrl, "product_result"):
        return
    try:
        res = ctrl.product_result(op_id)
        raw = str(getattr(res, "gcode", "") or "")
        if raw.strip():
            out_file = Path(destination) / f"{op_id}_transpiled.gcode"
            export_transpiled_gcode_for_window(win, out_file, raw)
    except Exception:
        return


def format_repair_outcome_badge(outcome: Any, language: str = "zh") -> str:
    """Build an honest bilingual status badge summarizing rotary repair results."""
    if outcome is None:
        return ""
    is_en = str(language).lower().startswith("en")
    kind = str(getattr(outcome, "kind", ""))
    if kind == "c_unwind":
        tr_n = int(getattr(outcome, "travel_unwind_count", 0))
        md_n = int(getattr(outcome, "mid_extrude_unwind_count", 0))
        tot = int(getattr(outcome, "unwind_count", tr_n + md_n))
        return (
            f"C-unwind applied: {tot} total ({tr_n} travel, {md_n} mid-extrude)"
            if is_en
            else f"已执行 C 轴退绕：共 {tot} 次（空移 {tr_n} 次，挤出中 {md_n} 次）"
        )
    if kind == "c_shift":
        sh = float(getattr(outcome, "shift_deg", 0.0))
        return (
            f"C zero shifted seamlessly by {sh:+.1f}°"
            if is_en
            else f"已无缝平移初始 C 角 {sh:+.1f}°"
        )
    if kind == "tilt_clamp":
        cnt = int(getattr(outcome, "clamped_steps", 0))
        dm = float(getattr(outcome, "max_clamped_delta_deg", 0.0))
        return (
            f"Tilt clamped on {cnt:,} steps (max Δ{dm:.1f}°, TCP locked)"
            if is_en
            else f"已保 TCP 钳位 {cnt:,} 步倾角（最大调整 {dm:.1f}°）"
        )
    if kind == "subdivide_rotary":
        return (
            "Rotary jumps subdivided (≤10.0°/step)"
            if is_en
            else "已细分旋转大跳变（≤10.0°/步）"
        )
    return ""


def install_step5_legend_and_ghost(page: Any, left_lay: Any, bar_lay: Any) -> None:
    """Attach 5-mode preview color legend and Ghost CAD toggle onto Step5SimulationPage."""
    from .preview_color_legend import PreviewColorLegendWidget, apply_preview_color_scheme

    def _on_mode(mode: str) -> None:
        apply_preview_color_scheme(page.viewer, mode)
        page.color_legend.update_from_preview(page._preview)

    page.color_legend = PreviewColorLegendWidget(
        page, on_mode_changed=_on_mode, language=page._language
    )
    left_lay.addWidget(page.color_legend, 0)
    page.ghost_cad_btn = create_ghost_cad_toggle_button(
        page.viewer, page, language=page._language
    )
    bar_lay.addWidget(page.ghost_cad_btn)


def ensure_step5_ghost_model_loaded(page: Any, model: Any) -> None:
    """Load the reference CAD model softly so Ghost CAD toggle works after slicing."""
    if model is None:
        return
    prev = getattr(page, "_model", None)
    page._model = model
    if hasattr(page.viewer, "load_model") and getattr(page.viewer, "model", None) is not model:
        if prev is not model or getattr(page.viewer, "model", None) is None:
            page.viewer.load_model(model)
    page.viewer.set_model_visible(bool(getattr(page.viewer, "_ghost_reference_enabled", False)))


def retranslate_step5_legend_and_ghost(page: Any, is_en: bool) -> None:
    if hasattr(page, "color_legend"):
        page.color_legend.set_language("en" if is_en else "zh")
    if hasattr(page, "ghost_cad_btn"):
        page.ghost_cad_btn.setText("Ghost CAD" if is_en else "显示参考模型叠对")


def finalize_step_pages_ux(
    window: Any,
    workbench_keys: tuple[str, ...],
    dock_fn: Callable[..., None] | None = None,
) -> None:
    """Dock craft panels, wire strategy craft sync, guided export gating, and CAD reload watcher."""
    from .cad_reload_watcher import attach_cad_reload_watcher

    if dock_fn is not None:
        for wb_key in ("planar", "curve", "freeform", "rotary"):
            wb_page = getattr(window, f"{wb_key}_page", None)
            if wb_page is not None:
                dock_fn(wb_page, window, default_craft_tab=(wb_key == "planar"))
    for wb_key in workbench_keys:
        bind_craft_panel_strategy_sync(getattr(window, f"{wb_key}_page", None), wb_key)
    sync_legacy_export_buttons_for_guided_mode(window, guided=True)
    attach_cad_reload_watcher(window)


def find_active_cancel_button(page: Any) -> QWidget | None:
    """Locate the enabled cancel button across all 5 workbenches (incl. Tube)."""
    if page is None:
        return None
    fallback: QWidget | None = None
    for attr in _CANCEL_ATTRS:
        btn = getattr(page, attr, None)
        if btn is None:
            continue
        if fallback is None:
            fallback = btn
        if hasattr(btn, "isEnabled") and btn.isEnabled():
            return btn
    return fallback


__all__ = [
    "HoverPickController",
    "active_strategy_for_page",
    "apply_camera_state",
    "apply_craft_field_applicability",
    "bind_craft_panel_strategy_sync",
    "capture_camera_state",
    "create_ghost_cad_toggle_button",
    "export_transpiled_gcode_for_window",
    "extract_applicable_craft_payload",
    "find_active_cancel_button",
    "format_entity_hover_summary",
    "ghost_body_color",
    "handle_empty_viewer_click",
    "resolve_tube_port_pick",
    "set_ghost_reference_visible",
    "should_clear_on_empty_click",
    "strategy_inapplicable_fields",
    "sync_camera_across_viewers",
    "sync_legacy_export_buttons_for_guided_mode",
    "tube_port_allowed_entities",
]
