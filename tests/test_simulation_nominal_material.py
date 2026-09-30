"""Nominal solids distinguish positive overlap from mesh surface contact."""
from dataclasses import replace
import math

import pytest

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.resources import GENERIC_NOZZLE_0_4
from five_axis_slicer.simulation.geometry import CollisionBody
from five_axis_slicer.simulation.material import DepositStep, MaterialLedger
from five_axis_slicer.simulation.nominal_material import (
    NominalMaterialBackend, nozzle_solid, rounded_bead_solid,
)
from five_axis_slicer.simulation.nozzle_geometry import nozzle_collision_geometry
from five_axis_slicer.simulation.static_collision import FCLStaticBackend


def _nozzle():
    return replace(GENERIC_NOZZLE_0_4, length_mm=18,
                   outer_profile_rz_mm=((0.9, 0), (2, 18)))


def _bead():
    step = DepositStep(0, (-1, 0, -0.1), (1, 0, -0.1), 'w', 'l', 'extrude',
                       0.2, 0.5, 0.2, (0, 0, 1), 0.5, 0.2, (0, 0, 1),
                       'rounded_ruled_v2')
    return MaterialLedger(max_substep_mm=4).apply(step)[0]


def test_nominal_volumes_and_same_parent_subdivision():
    nozzle = nozzle_solid(_nozzle())
    expected = math.pi * 18 * ((0.9**2 + 0.9*2 + 2**2)/3 - 0.2**2)
    assert nozzle.Volume() == pytest.approx(expected, abs=1e-8)
    bead = _bead()
    assert rounded_bead_solid(bead).Volume() == pytest.approx(0.2, abs=1e-8)
    parts = [rounded_bead_solid(replace(bead, u_start=i/5, u_end=(i+1)/5))
             for i in range(5)]
    assert sum(p.Volume() for p in parts) == pytest.approx(0.2, abs=1e-8)


def test_touch_is_unknown_positive_overlap_is_collision_and_gap_is_separate():
    bead = _bead()
    profile = _nozzle()
    tool = CollisionBody('nozzle', 'tool', 'tool', nozzle_collision_geometry(profile),
                         RigidTransform.from_translation((0, 0, 0),
                             source_frame='nozzle', target_frame='machine'))
    material = CollisionBody(bead.bead_id, 'w', 'workpiece', bead.collision_geometry(),
                            replace(bead.T_link_from_bead(), target_frame='machine'))
    backend = NominalMaterialBackend(FCLStaticBackend(), 'nozzle', profile, bead)
    assert backend.query(tool, material).classification == 'indeterminate'
    penetrating = replace(tool, T_machine_from_body=RigidTransform.from_translation(
        (0, 0, -0.05), source_frame='nozzle', target_frame='machine'))
    query = backend.query(penetrating, material)
    assert query.classification == 'collision'
    assert query.reason == 'nominal_positive_solid_overlap'
    separate = replace(tool, T_machine_from_body=RigidTransform.from_translation(
        (0, 0, 0.1), source_frame='nozzle', target_frame='machine'))
    assert backend.query(separate, material).classification == 'separated'


def test_changing_normal_retains_volume_in_nominal_solid():
    bead = _bead()
    bead = replace(bead, sweep=replace(bead.sweep, end_normal=(0.2, 0, 1)))
    assert rounded_bead_solid(bead).Volume(1e-10) == pytest.approx(bead.sweep.volume(), abs=1e-8)


def test_curved_boundary_error_blocks_near_overlap_and_gap_but_keeps_robust_witness():
    bead, profile = replace(_bead(), curve_error_mm=0.02), _nozzle()
    material = CollisionBody(bead.bead_id, 'w', 'workpiece', bead.collision_geometry(),
                            replace(bead.T_link_from_bead(), target_frame='machine'))
    def query(z):
        tool = CollisionBody('nozzle', 'tool', 'tool', nozzle_collision_geometry(profile),
            RigidTransform.from_translation((0, 0, z), source_frame='nozzle', target_frame='machine'))
        return NominalMaterialBackend(FCLStaticBackend(), 'nozzle', profile, bead).query(tool, material)
    assert query(-0.001).classification == 'indeterminate'
    assert query(0.01).classification == 'indeterminate'
    assert query(0.05).classification == 'separated'
    robust = query(-0.08)
    assert robust.classification == 'collision'
    assert robust.reason == 'nominal_curve_robust_overlap_ball'
    assert robust.contact_point_machine_mm is not None


def test_json_list_endpoints_are_owned_immutable_cache_keys():
    start, end = [-1, 0, -0.1], [1, 0, -0.1]
    step = DepositStep(0, start, end, 'w', 'l', 'extrude', 0.2, 0.5, 0.2,
                       (0, 0, 1), geometry_version='rounded_ruled_v2')
    bead = MaterialLedger(max_substep_mm=4).apply(step)[0]
    geometry = bead.collision_geometry()
    solid = rounded_bead_solid(bead)
    start[0] = -20
    end[0] = 20
    assert bead.start_link_mm == (-1, 0, -0.1)
    assert bead.collision_geometry() is geometry
    assert rounded_bead_solid(bead) is solid


def test_service_routes_saved_nozzle_and_history_to_nominal_backend(tmp_path):
    from test_simulation_service import _input
    from five_axis_slicer.simulation.service import SimulationSegment, SimulationService
    from five_axis_slicer.simulation.persistence import save_result, load_result
    from five_axis_slicer.simulation.contracts import ContactRule

    scene, machine, geometry, source, _ = _input()
    scene = replace(scene, contact_rules=(ContactRule('tool_body', 'deposited_material',
        0, True, 'tip-only deposition', 'extrude', 'tool_body:bottom_face'),),
        instances=(replace(scene.instances[0], source_selector='selected_nozzle:test'),
                   scene.instances[1]))
    geometry['tool_body'] = nozzle_collision_geometry(_nozzle())
    segments = (
        SimulationSegment({'X': -1, 'Z': 1}, {'X': 1, 'Z': 1}, 'extrude'),
        SimulationSegment({'X': 1, 'Z': 1}, {'X': 0, 'Z': 0.95}, 'travel', nc_line=12),
    )
    steps = (
        DepositStep(0, (-1, 0, 0.9), (1, 0, 0.9), 'machine', 'l', 'extrude',
                    0.2, 0.5, 0.2, (0, 0, 1), geometry_version='rounded_ruled_v2'),
        DepositStep(1, (1, 0, 0.9), (0, 0, 0.85), 'machine', 'l', 'travel',
                    0, 0.5, 0.2, (0, 0, 1)),
    )
    result = SimulationService().run(scene, machine, geometry, source, segments,
                                     deposit_steps=steps)
    assert result.report.outcome == 'collision'
    assert {'nozzle_orifice_solid_proxy', 'nozzle_profile_unmeasured'}.issubset(
        result.report.unknown_items)
    assert 'occt-7.8-nominal-material-v3' in result.report.backend_id
    assert any(e.kind == 'collision' and e.segment_index == 1 and e.nc_line == 12
               for e in result.report.events)
    save_result(tmp_path, result, machine, geometry)
    reopened, reopened_machine, reopened_geometry = load_result(tmp_path)
    assert reopened_geometry['tool_body'].nozzle_profile == _nozzle()
    again = SimulationService().run(reopened.scene, reopened_machine,
        reopened_geometry, reopened.source, reopened.segments,
        deposit_steps=reopened.deposit_steps)
    assert again.report.events == result.report.events
