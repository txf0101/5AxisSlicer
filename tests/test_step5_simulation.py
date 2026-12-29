"""Tests for the unified Step 5 5-Axis Motion & Collision Simulation page."""

from __future__ import annotations

import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PyQt5.QtWidgets import QApplication, QWidget

from five_axis_slicer.gcode_preview import parse_gcode_lines
from five_axis_slicer.opengl_machine import MachineOverlayRenderer
from five_axis_slicer.opengl_viewer import OPENGL_AVAILABLE
from five_axis_slicer.simulation.quick_sim_engine import run_quick_simulation
from five_axis_slicer.ux.step5_handoff import sync_slice_hud_visibility
from five_axis_slicer.ux.step5_simulation_page import Step5SimulationPage


def _build_5axis_gcode(*, inject_singularity: bool = False, inject_limit: bool = False, inject_table_hit: bool = False) -> list[str]:
    lines = ["G21", "G90", "M83", "G92 E0"]
    c_acc = 0.0
    for layer in range(3):
        z = (layer + 1) * 0.4 + 2.0
        lines.extend([";LAYER_CHANGE", f";Z:{z:.3f}", ";HEIGHT:0.40", f";LAYER:{layer}", ";TYPE:Outer wall", ";WIDTH:0.45"])
        lines.append(f"G0 X12.000 Y0.000 Z{z:.3f} A15.0 C{c_acc:.2f} F6000")
        for i in range(1, 13):
            ang = 2.0 * math.pi * i / 12.0
            a_val = 15.0
            c_acc += 10.0
            c_val = c_acc
            z_val = z
            if inject_singularity and layer == 1 and i == 5:
                a_val = 1.0
            if inject_singularity and layer == 1 and i == 6:
                a_val = 1.0
                c_acc += 175.0
                c_val = c_acc
            if inject_limit and layer == 2 and i == 4:
                a_val = 115.0
            if inject_table_hit and layer == 0 and i == 3:
                z_val = 0.05
                a_val = 82.0
            lines.append(
                f"G1 X{12.0 * math.cos(ang):.3f} Y{12.0 * math.sin(ang):.3f} Z{z_val:.3f} "
                f"A{a_val:.2f} C{c_val:.2f} E0.200 F2400"
            )
    return lines


def test_machine_overlay_tcp_alignment_under_5axis_rotation() -> None:
    machine = MachineOverlayRenderer()
    machine.enabled = True
    machine.configure_for_bounds(((-20.0, -20.0, 0.0), (20.0, 20.0, 30.0)))

    tcp_part = (12.5, -4.2, 18.7)
    machine.set_pose(tcp_part, a_deg=32.5, c_deg=-47.0, alert=False)

    # Verify nozzle tip position in machine frame matches T_table(A, C) @ tcp_part exactly.
    expected = (machine.workpiece_matrix @ np.array([*tcp_part, 1.0], dtype=np.float32))[:3]
    actual = np.array(machine.tcp_machine, dtype=np.float32)
    np.testing.assert_allclose(actual, expected, atol=1e-4)

    # Disabling machine overlay returns identity workpiece matrix (zero impact on Steps 1-4).
    machine.enabled = False
    np.testing.assert_allclose(machine.workpiece_matrix, np.eye(4, dtype=np.float32), atol=1e-7)


def test_quick_sim_engine_detects_clean_singularity_limit_and_collision() -> None:
    clean = parse_gcode_lines(_build_5axis_gcode())
    rep_clean = run_quick_simulation(clean)
    assert rep_clean.status == "pass"
    assert rep_clean.singularity_count == 0
    assert rep_clean.limit_count == 0
    assert rep_clean.collision_count == 0

    sing = parse_gcode_lines(_build_5axis_gcode(inject_singularity=True))
    rep_sing = run_quick_simulation(sing)
    assert rep_sing.singularity_count >= 1
    assert any(it.kind == "singularity" for it in rep_sing.issues)

    lim = parse_gcode_lines(_build_5axis_gcode(inject_limit=True))
    rep_lim = run_quick_simulation(lim)
    assert rep_lim.limit_count >= 1
    assert rep_lim.status == "fail"

    hit = parse_gcode_lines(_build_5axis_gcode(inject_table_hit=True))
    rep_hit = run_quick_simulation(hit)
    assert rep_hit.collision_count >= 1
    assert rep_hit.status == "fail"


