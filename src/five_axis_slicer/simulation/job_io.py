"""Portable simulation job input shared by desktop, CLI and HTTP adapters."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

from ..manufacturing.machine import MachineProfile
from .assets import verify_scene_assets
from .contracts import SimulationScene, SimulationSource, SourceLocation
from .json_stream import JsonStream
from .geometry import CollisionGeometry
from .material import DepositStep
from .persistence import (
    _deposit_from_json, _deposit_json, _geometry_from_json, _geometry_json,
    _segment_from_json, _segment_json,
)
from .service import SimulationSegment


@dataclass(frozen=True, slots=True)
class SimulationJobInput:
    scene: SimulationScene
    profile: MachineProfile
    source: SimulationSource
    segments: tuple[SimulationSegment, ...]
    geometries: dict[str, CollisionGeometry]
    deposit_steps: tuple[DepositStep | None, ...]
    asset_issues: tuple[str, ...]


def load_job(path: str | Path) -> SimulationJobInput:
    with Path(path).open(encoding="utf-8") as stream:
        reader = JsonStream(stream)
        payload = reader.object({
            "source": lambda: _read_source(reader),
            "segments": lambda: reader.array(_segment_from_json),
            "deposit_steps": lambda: reader.array(_deposit_from_json),
        })
        reader.finish()
    if payload.get("schema_version") != 1:
        raise ValueError("unsupported simulation job schema")
    scene = SimulationScene.from_json(payload["scene"])
    profile = MachineProfile.from_json(payload["machine_profile"])
    source = payload["source"]
    segments = payload["segments"]
    geometries = {key: _geometry_from_json(item)
                  for key, item in payload["collision_geometries"].items()}
    deposits = payload.get("deposit_steps", ())
    if deposits and len(deposits) != len(segments):
        raise ValueError("deposit steps differ from motion segments")
    if scene.machine_profile_id != profile.profile_id:
        raise ValueError("scene and machine profile differ")
    return SimulationJobInput(scene, profile, source, segments, geometries,
                              deposits, verify_scene_assets(scene))


def _read_source(reader: JsonStream) -> SimulationSource:
    payload = reader.object({"locations": lambda: reader.array(SourceLocation.from_json)})
    locations = payload.pop("locations", ())
    return replace(SimulationSource.from_json(payload), locations=locations)


def save_job(path: str | Path, job: SimulationJobInput) -> None:
    payload = {
        "schema_version": 1,
        "scene": job.scene.to_json(),
        "machine_profile": job.profile.to_json(),
        "source": job.source.to_json(),
        "segments": [_segment_json(item) for item in job.segments],
        "collision_geometries": {
            key: _geometry_json(value) for key, value in job.geometries.items()
        },
        "deposit_steps": [_deposit_json(item) for item in job.deposit_steps],
    }
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
