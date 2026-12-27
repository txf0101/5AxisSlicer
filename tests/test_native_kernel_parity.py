"""Exact accuracy & parity tests for C++17 native and fast-path solver kernels."""

from __future__ import annotations

import math
from unittest import mock

import numpy as np

from five_axis_slicer.algorithms.planar.offset import inset_region, inset_region_multi
from five_axis_slicer.algorithms.planar.region import PlanarRegion
from five_axis_slicer.kinematics import _xyzac_rotary_accel as rot_accel
from five_axis_slicer.kinematics.xyzac import solve_xyzac_trajectory
from five_axis_slicer.manufacturing.controller_profile import OWN_AC_OFFLINE_CONTROLLER
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.manufacturing.resources import NozzleProfile
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from five_axis_slicer.postprocessing import tool_change_service as tcs
from five_axis_slicer.postprocessing.own_ac import postprocess_own_ac, readback_own_ac
from five_axis_slicer.validation import indexed_tube as itube


def _make_5axis_toolpath(n_layers: int = 8, pts_per_layer: int = 40) -> GeneratedToolpath:
    pts: list[ToolpathPoint] = []
    for lyr in range(n_layers):
        z = 0.2 + lyr * 0.25
        for j in range(pts_per_layer):
            ang = 2.0 * math.pi * j / pts_per_layer
            r = 18.0 + 2.0 * math.sin(3.0 * ang)
            # Include exact vertical singularity points when lyr == 0 and j < 3
            if lyr == 0 and j < 3:
                ax = (0.0, 0.0, -1.0)
            else:
                tilt = math.radians(15.0 + 8.0 * math.sin(ang))
                ax = (math.sin(tilt) * math.cos(ang), math.sin(tilt) * math.sin(ang), -math.cos(tilt))
            pt_type = "travel" if j == 0 else "deposition"
            pts.append(
                ToolpathPoint(
                    point_id=f"p_{lyr}_{j}",
                    position=(r * math.cos(ang), r * math.sin(ang), z),
                    tangent=(-math.sin(ang), math.cos(ang), 0.0),
                    nozzle_axis=ax,
                    operation_id="op-par",
                    stage_id="par",
                    layer_id=f"layer-{lyr:03d}",
                    region_id="r0",
                    point_type=pt_type,
                    extrusion_role="skin" if pt_type == "deposition" else "none",
                    feedrate_mm_min=3000.0 if pt_type == "travel" else 1200.0,
                    bead_width_mm=0.4 if pt_type == "deposition" else None,
                    layer_height_mm=0.25 if pt_type == "deposition" else None,
                    material_volume_mm3=0.04 if pt_type == "deposition" else 0.0,
                )
            )
    return GeneratedToolpath("tp-parity", "op-par", points=tuple(pts), events=())


def test_native_frustum_distance_matches_numpy_fallback() -> None:
    rng = np.random.default_rng(123)
    starts = rng.uniform(-25.0, 25.0, size=(2000, 3))
    ends = starts + rng.uniform(-2.0, 2.0, size=(2000, 3))
    tip = np.array([1.0, -2.0, 3.5], dtype=np.float64)
    axis = np.array([0.2, -0.1, 0.9746794344808963], dtype=np.float64)
    axis /= np.linalg.norm(axis)
    profile = ((0.4, 0.0), (2.5, 4.0), (5.0, 12.0))

    d_fast, h_fast = tcs._profile_to_segments_distance_batch(tip, axis, profile, starts, ends)
    with mock.patch.object(tcs, "native_profile_distance_batch", return_value=None):
        d_py, h_py = tcs._profile_to_segments_distance_batch(tip, axis, profile, starts, ends)

    assert float(np.max(np.abs(d_fast - d_py))) <= 1.0e-12
    # Contact height is resolved within the 28-step golden-section bracket (0.618^28 ≈ 1.4e-6).
    assert float(np.max(np.abs(h_fast - h_py))) <= 1.0e-5


