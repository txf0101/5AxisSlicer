"""Verified completed chunks; JSON data cannot execute code during resume."""
from __future__ import annotations

from dataclasses import asdict
import gzip
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import sys
from typing import Any

from .contracts import SimulationEvent
from .assets import verify_scene_assets
from .job_io import SimulationJobInput
from .parallel_worker import ChunkResult
from .service import SimulationService, input_key


def _encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


class ChunkStore:
    def __init__(self, directory: str | Path, job: SimulationJobInput,
                 service: SimulationService, boundaries: list[int], clearance: float) -> None:
        package = Path(__file__).parents[1]
        manifest = dict(input=input_key(job.scene, job.profile, job.source, job.segments,
            geometries=job.geometries, deposit_steps=job.deposit_steps, clearance_mm=clearance),
            issues=tuple(dict.fromkeys((*job.asset_issues, *verify_scene_assets(job.scene)))),
            boundaries=boundaries, budget=service.max_queries_per_pair,
            minimum_span=service.minimum_u_span, python=sys.version,
            versions={name:version(name) for name in ('python-fcl','numpy','cadquery','cadquery-ocp')},
            code={str(p.relative_to(package)):hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in sorted(package.rglob('*.py'))})
        self.fingerprint = hashlib.sha256(_encoded(manifest)).hexdigest()
        self.root = Path(directory) / self.fingerprint
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / 'manifest.json'
        if path.exists() and json.loads(path.read_text(encoding='utf8')) != json.loads(_encoded(manifest)):
            raise ValueError('checkpoint manifest differs from current input')
        path.write_bytes(_encoded(manifest))

    def save(self, chunk: ChunkResult) -> None:
        if chunk.cancelled or chunk.completed != chunk.stop-chunk.start:
            return
        payload = asdict(chunk)
        payload['raw'] = [event.to_json() for event in chunk.raw]
        wrapper = dict(fingerprint=self.fingerprint, payload=payload,
                       sha256=hashlib.sha256(_encoded(payload)).hexdigest())
        target = self.root / f'chunk_{chunk.number:04d}.json.gz'
        temporary = target.with_suffix('.tmp')
        temporary.write_bytes(gzip.compress(_encoded(wrapper)))
        temporary.replace(target)

    def load(self, number: int) -> ChunkResult | None:
        path = self.root / f'chunk_{number:04d}.json.gz'
        if not path.exists():
            return None
        wrapper = json.loads(gzip.decompress(path.read_bytes()))
        payload = wrapper['payload']
        if (wrapper['fingerprint'] != self.fingerprint
                or wrapper['sha256'] != hashlib.sha256(_encoded(payload)).hexdigest()):
            raise ValueError('checkpoint content fingerprint changed')
        payload['raw'] = tuple(SimulationEvent.from_json(event) for event in payload['raw'])
        for name in ('unknown','material_stats','event_boundaries'):
            payload[name] = tuple(payload[name])
        chunk = ChunkResult(**payload)
        if chunk.number != number or chunk.cancelled or chunk.completed != chunk.stop-chunk.start:
            raise ValueError('checkpoint is not a completed matching interval')
        return chunk
