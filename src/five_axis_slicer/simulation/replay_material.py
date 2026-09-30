"""Chronological material actors shared by desktop replay and video frames."""
from __future__ import annotations

from typing import Any, Mapping

from ..manufacturing.machine import MachineProfile
from .material import DepositStep, DepositedBead, MaterialLedger
from .service import SimulationResult


class MaterialReplayView:
    def __init__(self, result: SimulationResult, profile: MachineProfile, renderer: Any) -> None:
        from vtkmodules.vtkRenderingCore import vtkAssembly

        self.result, self.profile = result, profile
        self.assemblies: dict[str, Any] = {}
        self.actors: dict[str, Any] = {}
        self.ledger = MaterialLedger(machine=profile)
        self.completed_steps = 0
        self.partial_actors: list[tuple[Any, Any, str]] = []
        self.selected_bead: str | None = None
        for step in result.deposit_steps:
            if step is not None and step.link_id not in self.assemblies:
                assembly = vtkAssembly()
                self.assemblies[step.link_id] = assembly
                renderer.AddActor(assembly)

    @property
    def bead_count(self) -> int:
        return len(self.ledger.beads)+len(self.partial_actors)

    def update(self, position: float, positions: Mapping[str, float]) -> None:
        from .replay_render import _vtk_matrix

        for assembly, actor, bead_id in self.partial_actors:
            assembly.RemovePart(actor)
            self.actors.pop(bead_id, None)
        self.partial_actors.clear()
        completed = min(int(position), len(self.result.segments))
        if completed < self.completed_steps:
            self.ledger = MaterialLedger(machine=self.profile)
            self.completed_steps = 0
            self.actors.clear()
            for assembly in self.assemblies.values():
                assembly.GetParts().RemoveAllItems()
        for index in range(self.completed_steps, completed):
            step = self._step(index)
            if step is not None:
                self._add_beads(self.ledger.apply(step))
        self.completed_steps = completed
        if completed < len(self.result.segments) and position > completed:
            step = self._step(completed)
            if step is not None and step.event_type == "extrude":
                temporary = MaterialLedger(machine=self.profile)
                self.partial_actors = self._add_beads(temporary.apply(step, up_to_u=position-completed))
        transforms = self.profile.forward_kinematics(positions)
        for link, assembly in self.assemblies.items():
            assembly.SetUserMatrix(_vtk_matrix(transforms[link]))

    def highlight(self, bead_id: str | None) -> None:
        self.selected_bead = bead_id
        for name, actor in self.actors.items():
            actor.GetProperty().SetColor(*self._color(name))

    def _color(self, bead_id: str) -> tuple[float, float, float]:
        return (1.0, 0.25, 0.18) if bead_id == self.selected_bead else (0.95, 0.82, 0.22)

    def _step(self, index: int) -> DepositStep | None:
        return self.result.deposit_steps[index] if index < len(self.result.deposit_steps) else None

    def _add_beads(self, beads: tuple[DepositedBead, ...]) -> list[tuple[Any, Any, str]]:
        from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper
        from .replay_render import _vtk_geometry, _vtk_matrix

        added: list[tuple[Any, Any, str]] = []
        for bead in beads:
            shape = _vtk_geometry(bead.collision_geometry())
            mapper = vtkPolyDataMapper()
            if hasattr(shape, "GetOutputPort"):
                mapper.SetInputConnection(shape.GetOutputPort())
            else:
                mapper.SetInputData(shape)
            actor = vtkActor()
            actor.SetMapper(mapper)
            actor.SetUserMatrix(_vtk_matrix(bead.T_link_from_bead()))
            actor.GetProperty().SetColor(*self._color(bead.bead_id))
            assembly = self.assemblies[bead.link_id]
            assembly.AddPart(actor)
            self.actors[bead.bead_id] = actor
            added.append((assembly, actor, bead.bead_id))
        return added
