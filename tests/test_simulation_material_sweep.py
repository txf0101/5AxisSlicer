"""Rotary broad phase must retain interior contact and geometry uncertainty."""

from dataclasses import replace
import math

import pytest

from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.simulation.geometry import CollisionGeometry
from five_axis_slicer.simulation.kinematics import evaluate_scene_pose
from five_axis_slicer.simulation.material import DepositStep, MaterialLedger
from five_axis_slicer.simulation.material_sweep import rotary_sweep_bounds
from five_axis_slicer.simulation.service import SimulationSegment, SimulationService
from test_simulation_motion import _scene
from test_simulation_service import _input


@pytest.mark.parametrize("angle,point", [
    (math.pi, (0.0, -5.0, 0.0)), (2 * math.pi, (-5.0, 0.0, 0.0)),
    (1e-8, (5.9, 0.0, 0.0)),
])
def test_rotary_candidates_retain_midpoint_full_turn_and_error_band(angle, point):
    profile = GENERIC_XYZAC_REFERENCE
    scene = _scene("tool", (5, 0, 0), "machine", (200, 0, 0))
    geometries = {"moving": CollisionGeometry("sphere", (0.4,), approximation_mm=0.3)}
    ledger = MaterialLedger()
    for index, p in enumerate((point, (1000.0, 0.0, 0.0))):
        ledger.apply(DepositStep(index, p, p, "c_table", "L0", "extrude", 1, 0.4, 0.2))
    stats = [0, 0, 0]
    candidates = SimulationService()._material_candidates(
        ledger, scene, profile, geometries, SimulationSegment({"C": 0}, {"C": angle}),
        "c_table", 0, 1, ledger.beads, stats,
    )
    assert candidates == (ledger.beads[0],)
    assert stats == [0, 1, 0]


def test_sweep_contains_sampled_points_with_both_chains_and_offset_rotation():
    profile = GENERIC_XYZAC_REFERENCE
    joints = tuple(replace(j, rotation_center_mm=(3, -2, 4))
                   if j.joint_type == "rotary" else j for j in profile.joints)
    profile = replace(profile, joints=joints)
    scene = _scene("tool", (5, 1, -2), "machine", (200, 0, 0))
    tool = scene.instances[0]
    geometry = CollisionGeometry("box", (2, 3, 4))
    start = {"X": 3, "Y": 2, "Z": 1, "A": -0.2, "C": 0.1}
    end = {"X": 7, "Y": 4, "Z": 3, "A": 1.0, "C": 2 * math.pi}
    lower, upper = rotary_sweep_bounds(scene, profile, {"moving": geometry}, [tool],
                                      start, end, "c_table", 0)
    for sample in range(101):
        q = {key: start[key] + sample / 100 * (end[key] - start[key]) for key in start}
        pose = evaluate_scene_pose(scene, profile, q)
        local = profile.forward_kinematics(q)["c_table"].inverse() @ pose.instance_transforms["moving"]
        for x in (-1, 1):
            for y in (-1.5, 1.5):
                for z in (-2, 2):
                    p = local.transform_point((x, y, z))
                    assert all(lower[i] <= p[i] <= upper[i] for i in range(3))


def test_tip_based_nozzle_mesh_bounds_keep_contact_and_prune_far_below_tip():
    from five_axis_slicer.manufacturing.resources import GENERIC_NOZZLE_0_4
    from five_axis_slicer.simulation.nozzle_geometry import nozzle_collision_geometry

    profile = GENERIC_XYZAC_REFERENCE
    scene = _scene('tool', (5,0,0), 'machine', (200,0,0))
    nozzle = replace(GENERIC_NOZZLE_0_4, length_mm=18,
                     outer_profile_rz_mm=((0.9,0), (2,18)))
    geometry = nozzle_collision_geometry(nozzle, sides=16)
    ledger = MaterialLedger()
    for index, point in enumerate(((5,0,0.1), (5,0,-10))):
        ledger.apply(DepositStep(index, point, point, 'c_table', 'L', 'extrude',
                                 1, 0.4, 0.2))
    stats = [0,0,0]
    candidates = SimulationService()._material_candidates(ledger, scene, profile,
        {'moving':geometry}, SimulationSegment({'A':0}, {'A':0.01}),
        'c_table', 0, 1, ledger.beads, stats)
    assert candidates == (ledger.beads[0],)
    assert stats[1] == 1
    lower, upper = rotary_sweep_bounds(scene, profile, {'moving':geometry},
        [scene.instances[0]], {'A':0}, {'A':0.01}, 'c_table', 0)
    for index in range(11):
        q = {'A':index/1000}
        pose = evaluate_scene_pose(scene, profile, q)
        transform = profile.forward_kinematics(q)['c_table'].inverse() @ pose.instance_transforms['moving']
        for vertex in geometry.vertices_mm:
            point = transform.transform_point(vertex)
            assert all(lower[i] <= point[i] <= upper[i] for i in range(3))


