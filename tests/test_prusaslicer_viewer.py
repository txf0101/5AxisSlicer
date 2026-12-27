"""Tests for the PrusaSlicer / Bambu Studio GCodeViewer GPU renderer and SlicingResultHUD."""

from __future__ import annotations

import math

import numpy as np
import pytest
from PyQt5.QtWidgets import QApplication

from five_axis_slicer._native_accel import native_build_prusaslicer_buffers
from five_axis_slicer.gcode_preview import ROLE_NAMES, parse_gcode_lines
from five_axis_slicer.opengl_prusaslicer import (
    COLOR_SCHEME_KEYS,
    PrusaSlicerGpuRenderer,
    _build_python_fallback,
    _extract_preview_arrays,
)
from five_axis_slicer.opengl_viewer import OPENGL_AVAILABLE, OpenGLModelViewer
from five_axis_slicer.ux.slicing_result_hud import format_duration_compact


def _sample_multi_role_gcode() -> list[str]:
    lines = ["G21", "G90", "M83", "G92 E0"]
    for layer in range(4):
        z = (layer + 1) * 0.25
        lines.extend([";LAYER_CHANGE", f";Z:{z:.3f}", ";HEIGHT:0.25", f";LAYER:{layer}"])
        lines.append(";TYPE:Outer wall")
        lines.append(";WIDTH:0.45")
        lines.append(f"G0 X10.000 Y0.000 Z{z:.3f} F6000")
        lines.append("G1 E0.600 F2400")
        for i in range(1, 13):
            ang = 2.0 * math.pi * i / 12.0
            lines.append(f"G1 X{10.0 * math.cos(ang):.3f} Y{10.0 * math.sin(ang):.3f} Z{z:.3f} E0.200 F2400")
        lines.append(";TYPE:Inner wall")
        lines.append(";WIDTH:0.42")
        lines.append(f"G0 X8.500 Y0.000 Z{z:.3f} F6000")
        for i in range(1, 13):
            ang = 2.0 * math.pi * i / 12.0
            lines.append(f"G1 X{8.5 * math.cos(ang):.3f} Y{8.5 * math.sin(ang):.3f} Z{z:.3f} E0.180 F3000")
        lines.append(";TYPE:Sparse infill" if layer < 3 else ";TYPE:Top surface")
        lines.append(";WIDTH:0.44")
        lines.append(f"G0 X-5.000 Y-5.000 Z{z:.3f} F6000")
        lines.append(f"G1 X5.000 Y-5.000 Z{z:.3f} E0.400 F4200")
        lines.append(f"G1 X5.000 Y5.000 Z{z:.3f} E0.400 F4200")
        lines.append("G1 E-0.600 F2400")
    return lines


def test_native_prusaslicer_buffer_packing_and_fallback_parity() -> None:
    preview = parse_gcode_lines(_sample_multi_role_gcode())
    arrs = _extract_preview_arrays(preview)
    native = native_build_prusaslicer_buffers(
        arrs["starts"], arrs["ends"], arrs["layers"], arrs["steps"],
        arrs["moves"], arrs["roles"], arrs["feeds"], arrs["delta_es"],
        arrs["widths"], arrs["heights"], arrs["axes"], arrs["spatial"],
        requested_sides=6,
    )
    fallback = _build_python_fallback(arrs)
    assert native is not None
    assert int(native["sides"]) == 6
    assert int(native["extrude_count"]) == int(fallback["extrude_count"])
    assert int(native["extrude_count"]) == 104

    # Per-role segment counts and lengths must match between C++17 packer and NumPy fallback.
    np.testing.assert_array_equal(native["role_counts"], fallback["role_counts"])
    np.testing.assert_allclose(native["role_length_mm"], fallback["role_length_mm"], rtol=1e-4, atol=1e-3)

    # Solid 6-sided volumetric bead buffers must be populated and bucketed by role.
    assert native["solid_verts"].shape == (104 * 12, 13)
    assert native["solid_indices"].shape == (104 * 36,)
    total_bucket_indices = int(np.sum(native["solid_role_ranges"][:, 1]))
    assert total_bucket_indices == int(native["solid_indices"].size)

    # Special moves (travel/retract/prime/seam) must be populated.
    assert int(native["special_counts"][0]) > 0  # travel
    assert int(native["special_counts"][1]) > 0  # retract
    assert int(native["special_counts"][2]) > 0  # prime
    assert int(native["special_counts"][4]) > 0  # seam

    # Renderer stats sanity check.
    renderer = PrusaSlicerGpuRenderer()
    stats = renderer.load_preview(preview)
    assert stats.extrude_count == 104
    assert stats.layer_min == 0
    assert stats.layer_max == 3
    assert stats.total_time_s > 0.0
    assert stats.total_filament_g > 0.0
    role_keys = {row.role_key for row in stats.role_rows}
    assert {"external_perimeter", "perimeter", "internal_infill", "top_solid_infill"}.issubset(role_keys)
    assert all(k in stats.scalar_ranges for k in ("speed", "height", "width", "flow"))


