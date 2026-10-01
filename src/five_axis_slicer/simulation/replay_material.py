"""Chronological material actors shared by desktop replay and video frames."""
from __future__ import annotations

from typing import Any, Mapping
import time

from ..manufacturing.machine import MachineProfile
from .material import DepositStep, DepositedBead, MaterialLedger
from .geometry import CollisionGeometry
from .replay_command_preparation import ReplayCommandPreparation
from .replay_material_batch import MaterialMeshBatch
from .replay_partial_preparation import ReplayPartialPreparation
from .service import SimulationResult


class MaterialReplayView:
    def __init__(self, result: SimulationResult, profile: MachineProfile, renderer: Any) -> None:
        from vtkmodules.vtkRenderingCore import vtkAssembly

        self.result, self.profile = result, profile
        self.assemblies: dict[str, Any] = {}
        self.batches: dict[str, list[MaterialMeshBatch]] = {}
        self.bead_ranges: dict[str, tuple[MaterialMeshBatch, tuple[int, int]]] = {}
        self.ledger = MaterialLedger(machine=profile)
        self.command_preparation = ReplayCommandPreparation(self.ledger)
        self.completed_steps = 0
        self.built_steps = 0
        self.checkpoints = [0]
        self.partial_actors: list[tuple[Any, Any, str]] = []
        self.displayed_position = 0.0
        self.selected_bead: str | None = None
        for step in result.deposit_steps:
            if step is not None and step.link_id not in self.assemblies:
                assembly = vtkAssembly()
                self.assemblies[step.link_id] = assembly
                renderer.AddActor(assembly)
        self.partial_preparation = ReplayPartialPreparation(profile, self.assemblies)

    @property
    def bead_count(self) -> int:
        return self.checkpoints[self.completed_steps]+len(self.partial_actors)

    def update(self, position: float, positions: Mapping[str, float]) -> None:
        from .replay_render import _vtk_matrix

        retained = list(self.partial_actors) if position == self.displayed_position else None
        for assembly, actor, _ in self.partial_actors:
            assembly.RemovePart(actor)
        self.partial_actors.clear()
        completed = min(int(position), len(self.result.segments))
        self.prepare_cache(completed)
        self.completed_steps = completed
        for link, batches in self.batches.items():
            for batch in batches:
                batch.flush()
                batch.show_prefix(completed, self.assemblies[link])
        if completed < len(self.result.segments) and position > completed:
            step = self._step(completed)
            if step is not None and step.event_type == "extrude":
                self.partial_actors = (retained if retained is not None else
                    self.partial_preparation.actors(step, position-completed))
                for assembly, actor, _ in self.partial_actors:
                    assembly.AddPart(actor)
        transforms = self.profile.forward_kinematics(positions)
        for link, assembly in self.assemblies.items():
            assembly.SetUserMatrix(_vtk_matrix(transforms[link]))
        self.highlight(self.selected_bead)
        self.displayed_position = position

    def needs_preparation(self, position: float) -> bool:
        if position == self.displayed_position:
            return False
        completed = min(int(position), len(self.result.segments))
        if completed > self.built_steps:
            return True
        step = self._step(completed)
        return bool(position > completed and step is not None and step.event_type == "extrude"
                    and step.curve_command is not None
                    and not self.partial_preparation.ready(step, position-completed))

    def prepare_position(self, position: float, *, budget_s: float) -> bool:
        began = time.monotonic()
        completed = min(int(position), len(self.result.segments))
        if not self.prepare_cache(completed, budget_s=budget_s):
            return False
        if not self.needs_preparation(position):
            return True
        step = self._step(completed)
        assert step is not None
        return self.partial_preparation.advance(step, position-completed,
            max(0, budget_s-(time.monotonic()-began)))

    def close(self) -> None:
        self.command_preparation.close()
        self.partial_preparation.close()

    def prepare_cache(self, completed: int, *, budget_s: float | None = None) -> bool:
        """Build original commands without changing the displayed replay position.

        Budgeted curved commands prepare pure data in a worker and yield between beads.
        Video callers omit the budget and retain synchronous complete frames.
        """
        began = time.monotonic()
        for index in range(self.built_steps, min(completed, len(self.result.segments))):
            step = self._step(index)
            if step is not None:
                if self.command_preparation.pending or (budget_s is not None and step.curve_command is not None):
                    remaining = None if budget_s is None else max(0, budget_s-(time.monotonic()-began))
                    if not self.command_preparation.advance(step, self._append_bead, remaining):
                        break
                else:
                    self._append_complete(self.ledger.apply(step))
            self.checkpoints.append(self.ledger.checkpoint())
            self.built_steps = index+1
            if budget_s is not None and time.monotonic()-began >= budget_s:
                break
        return self.built_steps >= completed

    def highlight(self, bead_id: str | None) -> None:
        self.selected_bead = bead_id
        selected = self.bead_ranges.get(bead_id) if bead_id is not None else None
        for batches in self.batches.values():
            for batch in batches:
                batch.highlight(selected[1] if selected is not None and selected[0] is batch else None)
        for _, actor, name in self.partial_actors:
            actor.GetProperty().SetColor(*self._color(name))

    def _append_complete(self, beads: tuple[DepositedBead, ...]) -> None:
        for bead in beads:
            self._append_bead(bead)

    def _append_bead(self, bead: DepositedBead, geometry: CollisionGeometry | None = None) -> None:
        batches = self.batches.setdefault(bead.link_id, [])
        if not batches or batches[-1].bead_count == MaterialMeshBatch.capacity:
            batches.append(MaterialMeshBatch(self.assemblies[bead.link_id]))
        batch = batches[-1]
        self.bead_ranges[bead.bead_id] = (batch, batch.add(bead, geometry))

    def _color(self, bead_id: str) -> tuple[float, float, float]:
        return (1.0, 0.25, 0.18) if bead_id == self.selected_bead else (0.95, 0.82, 0.22)

    def _step(self, index: int) -> DepositStep | None:
        return self.result.deposit_steps[index] if index < len(self.result.deposit_steps) else None