def test_slice_hud_is_confined_strictly_to_step4() -> None:
    app = QApplication.instance() or QApplication([])
    hud = QWidget()
    hud._state = "done"
    hud.show()
    win = SimpleNamespace(slice_progress_hud=hud)

    for step in ("model", "hardware", "coords", "export"):
        sync_slice_hud_visibility(win, step)
        assert not hud.isVisible(), f"slice_progress_hud must stay hidden on {step}"

    sync_slice_hud_visibility(win, "slice")
    assert hud.isVisible()
    hud.close()
    app.processEvents()


@pytest.mark.skipif(not OPENGL_AVAILABLE, reason="PyOpenGL not available")
def test_step5_simulation_page_end_to_end_with_prusa_hud_and_status_bar() -> None:
    app = QApplication.instance() or QApplication([])
    exported: list[bool] = []
    page = Step5SimulationPage(on_export_gcode=lambda: exported.append(True))
    try:
        page.resize(1200, 740)
        page.show()
        app.processEvents()

        preview = parse_gcode_lines(_build_5axis_gcode(inject_singularity=True))
        page.load_simulation_input(
            preview=preview,
            source_label="Freeform",
            auto_run=False,
        )
        app.processEvents()

        # Built directly on PrusaSlicer OpenGL viewer + machine overlay + own SimStatusBar.
        assert page.viewer._prusa.has_data
        assert page.viewer._prusa.machine.enabled
        assert page.viewer._slicing_hud is not None
        assert page.viewer._slicing_hud.isVisible()
        assert page.sim_status_bar.isVisible()

        # Run simulation and wait for background worker to finish.
        page.start_simulation()
        assert page._worker is not None
        page._worker.wait(5000)
        app.processEvents()

        assert page._report is not None
        assert page._report.singularity_count >= 1
        assert page.issue_list.count() >= 1

        # Clicking the first detected issue jumps slider & flags nozzle alert.
        first_item = page.issue_list.item(0)
        page._on_issue_clicked(first_item)
        issue = page._report.issues[0]
        assert page.step_slider.value() == issue.step_index
        assert page.viewer._prusa.machine._alert is True

        # Export button works cleanly.
        page.export_btn.click()
        assert exported == [True]
    finally:
        page.shutdown()
        page.close()
        app.processEvents()


def test_rotary_row_to_dict_bounds_safe_on_legacy_columns() -> None:
    from five_axis_slicer.gcode_arrays import _rotary_row_to_dict

    assert _rotary_row_to_dict(np.array([15.0, 0.0], dtype=np.float32)) == {"A": 15.0}
    assert _rotary_row_to_dict(np.array([np.nan, 0.0, 42.5], dtype=np.float32)) == {"C": 42.5}
    assert _rotary_row_to_dict(np.empty((0,), dtype=np.float32)) == {}


