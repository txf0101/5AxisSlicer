from __future__ import annotations

import hashlib
import math

import pytest

import test_paper_core_ac as paper
from test_paper_core_ac import TEST_STATION_CONTROLLER
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.manufacturing.resources import GENERIC_NOZZLE_0_4
from five_axis_slicer.postprocessing.gcode_contract import filament_area_mm2
from five_axis_slicer.simulation.freeform_bridge import _deposit_endpoint, job_from_freeform_nc
from five_axis_slicer.simulation.freeform_nc_moves import spatial_moves
from five_axis_slicer.simulation.job_io import load_job, save_job

freeform_case = paper.freeform_case


def test_complete_nc_includes_station_routes_and_material_births(freeform_case, tmp_path):
    result = freeform_case[2]
    machine = own_ac_profile()
    moves = spatial_moves(result.gcode, result.toolpath, machine)
    services = [index for index, move in enumerate(moves) if move.point is None]
    assert services
    assert len(moves) == len(result.toolpath.points) + len(services)
    job = job_from_freeform_nc(result.toolpath, result.trajectory, machine,
        GENERIC_NOZZLE_0_4, TEST_STATION_CONTROLLER, result.gcode, tmp_path / "job.json")
    assert len(job.segments) == len(moves) == len(job.deposit_steps)
    assert job.source.nc_sha256 == hashlib.sha256(result.gcode.encode()).hexdigest()
    assert "initial_axes_assumed_from_first_nc_move" in job.source.unresolved
    assert "service_extrusion_not_in_part_history" in job.source.unresolved
    assert "rotary_deposition_centerline_chord_unqualified" not in job.source.unresolved
    assert "event_order_unknown" not in job.source.unresolved
    for index, (move, segment, deposit, location) in enumerate(zip(
            moves, job.segments, job.deposit_steps, job.source.locations, strict=True)):
        assert segment.end_positions == move.positions
        if index:
            assert segment.start_positions == job.segments[index - 1].end_positions
        assert location.nc_line == move.nc_line
        if move.point is None:
            assert deposit is None
            assert location.event_id is not None
        elif move.point.point_type == "deposition":
            assert deposit is not None
            assert deposit.segment_index == index
            assert deposit.geometry_version == ('rounded_curve_v4' if move.extrusion_mm > 0 else 'rounded_ruled_v3')
            assert deposit.material_mm3 == pytest.approx(
                move.extrusion_mm * filament_area_mm2(GENERIC_NOZZLE_0_4))
        else:
            assert deposit is None
    save_job(tmp_path / "job.json", job)
    loaded = load_job(tmp_path / "job.json")
    assert not loaded.asset_issues
    assert loaded.segments == job.segments
    assert loaded.deposit_steps == job.deposit_steps
    assert loaded.source == job.source


@pytest.mark.parametrize("a,c", [(0.0, 0.0), (math.pi / 2, 0.0), (math.pi / 2, math.pi / 2)])
def test_bead_frame_matches_independent_rotary_table_formula(a, c):
    machine = own_ac_profile()
    # A rotates about X and C about Z, both at the nominal origin. The tool
    # remains vertical; inverse C then inverse A expresses material in the table.
    machine = type(machine).from_json({**machine.to_json(), "joints": [
        {**joint.to_json(), "rotation_center_mm": [0, 0, 0]} for joint in machine.joints]})
    center, normal = _deposit_endpoint({"X": 11, "Y": 7, "Z": 21, "A": a, "C": c},
                                      machine, 3, 0.4)
    x, y, z = 11.0, 7.0, 17.8
    # World = Rx(A) Rz(C) table; table = Rz(-C) Rx(-A) world.
    ya, za = y * math.cos(a) + z * math.sin(a), -y * math.sin(a) + z * math.cos(a)
    expected = (x * math.cos(c) + ya * math.sin(c),
                -x * math.sin(c) + ya * math.cos(c), za)
    assert center == pytest.approx(expected)
    assert normal == pytest.approx((math.sin(a) * math.sin(c),
                                  math.sin(a) * math.cos(c), math.cos(a)))


def test_nc_tampering_rejected_before_scene_write(freeform_case, tmp_path):
    result = freeform_case[2]
    bad = result.gcode.replace("M83 ; relative extrusion", "M82 ; absolute extrusion", 1)
    assert bad != result.gcode
    destination = tmp_path / "not-created" / "job.json"
    with pytest.raises(ValueError, match="readback failed"):
        job_from_freeform_nc(result.toolpath, result.trajectory, own_ac_profile(),
            GENERIC_NOZZLE_0_4, TEST_STATION_CONTROLLER, bad, destination)
    assert not destination.parent.exists()
