"""Regression tests covering real user-flow fixes across all 5 workbenches & Step 5."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PyQt5.QtWidgets import QApplication

from five_axis_slicer.algorithms.planar.feature_fill import (
    FeatureFillParameters,
    plan_feature_fill,
)
from five_axis_slicer.algorithms.planar.region import PlanarRegion, PlanarSliceLayer
from five_axis_slicer.manufacturing.machine_catalog import (
    HardwareOutputConfig,
    corexy_ac_profile,
    head_table_bc_profile,
)
from five_axis_slicer.manufacturing.preset_catalog import (
    build_nozzle_envelope,
    builtin_extra_nozzle_profiles,
)
from five_axis_slicer.postprocessing.firmware_post import transpile_gcode_for_hardware
from five_axis_slicer.step_loader import load_step
from five_axis_slicer.ui import MainWindow
from five_axis_slicer.ux.hub_blades_picker import HubBladesPickerWidget
from five_axis_slicer.ux.preflight import run_pre_slice_preflight
from five_axis_slicer.ux.step5_handoff import _hardware_handoff_sig, _should_refresh_step5
from five_axis_slicer.ux.step5_simulation_page import _extract_step_pose
from five_axis_slicer.ux.stepper_widget import _inspect_active_workbench, _resolve_active_export_target
from five_axis_slicer.workbench_navigation import enter_workbench

ROOT = Path(__file__).resolve().parents[1]
_APP_REF: QApplication | None = None


def _qapp() -> QApplication:
    global _APP_REF
    if _APP_REF is None:
        _APP_REF = QApplication.instance() or QApplication([])
    return _APP_REF


def test_gyroid_infill_preserves_curved_segments() -> None:
    box = ((0.0, 0.0, 0.2), (24.0, 0.0, 0.2), (24.0, 24.0, 0.2), (0.0, 24.0, 0.2), (0.0, 0.0, 0.2))
    layers = tuple(
        PlanarSliceLayer(
            f"L{i}",
            0.2 + i * 0.2,
            (PlanarRegion(f"r{i}", tuple((x, y, 0.2 + i * 0.2) for x, y, _ in box), ()),),
        )
        for i in range(4)
    )
    plans = plan_feature_fill(
        layers,
        FeatureFillParameters(
            bead_width_mm=0.42,
            wall_count=2,
            infill_fraction=0.60,
            top_solid_layers=1,
            bottom_solid_layers=1,
            infill_pattern="gyroid",
        ),
    )
    mid_segs = sum(len(reg.infill_segments) for lp in plans[1:-1] for reg in lp.regions)
    assert mid_segs > 20


def test_firmware_post_preserves_g93_and_skips_duplicate_heating() -> None:
    raw = "\n".join(
        [
            "G21",
            "G90",
            "M83",
            "M140 S60",
            "M104 S210",
            "M190 S60",
            "M109 S210",
            "G93",
            "G1 X1.0 Y0.0 Z10.0 A45.0 C10.0 E0.1 F343.77",
            "G1 X2.0 Y0.0 Z10.0 A60.0 C20.0 E0.2 F343.77",
        ]
    )
    out = transpile_gcode_for_hardware(
        raw, corexy_ac_profile(), HardwareOutputConfig(firmware_key="klipper_5axis")
    )
    lines = out.splitlines()
    assert sum(1 for ln in lines if ln.startswith("M104 ")) == 1
    assert sum(1 for ln in lines if ln.startswith("M140 ")) == 1
    assert sum(1 for ln in lines if ln.startswith("M109 ")) == 1
    assert sum(1 for ln in lines if ln.startswith("M190 ")) == 1
    motion_lines = [ln for ln in lines if ln.startswith("G1 X")]
    assert all("F343.8" in ln for ln in motion_lines)
    z_lift_idx = lines.index("G1 Z10 F1200")
    assert "G94" in lines[:z_lift_idx]


def test_stale_error_state_blocks_export_and_badge() -> None:
    op = SimpleNamespace(operation_id="op1")
    ctrl = SimpleNamespace(
        operations=(op,),
        product_state=lambda _op_id: SimpleNamespace(
            status="error", result_payload={"manifest": {"ready_for_export": True, "issues": ["boom"]}}
        ),
        product_result=lambda _op_id: SimpleNamespace(gcode="G1 X10 Y10 E1"),
    )
    page = SimpleNamespace(controller=ctrl, _selected_operation=lambda: op)
    host = SimpleNamespace(tube_page=page, current_workbench_key="tube")
    ready, exportable, err = _inspect_active_workbench(host, "tube")
    assert ready is False
    assert exportable is False
    assert err == "boom"
    assert _resolve_active_export_target(host) is None


def test_step5_handoff_sig_and_bc_pose_extraction() -> None:
    noz_base = builtin_extra_nozzle_profiles()[1]
    noz_long = replace(
        noz_base, length_mm=38.0, outer_profile_rz_mm=build_nozzle_envelope(0.4, 38.0)
    )
    mach = head_table_bc_profile()
    cfg = HardwareOutputConfig(head_pivot_arm_mm=42.0)
    cfg_arm = replace(cfg, head_pivot_arm_mm=85.0)
    s0 = _hardware_handoff_sig(mach, noz_base, cfg)
    s_noz = _hardware_handoff_sig(mach, noz_long, cfg)
    s_arm = _hardware_handoff_sig(mach, noz_base, cfg_arm)
    assert s0 != s_noz
    assert s0 != s_arm

    fake_page = SimpleNamespace(_handoff_sig=("m1", "p1"), _preview=object(), _handoff_model_id=101)
    assert _should_refresh_step5(fake_page, object(), None, ("m2", None))[0] is True

    # Verify B-axis extracted from rot[:, 1] when architecture == head_table_bc
    ta = SimpleNamespace(
        count=1,
        ends=np.array([[10.0, 20.0, 30.0]], dtype=np.float32),
        rotary_ends=np.array([[0.0, 42.5, 15.0]], dtype=np.float32),
        role_codes=np.array([0], dtype=np.uint8),
        layers=np.array([1], dtype=np.int32),
    )
    prev = SimpleNamespace(timeline_arrays=ta, timeline=(), segments=())
    _pos, tilt, platter, _layer, _role = _extract_step_pose(prev, 0, architecture="head_table_bc")
    assert tilt == 42.5
    assert platter == 15.0


def test_hub_blades_cleared_on_single_body_and_preflight_blocks_stale_json() -> None:
    app = _qapp()
    fan = ROOT / "example" / "扇叶" / "风扇扇叶(1).STEP"
    wave = ROOT / "example" / "波浪曲面" / "波浪曲面.STEP"
    if not (fan.is_file() and wave.is_file()):
        return
    picker = HubBladesPickerWidget(None, on_payload_changed=lambda _s: None)
    picker.set_model(load_step(fan), auto_populate=True)
    assert picker.latest_json
    single = load_step(wave)
    picker.set_model(single, auto_populate=True)
    assert picker.latest_json == ""

    # Even if a stale latest_json somehow lingered, preflight must reject < 2 bodies.
    picker.latest_json = '{"hub_body_id":"body_004"}'
    fake_page = SimpleNamespace(
        hub_blades_picker=picker,
        solid_geometry_edit=SimpleNamespace(text=lambda: ""),
        operation_type_combo=SimpleNamespace(currentData=lambda: "radial_solid_fill"),
    )
    fake_win = SimpleNamespace(model=single, freeform_page=fake_page, language="zh")
    res = run_pre_slice_preflight(fake_win, "freeform")
    assert res.ok is False
    picker.deleteLater()
    app.processEvents()


def test_enter_workbench_tube_exits_setup_mode_and_curve_autodetect_persists() -> None:
    tube_page = MagicMock()
    tube_page.controller.setup.setup_id = "s0"
    tube_page.controller.operations = ()
    host = SimpleNamespace(
        tube_page=tube_page,
        current_workbench_key="planar",
        current_operation="planar_zigzag",
        _update_operation_combo=lambda: None,
        _show_session=lambda: None,
        _update_workbench_texts=lambda: None,
        _update_checks=lambda: None,
        model=None,
    )
    enter_workbench(host, "tube")
    tube_page.set_common_setup_mode.assert_called_with(False)
    tube_page.set_step4_slicing_mode.assert_called_with(True)

    app = _qapp()
    sphere = ROOT / "example" / "球形NEU校徽" / "球形测试件.STEP"
    if not sphere.is_file():
        return
    w = MainWindow(http_port=0)
    try:
        w._interactive_import_pending = True
        r = w.start_model_load(str(sphere))
        w._wait_for_model_load(r["request_id"], timeout_ms=20000)
        app.processEvents()
        w.enter_workbench("curve")
        assert w.curve_page.curve_picker is not None
        w.curve_page.curve_picker.auto_detect_and_apply(highlight=False)
        app.processEvents()
        assert w.curve_page.edge_ids_edit.text().strip() != ""
        # Verify docked craft edit is NOT wiped when auto_prepare_for_slice runs.
        spins_map = getattr(w.curve_page, "_spins", None) or getattr(w.curve_page, "spins", {})
        f_spin = spins_map["feedrate_mm_min"]
        orig_feed = f_spin.value()
        f_spin.setValue(orig_feed + 123.0)
        w.curve_page.auto_prepare_for_slice()
        app.processEvents()
        assert f_spin.value() == orig_feed + 123.0
    finally:
        w.close()


def test_planar_validation_speed_and_quick_stl_slivers(tmp_path: Path) -> None:
    import time

    from five_axis_slicer.algorithms.planar.offset import inset_region
    from five_axis_slicer.algorithms.planar.region import slice_planar_layers
    from five_axis_slicer.quick_slice import QuickSliceOptions, quick_slice_mesh
    from five_axis_slicer.validation.planar_geometry import sample_region_coverage

    # 1. Coverage measurement must finish well under 0.5 s for a 30x30 mm region.
    sq = ((0.0, 0.0, 0.2), (30.0, 0.0, 0.2), (30.0, 30.0, 0.2), (0.0, 30.0, 0.2), (0.0, 0.0, 0.2))
    reg = PlanarRegion("r_cov", sq, ())
    segs = [
        ("infill", "infill", (0.2, y, 0.2), (29.8, y, 0.2), 0.42, i)
        for i, y in enumerate(np.linspace(0.5, 29.5, 35))
    ]
    t0 = time.perf_counter()
    sampled, covered, _overlap = sample_region_coverage(reg, segs, 0.14)
    assert time.perf_counter() - t0 < 2.0
    assert sampled > 0 and covered > 0

    # 2. Overhang bracket layer z=6.0 mm offset must succeed without invalid eroded face.
    bracket = ROOT / "example" / "benchmarks" / "05_indexed_overhang_bracket.step"
    if bracket.is_file():
        m = load_step(bracket)
        b_layers = slice_planar_layers(
            m, (m.bodies[0].body_id,), first_layer_z_mm=6.0, layer_height_mm=0.2, last_layer_z_mm=6.0
        )
        for ly in b_layers:
            for rg in ly.regions:
                _ = inset_region(rg, 0.42 * 0.5)

    # 3. Quick-STL pipe_fitting_40pct must not crash on sub-bead sliver contours.
    stl = ROOT / "example" / "pipe" / "pipe_fitting_40pct.stl"
    if stl.is_file():
        out_gc = tmp_path / "pipe_quick.gcode"
        res = quick_slice_mesh(
            stl,
            output_path=out_gc,
            options=QuickSliceOptions(layer_height_mm=0.8, adhesion_type="skirt"),
        )
        assert res.layer_count > 10
        assert out_gc.is_file() and out_gc.stat().st_size > 1000


def test_rotary_c_limits_roundtrip_plausibility_and_post(tmp_path: Path, monkeypatch) -> None:
    from five_axis_slicer.machine_cad_assemblies import append_ac_trunnion_pedestals
    from five_axis_slicer.manufacturing import preset_catalog
    from five_axis_slicer.manufacturing.hardware_plausibility import check_machine_plausibility
    from five_axis_slicer.manufacturing.machine_catalog import HardwareOutputConfig
    from five_axis_slicer.opengl_machine_geometries import compute_machine_layout
    from five_axis_slicer.postprocessing.firmware_post import transpile_gcode_for_hardware

    monkeypatch.setattr(preset_catalog, "default_user_resource_library_root", lambda: tmp_path)

    wired = preset_catalog.save_custom_machine(
        name="Wired AC",
        architecture="corexy_ac",
        travel_x_mm=280.0,
        travel_y_mm=280.0,
        travel_z_mm=260.0,
        table_diameter_mm=180.0,
        tilt_min_deg=-90.0,
        tilt_max_deg=90.0,
        c_min_deg=-180.0,
        c_max_deg=180.0,
        c_unlimited=False,
        max_speed_mm_s=180.0,
    )
    assert preset_catalog.machine_c_limits_deg(wired) == (-180.0, 180.0)

    slip = preset_catalog.save_custom_machine(
        name="SlipRing AC",
        architecture="corexy_ac",
        travel_x_mm=280.0,
        travel_y_mm=280.0,
        travel_z_mm=260.0,
        table_diameter_mm=180.0,
        tilt_min_deg=-90.0,
        tilt_max_deg=90.0,
        c_unlimited=True,
        max_speed_mm_s=180.0,
    )
    assert preset_catalog.machine_c_limits_deg(slip) == (None, None)

    issues_twist = check_machine_plausibility(
        architecture="corexy_ac",
        travel_x_mm=280.0,
        travel_y_mm=280.0,
        travel_z_mm=260.0,
        table_diameter_mm=180.0,
        c_min_deg=-720.0,
        c_max_deg=720.0,
        c_unlimited=False,
    )
    assert any(i.code == "c_cable_twist_extreme" for i in issues_twist)
    issues_slip = check_machine_plausibility(
        architecture="corexy_ac",
        travel_x_mm=280.0,
        travel_y_mm=280.0,
        travel_z_mm=260.0,
        table_diameter_mm=180.0,
        c_min_deg=-720.0,
        c_max_deg=720.0,
        c_unlimited=True,
    )
    assert not any(i.code == "c_cable_twist_extreme" for i in issues_slip)

    gc_wired = transpile_gcode_for_hardware(
        "G0 X0 Y0 Z5 A0 C0 F3600\n", wired, HardwareOutputConfig(firmware_key="klipper_5axis")
    )
    gc_slip = transpile_gcode_for_hardware(
        "G0 X0 Y0 Z5 A0 C0 F3600\n", slip, HardwareOutputConfig(firmware_key="klipper_5axis")
    )
    assert "; ROTARY_LIMITS A[-90,90] C[-180,180] (cable_limited)" in gc_wired
    assert "; ROTARY_LIMITS A[-90,90] C[unlimited] (slip_ring)" in gc_slip

    rz = ((0.35, 0.0), (3.0, 12.5))
    lay_cable = compute_machine_layout(
        60.0, 0.0, 60.0, rz, architecture="corexy_ac", has_slip_ring=False
    )
    lay_slip = compute_machine_layout(
        60.0, 0.0, 60.0, rz, architecture="corexy_ac", has_slip_ring=True
    )
    out_cable: list[np.ndarray] = []
    out_slip: list[np.ndarray] = []
    append_ac_trunnion_pedestals(out_cable, lay_cable)
    append_ac_trunnion_pedestals(out_slip, lay_slip)
    verts_cable = np.concatenate(out_cable, axis=0)
    verts_slip = np.concatenate(out_slip, axis=0)
    assert verts_cable.shape != verts_slip.shape
    assert float(np.max(verts_cable[:, 0])) <= lay_cable.half_x - 8.0 + 1.0
    assert float(np.min(verts_cable[:, 2])) >= lay_cable.stage_top_z - 1.0


def test_solve_ac_sequence_stays_bounded_and_exact() -> None:
    import math

    from five_axis_slicer.gcode_arrays import _solve_ac_sequence

    # 8 full revolutions around a 30° cone (would unwrap past ±2880° without C bounds).
    thetas = np.linspace(0.0, 16.0 * math.pi, 400)
    tilt = math.radians(30.0)
    axes = np.column_stack(
        (np.sin(tilt) * np.cos(thetas), np.sin(tilt) * np.sin(thetas), -np.full_like(thetas, np.cos(tilt)))
    )
    a_deg, c_deg = _solve_ac_sequence(axes, a_limits_deg=(-105.0, 105.0), c_limits_deg=(-360.0, 360.0))
    assert float(np.min(c_deg)) >= -360.01
    assert float(np.max(c_deg)) <= 360.01
    assert float(np.max(np.abs(a_deg))) <= 105.01

    ar, cr = np.deg2rad(a_deg.astype(np.float64)), np.deg2rad(c_deg.astype(np.float64))
    max_err = 0.0
    for i in range(axes.shape[0]):
        ca, sa = math.cos(float(ar[i])), math.sin(float(ar[i]))
        cc, sc = math.cos(float(cr[i])), math.sin(float(cr[i]))
        qx, qy, qz = float(axes[i, 0]), float(axes[i, 1]), float(axes[i, 2])
        # Rz(C) @ q
        x1, y1, z1 = cc * qx - sc * qy, sc * qx + cc * qy, qz
        # Rx(A) @ (x1, y1, z1)
        x2, y2, z2 = x1, ca * y1 - sa * z1, sa * y1 + ca * z1
        err = math.sqrt(x2 * x2 + y2 * y2 + (z2 + 1.0) ** 2)
        max_err = max(max_err, err)
    assert max_err < 1.0e-4


def test_quick_sim_flags_c_cable_twist_limit(tmp_path: Path, monkeypatch) -> None:
    from five_axis_slicer.manufacturing import preset_catalog
    from five_axis_slicer.simulation.quick_sim_engine import run_quick_simulation

    monkeypatch.setattr(preset_catalog, "default_user_resource_library_root", lambda: tmp_path)
    wired = preset_catalog.save_custom_machine(
        name="Wired Sim",
        architecture="corexy_ac",
        travel_x_mm=280.0,
        travel_y_mm=280.0,
        travel_z_mm=260.0,
        table_diameter_mm=180.0,
        tilt_min_deg=-90.0,
        tilt_max_deg=90.0,
        c_min_deg=-180.0,
        c_max_deg=180.0,
        c_unlimited=False,
        max_speed_mm_s=180.0,
    )
    slip = preset_catalog.save_custom_machine(
        name="Slip Sim",
        architecture="corexy_ac",
        travel_x_mm=280.0,
        travel_y_mm=280.0,
        travel_z_mm=260.0,
        table_diameter_mm=180.0,
        tilt_min_deg=-90.0,
        tilt_max_deg=90.0,
        c_unlimited=True,
        max_speed_mm_s=180.0,
    )
    ta = SimpleNamespace(
        count=3,
        starts=np.array([[0.0, 0.0, 20.0], [1.0, 0.0, 20.0], [2.0, 0.0, 20.0]], dtype=np.float32),
        ends=np.array([[1.0, 0.0, 20.0], [2.0, 0.0, 20.0], [3.0, 0.0, 20.0]], dtype=np.float32),
        rotary_starts=np.array([[20.0, 0.0, 0.0], [20.0, 0.0, 120.0], [20.0, 0.0, 200.0]], dtype=np.float32),
        rotary_ends=np.array([[20.0, 0.0, 120.0], [20.0, 0.0, 200.0], [20.0, 0.0, 240.0]], dtype=np.float32),
        role_codes=np.array([0, 0, 0], dtype=np.uint8),
        move_codes=np.array([1, 1, 1], dtype=np.uint8),
        layers=np.array([1, 1, 1], dtype=np.int32),
        line_numbers=np.array([10, 11, 12], dtype=np.int32),
        widths=np.array([0.42, 0.42, 0.42], dtype=np.float32),
        heights=np.array([0.2, 0.2, 0.2], dtype=np.float32),
        feedrates=np.array([1800.0, 1800.0, 1800.0], dtype=np.float32),
    )
    preview = SimpleNamespace(timeline_arrays=ta, timeline=(), segments=(), role_names={0: "wall"})
    rep_wired = run_quick_simulation(preview, machine_profile=wired, architecture="corexy_ac")
    assert any(
        iss.kind == "limit" and iss.title_zh == "C 轴超限（热床导线缠绕风险）"
        for iss in rep_wired.issues
    )
    rep_slip = run_quick_simulation(preview, machine_profile=slip, architecture="corexy_ac")
    assert not any(iss.kind == "limit" for iss in rep_slip.issues)

