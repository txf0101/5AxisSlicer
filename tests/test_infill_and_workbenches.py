"""End-to-end tests for multi-pattern sparse infill, GIF tooltips, section cuts, and all 5 workbenches."""

from __future__ import annotations

import math
from pathlib import Path

import pytest
from PIL import Image
from PyQt5.QtWidgets import QApplication

from five_axis_slicer.algorithms.planar.feature_fill import FeatureFillParameters, plan_feature_fill
from five_axis_slicer.algorithms.planar.feature_toolpath import (
    FeatureToolpathParameters,
    generate_feature_toolpath,
)
from five_axis_slicer.algorithms.planar.infill_patterns import (
    INFILL_PATTERNS,
    generate_pattern_infill,
)
from five_axis_slicer.algorithms.planar.region import PlanarRegion, slice_planar_layers
from five_axis_slicer.algorithms.planar.substrate import generate_substrate_toolpath
from five_axis_slicer.step_loader import load_step
from five_axis_slicer.postprocessing.infill_bridge import (
    get_active_infill_settings,
    use_infill_settings,
)
from five_axis_slicer.ux.glossary import lookup_glossary_entry

ROOT = Path(__file__).resolve().parents[1]
BENCH_DIR = ROOT / "example" / "benchmarks"
GIF_DIR = ROOT / "src" / "five_axis_slicer" / "ux" / "glossary_gifs"


def _square_with_hole_region(size: float = 40.0, hole_r: float = 6.0, z: float = 2.0) -> PlanarRegion:
    half = size * 0.5
    outer = (
        (-half, -half, z),
        (half, -half, z),
        (half, half, z),
        (-half, half, z),
        (-half, -half, z),
    )
    hole_pts = [
        (hole_r * math.cos(2.0 * math.pi * k / 16), hole_r * math.sin(2.0 * math.pi * k / 16), z)
        for k in range(16)
    ]
    hole = (*hole_pts, hole_pts[0])
    return PlanarRegion("reg-0", outer, (hole,))


@pytest.mark.parametrize("pattern", INFILL_PATTERNS)
def test_all_six_infill_patterns_clip_cleanly_around_holes(pattern: str) -> None:
    region = _square_with_hole_region()
    segs = generate_pattern_infill(
        region,
        bead_width_mm=0.42,
        infill_fraction=0.20,
        pattern=pattern,
        base_angle_deg=45.0,
        alternate_angle_deg=90.0,
        layer_index=3,
        z_mm=2.0,
    )
    assert len(segs) >= 4, f"Pattern {pattern!r} produced too few segments: {len(segs)}"
    # Every segment midpoint must stay strictly inside the 40x40 outer box and outside the r=6 hole.
    for a, b in segs:
        mx, my = 0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1])
        assert abs(mx) <= 20.05 and abs(my) <= 20.05
        assert math.hypot(mx, my) >= 5.75


def test_new_infill_and_section_cut_glossary_gifs_and_tooltips() -> None:
    expected_gifs = (
        "infill_patterns.gif",
        "shell_top_bottom.gif",
        "infill_overlap.gif",
        "section_cut.gif",
    )
    for name in expected_gifs:
        path = GIF_DIR / name
        assert path.is_file(), f"Missing glossary GIF: {path}"
        with Image.open(path) as im:
            assert im.size == (220, 116)
            assert getattr(im, "n_frames", 1) >= 6

    for label in (
        "外墙圈数:",
        "顶部壳体层数:",
        "底部壳体层数:",
        "稀疏填充密度:",
        "稀疏填充图案:",
        "填充方向:",
        "填充/墙重叠:",
        "剖面方式",
        "Sparse Infill Pattern:",
        "Top Shell Layers:",
        "Infill/Wall Overlap:",
        "Section Cut",
    ):
        entry = lookup_glossary_entry(label)
        assert entry is not None, f"Missing glossary entry for label: {label!r}"
        assert entry.gif_name and (GIF_DIR / entry.gif_name).is_file()


