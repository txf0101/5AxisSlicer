"""Tests for human-friendly UX recommender, error translator, and MainWindow 6-step stepper.
人性化工作台推荐、错误人话翻译与主窗口 6 步向导条及防选错一键切换测试。
"""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication, QMainWindow, QStackedWidget, QWidget
import pytest

from five_axis_slicer.mesh_loader import TriangleMesh
from five_axis_slicer.step_loader import load_step
from five_axis_slicer.ux import (
    attach_workflow_stepper,
    check_workbench_mismatch,
    recommend_workbench_for_mesh,
    recommend_workbench_for_step,
    translate_issue_to_guidance,
)


class _DummyHostWindow(QMainWindow):
    """Minimal MainWindow-compatible host for deterministic offscreen stepper testing."""

    def __init__(self) -> None:
        super().__init__()
        self.language = "zh"
        self.model = None
        self.current_workbench_key = "planar"
        self.stack = QStackedWidget(self)
        self.home_page = QWidget(self)
        self.session_page = QWidget(self)
        self.stack.addWidget(self.home_page)
        self.stack.addWidget(self.session_page)
        self.open_model_calls = 0
        self.workflow_stepper = attach_workflow_stepper(self)

    def open_model_dialog(self) -> None:
        self.open_model_calls += 1

    def enter_workbench(self, key: str) -> None:
        self.current_workbench_key = key
        self.stack.setCurrentWidget(self.session_page)
        self.workflow_stepper.sync_from_window(self)

    def _show_session(self) -> None:
        self.stack.setCurrentWidget(self.session_page)


_APP: QApplication | None = None


def _qapp() -> QApplication:
    global _APP
    app = QApplication.instance()
    if isinstance(app, QApplication):
        _APP = app
        return app
    _APP = QApplication([])
    return _APP


def test_mesh_recommendation_blocks_non_planar_workbenches():
    mesh = TriangleMesh("part", (((0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 5.0)),), (0.0, 0.0, 0.0), (10.0, 10.0, 5.0))
    rec = recommend_workbench_for_mesh(mesh)
    assert rec.workbench_key == "planar"
    assert rec.is_mesh_only is True

    mismatch = check_workbench_mismatch("tube", rec)
    assert mismatch is not None
    assert mismatch.blocking is True
    assert mismatch.recommended_key == "planar"
    assert check_workbench_mismatch("planar", rec) is None


def test_error_codes_translate_to_plain_language_guidance():
    g1 = translate_issue_to_guidance("tube.buildup_wall_too_thin", "tube")
    assert g1.action_kind == "tune_parameters"
    assert "壁厚" in g1.title_zh

    g2 = translate_issue_to_guidance("curve.height_offset_cusp", "curve")
    assert "自相交" in g2.title_zh

    g3 = translate_issue_to_guidance("freeform.nozzle_ipw_collision", "freeform")
    assert "碰撞" in g3.title_zh


def test_stepper_detects_wrong_workbench_and_switches_preserving_model():
    step_path = Path("example/三叶扇/Supportless_sample.stp")
    if not step_path.is_file():
        pytest.skip("real three-leaf fan STEP not present")

    _qapp()
    window = _DummyHostWindow()
    try:
        stepper = window.workflow_stepper
        stepper.sync_from_window(window)
        # Before model load: Step 1 is missing (red X), Step 2 hardware ready, banner hidden.
        assert list(stepper._buttons.keys()) == ["model", "hardware", "coords", "slice", "export"]
        assert "✕" in stepper._buttons["model"].text()
        assert stepper._banner.isHidden()

        # Load real 3-leaf fan STEP (hub + 3 blades -> recommends freeform).
        model = load_step(step_path)
        rec = recommend_workbench_for_step(model)
        assert rec.workbench_key == "freeform"

        window.model = model
        # User manually switches to another workbench on a STEP model: no nagging yellow banner.
        window.enter_workbench("tube")
        assert window.current_workbench_key == "tube"
        assert "✓" in stepper._buttons["model"].text()
        assert stepper._banner.isHidden()
        assert window.model is model

        # For a mesh-only model (blocking mismatch), the banner still offers one-click switch to planar.
        mesh = TriangleMesh("part", (((0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 5.0)),), (0.0, 0.0, 0.0), (10.0, 10.0, 5.0))
        window.model = mesh
        window.enter_workbench("tube")
        assert not stepper._banner.isHidden()
        assert stepper._target_workbench == "planar"
        stepper._banner_action.click()
        assert window.current_workbench_key == "planar"
        assert window.model is mesh
        assert stepper._banner.isHidden()
    finally:
        window.close()


