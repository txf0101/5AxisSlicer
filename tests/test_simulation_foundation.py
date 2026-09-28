"""Independent setup and motion checks for SIM01, SIM07 and SIM02."""

from __future__ import annotations

import hashlib
import json
import math
import struct
from dataclasses import replace
from pathlib import Path

import cadquery as cq
import pytest
from jsonschema import Draft202012Validator

from five_axis_slicer.kinematics.xyzac import MachineAxisSample, MachineAxisTrajectory
from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathEvent
from five_axis_slicer.simulation.assets import (
    bind_instance,
    bind_instances,
    import_step_scene,
    import_stl_instance,
    inspect_stl,
    load_scene,
    save_scene,
    verify_scene_assets,
)
from five_axis_slicer.simulation.contracts import (
    ContactRule,
    SceneAsset,
    SceneInstance,
    SimulationReport,
    SimulationScene,
    SimulationSource,
)
from five_axis_slicer.simulation.kinematics import attach_tcp, evaluate_scene_pose, trial_jog
from five_axis_slicer.simulation.source import generated_source, imported_nc_source


def _asset(path: Path) -> SceneAsset:
    path.write_bytes(b"asset")
    return SceneAsset(
        "visual", str(path), hashlib.sha256(b"asset").hexdigest(), "stl", "mm", "visual"
    )


def _scene(path: Path) -> SimulationScene:
    profile = GENERIC_XYZAC_REFERENCE
    instance = SceneInstance(
        "part",
        "probe",
        "workpiece",
        "c_table",
        "visual",
        None,
        "probe#1",
        RigidTransform(
            RigidTransform.identity("c_table").matrix,
            source_frame="part",
            target_frame="c_table",
        ),
    )
    return SimulationScene("scene", profile.profile_id, (_asset(path),), (instance,))


def test_report_never_marks_unknown_or_collision_as_passed() -> None:
    digest = "a" * 64
    with pytest.raises(ValueError, match="cannot pass"):
        SimulationReport("ready", "passed", digest, digest, 1, 1, 0)
    with pytest.raises(ValueError, match="cannot pass"):
        SimulationReport("ready", "passed", digest, digest, 1, 0, 1)
    assert (
        SimulationReport("warning", "indeterminate", digest, digest, 1, 1, 0).outcome
        == "indeterminate"
    )
    passed = SimulationReport(
        "ready",
        "passed",
        digest,
        digest,
        2,
        0,
        0,
        backend_id="analytic",
        tolerance_mm=0.01,
        coverage_fraction=1.0,
        checked_pairs=(("part_a", "part_b"),),
    )
    assert SimulationReport.from_json(passed.to_json()) == passed
    schema = json.loads(
        (Path(__file__).parents[1] / "schemas/simulation_report_v1.schema.json").read_text()
    )
    Draft202012Validator(schema).validate(passed.to_json())


def test_allowed_contact_requires_local_reason_and_event() -> None:
    with pytest.raises(ValueError, match="requires"):
        ContactRule("nozzle", "stock", 0.0, allowed=True, reason="deposit")
    rule = ContactRule(
        "nozzle",
        "stock",
        0.0,
        allowed=True,
        reason="deposition",
        event_type="extrude",
        local_region_id="tip",
    )
    assert ContactRule.from_json(rule.to_json()) == rule


def test_source_requires_explicit_nc_modal_and_controller_qualification() -> None:
    with pytest.raises(ValueError, match="initial modal"):
        SimulationSource("imported_nc", "a" * 64, "geometry_only")
    with pytest.raises(ValueError, match="controller time"):
        SimulationSource("imported_nc", "a" * 64, "controller_verified", initial_modal={"G": "90"})
    source = imported_nc_source(
        "a" * 64,
        initial_positions={"C": 2 * math.pi},
        initial_modal={
            "distance_mode": "G90",
            "feed_mode": "G93",
            "units": "G21",
            "extrusion_mode": "M83",
        },
        controller_id="controller",
        macro_version=None,
        unknown_macros=True,
    )
    assert source.time_grade == "geometry_only"
    assert "macro_semantics_unknown" in source.unresolved
    assert source.initial_positions["C"] == 2 * math.pi
    schema = json.loads(
        (Path(__file__).parents[1] / "schemas/simulation_source_v1.schema.json").read_text()
    )
    Draft202012Validator(schema).validate(source.to_json())
    assert SimulationSource.from_json(source.to_json()) == source


