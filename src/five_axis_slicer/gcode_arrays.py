"""Dense NumPy codec for preview segments and timeline steps."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import numpy as np

from .manufacturing.preview_kinematics import (
    AC_INVERSE_TRANSFORM,
    MACHINE_COORDINATE_TRANSFORM,
)

if TYPE_CHECKING:
    from .gcode_preview import (
        GCodePathSegment,
        GCodeTimelineArrays,
        GCodeTimelineStep,
    )


def _build_role_move_chunks(
    segments: list[GCodePathSegment],
) -> list[dict[str, Any]]:
    if not segments:
        return []
    chunks: list[dict[str, Any]] = []
    start = 0
    previous = _segment_key(segments[0])
    for index, segment in enumerate(segments[1:], start=1):
        current = _segment_key(segment)
        if current == previous:
            continue
        chunks.append(_role_move_chunk(start, index, previous))
        start, previous = index, current
    chunks.append(_role_move_chunk(start, len(segments), previous))
    return chunks


def _segment_key(segment: GCodePathSegment) -> tuple[int, str, str, str]:
    return (
        segment.layer,
        segment.move_type,
        segment.extrusion_role,
        segment.color_key(),
    )


def _role_move_chunk(start: int, end: int, key: tuple[int, str, str, str]) -> dict[str, Any]:
    layer, move_type, role, color_key = key
    return {
        "start": start,
        "end": end,
        "layer": layer,
        "move_type": move_type,
        "extrusion_role": role,
        "color_key": color_key,
    }


def _timeline_arrays_from_steps(
    steps: list[GCodeTimelineStep],
) -> GCodeTimelineArrays:
    from .gcode_preview import MOVE_CODES, ROLE_CODES, GCodeTimelineArrays

    return GCodeTimelineArrays(
        line_numbers=np.asarray([step.line_number for step in steps], dtype=np.int32),
        layers=np.asarray([step.layer for step in steps], dtype=np.int32),
        starts=_points_array([step.start for step in steps]),
        ends=_points_array([step.end for step in steps]),
        rotary_starts=_rotary_array([step.rotary_start for step in steps]),
        rotary_ends=_rotary_array([step.rotary_end for step in steps]),
        move_codes=np.asarray(
            [MOVE_CODES.get(step.move_type, MOVE_CODES["noop"]) for step in steps],
            dtype=np.uint8,
        ),
        role_codes=np.asarray(
            [ROLE_CODES.get(step.extrusion_role, ROLE_CODES["unknown"]) for step in steps],
            dtype=np.uint8,
        ),
        feedrates=np.asarray([_nan_if_none(step.feedrate) for step in steps], dtype=np.float32),
        delta_es=np.asarray([step.delta_e for step in steps], dtype=np.float32),
        widths=np.asarray([_nan_if_none(step.width) for step in steps], dtype=np.float32),
        heights=np.asarray([_nan_if_none(step.height) for step in steps], dtype=np.float32),
        machine_starts=_optional_points_array([step.machine_start for step in steps]),
        machine_ends=_optional_points_array([step.machine_end for step in steps]),
        flags=np.asarray([_timeline_flags(step) for step in steps], dtype=np.uint8),
        path_segment_indices=np.asarray(
            [-1 if step.path_segment_index is None else step.path_segment_index for step in steps],
            dtype=np.int32,
        ),
    )


def _timeline_arrays_from_npz(payload: Any) -> GCodeTimelineArrays:
    from .gcode_preview import GCodeTimelineArrays

    return GCodeTimelineArrays(
        line_numbers=np.asarray(payload["timeline_line_numbers"], dtype=np.int32),
        layers=np.asarray(payload["timeline_layers"], dtype=np.int32),
        starts=np.asarray(payload["timeline_starts"], dtype=np.float32),
        ends=np.asarray(payload["timeline_ends"], dtype=np.float32),
        rotary_starts=np.asarray(payload["timeline_rotary_starts"], dtype=np.float32),
        rotary_ends=np.asarray(payload["timeline_rotary_ends"], dtype=np.float32),
        move_codes=np.asarray(payload["timeline_move_codes"], dtype=np.uint8),
        role_codes=np.asarray(payload["timeline_role_codes"], dtype=np.uint8),
        feedrates=np.asarray(payload["timeline_feedrates"], dtype=np.float32),
        delta_es=np.asarray(payload["timeline_delta_es"], dtype=np.float32),
        widths=np.asarray(payload["timeline_widths"], dtype=np.float32),
        heights=np.asarray(payload["timeline_heights"], dtype=np.float32),
        machine_starts=np.asarray(payload["timeline_machine_starts"], dtype=np.float32),
        machine_ends=np.asarray(payload["timeline_machine_ends"], dtype=np.float32),
        flags=np.asarray(payload["timeline_flags"], dtype=np.uint8),
        path_segment_indices=np.asarray(payload["timeline_path_segment_indices"], dtype=np.int32),
    )


def _segment_npz_arrays(
    segments: list[GCodePathSegment],
) -> dict[str, np.ndarray]:
    from .gcode_preview import MOVE_CODES, ROLE_CODES

    return {
        "segment_step_indices": np.asarray(
            [segment.step_index for segment in segments], dtype=np.int32
        ),
        "segment_line_numbers": np.asarray(
            [segment.line_number for segment in segments], dtype=np.int32
        ),
        "segment_layers": np.asarray([segment.layer for segment in segments], dtype=np.int32),
        "segment_starts": _points_array([segment.start for segment in segments]),
        "segment_ends": _points_array([segment.end for segment in segments]),
        "segment_rotary_starts": _rotary_array([segment.rotary_start for segment in segments]),
        "segment_rotary_ends": _rotary_array([segment.rotary_end for segment in segments]),
        "segment_move_codes": np.asarray(
            [MOVE_CODES.get(segment.move_type, MOVE_CODES["noop"]) for segment in segments],
            dtype=np.uint8,
        ),
        "segment_role_codes": np.asarray(
            [ROLE_CODES.get(segment.extrusion_role, ROLE_CODES["unknown"]) for segment in segments],
            dtype=np.uint8,
        ),
        "segment_feedrates": np.asarray(
            [_nan_if_none(segment.feedrate) for segment in segments],
            dtype=np.float32,
        ),
        "segment_delta_es": np.asarray([segment.delta_e for segment in segments], dtype=np.float32),
        "segment_widths": np.asarray(
            [_nan_if_none(segment.width) for segment in segments], dtype=np.float32
        ),
        "segment_heights": np.asarray(
            [_nan_if_none(segment.height) for segment in segments], dtype=np.float32
        ),
        "segment_machine_starts": _optional_points_array(
            [segment.machine_start for segment in segments]
        ),
        "segment_machine_ends": _optional_points_array(
            [segment.machine_end for segment in segments]
        ),
        "segment_coordinate_flags": np.asarray(
            [
                1 if segment.coordinate_transform == AC_INVERSE_TRANSFORM else 0
                for segment in segments
            ],
            dtype=np.uint8,
        ),
    }


def _segments_from_npz(payload: Any) -> list[GCodePathSegment]:
    from .gcode_preview import GCodePathSegment

    step_indices = np.asarray(payload["segment_step_indices"], dtype=np.int32)
    line_numbers = np.asarray(payload["segment_line_numbers"], dtype=np.int32)
    layers = np.asarray(payload["segment_layers"], dtype=np.int32)
    starts = np.asarray(payload["segment_starts"], dtype=np.float32)
    ends = np.asarray(payload["segment_ends"], dtype=np.float32)
    rotary_starts = np.asarray(payload["segment_rotary_starts"], dtype=np.float32)
    rotary_ends = np.asarray(payload["segment_rotary_ends"], dtype=np.float32)
    move_codes = np.asarray(payload["segment_move_codes"], dtype=np.uint8)
    role_codes = np.asarray(payload["segment_role_codes"], dtype=np.uint8)
    feedrates = np.asarray(payload["segment_feedrates"], dtype=np.float32)
    delta_es = np.asarray(payload["segment_delta_es"], dtype=np.float32)
    widths = np.asarray(payload["segment_widths"], dtype=np.float32)
    heights = np.asarray(payload["segment_heights"], dtype=np.float32)
    machine_starts = np.asarray(payload["segment_machine_starts"], dtype=np.float32)
    machine_ends = np.asarray(payload["segment_machine_ends"], dtype=np.float32)
    coordinate_flags = np.asarray(payload["segment_coordinate_flags"], dtype=np.uint8)
    return [
        GCodePathSegment(
            step_index=int(step_indices[index]),
            line_number=int(line_numbers[index]),
            layer=int(layers[index]),
            start=_tuple3(starts[index]),
            end=_tuple3(ends[index]),
            rotary_start=_rotary_row_to_dict(rotary_starts[index]),
            rotary_end=_rotary_row_to_dict(rotary_ends[index]),
            move_type=_move_from_code(int(move_codes[index])),
            extrusion_role=_role_from_code(int(role_codes[index])),
            feedrate=_none_if_nan(float(feedrates[index])),
            delta_e=float(delta_es[index]),
            width=_none_if_nan(float(widths[index])),
            height=_none_if_nan(float(heights[index])),
            machine_start=_tuple3_or_none(machine_starts[index]),
            machine_end=_tuple3_or_none(machine_ends[index]),
            coordinate_transform=(
                AC_INVERSE_TRANSFORM
                if int(coordinate_flags[index]) == 1
                else MACHINE_COORDINATE_TRANSFORM
            ),
        )
        for index in range(len(line_numbers))
    ]


def _timeline_flags(step: GCodeTimelineStep) -> int:
    from .gcode_preview import (
        TIMELINE_FLAG_AC_TRANSFORM,
        TIMELINE_FLAG_HAS_SPATIAL_AXIS,
        TIMELINE_FLAG_HAS_SPATIAL_LENGTH,
    )

    flags = TIMELINE_FLAG_HAS_SPATIAL_AXIS if step.has_spatial_axis else 0
    if step.has_spatial_length:
        flags |= TIMELINE_FLAG_HAS_SPATIAL_LENGTH
    if step.coordinate_transform == AC_INVERSE_TRANSFORM:
        flags |= TIMELINE_FLAG_AC_TRANSFORM
    return flags


def _points_array(points: list[tuple[float, float, float]]) -> np.ndarray:
    if not points:
        return np.empty((0, 3), dtype=np.float32)
    return np.asarray(points, dtype=np.float32)


def _optional_points_array(
    points: list[tuple[float, float, float] | None],
) -> np.ndarray:
    if not points:
        return np.empty((0, 3), dtype=np.float32)
    return np.asarray(
        [point if point is not None else (np.nan, np.nan, np.nan) for point in points],
        dtype=np.float32,
    )


def _rotary_array(rotaries: list[dict[str, float]]) -> np.ndarray:
    from .gcode_preview import ROTARY_AXES

    if not rotaries:
        return np.empty((0, len(ROTARY_AXES)), dtype=np.float32)
    return np.asarray(
        [[values.get(axis, 0.0) for axis in ROTARY_AXES] for values in rotaries],
        dtype=np.float32,
    )


def _wrap_near(angle: float, target: float) -> float:
    """Shift *angle* by a multiple of 2*pi to lie closest to *target*."""
    diff = (angle - target + math.pi) % (2.0 * math.pi) - math.pi
    return target + diff


def _pick_ac_pair(
    candidates: tuple[tuple[float, float], ...],
    prev_a: float,
    prev_c: float,
    a_bounds: tuple[float, float],
    c_bounds: tuple[float, float] | None,
) -> tuple[float, float]:
    """Choose the lowest-cost mathematically exact ``(A, C)`` honoring optional joint bounds."""
    a_lo, a_hi = a_bounds
    best: tuple[float, float] | None = None
    best_cost = float("inf")
    for cand_a, base_c in candidates:
        if not (a_lo - 1.0e-9 <= cand_a <= a_hi + 1.0e-9):
            continue
        cand_cs: tuple[float, ...]
        if c_bounds is None:
            cand_cs = (_wrap_near(base_c, prev_c),)
        else:
            c_lo, c_hi = c_bounds
            k0 = round((prev_c - base_c) / (2.0 * math.pi))
            cand_cs = tuple(
                c
                for k in (k0 - 2, k0 - 1, k0, k0 + 1, k0 + 2)
                if c_lo - 1.0e-9 <= (c := base_c + 2.0 * math.pi * k) <= c_hi + 1.0e-9
            )
        for cand_c in cand_cs:
            cost = abs(cand_a - prev_a) + 0.35 * abs(cand_c - prev_c)
            if c_bounds is not None:
                cost += 0.02 * abs(cand_c)
            if cost < best_cost:
                best_cost = cost
                best = (cand_a, cand_c)
    if best is not None:
        return best
    # Fallback: preserve exact nozzle orientation so Step 5 flags the out-of-range step.
    fallback = min(
        ((ca, _wrap_near(bc, prev_c)) for ca, bc in candidates),
        key=lambda p: (
            0 if (a_lo - 1.0e-9 <= p[0] <= a_hi + 1.0e-9) else 1,
            abs(p[0] - prev_a) + 0.35 * abs(p[1] - prev_c),
        ),
    )
    return fallback


def _solve_ac_sequence(
    axes: np.ndarray,
    *,
    a_limits_deg: tuple[float, float] = (-105.0, 105.0),
    c_limits_deg: tuple[float, float] | None = (-360.0, 360.0),
) -> tuple[np.ndarray, np.ndarray]:
    """Solve continuous XYZAC (A, C) degrees matching ``fixed_machine_nozzle_axis = (0, 0, -1)``.

    Satisfies ``Rx(A) @ Rz(C) @ q == (0, 0, -1)`` for every unit nozzle axis ``q`` while
    keeping ``C`` inside ``c_limits_deg`` whenever a 2*pi-equivalent branch is feasible.
    """
    n = int(axes.shape[0])
    arr = axes.astype(np.float64, copy=False)
    norms = np.linalg.norm(arr, axis=1)
    safe = np.where(norms > 1.0e-12, norms, 1.0)
    qx, qy = arr[:, 0] / safe, arr[:, 1] / safe
    qz = np.clip(arr[:, 2] / safe, -1.0, 1.0)
    xy = np.hypot(qx, qy)
    a_bounds = (math.radians(a_limits_deg[0]), math.radians(a_limits_deg[1]))
    c_bounds = (
        None
        if c_limits_deg is None
        else (math.radians(c_limits_deg[0]), math.radians(c_limits_deg[1]))
    )
    a_out = np.zeros(n, dtype=np.float64)
    c_out = np.zeros(n, dtype=np.float64)
    prev_a = prev_c = 0.0
    for i in range(n):
        if norms[i] <= 1.0e-12 or xy[i] <= 1.0e-5:
            prev_a = 0.0 if qz[i] <= 0.0 else math.pi
            a_out[i], c_out[i] = prev_a, prev_c
            continue
        alpha = math.acos(float(-qz[i]))
        candidates = (
            (alpha, math.atan2(float(-qx[i]), float(-qy[i]))),
            (-alpha, math.atan2(float(qx[i]), float(qy[i]))),
        )
        prev_a, prev_c = _pick_ac_pair(candidates, prev_a, prev_c, a_bounds, c_bounds)
        a_out[i], c_out[i] = prev_a, prev_c
    return np.rad2deg(a_out).astype(np.float32), np.rad2deg(c_out).astype(np.float32)


def rotary_arrays_from_nozzle_axes(
    axes_prev: np.ndarray,
    axes_curr: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Build 6-column XYZAC rotary arrays (A, B, C, U, V, W) from unit nozzle axes."""
    from .gcode_preview import ROTARY_AXES

    n = int(axes_curr.shape[0])
    ncols = len(ROTARY_AXES)
    rot_s = np.zeros((n, ncols), dtype=np.float32)
    rot_e = np.zeros((n, ncols), dtype=np.float32)
    if n == 0:
        return rot_s, rot_e
    has_tilt_or_inv = (
        bool(np.any((axes_curr[:, 0] ** 2 + axes_curr[:, 1] ** 2) > 1.0e-8))
        or bool(np.any((axes_prev[:, 0] ** 2 + axes_prev[:, 1] ** 2) > 1.0e-8))
        or bool(np.any(axes_curr[:, 2] > 1.0e-6))
        or bool(np.any(axes_prev[:, 2] > 1.0e-6))
    )
    if not has_tilt_or_inv:
        return rot_s, rot_e

    a_s, c_s = _solve_ac_sequence(axes_prev)
    a_e, c_e = _solve_ac_sequence(axes_curr)
    rot_s[:, 0] = a_s
    rot_s[:, 2] = c_s
    rot_e[:, 0] = a_e
    rot_e[:, 2] = c_e
    return rot_s, rot_e


