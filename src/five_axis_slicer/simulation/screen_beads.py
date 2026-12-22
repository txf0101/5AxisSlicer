"""Compact per-bead enclosing and support data for vectorised screens.

Rows are derived from immutable bead instances (keyed by object identity with a
retained reference) in a growable contiguous array and reused across substeps.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

import numpy as np

from .bead_geometry import BeadSweep
from .material import DepositedBead
from .rounded_volume import volume_width_correction

ROW = 49
COVER = np.array([-0.75, -0.25, 0.25, 0.75])


@dataclass(frozen=True, slots=True)
class BeadArrays:
    rows: np.ndarray

    @property
    def centre(self) -> np.ndarray:
        return self.rows[:, 0:3]

    @property
    def radius(self) -> np.ndarray:
        return self.rows[:, 3]

    @property
    def approximation(self) -> np.ndarray:
        return self.rows[:, 4]

    @property
    def sweep(self) -> np.ndarray:
        return self.rows[:, 5] > 0.5

    def cover(self, index: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Four spheres per bead whose union contains its capsule enclosure."""
        rows = self.rows[index]
        centres = rows[:, None, 0:3] + COVER[None, :, None] * rows[:, None, 43:46]
        owner = np.repeat(np.arange(len(index)), len(COVER))
        return centres.reshape(-1, 3), np.repeat(rows[:, 46], len(COVER)), owner

    def top(self, tool_from_link: np.ndarray) -> np.ndarray:
        """Upper support along the tool axis, as process_contact computes it."""
        d, t = tool_from_link[2, :3], float(tool_from_link[2, 3])
        r = self.rows
        box = (r[:, 0:3] @ d + t + np.abs(r[:, 6:9] @ d) * r[:, 15]
               + np.abs(r[:, 9:12] @ d) * r[:, 16] + np.abs(r[:, 12:15] @ d) * r[:, 17])
        supports = []
        for c, lat, n, flat, half in ((18, 24, 30, 36, 38), (21, 27, 33, 37, 39)):
            side, thickness = r[:, lat:lat + 3] @ d, r[:, n:n + 3] @ d
            supports.append(r[:, c:c + 3] @ d + np.abs(side) * r[:, flat]
                            + r[:, half] * np.hypot(side, thickness))
        lo, hi = r[:, 40], r[:, 41]
        support = np.maximum((1 - lo) * supports[0] + lo * supports[1],
                             (1 - hi) * supports[0] + hi * supports[1])
        swept = t + support + r[:, 42]
        return np.where(self.sweep, swept, box)

    def projection_bounds(self, index: np.ndarray,
                          directions_link: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Conservative [min, max] projection of the mesh proxy along unit link axes."""
        r = self.rows[index]
        d = directions_link
        is_sweep = r[:, 5] > 0.5
        c_dot = np.einsum("ni,ni->n", r[:, 0:3], d)
        ext_box = (np.abs(np.einsum("ni,ni->n", r[:, 6:9], d)) * r[:, 15]
                   + np.abs(np.einsum("ni,ni->n", r[:, 9:12], d)) * r[:, 16]
                   + np.abs(np.einsum("ni,ni->n", r[:, 12:15], d)) * r[:, 17])
        low_s, high_s = [], []
        for c, lat, n, flat, half in ((18, 24, 30, 47, 38), (21, 27, 33, 48, 39)):
            cd = np.einsum("ni,ni->n", r[:, c:c + 3], d)
            side = np.einsum("ni,ni->n", r[:, lat:lat + 3], d)
            thick = np.einsum("ni,ni->n", r[:, n:n + 3], d)
            ext = np.abs(side) * r[:, flat] + r[:, half] * np.hypot(side, thick)
            low_s.append(cd - ext)
            high_s.append(cd + ext)
        lo, hi = r[:, 40], r[:, 41]
        low_sw = np.minimum((1 - lo) * low_s[0] + lo * low_s[1],
                            (1 - hi) * low_s[0] + hi * low_s[1])
        high_sw = np.maximum((1 - lo) * high_s[0] + lo * high_s[1],
                             (1 - hi) * high_s[0] + hi * high_s[1])
        return (np.where(is_sweep, low_sw, c_dot - ext_box) - 1e-9,
                np.where(is_sweep, high_sw, c_dot + ext_box) + 1e-9)


class BeadTable:
    def __init__(self, limit: int = 1_000_000) -> None:
        self.limit = limit
        self._slots: dict[int, tuple[DepositedBead, int]] = {}
        self._sweeps: dict[int, tuple[BeadSweep, tuple[float, ...]]] = {}
        self._buffer = np.empty((2048, ROW), dtype=float)
        self._count = 0

    def _reset(self) -> None:
        self._slots.clear()
        self._sweeps.clear()
        self._count = 0

    def _append_slot(self, bead: DepositedBead, row: tuple[float, ...]) -> int:
        if self._count >= len(self._buffer):
            grown = np.empty((max(len(self._buffer) * 2, 2048), ROW), dtype=float)
            grown[:self._count] = self._buffer[:self._count]
            self._buffer = grown
        slot = self._count
        self._buffer[slot] = row
        self._count += 1
        self._slots[id(bead)] = (bead, slot)
        return slot

    def arrays(self, beads: Sequence[DepositedBead]) -> BeadArrays | None:
        if self._count > self.limit:
            self._reset()
        slots: list[int] = []
        lookup = self._slots
        for bead in beads:
            entry = lookup.get(id(bead))
            if entry is not None and entry[0] is bead:
                slots.append(entry[1])
                continue
            row = self._row(bead)
            if row is None:
                return None
            slots.append(self._append_slot(bead, row))
        if not slots:
            return BeadArrays(np.empty((0, ROW), dtype=float))
        return BeadArrays(self._buffer[np.asarray(slots, dtype=np.intp)])

    def _row(self, bead: DepositedBead) -> tuple[float, ...] | None:
        if bead.sweep is None:
            try:
                frame = bead.T_link_from_bead()
            except (ValueError, ZeroDivisionError, OverflowError):
                return None
            return _box_row(bead, tuple(frame.translation), frame.rotation)
        if not _valid_bead_frame(bead):
            return None
        data = self._sweep(bead.sweep)
        if data is None:
            return None
        a, b = bead.start_link_mm, bead.end_link_mm
        centre = ((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5, (a[2] + b[2]) * 0.5)
        return _sweep_row(bead, centre, data)

    def _sweep(self, sweep: BeadSweep) -> tuple[float, ...] | None:
        cached = self._sweeps.get(id(sweep))
        if cached is not None and cached[0] is sweep:
            return cached[1]
        try:
            data = _sweep_terms(sweep)
        except (ValueError, ZeroDivisionError, OverflowError, FloatingPointError):
            return None
        self._sweeps[id(sweep)] = (sweep, data)
        return data


def _box_row(bead: DepositedBead, centre: tuple[float, ...],
             rotation: tuple[tuple[float, ...], ...]) -> tuple[float, ...]:
    length = max(math.dist(bead.start_link_mm, bead.end_link_mm), 1e-6)
    half = (length / 2, bead.width_mm / 2, bead.height_mm / 2)
    radius = math.sqrt(sum(v * v for v in half)) * (1 + 1e-12) + 1e-12
    axes = tuple(rotation[i][j] for j in range(3) for i in range(3))
    approx = (max(bead.width_mm, bead.height_mm) / 2) * (1 + 1e-12) + 1e-12
    axis = tuple(rotation[i][0] * half[0] for i in range(3))
    sub = (math.hypot(half[1], half[2]) + half[0] / 4) * (1 + 1e-12) + 1e-12
    return (*centre, radius, approx, 0.0, *axes, *half, *(0.0,) * 25, *axis, sub, 0.0, 0.0)


def _sweep_row(bead: DepositedBead, centre: tuple[float, ...],
               data: tuple[float, ...]) -> tuple[float, ...]:
    section, length, error, mf0, mf1, terms = data[0], data[1], data[2], data[3], data[4], data[5:]
    scale = (bead.u_end - bead.u_start) / 2
    radius = (section + length * scale) * (1 + 1e-12) + 1e-9
    approx = (error + bead.curve_error_mm) * (1 + 1e-12) + 1e-9
    axis = tuple((terms[3 + i] - terms[i]) * scale for i in range(3))
    sub = (section + math.sqrt(sum(v * v for v in axis)) / 4) * (1 + 1e-12) + 1e-9
    return (*centre, radius, approx, 1.0, *(0.0,) * 12, *terms,
            bead.u_start, bead.u_end, bead.curve_error_mm, *axis, sub, mf0, mf1)


def _valid_bead_frame(bead: DepositedBead) -> bool:
    a, b = bead.start_link_mm, bead.end_link_mm
    vx, vy, vz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    norm = math.sqrt(vx * vx + vy * vy + vz * vz)
    x_axis = (vx / norm, vy / norm, vz / norm) if norm > 1e-12 else (1.0, 0.0, 0.0)
    ref = (0.0, 0.0, 1.0) if abs(x_axis[2]) < 0.9 else (0.0, 1.0, 0.0)
    if bead.normal_link is not None:
        ref = bead.normal_link
        if norm <= 1e-12:
            ref_norm = math.sqrt(ref[0] * ref[0] + ref[1] * ref[1] + ref[2] * ref[2])
            x_axis = (1.0, 0.0, 0.0) if abs(ref[0]) < 0.9 * ref_norm else (0.0, 1.0, 0.0)
    cx, cy, cz = _cross3(ref, x_axis)
    return math.sqrt(cx * cx + cy * cy + cz * cz) >= 1e-12


def _unit3(v: tuple[float, float, float]) -> tuple[float, float, float]:
    norm = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if not math.isfinite(norm) or norm < 1e-10:
        raise ValueError("degenerate sweep direction")
    return (v[0] / norm, v[1] / norm, v[2] / norm)


def _cross3(
    a: tuple[float, float, float], b: tuple[float, float, float]
) -> tuple[float, float, float]:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _edge_change_bound(
    l0: tuple[float, float, float], n0: tuple[float, float, float],
    l1: tuple[float, float, float], n1: tuple[float, float, float],
    f0: float, f1: float, r0: float, r1: float, arc_segments: int,
) -> float:
    fx, fy, fz = f1 * l1[0] - f0 * l0[0], f1 * l1[1] - f0 * l0[1], f1 * l1[2] - f0 * l0[2]
    flat_edge = 2.0 * math.sqrt(fx * fx + fy * fy + fz * fz)
    ux, uy, uz = r1 * l1[0] - r0 * l0[0], r1 * l1[1] - r0 * l0[1], r1 * l1[2] - r0 * l0[2]
    vx, vy, vz = r1 * n1[0] - r0 * n0[0], r1 * n1[1] - r0 * n0[1], r1 * n1[2] - r0 * n0[2]
    uu = ux * ux + uy * uy + uz * uz
    vv = vx * vx + vy * vy + vz * vz
    uv = ux * vx + uy * vy + uz * vz
    disc = math.sqrt(max(0.0, (uu - vv) * (uu - vv) + 4.0 * uv * uv))
    chord = 2.0 * math.sin(math.pi / (2.0 * arc_segments))
    arc_edge = chord * math.sqrt(max(0.0, 0.5 * (uu + vv + disc)))
    return max(flat_edge, arc_edge) + 1e-12


def _sweep_terms(sweep: BeadSweep) -> tuple[float, ...]:
    start, end = sweep.start_mm, sweep.end_mm
    dx, dy, dz = end[0] - start[0], end[1] - start[1], end[2] - start[2]
    seg_len = math.sqrt(dx * dx + dy * dy + dz * dz)
    if not math.isfinite(seg_len) or seg_len < 1e-10:
        raise ValueError("degenerate sweep direction")
    tangent = (dx / seg_len, dy / seg_len, dz / seg_len)
    nominal = nominal_adjustment(sweep)
    correction = max(sweep.width_adjust_mm, nominal)
    w0, w1 = sweep.start_width_mm, sweep.end_width_mm
    h0, h1 = sweep.start_height_mm, sweep.end_height_mm
    n0, n1 = _unit3(sweep.start_normal), _unit3(sweep.end_normal)
    l0, l1 = _unit3(_cross3(n0, tangent)), _unit3(_cross3(n1, tangent))
    f0_mesh = (w0 + sweep.width_adjust_mm - h0) * 0.5
    f1_mesh = (w1 + sweep.width_adjust_mm - h1) * 0.5
    r0, r1 = h0 * 0.5, h1 * 0.5
    section = max(abs(f0_mesh) + r0, abs(f1_mesh) + r1)
    mf0, mf1 = max(0.0, f0_mesh) + 1e-9, max(0.0, f1_mesh) + 1e-9
    error = max(h0, h1) * 0.5 * (1.0 - math.cos(math.pi / (2.0 * sweep.arc_segments)))
    error += _edge_change_bound(l0, n0, l1, n1, f0_mesh, f1_mesh, r0, r1, sweep.arc_segments) * 0.25
    error += abs(sweep.width_adjust_mm - nominal) * 0.5
    terms = (*start, *end, *l0, *l1, *n0, *n1,
             (w0 + correction - h0) * 0.5, (w1 + correction - h1) * 0.5, r0, r1)
    values = (section, seg_len, error, mf0, mf1, *map(float, terms))
    if not all(math.isfinite(v) for v in values):
        raise ValueError("nonfinite sweep terms")
    return values


def nominal_adjustment(sweep: BeadSweep) -> float:
    """Exact nominal width adjustment with conservative feasibility guard."""
    vector = (sweep.end_mm[0] - sweep.start_mm[0],
              sweep.end_mm[1] - sweep.start_mm[1],
              sweep.end_mm[2] - sweep.start_mm[2])
    widths = (sweep.start_width_mm, sweep.end_width_mm)
    heights = (sweep.start_height_mm, sweep.end_height_mm)
    normals = (sweep.start_normal, sweep.end_normal)
    target = sweep.volume() if sweep.nominal_material_mm3 is None else sweep.nominal_material_mm3
    correction = volume_width_correction(vector, widths, heights, normals, target)
    minimum = max(heights[i] - widths[i] for i in range(2))
    if correction < minimum - 1e-10 + 1e-7:
        raise ValueError("nominal correction near its feasibility limit")
    return correction
