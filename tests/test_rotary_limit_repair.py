"""Unit and UI integration tests for closed-loop rotary limit repair & export safety guardrail."""

from __future__ import annotations

import math
import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt5.QtWidgets import QApplication, QMessageBox

from five_axis_slicer.gcode_preview import MOVE_CODES, GCodePreview, GCodeTimelineArrays
from five_axis_slicer.manufacturing import preset_catalog
from five_axis_slicer.simulation.quick_sim_engine import run_quick_simulation
from five_axis_slicer.simulation.rotary_limit_repair import (
    apply_c_zero_shift,
    apply_safe_c_unwind,
    apply_tcp_preserving_tilt_clamp,
    diagnose_rotary_limits,
)
from five_axis_slicer.ux.step5_repair_panel import check_and_confirm_export_safety
from five_axis_slicer.ux.step5_simulation_page import Step5SimulationPage

_APP_REF: QApplication | None = None


def _qapp() -> QApplication:
    global _APP_REF
    if _APP_REF is None:
        _APP_REF = QApplication.instance() or QApplication([])
    return _APP_REF


def _make_preview(
    starts: np.ndarray,
    ends: np.ndarray,
    rot_s: np.ndarray,
    rot_e: np.ndarray,
    move_codes: np.ndarray,
    delta_es: np.ndarray,
    *,
    tool_length_mm: float = 0.0,
) -> GCodePreview:
    n = int(starts.shape[0])
    nan3 = np.full((n, 3), np.nan, dtype=np.float32)
    ta = GCodeTimelineArrays(
        line_numbers=np.arange(1, n + 1, dtype=np.int32),
        layers=np.zeros(n, dtype=np.int32),
        starts=starts.astype(np.float32),
        ends=ends.astype(np.float32),
        rotary_starts=rot_s.astype(np.float32),
        rotary_ends=rot_e.astype(np.float32),
        move_codes=move_codes.astype(np.uint8),
        role_codes=np.zeros(n, dtype=np.uint8),
        feedrates=np.full(n, 1800.0, dtype=np.float32),
        delta_es=delta_es.astype(np.float32),
        widths=np.full(n, 0.42, dtype=np.float32),
        heights=np.full(n, 0.2, dtype=np.float32),
        machine_starts=nan3.copy(),
        machine_ends=nan3.copy(),
        flags=np.zeros(n, dtype=np.uint8),
        path_segment_indices=np.arange(n, dtype=np.int32),
    )
    bmin = np.min(np.vstack((starts, ends)), axis=0)
    bmax = np.max(np.vstack((starts, ends)), axis=0)
    return GCodePreview(
        source_path=Path("<test>"),
        segments=[],
        total_segment_count=n,
        layer_min=0,
        layer_max=0,
        bounds=((float(bmin[0]), float(bmin[1]), float(bmin[2])), (float(bmax[0]), float(bmax[1]), float(bmax[2]))),
        move_counts={"extrude": n},
        role_counts={"unknown": n},
        rotary_axes=["A", "C"],
        timeline_arrays=ta,
        tool_length_mm=tool_length_mm,
    )


def _wired_machine(tmp_path: Path, monkeypatch, *, c_lim: float = 180.0, tilt_lim: float = 95.0):
    monkeypatch.setattr(preset_catalog, "default_user_resource_library_root", lambda: tmp_path)
    return preset_catalog.save_custom_machine(
        name=f"Wired_{c_lim}_{tilt_lim}",
        architecture="corexy_ac",
        travel_x_mm=280.0,
        travel_y_mm=280.0,
        travel_z_mm=260.0,
        table_diameter_mm=180.0,
        tilt_min_deg=-tilt_lim,
        tilt_max_deg=tilt_lim,
        c_min_deg=-c_lim,
        c_max_deg=c_lim,
        c_unlimited=False,
        max_speed_mm_s=180.0,
    )