def _pack_generated_step_attributes(
    raw_points: Any,
    n_seg: int,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    dict[str, int],
    dict[str, int],
]:
    from collections import Counter

    from .gcode_preview import MOVE_CODES, ROLE_CODES
    from .manufacturing.toolpath import _PREVIEW_EXTRUSION_ROLES, _PREVIEW_MOVE_TYPES

    layers = np.empty(n_seg, dtype=np.int32)
    move_codes = np.empty(n_seg, dtype=np.uint8)
    role_codes = np.empty(n_seg, dtype=np.uint8)
    feedrates = np.empty(n_seg, dtype=np.float32)
    delta_es = np.empty(n_seg, dtype=np.float32)
    widths = np.empty(n_seg, dtype=np.float32)
    heights = np.empty(n_seg, dtype=np.float32)
    layer_map: dict[str, int] = {}
    move_counts: Counter[str] = Counter()
    role_counts: Counter[str] = Counter()
    default_mv, default_rl = MOVE_CODES["noop"], ROLE_CODES["unknown"]
    for i in range(n_seg):
        cur = raw_points[i + 1]
        layers[i] = layer_map.setdefault(cur.layer_id, len(layer_map))
        mv = _PREVIEW_MOVE_TYPES[cur.point_type]
        rl = _PREVIEW_EXTRUSION_ROLES[cur.extrusion_role]
        move_codes[i] = MOVE_CODES.get(mv, default_mv)
        role_codes[i] = ROLE_CODES.get(rl, default_rl)
        move_counts[mv] += 1
        role_counts[rl] += 1
        feedrates[i] = np.nan if cur.feedrate_mm_min is None else float(cur.feedrate_mm_min)
        delta_es[i] = float(cur.material_volume_mm3)
        widths[i] = np.nan if cur.bead_width_mm is None else float(cur.bead_width_mm)
        heights[i] = np.nan if cur.layer_height_mm is None else float(cur.layer_height_mm)
    return (
        layers,
        move_codes,
        role_codes,
        feedrates,
        delta_es,
        widths,
        heights,
        dict(move_counts),
        dict(role_counts),
    )


