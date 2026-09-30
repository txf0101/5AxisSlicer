"""The Tube preview must keep source motion and material provenance."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from five_axis_slicer.kinematics.xyzac import MachineAxisSample, MachineAxisTrajectory
from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.manufacturing.resources import GENERIC_NOZZLE_0_4
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from five_axis_slicer.simulation.job_io import load_job, save_job
from five_axis_slicer.simulation.service import SimulationService
from five_axis_slicer.simulation.kinematics import evaluate_scene_pose
from five_axis_slicer.simulation.geometry import CollisionBody, CollisionGeometry
from five_axis_slicer.simulation.static_collision import FCLStaticBackend
from five_axis_slicer.simulation.tube_bridge import job_from_tube_product


def _product():
    profile = own_ac_profile()
    points = (
        ToolpathPoint("approach", (-4, 0, 5), (1, 0, 0), (0, 0, -1),
                      "op", "stage", "layer", "region", "approach"),
        ToolpathPoint("deposit", (-3, 0, 5), (1, 0, 0), (0, 0, -1),
                      "op", "stage", "layer", "region", "deposition",
                      extrusion_role="thin_wall", bead_width_mm=0.6,
                      layer_height_mm=0.2, material_volume_mm3=0.12),
    )
    path = GeneratedToolpath("tube-path", "op", points=points)
    positions = (
        {"X": -4, "Y": 0, "Z": 17.5, "A": 0, "C": 0},
        {"X": -3, "Y": 0, "Z": 17.5, "A": 0, "C": 0},
    )
    trajectory = MachineAxisTrajectory(
        "tube-axes", profile.profile_id, path.toolpath_id,
        tuple(MachineAxisSample(point.point_id, float(i), positions[i])
              for i, point in enumerate(points)),
    )
    transform = RigidTransform.from_translation(
        (5, 0, 0), source_frame="build", target_frame="c_table"
    )
    product = SimpleNamespace(
        toolpath=path, trajectory=trajectory,
        generation_context={"T_workpiece_from_build": transform.to_json()},
    )
    return product, profile


def test_tube_bridge_keeps_axis_path_deposition_and_nominal_scope(tmp_path) -> None:
    product, profile = _product()
    destination = tmp_path / "simulation_job.json"
    job = job_from_tube_product(product, profile, destination)
    assert job.profile.profile_id == profile.profile_id
    assert len(job.segments) == len(product.toolpath.points) == 2
    assert job.segments[1].start_positions["X"] == -4
    assert job.segments[1].end_positions["X"] == -3
    assert job.deposit_steps[0] is None
    assert job.deposit_steps[1].start_link_mm == (1, 0, 5)
    assert job.deposit_steps[1].end_link_mm == (2, 0, 5)
    assert job.deposit_steps[1].material_mm3 == pytest.approx(0.12)
    assert job.scene.tcp_basis == "default_unmeasured"
    assert job.scene.setup_basis == "nominal_unverified"
    assert "initial_axes_assumed_from_first_sample" in job.asset_issues
    save_job(destination, job)
    loaded = load_job(destination)
    assert len(loaded.deposit_steps) == 2
    result = SimulationService().run(
        job.scene, job.profile, job.geometries, job.source, job.segments,
        deposit_steps=job.deposit_steps, input_issues=job.asset_issues,
    )
    assert result.report.outcome == "indeterminate"
    assert "initial_axes_assumed_from_first_sample" in result.report.unknown_items


def test_tube_bridge_rejects_a_different_machine(tmp_path) -> None:
    product, _profile = _product()
    with pytest.raises(ValueError, match="different machine"):
        job_from_tube_product(product, GENERIC_XYZAC_REFERENCE, tmp_path / "wrong.json")


def test_selected_nozzle_uses_full_profile_and_preserves_source(tmp_path) -> None:
    product, profile = _product()
    product.trajectory = replace(product.trajectory, tool_length_mm=18.0)
    selected = replace(
        GENERIC_NOZZLE_0_4, length_mm=18.0, interface="nominal",
        outer_profile_rz_mm=((0.9, 0.0), (2.0, 18.0)),
    )
    destination = tmp_path / "selected.json"
    job = job_from_tube_product(product, profile, destination,
                                nozzle_profile=selected)
    nozzle = next(item for item in job.scene.instances if item.instance_id == "nozzle")
    geometry = job.geometries["nozzle"]
    assert geometry.kind == "mesh" and geometry.watertight
    assert min(vertex[2] for vertex in geometry.vertices_mm) == 0.0
    assert max(vertex[2] for vertex in geometry.vertices_mm) == 18.0
    assert nozzle.T_link_from_part.translation[2] == -18.0
    assert nozzle.source_selector.startswith("selected_nozzle:")
    assert "nozzle_orifice_solid_proxy" in job.asset_issues
    save_job(destination, job)
    reopened = load_job(destination)
    assert reopened.scene.fingerprint == job.scene.fingerprint
    assert reopened.geometries["nozzle"].vertices_mm == geometry.vertices_mm
    assert reopened.geometries["nozzle"].nozzle_profile == selected

    backend = FCLStaticBackend()
    nozzle_body = CollisionBody(
        "nozzle", profile.tool_link_id, "tool", geometry,
        RigidTransform.from_translation((0.0, 0.0, 0.0),
                                        source_frame="nozzle", target_frame="machine"),
    )
    upper_obstacle = CollisionBody(
        "upper", profile.root_link_id, "machine", CollisionGeometry("sphere", (0.2,)),
        RigidTransform.from_translation(
            (1.75, 0.0, 15.0), source_frame="upper", target_frame="machine"
        ),
    )
    assert backend.query(nozzle_body, upper_obstacle).classification == "collision"


def test_tube_tool_length_places_nominal_nozzle_tip_at_trajectory_tcp(tmp_path) -> None:
    product, profile = _product()
    product.trajectory = replace(
        product.trajectory, tool_length_mm=18.0,
        samples=tuple(replace(sample, joint_positions={
            **sample.joint_positions, "Z": 23.0,
        }) for sample in product.trajectory.samples),
    )
    job = job_from_tube_product(product, profile, tmp_path / "length.json")
    assert job.scene.T_tool_from_tcp is not None
    assert job.scene.T_tool_from_tcp.translation == (0.0, 0.0, -18.0)
    nozzle = next(item for item in job.scene.instances if item.instance_id == "nozzle")
    assert nozzle.T_link_from_part.translation[2] == -14.0
    pose = evaluate_scene_pose(job.scene, profile,
                               product.trajectory.samples[0].joint_positions)
    assert pose.tcp_transform is not None
    assert pose.tcp_transform.translation[2] == pytest.approx(
        product.toolpath.points[0].position[2]
    )


def test_tube_nozzle_checks_material_from_the_previous_move(tmp_path) -> None:
    product, profile = _product()
    product.generation_context = {
        "T_workpiece_from_build": RigidTransform.from_translation(
            (0, 0, 0), source_frame="build", target_frame="c_table"
        ).to_json(),
    }
    previous = product.toolpath.points[-1]
    third = replace(previous, point_id="third", position=(-4, 0, 5))
    product.toolpath = replace(product.toolpath,
                               points=(*product.toolpath.points, third))
    samples = tuple(replace(sample, joint_positions={
        **sample.joint_positions, "Z": 23.0,
    }) for sample in product.trajectory.samples)
    product.trajectory = replace(
        product.trajectory, tool_length_mm=18.0,
        samples=(*samples, MachineAxisSample(
            "third", 2.0, {"X": -4, "Y": 0, "Z": 23, "A": 0, "C": 0},
        )),
    )
    job = job_from_tube_product(product, profile, tmp_path / "deposits.json")
    result = SimulationService().run(
        job.scene, job.profile, job.geometries, job.source, job.segments,
        deposit_steps=job.deposit_steps, input_issues=job.asset_issues,
    )
    assert result.report.material_pairs_checked > 0
    assert (result.report.material_unresolved_intervals > 0
            or any(event.second_instance_id == "bead:1:0"
                   for event in result.report.events))


def test_nominal_table_can_tilt_without_hitting_its_generated_base(tmp_path) -> None:
    product, profile = _product()
    product.trajectory = replace(
        product.trajectory,
        samples=tuple(replace(
            sample, joint_positions={**sample.joint_positions, "A": 1.23}
        ) for sample in product.trajectory.samples),
    )
    job = job_from_tube_product(product, profile, tmp_path / "tilted.json")
    result = SimulationService().run(
        job.scene, job.profile, job.geometries, job.source, job.segments,
        deposit_steps=job.deposit_steps, input_issues=job.asset_issues,
    )
    assert result.report.outcome == "indeterminate"
    assert result.report.collision_events == 0


def test_quick_scan_keeps_provenance_and_discloses_omissions(tmp_path) -> None:
    product, profile = _product()
    deposition = product.toolpath.points[1]
    points = (product.toolpath.points[0],) + tuple(
        replace(deposition, point_id=f"deposit-{index}",
                position=(float(index), 0, 5),
                material_volume_mm3=0.6 if index == 1 else 0.12)
        for index in range(1, 300)
    )
    path = replace(product.toolpath, points=points)
    samples = tuple(
        MachineAxisSample(
            point.point_id, float(index),
            {"X": float(index), "Y": 0, "Z": 17.5, "A": 0, "C": 0},
        )
        for index, point in enumerate(points)
    )
    product.toolpath = path
    product.trajectory = replace(product.trajectory, samples=samples)
    job = job_from_tube_product(
        product, profile, tmp_path / "quick.json", max_segments=16
    )
    assert len(job.segments) == len(job.deposit_steps) == len(job.source.locations) == 16
    assert job.source.locations[0].point_id == points[0].point_id
    assert job.source.locations[-1].point_id == points[-1].point_id
    assert [item.segment_index for item in job.source.locations] == list(range(16))
    assert "path_sampled:16/300" in job.asset_issues
    assert "intervening_material_not_checked" in job.asset_issues
    assert job.scene.setup_basis == "nominal_unverified"
    save_job(tmp_path / "quick.json", job)
    loaded = load_job(tmp_path / "quick.json")
    result = SimulationService().run(
        loaded.scene, loaded.profile, loaded.geometries, loaded.source,
        loaded.segments, deposit_steps=loaded.deposit_steps,
        input_issues=loaded.asset_issues,
    )
    assert "path_sampled:16/300" in result.report.unknown_items
    assert "intervening_material_not_checked" in result.report.unknown_items
    from five_axis_slicer.simulation.shell import _PrepareTubeJob

    completed = []
    worker = _PrepareTubeJob(product, profile, None, tmp_path / 'full.json', None)
    worker.completed.connect(lambda job, error: completed.append((job,error)))
    worker.run()
    full, error = completed[0]
    assert error is None
    assert len(full.segments) == len(full.deposit_steps) == 300
    assert not any(item.startswith('path_sampled:') for item in full.source.unresolved)
    saved = load_job(tmp_path / 'full.json')
    assert len(saved.segments) == 300
    assert saved.segments[-1].end_positions['X'] == 299
