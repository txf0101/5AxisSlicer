"""Regression tests for multi-arch G-code header parsing, coordinate reconstruction,
Step 5 auto-configuration on import, and 6-axis robot pure-E prime export.
"""

from __future__ import annotations

import math
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt5.QtWidgets import QApplication

from five_axis_slicer.gcode_preview import load_gcode
from five_axis_slicer.gcode_preview_profile import read_gcode_header_metadata
from five_axis_slicer.manufacturing.machine_catalog import (
    HardwareOutputConfig,
    robotic_arm_6axis_profile,
)
from five_axis_slicer.postprocessing.firmware_post import transpile_gcode_for_hardware
from five_axis_slicer.ux.step5_repair_panel import run_step5_gcode_import_async
from five_axis_slicer.ux.step5_simulation_page import Step5SimulationPage


def _rot_x(p: tuple[float, float, float], deg: float) -> tuple[float, float, float]:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return (p[0], c * p[1] - s * p[2], s * p[1] + c * p[2])


def _rot_z(p: tuple[float, float, float], deg: float) -> tuple[float, float, float]:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return (c * p[0] - s * p[1], s * p[0] + c * p[1], p[2])


def test_corexy_ac_header_reconstructs_workpiece_coords_without_offset(tmp_path: Path) -> None:
    tool_len = 12.5
    wp_tilted = (8.0, -5.0, 6.0)
    mach_tilted = _rot_x(_rot_z(wp_tilted, 45.0), 30.0)
    mx, my, mz = mach_tilted[0], mach_tilted[1], mach_tilted[2] + tool_len

    path = tmp_path / "fan_corexy.gcode"
    path.write_text(
        "\n".join(
            [
                "; FIRMWARE_DIALECT klipper_5axis",
                "; MACHINE_ARCHITECTURE corexy_ac",
                "; ROTARY_AXES A(+1), C(+1)",
                f"; TOOL_LENGTH_MM {tool_len:.4f}",
                "; PIVOT_ARM_MM 30.0000",
                "G21",
                "G90",
                "M83",
                "G0 X-17.3000 Y0.0000 Z12.7000 A0.0 C0.0 F3000",
                f"G1 X{mx:.4f} Y{my:.4f} Z{mz:.4f} A30.0 C45.0 E0.5 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    preview = load_gcode(path)
    assert preview.coordinate_transform == "corexy_ac_inverse"
    assert preview.validation_issues == ()
    assert preview.tool_length_mm == pytest.approx(tool_len, abs=1e-4)

    segs = preview.segments or preview.timeline
    assert len(segs) >= 2
    assert segs[0].end[2] == pytest.approx(0.2, abs=1e-3)
    assert segs[1].end[0] == pytest.approx(wp_tilted[0], abs=1e-2)
    assert segs[1].end[1] == pytest.approx(wp_tilted[1], abs=1e-2)
    assert segs[1].end[2] == pytest.approx(wp_tilted[2], abs=1e-2)


def test_robot_6axis_header_keeps_workpiece_tcp_unshifted(tmp_path: Path) -> None:
    path = tmp_path / "blisk_robot.gcode"
    path.write_text(
        "\n".join(
            [
                "; FIRMWARE_DIALECT robot_6axis_am",
                "; MACHINE_ARCHITECTURE robotic_arm_6axis",
                "; ROTARY_AXES A(+1), C(+1)",
                "; TOOL_LENGTH_MM 12.5000",
                "G21",
                "G90",
                "M83",
                "G0 X-14.8000 Y0.0000 Z0.2000 A0.0 B0.0 C0.0 F3000",
                "G1 X-12.0000 Y3.0000 Z0.2000 A0.0 B0.0 C0.0 E0.2 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    preview = load_gcode(path)
    assert preview.coordinate_transform == "robot_6axis_tcp_rpy"
    assert preview.validation_issues == ()
    segs = preview.segments or preview.timeline
    assert segs[0].end[2] == pytest.approx(0.2, abs=1e-3)
    assert segs[1].end[0] == pytest.approx(-12.0, abs=1e-3)


def test_step5_import_auto_configures_hardware_from_header_comments(tmp_path: Path) -> None:
    app = QApplication.instance() or QApplication([])
    fan_gcode = tmp_path / "fan_klipper.gcode"
    fan_gcode.write_text(
        "\n".join(
            [
                "; FIRMWARE_DIALECT klipper_5axis",
                "; MACHINE_ARCHITECTURE corexy_ac",
                "; ROTARY_AXES A(+1), C(+1)",
                "; TOOL_LENGTH_MM 18.5000",
                "; PIVOT_ARM_MM 45.0000",
                "G21",
                "G90",
                "M83",
                "G0 X-10.0 Y0.0 Z18.7 A0.0 C0.0 F3000",
                "G1 X10.0 Y0.0 Z18.7 A0.0 C0.0 E0.3 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    meta = read_gcode_header_metadata(fan_gcode)
    assert meta.architecture == "corexy_ac"
    assert meta.firmware_dialect == "klipper_5axis"
    assert meta.tool_length_mm == pytest.approx(18.5)
    assert meta.pivot_arm_mm == pytest.approx(45.0)
    assert meta.rotary_word_1 == "A"
    assert meta.rotary_sign_1 == pytest.approx(1.0)

    robot_gcode = tmp_path / "robot_job.gcode"
    robot_gcode.write_text(
        "\n".join(
            [
                "; FIRMWARE_DIALECT robot_6axis_am",
                "; MACHINE_ARCHITECTURE robotic_arm_6axis",
                "; ROTARY_AXES A(+1), C(+1)",
                "; TOOL_LENGTH_MM 14.0000",
                "G21",
                "G90",
                "M83",
                "G0 X-14.8 Y0.0 Z0.2 A0.0 B0.0 C0.0 F3000",
                "G1 X-12.0 Y2.0 Z0.2 A0.0 B0.0 C0.0 E0.3 F1200",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    page = Step5SimulationPage()
    page.set_language("zh")
    page._machine_profile = robotic_arm_6axis_profile()
    page._hardware_config = HardwareOutputConfig(firmware_key="robot_6axis_am")
    try:
        # Importing corexy_ac file while Step 5 is on robotic_arm_6axis switches cleanly.
        run_step5_gcode_import_async(page, fan_gcode)
        page.shutdown(timeout_ms=2000)
        app.processEvents()
        assert page._architecture == "corexy_ac"
        assert page._hardware_config.firmware_key == "klipper_5axis"
        assert page._hardware_config.head_pivot_arm_mm == pytest.approx(45.0)
        assert page._nozzle_profile is not None
        assert page._nozzle_profile.length_mm == pytest.approx(18.5)

        # Importing robotic_arm_6axis file switches right back.
        run_step5_gcode_import_async(page, robot_gcode)
        page.shutdown(timeout_ms=2000)
        app.processEvents()
        assert page._architecture == "robotic_arm_6axis"
        assert page._hardware_config.firmware_key == "robot_6axis_am"
        assert page._nozzle_profile.length_mm == pytest.approx(14.0)
    finally:
        page.shutdown()
        page.close()
        app.processEvents()


def test_robot_6axis_firmware_post_preserves_pure_e_prime_without_fk_jump() -> None:
    src = "\n".join(
        [
            "; MACHINE_ARCHITECTURE robotic_arm_6axis",
            "; TOOL_LENGTH_MM 12.5000",
            "G21",
            "G90",
            "M83",
            "G1 X0.0 Y0.0 Z0.0 U0.0 V57.2 W25.6 A0.0 B-82.8 C0.0 F3000.0",
            "G1 E1.000000 F1200.0 ; prime",
        ]
    )
    out = transpile_gcode_for_hardware(
        src,
        robotic_arm_6axis_profile(),
        HardwareOutputConfig(firmware_key="robot_6axis_am"),
    )
    prime_lines = [ln for ln in out.splitlines() if "E1.000000" in ln]
    assert len(prime_lines) == 1
    assert "X" not in prime_lines[0]
    assert "Y" not in prime_lines[0]
    assert "Z" not in prime_lines[0]
    assert "B" not in prime_lines[0]
    assert "prime" in prime_lines[0]
