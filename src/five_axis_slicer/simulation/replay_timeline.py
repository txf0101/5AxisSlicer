"""Time and range selection shared by desktop replay and deterministic export."""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass

from .service import SimulationResult


@dataclass(frozen=True, slots=True)
class ReplayRange:
    kind: str
    first: str
    last: str
    start_s: float
    end_s: float


@dataclass(frozen=True, slots=True)
class FrameSample:
    index: int
    source_time_s: float
    display_time_s: float
    position: float


class ReplayTimeline:
    def __init__(self, result: SimulationResult) -> None:
        if not result.segments:
            raise ValueError("replay needs at least one motion segment")
        self.result = result
        times = [(part.time_start_s, part.time_end_s) for part in result.segments]
        complete = all(start is not None and end is not None for start, end in times)
        if complete:
            intervals = tuple((float(start), float(end)) for start, end in times
                              if start is not None and end is not None)
            if any(intervals[i][0] < intervals[i - 1][1] - 1e-9
                   for i in range(1, len(intervals))):
                raise ValueError("motion timestamps overlap")
            self.intervals = intervals
            self.time_basis = result.source.time_grade
        else:
            self.intervals = tuple((float(i), float(i + 1))
                                   for i in range(len(result.segments)))
            self.time_basis = "synthetic_segment_time"
        self.start_s = self.intervals[0][0]
        self.end_s = self.intervals[-1][1]
        self._ends = tuple(item[1] for item in self.intervals)

    def position_at(self, seconds: float) -> float:
        if not math.isfinite(seconds) or not self.start_s <= seconds <= self.end_s:
            raise ValueError("replay time outside path")
        if seconds >= self.end_s:
            return float(len(self.intervals))
        index = min(bisect_right(self._ends, seconds), len(self.intervals) - 1)
        start, end = self.intervals[index]
        if seconds < start:
            return float(index)
        if end <= start:
            return float(index + 1)
        return index + (seconds - start) / (end - start)

    def time_at(self, position: float) -> float:
        if not math.isfinite(position) or not 0 <= position <= len(self.intervals):
            raise ValueError("replay position outside path")
        if position >= len(self.intervals):
            return self.end_s
        index = int(position)
        start, end = self.intervals[index]
        return start + (position - index) * (end - start)

    def select(self, kind: str = "all", first: str = "", last: str = "") -> ReplayRange:
        if kind == "all":
            return ReplayRange(kind, "", "", self.start_s, self.end_s)
        if kind == "time":
            start, end = float(first), float(last)
            if not (math.isfinite(start) and math.isfinite(end)
                    and self.start_s <= start <= end <= self.end_s):
                raise ValueError("selected time range is outside the path")
            return ReplayRange(kind, first, last, start, end)
        labels = self._labels(kind)
        if kind == "nc_line":
            left, right = _nc_indices(labels, first, last)
        else:
            left, right = _label_indices(labels, kind, first, last)
        return ReplayRange(kind, first, last, self.intervals[left][0],
                           self.intervals[right][1])

    def _labels(self, kind: str) -> tuple[str | int | None, ...]:
        if kind == "nc_line":
            locations = self.result.source.locations
            return tuple(part.nc_line if part.nc_line is not None else
                         locations[i].nc_line if i < len(locations) else None
                         for i, part in enumerate(self.result.segments))
        if kind not in {"operation", "layer"}:
            raise ValueError("unsupported replay range kind")
        locations = self.result.source.locations
        if len(locations) != len(self.result.segments):
            raise ValueError("source locations do not cover the path")
        field = "operation_id" if kind == "operation" else "layer_id"
        return tuple(getattr(location, field) for location in locations)


def _nc_indices(labels: tuple[str | int | None, ...], first: str,
                last: str) -> tuple[int, int]:
    low, high = int(first), int(last)
    indices = [i for i, value in enumerate(labels)
               if value is not None and low <= int(value) <= high]
    if low > high or not indices:
        raise ValueError("selected NC lines have no path segments")
    return indices[0], indices[-1]


def _label_indices(labels: tuple[str | int | None, ...], kind: str,
                   first: str, last: str) -> tuple[int, int]:
    left = next((i for i, value in enumerate(labels) if value == first), -1)
    right = next((i for i in range(len(labels) - 1, -1, -1)
                  if labels[i] == last), -1)
    if left < 0 or right < left:
        raise ValueError(f"selected {kind} range has no ordered path")
    return left, right


@dataclass(frozen=True, slots=True)
class FramePlan:
    selected: ReplayRange
    speed: float
    fps: int
    width: int
    height: int
    count: int

    @classmethod
    def create(cls, selected: ReplayRange, *, speed: float = 1.0,
               fps: int = 30, width: int = 1280, height: int = 720,
               max_frames: int = 100_000) -> FramePlan:
        if not math.isfinite(speed) or not 0 < speed <= 1000:
            raise ValueError("playback speed must be positive and at most 1000")
        if not 1 <= fps <= 120 or not 64 <= width <= 8192 or not 64 <= height <= 8192:
            raise ValueError("frame rate or size is outside supported limits")
        duration = selected.end_s - selected.start_s
        count = math.ceil(duration * fps / speed - 1e-12) + 1
        if count > max_frames:
            raise ValueError(f"frame plan exceeds {max_frames} frames")
        return cls(selected, speed, fps, width, height, count)

    def sample(self, index: int, timeline: ReplayTimeline) -> FrameSample:
        if not 0 <= index < self.count:
            raise IndexError("frame index outside plan")
        source_time = min(self.selected.end_s,
                          self.selected.start_s + index * self.speed / self.fps)
        if index == self.count - 1:
            source_time = self.selected.end_s
        return FrameSample(index, source_time, index / self.fps,
                           timeline.position_at(source_time))