def _extract_toolpath_pos_axes(
    raw_points: Any,
    source_from_build: Any | None,
) -> tuple[np.ndarray, np.ndarray]:
    n_pts = len(raw_points)
    pos = np.empty((n_pts, 3), dtype=np.float32)
    nax = np.empty((n_pts, 3), dtype=np.float32)
    for i, pt in enumerate(raw_points):
        pos[i] = pt.position
        nax[i] = pt.nozzle_axis
    if source_from_build is not None:
        mat = np.asarray(source_from_build.matrix, dtype=np.float64)
        pos[:, :] = (pos.astype(np.float64) @ mat[:3, :3].T + mat[:3, 3]).astype(np.float32)
        nax[:, :] = (nax.astype(np.float64) @ mat[:3, :3].T).astype(np.float32)
    return pos, nax


def _build_generated_timeline_arrays(
    raw_points: Any,
    pos: np.ndarray,
    nax: np.ndarray,
) -> tuple[Any, bool, dict[str, int], dict[str, int]]:
    from .gcode_preview import (
        TIMELINE_FLAG_HAS_SPATIAL_AXIS,
        TIMELINE_FLAG_HAS_SPATIAL_LENGTH,
        GCodeTimelineArrays,
    )

    n_seg = len(raw_points) - 1
    starts, ends = pos[:-1], pos[1:]
    d = ends - starts
    has_spatial = (d[:, 0] * d[:, 0] + d[:, 1] * d[:, 1] + d[:, 2] * d[:, 2]) > 1.0e-12
    rot_s, rot_e = rotary_arrays_from_nozzle_axes(nax[:-1], nax[1:])
    has_rot = bool(np.any(np.abs(rot_e[:, 0]) > 1.0e-3) or np.any(np.abs(rot_s[:, 0]) > 1.0e-3))
    layers, mv_c, rl_c, feeds, des, widths, heights, mv_cnt, rl_cnt = (
        _pack_generated_step_attributes(raw_points, n_seg)
    )
    spatial_bits = np.uint8(TIMELINE_FLAG_HAS_SPATIAL_AXIS | TIMELINE_FLAG_HAS_SPATIAL_LENGTH)
    flags = np.where(has_spatial, spatial_bits, np.uint8(TIMELINE_FLAG_HAS_SPATIAL_AXIS))
    nan3 = np.full((n_seg, 3), np.nan, dtype=np.float32)
    arrays = GCodeTimelineArrays(
        line_numbers=np.zeros(n_seg, dtype=np.int32),
        layers=layers,
        starts=starts,
        ends=ends,
        rotary_starts=rot_s,
        rotary_ends=rot_e,
        move_codes=mv_c,
        role_codes=rl_c,
        feedrates=feeds,
        delta_es=des,
        widths=widths,
        heights=heights,
        machine_starts=nan3,
        machine_ends=nan3,
        flags=flags,
        path_segment_indices=np.arange(n_seg, dtype=np.int32),
    )
    return arrays, has_rot, mv_cnt, rl_cnt


