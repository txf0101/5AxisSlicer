"""Regression tests for multi-architecture kinematics, 3D rigs, transpiler, and CSS G94."""

from __future__ import annotations

import math

import numpy as np

from five_axis_slicer.kinematics.bowing_subdivision import compute_midpoint_bowing_error_mm
from five_axis_slicer.kinematics.general_5axis import solve_general_5axis_trajectory
from five_axis_slicer.kinematics.viterbi_ik import solve_viterbi_njoint
from five_axis_slicer.manufacturing.machine_catalog import (
    HardwareOutputConfig,
    corexy_ac_profile,
    head_table_bc_profile,
    i3_ac_profile,
    robotic_arm_6axis_profile,
)
from five_axis_slicer.manufacturing.preview_multi_arch import reconstruct_multi_arch_motion
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from five_axis_slicer.opengl_machine import MachineOverlayRenderer
from five_axis_slicer.postprocessing.arch_transpiler import (
    canonical_ac_down_wp,
    sniff_source_metadata,
)
from five_axis_slicer.postprocessing.firmware_post import transpile_gcode_for_hardware


class _MotionPair:
    def __init__(self, sp, ep, sa, ea, tf):
        self.sp, self.ep, self.sa, self.ea, self.tf = sp, ep, sa, ea, tf


def _make_sample_toolpath(pts: list[tuple[tuple[float, float, float], tuple[float, float, float]]]) -> GeneratedToolpath:
    tp_pts = tuple(
        ToolpathPoint(
            point_id=f"p{i}",
            position=pos,
            tangent=(1.0, 0.0, 0.0),
            nozzle_axis=axis,
            operation_id="op-test",
            layer_id="l0",
            stage_id="matrix",
            region_id="r0",
            point_type="deposition",
            extrusion_role="perimeter",
            feedrate_mm_min=1800.0,
            bead_width_mm=0.45,
            layer_height_mm=0.2,
            material_volume_mm3=0.08,
        )
        for i, (pos, axis) in enumerate(pts)
    )
    return GeneratedToolpath.create_trusted("tp-test", "op-test", "build", tp_pts, ())


def test_bc_pivot_arm_ik_fk_readback_roundtrip() -> None:
    for arm in (42.0, 65.0):
        profile = head_table_bc_profile(pivot_arm_mm=arm)
        down = (-math.sin(math.radians(25.0)), 0.0, -math.cos(math.radians(25.0)))
        tp = _make_sample_toolpath([((12.0, -8.0, 20.0), down)])
        traj = solve_general_5axis_trajectory(tp, profile, tool_length_mm=12.5)
        j = traj.samples[0].joint_positions
        recon = reconstruct_multi_arch_motion(
            (j["X"], j["Y"], j["Z"]),
            (j["X"], j["Y"], j["Z"]),
            {"B": math.degrees(j["B"]), "C": math.degrees(j["C"])},
            {"B": math.degrees(j["B"]), "C": math.degrees(j["C"])},
            "arch.head_table_bc.v1",
            12.5,
            _MotionPair,
            pivot_arm_mm=arm,
        )
        assert np.allclose(recon.sp, (12.0, -8.0, 20.0), atol=1e-4)
        assert np.allclose(recon.sa, down, atol=1e-4)


def test_sniff_machine_profile_and_no_double_bc_offset() -> None:
    src = (
        "; MACHINE_PROFILE head_table_bc\n"
        "; PIVOT_ARM_MM 42.0000\n"
        "; TOOL_LENGTH_MM 12.5000\n"
        "G21\nG90\nM83\n"
        "G1 X25.0000 Y0.0000 Z15.0000 B30.0000 C0.0000 F1800.0\n"
    )
    meta = sniff_source_metadata(src)
    assert meta.src_arch == "head_table_bc"
    assert math.isclose(meta.pivot_arm_mm or 0.0, 42.0, rel_tol=1e-6)
    out = transpile_gcode_for_hardware(
        src,
        head_table_bc_profile(42.0),
        HardwareOutputConfig(firmware_key="klipper_5axis", head_pivot_arm_mm=42.0),
    )
    assert "X25.0000" in out


def test_canonical_ac_down_and_robot_rig_alignment() -> None:
    tilt_deg, az_deg = 30.0, 40.0
    down_expected = canonical_ac_down_wp(math.radians(tilt_deg), math.radians(az_deg))
    overlay = MachineOverlayRenderer()
    overlay.enabled = True
    overlay.configure_for_bounds(
        ((-20.0, -20.0, -5.0), (20.0, 20.0, 60.0)),
        architecture="robotic_arm_6axis",
        machine_profile=robotic_arm_6axis_profile(base_x_mm=-600.0, l2_mm=500.0, d4_mm=480.0),
    )
    overlay.set_pose((0.0, 0.0, 40.0), tilt_deg, az_deg, b_deg=None)
    assert overlay.bounding_radius() > 800.0
    nozzle_down = -overlay.link_transform("nozzle")[:3, 2]
    assert np.allclose(nozzle_down, down_expected, atol=1e-3)


def test_rig_table_radius_and_pivot_z_never_corrupted_by_bounds() -> None:
    overlay = MachineOverlayRenderer()
    overlay.enabled = True
    overlay.configure_for_bounds(
        ((-15.0, -15.0, -12.0), (15.0, 15.0, 50.0)),
        architecture="corexy_ac",
        machine_profile=corexy_ac_profile(),
    )
    assert overlay._table_radius >= 90.0
    assert overlay._pivot_z == 0.0


def test_viterbi_and_bowing_error_and_g94_css_no_clamp() -> None:
    # Viterbi avoids unnecessary branch flip between step 0 and step 1.
    chosen = solve_viterbi_njoint(
        [
            [(0.1, 0.0), (-0.1, math.pi)],
            [(0.15, 0.05), (-0.15, math.pi + 0.05)],
        ],
        branch_tags_seq=[[0, 1], [0, 1]],
    )
    assert chosen[0] == chosen[1]

    ac_prof = i3_ac_profile()
    bow_err = compute_midpoint_bowing_error_mm(
        ac_prof,
        {"X": 20.0, "Y": 0.0, "Z": 12.5, "A": 0.0, "C": 0.0},
        {"X": 0.0, "Y": 20.0, "Z": 12.5, "A": 0.0, "C": math.radians(90.0)},
        (20.0, 0.0, 0.0),
        (20.0, 0.0, 0.0),
        12.5,
    )
    assert bow_err > 1.0

    # Pure rotary / large-rotation G94 move must emit calibrated feedrate without 4x clamp.
    src = (
        "; MACHINE_ARCHITECTURE corexy_ac\n"
        "; TOOL_LENGTH_MM 12.5000\n"
        "G21\nG90\nM83\n"
        "G1 X10.0 Y0.0 Z20.0 A0.0 C0.0 F1800.0\n"
        "G1 X10.0 Y0.0 Z20.0 A0.0 C90.0 E0.1 F1800.0\n"
    )
    out = transpile_gcode_for_hardware(
        src,
        corexy_ac_profile(),
        HardwareOutputConfig(firmware_key="klipper_5axis", normalize_5axis_feedrate=True),
    )
    assert "G93" not in out
    assert "C90" in out