def test_real_mainwindow_five_step_linear_workflow_and_switch():
    """Verify 5-step linear progression (Model -> Hardware -> Coords -> Slice -> Export) on real MainWindow."""
    step_path = Path("example/三叶扇/Supportless_sample.stp")
    if not step_path.is_file():
        pytest.skip("real three-leaf fan STEP not present")
    from five_axis_slicer.ui import MainWindow
    from five_axis_slicer.ux.setup_initializer import auto_initialize_model_setup, real_setup_flags
    from test_tube_ui import TubeViewerStub
    from test_ui_state import ResultViewerStub

    _qapp()
    window = MainWindow(
        http_port=0,
        result_viewer_factory=ResultViewerStub,
        model_viewer_factory=TubeViewerStub,
    )
    try:
        stepper = window.workflow_stepper
        # Starts cleanly on Step 1 (Model Import + 3D preview), not legacy home card wall!
        assert window.stack.currentWidget() is window.import_landing_page

        model = load_step(step_path)
        window.model = model
        auto_initialize_model_setup(window, model)
        assert real_setup_flags(window) == (True, True, True)
        assert window.tube_page.controller.setup_ready is True
        assert window.tube_page.controller.coordinates_valid is True

        # Click Step 2 chevron -> dedicated Hardware page
        stepper._buttons["hardware"].click()
        assert window.stack.currentWidget() is window.step2_hardware_page
        assert "✓" in stepper._buttons["hardware"].text()

        # Click Step 3 chevron -> dedicated Coordinates & Placement page
        stepper._buttons["coords"].click()
        assert window.stack.currentWidget() is window.step3_coords_page
        assert "✓" in stepper._buttons["coords"].text()

        # Click Step 4 chevron -> jumps straight into recommended Freeform workbench (with redundant panels hidden!)
        stepper._buttons["slice"].click()
        assert window.current_workbench_key == "freeform"
        assert window.stack.currentWidget() is window.freeform_page
        assert not stepper.slicing_bar.isHidden()
        assert all(p.isHidden() for p in window._setup_panels.values())

        # User manually switches to another workbench (curve): keep their choice with no yellow banner.
        window.enter_workbench("curve")
        assert window.current_workbench_key == "curve"
        assert window.model is model
        assert stepper._banner.isHidden()

        # Click Step 5 chevron -> Unified Step 5 Simulation & Export page
        stepper._buttons["export"].click()
        assert window.stack.currentWidget() is getattr(window, "step5_sim_page", window.result_page)
    finally:
        window.close()


def test_quick_resource_setup_dialog_and_win2000_theme():
    from five_axis_slicer.styles import APP_STYLE
    from five_axis_slicer.ux import QuickResourceSetupDialog
    from five_axis_slicer.manufacturing.resources import NozzleProfile

    assert "#FFFFFF" in APP_STYLE
    assert "#F0F1F3" in APP_STYLE
    assert "#1C7383" in APP_STYLE
    assert "border-radius: 0px;" in APP_STYLE

    _qapp()
    parent = QWidget()
    nozzles = [
        NozzleProfile("n04", "0.4mm Brass", 0.4, 1.75, length_mm=18.0),
        NozzleProfile("n06", "0.6mm Hardened", 0.6, 1.75, length_mm=18.0),
    ]
    dlg = QuickResourceSetupDialog(parent, "nozzle", nozzles, current_id="n04", language="zh")
    assert dlg.list_widget.count() == 2
    assert dlg.list_widget.currentRow() == 0
    dlg.list_widget.setCurrentRow(1)
    assert "0.6 mm" in dlg.details.toPlainText()
    dlg._accept_current()
    assert dlg.selected_profile is nozzles[1]
    dlg.close()
    parent.close()


def test_glossary_tooltips_attach_to_labels_and_form_fields():
    from PyQt5.QtWidgets import QComboBox, QFormLayout, QLabel
    from five_axis_slicer.ux import install_glossary_tooltips, lookup_glossary_tooltip

    tip = lookup_glossary_tooltip("法向来源", "zh")
    assert tip is not None and "喷嘴" in tip

    _qapp()
    box = QWidget()
    form = QFormLayout(box)
    lbl = QLabel("法向来源", box)
    combo = QComboBox(box)
    form.addRow(lbl, combo)

    count = install_glossary_tooltips(box, "zh")
    assert count == 1
    assert "法向来源" in lbl.toolTip()
    assert combo.toolTip() == lbl.toolTip()
    box.close()