def fast_preview_from_generated_toolpath(
    toolpath: Any,
    source_from_build: Any | None = None,
) -> Any:
    """Compact NumPy GCodePreview fast-path for large generated toolpaths (>2,000 points)."""
    from pathlib import Path

    from .gcode_preview import GCodePreview

    raw_points = getattr(toolpath, "points", ())
    n_seg = len(raw_points) - 1
    pos, nax = _extract_toolpath_pos_axes(raw_points, source_from_build)
    arrays, has_rot, mv_cnt, rl_cnt = _build_generated_timeline_arrays(raw_points, pos, nax)
    layers = arrays.layers
    pmin, pmax = pos.min(axis=0), pos.max(axis=0)
    bounds = (
        (float(pmin[0]), float(pmin[1]), float(pmin[2])),
        (float(pmax[0]), float(pmax[1]), float(pmax[2])),
    )
    coord = "source" if source_from_build is not None else toolpath.coordinate_frame
    return GCodePreview(
        source_path=Path(f"<generated:{toolpath.operation_id}>"),
        segments=[],
        total_segment_count=n_seg,
        layer_min=int(layers.min()) if n_seg else 0,
        layer_max=int(layers.max()) if n_seg else -1,
        bounds=bounds,
        move_counts=mv_cnt,
        role_counts=rl_cnt,
        rotary_axes=["A", "C"] if has_rot else [],
        coordinate_transform=coord,
        timeline_arrays=arrays,
    )


