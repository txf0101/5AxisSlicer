"""Tests for first-layer Skirt/Brim adhesion, Z-seam placement, and wipe-on-retract.
首层裙边/边缘粘附、接缝位置选择与回抽擦嘴功能测试。
"""

from __future__ import annotations

import math

from five_axis_slicer.algorithms.planar.adhesion import (
    AdhesionParameters,
    generate_adhesion_toolpath,
    prepend_adhesion_to_toolpath,
)
from five_axis_slicer.algorithms.planar.region import PlanarRegion, PlanarSliceLayer
from five_axis_slicer.algorithms.planar.seam_wipe import rotate_loop_to_seam, wipe_points_along_loop
from five_axis_slicer.algorithms.planar.zigzag import ZigzagParameters, generate_zigzag_toolpath
from five_axis_slicer.kinematics.xyzac import solve_xyzac_trajectory
from five_axis_slicer.manufacturing.controller_profile import OWN_AC_OFFLINE_CONTROLLER
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.manufacturing.resources import NozzleProfile
from five_axis_slicer.postprocessing.own_ac import postprocess_own_ac, readback_own_ac


def _square_layer(z_mm: float = 0.2) -> PlanarSliceLayer:
    outer = (
        (0.0, 0.0, z_mm),
        (10.0, 0.0, z_mm),
        (10.0, 10.0, z_mm),
        (0.0, 10.0, z_mm),
        (0.0, 0.0, z_mm),
    )
    return PlanarSliceLayer("layer_0", z_mm, (PlanarRegion("r0", outer, ()),))


def test_skirt_and_brim_expand_outward_and_pass_own_ac_readback():
    layer0 = _square_layer()
    skirt = generate_adhesion_toolpath(
        "op-adh",
        layer0,
        AdhesionParameters(adhesion_type="skirt", line_count=2, skirt_distance_mm=3.0),
    )
    brim = generate_adhesion_toolpath(
        "op-adh",
        layer0,
        AdhesionParameters(adhesion_type="brim", line_count=3),
    )
    assert len(skirt.points) > 0
    assert len(brim.points) > 0
    # Skirt should sit at least ~3.0 mm outside the [0, 10] square.
    assert min(p.position[0] for p in skirt.points) <= -3.0
    assert max(p.position[0] for p in skirt.points) >= 13.0
    # Brim sits right against the [0, 10] square (0.2 mm to 1.0 mm outside).
    assert -1.5 < min(p.position[0] for p in brim.points) < 0.0

    main_tp = generate_zigzag_toolpath(
        "op-adh",
        (layer0,),
        ZigzagParameters(line_spacing_mm=2.0, bead_width_mm=0.4, layer_height_mm=0.2),
    )
    combined = prepend_adhesion_to_toolpath(skirt, main_tp)
    assert len(combined.points) == len(skirt.points) + len(main_tp.points)

    machine = own_ac_profile()
    nozzle = NozzleProfile("n0", "0.4mm", 0.4, 1.75, length_mm=18.0)
    traj = solve_xyzac_trajectory(combined, machine, tool_length_mm=18.0)
    gcode = postprocess_own_ac(combined, traj, machine, nozzle, OWN_AC_OFFLINE_CONTROLLER)
    readback = readback_own_ac(gcode, combined, traj, machine, nozzle, OWN_AC_OFFLINE_CONTROLLER)
    assert readback.passed


def test_seam_modes_and_wipe_on_retract():
    # Triangle with one sharp corner at (5, 20) and obtuse/right corners at base.
    tri = ((0.0, 0.0), (10.0, 0.0), (5.0, 20.0), (0.0, 0.0))
    sharp = rotate_loop_to_seam(tri, "sharpest_corner")
    assert sharp[0] == (5.0, 20.0)
    assert sharp[-1] == (5.0, 20.0)

    aligned = rotate_loop_to_seam(tri, "aligned", reference_xy=(10.0, -5.0))
    assert aligned[0] == (10.0, 0.0)

    rand0 = rotate_loop_to_seam(tri, "random", layer_index=0)
    rand1 = rotate_loop_to_seam(tri, "random", layer_index=1)
    assert rand0[0] == rand0[-1]
    assert rand1[0] == rand1[-1]

    wipe = wipe_points_along_loop(sharp, 2.0)
    assert len(wipe) == 1
    assert math.isclose(math.dist(sharp[0], wipe[0]), 2.0, abs_tol=1e-6)

    # End-to-end Zigzag with seam_position + wipe_distance_mm adds extra zero-volume travel wipe.
    layer0 = _square_layer()
    no_wipe = generate_zigzag_toolpath(
        "op-w0",
        (layer0,),
        ZigzagParameters(line_spacing_mm=2.0, bead_width_mm=0.4, layer_height_mm=0.2),
    )
    with_wipe = generate_zigzag_toolpath(
        "op-w1",
        (layer0,),
        ZigzagParameters(
            line_spacing_mm=2.0,
            bead_width_mm=0.4,
            layer_height_mm=0.2,
            seam_position="aligned",
            wipe_distance_mm=1.5,
        ),
    )
    assert len(with_wipe.points) == len(no_wipe.points) + 1