def test_rotary_and_dwell_do_not_inherit_xyz_estimated_seconds() -> None:
    path = GeneratedToolpath(
        "path",
        "operation",
        events=(ToolpathEvent("dwell", "dwell", "operation", "stage", duration_s=2),),
    )
    trajectory = MachineAxisTrajectory(
        "trajectory",
        "profile",
        "path",
        (
            MachineAxisSample("p1", 0, {"X": 0, "A": 0, "C": 0}),
            MachineAxisSample("p2", 1e-6, {"X": 0, "A": 0, "C": 2 * math.pi}),
        ),
    )
    qualified = generated_source(path, trajectory, initial_positions={"X": 0, "C": 0})
    assert qualified.time_grade == "geometry_only"
    assert set(qualified.unresolved) == {
        "rotary_time_unqualified",
        "dwell_time_unqualified",
        "zero_xyz_time_unqualified",
        "event_order_unknown",
    }


def test_step_instances_reopen_and_asset_change_is_detected(tmp_path: Path) -> None:
    step = tmp_path / "two.step"
    assembly = cq.Assembly(name="root")
    assembly.add(cq.Workplane("XY").box(1, 2, 3), name="first")
    assembly.add(cq.Workplane("XY").box(2, 3, 4).translate((8, 0, 0)), name="second")
    assembly.save(str(step))
    scene = import_step_scene(
        step, scene_id="two", machine_profile_id="profile", root_link_id="machine"
    )
    assert len(scene.instances) == 2
    assert len({part.source_selector for part in scene.instances}) == 2
    assert all(part.cad_occurrence_matrix is not None for part in scene.instances)
    assert scene.assets[0].sha256 == scene.assets[1].sha256
    schema = json.loads(
        (Path(__file__).parents[1] / "schemas/simulation_scene_v1.schema.json").read_text()
    )
    Draft202012Validator(schema).validate(scene.to_json())
    saved = tmp_path / "scene.json"
    save_scene(saved, scene)
    assert load_scene(saved).fingerprint == scene.fingerprint
    step.write_bytes(step.read_bytes() + b"changed")
    assert verify_scene_assets(scene) == ("changed:assembly_visual", "changed:assembly_collision")
    with pytest.raises(ValueError, match="changed"):
        load_scene(saved)
    step.unlink()
    assert verify_scene_assets(scene) == ("missing:assembly_visual", "missing:assembly_collision")
    with pytest.raises(ValueError, match="missing"):
        load_scene(saved)


def test_stl_requires_unit_and_preserves_scale(tmp_path: Path) -> None:
    stl = tmp_path / "triangle.stl"
    stl.write_bytes(b" " * 80 + struct.pack("<I", 1) + b"\0" * 50)
    scene = _scene(tmp_path / "asset.stl")
    with pytest.raises(ValueError, match="unit"):
        inspect_stl(stl, source_unit="unknown")
    imported = import_stl_instance(
        scene, stl, source_unit="inch", instance_id="fixture", role="fixture", link_id="machine"
    )
    assert imported.assets[-1].source_scale_to_mm == 25.4
    assert SimulationScene.from_json(imported.to_json()).fingerprint == imported.fingerprint


def test_nonzero_centers_mixed_motion_and_trial_jog(tmp_path: Path) -> None:
    scene = _scene(tmp_path / "asset.stl")
    profile = GENERIC_XYZAC_REFERENCE
    joints = tuple(
        replace(joint, rotation_center_mm={"A": (0, 10, 0), "C": (5, 0, 0)}[joint.joint_id])
        if joint.joint_id in {"A", "C"}
        else joint
        for joint in profile.joints
    )
    profile = replace(profile, joints=joints).validate()
    initial = {key: 0.0 for key in ("X", "Y", "Z", "A", "C")}
    pose = evaluate_scene_pose(scene, profile, initial)
    assert pose.instance_transforms["part"].transform_point((6, 0, 0)) == pytest.approx((6, 0, 0))
    assert pose.tcp_basis == "default_unmeasured"
    assert pose.tcp_transform is not None
    assert pose.tcp_transform.transform_point((0, 0, 0)) == pytest.approx((0, 0, 0))
    moved = evaluate_scene_pose(
        scene, profile, {"X": 10, "Y": 20, "Z": 30, "A": math.pi / 2, "C": math.pi / 2}
    )
    # Independent geometry: C around (5,0,0): (6,0,0)->(5,1,0);
    # A around (0,10,0): (5,1,0)->(5,10,-9).
    assert moved.instance_transforms["part"].transform_point((6, 0, 0)) == pytest.approx(
        (5, 10, -9)
    )
    assert trial_jog(scene, profile, initial, "C", 2 * math.pi).joint_positions["C"] == 2 * math.pi
    assert initial["C"] == 0
    with pytest.raises(ValueError, match="soft limit"):
        trial_jog(scene, profile, initial, "A", math.pi)
    tcp = RigidTransform.from_rotation_translation(
        ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
        (0, 0, -5),
        source_frame="tcp",
        target_frame="tool",
    )
    tcp_pose = evaluate_scene_pose(
        attach_tcp(scene, profile, tcp), profile, {"X": 10, "Y": 20, "Z": 30}
    )
    assert tcp_pose.tcp_transform is not None
    assert tcp_pose.tcp_transform.transform_point((0, 0, 0)) == pytest.approx((10, 20, 25))
    assert tcp_pose.tcp_basis == "visually_set"