@pytest.mark.parametrize("angle", [math.pi, 2 * math.pi])
def test_rotary_report_matches_exhaustive_material_pairs(angle):
    class ExhaustiveService(SimulationService):
        def _material_candidates(self, material, scene, profile, geometries,
                                 segment, link_id, lo, hi, existing, stats):
            return existing

    scene, profile, geometries, source, _ = _input()
    segments = (
        SimulationSegment({"X": 50}, {"X": 50}, "extrude"),
        SimulationSegment({"X": 50}, {"X": 50}, "extrude"),
        SimulationSegment({"X": 5, "C": 0}, {"X": 5, "C": angle}),
    )
    steps = tuple(DepositStep(i, p, p, "c_table", "L0", "extrude", 1, 0.4, 0.2)
                  for i, p in enumerate(((0, -5, 0), (1000, 0, 0)))) + (None,)
    fast = SimulationService().run(scene, profile, geometries, source, segments, deposit_steps=steps)
    full = ExhaustiveService().run(scene, profile, geometries, source, segments, deposit_steps=steps)
    fast_report, full_report = fast.report.to_json(), full.report.to_json()
    assert fast.report.material_pairs_pruned > 0
    assert fast.report.collision_events > 0
    for key in ("material_pairs_checked", "material_pairs_pruned"):
        fast_report.pop(key)
        full_report.pop(key)
    assert fast_report == full_report


def test_material_margin_restores_with_history():
    ledger = MaterialLedger()
    small = DepositStep(0, (0, 0, 0), (0, 0, 0), "c_table", "L0", "extrude", 1, 0.4, 0.2)
    ledger.apply(small)
    margin = ledger.maximum_collision_margin_mm
    ledger.apply(replace(small, segment_index=1, width_mm=4, height_mm=3))
    assert ledger.maximum_collision_margin_mm > margin
    ledger.restore(1)
    assert ledger.maximum_collision_margin_mm == margin
    ledger.restore(0)
    assert ledger.maximum_collision_margin_mm == 0
    assert ledger.link_ids == frozenset()


def test_pruned_counter_counts_each_tool_and_missing_geometry_keeps_candidates():
    scene = _scene("tool", (5, 0, 0), "machine", (6, 0, 0))
    scene = replace(scene, instances=(scene.instances[0], replace(scene.instances[1], role="tool")))
    geometry = {item.instance_id: CollisionGeometry("sphere", (0.4,)) for item in scene.instances}
    ledger = MaterialLedger()
    ledger.apply(DepositStep(0, (1000, 0, 0), (1000, 0, 0), "c_table", "L0", "extrude", 1, 1, 1))
    for angle in (0, math.pi):
        stats = [0, 0, 0]
        args = (ledger, scene, GENERIC_XYZAC_REFERENCE, geometry,
                SimulationSegment({"C": 0}, {"C": angle}), "c_table", 0, 1, ledger.beads, stats)
        assert SimulationService()._material_candidates(*args) == ()
        assert stats[1] == 2
    geometry.pop("obstacle")
    stats = [0, 0, 0]
    assert SimulationService()._material_candidates(
        ledger, scene, GENERIC_XYZAC_REFERENCE, geometry,
        SimulationSegment({"C": 0}, {"C": math.pi}), "c_table", 0, 1, ledger.beads, stats,
    ) == ledger.beads
    assert stats == [0, 0, 0]


def test_unknown_mesh_and_multiple_material_links_keep_exhaustive_candidates():
    scene = _scene("tool", (5, 0, 0), "machine", (200, 0, 0))
    ledger = MaterialLedger()
    step = DepositStep(0, (1000, 0, 0), (1000, 0, 0), "c_table", "L0", "extrude", 1, 1, 1)
    ledger.apply(step)
    geometry = {"moving": CollisionGeometry("sphere", (0.4,), watertight=False)}
    for angle in (0, math.pi):
        assert SimulationService()._material_candidates(
            ledger, scene, GENERIC_XYZAC_REFERENCE, geometry,
            SimulationSegment({"C": 0}, {"C": angle}), "c_table", 0, 1, ledger.beads, [0, 0, 0],
        ) == ledger.beads
    geometry["moving"] = CollisionGeometry("sphere", (0.4,))
    ledger.apply(replace(step, segment_index=1, link_id="machine"))
    assert ledger.link_ids == {"c_table", "machine"}
    assert SimulationService()._material_candidates(
        ledger, scene, GENERIC_XYZAC_REFERENCE, geometry,
        SimulationSegment({"C": 0}, {"C": math.pi}), "c_table", 0, 1, ledger.beads, [0, 0, 0],
    ) == ledger.beads
    ledger.restore(1)
    assert ledger.link_ids == {"c_table"}
