"""Automatic Step 4 -> Step 5 handoff so generated workbench toolpaths appear in Step 5."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QPushButton

from ..gcode_preview import GCodePreview, parse_gcode_lines
from ..gcode_source import GCodeSourceIndex, application_cache_dir
from ..i18n_catalog import is_zh_locale

_WORKBENCH_ORDER: tuple[str, ...] = ("freeform", "planar", "curve", "rotary", "tube")
_WORKBENCH_NAMES_ZH: dict[str, str] = {
    "planar": "平面工作台",
    "curve": "曲线工作台",
    "freeform": "自由曲面工作台",
    "rotary": "回转工作台",
    "tube": "管状工作台",
}
_WORKBENCH_NAMES_EN: dict[str, str] = {
    "planar": "Planar",
    "curve": "Curve",
    "freeform": "Freeform",
    "rotary": "Rotary",
    "tube": "Tube",
}


@dataclass(frozen=True, slots=True)
class _WorkbenchSlicePayload:
    workbench_key: str
    operation_id: str
    gcode_text: str
    preview: GCodePreview | None
    has_warnings: bool


def _candidate_op_ids(page: Any, controller: Any) -> list[str]:
    candidates: list[str] = []
    sel_fn = getattr(page, "_selected_operation", None)
    if callable(sel_fn):
        try:
            sel_op = sel_fn()
            if sel_op is not None and hasattr(sel_op, "operation_id"):
                candidates.append(str(sel_op.operation_id))
        except Exception:
            pass
    for op in getattr(controller, "operations", ()) or ():
        op_id = str(getattr(op, "operation_id", "") or "")
        if op_id and op_id not in candidates:
            candidates.append(op_id)
    return candidates


def _inspect_page_slice(page: Any, wb_key: str) -> _WorkbenchSlicePayload | None:
    controller = getattr(page, "controller", None)
    if controller is None or not hasattr(controller, "product_result"):
        return None
    viewer = getattr(page, "viewer", None)
    viewer_preview = getattr(viewer, "gcode_preview", None)
    for op_id in _candidate_op_ids(page, controller):
        try:
            result = controller.product_result(op_id)
        except Exception:
            continue
        if result is None:
            continue
        gcode_text = str(getattr(result, "gcode", "") or "")
        if not gcode_text.strip():
            continue
        preview = viewer_preview if isinstance(viewer_preview, GCodePreview) else None
        if preview is None:
            cand = getattr(result, "gcode_preview", None) or getattr(result, "preview", None)
            if isinstance(cand, GCodePreview):
                preview = cand
        traj = getattr(result, "trajectory", None)
        if preview is not None and traj is not None:
            from ..manufacturing.preview_multi_arch import apply_trajectory_rotary_to_preview

            apply_trajectory_rotary_to_preview(preview, traj)
        state = controller.product_state(op_id) if hasattr(controller, "product_state") else None
        has_warnings = str(getattr(state, "status", "")) == "warning"
        return _WorkbenchSlicePayload(wb_key, op_id, gcode_text, preview, has_warnings)
    return None


def _find_workbench_slice(window: Any) -> _WorkbenchSlicePayload | None:
    active_key = str(getattr(window, "current_workbench_key", "planar"))
    order = [active_key, *[k for k in _WORKBENCH_ORDER if k != active_key]]
    for key in order:
        page = getattr(window, f"{key}_page", None)
        if page is None:
            continue
        found = _inspect_page_slice(page, key)
        if found is not None:
            return found
    return None


def _write_session_gcode(model: Any, payload: _WorkbenchSlicePayload) -> Path:
    cache_dir = application_cache_dir("step5_preview")
    source_path = getattr(model, "source_path", None) if model is not None else None
    stem = Path(str(source_path)).stem if source_path else payload.operation_id
    safe_stem = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in stem).strip("_") or "slice"
    digest = hashlib.sha1(payload.gcode_text.encode("utf-8", errors="replace"), usedforsecurity=False).hexdigest()[:10]
    target = cache_dir / f"{safe_stem}_{payload.workbench_key}_{digest}.gcode"
    if not target.exists() or target.stat().st_size == 0:
        target.write_text(payload.gcode_text, encoding="utf-8")
    return target


def _payload_signature(model: Any, payload: _WorkbenchSlicePayload | None) -> tuple[Any, ...]:
    model_id = id(model) if model is not None else 0
    if payload is None:
        return (model_id, None)
    text = payload.gcode_text
    return (
        model_id,
        payload.workbench_key,
        payload.operation_id,
        id(payload.preview) if payload.preview is not None else 0,
        len(text),
        text[:64],
        text[-64:],
    )


def _ensure_step5_export_button(window: Any, result_page: Any, on_export: Any) -> None:
    btn = getattr(result_page, "_step5_export_btn", None)
    is_en = not is_zh_locale(getattr(window, "language", "en"))
    label = "↓ Export G-code..." if is_en else "↓ 导出 G-code..."
    if btn is not None:
        btn.setText(label)
        btn.setVisible(True)
        return
    back_btn = getattr(result_page, "back_button", None)
    parent = None if back_btn is None else back_btn.parentWidget()
    layout = None if parent is None else parent.layout()
    if layout is None:
        return
    btn = QPushButton(label, parent)
    btn.setObjectName("primaryButton")
    btn.setMinimumHeight(34)
    btn.clicked.connect(on_export)
    layout.addWidget(btn)
    result_page._step5_export_btn = btn


def _apply_model_to_result_page(result_page: Any, model: Any) -> None:
    if model is None:
        return
    src = getattr(model, "source_path", None)
    resolved = None if not src else Path(str(src)).expanduser().resolve()
    result_page.state.selected_model_path = resolved
    result_page.state.active_model_path = resolved
    if getattr(result_page, "_model", None) is not model:
        result_page.set_model(model)


def _apply_slice_to_result_page(
    window: Any,
    result_page: Any,
    model: Any,
    payload: _WorkbenchSlicePayload,
) -> None:
    is_en = not is_zh_locale(getattr(window, "language", "en"))
    gcode_path = _write_session_gcode(model, payload)
    preview = payload.preview
    if preview is None:
        preview = parse_gcode_lines(payload.gcode_text.splitlines(), source_path=gcode_path)
    source_index: GCodeSourceIndex | None = None
    try:
        source_index = GCodeSourceIndex(gcode_path)
    except Exception:
        source_index = None

    result_page.state.selected_gcode_path = gcode_path
    result_page.state.active_gcode_path = gcode_path
    if getattr(result_page, "_step5_handoff_sig", None) is None and hasattr(
        result_page, "set_quality_mode"
    ):
        result_page.set_quality_mode("interactive", emit_signal=False)
    elif hasattr(result_page.viewer, "set_quality_mode"):
        result_page.viewer.set_quality_mode(result_page.state.quality_mode)
    result_page.set_gcode(preview, source_index, owns_index=source_index is not None)

    wb_label = (
        _WORKBENCH_NAMES_EN.get(payload.workbench_key, payload.workbench_key)
        if is_en
        else _WORKBENCH_NAMES_ZH.get(payload.workbench_key, payload.workbench_key)
    )
    result_page.state.status = "warning" if (payload.has_warnings or model is None) else "ready"
    result_page.state.message = (
        f"Synced slice result from [{wb_label}]"
        if is_en
        else f"已同步【{wb_label}】当前切片结果"
    )


def sync_step5_from_workbench(window: Any, *, on_export: Any | None = None) -> bool:
    """Sync the active workbench's model and generated G-code preview into Step 5 ``result_page``.

    Returns ``True`` if a fresh handoff was applied, ``False`` if already up-to-date or unavailable.
    """
    result_page = getattr(window, "result_page", None)
    if result_page is None:
        return False
    if callable(on_export):
        _ensure_step5_export_button(window, result_page, on_export)
    hud = getattr(window, "slice_progress_hud", None)
    if hud is not None and hasattr(hud, "export_btn"):
        hud.export_btn.setVisible(False)

    model = getattr(window, "model", None)
    payload = _find_workbench_slice(window)
    if model is None and payload is None:
        return False

    sig = _payload_signature(model, payload)
    if getattr(result_page, "_step5_handoff_sig", None) == sig and (
        payload is None or getattr(result_page, "_preview", None) is not None
    ):
        return False

    _apply_model_to_result_page(result_page, model)
    if payload is not None:
        _apply_slice_to_result_page(window, result_page, model, payload)
    elif getattr(result_page, "_preview", None) is None:
        is_en = not is_zh_locale(getattr(window, "language", "en"))
        result_page.state.status = "warning"
        result_page.state.message = (
            "Generate a toolpath in Step 4 or open a G-code file."
            if is_en
            else "请先在【4. 切片与参数】生成刀路，或手动打开已有 G-code 文件。"
        )

    result_page._update_sources()
    result_page._update_status()
    result_page._update_statistics()
    result_page._apply_visibility()
    if hasattr(result_page.viewer, "set_standard_view"):
        result_page.viewer.set_standard_view("isometric")
    elif hasattr(result_page.viewer, "home_view"):
        result_page.viewer.home_view()
    result_page._step5_handoff_sig = sig
    return True


def _resolve_active_hardware(window: Any) -> tuple[Any | None, Any | None]:
    tube_page = getattr(window, "tube_page", None)
    ctrl = getattr(tube_page, "controller", None) if tube_page is not None else None
    setup = getattr(ctrl, "setup", None) if ctrl is not None else None
    machine_profile = None
    nozzle_profile = None
    if ctrl is not None and hasattr(ctrl, "machine_profile"):
        try:
            machine_profile = ctrl.machine_profile()
        except Exception:
            machine_profile = None
    nozzle_snap = getattr(setup, "nozzle", None) if setup is not None else None
    if nozzle_snap is not None and hasattr(nozzle_snap, "as_nozzle_profile"):
        try:
            nozzle_profile = nozzle_snap.as_nozzle_profile()
        except Exception:
            nozzle_profile = None
    return machine_profile, nozzle_profile


def sync_slice_hud_visibility(window: Any, active_key: str) -> None:
    """Confine Step 4's slice_progress_hud strictly to Step 4 ('slice')."""
    hud = getattr(window, "slice_progress_hud", None)
    if hud is None:
        return
    if active_key != "slice":
        hud.setVisible(False)
    elif getattr(hud, "_state", "idle") != "idle":
        hud.setVisible(True)


