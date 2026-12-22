"""Vectorised screens may skip only pairs the exact interval path certifies."""

from __future__ import annotations

from dataclasses import replace
import math

import numpy as np
import pytest

pytest.importorskip("fcl")

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.simulation.contracts import ContactRule
from five_axis_slicer.simulation.curved_command import CurvedCommand
from five_axis_slicer.simulation.material import DepositStep, MaterialLedger
from five_axis_slicer.simulation.nozzle_geometry import nozzle_collision_geometry
from five_axis_slicer.simulation.screen import certify_nodes, interval_depth
from five_axis_slicer.simulation.screen_beads import COVER, BeadTable, nominal_adjustment
from five_axis_slicer.simulation.screen_geometry import Enclosure, FastKinematics
from five_axis_slicer.simulation.service import SimulationSegment, SimulationService
from five_axis_slicer.simulation.static_collision import _mesh_contains_point
from test_simulation_nominal_material import _nozzle
from test_simulation_process_contact import _case


def _reports(*args, **kwargs):
    exact = SimulationService(screening=False).run(*args, **kwargs).report.to_json()
    fast_service = SimulationService()
    fast = fast_service.run(*args, **kwargs).report.to_json()
    return exact, fast


@pytest.mark.parametrize("mode", ["tangent", "penetration", "travel", "no_rule", "downward",
                                  "upper_tool", "tilted"])
def test_process_contact_reports_are_identical(mode):
    scene, profile, geometry, source, segments, deposits = _case()
    if mode == "no_rule":
        scene = replace(scene, contact_rules=())
    elif mode == "upper_tool":
        block = replace(scene.instances[1], role="tool", link_id="tool",
                        T_link_from_part=RigidTransform.from_translation(
                            (0, 0, -1), source_frame="fixture_body", target_frame="tool"))
        scene = replace(scene, instances=(scene.instances[0], block))
    elif mode == "tilted":
        segments = tuple(SimulationSegment({**s.start_positions, "A": 0.3, "C": 0.2},
                                           {**s.end_positions, "A": 0.3, "C": 0.2},
                                           s.event_type) for s in segments)
    elif mode != "tangent":
        z0 = 4.95 if mode == "penetration" else 5
        z1 = 4.95 if mode in {"penetration", "downward"} else 5
        event = "travel" if mode == "travel" else "extrude"
        segments = (segments[0], SimulationSegment({"X": 2, "Z": z0}, {"X": 3, "Z": z1}, event))
        deposits = (deposits[0], replace(deposits[1], event_type=event,
                                         material_mm3=0 if event == "travel" else 1))
    exact, fast = _reports(scene, profile, geometry, source, segments, deposit_steps=deposits)
    assert fast == exact


def _nominal_case(layers: int, rotate: bool = False):
    from test_simulation_service import _input

    scene, machine, geometry, source, _ = _input()
    scene = replace(scene, contact_rules=(ContactRule(
        "tool_body", "deposited_material", 0, True, "tip-only deposition", "extrude",
        "tool_body:bottom_face"),), instances=(
            replace(scene.instances[0], source_selector="selected_nozzle:test"),
            scene.instances[1]), T_tool_from_tcp=RigidTransform.from_translation(
                (0, 0, 0), source_frame="tcp", target_frame="tool"))
    geometry["tool_body"] = nozzle_collision_geometry(_nozzle())
    segments, steps = [], []
    for layer in range(layers):
        z = 0.2 * (layer + 1)
        for track in range(3):
            y = 1.0 + 0.45 * track
            q0 = {"X": 1.0, "Y": y, "Z": z + 1, "C": 0.05 * layer if rotate else 0.0}
            q1 = {"X": 5.0, "Y": y, "Z": z + 1, "C": 0.05 * layer if rotate else 0.0}
            segments.append(SimulationSegment(q0, q1, "extrude"))
            steps.append(DepositStep(len(steps), (1, y, z + 0.9), (5, y, z + 0.9), "machine",
                                     f"l{layer}", "extrude", 0.36, 0.5, 0.2, (0, 0, 1),
                                     geometry_version="rounded_ruled_v2"))
    return scene, machine, geometry, source, tuple(segments), tuple(steps)


@pytest.mark.parametrize("layers", [1, 2])
def test_nominal_nozzle_stack_reports_are_identical(layers):
    scene, machine, geometry, source, segments, steps = _nominal_case(layers)
    exact, fast = _reports(scene, machine, geometry, source, segments, deposit_steps=steps)
    assert fast == exact


def test_certify_nodes_matches_bisection_semantics():
    # Exact distance 0.3 everywhere, bound width*1.0. Level 0 fails both
    # samples (1.0, 0.5); level 1 passes on the midpoint with width 0.25.
    def distance(pair: np.ndarray, u: np.ndarray) -> np.ndarray:
        del u
        return np.full(len(pair), 0.3)

    def threshold(pair: np.ndarray, width: np.ndarray) -> np.ndarray:
        del pair
        return width * 1.0
    assert certify_nodes(distance, threshold, 3, 1).all()
    assert not certify_nodes(distance, threshold, 3, 0).any()
    assert interval_depth(1 / 64) == 6
    assert interval_depth(1 / 32) == 5
    assert interval_depth(1 / 4096) == 6