def _rotary_row_to_dict(row: np.ndarray) -> dict[str, float]:
    from .gcode_preview import ROTARY_AXES

    limit = min(len(ROTARY_AXES), int(len(row)))
    out: dict[str, float] = {}
    for index in range(limit):
        val = float(row[index])
        if math.isfinite(val) and abs(val) > 1.0e-9:
            out[ROTARY_AXES[index]] = val
    return out


def _tuple3(row: np.ndarray) -> tuple[float, float, float]:
    return (float(row[0]), float(row[1]), float(row[2]))


def _tuple3_or_none(row: np.ndarray) -> tuple[float, float, float] | None:
    if np.isnan(row).all():
        return None
    return _tuple3(row)


def _none_if_nan(value: float) -> float | None:
    return None if np.isnan(value) else value


def _nan_if_none(value: float | None) -> float:
    return np.nan if value is None else float(value)


def _index_or_none(value: int) -> int | None:
    return None if value < 0 else value


def _move_from_code(code: int) -> str:
    from .gcode_preview import MOVE_NAMES

    return MOVE_NAMES[code] if 0 <= code < len(MOVE_NAMES) else "noop"


def _role_from_code(code: int) -> str:
    from .gcode_preview import ROLE_NAMES

    return ROLE_NAMES[code] if 0 <= code < len(ROLE_NAMES) else "unknown"
