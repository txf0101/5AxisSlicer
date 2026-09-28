"""Explicitly uncalibrated XYZAC geometry for quick path experiments."""

from __future__ import annotations

import hashlib
import json
import math
import struct
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import GENERIC_XYZAC_REFERENCE
from .assets import inspect_stl
from .contracts import SceneAsset, SceneInstance, SimulationScene, SimulationSource
from .geometry import CollisionGeometry, mesh_is_watertight
from .job_io import SimulationJobInput, save_job
from .service import SimulationSegment


@dataclass(frozen=True, slots=True)
class IllustrativeDimensions:
    nozzle_radius_mm: float = 1.0
    nozzle_height_mm: float = 8.0
    carriage_width_mm: float = 18.0
    carriage_depth_mm: float = 18.0
    carriage_height_mm: float = 12.0
    table_radius_mm: float = 35.0
    table_height_mm: float = 4.0
    base_width_mm: float = 510.0
    base_depth_mm: float = 510.0
    base_height_mm: float = 8.0

    def __post_init__(self) -> None:
        if any(not math.isfinite(value) or value <= 0 for value in asdict(self).values()):
            raise ValueError("illustrative dimensions must be positive finite millimetres")


def create_illustrative_job(
    destination: str | Path,
    source: SimulationSource,
    segments: tuple[SimulationSegment, ...],
    *,
    dimensions: IllustrativeDimensions = IllustrativeDimensions(),
    workpiece_stl: str | Path | None = None,
    workpiece_source_unit: str = "mm",
    workpiece_offset_mm: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> SimulationJobInput:
    """Save a portable nominal scene; a clear path remains unqualified for a real machine."""

    _validate_motion(segments)
    profile = GENERIC_XYZAC_REFERENCE
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    assets, instances, geometries = _generated_parts(path, dimensions)
    if workpiece_stl is not None:
        _provided_workpiece(assets, instances, geometries, workpiece_stl,
                            workpiece_source_unit, workpiece_offset_mm)
    scene = SimulationScene(
        "illustrative-xyzac-v1", profile.profile_id, tuple(assets), tuple(instances),
        tcp_basis="default_unmeasured", reference_positions={joint.joint_id: 0.0
                                                        for joint in profile.joints},
        T_machine_from_source=RigidTransform(
            RigidTransform.identity("machine").matrix,
            source_frame="assembly_source", target_frame="machine"),
        setup_basis="nominal_unverified",
    )
    job = SimulationJobInput(scene, profile, source, segments, geometries, (), ())
    save_job(path, job)
    _write_manifest(path, source, dimensions, workpiece_stl, workpiece_offset_mm)
    return job


def _validate_motion(segments: tuple[SimulationSegment, ...]) -> None:
    if not segments:
        raise ValueError("illustrative job needs a motion path")
    for segment in segments:
        for positions in (segment.start_positions, segment.end_positions):
            for joint in GENERIC_XYZAC_REFERENCE.joints:
                joint.effective_position(float(positions.get(joint.joint_id, 0.0)))


def _generated_parts(path: Path, dimensions: IllustrativeDimensions
                     ) -> tuple[list[SceneAsset], list[SceneInstance],
                                dict[str, CollisionGeometry]]:
    assets: list[SceneAsset] = []
    instances: list[SceneInstance] = []
    geometries: dict[str, CollisionGeometry] = {}
    shapes = (
        ("nozzle", "tool", "tool", "cylinder",
         (dimensions.nozzle_radius_mm, dimensions.nozzle_height_mm), (0.0, 0.0, 4.0)),
        ("carriage", "tool", "tool", "box",
         (dimensions.carriage_width_mm, dimensions.carriage_depth_mm,
          dimensions.carriage_height_mm), (0.0, 0.0, 14.0)),
        ("table", "workpiece", "c_table", "cylinder",
         (dimensions.table_radius_mm, dimensions.table_height_mm), (0.0, 0.0, -4.0)),
        ("base", "machine", "machine", "box",
         (dimensions.base_width_mm, dimensions.base_depth_mm,
          dimensions.base_height_mm), (250.0, 250.0, -16.0)),
    )
    for name, role, link, kind, size, center in shapes:
        data = _stl_box_or_cylinder(name, kind, size)
        asset_path = path.parent / f"{path.stem}_illustrative_{name}.stl"
        asset_path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        for purpose in ("visual", "collision"):
            assets.append(SceneAsset(f"{name}_{purpose}", str(asset_path.resolve()),
                                     digest, "stl", "mm", purpose))
        instances.append(SceneInstance(
            name, name, role, link, f"{name}_visual", f"{name}_collision",
            f"generated:{name}",
            RigidTransform.from_translation(center, source_frame=name, target_frame=link),
            "bound_nominal",
        ))
        geometries[name] = CollisionGeometry(kind, size)
    return assets, instances, geometries


def _provided_workpiece(assets: list[SceneAsset], instances: list[SceneInstance],
                        geometries: dict[str, CollisionGeometry],
                        workpiece_stl: str | Path, source_unit: str,
                        offset: tuple[float, float, float]) -> None:
    model_path = Path(workpiece_stl).resolve(strict=True)
    digest, _ = inspect_stl(model_path, source_unit=source_unit)
    scale = 1.0 if source_unit == "mm" else 25.4
    if len(offset) != 3 or any(not math.isfinite(v) for v in offset):
        raise ValueError("workpiece offset must be three finite millimetre values")
    geometry = _read_stl_mesh(model_path, scale)
    for purpose in ("visual", "collision"):
        assets.append(SceneAsset(
            f"workpiece_{purpose}", str(model_path), digest, "stl", "mm", purpose,
            source_unit=source_unit, source_scale_to_mm=scale,
        ))
    instances.append(SceneInstance(
        "workpiece_model", "workpiece_model", "workpiece", "c_table",
        "workpiece_visual", "workpiece_collision", "provided:workpiece_stl",
        RigidTransform.from_translation(offset, source_frame="workpiece_model",
                                        target_frame="c_table"),
        "bound_nominal",
    ))
    geometries["workpiece_model"] = geometry


def _write_manifest(path: Path, source: SimulationSource,
                    dimensions: IllustrativeDimensions, workpiece_stl: str | Path | None,
                    workpiece_offset_mm: tuple[float, float, float]) -> None:
    manifest = {
        "schema_version": 1,
        "mode": "illustrative_only",
        "machine_profile_id": GENERIC_XYZAC_REFERENCE.profile_id,
        "tcp_basis": "default_unmeasured",
        "dimensions_mm": asdict(dimensions),
        "job_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "source_sha256": source.source_sha256,
        "workpiece_stl": None if workpiece_stl is None else str(Path(workpiece_stl).resolve()),
        "workpiece_offset_mm": list(workpiece_offset_mm),
    }
    path.with_suffix(".illustrative.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _stl_box_or_cylinder(name: str, kind: str, size: tuple[float, ...]) -> bytes:
    if kind == "cylinder":
        radius, height = size
        vertices = tuple((radius * math.cos(i * math.tau / 24),
                          radius * math.sin(i * math.tau / 24), z)
                         for z in (-height / 2, height / 2) for i in range(24))
        vertices += ((0.0, 0.0, -height / 2), (0.0, 0.0, height / 2))
        faces = tuple(face for i in range(24) for face in (
            (i, (i + 1) % 24, i + 24),
            ((i + 1) % 24, (i + 1) % 24 + 24, i + 24),
            (48, (i + 1) % 24, i),
            (49, i + 24, (i + 1) % 24 + 24),
        ))
    else:
        x, y, z = (value / 2 for value in size)
        vertices = ((-x, -y, -z), (x, -y, -z), (x, y, -z), (-x, y, -z),
                    (-x, -y, z), (x, -y, z), (x, y, z), (-x, y, z))
        faces = ((0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
                 (0, 1, 5), (0, 5, 4), (1, 2, 6), (1, 6, 5),
                 (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7))
    lines = [f"solid {name}"]
    for a, b, c in faces:
        lines.extend(("facet normal 0 0 0", "outer loop",
                      *("vertex " + " ".join(str(v) for v in vertices[index])
                        for index in (a, b, c)), "endloop", "endfacet"))
    lines.append(f"endsolid {name}")
    return ("\n".join(lines) + "\n").encode("ascii")


def _read_stl_mesh(path: Path, scale: float) -> CollisionGeometry:
    data = path.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0] if len(data) >= 84 else 0
    triples: list[tuple[float, float, float]] = []
    if len(data) == 84 + count * 50:
        for index in range(count):
            values = struct.unpack_from("<9f", data, 84 + index * 50 + 12)
            triples.extend((float(values[part]) * scale,
                            float(values[part + 1]) * scale,
                            float(values[part + 2]) * scale)
                           for part in (0, 3, 6))
    else:
        decoded = data.decode("ascii")
        number = r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
        triples = [(float(match[0]) * scale,
                    float(match[1]) * scale,
                    float(match[2]) * scale)
                   for match in re.findall(
                       r"\bvertex\s+" + number + r"\s+" + number + r"\s+" + number,
                       decoded,
                   )]
    if not triples or len(triples) % 3 or any(not math.isfinite(v)
                                               for point in triples for v in point):
        raise ValueError("STL has invalid or nonfinite triangles")
    vertices: list[tuple[float, float, float]] = []
    indexes: dict[tuple[float, float, float], int] = {}
    triangles: list[tuple[int, int, int]] = []
    for offset in range(0, len(triples), 3):
        face: list[int] = []
        for point in triples[offset:offset + 3]:
            if point not in indexes:
                indexes[point] = len(vertices)
                vertices.append(point)
            face.append(indexes[point])
        triangles.append((face[0], face[1], face[2]))
    points = tuple(vertices)
    faces = tuple(triangles)
    return CollisionGeometry("mesh", vertices_mm=points, triangles=faces,
                             watertight=mesh_is_watertight(points, faces))
