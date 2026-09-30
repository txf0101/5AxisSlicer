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
from ..manufacturing.machine import GENERIC_XYZAC_REFERENCE, MachineProfile
from ..manufacturing.resources import NozzleProfile
from .assets import inspect_stl
from .contracts import ContactRule, SceneAsset, SceneInstance, SimulationScene, SimulationSource
from .geometry import CollisionGeometry, mesh_is_watertight
from .job_io import SimulationJobInput, save_job
from .material import DepositStep
from .nozzle_geometry import nozzle_collision_geometry, nozzle_stl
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
    profile: MachineProfile = GENERIC_XYZAC_REFERENCE,
    deposit_steps: tuple[DepositStep | None, ...] = (),
    tool_length_mm: float = 0.0,
    nozzle_profile: NozzleProfile | None = None,
) -> SimulationJobInput:
    """Save a portable nominal scene; a clear path remains unqualified for a real machine."""

    path = Path(destination)
    job = build_illustrative_job(
        path, source, segments, dimensions=dimensions, workpiece_stl=workpiece_stl,
        workpiece_source_unit=workpiece_source_unit,
        workpiece_offset_mm=workpiece_offset_mm, profile=profile,
        deposit_steps=deposit_steps, tool_length_mm=tool_length_mm,
        nozzle_profile=nozzle_profile,
    )
    save_job(path, job)
    _write_manifest(path, source, dimensions, workpiece_stl, workpiece_offset_mm,
                    profile, nozzle_profile)
    return job


def build_illustrative_job(
    destination: str | Path,
    source: SimulationSource,
    segments: tuple[SimulationSegment, ...],
    *,
    dimensions: IllustrativeDimensions = IllustrativeDimensions(),
    workpiece_stl: str | Path | None = None,
    workpiece_source_unit: str = "mm",
    workpiece_offset_mm: tuple[float, float, float] = (0.0, 0.0, 0.0),
    profile: MachineProfile = GENERIC_XYZAC_REFERENCE,
    deposit_steps: tuple[DepositStep | None, ...] = (),
    tool_length_mm: float = 0.0,
    nozzle_profile: NozzleProfile | None = None,
) -> SimulationJobInput:
    """Prepare nominal machine geometry without serializing a large path."""
    _validate_motion(segments, profile)
    if deposit_steps and len(deposit_steps) != len(segments):
        raise ValueError("deposit step count differs from motion path")
    if not math.isfinite(tool_length_mm) or tool_length_mm < 0:
        raise ValueError("illustrative tool length must be finite and non-negative")
    if profile.tool_link_id is None or profile.workpiece_link_id is None:
        raise ValueError("illustrative scene requires tool and workpiece links")
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    assets, instances, geometries = _generated_parts(
        path, dimensions, profile, tool_length_mm, nozzle_profile
    )
    if workpiece_stl is not None:
        _provided_workpiece(assets, instances, geometries, workpiece_stl,
                            workpiece_source_unit, workpiece_offset_mm,
                            profile.workpiece_link_id)
    scene = SimulationScene(
        "illustrative-xyzac-v1", profile.profile_id, tuple(assets), tuple(instances),
        contact_rules=(ContactRule(
            "nozzle", "deposited_material", 0, True,
            "Nominal extrusion tangency at TCP-aligned nozzle bottom; penetration excluded",
            "extrude", "nozzle:bottom_face",
        ), ContactRule(
            "nozzle", "deposited_material", 0, True,
            "Bottom-face endpoint tangency during a proven separating approach or departure",
            "travel", "nozzle:bottom_face",
        )),
        tcp_basis="default_unmeasured", reference_positions={
            joint.joint_id: float(source.initial_positions.get(joint.joint_id, 0.0))
            for joint in profile.joints
        },
        T_machine_from_source=RigidTransform(
            RigidTransform.identity("machine").matrix,
            source_frame="assembly_source", target_frame="machine"),
        T_tool_from_tcp=RigidTransform.from_translation(
            (0.0, 0.0, -tool_length_mm), source_frame="tcp",
            target_frame=profile.tool_link_id,
        ),
        setup_basis="nominal_unverified",
    )
    return SimulationJobInput(scene, profile, source, segments, geometries, deposit_steps, ())


def _validate_motion(segments: tuple[SimulationSegment, ...],
                     profile: MachineProfile) -> None:
    if not segments:
        raise ValueError("illustrative job needs a motion path")
    for segment in segments:
        for positions in (segment.start_positions, segment.end_positions):
            for joint in profile.joints:
                joint.effective_position(float(positions.get(joint.joint_id, 0.0)))


