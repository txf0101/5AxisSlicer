"""Tests for multi-machine architectures, multi-firmware post-processing, and custom CAD import."""

from __future__ import annotations

import math
import struct
from pathlib import Path

import numpy as np
from PyQt5.QtWidgets import QApplication, QFormLayout, QLabel, QWidget

from five_axis_slicer.manufacturing.machine import builtin_machine_profiles
from five_axis_slicer.manufacturing.machine_catalog import (
    HardwareOutputConfig,
    corexy_ac_profile,
    head_table_bc_profile,
    i3_ac_profile,
    infer_machine_architecture,
)
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.opengl_machine import MachineOverlayRenderer
from five_axis_slicer.postprocessing.firmware_post import (
    build_sample_gcode_preview,
    transpile_gcode_for_hardware,
)
from five_axis_slicer.simulation.custom_machine_loader import (
    load_custom_machine_meshes,
    load_stl_triangles,
)
from five_axis_slicer.ux.step2_hardware_panel import (
    CustomMachineImportDialog,
    Step2FirmwareAndPreviewSection,
)

_CANONICAL_SAMPLE = "\n".join(
    [
        "; 5AxisSclicer paper-core AC offline review program",
        "G21 ; millimetres",
        "G90 ; absolute machine axes",
        "M83 ; relative extrusion",
        "G94 ; units per minute",
        "G92 E0 ; explicit extrusion origin",
        "G0 X0.000 Y0.000 Z5.000 A0.000 C0.000 F3600",
        "M106 S255",
        "G1 X10.000 Y0.000 Z1.000 A30.000 C45.000 E0.500000 F1800",
        "G1 X20.000 Y0.000 Z1.000 A30.000 C45.000 E0.250000 F1800",
        "M107",
        "M400",
        "M2",
    ]
)


def test_builtin_machine_profiles_preserve_default_and_include_all_architectures() -> None:
    profiles = builtin_machine_profiles()
    assert profiles[0].profile_id == own_ac_profile().profile_id
    ids = {p.profile_id for p in profiles}
    assert corexy_ac_profile().profile_id in ids
    assert i3_ac_profile().profile_id in ids
    assert head_table_bc_profile().profile_id in ids
    assert infer_machine_architecture(corexy_ac_profile()) == "corexy_ac"
    assert infer_machine_architecture(i3_ac_profile()) == "i3_ac"
    assert infer_machine_architecture(head_table_bc_profile()) == "head_table_bc"


def test_firmware_dialects_transform_gcode_distinctly() -> None:
    # 1. Klipper 5-axis
    klip_cfg = HardwareOutputConfig(firmware_key="klipper_5axis", pressure_advance=0.045)
    klip = transpile_gcode_for_hardware(_CANONICAL_SAMPLE, corexy_ac_profile(), klip_cfg)
    assert "SET_VELOCITY_LIMIT VELOCITY=180 ACCEL=3000" in klip
    assert "SET_PRESSURE_ADVANCE ADVANCE=0.0450" in klip
    assert "M106 S255" in klip
    assert "TURN_OFF_HEATERS" in klip

    # 2. RepRapFirmware / Duet 5-axis with U/V rotary axis letters
    rrf_cfg = HardwareOutputConfig(
        firmware_key="rrf_duet_5axis",
        rotary_word_1="U",
        rotary_word_2="V",
        pressure_advance=0.035,
    )
    rrf = transpile_gcode_for_hardware(_CANONICAL_SAMPLE, i3_ac_profile(), rrf_cfg)
    assert "M564 S1 H1" in rrf
    assert "M572 D0 S0.0350" in rrf
    assert "M106 P0 S1.00" in rrf
    assert "M106 P0 S0.00" in rrf
    assert "U30.0000 V45.0000" in rrf
    assert "G10 P0 S0 R0" in rrf

    # 3. Marlin 2.1+ 5-axis with M82 absolute extrusion accumulation
    marlin_cfg = HardwareOutputConfig(
        firmware_key="marlin_5axis",
        extrusion_mode="absolute",
        pressure_advance=0.06,
    )
    marlin = transpile_gcode_for_hardware(_CANONICAL_SAMPLE, corexy_ac_profile(), marlin_cfg)
    assert "M900 K0.0600" in marlin
    assert "M82 ; absolute extrusion" in marlin
    assert "E0.500000" in marlin
    assert "E0.750000" in marlin  # 0.50 + 0.25 cumulative!
    assert "M104 S0" in marlin and "M140 S0" in marlin

    # 4. Head-Table BC applies exact pivot-arm XYZ compensation (ΔX=L*sin(B), ΔZ=L*(cos(B)-1))
    bc_cfg = HardwareOutputConfig(firmware_key="klipper_5axis", head_pivot_arm_mm=40.0)
    bc_out = transpile_gcode_for_hardware(_CANONICAL_SAMPLE, head_table_bc_profile(), bc_cfg)
    b_rad = math.radians(30.0)
    expected_x = 10.0 + 40.0 * math.sin(b_rad)
    expected_z = 1.0 + 40.0 * (math.cos(b_rad) - 1.0)
    assert f"X{expected_x:.4f}" in bc_out
    assert f"Z{expected_z:.4f}" in bc_out
    assert "B30.0000 C45.0000" in bc_out

    # 5. Reference Own-AC stays unmodified for strict readback compatibility
    ref_cfg = HardwareOutputConfig(firmware_key="own_ac_reference")
    assert transpile_gcode_for_hardware(_CANONICAL_SAMPLE, own_ac_profile(), ref_cfg) == _CANONICAL_SAMPLE

    # Live sample preview reflects changes immediately
    preview = build_sample_gcode_preview(head_table_bc_profile(), rrf_cfg.with_firmware("rrf_duet_5axis"))
    assert "M572" in preview and "M106 P0 S1.00" in preview


