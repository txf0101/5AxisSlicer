"""Conservative unresolved contact and independent deep-penetration examples."""
from dataclasses import replace
import math

import pytest

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.simulation.motion import MotionValidator
from five_axis_slicer.simulation.nominal_interval import NominalMaterialInterval
from five_axis_slicer.simulation.nominal_material import NominalMaterialBackend
from five_axis_slicer.simulation.nozzle_geometry import nozzle_collision_geometry
from five_axis_slicer.simulation.static_collision import FCLStaticBackend
from five_axis_slicer.simulation.bead_geometry import BeadSweep
from test_simulation_nominal_material import _bead, _nozzle
from test_simulation_service import _input


def _validator(*, enabled=True, tool_link="tool", tool_origin=(0, 0, 0), bead_y=0,
               curve_error=0.02):
    scene, profile, geometry, _, _ = _input()
    original = _bead()
    sweep = replace(original.sweep, start_mm=(-1, bead_y, -0.1),
                    end_mm=(1, bead_y, -0.1))
    bead = replace(original, link_id="machine", curve_error_mm=curve_error,
                   start_link_mm=sweep.start_mm, end_link_mm=sweep.end_mm, sweep=sweep)
    tool = replace(scene.instances[0], link_id=tool_link,
        T_link_from_part=RigidTransform.from_translation(tool_origin,
            source_frame="tool_body", target_frame=tool_link))
    material = replace(scene.instances[1], instance_id=bead.bead_id, role="workpiece",
        link_id="machine", T_link_from_part=bead.T_link_from_bead())
    scene = replace(scene, instances=(tool, material))
    geometry = {"tool_body": nozzle_collision_geometry(_nozzle()),
                bead.bead_id: bead.collision_geometry()}
    backend = NominalMaterialBackend(FCLStaticBackend(), "tool_body", _nozzle(), bead)
    certificate = NominalMaterialInterval(scene, profile, geometry, backend) if enabled else None
    return MotionValidator(scene, profile, geometry, backend=backend,
        minimum_u_span=1/64, stop_at_first_collision=True,
        interval_uncertainty=certificate), bead.bead_id


def test_stationary_touch_remains_unresolved_without_exhaustive_time_subdivision():
    validator, bead = _validator()
    actual = validator.check_pair("tool_body", bead, {}, {})
    baseline, bead = _validator(enabled=False)
    old = baseline.check_pair("tool_body", bead, {}, {})
    assert actual.outcome == old.outcome == "indeterminate"
    assert actual.queries == 1 < old.queries
    assert len(actual.cells) == 1
    assert actual.cells[0].reason == "geometry_uncertainty_interval"
    assert (actual.cells[0].u_start, actual.cells[0].u_end) == (0, 1)


def test_mid_motion_deep_penetration_is_retained_with_clear_endpoints():
    validator, bead = _validator(tool_origin=(-2, 0, -0.08))
    actual = validator.check_pair("tool_body", bead,
        {"X": 0}, {"X": 4})
    assert actual.outcome == "collision"
    assert any(c.classification == "collision" and c.u_start == 0.5 for c in actual.cells)


def test_full_tool_revolution_rejects_certificate_and_detects_intermediate_collision():
    validator, bead = _validator(tool_link="c_table", tool_origin=(1.5, 0, -0.08), bead_y=1.5)
    actual = validator.check_pair("tool_body", bead, {"C": 0}, {"C": 2*math.pi})
    assert actual.outcome == "collision"
    assert any(c.classification == "collision" and 0 < c.u_start < 1 for c in actual.cells)
    assert not any(c.reason == "geometry_uncertainty_interval" for c in actual.cells)


def test_tool_rotation_cannot_certify_stationary_material_touch():
    validator, bead = _validator(tool_link="c_table")
    actual = validator.check_pair("tool_body", bead, {"C": 0}, {"C": 0.01})
    assert actual.outcome == "indeterminate" and actual.queries > 1
    assert not any(c.reason == "geometry_uncertainty_interval" for c in actual.cells)


def test_zero_curve_error_and_positive_clearance_retain_ordinary_checks():
    for options in ({"curve_error": 0}, {}):
        validator, bead = _validator(**options)
        result = validator.check_pair("tool_body", bead, {}, {},
            clearance_mm=0 if options else 0.01)
        assert result.queries > 1
        assert not any(c.reason == "geometry_uncertainty_interval" for c in result.cells)


def test_cancelled_motion_never_receives_an_uncertainty_certificate():
    validator, bead = _validator()
    result = validator.check_pair("tool_body", bead, {}, {}, cancel=lambda: True)
    assert result.cancelled and result.outcome == "incomplete" and result.queries == 0


def test_soft_limit_failure_cannot_receive_an_uncertainty_certificate():
    validator, bead = _validator()
    result = validator.check_pair("tool_body", bead, {"X": -2}, {"X": 2})
    assert result.outcome == "indeterminate"
    assert all(c.reason == "query_failed:ValueError" for c in result.cells)


@pytest.mark.parametrize("second_axis", [False, True])
def test_rotating_material_enters_tool_between_clear_endpoints(second_axis):
    validator, bead_id = _validator()
    original = validator.backend.bead
    sweep = BeadSweep.fitted_nominal((-1, 1.9, 0), (1, 1.9, 0),
        (0.8, 0.8), (0.2, 0.2), ((0, 1, 0), (0, 1, 0)), 0.3)
    bead = replace(original, link_id="c_table", start_link_mm=sweep.start_mm,
        end_link_mm=sweep.end_mm, sweep=sweep, material_mm3=0.3, normal_link=(0, 1, 0))
    tool, material = validator.scene.instances
    material = replace(material, link_id="c_table", T_link_from_part=bead.T_link_from_bead())
    scene = replace(validator.scene, instances=(tool, material))
    geometry = {**validator.geometries, bead_id: bead.collision_geometry()}
    backend = NominalMaterialBackend(FCLStaticBackend(), "tool_body", _nozzle(), bead)
    actual = MotionValidator(scene, validator.profile, geometry, backend=backend,
        minimum_u_span=1/64, stop_at_first_collision=True,
        interval_uncertainty=NominalMaterialInterval(scene, validator.profile, geometry, backend))
    start = {"Z": 2.04, "A": math.pi/2, "C": 0}
    end = {**start, "C": 2*math.pi, "A": math.pi/2+(0.01 if second_axis else 0)}
    for q in (start, end):
        result = actual.check_pair("tool_body", bead_id, q, q)
        assert result.outcome == "passed"
    result = actual.check_pair("tool_body", bead_id, start, end)
    assert result.outcome == "collision"
    assert any(c.classification == "collision" and 0 < c.u_start < 1 for c in result.cells)