def test_c_zero_shift_seamless_recovery(tmp_path: Path, monkeypatch) -> None:
    mach = _wired_machine(tmp_path, monkeypatch, c_lim=180.0)
    c_vals = np.linspace(-30.0, 230.0, 40)
    n = c_vals.size - 1
    starts = np.column_stack((np.linspace(0.0, 10.0, n), np.zeros(n), np.full(n, 20.0)))
    ends = np.column_stack((np.linspace(0.3, 10.3, n), np.zeros(n), np.full(n, 20.0)))
    rot_s = np.zeros((n, 6), dtype=np.float32)
    rot_e = np.zeros((n, 6), dtype=np.float32)
    rot_s[:, 0] = rot_e[:, 0] = 20.0
    rot_s[:, 2], rot_e[:, 2] = c_vals[:-1], c_vals[1:]
    preview = _make_preview(
        starts, ends, rot_s, rot_e,
        np.full(n, MOVE_CODES["extrude"], dtype=np.uint8), np.full(n, 0.05, dtype=np.float32),
    )

    diag = diagnose_rotary_limits(preview, mach, "corexy_ac")
    assert diag.c_exceed_count > 0
    assert diag.can_shift_c_zero is True
    assert abs(diag.recommended_c_shift_deg - (-100.0)) < 1e-3

    outcome = apply_c_zero_shift(
        preview,
        "G0 X0 Y0 Z20 A20 C-30 F1800\nG1 X10 Y0 Z20 A20 C230 E0.5 F1800\n",
        diag.recommended_c_shift_deg,
    )
    assert "C-130.0000" in outcome.gcode_text
    assert "C130.0000" in outcome.gcode_text
    rep = run_quick_simulation(outcome.preview, machine_profile=mach, architecture="corexy_ac")
    assert rep.limit_count == 0
    assert rep.singularity_count == 0


def test_safe_c_unwind_continuous_spiral_clears_limits_and_singularities(
    tmp_path: Path, monkeypatch
) -> None:
    mach = _wired_machine(tmp_path, monkeypatch, c_lim=360.0)
    n = 180
    c_seq = np.linspace(0.0, 900.0, n + 1)
    r = 25.0
    ang = np.deg2rad(c_seq)
    pts = np.column_stack((r * np.cos(ang), r * np.sin(ang), np.linspace(15.0, 28.0, n + 1)))
    rot_s = np.zeros((n, 6), dtype=np.float32)
    rot_e = np.zeros((n, 6), dtype=np.float32)
    rot_s[:, 0] = rot_e[:, 0] = 5.0  # near pole to verify unwind doesn't trigger false pole-flip!
    rot_s[:, 2], rot_e[:, 2] = c_seq[:-1], c_seq[1:]
    preview = _make_preview(
        pts[:-1], pts[1:], rot_s, rot_e,
        np.full(n, MOVE_CODES["extrude"], dtype=np.uint8), np.full(n, 0.04, dtype=np.float32),
    )

    diag = diagnose_rotary_limits(preview, mach, "corexy_ac")
    assert diag.needs_c_unwind is True
    assert diag.unwind_feasible is True

    outcome = apply_safe_c_unwind(preview, None, (-360.0, 360.0), lift_mm=5.0, retract_mm=1.2)
    assert outcome.unwind_count >= 1
    ta = outcome.preview.timeline_arrays
    assert ta is not None
    assert float(np.min(ta.rotary_ends[:, 2])) >= -360.01
    assert float(np.max(ta.rotary_ends[:, 2])) <= 360.01
    # Unwind at C=720° lifts >= 5.0 mm above the material height printed up to that point.
    assert float(np.max(ta.ends[:, 2])) >= 25.0 + 4.9

    rep = run_quick_simulation(outcome.preview, machine_profile=mach, architecture="corexy_ac")
    assert rep.limit_count == 0
    assert rep.singularity_count == 0


