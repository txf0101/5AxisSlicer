"""Verification tests for rebuilt head_table_bc rig, 6-axis AM robot arm,
inverted-cone collision fix, and actionable path advisor prescriptions.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from five_axis_slicer.gcode_preview import load_gcode, parse_gcode_lines
from five_axis_slicer.kinematics.robot_arm import (
    extract_robot_geometry,
    robot_arm_fk_matrices,
    solve_robot_arm_pose,
)
from five_axis_slicer.manufacturing.hardware_plausibility import check_machine_plausibility
from five_axis_slicer.manufacturing.machine import builtin_machine_profiles
from five_axis_slicer.manufacturing.machine_catalog import (
    HardwareOutputConfig,
    corexy_ac_profile,
    head_table_bc_profile,
    i3_ac_profile,
    infer_machine_architecture,
    robotic_arm_6axis_profile,
)
from five_axis_slicer.manufacturing.preset_catalog import machine_summary_tuple
from five_axis_slicer.opengl_machine import MachineOverlayRenderer
from five_axis_slicer.postprocessing.firmware_post import build_sample_gcode_preview
from five_axis_slicer.simulation.path_advisor import (
    apply_rotary_jump_subdivision,
    diagnose_path_prescriptions,
)
from five_axis_slicer.simulation.quick_sim_engine import run_quick_simulation


def test_head_table_bc_rig_zero_clipping_sliding_z_and_smooth_c() -> None:
    rig = MachineOverlayRenderer()
    rig.enabled = True
    bc_prof = head_table_bc_profile()
    rig.configure_for_bounds(
        ((-30.0, -30.0, 0.0), (30.0, 30.0, 48.0)),
        architecture="head_table_bc",
        pivot_arm_mm=42.0,
        machine_profile=bc_prof,
    )
    lay = rig.layout
    # 1. X-bridge beam (gantry) stays strictly ABOVE Y-rails (top Z = lay.top_z + 8).
    # Select gantry triangles that actually span across X = 0 and sit on the bridge (Y > 22.5).
    g_tris = rig._parts["gantry"].data[:, 0:3].reshape((-1, 3, 3))
    spans_center = (np.min(g_tris[:, :, 0], axis=1) < -lay.half_x + 20.0) & (
        np.max(g_tris[:, :, 0], axis=1) > lay.half_x - 20.0
    )
    on_bridge = np.min(g_tris[:, :, 1], axis=1) > 22.0
    beam_tris = g_tris[spans_center & on_bridge]
    assert beam_tris.shape[0] > 0
    beam_min_z = float(np.min(beam_tris[:, :, 2]))
    assert beam_min_z >= lay.top_z + 19.5, (
        f"X-bridge beam clips Y-rail: min_z={beam_min_z}, rail_top={lay.top_z + 8.0}"
    )

    # 2. x_carriage slot is non-empty (real vertical Z-axis column!) and stays at FIXED Z while z_stage slides.
    assert rig._parts["x_carriage"].count > 0
    rig.set_pose((12.0, -8.0, 10.0), a_deg=0.0, c_deg=0.0)
    xc_low = rig.link_transform("x_carriage").copy()
    zs_low = rig.link_transform("z_stage").copy()
    rig.set_pose((12.0, -8.0, 65.0), a_deg=0.0, c_deg=0.0)
    xc_high = rig.link_transform("x_carriage").copy()
    zs_high = rig.link_transform("z_stage").copy()
    assert abs(float(xc_high[2, 3] - xc_low[2, 3])) < 1e-5
    assert abs(float(zs_high[2, 3] - zs_low[2, 3]) - 55.0) < 1e-4

    # 3. Coaxial B-pivot alignment & NO -90° C-table snap across B=0°!
    for b_deg in (-60.0, -25.0, -0.001, 0.0, 0.001, 25.0, 60.0):
        rig.set_pose((15.0, -7.0, 22.0), a_deg=b_deg, c_deg=35.0)
        pin_from_head = (rig.link_transform("head") @ np.array([0.0, 0.0, lay.pivot_arm, 1.0], dtype=np.float32))[:3]
        pin_from_zs = rig.link_transform("z_stage")[:3, 3]
        np.testing.assert_allclose(pin_from_head, pin_from_zs, atol=1e-4)
        # C-table rotation must smoothly equal Rz(35°) regardless of whether B == 0° or 0.001°!
        c_col0 = rig.workpiece_matrix[:2, 0]
        expected_c0 = np.array([math.cos(math.radians(35.0)), math.sin(math.radians(35.0))], dtype=np.float32)
        np.testing.assert_allclose(c_col0, expected_c0, atol=1e-4)


def test_robotic_arm_6axis_catalog_rig_tcp_and_gcode_roundtrip(tmp_path: Path) -> None:
    profiles = builtin_machine_profiles()
    rp = robotic_arm_6axis_profile()
    assert rp.profile_id in {p.profile_id for p in profiles}
    assert infer_machine_architecture(rp) == "robotic_arm_6axis"

    # Zero false-positive plausibility warnings on built-in 6-axis robot arm & all 5-axis machines.
    for prof in (corexy_ac_profile(), i3_ac_profile(), head_table_bc_profile(), rp):
        arch, tx, ty, tz, diam, t_lo, t_hi, vel = machine_summary_tuple(prof)
        assert check_machine_plausibility(
            architecture=arch, travel_x_mm=tx, travel_y_mm=ty, travel_z_mm=tz,
            table_diameter_mm=diam, tilt_min_deg=t_lo, tilt_max_deg=t_hi,
            max_speed_mm_s=vel, pivot_arm_mm=42.0,
        ) == ()

    # Exact FK agreement across all 6 links & 20 tilted poses in MachineOverlayRenderer.
    geom = extract_robot_geometry(rp)
    rig = MachineOverlayRenderer()
    rig.enabled = True
    rig.configure_for_bounds(
        ((-60.0, -60.0, 0.0), (60.0, 60.0, 80.0)),
        architecture="robotic_arm_6axis",
        machine_profile=rp,
    )
    for slot in ("frame", "c_table", "gantry", "x_carriage", "z_stage", "a_cradle", "head", "nozzle"):
        assert rig._parts[slot].count > 0, f"robot arm link slot {slot} is empty"
    for i in range(20):
        tcp = (35.0 * math.cos(i * 0.4), 35.0 * math.sin(i * 0.4), 10.0 + i * 3.0)
        tilt = 25.0 * math.sin(i * 0.5)
        az = -120.0 + i * 12.0
        rig.set_pose(tcp, a_deg=tilt, c_deg=az)
        np.testing.assert_allclose(np.array(rig.tcp_machine), np.array(tcp), atol=1e-3)

    # Robot FK vs MachineProfile FK exact identity.
    q, _s, oor = solve_robot_arm_pose((20.0, -15.0, 45.0), (0.2, -0.1, -0.974679), geom, tool_length_mm=12.5)
    assert not oor
    m_prof = np.array(rp.forward_kinematics(q)["tool_flange"].matrix)
    m_rob = robot_arm_fk_matrices(q, geom)["tool_flange"]
    np.testing.assert_allclose(m_prof, m_rob, atol=1e-10)

    # robot_6axis_am G-code transpilation + file reload + quick sim round-trip!
    cfg = HardwareOutputConfig(firmware_key="robot_6axis_am")
    sample = build_sample_gcode_preview(rp, cfg)
    assert "; FIRMWARE_DIALECT robot_6axis_am" in sample
    assert "; MACHINE_ARCHITECTURE robotic_arm_6axis" in sample
    assert "$BASE" in sample and "$TOOL" in sample and "JOINTS_DEG" in sample
    out_file = tmp_path / "robot_sample.gcode"
    out_file.write_text(sample + "\n", encoding="utf-8")
    loaded = load_gcode(out_file)
    assert loaded.total_segment_count >= 2
    rep = run_quick_simulation(loaded, machine_profile=rp, architecture="robotic_arm_6axis")
    assert rep.limit_count == 0


def test_inverted_cone_fix_gives_zero_false_hub_collisions() -> None:
    # Vertical solid cylinder (20 layers, A=0, C=0): previously triggered thousands of fake hits!
    lines = ["G21", "G90", "M83", "G92 E0", "G0 X15.0 Y0.0 Z0.2 A0.0 C0.0 F3600"]
    for layer in range(25):
        z = 0.2 + layer * 0.2
        lines.append(f"; LAYER:{layer}")
        lines.append(f"G0 X15.000 Y0.000 Z{z:.3f} A0.0 C0.0 F3600")
        for s in range(1, 17):
            ang = 2.0 * math.pi * s / 16.0
            lines.append(
                f"G1 X{15.0 * math.cos(ang):.4f} Y{15.0 * math.sin(ang):.4f} Z{z:.3f} "
                f"A0.0 C0.0 E0.120000 F1800"
            )
    preview = parse_gcode_lines(lines)
    rep = run_quick_simulation(preview, machine_profile=corexy_ac_profile(), architecture="corexy_ac")
    assert rep.collision_count == 0, f"Expected 0 hub collisions, got {rep.collision_count}"


def test_path_advisor_prescriptions_and_rotary_subdivision() -> None:
    # Construct a path with a huge rotary jump & C-axis cable limit violation.
    raw = "\n".join(
        [
            "G21", "G90", "M83", "G92 E0",
            "G0 X10.0 Y0.0 Z5.0 A0.0 C0.0 F3600",
            "G1 X12.0 Y0.0 Z5.0 A35.0 C420.0 E0.500000 F1800",
            "M400", "M2",
        ]
    )
    pre = parse_gcode_lines(raw.splitlines())
    rep = run_quick_simulation(pre, machine_profile=corexy_ac_profile(), architecture="corexy_ac")
    assert rep.limit_count >= 1
    assert rep.singularity_count >= 1
    rxs = diagnose_path_prescriptions(rep, machine_profile=corexy_ac_profile(), architecture="corexy_ac")
    cats = {p.category for p in rxs}
    assert "axis_limit" in cats and "singularity" in cats
    for p in rxs:
        assert p.param_fix_zh and p.placement_fix_zh and p.model_fix_zh

    sub_text, n_sub = apply_rotary_jump_subdivision(raw, max_rotary_step_deg=10.0)
    assert n_sub == 1
    sub_pre = parse_gcode_lines(sub_text.splitlines())
    sub_rep = run_quick_simulation(sub_pre, machine_profile=corexy_ac_profile(), architecture="corexy_ac")
    assert sub_rep.singularity_count == 0

    # Verify out-of-reach robot pose emits actionable robot_workspace prescription.
    far_raw = "G21\nG90\nM83\nG1 X900.0 Y0.0 Z50.0 A0.0 B0.0 C0.0 E0.1 F1200\n"
    far_pre = parse_gcode_lines(far_raw.splitlines())
    rp = robotic_arm_6axis_profile()
    far_rep = run_quick_simulation(far_pre, machine_profile=rp, architecture="robotic_arm_6axis")
    assert far_rep.limit_count >= 1
    far_rxs = diagnose_path_prescriptions(far_rep, machine_profile=rp, architecture="robotic_arm_6axis")
    assert any(p.category == "robot_workspace" for p in far_rxs)