def test_format_duration_compact() -> None:
    assert format_duration_compact(0.0) == "0s"
    assert format_duration_compact(0.4) == "<1s"
    assert format_duration_compact(47.0) == "47s"
    assert format_duration_compact(206.0) == "3m26s"
    assert format_duration_compact(4320.0) == "1h12m"


@pytest.mark.skipif(not OPENGL_AVAILABLE, reason="PyOpenGL not available")
def test_opengl_viewer_prusaslicer_no_scatter_dots_and_hud_controls() -> None:
    app = QApplication.instance() or QApplication([])
    viewer = OpenGLModelViewer()
    try:
        viewer.resize(960, 620)
        viewer.show()
        app.processEvents()

        preview = parse_gcode_lines(_sample_multi_role_gcode())
        viewer.load_gcode_preview(preview)
        viewer.set_quality_mode("interactive")
        app.processEvents()

        assert viewer._prusa.has_data
        assert viewer._prusa.has_solid_mesh
        assert viewer._slicing_hud is not None
        hud = viewer._slicing_hud
        assert hud.isVisible()

        # Orbiting must keep full continuous solid beads — NEVER drop segments into scattered dots.
        viewer._view_interaction_started()
        assert viewer.path_render_mode == "opengl_solid"
        assert viewer.drawn_path_segment_count == viewer.visible_path_segment_count == 104
        viewer._finish_interaction_preview()

        # Switching color schemes updates GPU uniform state with 0 rebuilds and toggles colorbar.
        for key in COLOR_SCHEME_KEYS:
            idx = hud.scheme_combo.findData(key)
            assert idx >= 0
            hud.scheme_combo.setCurrentIndex(idx)
            assert viewer._prusa.color_scheme == key
            assert hud._colorbar.isVisible() == (key in {"speed", "height", "width", "flow"})

        # Toggling a role checkbox updates preview_settings.visible_roles immediately.
        assert "external_perimeter" in hud._role_checks
        hud._role_checks["external_perimeter"].setChecked(False)
        assert "external_perimeter" not in viewer.preview_settings.visible_roles
        hud._role_checks["external_perimeter"].setChecked(True)
        assert "external_perimeter" in viewer.preview_settings.visible_roles

        # Toggling special moves (travel / seam) updates viewer state immediately.
        hud._special_checks["travel"].setChecked(True)
        assert viewer.preview_settings.show_travel is True
        hud._special_checks["seam"].setChecked(True)
        assert viewer._prusa.special_visible["seam"] is True

        # Default section cut is true geometric Z-plane cut; Deposition Order (layer_seq) filters 5-axis layers.
        assert not hasattr(hud, "solid_toggle_btn")
        assert hud.cut_mode_combo.currentData() == "z_plane"
        hud.layer_slider.setValue(500)
        assert abs(viewer._prusa.section_cut_fraction - 0.5) < 1e-3

        for cut_key in ("x_plane", "y_plane", "cyl_r", "cyl_theta", "sphere_rho", "layer_seq"):
            idx = hud.cut_mode_combo.findData(cut_key)
            assert idx >= 0
            hud.cut_mode_combo.setCurrentIndex(idx)
            assert viewer._prusa.section_cut_mode == cut_key
            if cut_key == "layer_seq":
                hud.layer_slider.setValue(1)
                assert viewer.preview_settings.layer_max == 1
            else:
                hud.layer_slider.setValue(500)
                assert abs(viewer._prusa.section_cut_fraction - 0.5) < 1e-3

        # Quality mode switching still works via viewer.set_quality_mode().
        viewer.set_quality_mode("paper")
        assert viewer.path_render_mode == "opengl_paper_full_timeline"
        viewer.set_quality_mode("interactive")
        assert viewer.path_render_mode == "opengl_solid"

        # Collapse / expand and language switch work cleanly.
        hud.collapse_btn.click()
        assert not hud._body.isVisible()
        hud.collapse_btn.click()
        assert hud._body.isVisible()
        hud.set_language("en")
        assert hud.title_label.text() == "Slicing Result"

        # Clearing preview hides HUD and releases packed data.
        viewer.clear_gcode_preview()
        assert not viewer._prusa.has_data
        assert not hud.isVisible()
        assert len(ROLE_NAMES) == 14
    finally:
        viewer.close()
        app.processEvents()


