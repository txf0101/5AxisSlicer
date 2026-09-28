"""Ordered deposited material, local contact rules and event aggregation."""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Callable, Iterable, overload

from ..manufacturing.coordinates import RigidTransform
from .contracts import ContactRule, SimulationEvent
from .geometry import CollisionBody, CollisionGeometry, Point3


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

    def __post_init__(self) -> None:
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

    def collision_geometry(self) -> CollisionGeometry:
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
        y_raw = _cross(reference, x_axis)
        y_norm = math.sqrt(sum(v * v for v in y_raw))
        y_axis: Point3 = (y_raw[0] / y_norm, y_raw[1] / y_norm, y_raw[2] / y_norm)
        z_axis = _cross(x_axis, y_axis)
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

    def __init__(self, *, max_substep_mm: float = 1.0) -> None:
        if not math.isfinite(max_substep_mm) or max_substep_mm <= 0:
            raise ValueError("invalid maximum deposition substep")
        self.max_substep_mm = max_substep_mm
        self._beads: list[DepositedBead] = []
        self._cell_mm = max(5.0, 4 * max_substep_mm)
        self._cells: dict[tuple[str, int, int, int], list[int]] = {}

    @property
    def beads(self) -> tuple[DepositedBead, ...]:
        return tuple(self._beads)

    def apply(
        self,
        step: DepositStep,
        check_existing: Callable[[Sequence[DepositedBead], float, float], None] | None = None,
    ) -> tuple[DepositedBead, ...]:
        distance = math.dist(step.start_link_mm, step.end_link_mm)
        count = max(1, math.ceil(distance / self.max_substep_mm))
        created: list[DepositedBead] = []
        for index in range(count):
            lo, hi = index / count, (index + 1) / count
            if check_existing is not None:
                check_existing(BeadSnapshot(self._beads), lo, hi)
            if step.event_type != "extrude" or step.material_mm3 == 0:
                continue
            bead = DepositedBead(
                f"bead:{step.segment_index}:{index}", step.link_id, step.layer_id,
                step.segment_index, index,
                _lerp(step.start_link_mm, step.end_link_mm, lo),
                _lerp(step.start_link_mm, step.end_link_mm, hi),
                step.width_mm, step.height_mm, step.material_mm3 / count,
            )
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
        self._cells.clear()
        for index, bead in enumerate(self._beads):
            self._index(bead, index)

    def query_aabb(self, link_id: str, minimum: Point3,
                   maximum: Point3) -> tuple[DepositedBead, ...]:
        if any(not math.isfinite(value) for value in (*minimum, *maximum)):
            raise ValueError("nonfinite material query bounds")
        if any(left > right for left, right in zip(minimum, maximum, strict=True)):
            raise ValueError("reversed material query bounds")
        cells = self._cell_range(minimum, maximum)
        if math.prod(len(axis) for axis in cells) > 100000:
            return tuple(bead for bead in self._beads if bead.link_id == link_id)
        indices = self._candidate_indices(link_id, cells)
        matches = []
        for index in sorted(indices):
            bead = self._beads[index]
            bead_min, bead_max = self._bead_bounds(bead)
            if _bounds_overlap(bead_min, bead_max, minimum, maximum):
                matches.append(bead)
        return tuple(matches)

    def _candidate_indices(self, link_id: str,
                           cells: tuple[range, range, range]) -> set[int]:
        indices: set[int] = set()
        for x in cells[0]:
            for y in cells[1]:
                for z in cells[2]:
                    indices.update(self._cells.get((link_id, x, y, z), ()))
        return indices

    def _index(self, bead: DepositedBead, index: int) -> None:
        minimum, maximum = self._bead_bounds(bead)
        cells = self._cell_range(minimum, maximum)
        for x in cells[0]:
            for y in cells[1]:
                for z in cells[2]:
                    self._cells.setdefault((bead.link_id, x, y, z), []).append(index)

    def _bead_bounds(self, bead: DepositedBead) -> tuple[Point3, Point3]:
        pad = (max(bead.width_mm, bead.height_mm) / 2,) * 3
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


def merge_events(events: Iterable[SimulationEvent], *, gap_u: float = 1e-6) -> tuple[MergedEvent, ...]:
    if gap_u < 0 or not math.isfinite(gap_u):
        raise ValueError("invalid merge gap")
    ordered = sorted(events, key=lambda event: (
        event.kind, event.first_instance_id, event.second_instance_id or "",
        event.segment_index + event.u_start,
    ))
    merged: list[MergedEvent] = []
    for event in ordered:
        previous = merged[-1] if merged else None
        start = event.segment_index + event.u_start
        if (previous is not None and previous.kind == event.kind
                and previous.first_instance_id == event.first_instance_id
                and previous.second_instance_id == event.second_instance_id
                and start <= previous.end_segment + previous.end_u + gap_u):
            minima = [v for v in (previous.minimum_clearance_mm, event.minimum_clearance_mm)
                      if v is not None]
            merged[-1] = MergedEvent(
                previous.kind, previous.first_instance_id, previous.second_instance_id,
                previous.start_segment, previous.start_u, event.segment_index, event.u_end,
                min(minima) if minima else None, previous.source_event_ids + (event.event_id,),
                previous.contact_point_machine_mm or event.contact_point_machine_mm,
            )
        else:
            merged.append(MergedEvent(
                event.kind, event.first_instance_id, event.second_instance_id,
                event.segment_index, event.u_start, event.segment_index, event.u_end,
                event.minimum_clearance_mm, (event.event_id,),
                event.contact_point_machine_mm,
            ))
    return tuple(merged)


def _cross(a: Point3, b: Point3) -> Point3:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0])


def _bounds_overlap(a_min: Point3, a_max: Point3,
                    b_min: Point3, b_max: Point3) -> bool:
    return all(a_min[axis] <= b_max[axis] and a_max[axis] >= b_min[axis]
               for axis in range(3))


def _lerp(a: Point3, b: Point3, u: float) -> Point3:
    return tuple(a[i] + (b[i] - a[i]) * u for i in range(3))  # type: ignore[return-value]