def test_write_transpiled_gcode_streaming_matches_and_cancels(tmp_path) -> None:
    import pytest
    from five_axis_slicer.postprocessing.firmware_post import write_transpiled_gcode_streaming
    from five_axis_slicer.postprocessing.indexed_tube import GenerationCancelled

    big_lines = ["; header", "G21", "G90", "M83", "G94", "G92 E0"]
    for i in range(26_000):
        a = 0.0 if i < 13_000 else (i % 30) * 0.5
        big_lines.append(f"; PAC POINT {i + 1} p{i} deposition pla ch0")
        big_lines.append(f"G1 X{i * 0.01:.4f} Y0.0000 Z1.0000 A{a:.4f} C{(i % 360):.4f} E0.010000 F1800.0")
    big_lines.extend(["M400", "M2"])
    big_gcode = "\n".join(big_lines) + "\n"
    cfg = HardwareOutputConfig(firmware_key="klipper_5axis", normalize_5axis_feedrate=True)
    mach = corexy_ac_profile()
    expected = transpile_gcode_for_hardware(big_gcode, mach, cfg)

    events: list[tuple[int, str, str]] = []
    out_file = tmp_path / "streamed.gcode"
    write_transpiled_gcode_streaming(
        out_file, big_gcode, mach, cfg,
        progress_callback=lambda pct, st, dt: events.append((pct, st, dt)),
    )
    assert out_file.read_text(encoding="utf-8") == expected
    assert len(events) >= 3

    calls = [0]

    def _cancel_after_one() -> bool:
        calls[0] += 1
        return calls[0] >= 1

    with pytest.raises(GenerationCancelled):
        write_transpiled_gcode_streaming(tmp_path / "cancel.gcode", big_gcode, mach, cfg, cancelled=_cancel_after_one)


def test_machine_overlay_tcp_alignment_across_all_3_architectures() -> None:
    bounds = ((-25.0, -25.0, 0.0), (25.0, 25.0, 35.0))
    tcp_part = (11.5, -6.2, 19.3)
    for arch in ("corexy_ac", "i3_ac", "head_table_bc"):
        rig = MachineOverlayRenderer()
        rig.enabled = True
        rig.configure_for_bounds(bounds, architecture=arch, pivot_arm_mm=42.0)
        rig.set_pose(tcp_part, a_deg=28.0, c_deg=-52.0, alert=False)
        expected = (rig.workpiece_matrix @ np.array([*tcp_part, 1.0], dtype=np.float32))[:3]
        actual = np.array(rig.tcp_machine, dtype=np.float32)
        np.testing.assert_allclose(actual, expected, atol=1e-4)
        if arch == "i3_ac":
            # Moving Y bed sled must keep part TCP at machine Y = 0!
            assert abs(actual[1]) < 1e-4
        if arch == "head_table_bc":
            # Tilting head rotation matrix must tilt away from +Z.
            z_axis = rig._head_xf[:3, :3] @ np.array([0.0, 0.0, 1.0], dtype=np.float32)
            assert abs(float(z_axis[0]) - math.sin(math.radians(28.0))) < 1e-4


