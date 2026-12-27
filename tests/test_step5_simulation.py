"""Tests for the unified Step 5 5-Axis Motion & Collision Simulation page."""

from __future__ import annotations

import math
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
        assert page.play_btn.text() == "⏸"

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