def test_generated_toolpath_5axis_preview_and_step5_handoff_no_disk_write(monkeypatch: pytest.MonkeyPatch) -> None:
    from five_axis_slicer.curve_ui import _preview_from_toolpath
    from five_axis_slicer.gcode_preview import preview_from_generated_toolpath
    from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
    from five_axis_slicer.ux import step5_handoff

    pts = []
    for i in range(2200):
        t = i * 0.05
        tilt = 0.35 * math.sin(t * 0.4)
        nx, ny, nz = math.sin(tilt) * math.sin(t), math.sin(tilt) * math.cos(t), math.cos(tilt)
        pts.append(
            ToolpathPoint(
                point_id=f"p{i}",
                position=(15.0 * math.cos(t), 15.0 * math.sin(t), 0.2 + i * 0.004),
                tangent=(-math.sin(t), math.cos(t), 0.0),
                nozzle_axis=(nx, ny, nz),
                operation_id="op_5x",
                stage_id="s0",
                layer_id=f"L{i // 200}",
                region_id="r0",
                point_type="deposition",
                extrusion_role="external_perimeter",
                feedrate_mm_min=2400.0,
                bead_width_mm=0.45,
                layer_height_mm=0.22,
                material_volume_mm3=0.04,
            )
        )
    tp = GeneratedToolpath(
        toolpath_id="tp_5x", operation_id="op_5x", coordinate_frame="workpiece_build", points=tuple(pts)
    )
    prev1 = _preview_from_toolpath(tp)
    prev2 = preview_from_generated_toolpath(tp)
    for prev in (prev1, prev2):
        assert prev.timeline_arrays is not None
        assert prev.timeline_arrays.rotary_ends.shape == (2199, 6)
        assert prev.rotary_axes == ["A", "C"]
        assert len(prev.segments) == 0
        # Calling step_at must never raise IndexError.
        step = prev.timeline_arrays.step_at(120)
        assert step is not None and "A" in step.rotary_end and "C" in step.rotary_end

    # Ensure open_step5_simulation_page does NOT write G-code to disk when preview exists
    # and reuses packed buffers from the source workbench viewer.
    app = QApplication.instance() or QApplication([])
    fake_prusa = SimpleNamespace(has_data=True, _packed={"dummy": 1}, stats=None, _nbytes=123)
    fake_src_viewer = SimpleNamespace(gcode_preview=prev1, _prusa=fake_prusa)
    loaded: dict[str, object] = {}

    class _FakePage:
        _handoff_sig = None
        _preview = None

        def set_language(self, _lang: str) -> None:
            return

        def load_simulation_input(self, **kwargs) -> None:
            loaded.update(kwargs)

        def start_simulation(self) -> None:
            return

    fake_ctrl = SimpleNamespace(
        operations=[SimpleNamespace(operation_id="op_5x")],
        product_result=lambda op_id: SimpleNamespace(gcode="G1 X0 Y0\n" * 50, gcode_preview=prev1),
        product_state=lambda op_id: SimpleNamespace(status="ready"),
    )
    fake_win = SimpleNamespace(
        language="en",
        model=None,
        current_workbench_key="freeform",
        freeform_page=SimpleNamespace(controller=fake_ctrl, viewer=fake_src_viewer),
        step5_sim_page=_FakePage(),
        slice_progress_hud=None,
    )
    monkeypatch.setattr(
        step5_handoff,
        "_write_session_gcode",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not write gcode")),
    )
    monkeypatch.setattr(step5_handoff.QTimer, "singleShot", lambda _ms, _cb: None)
    step5_handoff.open_step5_simulation_page(fake_win)
    assert loaded.get("gcode_path") is None
    assert loaded.get("shared_prusa") is fake_prusa
    assert loaded.get("preview") is prev1
    assert loaded.get("auto_play") is True
    app.processEvents()


