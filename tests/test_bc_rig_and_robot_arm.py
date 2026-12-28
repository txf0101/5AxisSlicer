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
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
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

    # 4. Zero C-table gearbox clipping & zero rear-frame protrusion across default + custom table sizes.
    for diam in (None, 140.0, 240.0):
        r_chk = MachineOverlayRenderer()
        r_chk.configure_for_bounds(
            ((-30.0, -30.0, 0.0), (30.0, 30.0, 48.0)),
            architecture="head_table_bc", pivot_arm_mm=30.0, machine_profile=bc_prof,
            table_diameter_mm=diam,
        )
        ly = r_chk.layout
        fr = r_chk._parts["frame"].data[:, 0:3]
        r_xy = np.hypot(fr[:, 0], fr[:, 1])
        c_clip = (r_xy <= ly.chuck_r + 2.0) & (fr[:, 2] > ly.pivot_z - 18.2) & (fr[:, 2] < ly.pivot_z + 25.0)
        assert int(c_clip.sum()) == 0, f"C-table clip detected (diam={diam}): {int(c_clip.sum())} verts"
        inner_clip = (
            (np.abs(fr[:, 0]) < ly.half_x - 30.0) & (np.abs(fr[:, 1]) < ly.half_y - 30.0)
            & (fr[:, 2] > ly.pivot_z - 18.2) & (fr[:, 2] < ly.top_z - 30.0)
        )
        assert int(inner_clip.sum()) == 0, f"Inner bed clip (diam={diam}): {int(inner_clip.sum())} verts"
        rear_clip = (fr[:, 2] < ly.pivot_z) & (np.abs(fr[:, 0]) < ly.half_x - 20.0) & (np.abs(fr[:, 1]) > ly.half_y + 22.0)
        assert int(rear_clip.sum()) == 0, f"Rear gearbox escapes bed (diam={diam})"

    # 5. Zero B-head vs widened clevis fork clipping across B ∈ [-60°, +60°].
    hd = rig._parts["head"].data[:, 0:3]
    for b_deg in (-60.0, -30.0, 0.0, 30.0, 60.0):
        rig.set_pose((0.0, 0.0, 20.0), a_deg=b_deg, c_deg=0.0)
        m = np.linalg.inv(rig.link_transform("z_stage")) @ rig.link_transform("head")
        pts = (np.hstack([hd, np.ones((hd.shape[0], 1))]) @ m.T)[:, :3]
        r_pin = np.hypot(pts[:, 0], pts[:, 2])
        arm_clip = (
            (np.abs(pts[:, 0]) < 9.5) & (np.abs(pts[:, 1]) > 24.2) & (np.abs(pts[:, 1]) < 29.8)
            & (pts[:, 2] > -8.5) & (pts[:, 2] < 24.0) & (r_pin > 9.5)
        )
        bridge_clip = (np.abs(pts[:, 0]) < 11.5) & (np.abs(pts[:, 1]) < 29.5) & (pts[:, 2] > 19.8) & (pts[:, 2] < 28.0)
        assert int(arm_clip.sum()) == 0, f"B-head clips fork arm at B={b_deg}°: {int(arm_clip.sum())} verts"
        assert int(bridge_clip.sum()) == 0, f"B-head clips fork bridge at B={b_deg}°: {int(bridge_clip.sum())} verts"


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

    # 1. Heated print bed 100% unobstructed (no robot pedestal column stuck on bed!).
    fr = rig._parts["frame"].data[:, 0:3]
    r_bed = np.hypot(fr[:, 0], fr[:, 1])
    assert int(((r_bed <= rig.layout.chuck_r + 15.0) & (fr[:, 2] > 0.05)).sum()) == 0
    # 2. Robot pedestal column solidly supports J1 turret bottom at (base_x, 0, base_z - 28).
    r_base = np.hypot(fr[:, 0] - geom.base_x_mm, fr[:, 1] - geom.base_y_mm)
    ped_pts = fr[r_base <= 110.0]
    assert ped_pts.shape[0] > 0
    assert float(ped_pts[:, 2].min()) <= -120.0
    assert float(ped_pts[:, 2].max()) >= geom.base_z_mm - 29.0
    # 3. Extruder stays strictly above nozzle base (Z >= 0) and below J5 wrist (Z <= fl - 28).
    hd_local = rig._parts["head"].data[:, 0:3]
    assert float(hd_local[:, 2].min()) >= 0.0
    assert float(hd_local[:, 2].max()) <= geom.flange_len_mm - 28.0
    # 4. At print height TCP=(0,0,5), tilt=0°, nozzle tip touches 5.0 and extruder clears bed.
    rig.set_pose((0.0, 0.0, 5.0), a_deg=0.0, c_deg=0.0)
    noz_min, _noz_max = rig.part_world_bounds("nozzle")
    hd_min, _hd_max = rig.part_world_bounds("head")
    assert abs(float(noz_min[2]) - 5.0) < 0.02
    assert float(hd_min[2]) >= 5.0 + rig.layout.noz_top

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

    # Verify live collision progress reporting >= 68% during run_quick_simulation.
    sim_prog: list[tuple[int, str]] = []
    run_quick_simulation(
        sub_pre,
        machine_profile=corexy_ac_profile(),
        architecture="corexy_ac",
        progress=lambda pct, code: sim_prog.append((pct, code)),
    )
    assert any(code == "collision" and pct >= 68 for pct, code in sim_prog)

    # Verify out-of-reach robot pose emits actionable robot_workspace prescription.
    far_raw = "G21\nG90\nM83\nG1 X900.0 Y0.0 Z50.0 A0.0 B0.0 C0.0 E0.1 F1200\n"
    far_pre = parse_gcode_lines(far_raw.splitlines())
    rp = robotic_arm_6axis_profile()
    far_rep = run_quick_simulation(far_pre, machine_profile=rp, architecture="robotic_arm_6axis")
    assert far_rep.limit_count >= 1
    far_rxs = diagnose_path_prescriptions(far_rep, machine_profile=rp, architecture="robotic_arm_6axis")
    assert any(p.category == "robot_workspace" for p in far_rxs)

    # Verify all 6 prescription branches carry exact UI breadcrumbs & zero stale labels / CJK leaks.
    import re
    from five_axis_slicer.simulation.quick_sim_engine import QuickSimReport, SimIssue

    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    mk = lambda kind, sev, tzh, ten, dzh="": SimIssue(  # noqa: E731
        1, 10, 5, kind, sev, tzh, ten, dzh, "", (0.0, 0.0, 5.0), 30.0, 45.0
    )
    all_rxs = (
        *diagnose_path_prescriptions(
            QuickSimReport(10, 1, 1, 2, (
                mk("collision", "error", "喷嘴与转台卡盘碰撞", "Nozzle-Chuck Collision", "低于转台面 2.50 mm"),
                mk("collision", "error", "喷嘴与已沉积层干涉", "Nozzle-Material Collision"),
                mk("limit", "error", "C 轴超限", "C-Axis Limit Exceeded"),
                mk("singularity", "warning", "奇异点 / 姿态突变", "Pole Singularity"),
            ), frozenset(), 0.1, "fail", (-30.0, 30.0), (0.0, 420.0)),
            architecture="corexy_ac",
        ),
        *diagnose_path_prescriptions(
            QuickSimReport(10, 1, 1, 0, (
                mk("limit", "error", "A 轴超限", "A-Axis Limit Exceeded"),
                mk("singularity", "warning", "机械臂腕部奇异", "Robot Wrist Singularity"),
            ), frozenset(), 0.1, "fail", (-110.0, 30.0), (0.0, 30.0)),
            architecture="corexy_ac",
        ),
        *far_rxs,
        *diagnose_path_prescriptions(
            QuickSimReport(10, 1, 0, 0, (
                mk("singularity", "warning", "机械臂腕部奇异", "Robot Wrist Singularity"),
            ), frozenset(), 0.1, "warning", (-5.0, 5.0), (0.0, 30.0)),
            architecture="robotic_arm_6axis",
        ),
    )
    assert {p.category for p in all_rxs} == {
        "ipw_collision", "table_collision", "axis_limit", "singularity", "robot_workspace"
    }
    for p in all_rxs:
        assert "→" in p.param_fix_zh and "→" in p.placement_fix_zh
        assert "->" in p.param_fix_en and "->" in p.placement_fix_en
        for stale in ("分层同步生长", "安全抬刀净空"):
            assert stale not in p.param_fix_zh
        for field_en in (p.headline_en, p.diagnosis_en, p.param_fix_en, p.placement_fix_en, p.model_fix_en):
            assert not cjk_re.search(field_en), f"CJK leak in {p.category}: {field_en}"