def test_hub_blades_picker_and_five_tab_process_dialog(tmp_path, monkeypatch):
    monkeypatch.setenv("FIVE_AXIS_PRESET_STORE", str(tmp_path / "craft_presets.json"))
    from five_axis_slicer.postprocessing.process_gcode import ProcessGCodeSettings
    from five_axis_slicer.ux.hub_blades_picker import detect_hub_and_blades_payload
    from five_axis_slicer.ux.step_pages import ProcessSettingsDialog

    step_path = Path("example/三叶扇/Supportless_sample.stp")
    if step_path.is_file():
        m = load_step(step_path)
        payload = detect_hub_and_blades_payload(m)
        assert payload is not None
        assert payload["hub_body_id"] == "body_001"
        assert len(payload["blades"]) == 3

    _qapp()
    parent = QWidget()
    dlg = ProcessSettingsDialog(parent, ProcessGCodeSettings(), "zh")
    assert dlg.tabs.count() == 5
    dlg.preset_combo.setCurrentIndex(1)  # fine 0.16mm
    assert dlg.layer_h_spin.value() == pytest.approx(0.16)
    dlg._apply()
    assert dlg.result_settings.fan_speed_percent == 100.0
    dlg.close()
    parent.close()


def test_slice_progress_hud_export_mode_and_cancel_override():
    from five_axis_slicer.ux.slice_progress_hud import SliceProgressHUD

    _qapp()
    cancelled = {"slice": 0, "export": 0}
    hud = SliceProgressHUD(on_cancel=lambda: cancelled.__setitem__("slice", cancelled["slice"] + 1))
    hud.start_export("fan.gcode", on_cancel=lambda: cancelled.__setitem__("export", cancelled["export"] + 1))
    assert hud.cancel_btn.text() == "取消导出"
    assert not hasattr(hud, "export_gcode_btn")
    hud.set_real_progress(42, "⚙ [2/5] 正在流式写入刀路数据 (toolpath.json)...", "正在流式写入：200,000 / 500,000 点...")
    assert hud.progress.value() == 42
    assert "200,000" in hud.detail_label.text()
    hud.cancel_btn.click()
    assert cancelled["export"] == 1
    assert cancelled["slice"] == 0
    hud.finish_export_success("G-code 导出完成：fan.gcode", "已保存到：fan.gcode")
    assert hud.progress.value() == 100
    assert hud.percent_label.text() == "100%"
    hud.close()


def test_craft_presets_auto_remember_save_sync_delete_and_reset(tmp_path, monkeypatch):
    from five_axis_slicer.postprocessing.process_gcode import ProcessGCodeSettings
    from five_axis_slicer.ux.step_pages import PrintCraftPanel

    store_file = tmp_path / "craft_presets.json"
    monkeypatch.setenv("FIVE_AXIS_PRESET_STORE", str(store_file))
    _qapp()

    parent = QWidget()
    p1 = PrintCraftPanel(parent, ProcessGCodeSettings(), "zh")
    p2 = PrintCraftPanel(parent, ProcessGCodeSettings(), "zh")
    assert p1.layer_h_spin.value() == pytest.approx(0.20)
    assert p1.modified_badge.isHidden()

    # 1. Edit a parameter -> auto-saves to disk, marks modified, and syncs live to p2
    p1.layer_h_spin.setValue(0.18)
    p1.bead_w_spin.setValue(0.45)
    p1.wall_loops_spin.setValue(4)
    assert store_file.is_file()
    assert not p1.modified_badge.isHidden()
    assert p2.layer_h_spin.value() == pytest.approx(0.18)
    assert p2.wall_loops_spin.value() == 4

    # 2. Simulate app restart: fresh PrintCraftPanel restores last-used values automatically
    p3 = PrintCraftPanel(parent, ProcessGCodeSettings(), "zh")
    assert p3.layer_h_spin.value() == pytest.approx(0.18)
    assert p3.bead_w_spin.value() == pytest.approx(0.45)
    assert p3.wall_loops_spin.value() == 4

    # 3. Save as named user preset -> appears in dropdown on p1, p2, and newly created p4
    key = p3.save_current_as_preset("扇叶专用0.18")
    assert key == "user:扇叶专用0.18"
    assert p3.modified_badge.isHidden()
    assert p3.delete_preset_btn.isEnabled()
    assert p2.preset_combo.findData(key) >= 0

    p4 = PrintCraftPanel(parent, ProcessGCodeSettings(), "zh")
    assert p4.preset_combo.currentData() == key
    assert p4.layer_h_spin.value() == pytest.approx(0.18)
    assert p4.wall_loops_spin.value() == 4

    # 4. Reset default restores all parameters to standard system defaults
    p4.reset_btn.click()
    assert p4.preset_combo.currentData() == "standard"
    assert p4.layer_h_spin.value() == pytest.approx(0.20)
    assert p4.bead_w_spin.value() == pytest.approx(0.42)
    assert p4.wall_loops_spin.value() == 2
    assert p4.modified_badge.isHidden()

    # 5. Select user preset again and delete it
    idx = p4.preset_combo.findData(key)
    p4.preset_combo.setCurrentIndex(idx)
    assert p4.delete_preset_btn.isEnabled()
    p4.delete_preset_btn.click()
    assert p4.preset_combo.findData(key) < 0
    assert not p4.delete_preset_btn.isEnabled()

    parent.close()


