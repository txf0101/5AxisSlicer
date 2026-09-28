"""Compare frozen analytic fixtures through FCL, Tesseract Bullet and OCCT.

Run with PYTHONPATH=src plus the isolated optional-backend target directory.
The script writes evidence; it is not a production collision checker.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import cadquery as cq
import psutil
from OCP.BRepExtrema import BRepExtrema_DistShapeShape

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.simulation.geometry import CollisionBody, CollisionGeometry, mesh_from_cad
from five_axis_slicer.simulation.static_collision import FCLStaticBackend
from five_axis_slicer.validation.indexed_tube import CollisionBox, _sphere_box_intersects


@dataclass(frozen=True)
class Fixture:
    case_id: str
    first: CollisionGeometry
    second: CollisionGeometry
    second_x_mm: float
    expected: str
    expected_clearance_mm: float | None


def _body(name: str, geometry: CollisionGeometry, x: float) -> CollisionBody:
    transform = RigidTransform.from_rotation_translation(
        ((1, 0, 0), (0, 1, 0), (0, 0, 1)), (x, 0, 0),
        source_frame=name, target_frame="machine",
    )
    return CollisionBody(name, name, "machine", geometry, transform)


def _fixtures() -> tuple[Fixture, ...]:
    box = CollisionGeometry("box", (2, 2, 2))
    sphere = CollisionGeometry("sphere", (1,))
    hole = cq.Workplane("XY").box(4, 4, 1).faces(">Z").workplane().hole(2).val()
    enclosure = cq.Workplane("XY").box(4, 4, 4).val()
    small = CollisionGeometry("sphere", (0.4,))
    return (
        Fixture("B01_separated", box, sphere, 4, "separated", 2),
        Fixture("B01_tangent", box, sphere, 2, "collision", 0),
        Fixture("B01_overlap", box, sphere, 1.5, "collision", None),
        Fixture("B01_cylinder", box, CollisionGeometry("cylinder", (1, 2)), 4,
                "separated", 2),
        Fixture("B02_thin_plate", CollisionGeometry("box", (0.05, 2, 2)), small,
                0.5, "separated", 0.075),
        Fixture("B02_concave_hole", mesh_from_cad(hole, deflection_mm=0.02), small, 0,
                "separated", 0.6),
        Fixture("B02_mesh_containment", mesh_from_cad(enclosure, deflection_mm=0.02),
                small, 0, "collision", None),
    )


def _urdf_geometry(geometry: CollisionGeometry, path: Path) -> str:
    if geometry.kind == "box":
        return f'<box size="{" ".join(map(str, geometry.dimensions_mm))}"/>'
    if geometry.kind == "sphere":
        return f'<sphere radius="{geometry.dimensions_mm[0]}"/>'
    if geometry.kind == "cylinder":
        return (f'<cylinder radius="{geometry.dimensions_mm[0]}" '
                f'length="{geometry.dimensions_mm[1]}"/>')
    assert geometry.cad_solid is not None
    cq.exporters.export(cq.Shape(geometry.cad_solid), str(path))
    return f'<mesh filename="{path.as_posix()}"/>'


def _bullet_query(fixture: Fixture) -> tuple[str, float | None, float, float, int]:
    from tesseract_robotics.tesseract_collision import (
        ContactRequest, ContactResultMap, ContactResultVector, ContactTestType_CLOSEST,
    )
    from tesseract_robotics.tesseract_common import (
        CollisionMarginData, FilesystemPath, GeneralResourceLocator, Isometry3d, VectorString,
    )
    from tesseract_robotics.tesseract_environment import Environment
    import numpy as np

    with tempfile.TemporaryDirectory(prefix="sim08a_ascii_") as temporary:
        root = Path(temporary)
        first_xml = _urdf_geometry(fixture.first, root / "first.stl")
        second_xml = _urdf_geometry(fixture.second, root / "second.stl")
        urdf = root / "pair.urdf"
        srdf = root / "pair.srdf"
        config = root / "contact_manager_plugins.yaml"
        urdf.write_text(
            '<robot name="pair" xmlns:tesseract="http://www.tesseract.org" '
            'tesseract:make_convex="false"><link name="world"/>'
            f'<link name="a"><collision><geometry>{first_xml}</geometry></collision></link>'
            f'<link name="b"><collision><geometry>{second_xml}</geometry></collision></link>'
            '<joint name="ja" type="fixed"><parent link="world"/><child link="a"/></joint>'
            '<joint name="jb" type="fixed"><parent link="world"/><child link="b"/></joint>'
            '</robot>', encoding="utf-8",
        )
        srdf.write_text(
            '<robot name="pair"><contact_managers_plugin_config '
            'filename="contact_manager_plugins.yaml"/></robot>', encoding="utf-8",
        )
        config.write_text(
            'contact_manager_plugins:\n'
            '  search_libraries: [tesseract_collision_bullet_factories]\n'
            '  discrete_plugins:\n'
            '    default: BulletDiscreteBVHManager\n'
            '    plugins:\n'
            '      BulletDiscreteBVHManager: {class: BulletDiscreteBVHManagerFactory}\n',
            encoding="utf-8",
        )
        memory_before = psutil.Process().memory_info().rss
        start = time.perf_counter()
        locator = GeneralResourceLocator()
        urdf_file = FilesystemPath(str(urdf))
        srdf_file = FilesystemPath(str(srdf))
        environment = Environment()
        if not environment.init(urdf_file, srdf_file, locator):
            raise RuntimeError("Tesseract fixture initialization failed")
        manager = environment.getDiscreteContactManager()
        names = VectorString()
        names.push_back("a")
        names.push_back("b")
        manager.setActiveCollisionObjects(names)
        margin = CollisionMarginData(100.0)
        manager.setCollisionMarginData(margin)
        setup_ms = (time.perf_counter() - start) * 1000
        matrix = np.eye(4)
        matrix[0, 3] = fixture.second_x_mm
        pose = Isometry3d(matrix)
        manager.setCollisionObjectsTransform("b", pose)
        request = ContactRequest(ContactTestType_CLOSEST)
        start = time.perf_counter()
        result = ContactResultMap()
        manager.contactTest(result, request)
        elapsed_us = (time.perf_counter() - start) * 1e6
        output = ContactResultVector()
        result.flattenMoveResults(output)
        if not output:
            return "indeterminate", None, elapsed_us, setup_ms, 0
        distance = float(output[0].distance)
        return ("collision" if distance <= 0 else "separated", distance,
                elapsed_us, setup_ms, psutil.Process().memory_info().rss - memory_before)


def _occt_distance(fixture: Fixture) -> float | None:
    if fixture.first.cad_solid is None:
        return fixture.expected_clearance_mm
    first = fixture.first.cad_solid
    second = cq.Workplane("XY").sphere(fixture.second.dimensions_mm[0]).val()
    second = second.translate((fixture.second_x_mm, 0, 0))
    result = BRepExtrema_DistShapeShape(first, second.wrapped)
    result.Perform()
    return float(result.Value()) if result.IsDone() else None


def _legacy_query(fixture: Fixture) -> dict[str, object]:
    if fixture.first.kind != "box" or fixture.second.kind != "sphere":
        return {"classification": "unsupported", "distance_mm": None,
                "reason": "legacy checker only supports nozzle sphere against axis-aligned box"}
    edges = fixture.first.dimensions_mm
    obstacle = CollisionBox("box", "machine", tuple(-x / 2 for x in edges),
                            tuple(x / 2 for x in edges))
    collided = _sphere_box_intersects((fixture.second_x_mm, 0, 0),
                                      fixture.second.dimensions_mm[0], obstacle)
    return {"classification": "collision" if collided else "separated",
            "distance_mm": None, "reason": "legacy sphere-AABB binary predicate"}


def _fixture_json(item: Fixture) -> dict[str, object]:
    def geometry(value: CollisionGeometry) -> dict[str, object]:
        return {"kind": value.kind, "dimensions_mm": value.dimensions_mm,
                "vertices_mm": value.vertices_mm, "triangles": value.triangles,
                "approximation_mm": value.approximation_mm}
    return {"case_id": item.case_id, "first": geometry(item.first),
            "second": geometry(item.second), "second_x_mm": item.second_x_mm,
            "expected": item.expected, "expected_clearance_mm": item.expected_clearance_mm}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    fixtures = _fixtures()
    backend = FCLStaticBackend()
    rows: list[dict[str, object]] = []
    for item in fixtures:
        a = _body("a", item.first, 0)
        b = _body("b", item.second, item.second_x_mm)
        before = psutil.Process().memory_info().rss
        start = time.perf_counter()
        fcl_result = backend.query(a, b)
        fcl_us = (time.perf_counter() - start) * 1e6
        fcl_rss_delta = psutil.Process().memory_info().rss - before
        bullet_class, bullet_distance, bullet_us, bullet_setup_ms, bullet_rss = _bullet_query(item)
        legacy = _legacy_query(item)
        fcl_error = (abs(fcl_result.distance_mm - item.expected_clearance_mm)
                     if item.expected_clearance_mm is not None
                     and fcl_result.distance_mm is not None else None)
        bullet_error = (abs(bullet_distance - item.expected_clearance_mm)
                        if item.expected_clearance_mm is not None
                        and bullet_distance is not None else None)
        rows.append({
            "case_id": item.case_id, "expected": item.expected,
            "expected_clearance_mm": item.expected_clearance_mm,
            "occt_surface_distance_mm": _occt_distance(item),
            "legacy": legacy,
            "fcl": {"classification": fcl_result.classification,
                    "distance_mm": fcl_result.distance_mm, "query_us": fcl_us,
                    "rss_delta_bytes": fcl_rss_delta,
                    "distance_error_mm": fcl_error,
                    "false_positive": fcl_result.classification == "collision"
                    and item.expected == "separated",
                    "false_negative": fcl_result.classification == "separated"
                    and item.expected == "collision"},
            "tesseract_bullet": {"classification": bullet_class,
                                 "distance_mm": bullet_distance, "query_us": bullet_us,
                                 "setup_ms": bullet_setup_ms, "rss_delta_bytes": bullet_rss,
                                 "distance_error_mm": bullet_error,
                                 "false_positive": bullet_class == "collision"
                                 and item.expected == "separated",
                                 "false_negative": bullet_class == "separated"
                                 and item.expected == "collision"},
        })
    payload = json.dumps([_fixture_json(item) for item in fixtures],
                         sort_keys=True, separators=(",", ":")).encode()
    result = {
        "fixture_input_sha256": hashlib.sha256(payload).hexdigest(),
        "platform": platform.platform(), "python": platform.python_version(),
        "cpu": platform.processor(),
        "backends": {"fcl": "python-fcl " + importlib.metadata.version("python-fcl"),
                     "tesseract_bullet": "tesseract-robotics "
                     + importlib.metadata.version("tesseract-robotics"),
                     "occt": "cadquery-ocp " + importlib.metadata.version("cadquery-ocp")},
        "measurement_note": "Single cold-ish query per case; RSS is process delta, not peak."
                            " CAD meshes use 0.02 mm tessellation deflection.",
        "cases": rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({row["case_id"]: (row["fcl"]["classification"],
                                       row["tesseract_bullet"]["classification"])
                      for row in rows}, ensure_ascii=False))


if __name__ == "__main__":
    main()