def _count_slot_islands(verts: np.ndarray, tol: float = 1.0) -> int:
    n_tri = verts.shape[0] // 3
    if n_tri == 0:
        return 0
    pts = verts[: n_tri * 3, :3].reshape((n_tri, 3, 3))
    q = np.rint(pts.reshape((-1, 3)) * 20.0).astype(np.int64)
    off = 1 << 18
    keys = ((q[:, 0] + off) << 40) | ((q[:, 1] + off) << 20) | (q[:, 2] + off)
    _, inv = np.unique(keys, return_inverse=True)
    v_ids = inv.reshape((n_tri, 3))
    parent = list(range(n_tri))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first: dict[int, int] = {}
    for ti in range(n_tri):
        for vi in v_ids[ti]:
            prev = first.get(int(vi))
            if prev is None:
                first[int(vi)] = ti
            else:
                ra, rb = find(ti), find(prev)
                if ra != rb:
                    parent[ra] = rb
    groups: dict[int, list[int]] = {}
    for ti in range(n_tri):
        groups.setdefault(find(ti), []).append(ti)
    boxes = [
        (pts[idxs].reshape((-1, 3)).min(axis=0), pts[idxs].reshape((-1, 3)).max(axis=0))
        for idxs in groups.values()
    ]
    m = len(boxes)
    mp = list(range(m))

    def mfind(x: int) -> int:
        while mp[x] != x:
            mp[x] = mp[mp[x]]
            x = mp[x]
        return x

    for i in range(m):
        alo, ahi = boxes[i]
        for j in range(i + 1, m):
            blo, bhi = boxes[j]
            if np.all(alo <= bhi + tol) and np.all(blo <= ahi + tol):
                ra, rb = mfind(i), mfind(j)
                if ra != rb:
                    mp[ra] = rb
    return len({mfind(i) for i in range(m)})


