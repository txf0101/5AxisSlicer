"""One worker's exact material frontier, independent of its collision reports."""
from __future__ import annotations

from collections.abc import Callable

from .job_io import SimulationJobInput
from .material import MaterialLedger


class WorkerHistory:
    def __init__(self, ledger: MaterialLedger) -> None:
        self.ledger = ledger
        self.checkpoints = [0]

    def prepare(self, job: SimulationJobInput, start: int,
                cancelled: Callable[[], bool]) -> bool:
        if not 0 <= start <= len(job.segments):
            raise ValueError("material prefix outside the frozen job")
        # A retry or resumed partition may arrive out of order. Remove all
        # future beads and rebuild their spatial index before checking it.
        if start < len(self.checkpoints)-1:
            self.ledger.restore(self.checkpoints[start])
            del self.checkpoints[start+1:]
        for index in range(len(self.checkpoints)-1, start):
            if cancelled():
                return False
            step = job.deposit_steps[index] if job.deposit_steps else None
            if step is not None:
                if step.curve_command is not None:
                    if job.scene.T_tool_from_tcp is None:
                        raise ValueError("curved command requires a saved TCP offset")
                    segment = job.segments[step.segment_index]
                    step.curve_command.validate_motion(segment.start_positions,
                        segment.end_positions, job.scene.T_tool_from_tcp.translation)
                self.ledger.apply(step)
            self.commit(index)
        return True

    def commit(self, index: int) -> None:
        """Record only a fully applied command, never a cancelled partial bead."""
        if index != len(self.checkpoints)-1:
            raise ValueError("material frontier has a gap or overlap")
        self.checkpoints.append(self.ledger.checkpoint())
