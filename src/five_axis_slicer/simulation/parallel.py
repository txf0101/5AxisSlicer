"""Shared serial/spawn execution; a chunk never truncates material history."""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
import multiprocessing as mp
from pathlib import Path
import pickle
from queue import Empty
from tempfile import TemporaryDirectory
from typing import Any, Callable

from .job_io import SimulationJobInput
from .parallel_worker import ChunkResult, check_chunk, initialize
from .service import SimulationResult, SimulationService
from .checkpoints import ChunkStore
from .assets import verify_scene_assets
from .cpu_scheduler import resolve_execution_plan


def run_job(job: SimulationJobInput, *, service: SimulationService | None = None,
            workers: int | None = None, chunks: int | None = None, clearance_mm: float = 0,
            cancel: Callable[[], bool] | None = None,
            progress: Callable[[int, int], None] | None = None,
            working_directory: str | Path | None = None,
            checkpoint_directory: str | Path | None = None,
            reserve_ui_core: bool = False) -> SimulationResult:
    service = service or SimulationService()
    if not job.segments or (job.deposit_steps and len(job.deposit_steps) != len(job.segments)):
        raise ValueError("nonempty aligned simulation input required")
    plan = resolve_execution_plan(
        job, workers=workers, chunks=chunks, reserve_ui_core=reserve_ui_core
    )
    actual_workers = plan.workers
    # Native CAD handles cannot be frozen in the portable JSON contract. Keep
    # their complete serial check rather than silently discard the CAD classifier.
    if actual_workers == 1 or any(g.cad_solid is not None for g in job.geometries.values()):
        return service.run(job.scene, job.profile, job.geometries, job.source, job.segments,
            deposit_steps=job.deposit_steps, input_issues=job.asset_issues,
            clearance_mm=clearance_mm, cancel=cancel, progress=progress)
    boundaries = plan.boundaries
    store = (None if checkpoint_directory is None else
             ChunkStore(checkpoint_directory, job, service, boundaries, clearance_mm))
    with TemporaryDirectory(prefix=".simulation_check_", dir=working_directory) as directory:
        frozen = Path(directory) / "input.pkl"
        with frozen.open("wb") as fh:
            pickle.dump(job, fh, protocol=pickle.HIGHEST_PROTOCOL)
        results, cancelled = _execute(frozen, service, boundaries, actual_workers,
                                      clearance_mm, cancel, progress, store)
    return _assemble(job, service, boundaries, results, clearance_mm, cancelled)


def _execute(path: Path, service: SimulationService, boundaries: list[int], workers: int,
             clearance: float, cancel: Callable[[], bool] | None,
             progress: Callable[[int, int], None] | None,
             store: ChunkStore | None) -> tuple[list[ChunkResult], bool]:
    context = mp.get_context("spawn")
    signal, updates = context.Event(), context.Queue(maxsize=256)
    results: list[ChunkResult] = []
    done = [0] * (len(boundaries)-1)
    if store is not None:
        results = [chunk for i in range(len(done)) if (chunk := store.load(i)) is not None]
        for chunk in results:
            done[chunk.number] = chunk.completed
    if progress is not None:
        progress(sum(done), boundaries[-1])
    if cancel is not None and cancel():
        signal.set()
    try:
        with ProcessPoolExecutor(max_workers=workers, mp_context=context,
                initializer=initialize, initargs=(str(path), service.max_queries_per_pair,
                    service.minimum_u_span, signal, updates, service.fast_fcl,
                    service.screening)) as pool:
            pending = {
                pool.submit(check_chunk, i, boundaries[i], boundaries[i + 1], clearance)
                for i in range(len(done))
                if done[i] == 0
            }
            _collect(pending, signal, updates, done, results, boundaries[-1], cancel, progress, store)
    finally:
        updates.close()
        updates.join_thread()
    return results, signal.is_set()


def _collect(pending: set[Future[ChunkResult]], signal: Any, updates: Any,
             done: list[int], results: list[ChunkResult], total: int,
             cancel: Callable[[], bool] | None,
             progress: Callable[[int, int], None] | None, store: ChunkStore | None) -> None:
    previous = -1
    try:
        while pending:
            if cancel is not None and cancel():
                signal.set()
            finished, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
            _drain_progress(updates, done)
            for future in finished:
                result = future.result()
                results.append(result)
                if store is not None:
                    store.save(result)
                done[result.number] = max(done[result.number], result.completed)
            current = sum(done)
            if progress is not None and current != previous:
                progress(current, total)
                previous = current
    except BaseException:
        signal.set()
        raise


def _drain_progress(updates: Any, done: list[int]) -> None:
    while True:
        try:
            number, completed = updates.get_nowait()
        except Empty:
            return
        done[number] = max(done[number], completed)


def _assemble(job: SimulationJobInput, service: SimulationService, boundaries: list[int],
              results: list[ChunkResult], clearance: float, cancelled: bool) -> SimulationResult:
    state = service._prepare(job.scene, job.profile, job.geometries, job.source, job.asset_issues)
    state.unknown.extend(verify_scene_assets(job.scene))
    ordered = sorted(results, key=lambda chunk: chunk.number)
    if len(ordered) != len(boundaries)-1:
        raise RuntimeError("parallel result has missing intervals")
    for number, chunk in enumerate(ordered):
        if (chunk.number, chunk.start, chunk.stop) != (number, boundaries[number], boundaries[number+1]):
            raise RuntimeError("parallel intervals overlap or differ from the frozen partition")
        if chunk.completed != chunk.stop-chunk.start and not chunk.cancelled:
            raise RuntimeError("unfinished chunk cannot certify coverage")
        state.checked += chunk.checked
        state.unresolved += chunk.unresolved
        state.cancelled |= chunk.cancelled
        state.raw.extend(chunk.raw)
        state.unknown.extend(chunk.unknown)
        state.event_boundaries.update(chunk.event_boundaries)
        for i, value in enumerate(chunk.material_stats):
            state.material_stats[i] += value
    state.cancelled |= cancelled
    report = service._report(state, job.scene, job.source, job.segments, clearance)
    return SimulationResult(report, ordered[-1].material_count, job.source, job.scene,
                            job.segments, job.deposit_steps)