def test_all_rigs_architecture_switch_connectivity_and_clearances() -> None:
    by_arch = {
        "head_table_bc": head_table_bc_profile(),
        "i3_ac": i3_ac_profile(),
        "corexy_ac": corexy_ac_profile(),
        "robotic_arm_6axis": robotic_arm_6axis_profile(),
    }
    rig = MachineOverlayRenderer()
    rig.enabled = True
    seq = ("head_table_bc", "i3_ac", "corexy_ac", "robotic_arm_6axis", "i3_ac", "corexy_ac")
    for arch in seq:
        rig.configure_for_bounds(
            ((-48.0, -48.0, 0.0), (48.0, 48.0, 62.0)),
            architecture=arch,
            pivot_arm_mm=30.0,
            machine_profile=by_arch[arch],
        )
        if arch in ("i3_ac", "corexy_ac"):
            assert rig._parts["x_carriage"].count == 0, f"stale x_carriage leaked into {arch}"
        if arch == "head_table_bc":
            assert rig._parts["a_cradle"].count == 0, "stale a_cradle leaked into head_table_bc"

    # Per-slot single connected assembly on previously broken slots.
    rig.configure_for_bounds(
        ((-48.0, -48.0, 0.0), (48.0, 48.0, 62.0)),
        architecture="i3_ac",
        machine_profile=by_arch["i3_ac"],
    )
    assert _count_slot_islands(rig._parts["z_stage"].data[:, :3]) == 1
    lay_i3 = rig.layout
    rod_z = lay_i3.stage_top_z - 14.0
    fr_i3 = rig._parts["frame"].data[:, :3]
    end_plate_y = lay_i3.half_y + 24.0
    end_pts = fr_i3[np.abs(np.abs(fr_i3[:, 1]) - end_plate_y) < 5.0]
    assert float(end_pts[:, 2].max()) >= rod_z + 9.0
    assert lay_i3.base_z + 40.0 < lay_i3.stage_top_z - 6.5

    rig.configure_for_bounds(
        ((-48.0, -48.0, 0.0), (48.0, 48.0, 62.0)),
        architecture="robotic_arm_6axis",
        machine_profile=by_arch["robotic_arm_6axis"],
    )
    assert _count_slot_islands(rig._parts["x_carriage"].data[:, :3]) == 1

    # head_table_bc fixed Z-carriages stay engaged on telescoping ram across full stroke & B tilt.
    rig.configure_for_bounds(
        ((-48.0, -48.0, 0.0), (48.0, 48.0, 62.0)),
        architecture="head_table_bc",
        pivot_arm_mm=30.0,
        machine_profile=by_arch["head_table_bc"],
    )
    assert _count_slot_islands(rig._parts["x_carriage"].data[:, :3]) == 1
    assert _count_slot_islands(rig._parts["z_stage"].data[:, :3]) == 1
    lay_bc = rig.layout
    for z_tcp in (0.0, 26.0, lay_bc.z_nozzle):
        for b_deg in (-60.0, 0.0, 60.0):
            rig.set_pose((0.0, 0.0, z_tcp), a_deg=b_deg, c_deg=0.0)
            zs_lo, zs_hi = rig.part_world_bounds("z_stage")
            assert float(zs_lo[2]) <= lay_bc.top_z + 22.0
            assert float(zs_hi[2]) >= lay_bc.top_z + 58.0
    xc_bc = rig._parts["x_carriage"].data[:, :3]
    ram_zone = xc_bc[(xc_bc[:, 2] > lay_bc.top_z + 60.0) & (xc_bc[:, 2] < lay_bc.top_z + 80.0)]
    assert ram_zone.shape[0] > 0
    assert int(((ram_zone[:, 1] >= -15.0) & (ram_zone[:, 1] <= -9.0)).sum()) == 0

    # own_ac_fdm & corexy_ac: Z-screw clears A-belt, Z-motors sit above floor deck,
    # and Z-nut arms stay clear of MGN12H Z-carriages/rails.
    for prof in (own_ac_profile(), corexy_ac_profile()):
        rig.configure_for_bounds(
            ((-48.0, -48.0, 0.0), (48.0, 48.0, 62.0)),
            architecture="corexy_ac",
            machine_profile=prof,
        )
        ly = rig.layout
        a_belt_x = -ly.arm_x - 24.0
        z_screw_x = -(ly.half_x - 32.0)
        assert abs(a_belt_x - z_screw_x) >= 12.0, (
            f"{prof.profile_id}: Z-screw {z_screw_x} clips A-belt {a_belt_x}"
        )
        fr_cx = rig._parts["frame"].data[:, :3]
        for mx, my in ((ly.half_x - 32.0, 38.0), (-(ly.half_x - 32.0), 38.0), (38.0, ly.half_y - 32.0)):
            near = fr_cx[(np.abs(fr_cx[:, 0] - mx) < 22.0) & (np.abs(fr_cx[:, 1] - my) < 22.0)]
            assert near.shape[0] > 0
            assert float(near[:, 2].min()) >= ly.base_z - 6.5
        zs_cx = rig._parts["z_stage"].data[:, :3]
        nut_arms = zs_cx[(zs_cx[:, 1] > 15.0) & (zs_cx[:, 1] < 50.0) & (np.abs(zs_cx[:, 0]) > ly.arm_x + 25.0)]
        if nut_arms.shape[0] > 0:
            # T8 flange nut (R=11 centered at half_x-32) sits at Y in [27, 49], clearing carriage (Y<=13.5) and rail.
            assert float(np.abs(nut_arms[:, 0]).max()) <= ly.half_x - 20.5


