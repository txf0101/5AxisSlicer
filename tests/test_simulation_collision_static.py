"""Independent analytic and CAD fixtures for static machine collision queries."""

from __future__ import annotations

import cadquery as cq
import pytest
from dataclasses import replace

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.simulation.geometry import (
    CollisionBody, CollisionGeometry, mesh_from_cad, mesh_is_watertight,
)
from five_axis_slicer.simulation.static_collision import FCLStaticBackend


pytest.importorskip("fcl")


def _body(name: str, geometry: CollisionGeometry, xyz: tuple[float, float, float]) -> CollisionBody:
    transform = RigidTransform.from_rotation_translation(
        ((1, 0, 0), (0, 1, 0), (0, 0, 1)), xyz,
        source_frame=name, target_frame="machine",
    )
    return CollisionBody(name, name, "machine", geometry, transform)


def test_sphere_box_analytic_separation_touch_overlap_and_containment() -> None:
    backend = FCLStaticBackend()
    box = _body("box", CollisionGeometry("box", (2, 2, 2)), (0, 0, 0))
    sphere = CollisionGeometry("sphere", (1,))
    assert backend.query(box, _body("sphere", sphere, (4, 0, 0))).distance_mm == pytest.approx(2)
    assert backend.query(box, _body("sphere", sphere, (2, 0, 0))).classification == "collision"
    assert backend.query(box, _body("sphere", sphere, (1.5, 0, 0))).classification == "collision"
    assert backend.query(box, _body("sphere", sphere, (0, 0, 0))).classification == "collision"
    near = backend.query(box, _body("sphere", sphere, (2.5, 0, 0)), clearance_mm=1)
    assert near.classification == "clearance"
    assert near.distance_mm == pytest.approx(0.5)


def test_concave_hole_is_open_and_solid_containment_is_found() -> None:
    backend = FCLStaticBackend()
    holed = cq.Workplane("XY").box(4, 4, 1).faces(">Z").workplane().hole(2).val()
    hole_body = _body("hole", mesh_from_cad(holed, deflection_mm=0.02), (0, 0, 0))
    probe = _body("probe", CollisionGeometry("sphere", (0.4,)), (0, 0, 0))
    result = backend.query(hole_body, probe)
    assert result.classification == "separated"
    assert result.distance_mm == pytest.approx(0.6, abs=0.03)

    solid = cq.Workplane("XY").box(4, 4, 4).val()
    enclosure = _body("enclosure", mesh_from_cad(solid, deflection_mm=0.02), (0, 0, 0))
    assert backend.query(enclosure, probe).classification == "collision"


def test_mesh_error_band_and_missing_face_cannot_pass() -> None:
    backend = FCLStaticBackend()
    box = cq.Workplane("XY").box(2, 2, 2).val()
    mesh = mesh_from_cad(box, deflection_mm=0.1)
    first = _body("first", mesh, (0, 0, 0))
    close = _body("close", CollisionGeometry("sphere", (0.4,)), (1.5, 0, 0))
    assert backend.query(first, close).classification == "indeterminate"
    broken = CollisionGeometry(
        "mesh", vertices_mm=mesh.vertices_mm, triangles=mesh.triangles[:-1],
        watertight=False,
    )
    result = backend.query(_body("broken", broken, (0, 0, 0)), close)
    assert result.classification == "indeterminate"
    assert result.reason == "mesh_not_watertight"
    flipped = list(mesh.triangles)
    a, b, c = flipped[0]
    flipped[0] = (a, c, b)
    assert not mesh_is_watertight(mesh.vertices_mm, tuple(flipped))


def test_cached_objects_do_not_reuse_old_pose_shape_or_uncertainty() -> None:
    backend = FCLStaticBackend()
    fixed = _body("fixed", CollisionGeometry("box", (2, 2, 2)), (0, 0, 0))
    for size, x, error, clearance in (
        (0.4, 4, 0, 0), (0.4, 1, 0, 0), (0.8, 1.5, 0, 0),
        (0.4, 1.5, 0.2, 0), (0.4, 1.5, 0, 0.3), (0.4, 4, 0, 0),
    ):
        moving = _body("moving", CollisionGeometry("sphere", (size,), approximation_mm=error), (x, 0, 0))
        expected = FCLStaticBackend().query(fixed, moving, clearance_mm=clearance)
        assert backend.query(fixed, moving, clearance_mm=clearance) == expected
    old_object = backend._object(fixed)
    assert backend._object(replace(fixed)) is old_object
    for x in range(1030):
        backend._object(_body("many", fixed.geometry, (x, 0, 0)))
    assert len(backend._objects) == 1024
    assert backend.query(fixed, moving) == FCLStaticBackend().query(fixed, moving)


def test_mesh_only_containment_preserves_holes_and_changed_geometry() -> None:
    backend = FCLStaticBackend()
    probe = _body("probe", CollisionGeometry("sphere", (0.1,)), (0, 0, 0))
    holed = cq.Workplane("XY").box(4, 4, 2).faces(">Z").workplane().hole(2).val()
    ring = replace(mesh_from_cad(holed, deflection_mm=0.02), cad_solid=None)
    enclosure = replace(mesh_from_cad(cq.Workplane("XY").box(4, 4, 4).val()), cad_solid=None)
    for geometry in (ring, enclosure, ring, enclosure):
        expected = "separated" if geometry is ring else "collision"
        assert backend.query(_body("mesh", geometry, (0, 0, 0)), probe).classification == expected
    # Containment precomputation belongs to the local mesh, not its world pose.
    assert backend.query(_body("mesh", enclosure, (8, 0, 0)), probe).classification == "separated"
    assert backend.query(_body("mesh", enclosure, (0, 0, 0)), probe).classification == "collision"
