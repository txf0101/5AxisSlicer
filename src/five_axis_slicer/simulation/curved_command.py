"""Portable original commands; finite-width cells are resolved at material birth."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

from ..manufacturing.machine import MachineProfile
from .curved_deposit import CurvedDepositCell, curved_deposit_cells
from .deposition_curve import DepositionCurveSampler


_SAMPLERS: dict[tuple[int, float], tuple[MachineProfile, DepositionCurveSampler]] = {}


def _cached_sampler(machine: MachineProfile, length_mm: float) -> DepositionCurveSampler:
    key = (id(machine), float(length_mm))
    entry = _SAMPLERS.get(key)
    if entry is not None and entry[0] is machine:
        return entry[1]
    sampler = DepositionCurveSampler(machine, length_mm)
    if len(_SAMPLERS) >= 32:
        _SAMPLERS.clear()
    _SAMPLERS[key] = (machine, sampler)
    return sampler


@dataclass(frozen=True, slots=True)
class CurvedCommand:
    start_positions: tuple[tuple[str, float], ...]
    end_positions: tuple[tuple[str, float], ...]
    tool_length_mm: float
    geometry_tolerance_mm: float = 0.001
    max_cells: int = 4096

    def __post_init__(self) -> None:
        for name in ("start_positions", "end_positions"):
            object.__setattr__(self, name, _positions(getattr(self, name)))
        if dict(self.start_positions).keys() != dict(self.end_positions).keys():
            raise ValueError("curved command endpoint axes differ")
        if not math.isfinite(self.tool_length_mm) or self.tool_length_mm < 0:
            raise ValueError("invalid curved command tool length")
        if not math.isfinite(self.geometry_tolerance_mm) or self.geometry_tolerance_mm <= 0:
            raise ValueError("invalid curved command geometry tolerance")
        if isinstance(self.max_cells, bool) or not isinstance(self.max_cells, int) or self.max_cells < 1:
            raise ValueError("invalid curved command cell budget")

    def resolve(self, machine: MachineProfile, widths: tuple[float, float],
                heights: tuple[float, float], material_mm3: float) -> tuple[CurvedDepositCell, ...]:
        return curved_deposit_cells(_cached_sampler(machine, self.tool_length_mm),
            dict(self.start_positions), dict(self.end_positions), widths, heights, material_mm3,
            geometry_tolerance_mm=self.geometry_tolerance_mm, max_cells=self.max_cells)

    def validate_motion(self, start: Mapping[str, float], end: Mapping[str, float],
                        tcp_offset: tuple[float, float, float]) -> None:
        if dict(self.start_positions) != dict(start) or dict(self.end_positions) != dict(end):
            raise ValueError("curved command differs from original motion segment")
        if tcp_offset != (0, 0, -self.tool_length_mm):
            raise ValueError("curved command differs from saved TCP offset")


def _positions(values: tuple[tuple[str, float], ...]) -> tuple[tuple[str, float], ...]:
    owned = tuple((str(axis), float(value)) for axis, value in values)
    if not owned or len(dict(owned)) != len(owned):
        raise ValueError("curved command requires unique joint axes")
    if any(not axis or not math.isfinite(value) for axis, value in owned):
        raise ValueError("invalid curved command joint values")
    return tuple(sorted(owned))