@pytest.mark.skipif(not OPENGL_AVAILABLE, reason="PyOpenGL not available")
def test_step5_defaults_to_empty_plate_and_progressive_growth_playback() -> None:
    app = QApplication.instance() or QApplication([])
    page = Step5SimulationPage()
    try:
        assert page.progressive_check.isChecked() is True
        assert page.speed_combo.currentText() == "1×"
        assert "&&" in page.machine_check.text()

        preview = parse_gcode_lines(_build_5axis_gcode())
        page.load_simulation_input(preview=preview, source_label="Freeform", auto_run=False, auto_play=True)
        app.processEvents()

        # Must start at step 0 (empty build plate: global_step_cap == -1) and auto-start playback.
        assert page.step_slider.value() == 0
        assert page.viewer.preview_settings.show_upcoming is False
        assert page.viewer._prusa.global_step_cap == -1
        assert page._play_timer.isActive() is True
        assert page.play_btn.text() == "||"
        assert page.reset_btn.text() == "|◀"
        assert page.end_btn.text() == "▶|"

        # Advance several ticks and confirm monotonic growth from 0 upward.
        for _ in range(5):
            page._advance_playback()
        mid = page.step_slider.value()
        assert 0 < mid < page._step_count - 1
        assert page.viewer._prusa.global_step_cap == mid

        # Jump to end (100%) and back to start (0% empty plate).
        page.end_btn.click()
        assert page.step_slider.value() == page._step_count - 1
        assert page.viewer._prusa.global_step_cap == page._step_count - 1
        assert page._play_timer.isActive() is False

        page.reset_btn.click()
        assert page.step_slider.value() == 0
        assert page.viewer._prusa.global_step_cap == -1

        # Unchecking Progressive Deposition restores full-model preview immediately.
        page.progressive_check.setChecked(False)
        assert page.viewer.preview_settings.show_upcoming is True
        assert page.viewer._prusa.global_step_cap is None

        # Re-checking restores partial growth cap at current slider position.
        page.progressive_check.setChecked(True)
        assert page.viewer.preview_settings.show_upcoming is False
        assert page.viewer._prusa.global_step_cap == -1
    finally:
        page.shutdown()
        page.close()
        app.processEvents()