def test_english_mode_has_zero_untranslated_chinese_widgets():
    import re
    from PyQt5.QtWidgets import QAbstractButton, QComboBox, QGroupBox, QLabel, QLineEdit, QTabWidget
    from five_axis_slicer.ui import MainWindow

    zh_re = re.compile(r"[\u4e00-\u9fff]+")
    _qapp()
    win = MainWindow()
    try:
        if hasattr(win, "tube_page") and hasattr(win.tube_page, "set_step4_slicing_mode"):
            win.tube_page.set_step4_slicing_mode(True)
        if hasattr(win, "open_simulation_page"):
            win.open_simulation_page()
        win.set_language("en")

        pages = (
            ("Topbar/Stepper", getattr(win, "workflow_stepper", None)),
            ("SliceProgressHUD", getattr(win, "slice_progress_hud", None)),
            ("Step1_Import", getattr(win, "import_landing_page", None)),
            ("Step2_Hardware", getattr(win, "step2_hardware_page", None)),
            ("Step3_Coords", getattr(win, "step3_coords_page", None)),
            ("WB_Planar", getattr(win, "planar_page", None)),
            ("WB_Curve", getattr(win, "curve_page", None)),
            ("WB_Freeform", getattr(win, "freeform_page", None)),
            ("WB_Rotary", getattr(win, "rotary_page", None)),
            ("WB_Tube", getattr(win, "tube_page", None)),
            ("Step5_Simulation", getattr(win, "simulation_page", None)),
            ("Step5_Result", getattr(win, "result_page", None)),
        )
        leaks: list[str] = []
        for tag, root in pages:
            if root is None:
                continue
            for child in root.findChildren(QWidget):
                if isinstance(child, (QLabel, QAbstractButton)):
                    txt = (child.text() or "").strip()
                    if zh_re.search(txt) and txt != "中文":
                        leaks.append(f"{tag}:{child.__class__.__name__}:{txt}")
                elif isinstance(child, QGroupBox):
                    txt = (child.title() or "").strip()
                    if zh_re.search(txt):
                        leaks.append(f"{tag}:QGroupBox:{txt}")
                elif isinstance(child, QTabWidget):
                    for idx in range(child.count()):
                        txt = (child.tabText(idx) or "").strip()
                        if zh_re.search(txt):
                            leaks.append(f"{tag}:QTabWidget[{idx}]:{txt}")
                elif isinstance(child, QComboBox):
                    for idx in range(child.count()):
                        txt = (child.itemText(idx) or "").strip()
                        if zh_re.search(txt):
                            leaks.append(f"{tag}:QComboBox[{idx}]:{txt}")
                elif isinstance(child, QLineEdit):
                    txt = (child.placeholderText() or "").strip()
                    if zh_re.search(txt):
                        leaks.append(f"{tag}:QLineEdit[ph]:{txt}")
        assert leaks == [], f"Untranslated Chinese strings in EN mode: {leaks}"
    finally:
        win.close()


