"""Shared page routing kept outside the legacy main-window monolith."""

from __future__ import annotations

from typing import Any, cast

from . import curve_shell, freeform_shell, planar_shell, rotary_shell
from .localization import tr
from .workbenches import WORKBENCHES

_SHELLS = {
    "planar": planar_shell,
    "curve": curve_shell,
    "freeform": freeform_shell,
    "rotary": rotary_shell,
}


def _page(host: Any, key: str) -> Any | None:
    return getattr(host, f"{key}_page", None)


def _sync_tube_port_preview(host: Any) -> None:
    picker = getattr(host.tube_page, "tube_picker", None)
    model = getattr(host.tube_page, "model", None)
    if picker is None or model is None:
        return
    if getattr(picker, "_model", None) is not model:
        picker.set_model(model, auto_populate=True)
    elif picker.latest_detection is None:
        picker.auto_detect_and_apply(highlight=True)
    else:
        from .ux.tube_port_preview import apply_tube_port_3d_preview

        apply_tube_port_3d_preview(host.tube_page.viewer, model, picker.latest_detection)


def _enter_tube_mode(tube_page: Any) -> str:
    tube_page.set_common_setup_mode(False)
    if hasattr(tube_page, "set_step4_slicing_mode"):
        tube_page.set_step4_slicing_mode(True)
    ops = tube_page.controller.operations
    return ops[0].operation_type if ops else "tube_setup"


def enter_workbench(host: Any, key: str) -> None:
    commit_editor = getattr(host, "_commit_local_setup_editor", None)
    if callable(commit_editor) and not commit_editor():
        return
    if key not in {workbench.key for workbench in WORKBENCHES}:
        raise RuntimeError(f"Unknown workbench: {key}")
    shell = _SHELLS.get(key)
    page = _page(host, key)
    if shell is not None and page is None:
        raise RuntimeError(f"Workbench page is unavailable: {key}")
    page = cast(Any, page)
    common_setup = host.tube_page.controller.setup
    if (
        shell is not None
        and page.controller.setup.setup_id == common_setup.setup_id
        and shell.sync_shared_setup(page.controller, common_setup)
    ):
        page.refresh(reload_controls=False)
    refresh_panels = getattr(host, "_refresh_setup_panels", None)
    if callable(refresh_panels):
        refresh_panels()
    host.current_workbench_key = key
    if key == "tube":
        host.current_operation = _enter_tube_mode(host.tube_page)
    elif shell is not None:
        host.current_operation = shell.current_operation(page.controller)
    else:
        host.current_operation = "imported_nc_review"
    host._update_operation_combo()
    host._show_session()
    if key == "tube":
        host.tube_page.activate_coordinate_entry()
        _sync_tube_port_preview(host)
    host._update_workbench_texts()
    host._update_checks()


def active_workbench_viewer(host: Any) -> Any:
    pages = {
        "tube": host.tube_page,
        "planar": host.planar_page,
        "curve": host.curve_page,
        "freeform": host.freeform_page,
        "rotary": host.rotary_page,
    }
    page = pages.get(host.current_workbench_key)
    return host.viewer if page is None else page.viewer


def refresh_active_workbench(host: Any) -> None:
    pages = {
        "tube": host.tube_page,
        "planar": host.planar_page,
        "curve": host.curve_page,
        "freeform": host.freeform_page,
        "rotary": host.rotary_page,
    }
    page = pages.get(host.current_workbench_key)
    if page is None:
        host.refresh_lists()
    else:
        page.refresh()


def show_session(host: Any) -> None:
    pages = {
        "tube": host.tube_page,
        "planar": host.planar_page,
        "curve": host.curve_page,
        "freeform": host.freeform_page,
        "rotary": host.rotary_page,
    }
    host.stack.setCurrentWidget(pages.get(host.current_workbench_key, host.session_page))


def show_home(host: Any) -> None:
    commit_editor = getattr(host, "_commit_local_setup_editor", None)
    if callable(commit_editor) and not commit_editor():
        return
    landing = getattr(host, "import_landing_page", None)
    host.stack.setCurrentWidget(landing if landing is not None else host.home_page)


def show_after_model_import(host: Any, started_from_home: bool) -> None:
    interactive = bool(getattr(host, "_interactive_import_pending", False))
    if interactive:
        host._interactive_import_pending = False
        from .ux.setup_initializer import auto_initialize_model_setup

        auto_initialize_model_setup(host, getattr(host, "model", None))
        sim_page = getattr(host, "step5_sim_page", None)
        if sim_page is not None:
            sim_page._handoff_sig = None
            sim_page.load_simulation_input(preview=None, model=getattr(host, "model", None))
        landing = getattr(host, "import_landing_page", None)
        if landing is not None:
            host.stack.setCurrentWidget(landing)
            return
    if started_from_home:
        landing = getattr(host, "import_landing_page", None)
        host.stack.setCurrentWidget(landing if landing is not None else host.session_page)
    else:
        show_session(host)