def test_ipw_contiguous_vertex_stream_zero_false_blade_hits_and_real_crash_detected() -> None:
    from five_axis_slicer.simulation.quick_sim_engine import (
        _MotionArrays,
        _build_ipw_vertex_stream,
    )

    # 1. Clean 6-layer, 3-blade radial impeller with retract/approach G0 moves at A=-90°.
    lines = ["G21", "G90", "M83", "G92 E0"]
    for lay in range(6):
        r = 35.0 + lay * 0.2
        lines.append(f"; LAYER:{lay}")
        for base_c in (0.0, 120.0, 240.0):
            c0_deg = base_c - 15.0
            c0 = math.radians(c0_deg)
            lx, ly = -(r + 15.0) * math.sin(c0), -(r + 15.0) * math.cos(c0)
            sx, sy = -r * math.sin(c0), -r * math.cos(c0)
            lines.append(f"G0 X{lx:.4f} Y{ly:.4f} Z50.000 A-90.0 C{c0_deg:.3f} F3600")
            lines.append(f"G0 X{sx:.4f} Y{sy:.4f} Z50.000 A-90.0 C{c0_deg:.3f} F3600")
            for i in range(1, 30):
                t_deg = c0_deg + 30.0 * (i / 29.0)
                cc = math.radians(t_deg)
                px, py = -r * math.sin(cc), -r * math.cos(cc)
                lines.append(
                    f"G1 X{px:.4f} Y{py:.4f} Z50.000 A-90.0 C{t_deg:.3f} E0.080000 F1800"
                )
    imp_rep = run_quick_simulation(
        parse_gcode_lines(lines), machine_profile=corexy_ac_profile(), architecture="corexy_ac"
    )
    assert imp_rep.collision_count == 0, (
        f"Expected 0 fake hits on clean 3-blade impeller, got {imp_rep.collision_count}"
    )

    # 2. Real nozzle-cone crash into a 20 mm vertical pillar must still be caught.
    crash_lines = ["G21", "G90", "M83", "G92 E0", "G0 X0.0 Y0.0 Z0.2 A0.0 C0.0 F3600"]
    for lay in range(100):
        z = 0.2 + lay * 0.2
        crash_lines.append(f"; LAYER:{lay}")
        crash_lines.append(f"G0 X-2.0 Y0.0 Z{z:.3f} A0.0 C0.0 F3600")
        crash_lines.append(f"G1 X2.0 Y0.0 Z{z:.3f} A0.0 C0.0 E0.2 F1800")
    crash_lines.extend(
        [
            "; LAYER:100",
            "G0 X2.5 Y0.0 Z25.0 A0.0 C0.0 F3600",
            "G0 X2.5 Y0.0 Z5.0 A0.0 C0.0 F3600",
            "G1 X3.0 Y0.0 Z5.0 A0.0 C0.0 E0.1 F1800",
        ]
    )
    crash_rep = run_quick_simulation(
        parse_gcode_lines(crash_lines),
        machine_profile=corexy_ac_profile(),
        architecture="corexy_ac",
    )
    assert crash_rep.collision_count >= 1

    # 3. Explicit discontinuity bridge inserts non-depositing vertex before true extrude edge.
    synth = _MotionArrays(
        n=2,
        starts=np.array([[0.0, 0.0, 0.0], [10.0, 0.0, 0.0]], dtype=np.float64),
        ends=np.array([[2.0, 0.0, 0.0], [12.0, 0.0, 0.0]], dtype=np.float64),
        a_deg=np.zeros(2, dtype=np.float64),
        c_deg=np.zeros(2, dtype=np.float64),
        layers=np.zeros(2, dtype=np.int32),
        lines=np.array([1, 2], dtype=np.int32),
        is_dep=np.array([1, 1], dtype=np.uint8),
        feeds=np.full(2, 1800.0, dtype=np.float64),
        bead_rad=np.full(2, 0.25, dtype=np.float64),
    )
    down = np.array([[0.0, 0.0, -1.0], [0.0, 0.0, -1.0]], dtype=np.float64)
    pos, _ax, dep_v, _rad_v, step_map, _err = _build_ipw_vertex_stream(synth, down)
    assert pos.shape == (4, 3)
    np.testing.assert_allclose(pos[2], [10.0, 0.0, 0.0])
    assert list(dep_v) == [0, 1, 0, 1]
    assert list(step_map) == [0, 0, 1, 1]