def preinstall_step5_page(window: Any, *, on_export: Any | None = None) -> Any:
    """Create and attach Step5SimulationPage before MainWindow.show() to avoid HWND resets."""
    page = getattr(window, "step5_sim_page", None)
    if page is not None:
        return page
    from .step5_simulation_page import Step5SimulationPage

    page = Step5SimulationPage(
        window,
        on_export_gcode=on_export,
        on_import_step=getattr(window, "open_model_dialog", None),
    )
    window.step5_sim_page = page
    if hasattr(window, "stack"):
        window.stack.addWidget(page)
    return page


def _shared_prusa_for_preview(window: Any, workbench_key: str, preview: GCodePreview | None) -> Any | None:
    if preview is None:
        return None
    src_page = getattr(window, f"{workbench_key}_page", None)
    src_viewer = getattr(src_page, "viewer", None) if src_page is not None else None
    if src_viewer is None or getattr(src_viewer, "gcode_preview", None) is not preview:
        return None
    prusa = getattr(src_viewer, "_prusa", None)
    return prusa if (prusa is not None and getattr(prusa, "has_data", False)) else None


def get_hardware_output_config(window: Any) -> Any:
    from .session_state import get_session_state

    state = get_session_state(window)
    existing = getattr(window, "hardware_output_config", None)
    if existing is not None and existing is not state.hardware_output_config:
        state.hardware_output_config = existing
    return state.hardware_output_config


