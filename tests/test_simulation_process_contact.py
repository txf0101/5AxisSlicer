"""Distinguish process tangency from penetration without relaxing travel checks."""

from dataclasses import replace
import math

import pytest

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.simulation.contracts import ContactRule, SimulationReport
from five_axis_slicer.simulation.geometry import CollisionGeometry
from five_axis_slicer.simulation.material import DepositStep, MaterialLedger
from five_axis_slicer.simulation.motion import MotionValidator
from five_axis_slicer.simulation.process_contact import allows_bottom_contact
from five_axis_slicer.simulation.service import SimulationSegment, SimulationService
from test_simulation_service import _input


def _case():
    scene, profile, geometry, source, _ = _input()
    scene = replace(scene, contact_rules=(ContactRule(
        "tool_body", "deposited_material", 0, True, "bottom-face tangency",
        "extrude", "tool_body:bottom_face",
    ),), T_tool_from_tcp=RigidTransform.from_translation(
        (0, 0, -1), source_frame="tcp", target_frame="tool"))
    geometry = geometry | {"tool_body": CollisionGeometry("cylinder", (1, 2))}
    segments = (SimulationSegment({"Z": 5}, {"X": 2, "Z": 5}, "extrude"),
                SimulationSegment({"X": 2, "Z": 5}, {"X": 4, "Z": 5}, "extrude"))
    deposits = tuple(DepositStep(i, (2*i, 0, 3.9), (2*i+2, 0, 3.9),
                                "c_table", "L0", "extrude", 1, 0.5, 0.2) for i in range(2))
    return scene, profile, geometry, source, segments, deposits


def test_adjacent_segments_nominal_tangency_has_separate_count_and_proxy_qualification():
    scene, profile, geometry, source, segments, deposits = _case()
    result = SimulationService().run(scene, profile, geometry, source, segments, deposit_steps=deposits)
    assert result.report.collision_events == 0
    assert result.report.material_allowed_contact_intervals > 0
    assert "allowed_contact_uses_bead_proxy" in result.report.unknown_items
    assert result.report.outcome == "indeterminate"
    assert SimulationReport.from_json(result.report.to_json()) == result.report
    old = result.report.to_json()
    old.pop("material_allowed_contact_intervals")
    assert SimulationReport.from_json(old).material_allowed_contact_intervals == 0


@pytest.mark.parametrize("mode", ["penetration", "travel", "no_rule", "downward"])
def test_real_intrusion_and_travel_are_not_allowed(mode):
    scene, profile, geometry, source, segments, deposits = _case()
    if mode == "no_rule":
        scene = replace(scene, contact_rules=())
    else:
        z0 = 4.95 if mode == "penetration" else 5
        z1 = 4.95 if mode in {"penetration", "downward"} else 5
        event = "travel" if mode == "travel" else "extrude"
        segments = (segments[0], SimulationSegment({"X": 2, "Z": z0}, {"X": 3, "Z": z1}, event))
        deposits = (deposits[0], replace(deposits[1], event_type=event,
                                        material_mm3=0 if event == "travel" else 1))
    result = SimulationService().run(scene, profile, geometry, source, segments, deposit_steps=deposits)
    assert any(e.segment_index == 1 for e in result.report.events)


def test_rotary_and_wrong_tcp_do_not_use_endpoint_tangency_exception():
    scene, profile, geometry, _, _, deposits = _case()
    ledger = MaterialLedger()
    bead = ledger.apply(deposits[0])[0]
    validator = MotionValidator(scene, profile, geometry)
    assert not allows_bottom_contact(validator, scene.instances[0], bead,
                                     {"Z": 5}, {"Z": 5, "C": 2*math.pi}, "extrude")
    scene = replace(scene, T_tool_from_tcp=RigidTransform.from_translation(
        (0, 0, -0.5), source_frame="tcp", target_frame="tool"))
    assert not allows_bottom_contact(MotionValidator(scene, profile, geometry), scene.instances[0],
                                     bead, {"Z": 5}, {"Z": 5}, "extrude")


def test_upper_tool_is_still_checked_when_tip_contact_is_allowed():
    scene, profile, geometry, source, segments, deposits = _case()
    block = replace(scene.instances[1], role="tool", link_id="tool",
                    T_link_from_part=RigidTransform.from_translation(
                        (0, 0, -1), source_frame="fixture_body", target_frame="tool"))
    scene = replace(scene, instances=(scene.instances[0], block))
    result = SimulationService().run(scene, profile, geometry, source, segments, deposit_steps=deposits)
    assert result.report.material_allowed_contact_intervals > 0
    assert any(e.first_instance_id == "fixture_body" for e in result.report.events)


def test_tilted_bead_uses_deposition_normal_for_its_cross_section():
    scene, profile, geometry, _, _, _ = _case()
    q = {"Z": 5, "A": math.pi / 4}
    local = profile.forward_kinematics(q)["c_table"].inverse()
    step = DepositStep(0, local.transform_point((0, 0, 3.9)),
                       local.transform_point((1, 0, 3.9)), "c_table", "L0", "extrude", 1, 0.5, 0.2,
                       normal_link=local.transform_vector((0, 0, 1)))
    ledger = MaterialLedger()
    bead = ledger.apply(step)[0]
    validator = MotionValidator(scene, profile, geometry)
    assert allows_bottom_contact(validator, scene.instances[0], bead, q, q, "extrude")
    assert not allows_bottom_contact(validator, scene.instances[0], replace(bead, normal_link=None),
                                     q, q, "extrude")
    assert not allows_bottom_contact(validator, scene.instances[0], bead,
                                     {**q, "Z": 4.99}, {**q, "Z": 4.99}, "extrude")


def test_normal_persists_and_degenerate_normal_is_rejected():
    from five_axis_slicer.simulation.persistence import _deposit_from_json, _deposit_json

    step = DepositStep(0, (0, 0, 0), (1, 0, 0), "c_table", "L0", "extrude", 1, 0.5, 0.2,
                       normal_link=(0, 1, 1))
    assert _deposit_from_json(_deposit_json(step)) == step
    with pytest.raises(ValueError, match="normal"):
        replace(step, normal_link=(0, 0, 0))


def test_tube_thickness_normal_is_not_the_cad_wall_normal():
    from test_simulation_tube_bridge import _product
    from five_axis_slicer.simulation.tube_bridge import _deposition_normal

    product, _ = _product()
    point = replace(product.toolpath.points[1], surface_normal=(0, 1, 0))
    assert _deposition_normal(point, RigidTransform.identity("build")) == (0, 0, 1)


def test_travel_endpoint_policy_allows_separation_but_not_scraping_or_intrusion():
    scene, profile, geometry, _, _, deposits = _case()
    scene = replace(scene, contact_rules=scene.contact_rules + (
        replace(scene.contact_rules[0], event_type="travel"),))
    bead = MaterialLedger().apply(deposits[0])[0]
    validator = MotionValidator(scene, profile, geometry)
    tool = scene.instances[0]
    assert allows_bottom_contact(validator, tool, bead, {"Z": 5}, {"Z": 6}, "travel")
    assert allows_bottom_contact(validator, tool, bead, {"Z": 6}, {"Z": 5}, "travel")
    assert not allows_bottom_contact(validator, tool, bead, {"Z": 5}, {"Z": 4.99}, "travel")
    assert not allows_bottom_contact(validator, tool, bead, {"Z": 5}, {"X": 1, "Z": 5}, "travel")