def open_gcode_from_shell(host: Any) -> None:
    sim_page = getattr(host, "step5_sim_page", None)
    if sim_page is not None and host.stack.currentWidget() is sim_page:
        sim_page.open_gcode_dialog()
    elif host.stack.currentWidget() is host.session_page:
        host.open_gcode_dialog()
    else:
        host.open_result_gcode_dialog()


def current_page_name(host: Any) -> str:
    if host.stack.currentWidget() is host.curve_page:
        return "curve"
    if host.stack.currentWidget() is host.freeform_page:
        return "freeform"
    if host.stack.currentWidget() is host.rotary_page:
        return "rotary"
    return planar_shell.page_name(host)


def populate_operation_combo(host: Any, combo: Any, language: str) -> None:
    key = host.current_workbench_key
    if key == "tube":
        operations = host.tube_page.controller.operations
        if operations:
            combo.addItem(operations[0].name, operations[0].operation_type)
        else:
            combo.addItem("Tube Setup", "tube_setup")
        return
    shell = _SHELLS.get(key)
    if shell is not None:
        page = _page(host, key)
        if page is None:
            raise RuntimeError(f"Workbench page is unavailable: {key}")
        shell.populate_operation_combo(combo, page.controller)
        return
    combo.addItem(tr(language, "operation_imported_nc"), "imported_nc_review")
    combo.addItem(tr(language, "operation_curve"), "curve_buildup")
    combo.addItem(tr(language, "operation_freeform"), "freeform_coating")


def operation_label(host: Any, language: str) -> str:
    key = host.current_workbench_key
    if key == "tube":
        operations = host.tube_page.controller.operations
        return operations[0].name if operations else "Tube Setup"
    shell = _SHELLS.get(key)
    if shell is not None:
        page = _page(host, key)
        if page is None:
            raise RuntimeError(f"Workbench page is unavailable: {key}")
        return shell.operation_label(page.controller)
    if host.current_operation == "imported_nc_review":
        return tr(language, "operation_imported_nc")
    return host.current_operation


def active_viewer(host: Any) -> Any:
    pages = (
        getattr(host, "step5_sim_page", None),
        host.result_page,
        host.tube_page,
        host.planar_page,
        host.curve_page,
        host.freeform_page,
        host.rotary_page,
    )
    current = host.stack.currentWidget()
    for page in pages:
        if page is not None and current is page:
            return page.viewer
    return host.viewer


def track_page_history(host: Any) -> None:
    """Record the caller page whenever the stacked widget switches pages.
    在主窗口页面切换时记录来源页面，确保“从哪里打开就退回哪里”。
    """
    host._nav_last_widget = host.stack.currentWidget()
    host._nav_return_map = {}

    def _on_changed(_index: int) -> None:
        current = host.stack.currentWidget()
        prev = getattr(host, "_nav_last_widget", None)
        if prev is not None and prev is not current:
            host._nav_return_map[current] = prev
        host._nav_last_widget = current

    host.stack.currentChanged.connect(_on_changed)


def return_to_previous_page(host: Any, *, fallback: Any = None) -> None:
    """Return to the exact page that opened the current page (or fallback to Home).
    退回打开当前页的来源页；若无记录则回退到 fallback 或首页。
    """
    commit_editor = getattr(host, "_commit_local_setup_editor", None)
    if callable(commit_editor) and not commit_editor():
        return
    current = host.stack.currentWidget()
    return_map = getattr(host, "_nav_return_map", {})
    target = return_map.pop(current, None)
    if target is None or target is current or host.stack.indexOf(target) < 0:
        target = host.home_page if fallback is None else fallback
    host.stack.setCurrentWidget(target)


def return_from_tube_page(host: Any) -> None:
    """Return to caller when leaving Common Setup mode; otherwise return to Home.
    从公共制造设置返回时退回来源工作台；从管状工作台返回时退回首页。
    """
    if getattr(host.tube_page, "_common_setup_mode", False):
        return_to_previous_page(host, fallback=host.home_page)
    else:
        show_home(host)


__all__ = [
    "active_viewer",
    "active_workbench_viewer",
    "current_page_name",
    "enter_workbench",
    "refresh_active_workbench",
    "open_gcode_from_shell",
    "operation_label",
    "populate_operation_combo",
    "return_from_tube_page",
    "return_to_previous_page",
    "show_home",
    "show_after_model_import",
    "show_session",
    "track_page_history",
]
