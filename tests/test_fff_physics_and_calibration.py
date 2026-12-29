"""Regression tests for FFF extrusion physics, filament sizing, and pivot calibration."""

from __future__ import annotations

import math

import numpy as np
import pytest

from five_axis_slicer.manufacturing.fff_physics import (
    ColdGraftingInterfaceSpec,
    cap_feedrate_by_volumetric_flow,
    extrusion_e_mm,
    filament_area_mm2,
    max_nongouging_tilt_rad,
    scale_nozzle_outer_profile,
    solid_line_spacing_mm,
    stadium_area_mm2,
)
from five_axis_slicer.manufacturing.machine_catalog import corexy_ac_profile
from five_axis_slicer.manufacturing.pivot_calibration import (
    PivotProbeSample,
    apply_pivot_calibration_to_machine,
    solve_pivot_eccentricity_from_probes,
)
from five_axis_slicer.manufacturing.resources import NozzleProfile
from five_axis_slicer.postprocessing.gcode_contract import (
    filament_area_mm2_for_setup,
    filament_diameter_mm_for_setup,
)


def _rodrigues(axis: tuple[float, float, float], deg: float) -> np.ndarray:
    u = np.asarray(axis, dtype=np.float64)
    u = u / np.linalg.norm(u)
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    k = np.array([[0.0, -u[2], u[1]], [u[2], 0.0, -u[0]], [-u[1], u[0], 0.0]])
    return c * np.eye(3) + s * k + (1.0 - c) * np.outer(u, u)


def test_stadium_area_and_solid_line_spacing() -> None:
    area = stadium_area_mm2(0.45, 0.2)
    expected = 0.45 * 0.2 - (1.0 - math.pi / 4.0) * 0.2 * 0.2
    assert math.isclose(area, expected, rel_tol=1e-9)
    assert math.isclose(stadium_area_mm2(0.1, 0.2), (math.pi / 4.0) * 0.1 * 0.2, rel_tol=1e-9)
    assert stadium_area_mm2(0.0, 0.2) == 0.0
    spacing = solid_line_spacing_mm(0.45, 0.2)
    assert math.isclose(spacing, 0.45 - (1.0 - math.pi / 4.0) * 0.2, rel_tol=1e-9)
    assert spacing < 0.45


def test_filament_diameter_ratio_and_resolution_order() -> None:
    e_175 = extrusion_e_mm(10.0, 0.45, 0.2, 1.75)
    e_285 = extrusion_e_mm(10.0, 0.45, 0.2, 2.85)
    assert math.isclose(e_175 / e_285, (2.85 / 1.75) ** 2, rel_tol=1e-6)
    from types import SimpleNamespace

    from five_axis_slicer.manufacturing.resources import SourceReference

    src = SourceReference(
        title="Test",
        url="https://local.5axissclicer/test",
        revision="v1",
        file_path="test",
        sha256="0" * 64,
    )
    nozzle = NozzleProfile(
        resource_id="test.noz.v1",
        display_name="Test 0.4",
        orifice_diameter_mm=0.4,
        filament_diameter_mm=1.75,
        interface="M6",
        length_mm=12.5,
        construction_material="brass",
        temperature_limit_c=300.0,
        outer_profile_rz_mm=((0.35, 0.0), (1.4, 2.5), (3.2, 12.5)),
        source=src,
    )
    mat_285 = SimpleNamespace(filament_diameter_mm=2.85)
    assert math.isclose(filament_diameter_mm_for_setup(nozzle, mat_285), 2.85, rel_tol=1e-9)
    assert math.isclose(
        filament_area_mm2_for_setup(nozzle, mat_285), filament_area_mm2(2.85), rel_tol=1e-9
    )
    assert math.isclose(filament_diameter_mm_for_setup(nozzle, None), 1.75, rel_tol=1e-9)


def test_volumetric_flow_cap_and_nongouging_tilt_and_grafting_spec() -> None:
    capped = cap_feedrate_by_volumetric_flow(12000.0, 0.45, 0.2, 12.0)
    expected_mm_min = (12.0 / stadium_area_mm2(0.45, 0.2)) * 60.0
    assert capped < 12000.0
    assert math.isclose(capped, expected_mm_min, rel_tol=1e-6)
    gamma = max_nongouging_tilt_rad(0.5, 0.2, 0.2)
    assert 0.0 < gamma <= math.radians(45.0)
    spec = ColdGraftingInterfaceSpec()
    assert ColdGraftingInterfaceSpec.from_json(spec.to_json()) == spec


def test_custom_nozzle_outer_profile_steps_preserved_on_scale() -> None:
    custom_rz = ((0.35, 0.0), (1.0, 1.8), (3.5, 6.0), (6.0, 9.0), (6.0, 12.5))
    scaled = scale_nozzle_outer_profile(custom_rz, orifice_mm=0.4, length_mm=20.0)
    assert len(scaled) == len(custom_rz)
    assert math.isclose(scaled[-1][1], 20.0, rel_tol=1e-6)
    assert scaled[3][0] == 6.0


def test_pivot_calibration_recovers_exact_synthetic_eccentricity() -> None:
    p_pivot_true = np.array([1.25, -0.85, 0.45], dtype=np.float64)
    p_pin_local = np.array([18.0, -7.0, 12.0], dtype=np.float64)
    axes = [("A", (1.0, 0.0, 0.0)), ("C", (0.0, 0.0, 1.0))]
    angles = [
        {"A": 0.0, "C": 0.0},
        {"A": 0.0, "C": 90.0},
        {"A": 0.0, "C": 180.0},
        {"A": 0.0, "C": 270.0},
        {"A": 30.0, "C": 35.0},
        {"A": -35.0, "C": 140.0},
    ]
    probes = []
    for ang in angles:
        rot = _rodrigues((1.0, 0.0, 0.0), ang["A"]) @ _rodrigues((0.0, 0.0, 1.0), ang["C"])
        xyz = p_pivot_true + rot @ (p_pin_local - p_pivot_true)
        probes.append(PivotProbeSample((float(xyz[0]), float(xyz[1]), float(xyz[2])), ang))
    res = solve_pivot_eccentricity_from_probes(probes, axes)
    assert np.allclose(res.pivot_offset_mm, p_pivot_true, atol=1e-6)
    assert np.allclose(res.pin_local_mm, p_pin_local, atol=1e-6)
    assert res.rms_error_mm < 1e-6

    with pytest.raises(ValueError):
        solve_pivot_eccentricity_from_probes(probes[:3], axes)

    calibrated = apply_pivot_calibration_to_machine(corexy_ac_profile(), res)
    a_joint = calibrated.joint_map["A"]
    assert np.allclose(a_joint.rotation_center_mm, p_pivot_true, atol=1e-6)