def test_stl_loader_binary_and_ascii_and_custom_dialog(tmp_path: Path) -> None:
    # Binary STL (1 triangle)
    bin_stl = tmp_path / "tri_bin.stl"
    header = b"test binary stl".ljust(80, b"\x00")
    tri_data = struct.pack(
        "<12fH",
        0.0, 0.0, 1.0,
        0.0, 0.0, 0.0,
        10.0, 0.0, 0.0,
        0.0, 10.0, 0.0,
        0,
    )
    bin_stl.write_bytes(header + struct.pack("<I", 1) + tri_data)
    arr_bin = load_stl_triangles(bin_stl)
    assert arr_bin.shape == (3, 9)
    np.testing.assert_allclose(arr_bin[:, 3:6], [[0.0, 0.0, 1.0]] * 3, atol=1e-5)

    # ASCII STL (1 triangle)
    asc_stl = tmp_path / "tri_asc.stl"
    asc_stl.write_text(
        "solid s\nfacet normal 0 0 1\nouter loop\n"
        "vertex 0 0 0\nvertex 0 5 0\nvertex 5 0 0\n"
        "endloop\nendfacet\nendsolid s\n",
        encoding="utf-8",
    )
    arr_asc = load_stl_triangles(asc_stl)
    assert arr_asc.shape == (3, 9)
    np.testing.assert_allclose(np.linalg.norm(arr_asc[:, 3:6], axis=1), 1.0, atol=1e-5)

    cfg = HardwareOutputConfig(custom_stl_links=(("nozzle", str(bin_stl)), ("c_table", str(asc_stl))))
    meshes, warns = load_custom_machine_meshes(cfg)
    assert set(meshes.keys()) == {"nozzle", "c_table"}
    assert warns == []

    rig = MachineOverlayRenderer()
    rig.enabled = True
    rig.configure_for_bounds(((-10.0, -10.0, 0.0), (10.0, 10.0, 15.0)), custom_meshes=meshes)
    assert rig._parts["nozzle"].count == 3

    app = QApplication.instance() or QApplication([])
    dlg = CustomMachineImportDialog(None, cfg, language="en")
    try:
        assert dlg._stl_edits["nozzle"].text() == str(bin_stl)
        dlg._commit()
        assert dlg.result_config is not None
        assert dlg.result_config.has_custom_cad
    finally:
        dlg.close()
        app.processEvents()


def test_hardware_config_json_roundtrip() -> None:
    orig = HardwareOutputConfig(
        firmware_key="rrf_duet_5axis",
        rotary_word_1="U",
        rotary_word_2="V",
        extrusion_mode="absolute",
        pressure_advance=0.055,
        head_pivot_arm_mm=48.0,
        custom_step_path="C:/mach.step",
        custom_step_link_map=(("body_1", "a_cradle"),),
        custom_stl_links=(("nozzle", "C:/noz.stl"),),
    )
    restored = HardwareOutputConfig.from_json(orig.to_json())
    assert restored == orig