def format_gcode_for_active_hardware(window: Any, raw_gcode: str) -> str:
    """Apply the active Machine Architecture + Firmware Dialect post-processor on export."""
    from ..postprocessing.firmware_post import transpile_gcode_for_hardware

    machine_profile, _nozzle = _resolve_active_hardware(window)
    cfg = get_hardware_output_config(window)
    return transpile_gcode_for_hardware(raw_gcode, machine_profile, cfg)


def _hardware_handoff_sig(
    machine_profile: Any | None,
    nozzle_profile: Any | None,
    hw_cfg: Any,
) -> tuple[Any, ...]:
    from ..manufacturing.preset_catalog import machine_c_limits_deg, machine_summary_tuple

    m_id = getattr(machine_profile, "profile_id", "") if machine_profile is not None else ""
    m_sum = machine_summary_tuple(machine_profile) if machine_profile is not None else ()
    m_c_lim = machine_c_limits_deg(machine_profile) if machine_profile is not None else ()
    n_sig = (
        (
            getattr(nozzle_profile, "resource_id", ""),
            getattr(nozzle_profile, "orifice_diameter_mm", None),
            getattr(nozzle_profile, "length_mm", None),
            getattr(nozzle_profile, "outer_profile_rz_mm", ()),
        )
        if nozzle_profile is not None
        else ()
    )
    return (
        m_id,
        m_sum,
        m_c_lim,
        n_sig,
        getattr(hw_cfg, "firmware_key", ""),
        getattr(hw_cfg, "architecture_override", "auto"),
        getattr(hw_cfg, "rotary_word_1", "A"),
        getattr(hw_cfg, "rotary_word_2", "C"),
        getattr(hw_cfg, "rotary_sign_1", 1.0),
        getattr(hw_cfg, "rotary_sign_2", 1.0),
        getattr(hw_cfg, "extrusion_mode", "relative"),
        getattr(hw_cfg, "pressure_advance", 0.0),
        getattr(hw_cfg, "head_pivot_arm_mm", 42.0),
        getattr(hw_cfg, "normalize_5axis_feedrate", True),
        getattr(hw_cfg, "custom_step_path", ""),
        getattr(hw_cfg, "custom_step_link_map", ()),
        getattr(hw_cfg, "custom_stl_links", ()),
    )


