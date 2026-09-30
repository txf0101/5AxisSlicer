"""Independent boundary-integral witnesses for matching rational mother cuts."""
from dataclasses import replace
import math

import pytest

from five_axis_slicer.simulation.bead_geometry import BeadSweep
from five_axis_slicer.simulation.material import DepositStep, MaterialLedger
from five_axis_slicer.simulation.rounded_loft import rounded_ruled_solid
from five_axis_slicer.simulation.rounded_volume import ruled_round_volume


# Frozen divergence integrals: 32-point angular / exact polynomial Gauss rule.
# Evidence: 2026-09-30_sim16_geometry/probe_changing_normal_loft.json.
@pytest.mark.parametrize('angle,expected', [
    (0, 0.22651547994540727), (1, 0.22650413121315127),
    (15, 0.22397650176765052), (60, 0.18925884388878314),
    (120, 0.11474557177553488),
])
def test_fixed_correspondence_and_parent_partition(angle, expected):
    theta = math.radians(angle)
    normals = ((0, 0, 1), (0, math.sin(theta), math.cos(theta)))
    assert ruled_round_volume((2, 0, 0), (0.5, 0.6), (0.2, 0.25), normals) == pytest.approx(expected, abs=1e-12)
    sweep = BeadSweep.fitted((0, 0, 0), (2, 0, 0), (0.5, 0.6), (0.2, 0.25), normals, expected)
    mother = rounded_ruled_solid(sweep, 0, 1)
    assert mother.Volume(1e-10) == pytest.approx(expected, abs=1e-8)
    parts = [rounded_ruled_solid(sweep, i/5, (i+1)/5) for i in range(5)]
    assert sum(p.Volume(1e-10) for p in parts) == pytest.approx(expected, abs=1e-8)
    for i, part in enumerate(parts):
        assert sweep.nominal_volume(i/5, (i+1)/5) == pytest.approx(part.Volume(1e-10), abs=1e-8)


def test_folded_mother_is_rejected_even_when_only_an_outer_cut_is_requested():
    sweep = BeadSweep.fitted((0, 0, 0), (2, 0, 0), (0.5, 0.6), (0.2, 0.25),
                             ((0, 0, 1), (0, 0, -1)), 0.07748893571891069)
    for lo, hi in ((0, 1), (0, 0.2), (0.8, 1)):
        with pytest.raises(ValueError, match='self-intersecting'):
            rounded_ruled_solid(sweep, lo, hi)


def test_circular_sections_and_general_rigid_orientation():
    theta = math.radians(30)
    normals = ((0, 0, 1), (0, math.sin(theta), math.cos(theta)))
    expected = 2*math.pi*0.1**2*(2+math.cos(theta))/3
    sweep = BeadSweep.fitted_nominal((0, 0, 0), (2, 0, 0), (0.2, 0.2), (0.2, 0.2), normals, expected)
    assert rounded_ruled_solid(sweep, 0, 1).Volume(1e-10) == pytest.approx(expected, abs=1e-8)
    # Cyclic permutation is a proper rotation; translation must not affect mass.
    transformed = replace(sweep, start_mm=(3, 4, 5), end_mm=(3, 6, 5),
        start_normal=(1, 0, 0), end_normal=(math.cos(theta), 0, math.sin(theta)))
    assert rounded_ruled_solid(transformed, 0, 1).Volume(1e-10) == pytest.approx(expected, abs=1e-8)


def test_invalid_partial_interval_rejected():
    sweep = BeadSweep.fitted((0, 0, 0), (2, 0, 0), (0.5, 0.5), (0.2, 0.2),
                             ((0, 0, 1), (0, 0, 1)), 0.2)
    with pytest.raises(ValueError, match='cut interval'):
        rounded_ruled_solid(sweep, 0.8, 0.2)


def test_contact_support_bounds_both_mesh_and_nominal_width_fits():
    theta = math.radians(1)
    sweep = BeadSweep.fitted((0, 0, 0), (2, 0, 0), (0.5, 0.6), (0.2, 0.25),
                             ((0, 0, 1), (0, math.sin(theta), math.cos(theta))), 0.22650413121315127)
    assert sweep.width_adjust_mm < sweep.nominal_width_adjustment()
    expected = (0.6-0.25)/2*math.cos(theta)+0.25/2
    assert sweep.support_bound((0, 1, 0), 0, 1) >= expected-1e-12


def test_circle_to_capsule_and_reverse_preserve_correspondence_and_mass():
    angle = math.pi/6
    expected = 2*(0.02+2*math.pi*0.01)*(2+math.cos(angle))/6
    normals = ((0, 0, 1), (0, math.sin(angle), math.cos(angle)))
    for widths in ((0.2, 0.3), (0.3, 0.2)):
        sweep = BeadSweep.fitted_nominal((0, 0, 0), (2, 0, 0), widths, (0.2, 0.2), normals, expected)
        assert rounded_ruled_solid(sweep, 0, 1).Volume(1e-10) == pytest.approx(expected, abs=1e-8)
        parts = [rounded_ruled_solid(sweep, i/5, (i+1)/5) for i in range(5)]
        assert sum(p.Volume(1e-10) for p in parts) == pytest.approx(expected, abs=1e-8)


def test_v3_birth_and_partial_replay_use_mother_mass_not_proxy_mesh_volume():
    angle = math.radians(60)
    expected = 0.18925884388878314
    step = DepositStep(7, (0, 0, 0), (2, 0, 0), 'part', 'layer', 'extrude', expected,
        0.6, 0.25, (0, math.sin(angle), math.cos(angle)), 0.5, 0.2, (0, 0, 1), 'rounded_ruled_v3')
    ledger = MaterialLedger(max_substep_mm=0.3)
    births = []
    beads = ledger.apply(step, lambda old, lo, hi: births.append((len(old), lo, hi)))
    assert [b[0] for b in births] == list(range(len(beads)))
    assert all(b.born_segment_index == 7 for b in beads)
    assert sum(b.material_mm3 for b in beads) == pytest.approx(expected, abs=1e-12)
    assert len({b.sweep for b in beads}) == 1
    sweep = beads[0].sweep
    assert abs(sweep.volume()-expected) > 1e-6
    partial = MaterialLedger(max_substep_mm=0.3).apply(step, up_to_u=0.37)
    actual = rounded_ruled_solid(sweep, 0, 0.37).Volume(1e-10)
    assert sum(b.material_mm3 for b in partial) == pytest.approx(actual, abs=1e-8)
    assert actual != pytest.approx(expected*0.37, abs=1e-4)