def test_step2_gcode_preview_win2000_style_and_no_redundant_summary() -> None:
    app = QApplication.instance() or QApplication([])
    robot = next(
        p for p in builtin_machine_profiles() if infer_machine_architecture(p) == "robotic_arm_6axis"
    )
    machines = [head_table_bc_profile(), robot]
    active = [machines[0]]
    parent = QWidget()
    form = QFormLayout(parent)
    section = Step2FirmwareAndPreviewSection(
        parent,
        form,
        on_change=lambda: None,
        active_machine_fn=lambda: active[0],
    )
    try:
        assert not hasattr(section, "arch_summary")
        assert section.preview_card.findChildren(QLabel) == []

        style = section.preview_text.styleSheet()
        assert "#FFFFFF" in style
        assert "#111418" in style
        assert "border-top: 2px solid #7C828A" in style
        assert "border-radius: 0px" in style
        assert "#1E242B" not in style

        for machine in machines:
            active[0] = machine
            section.refresh_preview()
            assert "FIRMWARE_DIALECT" in section.preview_text.toPlainText()
    finally:
        section.machine_preview_card.deleteLater()
        section.preview_card.deleteLater()
        parent.close()
        app.processEvents()


def test_end_of_print_safe_separation_and_homing_for_all_architectures() -> None:
    import pytest
    from five_axis_slicer.manufacturing.machine_catalog import robotic_arm_6axis_profile

    sample = "\n".join(
        [
            "; TOOL_LENGTH_MM 12.5000",
            "G21",
            "G90",
            "M83",
            "G94",
            "G92 E0",
            "G1 X25.000 Y10.000 Z40.000 A35.000 C120.000 E1.200000 F1800",
            "G1 X20.000 Y0.000 Z15.000 A20.000 C90.000 E1.000000 F1800",
            "M400",
            "M2",
        ]
    )

    cases = [
        (corexy_ac_profile(), HardwareOutputConfig(firmware_key="klipper_5axis"), "A0.0000 C0.0000"),
        (
            i3_ac_profile(),
            HardwareOutputConfig(firmware_key="rrf_duet_5axis", rotary_word_1="U", rotary_word_2="V"),
            "U0.0000 V0.0000",
        ),
        (
            corexy_ac_profile(),
            HardwareOutputConfig(firmware_key="marlin_5axis", extrusion_mode="absolute"),
            "A0.0000 C0.0000",
        ),
        (
            head_table_bc_profile(),
            HardwareOutputConfig(firmware_key="klipper_5axis", head_pivot_arm_mm=40.0),
            "B0.0000 C0.0000",
        ),
    ]
    for mach, cfg, rotary_home in cases:
        out = transpile_gcode_for_hardware(sample, mach, cfg)
        lines = out.splitlines()
        i_ret = next(i for i, ln in enumerate(lines) if "end-of-print retract" in ln)
        i_sep = next(i for i, ln in enumerate(lines) if "safe vertical separation above part" in ln)
        i_rot = next(i for i, ln in enumerate(lines) if "home rotary axes at safe clearance" in ln)
        i_xy = next(i for i, ln in enumerate(lines) if "park nozzle at XY home" in ln)
        assert i_ret < i_sep < i_rot < i_xy
        assert rotary_home in lines[i_rot]
        assert "X0.0000 Y0.0000" in lines[i_xy]
        z_token = next(tok for tok in lines[i_sep].split() if tok.startswith("Z"))
        assert float(z_token[1:]) >= 75.0
        if cfg.extrusion_mode == "absolute":
            e_token = next(tok for tok in lines[i_ret].split() if tok.startswith("E"))
            assert float(e_token[1:]) == pytest.approx(0.7, abs=1e-4)

    robot_out = transpile_gcode_for_hardware(
        sample, robotic_arm_6axis_profile(), HardwareOutputConfig(firmware_key="robot_6axis_am")
    )
    rlines = robot_out.splitlines()
    i_ret = next(i for i, ln in enumerate(rlines) if "end-of-print retract" in ln)
    i_sep = next(i for i, ln in enumerate(rlines) if "safe separation above part" in ln)
    i_home = next(i for i, ln in enumerate(rlines) if "home robot arm above pedestal" in ln)
    i_wait = next(i for i, ln in enumerate(rlines) if ln.strip() == "M400")
    assert i_ret < i_sep < i_home < i_wait
    assert "A0.000 B0.000 C0.000" in rlines[i_sep]
    assert "X0.0000 Y0.0000" in rlines[i_home] and "A0.000 B0.000 C0.000" in rlines[i_home]
    assert "JOINTS_DEG" in rlines[i_sep] and "JOINTS_DEG" in rlines[i_home]
