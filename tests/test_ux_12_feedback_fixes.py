"""Regression tests for the 12-image annotated UI, kinematics, and infill review fixes."""

from __future__ import annotations

import math
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PyQt5.QtWidgets import QApplication

from five_axis_slicer.algorithms.planar.feature_fill import (
    FeatureFillParameters,
    plan_feature_fill,
)
from five_axis_slicer.algorithms.planar.region import PlanarRegion, PlanarSliceLayer
from five_axis_slicer.gcode_arrays import rotary_arrays_from_nozzle_axes
from five_axis_slicer.gcode_preview import preview_from_generated_toolpath
from five_axis_slicer.manufacturing.preset_catalog import (
    builtin_extra_nozzle_profiles,
    clean_resource_display_name,
    list_step2_machines,
    save_custom_machine,
    save_custom_material,
    save_custom_nozzle,
)
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from five_axis_slicer.opengl_machine import MachineOverlayRenderer
from five_axis_slicer.simulation.quick_sim_engine import run_quick_simulation
from five_axis_slicer.step_loader import load_step
from five_axis_slicer.ui import MainWindow
from five_axis_slicer.ux.tube_port_preview import (
    apply_tube_port_3d_preview,
    list_tube_port_candidates,
)

ROOT = Path(__file__).resolve().parents[1]


_APP_REF: QApplication | None = None


def _qapp() -> QApplication:
    global _APP_REF
    if _APP_REF is None:
        _APP_REF = QApplication.instance() or QApplication([])
    return _APP_REF


def _rx(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])


def _rz(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _ry(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])


def _mkpt(
    pid: str,
    pos: tuple[float, float, float],
    nax: tuple[float, float, float],
    layer_id: str,
    *,
    point_type: str = "deposition",
    role: str = "external_perimeter",
) -> ToolpathPoint:
    return ToolpathPoint(
        point_id=pid,
        position=pos,
        tangent=(1.0, 0.0, 0.0),
        nozzle_axis=nax,
        operation_id="op_t",
        stage_id="s0",
        layer_id=layer_id,
        region_id="r0",
        point_type=point_type,
        extrusion_role=role,
        feedrate_mm_min=1800.0,
        bead_width_mm=0.45,
        layer_height_mm=0.2,
        material_volume_mm3=0.0 if point_type == "travel" else 0.5,
    )


def test_rotary_sign_matches_xyzac_and_upright_has_zero_collisions() -> None:
    axes = np.array(
        [
            [0.0, 0.0, -1.0],
            [0.0, 1.0, 0.0],
            [1.0, 0.0, 0.0],
            [-1.0, 0.0, 0.0],
            [0.0, -1.0, 0.0],
            [-0.5, 0.5, -math.sqrt(0.5)],
        ],
        dtype=np.float64,
    )
    _rs, re = rotary_arrays_from_nozzle_axes(axes, axes)
    assert re[0, 0] == pytest.approx(0.0, abs=1e-4)
    assert re[0, 2] == pytest.approx(0.0, abs=1e-4)
    for idx, q in enumerate(axes):
        aligned = _rx(float(re[idx, 0])) @ _rz(float(re[idx, 2])) @ q
        assert float(np.linalg.norm(aligned - np.array([0.0, 0.0, -1.0]))) < 1.0e-4

    pts = [
        _mkpt("p0", (-15.0, 0.0, 0.2), (0.0, 0.0, -1.0), "L0", point_type="travel", role="none"),
        _mkpt("p1", (15.0, 0.0, 0.2), (0.0, 0.0, -1.0), "L0"),
        _mkpt("p2", (15.0, 15.0, 0.4), (0.0, 0.0, -1.0), "L1"),
    ]
    prev = preview_from_generated_toolpath(GeneratedToolpath("tp_u", "op_t", "planar", tuple(pts)))
    rep = run_quick_simulation(prev, nozzle_profile=builtin_extra_nozzle_profiles()[1])
    assert rep.collision_count == 0
    assert rep.a_range == pytest.approx((0.0, 0.0), abs=1e-3)


def test_small_toolpath_preview_populates_rotary_axes() -> None:
    pts = [
        _mkpt("p0", (0.0, 0.0, 0.2), (0.0, 0.0, -1.0), "L0", point_type="travel", role="none"),
        _mkpt("p1", (20.0, 0.0, 20.0), (0.0, -1.0, 0.0), "L1"),
    ]
    prev = preview_from_generated_toolpath(
        GeneratedToolpath("tp_r", "op_t", "freeform", tuple(pts))
    )
    assert prev.rotary_axes == ["A", "C"]
    assert abs(prev.segments[0].rotary_end["A"]) == pytest.approx(90.0, abs=1e-2)