def _should_refresh_step5(
    page: Any,
    model: Any,
    payload: _WorkbenchSlicePayload | None,
    sig: tuple[Any, ...],
) -> tuple[bool, int, bool]:
    model_id = id(model) if model is not None else 0
    if page._handoff_sig == sig:
        return False, model_id, False
    prev_model_id = getattr(page, "_handoff_model_id", None)
    model_changed = prev_model_id is not None and prev_model_id != model_id
    is_manual_import = (
        isinstance(page._handoff_sig, tuple)
        and len(page._handoff_sig) > 0
        and page._handoff_sig[0] == "imported"
    )
    refresh = (
        payload is not None
        or page._preview is None
        or model_changed
        or (not is_manual_import and model is not None)
    )
    return refresh, model_id, model_changed


def _apply_step5_handoff(
    window: Any,
    page: Any,
    model: Any,
    payload: _WorkbenchSlicePayload | None,
    is_en: bool,
    machine_profile: Any | None,
    nozzle_profile: Any | None,
    hw_cfg: Any,
) -> None:
    preview = None
    gcode_path = None
    source_label = ""
    shared_prusa = None
    if payload is not None:
        if payload.preview is not None:
            preview = payload.preview
            shared_prusa = _shared_prusa_for_preview(window, payload.workbench_key, preview)
        else:
            gcode_path = _write_session_gcode(model, payload)
            preview = parse_gcode_lines(payload.gcode_text.splitlines(), source_path=gcode_path)
        wb_names = _WORKBENCH_NAMES_EN if is_en else _WORKBENCH_NAMES_ZH
        source_label = wb_names.get(payload.workbench_key, payload.workbench_key)
    page.load_simulation_input(
        preview=preview,
        model=model,
        source_label=source_label,
        gcode_path=gcode_path,
        machine_profile=machine_profile,
        nozzle_profile=nozzle_profile,
        auto_run=False,
        auto_play=True,
        shared_prusa=shared_prusa,
        hardware_config=hw_cfg,
        gcode_text=payload.gcode_text if payload is not None else None,
    )
    if preview is not None:
        QTimer.singleShot(50, page.start_simulation)


