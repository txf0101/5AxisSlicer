"""Tests for shared FDM process G-code controls and print estimator.
共享 FDM 工艺 G-code 控制与打印估算模块测试。
"""

from __future__ import annotations

import pytest

from five_axis_slicer.algorithms.planar.region import PlanarRegion, PlanarSliceLayer
from five_axis_slicer.algorithms.planar.zigzag import ZigzagParameters, generate_zigzag_toolpath
from five_axis_slicer.kinematics.xyzac import solve_xyzac_trajectory
from five_axis_slicer.manufacturing.controller_profile import OWN_AC_OFFLINE_CONTROLLER
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.manufacturing.resources import NozzleProfile
from five_axis_slicer.postprocessing.own_ac import postprocess_own_ac, readback_own_ac
from five_axis_slicer.postprocessing.process_gcode import (
    ProcessGCodeSettings,
    apply_process_settings,
    estimate_print_metrics,
    unwrap_checked_process_gcode,
    wrap_process_gcode,
)


def _two_layer_toolpath():
    outer0 = ((0.0, 0.0, 0.2), (10.0, 0.0, 0.2), (10.0, 10.0, 0.2), (0.0, 10.0, 0.2), (0.0, 0.0, 0.2))
    outer1 = ((0.0, 0.0, 0.4), (10.0, 0.0, 0.4), (10.0, 10.0, 0.4), (0.0, 10.0, 0.4), (0.0, 0.0, 0.4))
    layers = (
        PlanarSliceLayer("layer_0", 0.2, (PlanarRegion("r0", outer0, ()),)),
        PlanarSliceLayer("layer_1", 0.4, (PlanarRegion("r0", outer1, ()),)),
    )
    return generate_zigzag_toolpath(
        "op-proc",
        layers,
        ZigzagParameters(
            line_spacing_mm=2.0,
            bead_width_mm=0.4,
            layer_height_mm=0.2,
            deposition_feedrate_mm_min=1800.0,
            travel_feedrate_mm_min=3600.0,
        ),
    )


def _nozzle() -> NozzleProfile:
    return NozzleProfile("n0", "0.4mm", 0.4, 1.75, length_mm=18.0)


def test_apply_process_settings_flow_first_layer_and_min_layer_time():
    tp = _two_layer_toolpath()
    settings = ProcessGCodeSettings(
        flow_ratio=0.95,
        first_layer_flow_ratio=1.10,
        first_layer_speed_factor=0.5,
        min_layer_time_s=15.0,
        min_feedrate_mm_min=120.0,
    )
    adjusted = apply_process_settings(tp, settings)

    # First layer flow scaled by 1.10; second layer flow scaled by 0.95.
    l0_orig = sum(p.material_volume_mm3 or 0.0 for p in tp.points if p.layer_id == "layer_0")
    l0_adj = sum(p.material_volume_mm3 or 0.0 for p in adjusted.points if p.layer_id == "layer_0")
    l1_orig = sum(p.material_volume_mm3 or 0.0 for p in tp.points if p.layer_id == "layer_1")
    l1_adj = sum(p.material_volume_mm3 or 0.0 for p in adjusted.points if p.layer_id == "layer_1")
    assert l0_adj == pytest.approx(l0_orig * 1.10, rel=1e-6)
    assert l1_adj == pytest.approx(l1_orig * 0.95, rel=1e-6)

    # Both layers slowed down so estimated time is >= 15s (or floored at min_feedrate).
    est_before = estimate_print_metrics(tp, _nozzle())
    est_after = estimate_print_metrics(adjusted, _nozzle())
    assert est_after.total_time_s > est_before.total_time_s
    assert est_after.layer_count == 2
    assert est_after.filament_length_mm > 0.0
    assert est_after.filament_mass_g > 0.0
    assert "Filament" in est_after.format_summary()


def test_wrap_process_gcode_fan_templates_and_strict_own_ac_readback():
    machine = own_ac_profile()
    nozzle = _nozzle()
    controller = OWN_AC_OFFLINE_CONTROLLER
    settings = ProcessGCodeSettings(
        flow_ratio=1.02,
        first_layer_speed_factor=0.6,
        fan_speed_percent=80.0,
        first_layer_fan_off=True,
        start_gcode_template="G28 ; home\n; nozzle {nozzle_c}C",
        end_gcode_template="G0 Z50 ; park",
    )
    tp = apply_process_settings(_two_layer_toolpath(), settings)
    traj = solve_xyzac_trajectory(tp, machine, tool_length_mm=nozzle.length_mm or 0.0)
    motion_gcode = postprocess_own_ac(tp, traj, machine, nozzle, controller)

    wrapped = wrap_process_gcode(
        motion_gcode, tp, settings, template_vars={"nozzle_c": 210}
    )
    assert "G28 ; home" in wrapped
    assert "; nozzle 210C" in wrapped
    assert "M107 ; PROCESS_FAN" in wrapped
    assert f"M106 S{settings.fan_pwm} ; PROCESS_FAN" in wrapped
    assert "G0 Z50 ; park" in wrapped

    recovered = unwrap_checked_process_gcode(wrapped)
    assert recovered == motion_gcode
    readback = readback_own_ac(recovered, tp, traj, machine, nozzle, controller)
    assert readback.passed