def test_benchmark_step_parts_slice_with_shells_and_sparse_infill_patterns() -> None:
    bracket = BENCH_DIR / "05_indexed_overhang_bracket.step"
    if not bracket.is_file():
        pytest.skip("benchmark STEP fixtures unavailable")

    model = load_step(bracket)
    body_id = model.bodies[0].body_id
    assert model.bounds is not None
    z0 = model.bounds.minimum[2] + 0.4
    layers = slice_planar_layers(model, (body_id,), first_layer_z_mm=z0, layer_height_mm=0.8)
    assert len(layers) >= 6

    for pattern in ("grid", "gyroid", "honeycomb"):
        filled = plan_feature_fill(
            layers,
            FeatureFillParameters(
                bead_width_mm=0.42,
                wall_count=2,
                infill_fraction=0.20,
                top_solid_layers=2,
                bottom_solid_layers=2,
                infill_pattern=pattern,
                infill_angle_deg=45.0,
                infill_overlap_fraction=0.15,
            ),
        )
        tp = generate_feature_toolpath(
            f"bench-{pattern}",
            filled,
            FeatureToolpathParameters(bead_width_mm=0.42, layer_height_mm=0.8),
            stage_prefix="planar",
        )
        roles = {pt.extrusion_role for pt in tp.points if pt.point_type == "deposition"}
        assert "external_perimeter" in roles
        assert "infill" in roles
        assert "skin" in roles or "solid_infill" in roles

    # Also verify substrate / hub slicing obeys active infill settings via infill_bridge.
    blisk = BENCH_DIR / "02_twisted_blisk_impeller.step"
    if blisk.is_file():
        bmodel = load_step(blisk)
        largest = max(bmodel.bodies, key=lambda b: b.volume)
        with use_infill_settings(
            {
                "wall_loops": 2,
                "top_shell_layers": 2,
                "bottom_shell_layers": 2,
                "infill_density_percent": 20,
                "infill_pattern": "grid",
                "infill_angle_deg": 45.0,
                "infill_wall_overlap_percent": 15,
            }
        ):
            active = get_active_infill_settings()
            assert active is not None
            hub_tp = generate_substrate_toolpath(
                bmodel,
                largest.body_id,
                "blisk-hub",
                FeatureToolpathParameters(bead_width_mm=0.42, layer_height_mm=1.0),
                fill_parameters=active.to_feature_fill_parameters(0.42),
            )
            hub_roles = {pt.extrusion_role for pt in hub_tp.points if pt.point_type == "deposition"}
            assert "external_perimeter" in hub_roles
            assert "infill" in hub_roles


def test_all_five_workbenches_mount_upgraded_strength_tab_and_sync_benchmark_parts() -> None:
    from five_axis_slicer.ui import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow(http_port=0)
    try:
        # Activate Step 4 mode on Tube workbench so its craft_panel is mounted too.
        window.tube_page.set_step4_slicing_mode(True)
        # All 5 workbenches must have a live PrintCraftPanel with the upgraded shell/infill controls.
        wb_pages = (
            ("planar", window.planar_page),
            ("curve", window.curve_page),
            ("freeform", window.freeform_page),
            ("rotary", window.rotary_page),
            ("tube", window.tube_page),
        )
        for key, page in wb_pages:
            craft = getattr(page, "craft_panel", None)
            assert craft is not None, f"{key} workbench missing craft_panel"
            for attr in (
                "wall_loops_spin",
                "top_shells_spin",
                "bottom_shells_spin",
                "density_spin",
                "infill_pattern_combo",
                "infill_angle_spin",
                "infill_overlap_spin",
            ):
                assert hasattr(craft, attr), f"{key} craft_panel missing {attr}"

        # Changing pattern & wall loops in Planar broadcasts live to all 5 workbenches & infill_bridge!
        p_craft = window.planar_page.craft_panel
        gyroid_idx = p_craft.infill_pattern_combo.findData("gyroid")
        assert gyroid_idx >= 0
        p_craft.infill_pattern_combo.setCurrentIndex(gyroid_idx)
        p_craft.wall_loops_spin.setValue(3)
        p_craft.density_spin.setValue(25)
        app.processEvents()

        for key, page in wb_pages:
            assert page.craft_panel.infill_pattern_combo.currentData() == "gyroid", key
            assert page.craft_panel.wall_loops_spin.value() == 3, key
            assert page.craft_panel.density_spin.value() == 25, key

        active = get_active_infill_settings()
        assert active is not None
        assert active.infill_pattern == "gyroid"
        assert active.wall_loops == 3
        assert active.infill_density_percent == 25

        # Smoke-load all 5 benchmark STEP models cleanly via load_step_model.
        for name in (
            "01_sbend_spatial_tube.step",
            "02_twisted_blisk_impeller.step",
            "03_singularity_saddle_dome.step",
            "04_helical_rotary_mandrel.step",
            "05_indexed_overhang_bracket.step",
        ):
            step_path = BENCH_DIR / name
            if step_path.is_file():
                m = load_step(step_path)
                assert len(m.bodies) >= 1
    finally:
        window.close()
        app.processEvents()