@pytest.mark.parametrize("arch", ["corexy_ac", "i3_ac", "head_table_bc"])
def test_machine_tcp_lock_orientation_and_zero_floor_clip(arch: str) -> None:
    noz = builtin_extra_nozzle_profiles()[1]
    mach = MachineOverlayRenderer()
    mach.enabled = True
    mach.configure_for_bounds(((-45.0, -45.0, 0.0), (45.0, 45.0, 60.0)), noz, architecture=arch)
    angles = (0.0, 30.0, -45.0, 60.0) if arch == "head_table_bc" else (0.0, 45.0, 90.0, -90.0)
    tcp_part = (14.0, -11.0, 28.0)
    for tilt in angles:
        mach.set_pose(tcp_part, tilt, 35.0)
        p_wp = (mach.workpiece_matrix @ np.array([*tcp_part, 1.0], dtype=np.float32))[:3]
        assert float(np.linalg.norm(p_wp - np.array(mach.tcp_machine))) < 1.0e-3
        if arch == "head_table_bc":
            c_eff = 35.0 - 90.0 if abs(tilt) > 1e-4 else 35.0
            q_part = _rz(-35.0) @ _rx(-tilt) @ np.array([0.0, 0.0, -1.0])
            q_mach = _rz(c_eff) @ q_part
            tool_axis = _ry(tilt) @ np.array([0.0, 0.0, -1.0])
            assert float(np.linalg.norm(q_mach - tool_axis)) < 1.0e-4
        else:
            frame_bounds = mach.part_world_bounds("frame")
            tbl_bounds = mach.part_world_bounds("c_table")
            cradle_bounds = mach.part_world_bounds("a_cradle")
            assert frame_bounds and tbl_bounds and cradle_bounds
            base_top = float(frame_bounds[0][2]) + 10.0
            assert float(tbl_bounds[0][2]) > base_top + 10.0
            assert float(cradle_bounds[0][2]) > base_top + 10.0


def test_sparse_infill_filters_narrow_slivers_but_keeps_solid_skins() -> None:
    taper = (
        (0.0, -5.0, 0.2),
        (18.0, -2.5, 0.2),
        (32.0, -0.5, 0.2),
        (32.0, 0.5, 0.2),
        (18.0, 2.5, 0.2),
        (0.0, 5.0, 0.2),
        (-6.0, 3.0, 0.2),
        (-6.0, -3.0, 0.2),
        (0.0, -5.0, 0.2),
    )
    layers = tuple(
        PlanarSliceLayer(
            f"L{i}",
            0.2 + i * 0.2,
            (PlanarRegion(f"r{i}", tuple((x, y, 0.2 + i * 0.2) for x, y, _ in taper), ()),),
        )
        for i in range(5)
    )
    plans = plan_feature_fill(
        layers,
        FeatureFillParameters(
            bead_width_mm=0.45,
            wall_count=3,
            infill_fraction=0.25,
            top_solid_layers=1,
            bottom_solid_layers=1,
            infill_pattern="grid",
        ),
    )
    for layer_plan in plans[1:-1]:
        for reg in layer_plan.regions:
            for a, b in reg.infill_segments:
                seg_len = math.dist(a, b)
                assert seg_len >= max(1.0, 2.4 * 0.45) - 1.0e-6
    assert any(reg.infill_segments for reg in plans[0].regions)
    assert any(reg.infill_segments for reg in plans[-1].regions)