def _point_mesh_distance(geometry, point):
    import fcl

    vertices = np.asarray(geometry.vertices_mm)
    faces = np.asarray(geometry.triangles, dtype=np.int32)
    model = fcl.BVHModel()
    model.beginModel(len(vertices), len(faces))
    model.addSubModel(vertices, faces)
    model.endModel()
    probe = fcl.CollisionObject(fcl.Sphere(1e-9), fcl.Transform(np.asarray(point, dtype=float)))
    return fcl.distance(fcl.CollisionObject(model), probe, fcl.DistanceRequest(),
                        fcl.DistanceResult())


@pytest.mark.parametrize("which", ["nozzle", "bead"])
def test_mesh_enclosure_never_exceeds_true_distance(which):
    if which == "nozzle":
        geometry = nozzle_collision_geometry(_nozzle())
    else:
        step = DepositStep(0, (0, 0, 0), (1.2, 0.3, 0.1), "w", "l", "extrude", 0.2, 0.5, 0.2,
                           (0, 0.2, 1), 0.45, 0.25, (0, -0.1, 1), "rounded_ruled_v2")
        bead = MaterialLedger(max_substep_mm=4).apply(step)[0]
        geometry = bead.collision_geometry()
    enclosure = Enclosure(geometry)
    rng = np.random.default_rng(7)
    low, high = np.min(geometry.vertices_mm, axis=0), np.max(geometry.vertices_mm, axis=0)
    points = rng.uniform(low - 3, high + 3, size=(400, 3))
    bounds = enclosure.distance(points)
    for point, bound in zip(points, bounds):
        inside = _mesh_contains_point(geometry, tuple(point))
        if inside:
            assert bound == 0
        else:
            assert bound <= _point_mesh_distance(geometry, point) + 1e-7


@pytest.mark.parametrize("version", ["box_v1", "rounded_ruled_v2", "rounded_ruled_v3"])
def test_bead_rows_enclose_collision_proxy_and_mirror_support(version):
    rng = np.random.default_rng(11)
    table = BeadTable()
    for trial in range(12):
        start = tuple(rng.uniform(-5, 5, 3))
        end = tuple(np.asarray(start) + rng.uniform(-2, 2, 3))
        normal = tuple(rng.normal(size=3) + np.array([0, 0, 3]))
        step = DepositStep(0, start, end, "w", "l", "extrude", 0.3, 0.55, 0.22,
                           normal if version != "box_v1" else None, 0.5, 0.2,
                           normal if version != "box_v1" else None, version)
        for bead in MaterialLedger(max_substep_mm=0.7).apply(step):
            row = table.arrays([bead])
            assert row is not None
            geometry = bead.collision_geometry()
            frame = bead.T_link_from_bead()
            points = np.asarray([frame.transform_point(p) for p in (
                geometry.vertices_mm if geometry.kind == "mesh" else _box_corners(geometry))])
            centre, radius = row.centre[0], row.radius[0]
            assert np.linalg.norm(points - centre, axis=1).max() <= radius + 1e-9
            assert geometry.radius_bound_mm <= radius + 1e-9
            assert geometry.approximation_mm <= row.approximation[0] + 1e-12
            spheres, radii, _ = row.cover(np.array([0]))
            gaps = np.linalg.norm(points[:, None, :] - spheres[None], axis=2) - radii[None]
            assert gaps.min(axis=1).max() <= 1e-9
            assert len(spheres) == len(COVER)
            rotation = _random_rotation(rng)
            matrix = np.eye(4)
            matrix[:3, :3], matrix[:3, 3] = rotation, rng.uniform(-3, 3, 3)
            assert row.top(matrix)[0] == pytest.approx(_exact_top(bead, matrix), abs=1e-11)
            axes = rng.normal(size=(16, 3))
            axes /= np.linalg.norm(axes, axis=1, keepdims=True)
            low, high = row.projection_bounds(np.zeros(len(axes), dtype=np.intp), axes)
            proj = points @ axes.T
            assert (low <= proj.min(axis=0) + 1e-8).all()
            assert (high >= proj.max(axis=0) - 1e-8).all()


def _box_corners(geometry):
    half = np.asarray(geometry.dimensions_mm) / 2
    return [tuple(half * np.array(s)) for s in np.ndindex(2, 2, 2) for s in [np.array(s) * 2 - 1]]


def _random_rotation(rng):
    q, r = np.linalg.qr(rng.normal(size=(3, 3)))
    q = q * np.sign(np.diag(r))
    if np.linalg.det(q) < 0:
        q[:, 0] = -q[:, 0]
    return q