def test_ux_checklist_inline_dialogs_calm_badges_placeholder_and_full_row_clicks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QMessageBox

    from five_axis_slicer.ux.glossary import _GlossaryPopup
    from five_axis_slicer.ux.hardware_customizer import (
        FilamentPresetDialog,
        MachinePresetDialog,
        NozzlePresetDialog,
    )
    from five_axis_slicer.ux.hub_blades_picker import HubBladesPickerWidget
    from five_axis_slicer.ux.stepper_widget import _build_step_snapshots

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("nested QMessageBox must not appear")),
    )
    monkeypatch.setattr(
        QMessageBox,
        "exec_",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("nested QMessageBox must not appear")),
    )

    # 1. Single-level inline validation & unusual-dimension confirmation in Step 2 dialogs.
    for cls in (FilamentPresetDialog, NozzlePresetDialog, MachinePresetDialog):
        dlg = cls(None, None, "en")
        try:
            dlg.name_edit.setText("")
            dlg._save()
            assert not dlg.warn_label.isHidden()
        finally:
            dlg.close()

    mdlg = MachinePresetDialog(None, None, "en")
    try:
        mdlg.name_edit.setText("Extreme Rig")
        mdlg.tx_spin.setValue(2000.0)
        assert not mdlg.warn_label.isHidden()
        assert not mdlg.confirm_unusual_chk.isHidden()
        mdlg._save()
        assert mdlg.saved_profile is None
    finally:
        mdlg.close()

    # 2. Fixed GIF placeholder prevents popup layout jumps.
    popup = _GlossaryPopup.shared()
    assert popup._gif_label.width() == 224
    assert popup._gif_label.height() == 120

    # 3. Calm Win2000 stepper badges: only missing/error items keep word badges.
    snaps = {s.key: s for s in _build_step_snapshots(True, True, True, True, True, True, None)}
    assert snaps["hardware"].badge_en == "✓"
    assert snaps["coords"].badge_zh == "✓"
    assert snaps["slice"].badge_en == "✓"
    snaps_idle = {s.key: s for s in _build_step_snapshots(False, False, False, False, False, False, None)}
    assert snaps_idle["slice"].badge_en == ""
    assert snaps_idle["export"].badge_zh == ""
    assert "✕" in snaps_idle["model"].badge_en

    # 4. Full-row click toggles checkable items outside the small checkbox rect.
    picker = HubBladesPickerWidget(None, on_payload_changed=lambda _s: None)
    try:
        picker.resize(300, 260)
        picker.show()
        body_a = SimpleNamespace(body_id="b1", name="Blade 1")
        body_b = SimpleNamespace(body_id="b2", name="Blade 2")
        picker.set_model(SimpleNamespace(bodies=[body_a, body_b]), auto_populate=False)
        app.processEvents()
        item = picker.blade_list.item(0)
        assert item.checkState() == Qt.Checked
        rect = picker.blade_list.visualItemRect(item)
        click_pt = QPoint(rect.left() + max(40, rect.width() // 2), rect.center().y())
        QTest.mouseClick(picker.blade_list.viewport(), Qt.LeftButton, Qt.NoModifier, click_pt)
        app.processEvents()
        assert item.checkState() == Qt.Unchecked
    finally:
        picker.close()
        app.processEvents()


@pytest.mark.skipif(not OPENGL_AVAILABLE, reason="PyOpenGL not available")
def test_step5_advisor_card_resizable_and_expand_dialog() -> None:
    import re
    from five_axis_slicer.simulation.path_advisor import PathPrescription

    app = QApplication.instance() or QApplication([])
    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    page = Step5SimulationPage()
    try:
        page.resize(1366, 768)
        page.show()
        rx = PathPrescription(
            category="ipw_collision",
            severity="error",
            count=169,
            headline_zh="喷嘴/热端与已打印层干涉（169 处，L387–L472）",
            headline_en="Nozzle/Hotend Interferes with Printed Layers (169, L387–L472)",
            diagnosis_zh="最大倾角 90.0°。",
            diagnosis_en="Max tilt 90.0°.",
            param_fix_zh="增加喷嘴伸出长度。",
            param_fix_en="Increase nozzle length.",
            placement_fix_zh="居中于转台原点。",
            placement_fix_en="Center on rotary origin.",
            model_fix_zh="加大叶片间距。",
            model_fix_en="Widen blade spacing.",
            recommended_step=2,
            auto_repair_kind="subdivide_rotary",
        )
        assert page.main_splitter.count() == 3
        assert not page.main_splitter.opaqueResize()
        assert not hasattr(page, "issue_advisor_splitter")
        assert not page.advisor_card.isVisible()

        style = page.advisor_card.styleSheet()
        assert "border-radius: 0px" in style
        assert "#F4F9FA" not in style
        assert "#7C828A" in page.advisor_card._scroll.styleSheet()

        page.advisor_card.set_prescriptions((rx,))
        page.main_splitter.setSizes([300, 310, 750])
        app.processEvents()

        assert page.advisor_card.isVisible()
        assert page.advisor_card.width() >= 260
        assert page.advisor_card.height() >= 400
        assert page.advisor_card._scroll.maximumHeight() > 168
        assert page.advisor_card._scroll.height() >= 250
        assert page.issue_list.height() >= 140
        assert page.advisor_card.expand_btn.isVisible()
        assert (
            page.advisor_card.jump2_btn.geometry().top()
            >= page.advisor_card._scroll.geometry().bottom()
        )
        assert page.advisor_card.subdiv_btn.geometry().bottom() <= page.advisor_card.height()

        page.set_language("zh")
        page.repair_card.sync_state(
            parse_gcode_lines(["G21", "G90", "M83", "G1 X10 Y0 Z1 A0 C0 E0.1 F1800"]),
            None,
            None,
            "corexy_ac",
            has_repaired=True,
        )
        app.processEvents()
        assert page.repair_card.isVisible()
        assert page.repair_card.restore_btn.isVisible()
        assert "border-radius: 0px" in page.repair_card.styleSheet()
        assert (
            page.repair_card.restore_btn.geometry().top()
            >= page.repair_card.diag_label.geometry().bottom()
        )
        assert page.repair_card.restore_btn.geometry().bottom() <= page.repair_card.height()

        from five_axis_slicer.ux.step5_advisor_card import jump_to_workflow_step

        clicked: list[str] = []

        class _StubStepper:
            def _handle_step_click(self, key: str) -> None:
                clicked.append(key)

        page.workflow_stepper = _StubStepper()  # type: ignore[attr-defined]
        for idx in (1, 2, 3):
            jump_to_workflow_step(page.advisor_card, idx)
        assert clicked == ["hardware", "coords", "slice"]

        for loc, expected_btn in (("zh", "放大查看"), ("en", "Expand"), ("fr", "Agrandir")):
            page.set_language(loc)
            app.processEvents()
            assert page.advisor_card.expand_btn.text() == expected_btn
            dlg = page.advisor_card.build_detail_dialog()
            try:
                assert dlg.minimumWidth() >= 480
                assert dlg.minimumHeight() >= 360
                if loc in ("en", "fr"):
                    from PyQt5.QtWidgets import QAbstractButton, QLabel

                    for w in dlg.findChildren((QLabel, QAbstractButton)):
                        assert not cjk_re.search(w.text()), f"CJK leak in {loc} dialog: {w.text()}"
            finally:
                dlg.close()
    finally:
        page.shutdown()
        page.close()
        app.processEvents()


@pytest.mark.skipif(not OPENGL_AVAILABLE, reason="PyOpenGL not available")
def test_step5_async_subdivide_repair_progress_and_cancel(monkeypatch) -> None:
    from five_axis_slicer.simulation import path_advisor as pa
    from five_axis_slicer.simulation.quick_sim_engine import QuickSimCancelled
    from five_axis_slicer.ux.step5_advisor_card import run_step5_subdivide_repair

    app = QApplication.instance() or QApplication([])
    raw = "\n".join(
        [
            "G21", "G90", "M83", "G92 E0",
            "G0 X10.0 Y0.0 Z5.0 A0.0 C0.0 F3600",
            "G1 X12.0 Y0.0 Z5.0 A0.0 C90.0 E0.900000 F1800",
            "M400", "M2",
        ]
    )
    pre = parse_gcode_lines(raw.splitlines())
    page = Step5SimulationPage()
    try:
        page.set_language("zh")
        page.load_simulation_input(
            preview=pre,
            source_label="jump_test",
            auto_run=False,
            gcode_text=raw,
        )
        stages: list[tuple[int, str]] = []
        orig_update = page.sim_status_bar.update_stage

        def _spy(pct: int, code: str) -> None:
            stages.append((pct, code))
            orig_update(pct, code)

        monkeypatch.setattr(page.sim_status_bar, "update_stage", _spy)
        run_step5_subdivide_repair(page)
        page.shutdown(timeout_ms=2000)
        app.processEvents()

        stage_codes = {code for _pct, code in stages}
        assert {"repair_prepare", "repair_subdivide", "repair_preview"} <= stage_codes
        assert page.run_sim_btn.isEnabled() is True
        assert page.advisor_card.subdiv_btn.isEnabled() is True
        assert page._is_repaired is True
        assert page.repaired_gcode_text is not None
        assert "ROTARY_REPAIR subdivide_rotary" in page.repaired_gcode_text
        recheck = run_quick_simulation(page._preview, architecture="corexy_ac")
        assert recheck.singularity_count == 0
        page._on_sim_finished(recheck, None)
        app.processEvents()
        assert not page.repair_card.isHidden()
        assert not page.repair_card.restore_btn.isHidden()

        # Cancellation must preserve the current preview and show localized cancel text.
        prev_before = page._preview
        repaired_before = page._is_repaired
        page._is_repaired = False

        def _cancel_subdivide(*_a, **_kw):
            raise QuickSimCancelled("Repair cancelled.")

        monkeypatch.setattr(pa, "apply_rotary_jump_subdivision", _cancel_subdivide)
        run_step5_subdivide_repair(page)
        app.processEvents()
        assert page._preview is prev_before
        assert page._is_repaired is False
        assert "已取消路径修复" in page.sim_status_bar.stage_label.text()
        assert page.run_sim_btn.isEnabled() is True
        assert page.advisor_card.subdiv_btn.isEnabled() is True
        page._is_repaired = repaired_before
    finally:
        page.shutdown()
        page.close()
        app.processEvents()


def test_step5_gcode_import_async_loads_preview_and_reenables_controls(tmp_path: Path) -> None:
    from five_axis_slicer.ux.step5_repair_panel import run_step5_gcode_import_async

    app = QApplication.instance() or QApplication([])
    gcode_path = tmp_path / "sample_import.gcode"
    gcode_path.write_text(
        "\n".join(
            [
                "G21",
                "G90",
                "M83",
                "G0 X0 Y0 Z1.0 A0 C0 F3000",
                "G1 X10 Y0 Z1.0 A0 C0 E0.4 F1800",
                "G1 X10 Y10 Z1.0 A0 C0 E0.4 F1800",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    page = Step5SimulationPage()
    page.set_language("zh")
    stages: list[tuple[int, str]] = []
    orig_update = page.sim_status_bar.update_stage

    def _capture(pct: int, code: str) -> None:
        stages.append((pct, code))
        orig_update(pct, code)

    page.sim_status_bar.update_stage = _capture  # type: ignore[method-assign]
    try:
        run_step5_gcode_import_async(page, gcode_path)
        page.shutdown(timeout_ms=2000)
        app.processEvents()
        assert page._preview is not None
        assert page._step_count >= 2
        assert page.active_gcode_text is not None
        assert "G1 X10 Y10" in page.active_gcode_text
        assert page._handoff_sig == ("imported", str(gcode_path.resolve()))
        assert page.import_gcode_btn.isEnabled() is True
        assert page.import_step_btn.isEnabled() is True
        assert page.run_sim_btn.isEnabled() is True
        assert {"import_text", "import_preview"} <= {code for _pct, code in stages}
    finally:
        page.shutdown()
        page.close()
        app.processEvents()


def test_i3_ac_detects_printhead_turntable_collision_with_short_nozzle_and_clears_long() -> None:
    from dataclasses import replace
    from five_axis_slicer.manufacturing.machine_catalog import i3_ac_profile
    from five_axis_slicer.manufacturing.preset_catalog import (
        build_nozzle_envelope,
        builtin_extra_nozzle_profiles,
    )

    lines = [
        "G21",
        "G90",
        "M83",
        "G0 X-8.14 Y24.17 Z13.68 A90.0 C-18.6 F3000",
        "G1 X-8.50 Y24.17 Z13.68 A90.0 C-18.6 E0.05 F1200",
        "G1 X-8.14 Y24.17 Z13.68 A90.0 C-18.6 E0.05 F1200",
    ]
    preview = parse_gcode_lines(lines)
    base_noz = builtin_extra_nozzle_profiles()[1]
    short_noz = replace(
        base_noz, length_mm=12.5, outer_profile_rz_mm=build_nozzle_envelope(0.4, 12.5)
    )
    long_noz = replace(
        base_noz, length_mm=90.0, outer_profile_rz_mm=build_nozzle_envelope(0.4, 90.0)
    )

    rep_short = run_quick_simulation(
        preview,
        machine_profile=i3_ac_profile(),
        nozzle_profile=short_noz,
        architecture="i3_ac",
    )
    assert rep_short.collision_count > 0
    assert any(iss.title_en == "Printhead-Turntable Collision" for iss in rep_short.issues)
    assert any(iss.title_zh == "打印头/机架与转台碰撞" for iss in rep_short.issues)

    rep_long = run_quick_simulation(
        preview,
        machine_profile=i3_ac_profile(),
        nozzle_profile=long_noz,
        architecture="i3_ac",
    )
    assert rep_long.collision_count == 0