def test_subdivide_preview_and_gcode_fast_path_progress_cancel() -> None:
    import pytest

    from five_axis_slicer.simulation.quick_sim_engine import QuickSimCancelled
    from five_axis_slicer.simulation.rotary_limit_repair import (
        _extract_raw_arrays,
        subdivide_preview_rotary_jumps,
    )

    # Modal X/Y/Z/F from earlier lines must be recovered lazily only on the jumped line.
    raw = "\n".join(
        [
            "G21", "G90", "M83", "G92 E0",
            "G0 X10.0 Y2.0 Z12.5 A0.0 C0.0 F2400",
            "G1 X15.0 Y2.0",
            "G1 X17.0 Y2.0 Z14.5 A0.0 C90.0 E0.900000 F1800",
            "M400", "M2",
        ]
    )
    events: list[tuple[int, str]] = []
    sub_text, n_sub = apply_rotary_jump_subdivision(
        raw,
        max_rotary_step_deg=10.0,
        progress=lambda pct, code: events.append((pct, code)),
        is_cancelled=lambda: False,
    )
    assert n_sub == 1
    assert any(code == "repair_subdivide" for _pct, code in events)
    sub_lines = [ln for ln in sub_text.splitlines() if ln.startswith("G1 X15.") or "C10.0000" in ln]
    assert any("Z12.7222" in ln and "C10.0000" in ln for ln in sub_lines)
    assert any("E0.100000" in ln for ln in sub_lines)

    # Packed rotary tokens without spaces (fallback path) must still be detected & split.
    packed_raw = "G21\nG90\nM83\nG0 X0 Y0 Z5 A0C0 F3600\nG1 X5 Y0 Z5 A0C90 E0.9 F1800\n"
    _packed_out, packed_n = apply_rotary_jump_subdivision(packed_raw, max_rotary_step_deg=10.0)
    assert packed_n == 1

    # Cancellation raises QuickSimCancelled cleanly.
    with pytest.raises(QuickSimCancelled):
        apply_rotary_jump_subdivision(raw, max_rotary_step_deg=10.0, is_cancelled=lambda: True)

    # Direct NumPy preview subdivision removes the 90 deg singularity & preserves metadata/E.
    pre = parse_gcode_lines(raw.splitlines())
    pre_rep = run_quick_simulation(pre, machine_profile=corexy_ac_profile(), architecture="corexy_ac")
    assert pre_rep.singularity_count >= 1
    raw_orig = _extract_raw_arrays(pre)
    orig_e_sum = float(np.sum(raw_orig.delta_es))

    sub_pre, n_prev = subdivide_preview_rotary_jumps(pre, max_rotary_step_deg=10.0)
    assert n_prev == 1
    ta_sub = sub_pre.timeline_arrays
    assert ta_sub is not None
    assert sub_pre.coordinate_transform == pre.coordinate_transform
    assert np.isclose(float(np.sum(ta_sub.delta_es)), orig_e_sum, atol=1e-4)
    assert set(np.unique(ta_sub.layers).tolist()) == set(np.unique(raw_orig.layers).tolist())
    assert set(np.unique(ta_sub.role_codes).tolist()) == set(np.unique(raw_orig.roles).tolist())
    rot_c = np.nan_to_num(ta_sub.rotary_ends[:, 2], nan=0.0)
    assert float(np.max(np.abs(np.diff(rot_c)))) <= 10.0 + 1e-4
    sub_rep = run_quick_simulation(sub_pre, machine_profile=corexy_ac_profile(), architecture="corexy_ac")
    assert sub_rep.singularity_count == 0

    # Verify live collision progress reporting >= 68% during run_quick_simulation.
    sim_prog: list[tuple[int, str]] = []
    run_quick_simulation(
        sub_pre,
        machine_profile=corexy_ac_profile(),
        architecture="corexy_ac",
        progress=lambda pct, code: sim_prog.append((pct, code)),
    )
    assert any(code == "collision" and pct >= 68 for pct, code in sim_prog)