def _exact_top(bead, matrix):
    transform = RigidTransform(tuple(map(tuple, matrix)), source_frame=bead.link_id,
                               target_frame="tool")
    if bead.sweep is not None:
        return (transform.translation[2] + bead.sweep.support_bound(
            transform.rotation[2], bead.u_start, bead.u_end) + bead.curve_error_mm)
    local = transform @ bead.T_link_from_bead()
    half = [v / 2 for v in bead.collision_geometry().dimensions_mm]
    return local.translation[2] + sum(abs(local.matrix[2][i]) * half[i] for i in range(3))


def test_scalar_nominal_adjustment_matches_cached_fit():
    rng = np.random.default_rng(5)
    for version in ("rounded_ruled_v2", "rounded_ruled_v3"):
        for _ in range(10):
            start = tuple(rng.uniform(-3, 3, 3))
            end = tuple(np.asarray(start) + rng.uniform(0.5, 2, 3))
            step = DepositStep(0, start, end, "w", "l", "extrude", 0.25, 0.5, 0.2,
                               (0, 0.1, 1), 0.48, 0.21, (0.05, 0, 1), version)
            bead = MaterialLedger(max_substep_mm=4).apply(step)[0]
            assert nominal_adjustment(bead.sweep) == pytest.approx(
                bead.sweep.nominal_width_adjustment(), abs=1e-10)


def test_fast_kinematics_matches_profile_and_respects_soft_limits():
    scene, profile, *_ = _case()
    kinematics = FastKinematics(profile)
    q = {"X": 12.5, "Y": 3.0, "Z": 40.0, "A": 0.4, "C": -1.1}
    exact = profile.forward_kinematics(q)
    fast = kinematics.fk(q)
    assert fast is not None
    for link, transform in exact.items():
        assert np.allclose(fast[link], np.asarray(transform.matrix), atol=1e-10)
    batch = kinematics.fk_batch(q, {**q, "C": 0.3}, np.array([0.0, 0.5, 1.0]))
    assert batch is not None and np.allclose(batch["c_table"][0], fast["c_table"], atol=1e-12)
    limited = next(j for j in profile.joints if j.soft_limit_max is not None)
    assert kinematics.fk({limited.joint_id: limited.soft_limit_max - limited.zero_offset + 1}) is None
    assert math.isfinite(float(fast["tool"][0, 3]))


def test_fast_support_bounds_exact_mesh_support():
    geometry = nozzle_collision_geometry(_nozzle())
    enclosure = Enclosure(geometry)
    rng = np.random.default_rng(23)
    axes = rng.normal(size=(200, 3))
    axes /= np.linalg.norm(axes, axis=1, keepdims=True)
    assert (enclosure.fast_support(axes) >= enclosure.support(axes) - 1e-9).all()


def test_multi_axis_curved_deposition_matches_exact_path():
    from dataclasses import replace as dc_replace
    from five_axis_slicer.manufacturing.own_printer import own_ac_profile
    from five_axis_slicer.simulation.freeform_bridge import _deposit_endpoint

    scene, _, geometry, source, *_ = _nominal_case(1)
    base = own_ac_profile()
    machine = dc_replace(base, joints=tuple(
        dc_replace(j, rotation_center_mm=(0.0, 0.0, 0.0), soft_limit_min=None, soft_limit_max=None)
        for j in base.joints
    ))
    scene = dc_replace(scene, machine_profile_id=machine.profile_id,
                       T_tool_from_tcp=RigidTransform.from_translation(
                           (0, 0, -18), source_frame="tcp", target_frame="tool"),
                       instances=(dc_replace(scene.instances[0],
                                             T_link_from_part=RigidTransform.from_translation(
                                                 (0, 0, -18), source_frame="tool_body",
                                                 target_frame="tool")),
                                  scene.instances[1]))
    def ik_table_point(theta: float, tilt_a: float) -> dict[str, float]:
        fk = machine.forward_kinematics({"X": 0, "Y": 0, "Z": 0, "A": tilt_a, "C": theta})
        p_world = fk["c_table"].transform_point((15.0 * math.cos(theta), 15.0 * math.sin(theta), 2.0))
        return {"X": p_world[0], "Y": p_world[1], "Z": p_world[2] + 18.0, "A": tilt_a, "C": theta}

    segments, steps = [], []
    for i in range(4):
        q0 = ik_table_point(0.03 * i, 0.2 + 0.005 * i)
        q1 = ik_table_point(0.03 * (i + 1), 0.2 + 0.005 * (i + 1))
        a_pt, n0 = _deposit_endpoint(q0, machine, 18.0, 0.2)
        b_pt, n1 = _deposit_endpoint(q1, machine, 18.0, 0.2)
        cmd = CurvedCommand(tuple(q0.items()), tuple(q1.items()), 18.0)
        segments.append(SimulationSegment(q0, q1, "extrude"))
        steps.append(DepositStep(i, a_pt, b_pt, "c_table", "L0", "extrude",
                                 0.045, 0.5, 0.2, n1, 0.5, 0.2, n0,
                                 "rounded_curve_v4", curve_command=cmd))
    exact, fast = _reports(scene, machine, geometry, source, tuple(segments),
                           deposit_steps=tuple(steps))
    assert fast == exact

