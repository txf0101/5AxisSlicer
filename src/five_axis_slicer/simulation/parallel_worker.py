"""Spawn-worker interval checks with the complete preceding deposition history."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import pickle
from queue import Full
from typing import Any

from .contracts import SimulationEvent
from .job_io import SimulationJobInput, load_job
from .service import SimulationService
from .worker_history import WorkerHistory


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
_history: WorkerHistory | None = None


def initialize(job_path: str, budget: int, minimum_span: float,
               cancel: Any, progress: Any,
               fast_fcl: bool = False, screening: bool = True) -> None:
    global _job, _service, _cancel, _progress, _history
    for env_key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[env_key] = "1"
    if str(job_path).endswith(".pkl"):
        with Path(job_path).open("rb") as fh:
            _job = pickle.load(fh)  # noqa: S301
    else:
        _job = load_job(job_path)
    _service = SimulationService(max_queries_per_pair=budget, minimum_u_span=minimum_span,
                                 fast_fcl=fast_fcl, screening=screening)
    _cancel, _progress = cancel, progress
    _history = None
    _progress.cancel_join_thread()


def check_chunk(number: int, start: int, stop: int, clearance: float) -> ChunkResult:
    global _history
    assert _job is not None and _service is not None
    job, service = _job, _service
    state = service._prepare(job.scene, job.profile, job.geometries, job.source, job.asset_issues)
    history = _history or WorkerHistory(state.material)
    state.material = history.ledger
    try:
        result = _check_chunk(number, start, stop, clearance, state, history)
    except BaseException:
        _history = None
        raise
    _history = None if state.cancelled else history
    return result


def _check_chunk(number: int, start: int, stop: int, clearance: float,
                 state: Any, history: WorkerHistory) -> ChunkResult:
    assert _job is not None and _service is not None
    job, service = _job, _service
    state.cancelled = not history.prepare(job, start, _cancel.is_set)
    if start:
        state.previous_event_type = job.segments[start-1].event_type
    completed = 0
    for index in range(start, stop):
        if state.cancelled or _cancel.is_set():
            state.cancelled = True
            break
        service._check_segment(state, job.scene, job.profile, job.geometries,
            job.segments[index], index, job.deposit_steps, clearance, _cancel.is_set)
        if state.cancelled:
            break
        history.commit(index)
        completed += 1
        if completed % 32 == 0:
            _notify(number, completed)
    _notify(number, completed)
    return ChunkResult(number, start, stop, completed, state.checked, state.unresolved,
        state.cancelled, tuple(state.raw), tuple(state.unknown), tuple(state.material_stats),
        state.material.checkpoint(), tuple(sorted(state.event_boundaries)))


def _notify(number: int, completed: int) -> None:
    try:
        _progress.put_nowait((number, completed))
    except Full:
        # Completion results contain authoritative counters if progress is coalesced.
        pass