def test_freeform_all_five_machines_on_real_benchmarks() -> None:
    from dataclasses import replace
    from pathlib import Path
    from types import SimpleNamespace

    from five_axis_slicer.freeform_controller import FreeformController
    from five_axis_slicer.step_loader import load_step
    from five_axis_slicer.tube_controller import TubeSetupController
    from five_axis_slicer.ux.hub_blades_picker import detect_hub_and_blades_payload
    from five_axis_slicer.ux.setup_initializer import (
        _apply_placement,
        auto_initialize_model_setup,
    )

    step_cases = (
        "example/benchmarks/02_twisted_blisk_impeller.step",
        "example/benchmarks/04_helical_rotary_mandrel.step",
    )
    machines = (
        ("own_ac", own_ac_profile()),
        ("corexy_ac", corexy_ac_profile()),
        ("i3_ac", i3_ac_profile()),
        ("head_table_bc", head_table_bc_profile()),
        ("robot_6axis", robotic_arm_6axis_profile()),
    )
    for rel in step_cases:
        p = Path(rel)
        if not p.is_file():
            continue
        model = load_step(p)
        payload = detect_hub_and_blades_payload(model)
        assert payload is not None
        for name, mp in machines:
            tctrl = TubeSetupController()
            fctrl = FreeformController(model)
            win = SimpleNamespace(
                tube_page=SimpleNamespace(controller=tctrl, refresh=lambda: None),
                freeform_page=SimpleNamespace(controller=fctrl, refresh=lambda: None),
            )
            auto_initialize_model_setup(win, model)
            tctrl.select_machine(replace(mp, reference_only=False))
            _apply_placement(tctrl, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
            fctrl.mark_setup_changed(tctrl.setup)
            op = fctrl.create_operation("radial_solid_fill")
            assert op.solid_parameters is not None
            fctrl.configure_solid_operation(
                operation_id=op.operation_id,
                solid_geometry=payload,
                parameters=replace(
                    op.solid_parameters,
                    layer_height_mm=0.8,
                    bead_width_mm=0.8,
                    sampling_step_mm=1.0,
                ),
            )
            res = fctrl.generate_operation(op.operation_id)
            st = fctrl.product_state(op.operation_id)
            assert st is not None
            errs = [i.code for i in res.validation.issues if i.severity.value == "error"]
            assert st.status in {"ready", "warning"}, f"{rel} x {name}: {st.status} {errs}"
            assert res.exportable is True, f"{rel} x {name} not exportable: {errs}"


def test_freeform_sparse_infill_passes_material_volume_metric() -> None:
    from dataclasses import replace
    from pathlib import Path
    from types import SimpleNamespace

    from five_axis_slicer.freeform_controller import FreeformController
    from five_axis_slicer.postprocessing.infill_bridge import use_infill_settings
    from five_axis_slicer.step_loader import load_step
    from five_axis_slicer.tube_controller import TubeSetupController
    from five_axis_slicer.ux.hub_blades_picker import detect_hub_and_blades_payload
    from five_axis_slicer.ux.setup_initializer import (
        _apply_placement,
        auto_initialize_model_setup,
    )

    p = Path("example/benchmarks/04_helical_rotary_mandrel.step")
    if not p.is_file():
        return
    model = load_step(p)
    payload = detect_hub_and_blades_payload(model)
    assert payload is not None
    tctrl = TubeSetupController()
    fctrl = FreeformController(model)
    win = SimpleNamespace(
        tube_page=SimpleNamespace(controller=tctrl, refresh=lambda: None),
        freeform_page=SimpleNamespace(controller=fctrl, refresh=lambda: None),
    )
    auto_initialize_model_setup(win, model)
    tctrl.select_machine(replace(own_ac_profile(), reference_only=False))
    _apply_placement(tctrl, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    fctrl.mark_setup_changed(tctrl.setup)
    op = fctrl.create_operation("radial_solid_fill")
    assert op.solid_parameters is not None
    fctrl.configure_solid_operation(
        operation_id=op.operation_id,
        solid_geometry=payload,
        parameters=replace(
            op.solid_parameters,
            bead_width_mm=0.4,
            layer_height_mm=0.4,
            sampling_step_mm=1.0,
        ),
    )
    with use_infill_settings(
        {
            "infill_density_percent": 15,
            "wall_loops": 1,
            "top_shell_layers": 2,
            "bottom_shell_layers": 2,
        }
    ):
        res = fctrl.generate_operation(op.operation_id)
    st = fctrl.product_state(op.operation_id)
    assert st is not None
    assert float(res.plan.audit["relative_material_volume_error"]) > 0.10
    errs = [i.code for i in res.validation.issues if i.severity.value == "error"]
    assert "freeform.metric.solid_relative_material_volume_error" not in errs
    assert st.status in {"ready", "warning"}, f"sparse infill failed: {st.status} {errs}"


def test_radial_sparse_infill_stacks_coherently_in_theta_across_radii() -> None:
    import math
    from pathlib import Path

    from five_axis_slicer.algorithms.fan.chart_fill import radial_feature_fill
    from five_axis_slicer.algorithms.fan.radial import cylindrical_section
    from five_axis_slicer.algorithms.planar.feature_fill import FeatureFillParameters
    from five_axis_slicer.step_loader import load_step

    p = Path("example/benchmarks/04_helical_rotary_mandrel.step")
    if not p.is_file():
        return
    model = load_step(p)
    blade = model.shapes["body_002"]
    radii = [16.2 + 0.2 * i for i in range(8)]
    layers = tuple(cylindrical_section(blade, r) for r in radii)
    params = FeatureFillParameters(
        bead_width_mm=0.4,
        wall_count=2,
        infill_fraction=0.20,
        top_solid_layers=2,
        bottom_solid_layers=2,
        infill_pattern="grid",
        infill_angle_deg=45.0,
    )
    plans = radial_feature_fill(layers, params)
    p_a, p_b = plans[3], plans[4]
    segs_a = [s for r in p_a.regions for s in r.infill_segments]
    segs_b = [s for r in p_b.regions for s in r.infill_segments]
    assert segs_a and segs_b
    assert all(len(r.local_skin_segments) == 0 for r in p_a.regions)
    assert all(len(r.local_skin_segments) == 0 for r in p_b.regions)

    r_ref = 0.5 * (min(radii) + max(radii))

    def _to_ref(pt: tuple[float, float, float], r: float) -> tuple[float, float]:
        return (r_ref * pt[0] / r, pt[1])

    def _pt_seg_dist(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> float:
        dx, dy = b[0] - a[0], b[1] - a[1]
        l2 = dx * dx + dy * dy
        t = max(0.0, min(1.0, ((px - a[0]) * dx + (py - a[1]) * dy) / l2)) if l2 > 1.0e-12 else 0.0
        return math.hypot(px - (a[0] + t * dx), py - (a[1] + t * dy))

    ref_a = [(_to_ref(s[0], p_a.z_mm), _to_ref(s[1], p_a.z_mm)) for s in segs_a]
    aligned = 0
    for s in segs_b:
        mid = _to_ref((0.5 * (s[0][0] + s[1][0]), 0.5 * (s[0][1] + s[1][1]), p_b.z_mm), p_b.z_mm)
        best = min(_pt_seg_dist(mid[0], mid[1], a0, a1) for a0, a1 in ref_a)
        if best <= 0.05:
            aligned += 1
    assert aligned / len(segs_b) >= 0.90, f"only {aligned}/{len(segs_b)} segments stacked in theta"


def test_robot_arm_low_z_table_clearance_tilt_and_rpy_rig_alignment() -> None:
    import math

    import numpy as np

    from five_axis_slicer.kinematics.robot_arm import (
        extract_robot_geometry,
        robot_arm_fk_matrices,
        rpy_deg_to_up_axis,
        solve_robot_arm_trajectory,
    )
    from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
    from five_axis_slicer.opengl_machine import MachineOverlayRenderer

    prof = robotic_arm_6axis_profile()
    geom = extract_robot_geometry(prof)
    pts = (
        ToolpathPoint(
            point_id="p_low",
            position=(20.0, 0.0, 8.0),
            tangent=(0.0, 1.0, 0.0),
            nozzle_axis=(-1.0, 0.0, 0.0),
            operation_id="op1",
            stage_id="st1",
            layer_id="L0",
            region_id="r0",
            point_type="deposition",
            extrusion_role="external_perimeter",
            bead_width_mm=0.4,
            layer_height_mm=0.2,
            material_volume_mm3=0.1,
            feedrate_mm_min=1200.0,
        ),
        ToolpathPoint(
            point_id="p_high",
            position=(20.0, 0.0, 55.0),
            tangent=(0.0, 1.0, 0.0),
            nozzle_axis=(-1.0, 0.0, 0.0),
            operation_id="op1",
            stage_id="st1",
            layer_id="L1",
            region_id="r0",
            point_type="deposition",
            extrusion_role="external_perimeter",
            bead_width_mm=0.4,
            layer_height_mm=0.2,
            material_volume_mm3=0.1,
            feedrate_mm_min=1200.0,
        ),
    )
    tp = GeneratedToolpath("tp-robot-tilt", "op1", "workpiece_build", pts, ())
    traj = solve_robot_arm_trajectory(tp, prof, tool_length_mm=12.5)
    assert any(i.code == "robot.table_clearance_tilted" for i in traj.issues)
    low_s, high_s = traj.samples[0], traj.samples[1]
    assert low_s.fk_position_error_mm < 1.0e-6
    wc_low = robot_arm_fk_matrices(low_s.joint_positions, geom)["j5_link"][:3, 3]
    assert float(wc_low[2]) >= 38.0
    fk_high = robot_arm_fk_matrices(high_s.joint_positions, geom)["tool_flange"][:3, :3]
    assert abs(float(fk_high[2, 2])) < 1.0e-6

    rig = MachineOverlayRenderer()
    rig.configure_for_bounds(
        ((-40.0, -40.0, 0.0), (40.0, 40.0, 60.0)),
        architecture="robotic_arm_6axis",
        machine_profile=prof,
    )
    a_d, b_d, c_d = -90.0, 0.0, 12.91
    rig.set_pose((15.0, 10.0, 30.0), a_d, c_d, b_deg=b_d)
    expected_up = rpy_deg_to_up_axis(a_d, b_d, c_d)
    actual_up = rig._head_xf[:3, 2].astype(np.float64)
    dot = max(-1.0, min(1.0, float(np.dot(actual_up, expected_up))))
    assert math.degrees(math.acos(dot)) < 0.1


def test_quick_sim_ipw_decimation_keeps_large_paths_fast() -> None:
    import numpy as np

    from five_axis_slicer.simulation.quick_sim_engine import _decimate_ipw_stream

    n = 100_000
    t = np.linspace(0.0, 20.0 * np.pi, n, dtype=np.float64)
    r = 25.0
    # Dense smooth helix (~0.016 mm step) -> should decimate heavily.
    pos = np.column_stack((r * np.cos(t), r * np.sin(t), t * 0.5))
    ax = np.zeros_like(pos)
    ax[:, 2] = -1.0
    dep_v = np.ones(n, dtype=np.uint8)
    dep_v[0] = 0
    dep_v[30_000:30_500] = 0
    rad_v = np.full(n, 0.2, dtype=np.float64)
    step_map = np.arange(n, dtype=np.int64)
    dp, da, dd, dr, dm = _decimate_ipw_stream(pos, ax, dep_v, rad_v, step_map, max_chord_mm=1.2)
    assert len(dp) < 35_000
    assert len(dp) == len(da) == len(dd) == len(dr) == len(dm)
    assert int(np.sum(dd[1:] != dd[:-1])) == int(np.sum(dep_v[1:] != dep_v[:-1]))
    assert bool(np.all(np.diff(dm) >= 0))


def test_head_table_bc_low_z_table_clearance_tilt() -> None:
    import math

    from five_axis_slicer.kinematics.general_5axis import solve_general_5axis_trajectory
    from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint

    prof = head_table_bc_profile()
    pts = (
        ToolpathPoint(
            point_id="bc_low",
            position=(20.0, 0.0, 12.0),
            tangent=(0.0, 1.0, 0.0),
            nozzle_axis=(-1.0, 0.0, 0.0),
            operation_id="op1",
            stage_id="st1",
            layer_id="L0",
            region_id="r0",
            point_type="deposition",
            extrusion_role="external_perimeter",
            bead_width_mm=0.4,
            layer_height_mm=0.2,
            material_volume_mm3=0.1,
            feedrate_mm_min=1200.0,
        ),
        ToolpathPoint(
            point_id="bc_high",
            position=(20.0, 0.0, 45.0),
            tangent=(0.0, 1.0, 0.0),
            nozzle_axis=(-1.0, 0.0, 0.0),
            operation_id="op1",
            stage_id="st1",
            layer_id="L1",
            region_id="r0",
            point_type="deposition",
            extrusion_role="external_perimeter",
            bead_width_mm=0.4,
            layer_height_mm=0.2,
            material_volume_mm3=0.1,
            feedrate_mm_min=1200.0,
        ),
    )
    tp = GeneratedToolpath("tp-bc-tilt", "op1", "workpiece_build", pts, ())
    traj = solve_general_5axis_trajectory(tp, prof, tool_length_mm=12.5)
    assert any(i.code == "bc.tilt_clamped_to_limit" for i in traj.issues)
    low_s, high_s = traj.samples[0], traj.samples[1]
    assert low_s.fk_position_error_mm < 1.0e-6
    assert abs(math.degrees(low_s.joint_positions["B"])) < 80.0
    assert abs(abs(math.degrees(high_s.joint_positions["B"])) - 90.0) < 0.1


def test_multi_part_accessibility_cone_and_step5_handoff() -> None:
    import math
    from pathlib import Path
    from types import SimpleNamespace

    from five_axis_slicer.gcode_preview import preview_from_generated_toolpath
    from five_axis_slicer.kinematics.general_5axis import solve_general_5axis_trajectory
    from five_axis_slicer.kinematics.orientation_avoidance import (
        _ipw_penetration,
        head_clearance_rings,
        optimize_collision_free_orientations,
    )
    from five_axis_slicer.kinematics.robot_arm import solve_robot_arm_trajectory
    from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
    from five_axis_slicer.step_loader import load_step
    from five_axis_slicer.ux.step5_handoff import _inspect_page_slice

    def _mk(pid: str, pos: tuple[float, float, float], axis: tuple[float, float, float], layer: str) -> ToolpathPoint:
        return ToolpathPoint(
            point_id=pid,
            position=pos,
            tangent=(0.0, 1.0, 0.0),
            nozzle_axis=axis,
            operation_id="op1",
            stage_id="st1",
            layer_id=layer,
            region_id="r0",
            point_type="deposition",
            extrusion_role="external_perimeter",
            bead_width_mm=0.4,
            layer_height_mm=0.2,
            material_volume_mm3=0.1,
            feedrate_mm_min=1200.0,
        )

    # 1. Build-plate + IPW wall obstacle avoidance via accessibility cone.
    wall_pts = tuple(_mk(f"w{k}", (-20.0, 0.0, 20.0 + 4.0 * k), (-1.0, 0.0, 0.0), "L0") for k in range(10))
    probe = _mk("p_hit", (5.0, 0.0, 48.0), (1.0, 0.0, 0.0), "L1")
    downs, adj = optimize_collision_free_orientations(
        (*wall_pts, probe), architecture="robotic_arm_6axis", tool_length_mm=12.5
    )
    assert adj >= 1
    assert math.dist(downs[-1], (1.0, 0.0, 0.0)) > 0.05
    voxels = {(int(math.floor(pt.position[0] / 8.0)), int(math.floor(pt.position[1] / 8.0)), int(math.floor(pt.position[2] / 8.0))) for pt in wall_pts}
    up_chosen = (-downs[-1][0], -downs[-1][1], -downs[-1][2])
    assert _ipw_penetration(probe.position, up_chosen, head_clearance_rings("robotic_arm_6axis", 12.5), voxels) == 0.0

    # 2. Step 5 handoff preserves solved trajectory RPY (not raw -90.0°).
    tp_low = GeneratedToolpath(
        "tp-handoff", "op1", "workpiece_build",
        (_mk("h0", (20.0, 0.0, 8.0), (-1.0, 0.0, 0.0), "L0"), _mk("h1", (20.0, 1.0, 8.0), (-1.0, 0.0, 0.0), "L0")),
        (),
    )
    r_prof = robotic_arm_6axis_profile()
    r_traj = solve_robot_arm_trajectory(tp_low, r_prof, tool_length_mm=12.5)
    raw_prev = preview_from_generated_toolpath(tp_low)
    mock_res = SimpleNamespace(gcode="G1 X20 Y0 Z8\n", gcode_preview=raw_prev, trajectory=r_traj)
    mock_ctrl = SimpleNamespace(
        operations=(SimpleNamespace(operation_id="op1"),),
        product_result=lambda _id: mock_res,
        product_state=lambda _id: SimpleNamespace(status="warning"),
    )
    payload = _inspect_page_slice(SimpleNamespace(controller=mock_ctrl), "freeform")
    assert payload is not None and payload.preview is not None
    segs = payload.preview.segments
    assert segs and abs(segs[-1].rotary_end["A"] - (-90.0)) > 5.0

    # 3. Multi-part verification across 3 real STEP benchmark models on both 6R and BC.
    bc_prof = head_table_bc_profile()
    for rel in (
        "example/benchmarks/02_twisted_blisk_impeller.step",
        "example/benchmarks/04_helical_rotary_mandrel.step",
        "example/benchmarks/05_indexed_overhang_bracket.step",
    ):
        path = Path(rel)
        if not path.is_file():
            continue
        model = load_step(path)
        assert model.bodies
        b_lo, b_hi = model.bounds.minimum, model.bounds.maximum
        cx, cy = 0.5 * (b_lo[0] + b_hi[0]), 0.5 * (b_lo[1] + b_hi[1])
        r_probe = max(12.0, 0.35 * max(b_hi[0] - b_lo[0], b_hi[1] - b_lo[1]))
        z_low = max(4.0, b_lo[2] + 6.0)
        z_hi = max(48.0, b_hi[2])
        mp_tp = GeneratedToolpath(
            f"tp-{path.stem}", "op1", "workpiece_build",
            (_mk("m0", (cx + r_probe, cy, z_low), (-1.0, 0.0, 0.0), "L0"), _mk("m1", (cx + r_probe, cy, z_hi), (-1.0, 0.0, 0.0), "L1")),
            (),
        )
        tr_r = solve_robot_arm_trajectory(mp_tp, r_prof, tool_length_mm=12.5)
        tr_bc = solve_general_5axis_trajectory(mp_tp, bc_prof, tool_length_mm=12.5)
        assert max(s.fk_position_error_mm for s in tr_r.samples) < 1.0e-6
        assert max(s.fk_position_error_mm for s in tr_bc.samples) < 1.0e-6
        assert any(i.code == "robot.table_clearance_tilted" for i in tr_r.issues)
        assert any(i.code == "bc.tilt_clamped_to_limit" for i in tr_bc.issues)
