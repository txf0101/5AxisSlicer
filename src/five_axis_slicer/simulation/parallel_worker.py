"""Spawn-worker interval checks with the complete preceding deposition history."""
from __future__ import annotations

from dataclasses import dataclass
from queue import Full
from typing import Any

from .contracts import SimulationEvent
from .job_io import SimulationJobInput, load_job
from .service import SimulationService


@dataclass(frozen=True, slots=True)
class ChunkResult:
    number: int
    start: int
    stop: int
    completed: int
    checked: int
    unresolved: int
    cancelled: bool
    raw: tuple[SimulationEvent, ...]
    unknown: tuple[str, ...]
    material_stats: tuple[int, ...]
    material_count: int
    event_boundaries: tuple[int, ...]


_job: SimulationJobInput | None = None
_service: SimulationService | None = None
_cancel: Any = None
_progress: Any = None


def initialize(job_path: str, budget: int, minimum_span: float,
               cancel: Any, progress: Any) -> None:
    global _job, _service, _cancel, _progress
    _job = load_job(job_path)
    _service = SimulationService(max_queries_per_pair=budget, minimum_u_span=minimum_span)
    _cancel, _progress = cancel, progress
    _progress.cancel_join_thread()


def check_chunk(number: int, start: int, stop: int, clearance: float) -> ChunkResult:
    assert _job is not None and _service is not None
    job, service = _job, _service
    state = service._prepare(job.scene, job.profile, job.geometries, job.source, job.asset_issues)
    for step in job.deposit_steps[:start]:
        if _cancel.is_set():
            state.cancelled = True
            break
        if step is not None:
            if step.curve_command is not None:
                if job.scene.T_tool_from_tcp is None:
                    raise ValueError("curved command requires a saved TCP offset")
                segment = job.segments[step.segment_index]
                step.curve_command.validate_motion(segment.start_positions, segment.end_positions,
                                                    job.scene.T_tool_from_tcp.translation)
            state.material.apply(step)
    if start:
        state.previous_event_type = job.segments[start-1].event_type
    completed = 0
    for index in range(start, stop):
        if _cancel.is_set():
            state.cancelled = True
            break
        service._check_segment(state, job.scene, job.profile, job.geometries,
            job.segments[index], index, job.deposit_steps, clearance, _cancel.is_set)
        if state.cancelled:
            break
        completed += 1
        if completed % 32 == 0:
            _notify(number, completed)
    _notify(number, completed)
    return ChunkResult(number, start, stop, completed, state.checked, state.unresolved,
        state.cancelled, tuple(state.raw), tuple(state.unknown), tuple(state.material_stats),
        len(state.material.beads), tuple(sorted(state.event_boundaries)))


def _notify(number: int, completed: int) -> None:
    try:
        _progress.put_nowait((number, completed))
    except Full:
        # Completion results contain authoritative counters if progress is coalesced.
        pass
