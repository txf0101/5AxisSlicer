"""Cross-workbench generalization regression tests (Waves 2-5)."""

from __future__ import annotations

import math

import numpy as np

from five_axis_slicer.algorithms.planar.infill_patterns import (
    generate_pattern_infill,
    generate_pattern_polylines,
)
from five_axis_slicer.algorithms.planar.medial_thin_wall import is_unprintable_sliver
from five_axis_slicer.algorithms.planar.support import (
    SupportParameters,
    generate_support_plan,
)
from five_axis_slicer.algorithms.planar.region import PlanarRegion, PlanarSliceLayer
from five_axis_slicer.manufacturing.machine_catalog import corexy_ac_profile
from five_axis_slicer.manufacturing.planar_parameters import PlanarProcessParameters
from five_axis_slicer.simulation.python_ipw_fallback import python_ipw_collisions
from five_axis_slicer.ux.preview_color_legend import (
    PREVIEW_COLOR_MODES,
    compute_preview_channel_colors,
)
from five_axis_slicer.ux.step3_placement_viewport import (
    compute_align_rotary_axis_transform,
    compute_drop_to_bed_transform,
    compute_lay_on_face_transform,
)


def _square_region(size: float, z: float = 0.2, rid: str = "r0") -> PlanarRegion:
    outer = (
        (0.0, 0.0, z),
        (size, 0.0, z),
        (size, size, z),
        (0.0, size, z),
        (0.0, 0.0, z),
    )
    return PlanarRegion(region_id=rid, outer=outer, holes=())


def test_gyroid_polylines_reduce_retracts_and_concentric_exceeds_48_rings() -> None:
    reg = _square_region(40.0)
    kw = dict(
        bead_width_mm=0.45,
        infill_fraction=0.2,
        pattern="gyroid",
        base_angle_deg=0.0,
        alternate_angle_deg=90.0,
        layer_index=0,
        z_mm=0.2,
    )
    polys = generate_pattern_polylines(reg, **kw)
    segs = generate_pattern_infill(reg, **kw)
    assert len(polys) > 0
    assert len(segs) > len(polys) * 5

    wide = _square_region(120.0)
    rings = generate_pattern_polylines(
        wide,
        bead_width_mm=0.45,
        infill_fraction=0.5,
        pattern="concentric",
        base_angle_deg=0.0,
        alternate_angle_deg=90.0,
        layer_index=0,
        z_mm=0.2,
    )
    assert len(rings) > 48


def test_micro_sliver_warning_and_planar_params_roundtrip() -> None:
    tiny = _square_region(0.1)
    warn = is_unprintable_sliver(tiny, 0.45)
    assert warn is not None
    assert warn.code == "planar.micro_sliver_skipped"

    params = PlanarProcessParameters(
        layer_height_mm=0.2,
        bead_width_mm=0.45,
        wall_count=3,
        infill_pattern="gyroid",
        infill_density=0.25,
        support_placement="everywhere",
    )
    reloaded = PlanarProcessParameters.from_json(params.to_json())
    assert reloaded.wall_count == 3
    assert reloaded.infill_pattern == "gyroid"
    assert reloaded.support_placement == "everywhere"


def test_everywhere_support_handles_internal_overhang_without_error() -> None:
    # Lower solid block covers 0..20, gap 0.6..1.2, upper overhang roof at 1.4.
    base = _square_region(20.0, z=0.2)
    layers = [
        (0.2, (base,)),
        (0.4, (base,)),
        (0.6, (_square_region(4.0, z=0.6),)),
        (0.8, (_square_region(4.0, z=0.8),)),
        (1.0, (base,)),
    ]
    slice_layers = tuple(
        PlanarSliceLayer(layer_id=f"L{i}", z_mm=z, regions=regs)
        for i, (z, regs) in enumerate(layers)
    )
    plan = generate_support_plan(
        slice_layers,
        SupportParameters(
            layer_height_mm=0.2,
            overhang_angle_rad=math.radians(45.0),
            z_gap_mm=0.2,
            xy_gap_mm=0.2,
            placement="everywhere",
        ),
    )
    assert len(plan.layers) == 5
    assert not plan.diagnostics


def test_python_ipw_fallback_detects_table_collision() -> None:
    tp_pos = np.array([[0.0, 0.0, -2.0], [5.0, 0.0, -2.0]], dtype=np.float64)
    tp_axis = np.array([[0.0, 0.0, -1.0], [0.0, 0.0, -1.0]], dtype=np.float64)
    is_dep = np.array([1, 1], dtype=np.uint8)
    bead_rad = np.array([0.225, 0.225], dtype=np.float64)
    nozzle_rz = np.array([[0.35, 0.0], [2.0, 5.0]], dtype=np.float64)
    obs_bounds = np.empty((0, 6), dtype=np.float64)
    obs_is_sub = np.empty((0,), dtype=np.uint8)
    _checked, hits = python_ipw_collisions(
        tp_pos,
        tp_axis,
        tp_pos,
        tp_axis,
        is_dep,
        bead_rad,
        nozzle_rz,
        obs_bounds,
        obs_is_sub,
        0.5,
        True,
        False,
        table_z_limit=-0.05,
    )
    assert len(hits) >= 1
    assert hits[0][0] == 2


def test_step3_placement_helpers_and_5_mode_legend() -> None:
    eye = np.eye(4, dtype=np.float64)
    dropped = compute_drop_to_bed_transform(-5.0, eye)
    assert math.isclose(dropped[2, 3], 5.0, rel_tol=1e-6)

    laid = compute_lay_on_face_transform((1.0, 0.0, 0.0), (10.0, 0.0, 5.0), eye)
    normal_after = laid[:3, :3] @ np.array([1.0, 0.0, 0.0])
    assert np.allclose(normal_after, [0.0, 0.0, -1.0], atol=1e-6)

    aligned = compute_align_rotary_axis_transform((12.0, -4.0, 0.0), (0.0, 1.0, 0.0), eye)
    axis_after = aligned[:3, :3] @ np.array([0.0, 1.0, 0.0])
    assert np.allclose(axis_after, [0.0, 0.0, 1.0], atol=1e-6)

    sample = {
        "speed": np.array([10.0, 30.0, 60.0], dtype=np.float32),
        "layer_height": np.array([0.12, 0.2, 0.28], dtype=np.float32),
        "flow": np.array([1.0, 6.0, 12.0], dtype=np.float32),
        "tilt": np.array([0.0, 15.0, 35.0], dtype=np.float32),
        "role": np.array([0, 1, 2], dtype=np.int32),
    }
    for mode in PREVIEW_COLOR_MODES:
        mapping = compute_preview_channel_colors(sample, mode)
        assert mapping.colors.shape == (3, 3)
        assert mapping.vmax >= mapping.vmin
    assert corexy_ac_profile().joint_map["A"].joint_type == "rotary"