@pytest.mark.skipif(not OPENGL_AVAILABLE, reason="PyOpenGL not available")
def test_step5_handoff_syncs_active_workbench_slice_into_result_page() -> None:
    from types import SimpleNamespace

    from five_axis_slicer.result_preview import ResultPreviewPage
    from five_axis_slicer.ux.step5_handoff import sync_step5_from_workbench

    app = QApplication.instance() or QApplication([])
    result_page = ResultPreviewPage(viewer_factory=OpenGLModelViewer)
    try:
        result_page.resize(1100, 700)
        result_page.show()
        app.processEvents()

        gcode_lines = _sample_multi_role_gcode()
        gcode_text = "\n".join(gcode_lines)
        preview = parse_gcode_lines(gcode_lines)

        class _FakeController:
            operations = [SimpleNamespace(operation_id="freeform_op_1")]

            def product_result(self, op_id: str):
                return SimpleNamespace(gcode=gcode_text) if op_id == "freeform_op_1" else None

            def product_state(self, op_id: str):
                return SimpleNamespace(status="ready") if op_id == "freeform_op_1" else None

        fake_freeform_page = SimpleNamespace(
            controller=_FakeController(),
            viewer=SimpleNamespace(gcode_preview=preview),
            _selected_operation=lambda: SimpleNamespace(operation_id="freeform_op_1"),
        )
        exported: list[bool] = []
        fake_window = SimpleNamespace(
            language="zh",
            model=None,
            current_workbench_key="freeform",
            freeform_page=fake_freeform_page,
            result_page=result_page,
            slice_progress_hud=None,
        )

        # First entry into Step 5 must populate the viewer, source index, statistics, and export button.
        assert sync_step5_from_workbench(fake_window, on_export=lambda: exported.append(True)) is True
        app.processEvents()
        assert result_page._preview is preview
        assert result_page.source_index is not None
        assert result_page.viewer._prusa.has_data
        assert result_page.viewer.drawn_path_segment_count == 104
        assert result_page.state.active_gcode_path is not None
        assert result_page.state.active_gcode_path.exists()
        export_btn = getattr(result_page, "_step5_export_btn", None)
        assert export_btn is not None
        assert export_btn.isVisible()
        export_btn.click()
        assert exported == [True]

        # Re-entering Step 5 with unchanged slice must be a 0-ms no-op.
        assert sync_step5_from_workbench(fake_window, on_export=lambda: exported.append(True)) is False
    finally:
        result_page.shutdown()
        result_page.close()
        app.processEvents()