def test_binding_at_reference_preserves_pose_and_then_moves(tmp_path: Path) -> None:
    scene = _scene(tmp_path / "asset.stl")
    source = replace(
        scene.instances[0],
        link_id="machine",
        role="machine",
        T_link_from_part=RigidTransform(
            RigidTransform.identity("machine").matrix,
            source_frame="part",
            target_frame="machine",
        ),
    )
    scene = replace(scene, instances=(source,))
    profile = GENERIC_XYZAC_REFERENCE
    reference = {"X": 10, "Y": 0, "Z": 0, "A": 0, "C": 0}
    bound = bind_instance(scene, profile, "part", "tool", reference, role="tool")
    assert bound.setup_basis == "nominal_unverified"
    assert bound.instances[0].placement_status == "bound_nominal"
    at_reference = evaluate_scene_pose(bound, profile, reference)
    assert at_reference.instance_transforms["part"].transform_point((1, 2, 3)) == pytest.approx(
        (1, 2, 3)
    )
    moved = trial_jog(bound, profile, reference, "X", 5)
    assert moved.instance_transforms["part"].transform_point((1, 2, 3)) == pytest.approx((6, 2, 3))


def test_reference_grouping_registration_and_signed_jogs(tmp_path: Path) -> None:
    profile = GENERIC_XYZAC_REFERENCE
    source = _scene(tmp_path / "asset.stl")
    parts = tuple(
        replace(
            source.instances[0], instance_id=instance_id, name="repeated bracket",
            link_id="machine", role="machine", source_selector=f"bracket#{index}",
            T_link_from_part=RigidTransform(
                RigidTransform.identity("machine").matrix,
                source_frame=instance_id, target_frame="machine",
            ),
            placement_status="baked_source",
        )
        for index, instance_id in enumerate(("base", "head", "bed"), start=1)
    )
    scene = replace(source, instances=parts)
    reference = {"X": 100.0, "Y": 100.0, "Z": 100.0, "A": 0.0, "C": 0.0}
    registration = RigidTransform.from_rotation_translation(
        ((1, 0, 0), (0, 1, 0), (0, 0, 1)), (50, 0, 0),
        source_frame="assembly_source", target_frame="machine",
    )
    grouped = bind_instances(
        scene, profile, {"head": ("tool", "tool"), "bed": ("c_table", "workpiece")},
        reference, T_machine_from_source=registration,
    )
    assert {item.instance_id: item.placement_status for item in grouped.instances} == {
        "base": "baked_source", "head": "bound_nominal", "bed": "bound_nominal"
    }
    assert grouped.reference_positions == reference
    saved = tmp_path / "grouped.json"
    save_scene(saved, grouped)
    reopened = load_scene(saved)
    assert reopened.fingerprint == grouped.fingerprint
    Draft202012Validator(json.loads(
        (Path(__file__).parents[1] / "schemas/simulation_scene_v1.schema.json").read_text()
    )).validate(reopened.to_json())
    home = evaluate_scene_pose(reopened, profile, reference)
    for instance_id in ("head", "bed"):
        assert home.instance_transforms[instance_id].transform_point((1, 0, 0)) == pytest.approx(
            (51, 0, 0)
        )
    for axis, expected in {"X": (61, 0, 0), "Y": (51, 10, 0), "Z": (51, 0, 10)}.items():
        moved = trial_jog(reopened, profile, reference, axis, 10)
        assert moved.instance_transforms["head"].transform_point((1, 0, 0)) == pytest.approx(expected)
        assert moved.instance_transforms["bed"].transform_point((1, 0, 0)) == pytest.approx((51, 0, 0))
        negative = trial_jog(reopened, profile, reference, axis, -10)
        assert negative.instance_transforms["head"].transform_point((1, 0, 0)) == pytest.approx(
            tuple(2 * start - end for start, end in zip((51, 0, 0), expected, strict=True))
        )
    for axis, point, positive, negative in (
        ("A", (0, 1, 0), (50, 0, 1), (50, 0, -1)),
        ("C", (1, 0, 0), (0, 51, 0), (0, -51, 0)),
    ):
        for delta, expected in ((math.pi / 2, positive), (-math.pi / 2, negative)):
            moved = trial_jog(reopened, profile, reference, axis, delta)
            assert moved.instance_transforms["bed"].transform_point(point) == pytest.approx(expected)
            assert moved.instance_transforms["head"].transform_point(point) == pytest.approx(
                (point[0] + 50, point[1], point[2])
            )
            assert moved.instance_transforms["base"].transform_point(point) == pytest.approx(
                (point[0] + 50, point[1], point[2])
            )
    with pytest.raises(ValueError, match="share reference"):
        bind_instance(grouped, profile, "base", "machine", {**reference, "X": 0})
