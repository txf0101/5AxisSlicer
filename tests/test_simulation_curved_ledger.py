"""Original-command coverage, physical flow, persistence and conservative bands."""
from dataclasses import replace
import math

import pytest

from five_axis_slicer.simulation.curved_deposit import curved_deposit_cells
from five_axis_slicer.simulation.material import DepositStep, MaterialLedger
from five_axis_slicer.simulation.persistence import _deposit_from_json, _deposit_json
from test_simulation_curved_deposit import _sampler
from five_axis_slicer.simulation.curved_command import CurvedCommand


def _step():
    start = dict(X=20, Y=0, Z=3.1, A=0, C=0)
    material = 20*math.pi/2*(0.5*0.2-(1-math.pi/4)*0.2**2)
    cells = curved_deposit_cells(_sampler(), start, {**start, 'C': math.pi/2},
        (0.5, 0.5), (0.2, 0.2), material, geometry_tolerance_mm=0.005)
    return DepositStep(7, cells[0].sweep.start_mm, cells[-1].sweep.end_mm, 'c_table', 'L1',
        'extrude', material, 0.5, 0.2, (0, 0, 1), 0.5, 0.2, (0, 0, 1), 'rounded_curve_v4', cells)


def test_original_parameter_callbacks_births_and_partial_uniform_command_flow():
    step = _step()
    visits = []
    beads = MaterialLedger().apply(step, lambda old, lo, hi: visits.append((len(old), lo, hi)))
    assert visits[0][1] == 0 and visits[-1][2] == 1
    assert all(a[2] == b[1] for a, b in zip(visits[:-1], visits[1:]))
    assert [v[0] for v in visits] == list(range(len(beads)))
    assert len({b.bead_id for b in beads}) == len(beads)
    assert all(b.born_segment_index == 7 for b in beads)
    assert sum(b.material_mm3 for b in beads) == pytest.approx(step.material_mm3, abs=1e-10)
    for u in (0, 0.123, 0.7, 1):
        partial = MaterialLedger().apply(step, up_to_u=u)
        assert sum(b.material_mm3 for b in partial) == pytest.approx(u*step.material_mm3, abs=1e-10)
        assert all(b.curve_error_mm > 0 for b in partial)
    assert any(b.start_link_mm[1] < -14 for b in beads)


def test_curved_payload_roundtrip_and_complete_parameter_contract():
    step = _step()
    assert _deposit_from_json(_deposit_json(step)) == step
    with pytest.raises(ValueError, match='cover its original command'):
        replace(step, curve_cells=step.curve_cells[:-1])
    with pytest.raises(ValueError, match='gap or overlap'):
        replace(step, curve_cells=step.curve_cells[:2]+step.curve_cells[3:])
    with pytest.raises(ValueError, match='changes original command material'):
        replace(step, material_mm3=step.material_mm3*2)


def test_broad_material_index_includes_the_curved_boundary_band():
    step = _step()
    ledger = MaterialLedger()
    bead = ledger.apply(step)[0]
    widened = replace(bead, curve_error_mm=2)
    ledger._beads.clear()
    ledger._cells.clear()
    ledger._beads.append(widened)
    ledger._index(widened, 0)
    x = max(widened.start_link_mm[0], widened.end_link_mm[0])+1.5
    assert ledger.query_aabb(widened.link_id, (x, -2, -2), (x+0.1, 2, 2)) == (widened,)
    assert widened.collision_geometry().approximation_mm >= 2


def test_compact_command_resolves_identical_birth_history_and_partial_volume():
    import json
    step = _step()
    start = dict(X=20, Y=0, Z=3.1, A=0, C=0)
    command = CurvedCommand(tuple(start.items()), tuple({**start, 'C': math.pi/2}.items()),
                            3, geometry_tolerance_mm=0.005)
    compact = replace(step, curve_cells=(), curve_command=command)
    assert _deposit_from_json(json.loads(json.dumps(_deposit_json(compact)))) == compact
    assert len(json.dumps(_deposit_json(compact))) < len(json.dumps(_deposit_json(step)))/10
    with pytest.raises(ValueError, match='saved machine profile'):
        MaterialLedger().apply(compact)
    for fraction in (0, 0.123, 0.7, 1):
        expanded = MaterialLedger().apply(step, up_to_u=fraction)
        resolved = MaterialLedger(machine=_sampler().machine).apply(compact, up_to_u=fraction)
        assert resolved == expanded
    with pytest.raises(ValueError, match='both command and cells'):
        replace(step, curve_command=command)
    command.validate_motion(start, {**start, 'C': math.pi/2}, (0, 0, -3))
    with pytest.raises(ValueError, match='original motion segment'):
        command.validate_motion(start, start, (0, 0, -3))
    with pytest.raises(ValueError, match='saved TCP offset'):
        command.validate_motion(start, {**start, 'C': math.pi/2}, (0, 0, -18))