def test_native_dual_lod_orbit_buffers_for_large_curved_path() -> None:
    n = 260_000
    idx = np.arange(n, dtype=np.float32)
    layer_i = (idx // 520).astype(np.int32)
    phi = (idx % 520).astype(np.float32) * (2.0 * math.pi / 520.0)
    r = 12.0 + 25.0 * np.abs(np.sin(1.5 * phi)) + 1.5 * np.sin(phi * 28.0)
    starts = np.column_stack((r * np.cos(phi), r * np.sin(phi), layer_i * 0.22)).astype(np.float32)
    ends = np.roll(starts, -1, axis=0)
    same = np.roll(layer_i, -1) == layer_i
    ends[~same] = starts[~same] + np.array([0.05, 0.0, 0.0], dtype=np.float32)
    axes = np.tile(np.array([0.0, 0.0, 1.0], dtype=np.float32), (n, 1))
    packed = native_build_prusaslicer_buffers(
        starts, ends, layer_i, np.arange(n, dtype=np.int32),
        np.full(n, 5, dtype=np.uint8), np.zeros(n, dtype=np.uint8),
        np.full(n, 2400.0, dtype=np.float32), np.full(n, 0.04, dtype=np.float32),
        np.full(n, 0.45, dtype=np.float32), np.full(n, 0.22, dtype=np.float32),
        axes, np.ones(n, dtype=np.uint8), requested_sides=6,
    )
    assert packed is not None
    assert "orbit_solid_verts" in packed
    assert "orbit_solid_indices" in packed
    assert "orbit_solid_role_ranges" in packed
    lod0_idx = int(packed["solid_indices"].size)
    lod1_idx = int(packed["orbit_solid_indices"].size)
    assert lod1_idx > 0
    assert lod1_idx < lod0_idx
    assert lod1_idx <= 150_000 * 24
    assert int(np.sum(packed["orbit_solid_role_ranges"][:, 1])) == lod1_idx


@pytest.mark.skipif(not OPENGL_AVAILABLE, reason="PyOpenGL not available")
def test_interactive_zoom_and_orbit_avoid_progress_state_and_rebuilds(monkeypatch: pytest.MonkeyPatch) -> None:
    from PyQt5.QtCore import QPoint

    from five_axis_slicer.opengl_prusaslicer import draw_viewer_path_layer

    app = QApplication.instance() or QApplication([])
    viewer = OpenGLModelViewer()
    try:
        viewer.resize(640, 480)
        viewer.show()
        app.processEvents()
        viewer.load_gcode_preview(parse_gcode_lines(_sample_multi_role_gcode()))
        viewer.set_quality_mode("interactive")
        app.processEvents()

        # Orbit start/finish and zoom must NOT invoke representative_path_segment or refresh_path_preview.
        monkeypatch.setattr(
            viewer,
            "refresh_path_preview",
            lambda: (_ for _ in ()).throw(AssertionError("must not rebuild during orbit")),
        )
        viewer._view_interaction_started()
        assert viewer._interaction_preview is True
        viewer._finish_interaction_preview()
        assert viewer._interaction_preview is False

        viewer._view_zoom(1.12, QPoint(320, 240))
        assert viewer._interaction_preview is True

        # draw_viewer_path_layer must not call viewer.progress_state() when show_upcoming=True.
        monkeypatch.setattr(
            viewer,
            "progress_state",
            lambda: (_ for _ in ()).throw(AssertionError("must not call progress_state per frame")),
        )
        monkeypatch.setattr(viewer._prusa, "draw", lambda *_a, **_kw: 1)
        monkeypatch.setattr(viewer._prusa.machine, "draw", lambda *_a, **_kw: 0)
        monkeypatch.setattr(viewer, "_set_shader_mvp", lambda *_a, **_kw: None)
        viewer.preview_settings.show_upcoming = True
        draw_viewer_path_layer(viewer, np.eye(4, dtype=np.float32), 1.0)
    finally:
        viewer.close()
        app.processEvents()