def test_run_export_with_hud_keeps_main_thread_responsive():
    import time
    from PyQt5.QtCore import QTimer
    from five_axis_slicer.ux.background_runner import run_export_with_hud
    from five_axis_slicer.ux.slice_progress_hud import SliceProgressHUD

    _qapp()
    hud = SliceProgressHUD()
    ticks = [0]
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: ticks.__setitem__(0, ticks[0] + 1))
    timer.start()

    def _slow_export(cancelled, progress_cb):
        for step in range(5):
            if cancelled():
                return "cancelled"
            if progress_cb is not None:
                progress_cb(20 * (step + 1), f"Stage {step + 1}", f"Writing chunk {step + 1}")
            time.sleep(0.05)
        return "ok"

    try:
        res = run_export_with_hud(_slow_export, parent=hud, target_name="part.gcode", hud=hud, language="en")
        assert res == "ok"
        assert ticks[0] >= 5, f"Main Qt thread was blocked during export (ticks={ticks[0]})"
        assert hud.progress.value() == 100
    finally:
        timer.stop()
        hud.close()


def test_ten_languages_dropdown_system_fallback_and_full_coverage():
    from five_axis_slicer.i18n_catalog import (
        SUPPORTED_LANGUAGES,
        load_locale_table,
        normalize_language_code,
    )
    from five_axis_slicer.ui import MainWindow

    # 1. System locale mapping & English fallback for unsupported locales
    assert normalize_language_code("zh_CN") == "zh"
    assert normalize_language_code("zh-TW") == "zh_TW"
    assert normalize_language_code("zh_HK") == "zh_TW"
    assert normalize_language_code("fr_FR") == "fr"
    assert normalize_language_code("de-DE") == "de"
    assert normalize_language_code("ja_JP") == "ja"
    assert normalize_language_code("ko_KR") == "ko"
    assert normalize_language_code("ru_RU") == "ru"
    assert normalize_language_code("es_ES") == "es"
    assert normalize_language_code("pt_BR") == "pt"
    assert normalize_language_code("sv_SE") == "en"
    assert normalize_language_code("ar_SA") == "en"
    assert normalize_language_code("") == "en"

    # 2. All 8 external locale tables load cleanly with full key sets
    for code, _native in SUPPORTED_LANGUAGES:
        if code in {"en", "zh"}:
            continue
        tbl = load_locale_table(code)
        assert len(tbl) >= 700, f"Locale {code} table too small: {len(tbl)}"

    # 3. MainWindow toolbar dropdown switches live across all 10 languages
    _qapp()
    win = MainWindow()
    try:
        assert hasattr(win, "language_combo")
        assert win.language_combo.count() == 10
        expected_step1 = {
            "en": "1. Import 3D Model",
            "zh": "1. 导入 3D 模型",
        }
        seen_titles: dict[str, str] = {}
        for idx in range(win.language_combo.count()):
            code = str(win.language_combo.itemData(idx))
            win.language_combo.setCurrentIndex(idx)
            assert win.language == code
            step1_title = win.import_landing_page.title_label.text()
            seen_titles[code] = step1_title
            if code in expected_step1:
                assert step1_title == expected_step1[code]
            else:
                assert step1_title != "1. Import 3D Model", f"{code} did not translate Step 1 title"
                assert step1_title != "1. 导入 3D 模型", f"{code} leaked Simplified Chinese"
            # Verify File menu title was translated too
            file_menu_title = win.file_menu.title()
            if code not in {"en", "zh"}:
                assert file_menu_title != "File", f"{code} did not translate File menu"
        # Restore zh at end so local QSettings isn't left in an unexpected locale
        win.set_language("zh")
    finally:
        win.close()