def _generated_parts(path: Path, dimensions: IllustrativeDimensions,
                     profile: MachineProfile, tool_length_mm: float,
                     nozzle_profile: NozzleProfile | None = None,
                     ) -> tuple[list[SceneAsset], list[SceneInstance],
                                dict[str, CollisionGeometry]]:
    assert profile.tool_link_id is not None and profile.workpiece_link_id is not None
    assets: list[SceneAsset] = []
    instances: list[SceneInstance] = []
    geometries: dict[str, CollisionGeometry] = {}
    shapes = (
        ("nozzle", "tool", profile.tool_link_id, "cylinder",
         (dimensions.nozzle_radius_mm, dimensions.nozzle_height_mm),
         (0.0, 0.0, -tool_length_mm + dimensions.nozzle_height_mm / 2)),
        ("carriage", "tool", profile.tool_link_id, "box",
         (dimensions.carriage_width_mm, dimensions.carriage_depth_mm,
          dimensions.carriage_height_mm), (0.0, 0.0, 14.0)),
        ("table", "workpiece", profile.workpiece_link_id, "cylinder",
         (dimensions.table_radius_mm, dimensions.table_height_mm), (0.0, 0.0, -4.0)),
        ("base", "machine", profile.root_link_id, "box",
         (dimensions.base_width_mm, dimensions.base_depth_mm,
          dimensions.base_height_mm),
         (0.0, 0.0, -(dimensions.table_radius_mm + dimensions.table_height_mm
                      + dimensions.base_height_mm + 8.0))),
    )
    for name, role, link, kind, size, center in shapes:
        selected = name == "nozzle" and nozzle_profile is not None and bool(
            nozzle_profile.outer_profile_rz_mm)
        geometry = None
        if selected:
            assert nozzle_profile is not None
            geometry = nozzle_collision_geometry(nozzle_profile)
        data = nozzle_stl(geometry) if geometry is not None else _stl_box_or_cylinder(
            name, kind, size)
        asset_path = path.parent / f"{path.stem}_illustrative_{name}.stl"
        asset_path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        for purpose in ("visual", "collision"):
            assets.append(SceneAsset(f"{name}_{purpose}", str(asset_path.resolve()),
                                     digest, "stl", "mm", purpose,
                                     approximation_mm=(geometry.approximation_mm
                                                       if geometry is not None else None)))
        source_selector = f"generated:{name}"
        if geometry is not None and nozzle_profile is not None:
            identity = json.dumps(nozzle_profile.to_json(), sort_keys=True,
                                  ensure_ascii=False, separators=(",", ":"))
            source_selector = "selected_nozzle:" + hashlib.sha256(
                identity.encode("utf-8")).hexdigest()
            center = (0.0, 0.0, -tool_length_mm)
        instances.append(SceneInstance(
            name, name, role, link, f"{name}_visual", f"{name}_collision",
            source_selector,
            RigidTransform.from_translation(center, source_frame=name, target_frame=link),
            "bound_nominal",
        ))
        geometries[name] = geometry if geometry is not None else CollisionGeometry(kind, size)
    return assets, instances, geometries


def _provided_workpiece(assets: list[SceneAsset], instances: list[SceneInstance],
                        geometries: dict[str, CollisionGeometry],
                        workpiece_stl: str | Path, source_unit: str,
                        offset: tuple[float, float, float], link_id: str) -> None:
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
        "workpiece_model", "workpiece_model", "workpiece", link_id,
        "workpiece_visual", "workpiece_collision", "provided:workpiece_stl",
        RigidTransform.from_translation(offset, source_frame="workpiece_model",
                                        target_frame=link_id),
        "bound_nominal",
    ))
    geometries["workpiece_model"] = geometry


def _write_manifest(path: Path, source: SimulationSource,
                    dimensions: IllustrativeDimensions, workpiece_stl: str | Path | None,
                    workpiece_offset_mm: tuple[float, float, float],
                    profile: MachineProfile,
                    nozzle_profile: NozzleProfile | None = None) -> None:
    manifest = {
        "schema_version": 1,
        "mode": "illustrative_only",
        "machine_profile_id": profile.profile_id,
        "tcp_basis": "default_unmeasured",
        "dimensions_mm": asdict(dimensions),
        "job_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "source_sha256": source.source_sha256,
        "nozzle_profile": None if nozzle_profile is None else nozzle_profile.to_json(),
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