def test_custom_presets_save_and_clean_labels(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FIVE_AXIS_SLICER_RESOURCE_LIBRARY", str(tmp_path / "lib"))
    mat = save_custom_material(
        name="PA12-CF Test",
        material_type="PA-CF",
        diameter_mm=1.75,
        density_g_cm3=1.18,
        nozzle_temp_c=285.0,
        bed_temp_c=85.0,
        flow_ratio=0.97,
        fan_percent=10,
    )
    noz = save_custom_nozzle(
        name="0.6 HighFlow",
        orifice_mm=0.6,
        length_mm=14.0,
        tip_radius_mm=0.6,
        cone_z_mm=3.5,
        upper_radius_mm=3.2,
        temp_limit_c=320.0,
    )
    mach = save_custom_machine(
        name="My Voron 5X",
        architecture="corexy_ac",
        travel_x_mm=320.0,
        travel_y_mm=320.0,
        travel_z_mm=280.0,
        table_diameter_mm=180.0,
        tilt_min_deg=-100.0,
        tilt_max_deg=100.0,
        max_speed_mm_s=220.0,
    )
    assert mat.resource_id.startswith("user.material.")
    assert noz.resource_id.startswith("user.nozzle.")
    assert mach.profile_id.startswith("user.machine.")
    assert "285/85°C" in clean_resource_display_name(mat, "zh")


def test_tube_port_candidates_and_swap_with_preview() -> None:
    app = _qapp()
    pipe_path = ROOT / "example" / "pipe2" / "弯管新.stp"
    if not pipe_path.is_file():
        pytest.skip("pipe2 sample missing")
    model = load_step(pipe_path)
    cands = list_tube_port_candidates(model, "body_002")
    face_ids = {c.face_id for c in cands}
    assert "body_002_face_0007" in face_ids
    assert "body_002_face_0008" in face_ids

    from PyQt5.QtWidgets import QWidget

    from five_axis_slicer.ux.tube_picker import TubeGeometryPickerWidget

    events: list[tuple[str | None, str | None]] = []
    host = QWidget()
    picker = TubeGeometryPickerWidget(
        parent=host,
        on_selection_changed=lambda det, _st, _base: events.append(
            (det.inlet_face_id, det.outlet_face_id)
        ),
    )
    picker.set_model(model, auto_populate=True)
    assert picker.latest_detection is not None
    orig = (picker.latest_detection.inlet_face_id, picker.latest_detection.outlet_face_id)
    assert orig == ("body_002_face_0007", "body_002_face_0008")
    picker.swap_ports()
    assert (picker.latest_detection.inlet_face_id, picker.latest_detection.outlet_face_id) == (
        orig[1],
        orig[0],
    )

    # Headless buffer call check
    class _FakeViewer:
        def __init__(self) -> None:
            self.selection = type(
                "S", (), {"body_ids": set(), "face_ids": set(), "edge_ids": set()}
            )()
            self._face_triangles: dict[str, np.ndarray] = {
                "body_002_face_0007": np.zeros((3, 3), dtype=np.float32),
                "body_002_face_0008": np.ones((3, 3), dtype=np.float32),
            }
            self._edge_segments: tuple[object, ...] = ()
            self.buffers: dict[str, int] = {}

        def _set_buffer(self, name: str, verts: object, _cols: object, _prim: int) -> None:
            self.buffers[name] = len(verts)  # type: ignore[arg-type]

        def update(self) -> None:
            return

    fv = _FakeViewer()
    apply_tube_port_3d_preview(fv, model, picker.latest_detection)
    assert fv.buffers["face_selected"] == 6
    assert fv.buffers["edge_selected"] >= 20
    host.deleteLater()
    app.processEvents()


def test_file_menu_no_impeller_and_model_switch_preserves_hardware() -> None:
    app = _qapp()
    fan = ROOT / "example" / "扇叶" / "风扇扇叶(1).STEP"
    pipe = ROOT / "example" / "pipe2" / "弯管新.stp"
    if not (fan.is_file() and pipe.is_file()):
        pytest.skip("sample STEP files missing")
    w = MainWindow()
    try:
        actions = [a.text() for a in w.file_menu.actions() if a.text()]
        assert not any("叶轮" in t or "Impeller" in t for t in actions)

        # Verify hidden reference machines are filtered in Step 2 dropdown list.
        mids = {m.profile_id for m in list_step2_machines(w.tube_page.controller)}
        assert "builtin.machine.cartesian_reference.v1" not in mids

        w._interactive_import_pending = True
        r1 = w.start_model_load(str(fan))
        w._wait_for_model_load(r1["request_id"], timeout_ms=20000)
        app.processEvents()
        saved_nozzle_id = w.tube_page.controller.setup.nozzle.resource_id

        # Rapid in-project switch to pipe2 must succeed without E_LOAD_BUSY!
        w._interactive_import_pending = True
        r2 = w.start_model_load(str(pipe))
        w._wait_for_model_load(r2["request_id"], timeout_ms=20000)
        app.processEvents()
        assert Path(w.model.source_path).resolve() == pipe.resolve()
        assert w.tube_page.controller.setup.nozzle.resource_id == saved_nozzle_id
    finally:
        w.close()


def test_machine_parametric_scaling_and_lru_cache() -> None:
    import time
    from dataclasses import replace

    from five_axis_slicer.manufacturing.preset_catalog import build_nozzle_envelope
    from five_axis_slicer.opengl_machine import _RIG_CACHE

    noz_base = builtin_extra_nozzle_profiles()[1]
    noz_short = replace(
        noz_base,
        resource_id="test.noz.short",
        orifice_diameter_mm=0.2,
        length_mm=10.0,
        outer_profile_rz_mm=build_nozzle_envelope(0.2, 10.0),
    )
    noz_long = replace(
        noz_base,
        resource_id="test.noz.long",
        orifice_diameter_mm=0.8,
        length_mm=36.0,
        outer_profile_rz_mm=build_nozzle_envelope(0.8, 36.0),
    )
    noz_swap = replace(
        noz_base,
        resource_id="test.noz.swap",
        orifice_diameter_mm=0.6,
        length_mm=10.0,
        outer_profile_rz_mm=build_nozzle_envelope(0.6, 10.0),
    )

    _RIG_CACHE.clear()
    mach = MachineOverlayRenderer()
    mach.enabled = True
    t0 = time.perf_counter()
    mach.configure_for_bounds(
        ((-40.0, -40.0, 0.0), (40.0, 40.0, 55.0)),
        noz_short,
        architecture="corexy_ac",
        table_diameter_mm=110.0,
        travel_xyz_mm=(180.0, 180.0, 160.0),
    )
    cold_ms = (time.perf_counter() - t0) * 1000.0
    small_frame = mach.part_world_bounds("frame")
    small_table = mach.part_world_bounds("c_table")
    small_noz = mach.part_world_bounds("nozzle")
    assert small_frame and small_table and small_noz
    small_tris = sum(p.count // 3 for p in mach._parts.values())
    assert small_tris >= 20000
    assert cold_ms < 120.0

    # Nozzle-only hot-swap (same layout height 10.0 mm)
    t1 = time.perf_counter()
    mach.configure_for_bounds(
        ((-40.0, -40.0, 0.0), (40.0, 40.0, 55.0)),
        noz_swap,
        architecture="corexy_ac",
        table_diameter_mm=110.0,
        travel_xyz_mm=(180.0, 180.0, 160.0),
    )
    swap_ms = (time.perf_counter() - t1) * 1000.0
    assert swap_ms < 8.0

    # Large machine + large table + extended 36 mm nozzle
    mach.configure_for_bounds(
        ((-40.0, -40.0, 0.0), (40.0, 40.0, 55.0)),
        noz_long,
        architecture="corexy_ac",
        table_diameter_mm=240.0,
        travel_xyz_mm=(420.0, 360.0, 360.0),
    )
    big_frame = mach.part_world_bounds("frame")
    big_table = mach.part_world_bounds("c_table")
    big_noz = mach.part_world_bounds("nozzle")
    assert big_frame and big_table and big_noz
    assert float(big_frame[1][0] - big_frame[0][0]) > float(small_frame[1][0] - small_frame[0][0]) + 140.0
    assert float(big_table[1][0] - big_table[0][0]) > float(small_table[1][0] - small_table[0][0]) + 100.0
    assert float(big_noz[1][2] - big_noz[0][2]) > float(small_noz[1][2] - small_noz[0][2]) + 20.0

    # Warm LRU cache hit back to compact config
    t2 = time.perf_counter()
    mach.configure_for_bounds(
        ((-40.0, -40.0, 0.0), (40.0, 40.0, 55.0)),
        noz_short,
        architecture="corexy_ac",
        table_diameter_mm=110.0,
        travel_xyz_mm=(180.0, 180.0, 160.0),
    )
    warm_ms = (time.perf_counter() - t2) * 1000.0
    assert warm_ms < 5.0

    # Legacy (N, 9) custom mesh auto-padding compatibility
    legacy_tri = np.zeros((3, 9), dtype=np.float32)
    legacy_tri[1, 0], legacy_tri[2, 1] = 10.0, 10.0
    legacy_tri[:, 5] = 1.0
    mach.configure_for_bounds(None, custom_meshes={"frame": legacy_tri})
    assert mach._parts["frame"].data.shape == (3, 11)


def test_hardware_plausibility_warnings_and_custom_feature_remodeling() -> None:
    from dataclasses import replace

    from five_axis_slicer.manufacturing.hardware_plausibility import (
        check_machine_plausibility,
        check_nozzle_plausibility,
        format_plausibility_prompt,
    )
    from five_axis_slicer.manufacturing.machine_catalog import (
        corexy_ac_profile,
        head_table_bc_profile,
        i3_ac_profile,
    )
    from five_axis_slicer.manufacturing.preset_catalog import (
        build_nozzle_envelope,
        machine_summary_tuple,
    )

    # Default built-in machines & standard nozzle must emit ZERO false-positive warnings.
    for prof in (corexy_ac_profile(), i3_ac_profile(), head_table_bc_profile()):
        arch, tx, ty, tz, diam, t_lo, t_hi, vel = machine_summary_tuple(prof)
        assert (
            check_machine_plausibility(
                architecture=arch,
                travel_x_mm=tx,
                travel_y_mm=ty,
                travel_z_mm=tz,
                table_diameter_mm=diam,
                tilt_min_deg=t_lo,
                tilt_max_deg=t_hi,
                max_speed_mm_s=vel,
                pivot_arm_mm=42.0,
            )
            == ()
        )
    assert check_nozzle_plausibility(orifice_mm=0.4, length_mm=12.5) == ()

    # Absurd machine & nozzle dimensions trigger explicit codes + exact Chinese prompt.
    m_issues = check_machine_plausibility(
        architecture="corexy_ac",
        travel_x_mm=900.0,
        travel_y_mm=250.0,
        travel_z_mm=250.0,
        table_diameter_mm=420.0,
        tilt_min_deg=-125.0,
        tilt_max_deg=125.0,
        max_speed_mm_s=500.0,
    )
    m_codes = {it.code for it in m_issues}
    assert {
        "table_exceeds_xy",
        "table_extreme_size",
        "travel_extreme_large",
        "extreme_aspect_ratio",
        "tilt_limit_extreme",
        "speed_extreme",
    }.issubset(m_codes)
    prompt_zh = format_plausibility_prompt(m_issues, "zh")
    assert "确认使用该尺寸吗" in prompt_zh
    assert "或许不切实际" in prompt_zh
    bc_issues = check_machine_plausibility(
        architecture="head_table_bc",
        travel_x_mm=300.0,
        travel_y_mm=300.0,
        travel_z_mm=280.0,
        table_diameter_mm=220.0,
        tilt_min_deg=-115.0,
        tilt_max_deg=115.0,
        pivot_arm_mm=130.0,
    )
    assert {"tilt_limit_extreme", "pivot_arm_extreme"}.issubset({it.code for it in bc_issues})
    assert "nozzle_too_long" in {
        it.code for it in check_nozzle_plausibility(orifice_mm=0.4, length_mm=75.0)
    }
    assert "nozzle_too_short" in {
        it.code for it in check_nozzle_plausibility(orifice_mm=0.4, length_mm=5.0)
    }

    # Unclamped feature remodeling beyond the former Ø290 mm table cap.
    noz_base = builtin_extra_nozzle_profiles()[1]
    noz_needle = replace(
        noz_base,
        resource_id="test.noz.needle55",
        length_mm=55.0,
        outer_profile_rz_mm=build_nozzle_envelope(0.4, 55.0),
    )
    mach = MachineOverlayRenderer()
    mach.enabled = True
    mach.configure_for_bounds(
        ((-40.0, -40.0, 0.0), (40.0, 40.0, 55.0)),
        noz_base,
        architecture="corexy_ac",
        table_diameter_mm=280.0,
        travel_xyz_mm=(340.0, 340.0, 320.0),
    )
    b280_tbl = mach.part_world_bounds("c_table")
    b280_cr = mach.part_world_bounds("a_cradle")
    mach.configure_for_bounds(
        ((-40.0, -40.0, 0.0), (40.0, 40.0, 55.0)),
        noz_needle,
        architecture="corexy_ac",
        table_diameter_mm=420.0,
        travel_xyz_mm=(650.0, 420.0, 480.0),
    )
    b420_tbl = mach.part_world_bounds("c_table")
    b420_cr = mach.part_world_bounds("a_cradle")
    b420_noz = mach.part_world_bounds("nozzle")
    assert b280_tbl and b280_cr and b420_tbl and b420_cr and b420_noz
    assert float(b420_tbl[1][0] - b420_tbl[0][0]) > 410.0
    assert float(b420_tbl[1][0] - b420_tbl[0][0]) > float(b280_tbl[1][0] - b280_tbl[0][0]) + 120.0
    assert float(b420_cr[1][0] - b420_cr[0][0]) > float(b280_cr[1][0] - b280_cr[0][0]) + 120.0
    assert float(b420_noz[1][2] - b420_noz[0][2]) > 54.0
    mach.set_pose((0.0, 0.0, 20.0), 90.0, 0.0)
    fb, tb = mach.part_world_bounds("frame"), mach.part_world_bounds("c_table")
    assert fb and tb and float(tb[0][2]) > float(fb[0][2]) + 20.0


