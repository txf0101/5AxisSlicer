"""Prepare one material command off the GUI thread; attach meshes on its owner."""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
import time
from typing import Callable

from .geometry import CollisionGeometry
from .material import DepositStep, DepositedBead, MaterialLedger

PreparedBeads = tuple[tuple[DepositedBead, CollisionGeometry], ...]


def _prepare(ledger: MaterialLedger, step: DepositStep) -> PreparedBeads:
    # No Qt or VTK objects cross into this worker.
    return tuple((bead, bead.collision_geometry()) for bead in ledger.apply(step))


class ReplayCommandPreparation:
    def __init__(self, ledger: MaterialLedger) -> None:
        self.ledger: MaterialLedger | None = ledger
        self.executor: ThreadPoolExecutor | None = None
        self.future: Future[PreparedBeads] | None = None
        self.prepared: PreparedBeads = ()
        self.offset = 0

    @property
    def pending(self) -> bool:
        return self.future is not None

    def advance(self, step: DepositStep,
                append: Callable[[DepositedBead, CollisionGeometry], None],
                budget_s: float | None) -> bool:
        if self.ledger is None:
            raise RuntimeError("material preparation is closed")
        if self.future is None:
            if self.executor is None:
                self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="replay-material")
            self.future = self.executor.submit(_prepare, self.ledger, step)
        if budget_s is not None and not self.future.done():
            return False
        if not self.prepared:
            self.prepared = self.future.result()
        began = time.monotonic()
        while self.offset < len(self.prepared):
            append(*self.prepared[self.offset])
            self.offset += 1
            if budget_s is not None and time.monotonic()-began >= budget_s:
                break
        if self.offset < len(self.prepared):
            return False
        self.future, self.prepared, self.offset = None, (), 0
        return True

    def close(self) -> None:
        # Running pure-data work may finish, but it can no longer update this view.
        if self.future is not None:
            self.future.cancel()
        if self.executor is not None:
            self.executor.shutdown(wait=False, cancel_futures=True)
        self.future, self.prepared, self.ledger, self.executor = None, (), None, None
