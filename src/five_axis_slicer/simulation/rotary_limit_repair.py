"""Closed-loop rotary limit diagnosis and repair for 5-axis previews and G-code.

Supports three physically valid remedies without losing workpiece contact:
1. Seamless initial C-zero offset shift (0 seams, 0 retractions) when span fits.
2. Safe retract-lift-unwind (travel-first, mid-extrusion fallback) with smooth 20° steps.
3. TCP-preserving soft A/B tilt clamping (recomputing machine XYZ in Own-AC / BC G-code).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..gcode_preview import (
    DEFAULT_BEAD_WIDTH,
    DEFAULT_LAYER_HEIGHT,
    MOVE_CODES,
    ROLE_NAMES,
    GCodePreview,
    GCodeTimelineArrays,
)
from ..manufacturing.preset_catalog import machine_c_limits_deg, machine_summary_tuple

_WORD_RE = re.compile(r"([A-Z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
_TOOL_LEN_RE = re.compile(r";\s*TOOL_LENGTH_MM\s+([+-]?(?:\d+(?:\.\d*)?|\.\d+))", re.IGNORECASE)
_ARCH_RE = re.compile(r";\s*MACHINE_ARCHITECTURE\s+(\S+)", re.IGNORECASE)
_MOVE_NAMES = {code: name for name, code in MOVE_CODES.items()}
_UNWIND_STEP_DEG = 20.0


@dataclass(frozen=True, slots=True)
class RotaryLimitDiagnosis:
    """Actionable rotary limit summary for the active trajectory and machine."""

    tilt_axis: str
    tilt_limits_deg: tuple[float, float]
    c_limits_deg: tuple[float, float] | None
    tilt_range_deg: tuple[float, float]
    c_range_deg: tuple[float, float]
    tilt_exceed_count: int
    max_tilt_overshoot_deg: float
    c_exceed_count: int
    can_shift_c_zero: bool
    recommended_c_shift_deg: float
    needs_c_unwind: bool
    unwind_feasible: bool
    can_clamp_tilt: bool


@dataclass(frozen=True, slots=True)
class RepairOutcome:
    """Result of applying one closed-loop rotary limit repair."""

    kind: str
    preview: GCodePreview
    gcode_text: str
    unwind_count: int = 0
    travel_unwind_count: int = 0
    mid_extrude_unwind_count: int = 0
    shift_deg: float = 0.0
    clamped_steps: int = 0
    max_clamped_delta_deg: float = 0.0


@dataclass(slots=True)
class _RawArrays:
    starts: np.ndarray
    ends: np.ndarray
    rot_s: np.ndarray
    rot_e: np.ndarray
    lines: np.ndarray
    layers: np.ndarray
    moves: np.ndarray
    roles: np.ndarray
    feeds: np.ndarray
    delta_es: np.ndarray
    widths: np.ndarray
    heights: np.ndarray
    mach_s: np.ndarray
    mach_e: np.ndarray
    flags: np.ndarray
    seg_idx: np.ndarray


def _seq_rotary_matrices(seq: Any) -> tuple[np.ndarray, np.ndarray]:
    n = len(seq)
    axes = ("A", "B", "C", "U", "V", "W")
    rs = np.zeros((n, 6), dtype=np.float32)
    re_ = np.zeros((n, 6), dtype=np.float32)
    for i, s in enumerate(seq):
        for c, ax in enumerate(axes):
            rs[i, c] = float(s.rotary_start.get(ax, 0.0))
            re_[i, c] = float(s.rotary_end.get(ax, 0.0))
    return rs, re_


def _extract_raw_from_sequence(seq: Any) -> _RawArrays:
    n = len(seq)
    rs, re_ = _seq_rotary_matrices(seq)
    role_map = {name: idx for idx, name in enumerate(ROLE_NAMES)}
    starts = np.empty((n, 3), dtype=np.float32)
    ends = np.empty((n, 3), dtype=np.float32)
    lines = np.empty(n, dtype=np.int32)
    layers = np.empty(n, dtype=np.int32)
    moves = np.empty(n, dtype=np.uint8)
    roles = np.empty(n, dtype=np.uint8)
    feeds = np.empty(n, dtype=np.float32)
    delta_es = np.empty(n, dtype=np.float32)
    widths = np.empty(n, dtype=np.float32)
    heights = np.empty(n, dtype=np.float32)
    for i, s in enumerate(seq):
        starts[i] = s.start
        ends[i] = s.end
        lines[i] = int(s.line_number)
        layers[i] = int(s.layer)
        moves[i] = MOVE_CODES.get(s.move_type, 0)
        roles[i] = role_map.get(s.extrusion_role, 0)
        feeds[i] = float(s.feedrate or 1800.0)
        delta_es[i] = float(s.delta_e)
        widths[i] = float(s.width or DEFAULT_BEAD_WIDTH)
        heights[i] = float(s.height or DEFAULT_LAYER_HEIGHT)
    nan3 = np.full((n, 3), np.nan, dtype=np.float32)
    return _RawArrays(
        starts, ends, rs, re_, lines, layers, moves, roles,
        feeds, delta_es, widths, heights, nan3.copy(), nan3.copy(),
        np.zeros(n, dtype=np.uint8), np.arange(n, dtype=np.int32),
    )


def _extract_raw_arrays(preview: GCodePreview) -> _RawArrays:
    ta = preview.timeline_arrays
    if ta is not None and ta.count > 0:
        return _RawArrays(
            np.asarray(ta.starts, dtype=np.float32).copy(),
            np.asarray(ta.ends, dtype=np.float32).copy(),
            np.asarray(ta.rotary_starts, dtype=np.float32).copy(),
            np.asarray(ta.rotary_ends, dtype=np.float32).copy(),
            np.asarray(ta.line_numbers, dtype=np.int32).copy(),
            np.asarray(ta.layers, dtype=np.int32).copy(),
            np.asarray(ta.move_codes, dtype=np.uint8).copy(),
            np.asarray(ta.role_codes, dtype=np.uint8).copy(),
            np.asarray(ta.feedrates, dtype=np.float32).copy(),
            np.asarray(ta.delta_es, dtype=np.float32).copy(),
            np.asarray(ta.widths, dtype=np.float32).copy(),
            np.asarray(ta.heights, dtype=np.float32).copy(),
            np.asarray(ta.machine_starts, dtype=np.float32).copy(),
            np.asarray(ta.machine_ends, dtype=np.float32).copy(),
            np.asarray(ta.flags, dtype=np.uint8).copy(),
            np.asarray(ta.path_segment_indices, dtype=np.int32).copy(),
        )
    return _extract_raw_from_sequence(preview.timeline if preview.timeline else preview.segments)


def _tilt_col_and_axis(raw: _RawArrays, architecture: str) -> tuple[int, str]:
    cols = int(raw.rot_e.shape[1]) if raw.rot_e.ndim == 2 else 0
    if architecture == "head_table_bc" and cols >= 2:
        a_active = bool(np.any(np.abs(np.nan_to_num(raw.rot_e[:, 0])) > 1e-6))
        b_active = bool(np.any(np.abs(np.nan_to_num(raw.rot_e[:, 1])) > 1e-6))
        if b_active or not a_active:
            return 1, "B"
    return 0, "A"


def _resolve_machine_limits(
    machine_profile: Any | None, architecture: str
) -> tuple[tuple[float, float], tuple[float, float] | None]:
    if machine_profile is None:
        t_lim = (-60.0, 60.0) if architecture == "head_table_bc" else (-95.0, 95.0)
        return t_lim, (-360.0, 360.0)
    _arch, _tx, _ty, _tz, _d, t_lo, t_hi, _v = machine_summary_tuple(machine_profile)
    c_lo, c_hi = machine_c_limits_deg(machine_profile)
    c_lim = None if (c_lo is None and c_hi is None) else (
        -360.0 if c_lo is None else float(c_lo),
        360.0 if c_hi is None else float(c_hi),
    )
    return (float(t_lo), float(t_hi)), c_lim


def diagnose_rotary_limits(
    preview: GCodePreview,
    machine_profile: Any | None,
    architecture: str = "corexy_ac",
) -> RotaryLimitDiagnosis:
    """Compute exact tilt/C limit violations and feasible closed-loop remedies."""
    raw = _extract_raw_arrays(preview)
    t_col, t_axis = _tilt_col_and_axis(raw, architecture)
    t_lim, c_lim = _resolve_machine_limits(machine_profile, architecture)
    n = int(raw.starts.shape[0])
    if n == 0:
        return RotaryLimitDiagnosis(
            t_axis, t_lim, c_lim, (0.0, 0.0), (0.0, 0.0), 0, 0.0, 0, False, 0.0, False, False, False
        )
    t_vals = np.concatenate((raw.rot_s[:, t_col], raw.rot_e[:, t_col]))
    t_vals = np.where(np.isfinite(t_vals), t_vals, 0.0)
    c_vals = np.concatenate((raw.rot_s[:, 2], raw.rot_e[:, 2]))
    c_vals = np.where(np.isfinite(c_vals), c_vals, 0.0)
    t_end = np.where(np.isfinite(raw.rot_e[:, t_col]), raw.rot_e[:, t_col], 0.0)
    c_end = np.where(np.isfinite(raw.rot_e[:, 2]), raw.rot_e[:, 2], 0.0)
    t_over = np.maximum(0.0, np.maximum(t_lim[0] - t_end, t_end - t_lim[1]))
    t_exceed = int(np.count_nonzero(t_over > 1e-4))
    c_min, c_max = float(np.min(c_vals)), float(np.max(c_vals))
    if c_lim is None:
        return RotaryLimitDiagnosis(
            t_axis, t_lim, None, (float(t_vals.min()), float(t_vals.max())),
            (c_min, c_max), t_exceed, float(t_over.max()), 0, False, 0.0, False, False, t_exceed > 0
        )
    c_bad = (c_end < c_lim[0] - 1e-4) | (c_end > c_lim[1] + 1e-4)
    c_exceed = int(np.count_nonzero(c_bad))
    c_span = c_max - c_min
    lim_span = c_lim[1] - c_lim[0]
    can_shift = c_exceed > 0 and c_span <= lim_span - 1e-3
    shift = (0.5 * (c_lim[0] + c_lim[1]) - 0.5 * (c_min + c_max)) if can_shift else 0.0
    needs_unwind = c_exceed > 0 and not can_shift
    return RotaryLimitDiagnosis(
        t_axis, t_lim, c_lim, (float(t_vals.min()), float(t_vals.max())),
        (c_min, c_max), t_exceed, float(t_over.max()), c_exceed, can_shift,
        float(shift), needs_unwind, lim_span >= 360.0 - 1e-3, t_exceed > 0,
    )


def _rebuild_preview(base: GCodePreview, raw: _RawArrays) -> GCodePreview:
    n = int(raw.starts.shape[0])
    ta = GCodeTimelineArrays(
        raw.lines, raw.layers, raw.starts, raw.ends, raw.rot_s, raw.rot_e,
        raw.moves, raw.roles, raw.feeds, raw.delta_es, raw.widths, raw.heights,
        raw.mach_s, raw.mach_e, raw.flags, raw.seg_idx,
    )
    bounds: tuple[tuple[float, float, float], tuple[float, float, float]] | None
    if n > 0:
        all_pts = np.vstack((raw.starts, raw.ends))
        bmin, bmax = np.min(all_pts, axis=0), np.max(all_pts, axis=0)
        bounds = ((float(bmin[0]), float(bmin[1]), float(bmin[2])), (float(bmax[0]), float(bmax[1]), float(bmax[2])))
        l_min, l_max = int(raw.layers.min()), int(raw.layers.max())
        h_ok = raw.heights[np.isfinite(raw.heights)]
        h_min = float(h_ok.min()) if h_ok.size else base.height_min
        h_max = float(h_ok.max()) if h_ok.size else base.height_max
    else:
        bounds, l_min, l_max, h_min, h_max = base.bounds, 0, -1, base.height_min, base.height_max
    move_counts = Counter(_MOVE_NAMES.get(int(c), "noop") for c in raw.moves)
    role_counts = Counter(ROLE_NAMES[int(c)] if 0 <= int(c) < len(ROLE_NAMES) else "unknown" for c in raw.roles)
    axes_names = [ax for col, ax in enumerate(("A", "B", "C", "U", "V", "W")) if col < raw.rot_e.shape[1] and bool(np.any(np.abs(np.nan_to_num(raw.rot_e[:, col])) > 1e-6))]
    return GCodePreview(
        source_path=base.source_path,
        segments=[],
        total_segment_count=n,
        layer_min=l_min,
        layer_max=l_max,
        bounds=bounds,
        move_counts=dict(move_counts),
        role_counts=dict(role_counts),
        rotary_axes=axes_names or list(base.rotary_axes),
        coordinate_transform=base.coordinate_transform,
        timeline=[],
        height_min=h_min,
        height_max=h_max,
        render_index=None,
        timeline_arrays=ta,
        controller_semantics=base.controller_semantics,
        validation_issues=base.validation_issues,
        source_fingerprint=base.source_fingerprint,
        tool_length_mm=base.tool_length_mm,
    )


def _synthesize_gcode_from_raw(raw: _RawArrays, architecture: str = "corexy_ac") -> str:
    tilt_word = "B" if architecture == "head_table_bc" else "A"
    t_col = 1 if tilt_word == "B" else 0
    lines = ["G21 ; millimetres", "G90 ; absolute positioning", "M83 ; relative extrusion", "G92 E0"]
    ext_code = MOVE_CODES["extrude"]
    for i in range(int(raw.starts.shape[0])):
        ex, ey, ez = float(raw.ends[i, 0]), float(raw.ends[i, 1]), float(raw.ends[i, 2])
        a_v, c_v = float(raw.rot_e[i, t_col]), float(raw.rot_e[i, 2])
        de = float(raw.delta_es[i])
        f_v = float(raw.feeds[i]) if math.isfinite(float(raw.feeds[i])) else 1800.0
        cmd = "G1" if int(raw.moves[i]) == ext_code or abs(de) > 1e-9 else "G0"
        e_part = f" E{de:.6f}" if abs(de) > 1e-9 else ""
        lines.append(f"{cmd} X{ex:.4f} Y{ey:.4f} Z{ez:.4f} {tilt_word}{a_v:.4f} C{c_v:.4f}{e_part} F{f_v:.1f}")
    lines.extend(("M400", "M2"))
    return "\n".join(lines) + "\n"


def ensure_canonical_gcode_text(preview: GCodePreview, gcode_text: str | None) -> str:
    """Return existing G-code text or synthesize valid relative-E G-code from *preview*."""
    if gcode_text and gcode_text.strip():
        return gcode_text
    return _synthesize_gcode_from_raw(_extract_raw_arrays(preview))


def _rewrite_gcode_c_shift(gcode_text: str, shift_deg: float) -> str:
    out: list[str] = [f"; ROTARY_REPAIR c_zero_shift {shift_deg:+.4f} deg"]
    for raw_line in gcode_text.splitlines():
        code, sep, comment = raw_line.partition(";")
        stripped = code.strip()
        if stripped.upper().startswith(("G0", "G1")) and "C" in stripped.upper():
            def _repl(m: re.Match[str]) -> str:
                if m.group(1) == "C":
                    return f"C{float(m.group(2)) + shift_deg:.4f}"
                return m.group(0)
            patched = _WORD_RE.sub(_repl, code)
            out.append(f"{patched};{comment}" if sep else patched)
        else:
            out.append(raw_line)
    return "\n".join(out) + "\n"


def apply_c_zero_shift(
    preview: GCodePreview, gcode_text: str | None, shift_deg: float
) -> RepairOutcome:
    """Shift C uniformly so the entire trajectory fits inside limits with zero seams."""
    raw = _extract_raw_arrays(preview)
    raw.rot_s[:, 2] = raw.rot_s[:, 2] + float(shift_deg)
    raw.rot_e[:, 2] = raw.rot_e[:, 2] + float(shift_deg)
    src = ensure_canonical_gcode_text(preview, gcode_text)
    return RepairOutcome(
        "c_shift",
        _rebuild_preview(preview, raw),
        _rewrite_gcode_c_shift(src, float(shift_deg)),
        shift_deg=float(shift_deg),
    )


def _compute_unwind_turns(c_val: float, c_lo: float, c_hi: float) -> int:
    c_mid = 0.5 * (c_lo + c_hi)
    k = round((c_mid - c_val) / 360.0)
    if c_lo - 1e-4 <= c_val + 360.0 * k <= c_hi + 1e-4:
        return int(k)
    for delta in (1, -1, 2, -2):
        if c_lo - 1e-4 <= c_val + 360.0 * (k + delta) <= c_hi + 1e-4:
            return int(k + delta)
    return int(k)


def _next_island_c_extrema(raw: _RawArrays, ext_code: int) -> list[tuple[float, float] | None]:
    n = int(raw.starts.shape[0])
    out: list[tuple[float, float] | None] = [None] * n
    i = 0
    while i < n:
        if int(raw.moves[i]) != ext_code:
            j = i
            while j < n and int(raw.moves[j]) != ext_code:
                j += 1
            if j < n:
                k = j
                c_lo_v = float(raw.rot_s[j, 2])
                c_hi_v = c_lo_v
                while k < n and int(raw.moves[k]) == ext_code:
                    ce = float(raw.rot_e[k, 2])
                    c_lo_v, c_hi_v = min(c_lo_v, ce), max(c_hi_v, ce)
                    k += 1
                for m in range(i, j):
                    out[m] = (c_lo_v, c_hi_v)
            i = j
        else:
            i += 1
    return out


def _up_axis_from_rot(rot: np.ndarray, architecture: str) -> np.ndarray:
    a_r = math.radians(float(rot[1] if architecture == "head_table_bc" else rot[0]))
    c_r = math.radians(float(rot[2]))
    if architecture == "head_table_bc":
        sb, cb = math.sin(a_r), math.cos(a_r)
        return np.array([sb * math.cos(c_r), -sb * math.sin(c_r), cb], dtype=np.float32)
    sa, ca = math.sin(a_r), math.cos(a_r)
    return np.array([sa * math.sin(c_r), sa * math.cos(c_r), ca], dtype=np.float32)


def _append_unwind_sequence(
    rows: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int, int, int, float, float, float, float]],
    anchor_xyz: np.ndarray,
    rot_base: np.ndarray,
    c_from: float,
    k_turns: int,
    z_safe: float,
    layer: int,
    line_no: int,
    role: int,
    feed: float,
    retract_mm: float,
    mid_extrude: bool,
    *,
    tool_retract_mm: float = 10.0,
    architecture: str = "corexy_ac",
) -> None:
    travel = MOVE_CODES["travel"]
    r_start = rot_base.copy()
    r_start[2] = c_from
    up_ax = _up_axis_from_rot(r_start, architecture)
    retract_xyz = (anchor_xyz + up_ax * float(max(0.0, tool_retract_mm))).astype(np.float32)
    lift_xyz = np.array([retract_xyz[0], retract_xyz[1], max(float(retract_xyz[2]), z_safe)], dtype=np.float32)
    if mid_extrude and retract_mm > 1e-6:
        rows.append((anchor_xyz, anchor_xyz, r_start, r_start, line_no, layer, travel, role, 1800.0, -retract_mm, 0.0))
    if tool_retract_mm > 1e-6:
        rows.append((anchor_xyz, retract_xyz, r_start, r_start, line_no, layer, travel, role, 3600.0, 0.0, 0.0))
    rows.append((retract_xyz, lift_xyz, r_start, r_start, line_no, layer, travel, role, 3600.0, 0.0, 0.0))
    total_delta = 360.0 * k_turns
    steps = max(1, int(math.ceil(abs(total_delta) / _UNWIND_STEP_DEG)))
    for s in range(steps):
        ra, rb = rot_base.copy(), rot_base.copy()
        ra[2] = c_from + total_delta * (s / steps)
        rb[2] = c_from + total_delta * ((s + 1) / steps)
        rows.append((lift_xyz, lift_xyz, ra, rb, line_no, layer, travel, role, 3600.0, 0.0, 0.0))
    r_end = rot_base.copy()
    r_end[2] = c_from + total_delta
    rows.append((lift_xyz, retract_xyz, r_end, r_end, line_no, layer, travel, role, 3600.0, 0.0, 0.0))
    if tool_retract_mm > 1e-6:
        rows.append((retract_xyz, anchor_xyz, r_end, r_end, line_no, layer, travel, role, 3600.0, 0.0, 0.0))
    if mid_extrude and retract_mm > 1e-6:
        rows.append((anchor_xyz, anchor_xyz, r_end, r_end, line_no, layer, travel, role, max(600.0, feed), retract_mm, 0.0))


def _pack_rows_to_raw(
    rows: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int, int, int, float, float, float, float]],
    base_raw: _RawArrays,
) -> _RawArrays:
    n = len(rows)
    nan3 = np.full((n, 3), np.nan, dtype=np.float32)
    return _RawArrays(
        np.asarray([r[0] for r in rows], dtype=np.float32).reshape((n, 3)),
        np.asarray([r[1] for r in rows], dtype=np.float32).reshape((n, 3)),
        np.asarray([r[2] for r in rows], dtype=np.float32).reshape((n, 6)),
        np.asarray([r[3] for r in rows], dtype=np.float32).reshape((n, 6)),
        np.asarray([r[4] for r in rows], dtype=np.int32),
        np.asarray([r[5] for r in rows], dtype=np.int32),
        np.asarray([r[6] for r in rows], dtype=np.uint8),
        np.asarray([int(r[7]) for r in rows], dtype=np.uint8),
        np.asarray([r[8] for r in rows], dtype=np.float32),
        np.asarray([r[9] for r in rows], dtype=np.float32),
        np.full(n, float(np.nanmedian(base_raw.widths)) if base_raw.widths.size else DEFAULT_BEAD_WIDTH, dtype=np.float32),
        np.full(n, float(np.nanmedian(base_raw.heights)) if base_raw.heights.size else DEFAULT_LAYER_HEIGHT, dtype=np.float32),
        nan3.copy(),
        nan3.copy(),
        np.zeros(n, dtype=np.uint8),
        np.arange(n, dtype=np.int32),
    )


def _unwind_turns_needed(
    cs_eff: float,
    ce_eff: float,
    c_offset: float,
    is_ext: bool,
    isl: tuple[float, float] | None,
    c_lo: float,
    c_hi: float,
) -> int:
    need_here = min(cs_eff, ce_eff) < c_lo - 1e-4 or max(cs_eff, ce_eff) > c_hi + 1e-4
    need_ahead = (
        (not is_ext)
        and isl is not None
        and (isl[0] + c_offset < c_lo - 1e-4 or isl[1] + c_offset > c_hi + 1e-4)
    )
    if not (need_here or need_ahead):
        return 0
    ref_c = (0.5 * (isl[0] + isl[1]) + c_offset) if (need_ahead and isl is not None) else cs_eff
    return _compute_unwind_turns(ref_c, c_lo, c_hi)


def _solve_ik_with_c(
    p_wp: tuple[float, float, float],
    tilt_deg: float,
    c_deg: float,
    dst_arch: str,
    tool_len: float,
    pivot_arm: float,
) -> tuple[float, float, float]:
    c_r, t_r = math.radians(c_deg), math.radians(tilt_deg)
    cc, sc = math.cos(c_r), math.sin(c_r)
    rx = cc * p_wp[0] - sc * p_wp[1]
    ry = sc * p_wp[0] + cc * p_wp[1]
    if dst_arch == "head_table_bc":
        eff = pivot_arm + tool_len
        return rx + eff * math.sin(t_r), ry, p_wp[2] + eff * math.cos(t_r) - pivot_arm
    ca, sa = math.cos(t_r), math.sin(t_r)
    y_rot = ca * ry - sa * p_wp[2]
    z_rot = sa * ry + ca * p_wp[2] + tool_len
    return rx, (-y_rot if dst_arch == "i3_ac" else y_rot), z_rot


def _emit_gcode_unwind_block(
    p_wp: tuple[float, float, float],
    up_wp: tuple[float, float, float],
    tilt_deg: float,
    c_from: float,
    k_turns: int,
    z_safe_wp: float,
    retract_mm: float,
    tool_retract_mm: float,
    feed: float,
    dst_arch: str,
    tilt_word: str,
    tool_len: float,
    pivot_arm: float,
    is_relative_e: bool,
    e_abs: float,
) -> tuple[list[str], float]:
    out: list[str] = [f"; ROTARY_REPAIR c_unwind {k_turns * 360:+.1f} deg"]
    if retract_mm > 1e-6:
        e_val = -retract_mm if is_relative_e else e_abs - retract_mm
        e_abs = e_abs if is_relative_e else e_val
        out.append(f"G1 E{e_val:.6f} F1800.0")
    p_ret = (p_wp[0] + up_wp[0] * tool_retract_mm, p_wp[1] + up_wp[1] * tool_retract_mm, p_wp[2] + up_wp[2] * tool_retract_mm)
    xr, yr, zr = _solve_ik_with_c(p_ret, tilt_deg, c_from, dst_arch, tool_len, pivot_arm)
    out.append(f"G0 X{xr:.4f} Y{yr:.4f} Z{zr:.4f} {tilt_word}{tilt_deg:.4f} C{c_from:.4f} F3600.0")
    p_safe = (p_ret[0], p_ret[1], max(p_ret[2], z_safe_wp))
    xs, ys, zs = _solve_ik_with_c(p_safe, tilt_deg, c_from, dst_arch, tool_len, pivot_arm)
    out.append(f"G0 X{xs:.4f} Y{ys:.4f} Z{zs:.4f} {tilt_word}{tilt_deg:.4f} C{c_from:.4f} F3600.0")
    total_delta = 360.0 * k_turns
    steps = max(1, int(math.ceil(abs(total_delta) / _UNWIND_STEP_DEG)))
    for s in range(1, steps + 1):
        c_sub = c_from + total_delta * (s / steps)
        xu, yu, zu = _solve_ik_with_c(p_safe, tilt_deg, c_sub, dst_arch, tool_len, pivot_arm)
        out.append(f"G0 X{xu:.4f} Y{yu:.4f} Z{zu:.4f} {tilt_word}{tilt_deg:.4f} C{c_sub:.4f} F3600.0")
    c_new = c_from + total_delta
    xr2, yr2, zr2 = _solve_ik_with_c(p_ret, tilt_deg, c_new, dst_arch, tool_len, pivot_arm)
    out.append(f"G0 X{xr2:.4f} Y{yr2:.4f} Z{zr2:.4f} {tilt_word}{tilt_deg:.4f} C{c_new:.4f} F3600.0")
    xa, ya, za = _solve_ik_with_c(p_wp, tilt_deg, c_new, dst_arch, tool_len, pivot_arm)
    out.append(f"G0 X{xa:.4f} Y{ya:.4f} Z{za:.4f} {tilt_word}{tilt_deg:.4f} C{c_new:.4f} F3600.0")
    if retract_mm > 1e-6:
        e_val = retract_mm if is_relative_e else e_abs + retract_mm
        e_abs = e_abs if is_relative_e else e_val
        out.append(f"G1 E{e_val:.6f} F{max(600.0, feed):.1f}")
    return out, e_abs


def _format_shifted_motion(
    cmd: str,
    words: dict[str, float],
    m_xyz: tuple[float, float, float],
    tilt_word: str,
    tilt_deg: float,
    c_eff: float,
    comment: str,
    sep: str,
) -> str:
    patched = dict(words)
    patched["X"], patched["Y"], patched["Z"] = m_xyz[0], m_xyz[1], m_xyz[2]
    patched[tilt_word] = tilt_deg
    patched["C"] = c_eff
    body = " ".join([cmd] + [f"{k}{v:.6f}" if k == "E" else f"{k}{v:.4f}" for k, v in patched.items()])
    return f"{body} ;{comment}" if sep else body


@dataclass(slots=True)
class _UnwindState:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    tilt: float = 0.0
    c_raw: float = 0.0
    feed: float = 1800.0
    c_offset: float = 0.0
    max_wp_z: float = 0.0
    is_rel_e: bool = True
    e_abs: float = 0.0
    prev_p_wp: tuple[float, float, float] = (0.0, 0.0, 0.0)
    prev_up_wp: tuple[float, float, float] = (0.0, 0.0, 1.0)


def _process_unwind_motion_line(
    raw_line: str,
    code: str,
    sep: str,
    comment: str,
    st: _UnwindState,
    ctx: tuple[str, str, str, float, float, float, float, float, float, float, float, Any | None],
) -> list[str]:
    from ..postprocessing.arch_transpiler import reconstruct_workpiece_pose

    src_arch, dst_arch, tilt_word, tool_len, src_pivot, pivot_arm, c_lo, c_hi, lift_mm, retract_mm, tool_retract_mm, mp = ctx
    stripped = code.strip().upper()
    head = stripped.split()[0]
    words = {m.group(1): float(m.group(2)) for m in _WORD_RE.finditer(stripped[len(head):])}
    st.x, st.y, st.z = words.get("X", st.x), words.get("Y", st.y), words.get("Z", st.z)
    st.tilt = words.get(tilt_word, words.get("A", st.tilt))
    st.c_raw = words.get("C", st.c_raw)
    st.feed = words.get("F", st.feed)
    if not st.is_rel_e and "E" in words:
        st.e_abs = words["E"]
    p_wp, up_wp = reconstruct_workpiece_pose(src_arch, st.x, st.y, st.z, st.tilt, st.c_raw, tool_len, src_pivot, machine_profile=mp)
    c_eff = st.c_raw + st.c_offset
    emitted: list[str] = []
    if c_eff < c_lo - 1e-4 or c_eff > c_hi + 1e-4:
        k = _compute_unwind_turns(c_eff, c_lo, c_hi)
        if k != 0:
            z_safe = max(st.max_wp_z, st.prev_p_wp[2]) + max(1.0, lift_mm)
            blk, st.e_abs = _emit_gcode_unwind_block(
                st.prev_p_wp, st.prev_up_wp, st.tilt, c_eff, k, z_safe, retract_mm,
                tool_retract_mm, st.feed, dst_arch, tilt_word, tool_len, pivot_arm, st.is_rel_e, st.e_abs,
            )
            emitted.extend(blk)
            st.c_offset += 360.0 * k
            c_eff = st.c_raw + st.c_offset
    if abs(st.c_offset) > 1e-6 or dst_arch != src_arch:
        emitted.append(_format_shifted_motion(head, words, _solve_ik_with_c(p_wp, st.tilt, c_eff, dst_arch, tool_len, pivot_arm), tilt_word, st.tilt, c_eff, comment, sep))
    else:
        emitted.append(raw_line)
    st.prev_p_wp, st.prev_up_wp, st.max_wp_z = p_wp, up_wp, max(st.max_wp_z, p_wp[2])
    return emitted


def _rewrite_gcode_safe_c_unwind(
    gcode_text: str,
    c_limits_deg: tuple[float, float],
    *,
    lift_mm: float,
    retract_mm: float,
    tool_retract_mm: float,
    architecture: str,
    pivot_arm_mm: float,
    machine_profile: Any | None = None,
) -> str:
    from ..postprocessing.arch_transpiler import sniff_source_metadata

    meta = sniff_source_metadata(gcode_text)
    src_arch = meta.src_arch or architecture
    dst_arch = architecture or src_arch
    tool_len = meta.tool_length_mm if meta.has_tool_length else 0.0
    src_pivot = meta.pivot_arm_mm if meta.pivot_arm_mm is not None else pivot_arm_mm
    tilt_word = "B" if dst_arch == "head_table_bc" else "A"
    c_lo, c_hi = float(c_limits_deg[0]), float(c_limits_deg[1])
    st = _UnwindState()
    ctx = (src_arch, dst_arch, tilt_word, tool_len, src_pivot, pivot_arm_mm, c_lo, c_hi, float(lift_mm), float(retract_mm), float(tool_retract_mm), machine_profile)
    out: list[str] = [f"; ROTARY_REPAIR safe_c_unwind [{c_lo:.1f},{c_hi:.1f}]"]
    for raw_line in gcode_text.splitlines():
        code, sep, comment = raw_line.partition(";")
        stripped = code.strip().upper()
        if stripped in ("M82", "M83"):
            st.is_rel_e = stripped == "M83"
            out.append(raw_line)
        elif stripped.startswith("G92") and "E" in stripped:
            st.e_abs = 0.0
            out.append(raw_line)
        elif stripped and stripped.split()[0] in ("G0", "G1"):
            out.extend(_process_unwind_motion_line(raw_line, code, sep, comment, st, ctx))
        else:
            out.append(raw_line)
    return "\n".join(out) + "\n"


def _build_unwound_preview_rows(
    raw: _RawArrays,
    c_limits_deg: tuple[float, float],
    lift_mm: float,
    retract_mm: float,
    tool_retract_mm: float,
    architecture: str,
) -> tuple[list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int, int, int, float, float, float, float]], int, int]:
    c_lo, c_hi = float(c_limits_deg[0]), float(c_limits_deg[1])
    ext_code = MOVE_CODES["extrude"]
    island_c = _next_island_c_extrema(raw, ext_code)
    rows: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int, int, int, float, float, float, float]] = []
    c_offset, travel_u, mid_u = 0.0, 0, 0
    max_z = float(raw.starts[0, 2]) if raw.starts.shape[0] else 0.0
    for i in range(int(raw.starts.shape[0])):
        is_ext = int(raw.moves[i]) == ext_code
        cs_eff, ce_eff = float(raw.rot_s[i, 2]) + c_offset, float(raw.rot_e[i, 2]) + c_offset
        k = _unwind_turns_needed(cs_eff, ce_eff, c_offset, is_ext, island_c[i], c_lo, c_hi)
        if k != 0:
            z_safe = max(max_z, float(raw.starts[i, 2])) + max(1.0, float(lift_mm))
            _append_unwind_sequence(
                rows, raw.starts[i], raw.rot_s[i], cs_eff, k, z_safe,
                int(raw.layers[i]), int(raw.lines[i]), int(raw.roles[i]),
                float(raw.feeds[i]), float(retract_mm), is_ext,
                tool_retract_mm=tool_retract_mm, architecture=architecture,
            )
            c_offset += 360.0 * k
            travel_u += 0 if is_ext else 1
            mid_u += 1 if is_ext else 0
        rs_i, re_i = raw.rot_s[i].copy(), raw.rot_e[i].copy()
        rs_i[2] += c_offset
        re_i[2] += c_offset
        rows.append((raw.starts[i], raw.ends[i], rs_i, re_i, int(raw.lines[i]), int(raw.layers[i]), int(raw.moves[i]), int(raw.roles[i]), float(raw.feeds[i]), float(raw.delta_es[i]), 0.0))
        max_z = max(max_z, float(raw.starts[i, 2]), float(raw.ends[i, 2]))
    return rows, travel_u, mid_u


def apply_safe_c_unwind(
    preview: GCodePreview,
    gcode_text: str | None,
    c_limits_deg: tuple[float, float],
    *,
    lift_mm: float = 5.0,
    retract_mm: float = 1.2,
    tool_retract_mm: float = 10.0,
    machine_profile: Any | None = None,
    architecture: str = "corexy_ac",
    hardware_config: Any | None = None,
) -> RepairOutcome:
    """Insert travel-first / mid-extrusion tool-axis retract & C unwinds preserving G-code headers."""
    raw = _extract_raw_arrays(preview)
    rows, travel_u, mid_u = _build_unwound_preview_rows(
        raw, c_limits_deg, lift_mm, retract_mm, tool_retract_mm, architecture
    )
    repaired_raw = _pack_rows_to_raw(rows, raw)
    pivot_arm = float(getattr(hardware_config, "head_pivot_arm_mm", 42.0)) if hardware_config is not None else 42.0
    out_gcode = (
        _rewrite_gcode_safe_c_unwind(
            gcode_text, c_limits_deg, lift_mm=lift_mm, retract_mm=retract_mm,
            tool_retract_mm=tool_retract_mm, architecture=architecture,
            pivot_arm_mm=pivot_arm, machine_profile=machine_profile,
        )
        if gcode_text and gcode_text.strip()
        else _synthesize_gcode_from_raw(repaired_raw, architecture=architecture)
    )
    return RepairOutcome(
        "c_unwind", _rebuild_preview(preview, repaired_raw), out_gcode,
        unwind_count=travel_u + mid_u, travel_unwind_count=travel_u, mid_extrude_unwind_count=mid_u,
    )


def _rx_mat(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]], dtype=np.float64)


def _rz_mat(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)


def _clamp_motion_words(
    cmd: str,
    words: dict[str, float],
    pose: tuple[float, float, float, float, float],
    a_new: float,
    tilt_word: str,
    mode: tuple[bool, bool, bool, float, float],
) -> str:
    x, y, z, a, c = pose
    is_own_ac, is_bc, has_arch, tool_len, pivot_arm_mm = mode
    if is_own_ac and not is_bc:
        p_part = (_rx_mat(a) @ _rz_mat(c)).T @ np.array([x, y, z - tool_len], dtype=np.float64)
        p_new = (_rx_mat(a_new) @ _rz_mat(c)) @ p_part + np.array([0.0, 0.0, tool_len], dtype=np.float64)
        words["X"], words["Y"], words["Z"] = float(p_new[0]), float(p_new[1]), float(p_new[2])
    elif is_bc and has_arch:
        br0, br1 = math.radians(a), math.radians(a_new)
        words["X"] = x - pivot_arm_mm * math.sin(br0) + pivot_arm_mm * math.sin(br1)
        words["Z"] = z - pivot_arm_mm * (math.cos(br0) - 1.0) + pivot_arm_mm * (math.cos(br1) - 1.0)
    words[tilt_word] = a_new
    return " ".join([cmd] + [f"{k}{v:.6f}" if k == "E" else f"{k}{v:.4f}" for k, v in words.items()])


def _rewrite_gcode_tilt_clamp(
    gcode_text: str,
    t_lo: float,
    t_hi: float,
    architecture: str,
    pivot_arm_mm: float,
) -> str:
    tl_match = _TOOL_LEN_RE.search(gcode_text)
    arch_match = _ARCH_RE.search(gcode_text)
    is_own_ac = tl_match is not None or "CONTROLLER_PROFILE" in gcode_text
    tool_len = float(tl_match.group(1)) if tl_match is not None else 0.0
    is_bc = (arch_match.group(1) if arch_match else architecture) == "head_table_bc"
    tilt_word = "B" if is_bc else "A"
    mode = (is_own_ac, is_bc, arch_match is not None, tool_len, pivot_arm_mm)
    x = y = z = a = c = 0.0
    out: list[str] = [f"; ROTARY_REPAIR tilt_clamp {tilt_word}[{t_lo:.1f},{t_hi:.1f}]"]
    for raw_line in gcode_text.splitlines():
        code, sep, comment = raw_line.partition(";")
        stripped = code.strip().upper()
        if not stripped.startswith(("G0", "G1")):
            out.append(raw_line)
            continue
        cmd = stripped.split()[0]
        words = {m.group(1): float(m.group(2)) for m in _WORD_RE.finditer(stripped[len(cmd):])}
        x, y, z = words.get("X", x), words.get("Y", y), words.get("Z", z)
        a, c = words.get(tilt_word, a), words.get("C", c)
        a_new = max(t_lo, min(t_hi, a))
        if abs(a_new - a) > 1e-6:
            rebuilt = _clamp_motion_words(cmd, words, (x, y, z, a, c), a_new, tilt_word, mode)
            out.append(f"{rebuilt} ;{comment}" if sep else rebuilt)
        else:
            out.append(raw_line)
    return "\n".join(out) + "\n"


def apply_tcp_preserving_tilt_clamp(
    preview: GCodePreview,
    gcode_text: str | None,
    tilt_limits_deg: tuple[float, float],
    *,
    architecture: str = "corexy_ac",
    machine_profile: Any | None = None,
    pivot_arm_mm: float = 42.0,
) -> RepairOutcome:
    """Clamp A/B tilt to limits while keeping workpiece TCP strictly invariant."""
    del machine_profile
    raw = _extract_raw_arrays(preview)
    t_col, _t_axis = _tilt_col_and_axis(raw, architecture)
    t_lo, t_hi = float(tilt_limits_deg[0]), float(tilt_limits_deg[1])
    orig_e = raw.rot_e[:, t_col].copy()
    raw.rot_s[:, t_col] = np.clip(raw.rot_s[:, t_col], t_lo, t_hi)
    raw.rot_e[:, t_col] = np.clip(raw.rot_e[:, t_col], t_lo, t_hi)
    delta = np.abs(orig_e - raw.rot_e[:, t_col])
    clamped = int(np.count_nonzero(delta > 1e-4))
    max_delta = float(delta.max()) if delta.size else 0.0
    src = ensure_canonical_gcode_text(preview, gcode_text)
    return RepairOutcome(
        "tilt_clamp",
        _rebuild_preview(preview, raw),
        _rewrite_gcode_tilt_clamp(src, t_lo, t_hi, architecture, float(pivot_arm_mm)),
        clamped_steps=clamped,
        max_clamped_delta_deg=max_delta,
    )


def _slice_raw(raw: _RawArrays, start: int, stop: int) -> _RawArrays:
    return _RawArrays(
        raw.starts[start:stop], raw.ends[start:stop], raw.rot_s[start:stop], raw.rot_e[start:stop],
        raw.lines[start:stop], raw.layers[start:stop], raw.moves[start:stop], raw.roles[start:stop],
        raw.feeds[start:stop], raw.delta_es[start:stop], raw.widths[start:stop], raw.heights[start:stop],
        raw.mach_s[start:stop], raw.mach_e[start:stop], raw.flags[start:stop], raw.seg_idx[start:stop],
    )


def _subdivide_raw_row(
    raw: _RawArrays, idx: int, prev_rot3: np.ndarray, curr_rot3: np.ndarray, n_sub: int
) -> _RawArrays:
    fracs = np.linspace(0.0, 1.0, n_sub + 1, dtype=np.float32)
    f0, f1 = fracs[:-1, None], fracs[1:, None]
    p0, p1 = raw.starts[idx][None, :], raw.ends[idx][None, :]
    starts = (p0 + (p1 - p0) * f0).astype(np.float32)
    ends = (p0 + (p1 - p0) * f1).astype(np.float32)
    rot_s = np.repeat(raw.rot_s[idx][None, :], n_sub, axis=0).copy()
    rot_e = np.repeat(raw.rot_e[idx][None, :], n_sub, axis=0).copy()
    r0, r1 = prev_rot3[None, :], curr_rot3[None, :]
    rot_s[:, :3] = (r0 + (r1 - r0) * f0).astype(np.float32)
    rot_e[:, :3] = (r0 + (r1 - r0) * f1).astype(np.float32)
    ms, me = raw.mach_s[idx], raw.mach_e[idx]
    if np.all(np.isfinite(ms)) and np.all(np.isfinite(me)):
        mach_s = (ms[None, :] + (me - ms)[None, :] * f0).astype(np.float32)
        mach_e = (ms[None, :] + (me - ms)[None, :] * f1).astype(np.float32)
    else:
        mach_s = np.full((n_sub, 3), np.nan, dtype=np.float32)
        mach_e = np.full((n_sub, 3), np.nan, dtype=np.float32)
    return _RawArrays(
        starts, ends, rot_s, rot_e,
        np.repeat(raw.lines[idx], n_sub).astype(np.int32),
        np.repeat(raw.layers[idx], n_sub).astype(np.int32),
        np.repeat(raw.moves[idx], n_sub).astype(np.uint8),
        np.repeat(raw.roles[idx], n_sub).astype(np.uint8),
        np.repeat(raw.feeds[idx], n_sub).astype(np.float32),
        np.full(n_sub, float(raw.delta_es[idx]) / n_sub, dtype=np.float32),
        np.repeat(raw.widths[idx], n_sub).astype(np.float32),
        np.repeat(raw.heights[idx], n_sub).astype(np.float32),
        mach_s, mach_e,
        np.repeat(raw.flags[idx], n_sub).astype(np.uint8),
        np.repeat(raw.seg_idx[idx], n_sub).astype(np.int32),
    )


def subdivide_preview_rotary_jumps(
    preview: GCodePreview, *, max_rotary_step_deg: float = 10.0
) -> tuple[GCodePreview, int]:
    """Subdivide large rotary jumps directly on NumPy timeline arrays without re-parsing text."""
    raw = _extract_raw_arrays(preview)
    n = int(raw.starts.shape[0])
    if n < 2:
        return preview, 0
    max_step = max(0.5, float(max_rotary_step_deg))
    rot_e3 = np.nan_to_num(raw.rot_e[:, :3], nan=0.0).astype(np.float32, copy=False)
    dmax = np.max(np.abs(rot_e3[1:] - rot_e3[:-1]), axis=1)
    jumps = np.flatnonzero(dmax > max_step) + 1
    if jumps.size == 0:
        return preview, 0
    chunks: list[_RawArrays] = []
    cursor = 0
    for j_val in jumps:
        j = int(j_val)
        if j > cursor:
            chunks.append(_slice_raw(raw, cursor, j))
        n_sub = max(2, math.ceil(float(dmax[j - 1]) / max_step))
        chunks.append(_subdivide_raw_row(raw, j, rot_e3[j - 1], rot_e3[j], n_sub))
        cursor = j + 1
    if cursor < n:
        chunks.append(_slice_raw(raw, cursor, n))
    merged = _RawArrays(*(np.concatenate([getattr(c, f) for c in chunks], axis=0) for f in (
        "starts", "ends", "rot_s", "rot_e", "lines", "layers", "moves", "roles",
        "feeds", "delta_es", "widths", "heights", "mach_s", "mach_e", "flags", "seg_idx",
    )))
    return _rebuild_preview(preview, merged), int(jumps.size)


__all__ = [
    "RepairOutcome",
    "RotaryLimitDiagnosis",
    "apply_c_zero_shift",
    "apply_safe_c_unwind",
    "apply_tcp_preserving_tilt_clamp",
    "diagnose_rotary_limits",
    "ensure_canonical_gcode_text",
    "subdivide_preview_rotary_jumps",
]
