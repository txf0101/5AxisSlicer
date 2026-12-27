"""Full 5x5 permutation matrix test: All 5 Machine Architectures x All 5 Workbenches
on real STEP models — verifying IK/FK round-trip, G-code postprocessing/transpilation,
simulation engine, and 3D MachineOverlayRenderer TCP alignment.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from five_axis_slicer.gcode_preview import preview_from_generated_toolpath
from five_axis_slicer.kinematics.rotary import solve_prescribed_rotary_trajectory
from five_axis_slicer.kinematics.xyzac import solve_xyzac_trajectory
from five_axis_slicer.manufacturing.machine_catalog import (
    HardwareOutputConfig,
    corexy_ac_profile,
    head_table_bc_profile,
    i3_ac_profile,
    infer_machine_architecture,
    robotic_arm_6axis_profile,
)
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from five_axis_slicer.opengl_machine import MachineOverlayRenderer
from five_axis_slicer.postprocessing.firmware_post import transpile_gcode_for_hardware
from five_axis_slicer.postprocessing.own_ac import postprocess_own_ac, readback_own_ac
from five_axis_slicer.postprocessing.transition_multi_arch import controller_profile_for_machine
from five_axis_slicer.simulation.quick_sim_engine import run_quick_simulation
from five_axis_slicer.step_loader import load_step
from five_axis_slicer.manufacturing.resources import NozzleProfile, SourceReference

_ROOT = Path(__file__).resolve().parents[1]


def _make_nozzle() -> NozzleProfile:
    import hashlib

    src = SourceReference(
        title="Matrix test nozzle",
        url="https://local.5axissclicer/test",
        revision="v1",
        file_path="matrix",
        sha256=hashlib.sha256(b"matrix-nozzle").hexdigest(),
    )
    return NozzleProfile(
        resource_id="test.nozzle.04",
        display_name="0.4 mm Test",
        orifice_diameter_mm=0.4,
        filament_diameter_mm=1.75,
        interface="M6",
        length_mm=12.5,
        construction_material="brass",
        temperature_limit_c=300.0,
        outer_profile_rz_mm=((0.35, 0.0), (2.2, 3.0), (3.0, 12.5)),
        source=src,
    )


def _sample_pts_from_model(
    step_rel: str,
    wb: str,
) -> tuple[GeneratedToolpath, dict[str, float]]:
    """Load real STEP model and build a workbench-representative valid Toolpath."""
    model = load_step(_ROOT / step_rel)
    bb = model.bounds
    assert bb is not None
    cx = 0.5 * (bb.minimum[0] + bb.maximum[0])
    cy = 0.5 * (bb.minimum[1] + bb.maximum[1])
    z0 = bb.minimum[2]
    # Keep test trajectories cleanly inside every built-in machine envelope.
    r_max = min(22.0, max(8.0, 0.25 * min(bb.maximum[0] - bb.minimum[0], bb.maximum[1] - bb.minimum[1])))
    pts: list[ToolpathPoint] = []
    phases: dict[str, float] = {}
    for i in range(18):
        th = i * 0.28
        if wb == "planar":
            pos = ((i - 8.5) * 2.5, 4.0 * math.sin(i * 0.6), max(0.2, z0 + 2.0 + (i // 6) * 0.4))
            ax = (0.0, 0.0, -1.0)
        elif wb == "curve":
            pos = (r_max * math.cos(th), r_max * math.sin(th), max(0.2, z0 + 6.0 + 3.0 * math.sin(th)))
            tilt = 0.35 * math.sin(th)
            ax = (-math.sin(tilt) * math.cos(th), -math.sin(tilt) * math.sin(th), -math.cos(tilt))
        elif wb == "freeform":
            pos = (r_max * math.cos(th), r_max * math.sin(th), max(0.2, z0 + 8.0 + 0.6 * i))
            tilt = 0.42
            ax = (-math.sin(tilt) * math.cos(th), -math.sin(tilt) * math.sin(th), -math.cos(tilt))
        elif wb == "rotary":
            pos = (r_max * math.cos(th), r_max * math.sin(th), max(1.0, z0 + 10.0 + 0.5 * i))
            tilt = 0.55
            ax = (-math.sin(tilt) * math.cos(th), -math.sin(tilt) * math.sin(th), -math.cos(tilt))
        else:  # tube
            pos = (cx * 0.0 + r_max * 0.8 * math.cos(th), cy * 0.0 + r_max * 0.8 * math.sin(th), max(2.0, 12.0 + i * 1.2))
            tilt = 0.32
            ax = (-math.sin(tilt) * math.cos(th), -math.sin(tilt) * math.sin(th), -math.cos(tilt))
        n_len = math.sqrt(ax[0] ** 2 + ax[1] ** 2 + ax[2] ** 2)
        ax = (ax[0] / n_len, ax[1] / n_len, ax[2] / n_len)
        pid = f"{wb}-p{i}"
        pts.append(
            ToolpathPoint(
                point_id=pid,
                position=pos,
                tangent=(-math.sin(th), math.cos(th), 0.0),
                nozzle_axis=ax,
                operation_id=f"op-{wb}",
                layer_id=f"L{i // 6}",
                stage_id="matrix",
                region_id="r0",
                point_type="deposition",
                extrusion_role="perimeter",
                feedrate_mm_min=900.0,
                bead_width_mm=0.4,
                layer_height_mm=0.2,
                material_volume_mm3=0.08,
            )
        )
        phases[pid] = th
    return GeneratedToolpath.create_trusted(f"tp-{wb}", f"op-{wb}", "build", tuple(pts), ()), phases


_MACHINES = (
    ("own_ac_fdm", own_ac_profile, "klipper_5axis"),
    ("corexy_ac", corexy_ac_profile, "klipper_5axis"),
    ("i3_ac", i3_ac_profile, "rrf_duet_5axis"),
    ("head_table_bc", head_table_bc_profile, "klipper_5axis"),
    ("robotic_arm_6axis", robotic_arm_6axis_profile, "robot_6axis_am"),
)

_WORKBENCHES = (
    ("planar", "example/benchmarks/05_indexed_overhang_bracket.step"),
    ("curve", "example/benchmarks/02_twisted_blisk_impeller.step"),
    ("freeform", "example/benchmarks/03_singularity_saddle_dome.step"),
    ("rotary", "example/benchmarks/04_helical_rotary_mandrel.step"),
    ("tube", "example/benchmarks/01_sbend_spatial_tube.step"),
)


@pytest.mark.parametrize("mach_key,mach_fn,fw_key", _MACHINES)
@pytest.mark.parametrize("wb,step_rel", _WORKBENCHES)
def test_5x5_machine_workbench_matrix(mach_key: str, mach_fn, fw_key: str, wb: str, step_rel: str) -> None:
    if not (_ROOT / step_rel).is_file():
        pytest.skip(f"Missing benchmark model: {step_rel}")
    machine = mach_fn()
    nozzle = _make_nozzle()
    tp, phases = _sample_pts_from_model(step_rel, wb)
    arch = infer_machine_architecture(machine)
    assert arch == ("corexy_ac" if mach_key == "own_ac_fdm" else mach_key)

    # 1. Solve IK trajectory (prescribed rotary phase for Rotary workbench!).
    if wb == "rotary":
        traj = solve_prescribed_rotary_trajectory(
            tp, machine, prescribed_angles_rad=phases, angular_velocity_rad_s=1.0, tool_length_mm=12.5
        )
    else:
        traj = solve_xyzac_trajectory(tp, machine, tool_length_mm=12.5)
    assert len(traj.samples) == len(tp.points)
    max_pos_err = max(s.fk_position_error_mm for s in traj.samples)
    max_ang_err = max(s.fk_orientation_error_rad for s in traj.samples)
    assert max_pos_err < 1e-3, f"{mach_key} x {wb}: fk pos err {max_pos_err}"
    assert max_ang_err < 1e-3, f"{mach_key} x {wb}: fk ang err {max_ang_err}"

    # 2. Strict offline G-code postprocessing + readback!
    ctrl = controller_profile_for_machine(machine)
    gcode = postprocess_own_ac(tp, traj, machine, nozzle, ctrl)
    rb = readback_own_ac(gcode, tp, traj, machine, nozzle, ctrl)
    assert rb.passed, f"{mach_key} x {wb}: readback failed: {rb.issues}"

    # 3. Firmware dialect transpilation!
    cfg = HardwareOutputConfig(firmware_key=fw_key)
    fw_gcode = transpile_gcode_for_hardware(gcode, machine, cfg)
    assert f"; FIRMWARE_DIALECT {fw_key}" in fw_gcode

    # 4. Preview + Quick Simulation Engine!
    pre = preview_from_generated_toolpath(tp, trajectory=traj)
    rep = run_quick_simulation(pre, machine_profile=machine, nozzle_profile=nozzle, architecture=arch)
    assert rep.checked_steps == len(tp.points) - 1

    # 5. 3D MachineOverlayRenderer TCP alignment!
    rig = MachineOverlayRenderer()
    rig.enabled = True
    rig.configure_for_bounds(pre.bounds, nozzle, architecture=arch, machine_profile=machine)
    last_pt = tp.points[-1].position
    rig.set_pose(last_pt, a_deg=15.0, c_deg=30.0)
    expected = (rig.workpiece_matrix @ np.array([*last_pt, 1.0], dtype=np.float32))[:3]
    np.testing.assert_allclose(np.array(rig.tcp_machine), expected, atol=1e-2)
