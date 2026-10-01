"""Atomic portable-job output without copies of all command dictionaries."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, IO, TYPE_CHECKING

from .contracts import SimulationSource
from .persistence import _deposit_json, _geometry_json, _segment_json

if TYPE_CHECKING:
    from .job_io import SimulationJobInput


@dataclass(frozen=True, slots=True)
class _Array:
    items: Iterable[Any]


def write_job(path: str | Path, job: SimulationJobInput) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf8", newline="\n",
                dir=destination.parent, prefix=f".{destination.name}.", suffix=".tmp",
                delete=False) as stream:
            temporary = Path(stream.name)
            _members(stream.file, {
                "schema_version": 1, "scene": job.scene.to_json(),
                "machine_profile": job.profile.to_json(), "source": job.source,
                "segments": _Array(_segment_json(item) for item in job.segments),
                "collision_geometries": {key: _geometry_json(value)
                                          for key, value in job.geometries.items()},
                "deposit_steps": _Array(_deposit_json(item) for item in job.deposit_steps),
            })
            stream.write("\n")
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _members(stream: IO[str], fields: dict[str, Any]) -> None:
    stream.write("{")
    for index, (key, value) in enumerate(fields.items()):
        stream.write((",\n" if index else "\n") + json.dumps(key) + ": ")
        if isinstance(value, _Array):
            _array(stream, value.items)
        elif isinstance(value, SimulationSource):
            metadata = replace(value, locations=()).to_json()
            metadata["locations"] = _Array(item.to_json() for item in value.locations)
            _members(stream, metadata)
        else:
            json.dump(value, stream, ensure_ascii=False, indent=2)
    stream.write("\n}")


def _array(stream: IO[str], items: Iterable[Any]) -> None:
    stream.write("[")
    for index, item in enumerate(items):
        stream.write((",\n" if index else "\n") + json.dumps(item, ensure_ascii=False, indent=2))
    stream.write("\n]")