def test_native_xyzac_rotary_matches_python_fallback() -> None:
    machine = own_ac_profile()
    tp = _make_5axis_toolpath(4, 40)

    traj_fast = solve_xyzac_trajectory(tp, machine, tool_length_mm=18.0)
    with mock.patch.object(rot_accel, "native_xyzac_rotary_batch", return_value=None):
        traj_py = solve_xyzac_trajectory(tp, machine, tool_length_mm=18.0)

    assert len(traj_fast.samples) == len(traj_py.samples)
    for sf, sp in zip(traj_fast.samples, traj_py.samples, strict=True):
        assert sf.singular == sp.singular
        for k in ("X", "Y", "Z", "A", "C"):
            assert abs(sf.joint_positions[k] - sp.joint_positions[k]) <= 1.0e-12


def test_native_ipw_collision_matches_python_fallback() -> None:
    nozzle = NozzleProfile(
        "n", "Nozzle", 0.4, 1.75, length_mm=18.0,
        outer_profile_rz_mm=((0.4, 0.0), (2.5, 4.0), (5.0, 12.0)),
    )
    tp = _make_5axis_toolpath(6, 40)
    obs = (itube.CollisionBox("bed", "substrate", (-50.0, -50.0, -5.0), (50.0, 50.0, 0.0)),)

    issues_fast, chk_fast = itube._collision_issues(tp, nozzle, obs, 0.5, check_ipw=True)
    with mock.patch.object(itube, "try_native_collision_issues", return_value=None):
        issues_py, chk_py = itube._collision_issues(tp, nozzle, obs, 0.5, check_ipw=True)

    assert chk_fast == chk_py
    sig_fast = [(i.code, i.object_id, i.context) for i in issues_fast]
    sig_py = [(i.code, i.object_id, i.context) for i in issues_py]
    assert sig_fast == sig_py


def test_inset_region_multi_matches_single_inset_region_on_holed_polygon() -> None:
    outer = ((0.0, 0.0, 1.0), (20.0, 0.0, 1.0), (20.0, 20.0, 1.0), (0.0, 20.0, 1.0), (0.0, 0.0, 1.0))
    hole1 = ((4.0, 4.0, 1.0), (4.0, 7.0, 1.0), (7.0, 7.0, 1.0), (7.0, 4.0, 1.0), (4.0, 4.0, 1.0))
    hole2 = ((13.0, 13.0, 1.0), (13.0, 16.0, 1.0), (16.0, 16.0, 1.0), (16.0, 13.0, 1.0), (13.0, 13.0, 1.0))
    reg = PlanarRegion("r-holed", outer, (hole1, hole2))
    dists = (0.2, 0.6, 0.8)

    multi = inset_region_multi(reg, dists)
    for d, (islands_m, err_m) in zip(dists, multi, strict=True):
        assert err_m is None
        islands_s = inset_region(reg, d)
        assert islands_m == islands_s


def test_own_ac_fast_readback_catches_tampering_and_tight_tolerance() -> None:
    machine = own_ac_profile()
    nozzle = NozzleProfile("n", "Nozzle", 0.4, 1.75, length_mm=18.0, outer_profile_rz_mm=((0.4, 0.0), (2.5, 4.0)))
    tp = _make_5axis_toolpath(2, 20)
    traj = solve_xyzac_trajectory(tp, machine, tool_length_mm=18.0)

    gcode = postprocess_own_ac(tp, traj, machine, nozzle, OWN_AC_OFFLINE_CONTROLLER)
    rb = readback_own_ac(gcode, tp, traj, machine, nozzle, OWN_AC_OFFLINE_CONTROLLER)
    assert rb.passed

    # Tamper a single X coordinate by 0.01 mm — fast readback MUST catch it!
    lines = gcode.splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("G1 ") and " X" in ln:
            parts = ln.split()
            for j, tok in enumerate(parts):
                if tok.startswith("X"):
                    parts[j] = f"X{float(tok[1:]) + 0.01:.6f}"
                    break
            lines[i] = " ".join(parts)
            break
    tampered = "\n".join(lines) + "\n"
    rb_bad = readback_own_ac(tampered, tp, traj, machine, nozzle, OWN_AC_OFFLINE_CONTROLLER)
    assert not rb_bad.passed
    assert "command_stream_mismatch" in rb_bad.issues
    assert any(code.endswith(":X") for code in rb_bad.issues)
