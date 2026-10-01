"""Prepare fractional commands without exposing unfinished material in the scene."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import time
from typing import Any

from ..manufacturing.machine import MachineProfile
from .geometry import CollisionGeometry
from .material import DepositStep, DepositedBead, MaterialLedger

Prepared = tuple[tuple[DepositedBead, CollisionGeometry], ...]
Actor = tuple[Any, Any, str]


def _prepare(profile: MachineProfile, step: DepositStep, fraction: float) -> Prepared:
    ledger = MaterialLedger(machine=profile)
    return tuple((bead, bead.collision_geometry()) for bead in ledger.apply(step, up_to_u=fraction))


def _actor(bead: DepositedBead, geometry: CollisionGeometry, assembly: Any) -> Actor:
    from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper
    from .replay_render import _vtk_geometry, _vtk_matrix

    shape = _vtk_geometry(geometry)
    mapper = vtkPolyDataMapper()
    if hasattr(shape, "GetOutputPort"):
        mapper.SetInputConnection(shape.GetOutputPort())
    else:
        mapper.SetInputData(shape)
    actor = vtkActor()
    actor.SetMapper(mapper)
    actor.SetUserMatrix(_vtk_matrix(bead.T_link_from_bead()))
    actor.GetProperty().SetColor(0.95, 0.82, 0.22)
    return assembly, actor, bead.bead_id


class ReplayPartialPreparation:
    def __init__(self, profile: MachineProfile, assemblies: dict[str, Any]) -> None:
        self.profile, self.assemblies = profile, assemblies
        self.executor: ThreadPoolExecutor | None = None
        self.future: Future[Prepared] | None = None
        self.key: tuple[int, float] | None = None
        self.ready_key: tuple[int, float] | None = None
        self.prepared: Prepared | None = None
        self.staged: list[Actor] = []
        self.closed = False

    def ready(self, step: DepositStep, fraction: float) -> bool:
        return self.ready_key == (step.segment_index, fraction)

    def advance(self, step: DepositStep, fraction: float, budget_s: float) -> bool:
        if self.closed:
            raise RuntimeError("partial material preparation is closed")
        key = (step.segment_index, fraction)
        if self.ready(step, fraction):
            return True
        if self.key != key:
            # Keep one worker even when the user rapidly replaces the target.
            if self.future is not None:
                if not self.future.done():
                    return False
                self.future.result()
            self.key, self.ready_key = key, None
            self.prepared, self.staged = None, []
            if self.executor is None:
                self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="replay-partial")
            self.future = self.executor.submit(_prepare, self.profile, step, fraction)
        assert self.future is not None
        if not self.future.done():
            return False
        if self.prepared is None:
            self.prepared = self.future.result()
        began = time.monotonic()
        while len(self.staged) < len(self.prepared):
            bead, geometry = self.prepared[len(self.staged)]
            self.staged.append(_actor(bead, geometry, self.assemblies[bead.link_id]))
            if time.monotonic()-began >= budget_s:
                break
        if len(self.staged) < len(self.prepared):
            return False
        self.ready_key = key
        return True

    def actors(self, step: DepositStep, fraction: float) -> list[Actor]:
        if self.ready(step, fraction):
            return list(self.staged)
        # Offline video keeps exact synchronous frames without driving a GUI timer.
        return [_actor(bead, geometry, self.assemblies[bead.link_id])
                for bead, geometry in _prepare(self.profile, step, fraction)]

    def close(self) -> None:
        if self.future is not None:
            self.future.cancel()
        if self.executor is not None:
            self.executor.shutdown(wait=False, cancel_futures=True)
        self.future, self.executor, self.prepared = None, None, None
        self.staged, self.assemblies = [], {}
        self.key = self.ready_key = None
        self.closed = True