def open_step5_simulation_page(window: Any, *, on_export: Any | None = None) -> Any:
    """Open the clean Step 5 Simulation page and sync the active workbench's slice result."""
    from .viewport_ux_helpers import capture_camera_state, apply_camera_state

    prev_page = window.stack.currentWidget() if hasattr(window, "stack") else None
    prev_cam = capture_camera_state(getattr(prev_page, "viewer", None)) if prev_page is not None else None
    page = preinstall_step5_page(window, on_export=on_export)
    raw_lang = str(getattr(window, "language", "en"))
    is_en = not raw_lang.lower().startswith("zh") or raw_lang == "zh_TW"
    page.set_language(raw_lang)
    sync_slice_hud_visibility(window, "export")
    if hasattr(window, "stack"):
        window.stack.setCurrentWidget(page)

    try:
        model = getattr(window, "model", None)
        payload = _find_workbench_slice(window)
        machine_profile, nozzle_profile = _resolve_active_hardware(window)
        hw_cfg = get_hardware_output_config(window)
        sig = (
            *_payload_signature(model, payload),
            *_hardware_handoff_sig(machine_profile, nozzle_profile, hw_cfg),
        )
        refresh, model_id, model_changed = _should_refresh_step5(page, model, payload, sig)
        if refresh:
            if model_changed and payload is None:
                page._handoff_sig = None
            _apply_step5_handoff(
                window, page, model, payload, is_en, machine_profile, nozzle_profile, hw_cfg
            )
            page._handoff_sig = sig
            page._handoff_model_id = model_id
        if prev_cam is not None and getattr(page, "viewer", None) is not getattr(prev_page, "viewer", None):
            apply_camera_state(page.viewer, prev_cam)
    except Exception as exc:
        msg = f"Simulation handoff error: {type(exc).__name__}: {exc}"
        if hasattr(page, "sim_status_bar"):
            page.sim_status_bar.finish_error(msg)
        bar = getattr(window, "statusBar", None)
        if callable(bar):
            bar().showMessage(msg, 8000)
    return page


def retranslate_prusa_overlays(window: Any, language: str) -> None:
    """Keep PrusaSlicer viewport HUDs, Step 5 page, and export button synced with UI language."""
    from ..i18n_catalog import normalize_language_code, tr_text

    code = normalize_language_code(language)
    for attr in ("viewer",):
        hud = getattr(getattr(window, attr, None), "_slicing_hud", None)
        if hud is not None and hasattr(hud, "set_language"):
            hud.set_language(code)
    for page_attr in ("result_page", "planar_page", "curve_page", "freeform_page", "rotary_page", "tube_page"):
        page = getattr(window, page_attr, None)
        hud = getattr(getattr(page, "viewer", None), "_slicing_hud", None)
        if hud is not None and hasattr(hud, "set_language"):
            hud.set_language(code)
    sim_page = getattr(window, "step5_sim_page", None)
    if sim_page is not None and hasattr(sim_page, "set_language"):
        sim_page.set_language(code)
    rp = getattr(window, "result_page", None)
    btn = getattr(rp, "_step5_export_btn", None) if rp is not None else None
    if btn is not None:
        btn.setText(tr_text("↓ Export G-code...", code, "↓ 导出 G-code..."))


__all__ = [
    "format_gcode_for_active_hardware",
    "get_hardware_output_config",
    "open_step5_simulation_page",
    "preinstall_step5_page",
    "retranslate_prusa_overlays",
    "sync_slice_hud_visibility",
    "sync_step5_from_workbench",
]
