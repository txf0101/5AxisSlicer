"""Pose reuse must preserve exact placements and machine isolation."""

from dataclasses import replace

import pytest

pytest.importorskip("fcl")

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE, MachineProfile
from five_axis_slicer.simulation.kinematics import evaluate_scene_pose
from five_axis_slicer.simulation.motion import MotionValidator
from five_axis_slicer.simulation.motion_pose import MotionPoseCache
from test_simulation_motion import _scene
from five_axis_slicer.simulation.geometry import CollisionGeometry
from five_axis_slicer.simulation.geometry import CollisionBody
from five_axis_slicer.simulation.static_collision import FCLStaticBackend


def test_exact_fk_reuse_eviction_and_invalid_inputs(monkeypatch) -> None:
    profile = GENERIC_XYZAC_REFERENCE
    cache = MotionPoseCache(profile, capacity=2)
    original = MachineProfile.forward_kinematics
    calls = []

    def counted(self, positions=None):
        calls.append(positions)
        return original(self, positions)

    monkeypatch.setattr(MachineProfile, "forward_kinematics", counted)
    a = cache.fk({"X": 1.0})
    assert cache.fk({"X": 1.0}) is a
    assert len(calls) == 1
    assert cache.fk({"X": 1.0 + 1e-10})["tool"].translation != a["tool"].translation
    cache.fk({"X": 2.0})
    assert cache.fk({"X": 1.0}) == a
    assert len(calls) == 4
    with pytest.raises(KeyError):
        cache.fk({"missing": 1.0})
    assert len(cache._fk) == 2
    with pytest.raises(TypeError):
        a["tool"] = a["tool"]


def test_cached_transforms_match_fk_including_changed_and_baked_placement() -> None:
    profile = GENERIC_XYZAC_REFERENCE
    scene = _scene("tool", (1, 2, 3), "c_table", (4, 5, 6))
    cache = MotionPoseCache(profile)
    for q in ({"X": 3, "A": 0.4, "C": 0.7}, {"C": 6.283185307179586}):
        expected = evaluate_scene_pose(scene, profile, q)
        for item in scene.instances:
            assert cache.transform(scene, item, cache.fk(q)) == expected.instance_transforms[item.instance_id]
        moved = replace(scene.instances[0], T_link_from_part=RigidTransform.from_translation(
            (9, 2, 3), source_frame="moving", target_frame="tool"))
        changed = replace(scene, instances=(moved, scene.instances[1]))
        assert cache.transform(changed, moved, cache.fk(q)) == evaluate_scene_pose(
            changed, profile, q).instance_transforms["moving"]
    baked = replace(scene.instances[0], placement_status="baked_source")
    registered = replace(scene, instances=(baked, scene.instances[1]),
                         T_machine_from_source=RigidTransform.from_translation(
                             (10, 11, 12), source_frame="assembly_source", target_frame="machine"),
                         setup_basis="nominal_unverified")
    assert cache.transform(registered, baked, cache.fk({})) == evaluate_scene_pose(
        registered, profile, {}).instance_transforms["moving"]


def test_validator_rejects_cache_from_another_profile() -> None:
    profile = GENERIC_XYZAC_REFERENCE
    other = replace(profile, name=profile.name + " copy")
    with pytest.raises(ValueError, match="different machine profile"):
        MotionValidator(_scene("tool", (0, 0, 0), "machine", (1, 0, 0)), profile, {},
                        pose_cache=MotionPoseCache(other))


def test_unknown_unrelated_scene_link_remains_indeterminate() -> None:
    scene = _scene("tool", (0, 0, 0), "machine", (5, 0, 0))
    invalid = replace(scene.instances[1], instance_id="invalid", link_id="unknown",
                      T_link_from_part=RigidTransform.from_translation(
                          (0, 0, 0), source_frame="invalid", target_frame="unknown"))
    scene = replace(scene, instances=scene.instances + (invalid,))
    validator = MotionValidator(scene, GENERIC_XYZAC_REFERENCE, {
        key: CollisionGeometry("sphere", (0.4,)) for key in ("moving", "obstacle")})
    assert validator.check_pair("moving", "obstacle", {"X": 0}, {"X": 1}).outcome == "indeterminate"


def test_geometry_cache_eviction_keeps_pair_outcomes_and_owners_bounded():
    transform = RigidTransform.from_translation((0, 0, 0), source_frame="body", target_frame="machine")
    backend = FCLStaticBackend(geometry_cache_limit=2)
    fixed = CollisionBody("fixed", "w", "workpiece", CollisionGeometry("sphere", (1,)),
                          replace(transform, source_frame="fixed"))
    for radius in (0.5, 0.6, 0.7, 0.8, 0.5):
        moving = CollisionBody("moving", "tool", "tool", CollisionGeometry("sphere", (radius,)),
                               replace(transform, source_frame="moving"))
        assert backend.query(moving, fixed).classification == "collision"
        separated = replace(moving, T_machine_from_body=RigidTransform.from_translation(
            (4, 0, 0), source_frame="moving", target_frame="machine"))
        assert backend.query(separated, fixed).classification == "separated"
        assert len(backend._geometry_cache) <= 2
    # Distinct immutable mesh objects must release their identity owners too.
    vertices = ((0,0,0), (1,0,0), (0,1,0), (0,0,1))
    faces = ((0,2,1), (0,1,3), (0,3,2), (1,2,3))
    for i in range(10):
        mesh = CollisionGeometry("mesh", vertices_mm=tuple((x+i,y,z) for x,y,z in vertices),
                                 triangles=faces)
        backend._shape(mesh)
        assert len(backend._mesh_owners) <= 2
