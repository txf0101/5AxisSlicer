"""Ordered deposited material, local contact rules and event aggregation."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace as dataclass_replace
from functools import lru_cache
from typing import Callable, Iterable, overload

import numpy as np

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from .contracts import ContactRule, SimulationEvent
from .geometry import CollisionBody, CollisionGeometry, Point3
from .bead_geometry import BeadSweep
from .curved_deposit import CurvedDepositCell
from .curved_command import CurvedCommand


@dataclass(frozen=True, slots=True)
class DepositStep:
    segment_index: int
    start_link_mm: Point3
    end_link_mm: Point3
    link_id: str
    layer_id: str
    event_type: str
    material_mm3: float
    width_mm: float
    height_mm: float
    normal_link: Point3 | None = None
    start_width_mm: float | None = None
    start_height_mm: float | None = None
    start_normal_link: Point3 | None = None
    geometry_version: str = "box_v1"
    curve_cells: tuple[CurvedDepositCell, ...] = ()
    curve_command: CurvedCommand | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "start_link_mm", tuple(self.start_link_mm))
        object.__setattr__(self, "end_link_mm", tuple(self.end_link_mm))
        if self.segment_index < 0 or not self.link_id or not self.layer_id:
            raise ValueError("deposit step needs a segment, link and layer")
        values = (*self.start_link_mm, *self.end_link_mm, self.material_mm3,
                  self.width_mm, self.height_mm)
        if any(not math.isfinite(x) for x in values):
            raise ValueError("deposit step contains nonfinite values")
        if self.material_mm3 < 0 or self.width_mm <= 0 or self.height_mm <= 0:
            raise ValueError("invalid deposit dimensions")
        if self.material_mm3 > 0 and self.event_type != "extrude":
            raise ValueError("material increment requires extrusion event")
        if self.normal_link is not None:
            object.__setattr__(self, "normal_link", _checked_normal(self.normal_link))
        self._validate_endpoint_sections()
        self._validate_curve_cells()

    def _validate_curve_cells(self) -> None:
        object.__setattr__(self, "curve_cells", tuple(self.curve_cells))
        if self.geometry_version != "rounded_curve_v4":
            if self.curve_cells or self.curve_command is not None:
                raise ValueError("curve cells require rounded_curve_v4")
            return
        if self.curve_command is not None:
            if self.curve_cells:
                raise ValueError("curved deposit has both command and cells")
            if self.material_mm3 <= 0:
                raise ValueError("curved command requires positive material")
            return
        if not self.curve_cells or self.curve_cells[0].lo != 0 or self.curve_cells[-1].hi != 1:
            raise ValueError("curved deposit must cover its original command")
        if any(a.hi != b.lo for a, b in zip(self.curve_cells[:-1], self.curve_cells[1:])):
            raise ValueError("curved deposit cells have a gap or overlap")
        total = sum(c.sweep.nominal_material_mm3 or 0 for c in self.curve_cells)
        if abs(total-self.material_mm3) > max(1e-9, self.material_mm3*1e-9):
            raise ValueError("curved deposit changes original command material")

    def _validate_endpoint_sections(self) -> None:
        for value in (self.start_width_mm, self.start_height_mm):
            if value is not None and (not math.isfinite(value) or value <= 0):
                raise ValueError("invalid start deposition dimensions")
        if self.start_normal_link is not None:
            object.__setattr__(self, "start_normal_link", _checked_normal(self.start_normal_link))
        if self.geometry_version not in {"box_v1", "rounded_ruled_v2", "rounded_ruled_v3", "rounded_curve_v4"}:
            raise ValueError("unsupported deposited geometry version")



@dataclass(frozen=True, slots=True)
class DepositedBead:
    bead_id: str
    link_id: str
    layer_id: str
    born_segment_index: int
    substep_index: int
    start_link_mm: Point3
    end_link_mm: Point3
    width_mm: float
    height_mm: float
    material_mm3: float
    normal_link: Point3 | None = None
    sweep: BeadSweep | None = None
    u_start: float = 0.0
    u_end: float = 1.0
    curve_error_mm: float = 0.0

    @lru_cache(maxsize=1024)
    def collision_geometry(self) -> CollisionGeometry:
        if self.sweep is not None:
            shape = self.sweep.geometry(self.u_start, self.u_end, self.T_link_from_bead())
            return dataclass_replace(shape, approximation_mm=shape.approximation_mm+self.curve_error_mm)
        length = math.dist(self.start_link_mm, self.end_link_mm)
        return CollisionGeometry(
            "box", (max(length, 1e-6), self.width_mm, self.height_mm),
            approximation_mm=max(self.width_mm, self.height_mm) / 2,
        )

    def T_link_from_bead(self) -> RigidTransform:
        a, b = self.start_link_mm, self.end_link_mm
        vector: Point3 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
        norm = math.sqrt(sum(v * v for v in vector))
        x_axis: Point3 = ((vector[0] / norm, vector[1] / norm, vector[2] / norm)
                          if norm > 1e-12 else (1.0, 0.0, 0.0))
        reference = (0.0, 0.0, 1.0) if abs(x_axis[2]) < 0.9 else (0.0, 1.0, 0.0)
        if self.normal_link is not None:
            reference = self.normal_link
            if norm <= 1e-12:
                x_axis = (1.0, 0.0, 0.0) if abs(reference[0]) < 0.9 * math.dist(reference, (0, 0, 0)) else (0.0, 1.0, 0.0)
        y_raw = _cross(reference, x_axis)
        y_norm = math.sqrt(sum(v * v for v in y_raw))
        if y_norm < 1e-12:
            raise ValueError("deposition normal is parallel to bead tangent")
        y_axis: Point3 = (y_raw[0] / y_norm, y_raw[1] / y_norm, y_raw[2] / y_norm)
        z_axis = _cross(x_axis, y_axis)
        if norm <= 1e-12 and self.normal_link is not None:
            z_norm = math.dist(reference, (0, 0, 0))
            z_axis = tuple(v / z_norm for v in reference)  # type: ignore[assignment]
            x_axis = _cross(y_axis, z_axis)
        rotation = tuple((x_axis[i], y_axis[i], z_axis[i]) for i in range(3))
        midpoint = tuple((a[i] + b[i]) / 2 for i in range(3))
        return RigidTransform.from_rotation_translation(
            rotation, midpoint, source_frame=self.bead_id, target_frame=self.link_id
        )

    def body(self, T_machine_from_link: RigidTransform) -> CollisionBody:
        return CollisionBody(
            self.bead_id, self.link_id, "workpiece", self.collision_geometry(),
            T_machine_from_link @ self.T_link_from_bead(), "calibrated",
        )


class BeadSnapshot(Sequence[DepositedBead]):
    """Read-only view of the prefix that existed before a deposition substep."""

    def __init__(self, beads: list[DepositedBead]) -> None:
        self._beads = beads
        self._limit = len(beads)

    def __len__(self) -> int:
        return self._limit

    @overload
    def __getitem__(self, index: int) -> DepositedBead: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[DepositedBead]: ...

    def __getitem__(self, index: int | slice) -> DepositedBead | Sequence[DepositedBead]:
        if isinstance(index, slice):
            return tuple(self._beads[:self._limit][index])
        if not -self._limit <= index < self._limit:
            raise IndexError(index)
        return self._beads[index]

    def __iter__(self) -> Iterator[DepositedBead]:
        for index in range(self._limit):
            yield self._beads[index]


class MaterialLedger:
    """Replayable material state; the callback sees only previously formed beads."""

    def __init__(self, *, max_substep_mm: float = 1.0,
                 machine: MachineProfile | None = None) -> None:
        if not math.isfinite(max_substep_mm) or max_substep_mm <= 0:
            raise ValueError("invalid maximum deposition substep")
        self.max_substep_mm = max_substep_mm
        self.machine = machine
        self._beads: list[DepositedBead] = []
        self._bounds: list[tuple[float, float, float, float, float, float]] = []
        self._bounds_buf = np.empty((2048, 6), dtype=float)
        self._link_slots: dict[str, list[int]] = {}
        self.maximum_collision_margin_mm = 0.0
        self._cell_mm = max(5.0, 4 * max_substep_mm)
        self._cells: dict[tuple[str, int, int, int], list[int]] = {}
        self._links: set[str] = set()

    @property
    def link_ids(self) -> frozenset[str]:
        return frozenset(self._links)

    @property
    def beads(self) -> tuple[DepositedBead, ...]:
        return tuple(self._beads)

    def apply(
        self,
        step: DepositStep,
        check_existing: Callable[[Sequence[DepositedBead], float, float], None] | None = None,
        *, up_to_u: float = 1.0,
    ) -> tuple[DepositedBead, ...]:
        if not math.isfinite(up_to_u) or not 0 <= up_to_u <= 1:
            raise ValueError("invalid deposition replay fraction")
        if step.geometry_version == "rounded_curve_v4":
            return self._apply_curve(step, check_existing, up_to_u)
        return self._apply_linear(step, check_existing, up_to_u)

    def _apply_curve(self, step: DepositStep,
                     check_existing: Callable[[Sequence[DepositedBead], float, float], None] | None,
                     up_to_u: float) -> tuple[DepositedBead, ...]:
        created: list[DepositedBead] = []
        cells = step.curve_cells
        if step.curve_command is not None:
            if self.machine is None:
                raise ValueError("curved command requires the saved machine profile")
            cells = step.curve_command.resolve(self.machine,
                (step.start_width_mm or step.width_mm, step.width_mm),
                (step.start_height_mm or step.height_mm, step.height_mm), step.material_mm3)
        for cell in cells:
            if cell.lo >= up_to_u:
                break
            sweep = cell.sweep
            local = DepositStep(step.segment_index, sweep.start_mm, sweep.end_mm,
                step.link_id, step.layer_id, step.event_type, sweep.nominal_material_mm3 or 0,
                sweep.end_width_mm, sweep.end_height_mm, sweep.end_normal,
                sweep.start_width_mm, sweep.start_height_mm, sweep.start_normal, "rounded_ruled_v3")
            def check(old: Sequence[DepositedBead], lo: float, hi: float) -> None:
                if check_existing is not None:
                    check_existing(old, cell.lo+(cell.hi-cell.lo)*lo, cell.lo+(cell.hi-cell.lo)*hi)
            created.extend(self._apply_linear(local, check,
                min(1.0, (up_to_u-cell.lo)/(cell.hi-cell.lo)), substep_start=len(created),
                curve_error_mm=cell.geometry_error_mm, uniform_material=True))
        return tuple(created)

    def _apply_linear(self, step: DepositStep,
                      check_existing: Callable[[Sequence[DepositedBead], float, float], None] | None,
                      up_to_u: float, *, substep_start: int = 0, curve_error_mm: float = 0,
                      uniform_material: bool = False) -> tuple[DepositedBead, ...]:
        distance = math.dist(step.start_link_mm, step.end_link_mm)
        count = max(1, math.ceil(distance / self.max_substep_mm))
        sweep = _step_sweep(step)
        created: list[DepositedBead] = []
        for index in range(count):
            lo, hi = index / count, (index + 1) / count
            if lo >= up_to_u:
                break
            hi = min(hi, up_to_u)
            if check_existing is not None:
                check_existing(BeadSnapshot(self._beads), lo, hi)
            if step.event_type != "extrude" or step.material_mm3 == 0:
                continue
            bead = DepositedBead(
                f"bead:{step.segment_index}:{substep_start+index}", step.link_id, step.layer_id,
                step.segment_index, substep_start+index,
                _lerp(step.start_link_mm, step.end_link_mm, lo),
                _lerp(step.start_link_mm, step.end_link_mm, hi),
                step.width_mm if sweep is None else max(sweep.start_width_mm,
                    sweep.end_width_mm) + sweep.width_adjust_mm,
                step.height_mm if sweep is None else max(sweep.start_height_mm,
                    sweep.end_height_mm), step.material_mm3 * (hi - lo),
                step.normal_link if sweep is None else _average_normal(
                    sweep.start_normal, sweep.end_normal),
                sweep, lo, hi, curve_error_mm,
            )
            if sweep is not None and not uniform_material and (count > 1 or up_to_u < 1):
                if step.geometry_version == "rounded_ruled_v3":
                    bead = dataclass_replace(bead, material_mm3=sweep.nominal_volume(lo, hi))
                else:
                    bead = dataclass_replace(bead, material_mm3=sweep.slice_volume(lo, hi))
            self._beads.append(bead)
            self._index(bead, len(self._beads) - 1)
            created.append(bead)
        return tuple(created)

    def checkpoint(self) -> int:
        return len(self._beads)

    def restore(self, checkpoint: int) -> None:
        if not 0 <= checkpoint <= len(self._beads):
            raise ValueError("invalid material checkpoint")
        del self._beads[checkpoint:]
        self._bounds.clear()
        self._link_slots.clear()
        self._cells.clear()
        self._links.clear()
        self.maximum_collision_margin_mm = 0.0
        for index, bead in enumerate(self._beads):
            self._index(bead, index)

    def query_aabb(self, link_id: str, minimum: Point3,
                   maximum: Point3) -> tuple[DepositedBead, ...]:
        if any(not math.isfinite(value) for value in (*minimum, *maximum)):
            raise ValueError("nonfinite material query bounds")
        if any(left > right for left, right in zip(minimum, maximum, strict=True)):
            raise ValueError("reversed material query bounds")
        if link_id not in self._links:
            return ()
        cells = self._cell_range(minimum, maximum)
        if math.prod(len(axis) for axis in cells) > 256:
            return self._vector_overlapping_beads(link_id, minimum, maximum)
        return self._overlapping_beads(self._candidate_indices(link_id, cells), minimum, maximum)

    def _vector_overlapping_beads(self, link_id: str, minimum: Point3,
                                  maximum: Point3) -> tuple[DepositedBead, ...]:
        beads = self._beads
        if len(self._links) == 1:
            arr = self._bounds_buf[:len(beads)]
            mask = ((arr[:, 0] <= maximum[0]) & (arr[:, 3] >= minimum[0])
                    & (arr[:, 1] <= maximum[1]) & (arr[:, 4] >= minimum[1])
                    & (arr[:, 2] <= maximum[2]) & (arr[:, 5] >= minimum[2]))
            return tuple(beads[int(i)] for i in np.flatnonzero(mask))
        slots = np.asarray(self._link_slots.get(link_id, ()), dtype=np.intp)
        arr = self._bounds_buf[slots]
        mask = ((arr[:, 0] <= maximum[0]) & (arr[:, 3] >= minimum[0])
                & (arr[:, 1] <= maximum[1]) & (arr[:, 4] >= minimum[1])
                & (arr[:, 2] <= maximum[2]) & (arr[:, 5] >= minimum[2]))
        return tuple(beads[int(i)] for i in slots[mask])

    def _overlapping_beads(self, indices: set[int], minimum: Point3,
                           maximum: Point3) -> tuple[DepositedBead, ...]:
        min0, min1, min2 = minimum
        max0, max1, max2 = maximum
        bounds = self._bounds
        beads = self._beads
        return tuple(
            beads[i] for i in sorted(indices)
            if (bounds[i][0] <= max0 and bounds[i][3] >= min0
                and bounds[i][1] <= max1 and bounds[i][4] >= min1
                and bounds[i][2] <= max2 and bounds[i][5] >= min2)
        )

    def _candidate_indices(self, link_id: str,
                           cells: tuple[range, range, range]) -> set[int]:
        indices: set[int] = set()
        for x in cells[0]:
            for y in cells[1]:
                for z in cells[2]:
                    indices.update(self._cells.get((link_id, x, y, z), ()))
        return indices

    def _index(self, bead: DepositedBead, index: int) -> None:
        self._links.add(bead.link_id)
        # Full oriented cross-section radius plus its approximation band.
        # Expanding a query by this margin makes the existing centreline index
        # conservative even when a rectangular bead rotates about its tangent.
        self.maximum_collision_margin_mm = max(
            self.maximum_collision_margin_mm,
            (math.hypot(bead.width_mm, bead.height_mm)
             + max(bead.width_mm, bead.height_mm)) / 2 + bead.curve_error_mm + 5e-7,
        )
        minimum, maximum = self._bead_bounds(bead)
        box = (*minimum, *maximum)
        self._bounds.append(box) if index == len(self._bounds) else self._bounds.__setitem__(index, box)
        if index >= len(self._bounds_buf):
            grown = np.empty((max(len(self._bounds_buf) * 2, 2048), 6), dtype=float)
            grown[:index] = self._bounds_buf[:index]
            self._bounds_buf = grown
        self._bounds_buf[index] = box
        self._link_slots.setdefault(bead.link_id, []).append(index)
        cells = self._cell_range(minimum, maximum)
        for x in cells[0]:
            for y in cells[1]:
                for z in cells[2]:
                    self._cells.setdefault((bead.link_id, x, y, z), []).append(index)

    def _bead_bounds(self, bead: DepositedBead) -> tuple[Point3, Point3]:
        pad = (math.hypot(bead.width_mm, bead.height_mm) / 2+bead.curve_error_mm,) * 3
        minimum = tuple(min(bead.start_link_mm[i], bead.end_link_mm[i]) - pad[i]
                        for i in range(3))
        maximum = tuple(max(bead.start_link_mm[i], bead.end_link_mm[i]) + pad[i]
                        for i in range(3))
        return minimum, maximum  # type: ignore[return-value]

    def _cell_range(self, minimum: Point3, maximum: Point3) -> tuple[range, range, range]:
        return tuple(range(math.floor(minimum[i] / self._cell_mm),
                           math.floor(maximum[i] / self._cell_mm) + 1)
                     for i in range(3))  # type: ignore[return-value]


def contact_allowed(
    rule: ContactRule,
    first_id: str,
    second_id: str,
    *,
    event_type: str,
    local_region_id: str,
) -> bool:
    return bool(
        rule.allowed
        and {first_id, second_id} == {rule.first_instance_id, rule.second_instance_id}
        and rule.event_type == event_type
        and rule.local_region_id == local_region_id
    )


@dataclass(frozen=True, slots=True)
class MergedEvent:
    kind: str
    first_instance_id: str
    second_instance_id: str | None
    start_segment: int
    start_u: float
    end_segment: int
    end_u: float
    minimum_clearance_mm: float | None
    source_event_ids: tuple[str, ...]
    contact_point_machine_mm: Point3 | None = None


def _event_end(event: SimulationEvent) -> tuple[int, float]:
    segment = event.segment_index if event.end_segment_index is None else event.end_segment_index
    return segment, event.u_end


def merge_events(events: Iterable[SimulationEvent], *, gap_u: float = 1e-6,
                 split_before: Iterable[int] = ()) -> tuple[MergedEvent, ...]:
    if gap_u < 0 or not math.isfinite(gap_u):
        raise ValueError("invalid merge gap")
    ordered = sorted(events, key=lambda event: (
        event.kind, event.first_instance_id, event.second_instance_id or "",
        event.segment_index + event.u_start,
    ))
    boundaries = sorted(set(split_before))
    merged: list[MergedEvent] = []
    for event in ordered:
        previous = merged[-1] if merged else None
        start = event.segment_index + event.u_start
        end = _event_end(event)
        if (previous is not None and previous.kind == event.kind
                and previous.first_instance_id == event.first_instance_id
                and previous.second_instance_id == event.second_instance_id
                and bisect_right(boundaries, previous.end_segment)
                == bisect_right(boundaries, event.segment_index)
                and start <= previous.end_segment + previous.end_u + gap_u):
            minima = [v for v in (previous.minimum_clearance_mm, event.minimum_clearance_mm)
                      if v is not None]
            end = max(end, (previous.end_segment, previous.end_u))
            merged[-1] = MergedEvent(
                previous.kind, previous.first_instance_id, previous.second_instance_id,
                previous.start_segment, previous.start_u, *end,
                min(minima) if minima else None, previous.source_event_ids + (event.event_id,),
                previous.contact_point_machine_mm or event.contact_point_machine_mm,
            )
        else:
            merged.append(MergedEvent(
                event.kind, event.first_instance_id, event.second_instance_id,
                event.segment_index, event.u_start, *end,
                event.minimum_clearance_mm, (event.event_id,),
                event.contact_point_machine_mm,
            ))
    return tuple(merged)


def _cross(a: Point3, b: Point3) -> Point3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _lerp(a: Point3, b: Point3, u: float) -> Point3:
    return tuple(a[i] + (b[i] - a[i]) * u for i in range(3))  # type: ignore[return-value]


def _checked_normal(value: Point3) -> Point3:
    normal = tuple(float(v) for v in value)
    if len(normal) != 3 or not all(math.isfinite(v) for v in normal) or math.dist(normal, (0, 0, 0)) < 1e-12:
        raise ValueError("invalid deposition normal")
    return normal  # type: ignore[return-value]


def _step_sweep(step: DepositStep) -> BeadSweep | None:
    if (step.geometry_version == "box_v1" or step.event_type != "extrude"
            or step.material_mm3 == 0):
        return None
    if step.normal_link is None:
        raise ValueError("rounded deposition requires endpoint layer normals")
    fitter = BeadSweep.fitted_nominal if step.geometry_version == "rounded_ruled_v3" else BeadSweep.fitted
    return fitter(
        step.start_link_mm, step.end_link_mm,
        (step.start_width_mm or step.width_mm, step.width_mm),
        (step.start_height_mm or step.height_mm, step.height_mm),
        (step.start_normal_link or step.normal_link, step.normal_link), step.material_mm3,
    )


def _average_normal(a: Point3, b: Point3) -> Point3:
    return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2)
