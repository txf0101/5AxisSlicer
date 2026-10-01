"""Independent volume, rounded-boundary and temporal subdivision checks."""

from dataclasses import replace
import math

import numpy as np
import pytest

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.simulation.bead_geometry import BeadSweep, mesh_volume
from five_axis_slicer.simulation.bead_geometry import _slice_loft
from five_axis_slicer.simulation.geometry import CollisionBody, CollisionGeometry, mesh_is_watertight
from five_axis_slicer.simulation.material import DepositStep, MaterialLedger
from five_axis_slicer.simulation.static_collision import FCLStaticBackend


def _step():
    return DepositStep(7, (0, 0, 0), (2, 0, 0), "w", "layer", "extrude",
                       0.2, 0.5, 0.3, (0, 0, 1), 0.5, 0.1, (0, 0, 1),
                       "rounded_ruled_v2")


def test_volume_and_birth_order_do_not_change_with_subdivision():
    totals = []
    fitted_widths = []
    for maximum in (4.0, 1.0, 0.4):
        ledger = MaterialLedger(max_substep_mm=maximum)
        seen = []
        beads = ledger.apply(_step(), lambda previous, lo, hi:
                             seen.append((len(previous), lo, hi)))
        volumes = []
        for bead in beads:
            geometry = bead.collision_geometry()
            assert mesh_is_watertight(geometry.vertices_mm, geometry.triangles)
            volumes.append(mesh_volume(geometry.vertices_mm, geometry.triangles))
            assert volumes[-1] == pytest.approx(bead.material_mm3, abs=1e-10)
            assert bead.born_segment_index == 7
        assert [n for n, _, _ in seen] == list(range(len(beads)))
        assert sum(bead.material_mm3 for bead in beads) == pytest.approx(0.2, abs=1e-10)
        totals.append(sum(volumes))
        fitted_widths.append(beads[0].sweep.width_adjust_mm)
    assert totals == pytest.approx([0.2] * 3, abs=1e-10)
    assert fitted_widths == pytest.approx([fitted_widths[0]] * 3, abs=1e-12)


def test_varying_sections_match_independent_polygon_area_integral():
    bead = MaterialLedger(max_substep_mm=4).apply(_step())[0]
    sweep = bead.sweep
    # The semicircles use 16 chords each. Their combined polygon area is
    # n*r^2*sin(pi/n), independent of the production triangulation.
    polygon_circle = 16 / 4 * math.sin(math.pi / 16)
    h0, h1 = 0.1, 0.3
    mean_h = (h0 + h1) / 2
    mean_h2 = (h0 * h0 + h0 * h1 + h1 * h1) / 3
    expected = 2 * ((0.5 + sweep.width_adjust_mm) * mean_h
                    - (1 - polygon_circle) * mean_h2)
    assert expected == pytest.approx(0.2, abs=1e-10)


def test_rounded_corner_excludes_box_false_positive():
    step = replace(_step(), material_mm3=0.2, start_height_mm=0.2,
                   height_mm=0.2)
    bead = MaterialLedger(max_substep_mm=4).apply(step)[0]
    rounded = bead.collision_geometry()
    transform = RigidTransform.from_translation((0, 0, 0),
                                                source_frame="bead", target_frame="machine")
    corner = CollisionBody("corner", "w", "workpiece", CollisionGeometry("sphere", (0.005,)),
                           RigidTransform.from_translation(
                               (0, bead.width_mm / 2 - 0.005, 0.095),
                               source_frame="corner", target_frame="machine"))
    backend = FCLStaticBackend()
    box = CollisionBody("bead", "w", "workpiece",
                        CollisionGeometry("box", (2, bead.width_mm, 0.2)), transform)
    assert backend.query(box, corner).classification == "collision"
    assert backend.query(replace(box, geometry=rounded), corner).classification == "separated"


def test_varying_normals_keep_material_volume_and_rigid_invariance():
    step = replace(_step(), start_normal_link=(0.1, 0, 1), normal_link=(-0.1, 0.2, 1))
    beads = MaterialLedger(max_substep_mm=0.4).apply(step)
    assert sum(b.material_mm3 for b in beads) == pytest.approx(0.2, abs=1e-9)
    rotation = np.array(((0, -1, 0), (1, 0, 0), (0, 0, 1)))
    for bead in beads:
        g = bead.collision_geometry()
        moved = np.asarray(g.vertices_mm) @ rotation.T + (11, -7, 3)
        assert mesh_volume(tuple(tuple(v) for v in moved), g.triangles) == pytest.approx(
            bead.material_mm3, abs=1e-9)


def test_unfit_volume_and_unknown_geometry_version_are_rejected():
    with pytest.raises(ValueError, match="cannot fit"):
        MaterialLedger().apply(replace(_step(), material_mm3=0.001))
    with pytest.raises(ValueError, match="geometry version"):
        replace(_step(), geometry_version="future")


def test_partial_replay_clips_same_parent_and_keeps_actual_prefix_volume():
    step = replace(_step(), start_normal_link=(0.1, 0, 1), normal_link=(-0.1, 0.2, 1))
    full = MaterialLedger(max_substep_mm=0.4).apply(step)
    partial = MaterialLedger(max_substep_mm=0.4).apply(step, up_to_u=0.47)
    assert partial[:2] == full[:2]
    assert partial[-1].u_start == pytest.approx(0.4)
    assert partial[-1].u_end == pytest.approx(0.47)
    assert partial[-1].sweep == full[-1].sweep
    # Thickness varies along the move, so deposited prefix volume is not
    # the total instruction volume multiplied by the position fraction.
    volume = sum(b.material_mm3 for b in partial)
    assert volume != pytest.approx(step.material_mm3 * 0.47, abs=1e-5)
    assert 0 < volume < step.material_mm3
    for bead in partial:
        g = bead.collision_geometry()
        assert mesh_is_watertight(g.vertices_mm, g.triangles)
        assert mesh_volume(g.vertices_mm, g.triangles) == pytest.approx(bead.material_mm3)


def test_angular_refinement_reduces_error_and_preserves_instruction_volume():
    bead = MaterialLedger(max_substep_mm=4).apply(_step())[0]
    original = bead.sweep
    refined = BeadSweep.fitted(
        original.start_mm, original.end_mm,
        (original.start_width_mm, original.end_width_mm),
        (original.start_height_mm, original.end_height_mm),
        (original.start_normal, original.end_normal), 0.2, arc_segments=128,
    )
    assert refined.volume() == pytest.approx(0.2, abs=1e-10)
    g = refined.geometry(0, 1, bead.T_link_from_bead())
    assert g.approximation_mm < bead.collision_geometry().approximation_mm
    assert mesh_is_watertight(g.vertices_mm, g.triangles)


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_sliced_loft_coordinates_are_independent_of_array_layout(dtype):
    rng = np.random.default_rng(20261001)
    for size in (4, 34):
        a = rng.normal(size=(size, 3)).astype(dtype)
        b = rng.normal(size=(size, 3)).astype(dtype)
        for lo, hi in ((0.0, 0.125), (0.4, 0.400000001), (0.75, 1.0)):
            contiguous = _slice_loft(a, b, lo, hi)
            column_major = _slice_loft(np.asfortranarray(a), np.asfortranarray(b), lo, hi)
            assert contiguous[1] == column_major[1]
            assert np.asarray(contiguous[0]).tobytes() == np.asarray(column_major[0]).tobytes()