def test_tcp_preserving_tilt_clamp_own_ac_math(tmp_path: Path, monkeypatch) -> None:
    mach = _wired_machine(tmp_path, monkeypatch, c_lim=360.0, tilt_lim=95.0)
    tool_len = 18.0
    p_part = np.array([12.0, -7.5, 25.0], dtype=np.float64)
    a0, c0 = 108.0, 35.0

    def _fwd(p: np.ndarray, a_deg: float, c_deg: float) -> np.ndarray:
        ar, cr = math.radians(a_deg), math.radians(c_deg)
        rx = np.array([[1, 0, 0], [0, math.cos(ar), -math.sin(ar)], [0, math.sin(ar), math.cos(ar)]])
        rz = np.array([[math.cos(cr), -math.sin(cr), 0], [math.sin(cr), math.cos(cr), 0], [0, 0, 1]])
        return rx @ rz @ p + np.array([0.0, 0.0, tool_len])

    m0 = _fwd(p_part, a0, c0)
    gcode = (
        f"; CONTROLLER_PROFILE {{}}\n; TOOL_LENGTH_MM {tool_len:.6f}\n"
        f"G1 X{m0[0]:.4f} Y{m0[1]:.4f} Z{m0[2]:.4f} A{a0:.4f} C{c0:.4f} E0.2 F1200\n"
    )
    rot = np.zeros((1, 6), dtype=np.float32)
    rot[0, 0], rot[0, 2] = a0, c0
    preview = _make_preview(
        p_part.reshape((1, 3)), (p_part + np.array([0.2, 0.0, 0.0])).reshape((1, 3)),
        rot, rot, np.array([MOVE_CODES["extrude"]], dtype=np.uint8), np.array([0.2], dtype=np.float32),
        tool_length_mm=tool_len,
    )
    outcome = apply_tcp_preserving_tilt_clamp(
        preview, gcode, (-95.0, 95.0), architecture="corexy_ac", machine_profile=mach
    )
    assert outcome.clamped_steps == 1
    assert abs(outcome.max_clamped_delta_deg - 13.0) < 1e-3

    # Verify rewritten machine XYZ satisfies Rx(95)@Rz(35)@p_part + (0,0,18) == (X', Y', Z')
    expected = _fwd(p_part, 95.0, c0)
    g1_line = [ln for ln in outcome.gcode_text.splitlines() if ln.startswith("G1 ")][0]
    import re
    words = {m.group(1): float(m.group(2)) for m in re.finditer(r"([A-Z])([+-]?\d+(?:\.\d+)?)", g1_line[3:])}
    assert abs(words["A"] - 95.0) < 1e-3
    assert np.linalg.norm(np.array([words["X"], words["Y"], words["Z"]]) - expected) < 1.0e-3

    rep = run_quick_simulation(outcome.preview, machine_profile=mach, architecture="corexy_ac")
    assert rep.limit_count == 0


def test_step5_repair_card_and_export_safety_guardrail(tmp_path: Path, monkeypatch) -> None:
    app = _qapp()
    mach = _wired_machine(tmp_path, monkeypatch, c_lim=180.0)
    c_vals = np.linspace(-30.0, 230.0, 25)
    n = c_vals.size - 1
    starts = np.column_stack((np.linspace(0.0, 8.0, n), np.zeros(n), np.full(n, 20.0)))
    ends = np.column_stack((np.linspace(0.3, 8.3, n), np.zeros(n), np.full(n, 20.0)))
    rot_s = np.zeros((n, 6), dtype=np.float32)
    rot_e = np.zeros((n, 6), dtype=np.float32)
    rot_s[:, 0] = rot_e[:, 0] = 20.0
    rot_s[:, 2], rot_e[:, 2] = c_vals[:-1], c_vals[1:]
    preview = _make_preview(
        starts, ends, rot_s, rot_e,
        np.full(n, MOVE_CODES["extrude"], dtype=np.uint8), np.full(n, 0.05, dtype=np.float32),
    )

    page = Step5SimulationPage()
    try:
        page.load_simulation_input(
            preview=preview,
            machine_profile=mach,
            source_label="test_over_c",
            auto_run=False,
        )
        rep = run_quick_simulation(preview, machine_profile=mach, architecture="corexy_ac")
        page._on_sim_finished(rep, None)
        app.processEvents()
        assert page.repair_card.has_auto_repair() is True
        assert page.repair_card.shift_c_btn.isHidden() is False

        # Export safety guardrail intercepts un-repaired limit error.
        fake_win = SimpleNamespace(language="en", step5_sim_page=page, current_workbench_key="planar")
        monkeypatch.setattr(QMessageBox, "exec_", lambda self: (setattr(self, "_clicked", None), 0)[1])
        monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: None)
        assert check_and_confirm_export_safety(fake_win, from_step5=True) is False

        # Trigger repair synchronously and verify cleared limit report passes guardrail silently.
        page.repair_card.trigger_recommended_repair()
        page.shutdown(timeout_ms=2000)
        rep2 = run_quick_simulation(page._preview, machine_profile=mach, architecture="corexy_ac")
        page._on_sim_finished(rep2, None)
        assert rep2.limit_count == 0
        assert page.repaired_gcode_text is not None
        assert check_and_confirm_export_safety(fake_win, from_step5=True) is True
    finally:
        page.shutdown(timeout_ms=1000)
        page.close()
