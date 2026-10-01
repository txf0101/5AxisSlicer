"""Versioned simulation bundle with atomic current-pointer publication."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path
from typing import Any, Mapping

from ..manufacturing.machine import MachineProfile
from .contracts import SimulationReport, SimulationScene, SimulationSource
from .geometry import CollisionGeometry
from .material import DepositStep
from .bead_geometry import BeadSweep
from .curved_deposit import CurvedDepositCell
from .curved_command import CurvedCommand
from .bundle_publication import rename_bundle
from .service import SimulationResult, SimulationSegment, input_key


def save_result(
    directory: str | Path,
    result: SimulationResult,
    profile: MachineProfile,
    geometries: Mapping[str, CollisionGeometry],
) -> Path:
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    bundle = _bundle_payloads(result, profile, geometries)
    temporary = Path(tempfile.mkdtemp(prefix=".simulation_", dir=root))
    try:
        hashes = _write_bundle(temporary, bundle, result)
        manifest = {
            "schema_version": 1,
            "input_key": input_key(
                result.scene, profile, result.source, result.segments,
                geometries=geometries, deposit_steps=result.deposit_steps,
                clearance_mm=result.report.tolerance_mm or 0.0,
            ),
            "scene_sha256": result.scene.fingerprint,
            "source_sha256": result.source.source_sha256,
            "backend_id": result.report.backend_id,
            "tolerance_mm": result.report.tolerance_mm,
            "time_grade": result.source.time_grade,
            "setup_basis": result.scene.setup_basis,
            "tcp_basis": result.scene.tcp_basis,
            "files": hashes,
        }
        (temporary / "simulation_manifest.json").write_bytes(_canonical(manifest))
        destination = _publish_bundle(root, temporary, manifest)
        return destination
    except Exception:
        _remove_temporary(temporary)
        raise


def _bundle_payloads(result: SimulationResult, profile: MachineProfile,
                     geometries: Mapping[str, CollisionGeometry]
                     ) -> dict[str, Any]:
    return {
        "simulation_scene.json": result.scene.to_json(),
        "simulation_source.json": result.source.to_json(),
        "machine_profile.json": profile.to_json(),
        "simulation_report.json": result.report.to_json(),
        "simulation_path.json": {
            "schema_version": 1,
            "material_count": result.material_count,
            "segments": [_segment_json(item) for item in result.segments],
            "deposit_steps": [_deposit_json(item) for item in result.deposit_steps],
        },
        "collision_geometries.json": {
            key: _geometry_json(value) for key, value in geometries.items()
        },
    }


def _write_bundle(temporary: Path, bundle: Mapping[str, Any],
                  result: SimulationResult) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for name, payload in bundle.items():
        encoded = _canonical(payload)
        (temporary / name).write_bytes(encoded)
        hashes[name] = hashlib.sha256(encoded).hexdigest()
    csv_path = temporary / "collision_events.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("event_id", "kind", "first_instance_id", "second_instance_id",
                         "segment_index", "u_start", "end_segment_index", "u_end",
                         "nc_line", "minimum_clearance_mm"))
        for event in result.report.events:
            writer.writerow((event.event_id, event.kind, event.first_instance_id,
                             event.second_instance_id, event.segment_index, event.u_start,
                             event.end_segment_index, event.u_end, event.nc_line,
                             event.minimum_clearance_mm))
    hashes[csv_path.name] = _file_hash(csv_path)
    return hashes


def _publish_bundle(root: Path, temporary: Path, manifest: Mapping[str, Any]) -> Path:
    bundle_id = hashlib.sha256(_canonical(manifest)).hexdigest()[:20]
    destination = root / f"bundle_{bundle_id}"
    if destination.exists():
        _check_bundle(destination)
        _remove_temporary(temporary)
    else:
        rename_bundle(temporary, destination)
    pointer_temp = root / f".current_{os.getpid()}.json"
    pointer_temp.write_bytes(_canonical({"bundle": destination.name}))
    os.replace(pointer_temp, root / "current.json")
    return destination


def load_result(directory: str | Path) -> tuple[SimulationResult, MachineProfile,
                                               dict[str, CollisionGeometry]]:
    root = Path(directory)
    pointer = json.loads((root / "current.json").read_text(encoding="utf-8"))
    name = pointer["bundle"]
    if not isinstance(name, str) or not name.startswith("bundle_") or "/" in name or "\\" in name:
        raise ValueError("invalid simulation bundle pointer")
    bundle = root / name
    manifest = _check_bundle(bundle)
    def read(filename: str) -> Any:
        return json.loads((bundle / filename).read_text(encoding="utf-8"))
    scene = SimulationScene.from_json(read("simulation_scene.json"))
    source = SimulationSource.from_json(read("simulation_source.json"))
    profile = MachineProfile.from_json(read("machine_profile.json"))
    report = SimulationReport.from_json(read("simulation_report.json"))
    path = read("simulation_path.json")
    segments = tuple(_segment_from_json(item) for item in path["segments"])
    deposits = tuple(_deposit_from_json(item) for item in path["deposit_steps"])
    geometries = {key: _geometry_from_json(value)
                  for key, value in read("collision_geometries.json").items()}
    if (report.scene_sha256 != scene.fingerprint or report.source_sha256 != source.source_sha256
            or manifest["input_key"] != input_key(
                scene, profile, source, segments, geometries=geometries,
                deposit_steps=deposits, clearance_mm=report.tolerance_mm or 0.0,
            )):
        raise ValueError("simulation bundle input fingerprint changed")
    result = SimulationResult(report, int(path["material_count"]),
                              source, scene, segments, deposits)
    return result, profile, geometries


def _check_bundle(bundle: Path) -> dict[str, Any]:
    manifest = json.loads((bundle / "simulation_manifest.json").read_text(encoding="utf-8"))
    for filename, expected in manifest["files"].items():
        if Path(filename).name != filename or _file_hash(bundle / filename) != expected:
            raise ValueError(f"simulation bundle file changed: {filename}")
    return manifest


def _remove_temporary(path: Path) -> None:
    if path.exists():
        for file in path.iterdir():
            if file.is_file():
                file.unlink()
        path.rmdir()


def _canonical(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode("utf-8")


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _segment_json(item: SimulationSegment) -> dict[str, Any]:
    return {"start_positions": dict(item.start_positions), "end_positions": dict(item.end_positions),
            "event_type": item.event_type, "nc_line": item.nc_line,
            "time_start_s": item.time_start_s, "time_end_s": item.time_end_s}


def _segment_from_json(item: Mapping[str, Any]) -> SimulationSegment:
    return SimulationSegment(**item)


def _deposit_json(item: DepositStep | None) -> dict[str, Any] | None:
    if item is None:
        return None
    payload = asdict(item)
    if not item.curve_cells:
        payload.pop("curve_cells")
    if item.curve_command is None:
        payload.pop("curve_command")
    return payload


def _deposit_from_json(item: Mapping[str, Any] | None) -> DepositStep | None:
    if item is None:
        return None
    payload = dict(item)
    if payload.get("curve_command") is not None:
        payload["curve_command"] = CurvedCommand(**payload["curve_command"])
    payload["curve_cells"] = tuple(CurvedDepositCell(row["lo"], row["hi"],
        BeadSweep(**row["sweep"]), row["geometry_error_mm"]) for row in payload.get("curve_cells", ()))
    return DepositStep(**payload)


def _geometry_json(item: CollisionGeometry) -> dict[str, Any]:
    result = {"kind": item.kind, "dimensions_mm": item.dimensions_mm,
            "vertices_mm": item.vertices_mm, "triangles": item.triangles,
            "approximation_mm": item.approximation_mm, "watertight": item.watertight}
    if item.nozzle_profile is not None:
        result["nozzle_profile"] = item.nozzle_profile.to_json()
    return result


def _geometry_from_json(item: Mapping[str, Any]) -> CollisionGeometry:
    from ..manufacturing.resources import NozzleProfile
    return CollisionGeometry(
        kind=str(item["kind"]), dimensions_mm=tuple(item["dimensions_mm"]),
        vertices_mm=tuple(tuple(v) for v in item["vertices_mm"]),
        triangles=tuple(tuple(v) for v in item["triangles"]),
        approximation_mm=float(item["approximation_mm"]),
        watertight=bool(item["watertight"]),
        nozzle_profile=(None if item.get("nozzle_profile") is None else
                        NozzleProfile.from_json(item["nozzle_profile"])),
    )