def test_export_source_skips_eager_transpile_and_safety_check_is_async_cached(monkeypatch):
    import time
    from types import SimpleNamespace
    from PyQt5.QtCore import QTimer
    from five_axis_slicer.postprocessing import firmware_post
    from five_axis_slicer.simulation.quick_sim_engine import QuickSimReport
    from five_axis_slicer.ux import step5_repair_panel
    from five_axis_slicer.ux.slice_progress_hud import SliceProgressHUD

    _qapp()
    monkeypatch.setattr(
        firmware_post,
        "transpile_gcode_for_hardware",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not transpile on main thread")),
    )
    raw = "G21\nG90\nM83\nG1 X1 Y2 Z3 A0 C0 E0.1 F1800\n"
    fake_res = SimpleNamespace(gcode=raw, exportable=False)
    fake_target = (None, None, "op1", fake_res)
    win = QWidget()
    win.language = "en"
    win.current_workbench_key = "freeform"
    win.slice_progress_hud = SliceProgressHUD(win)
    win.freeform_page = SimpleNamespace(viewer=SimpleNamespace(gcode_preview=object()))
    win.tube_page = None
    win.hardware_output_config = None
    try:
        src = step5_repair_panel.resolve_export_gcode_source(win, fake_target)
        assert src is not None and src[0] == raw

        sim_calls = [0]
        ticks = [0]
        timer = QTimer()
        timer.setInterval(20)
        timer.timeout.connect(lambda: ticks.__setitem__(0, ticks[0] + 1))
        timer.start()

        def _slow_sim(*_a, progress=None, **_kw):
            sim_calls[0] += 1
            for pct, code in ((25, "extract"), (60, "collision"), (100, "done")):
                if progress is not None:
                    progress(pct, code)
                time.sleep(0.04)
            return QuickSimReport(10, 0, 0, 0, (), frozenset(), 0.12, "pass", (0.0, 0.0), (0.0, 0.0))

        monkeypatch.setattr(step5_repair_panel, "run_quick_simulation", _slow_sim)
        assert step5_repair_panel.check_and_confirm_export_safety(win) is True
        assert sim_calls[0] == 1
        assert ticks[0] >= 3
        # Second call hits cache without re-running simulation.
        assert step5_repair_panel.check_and_confirm_export_safety(win) is True
        assert sim_calls[0] == 1
        timer.stop()
    finally:
        win.close()


def test_recommender_distinguishes_helical_mandrel_freeform_from_bent_tube():
    from types import SimpleNamespace

    # Synthetic coaxial cylinder + wrapping B-spline helix -> freeform.
    mandrel_model = SimpleNamespace(
        bodies=[
            SimpleNamespace(body_id="b1", volume=36000.0, bounds=(-16.0, -16.0, 0.0, 16.0, 16.0, 62.0)),
            SimpleNamespace(body_id="b2", volume=5000.0, bounds=(-22.0, -21.0, 1.0, 22.0, 21.0, 46.0)),
        ],
        faces=[
            SimpleNamespace(body_id="b1", surface_type="cylinder"),
            SimpleNamespace(body_id="b1", surface_type="cylinder"),
            SimpleNamespace(body_id="b1", surface_type="plane"),
            SimpleNamespace(body_id="b2", surface_type="bsplinesurface"),
            SimpleNamespace(body_id="b2", surface_type="plane"),
        ],
    )
    assert recommend_workbench_for_step(mandrel_model).workbench_key == "freeform"  # type: ignore[arg-type]

    # Synthetic flat bottom flange + stacked B-spline swept pipe -> tube.
    stacked_pipe_model = SimpleNamespace(
        bodies=[
            SimpleNamespace(body_id="b1", volume=9000.0, bounds=(-24.0, -24.0, 0.0, 24.0, 24.0, 5.0)),
            SimpleNamespace(body_id="b2", volume=12000.0, bounds=(-12.0, -12.0, 5.0, 35.0, 12.0, 75.0)),
        ],
        faces=[
            SimpleNamespace(body_id="b1", surface_type="cylinder"),
            SimpleNamespace(body_id="b1", surface_type="plane"),
            SimpleNamespace(body_id="b2", surface_type="cylinder"),
            SimpleNamespace(body_id="b2", surface_type="bsplinesurface"),
            SimpleNamespace(body_id="b2", surface_type="plane"),
        ],
    )
    assert recommend_workbench_for_step(stacked_pipe_model).workbench_key == "tube"  # type: ignore[arg-type]

    # Real STEP benchmarks when present.
    cases = (
        ("example/benchmarks/04_helical_rotary_mandrel.step", "freeform"),
        ("model-of-machine/螺旋结构模型.STEP", "freeform"),
        ("example/benchmarks/01_sbend_spatial_tube.step", "tube"),
        ("example/pipe2/弯管新.stp", "tube"),
    )
    for rel, expected in cases:
        p = Path(rel)
        if p.is_file():
            got = recommend_workbench_for_step(load_step(p)).workbench_key
            assert got == expected, f"{rel}: expected {expected}, got {got}"
