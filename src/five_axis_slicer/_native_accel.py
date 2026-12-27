"""Optional C++17 native kernel loader with clean pure-Python fallbacks."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np

try:
    import five_axis_slicer_native as _native_mod
except Exception:
    _native_mod = None


def native_profile_distance_batch(
    tip: Any,
    axis: Any,
    profile: tuple[tuple[float, float], ...],
    starts: np.ndarray,
    ends: np.ndarray,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Run C++17 OpenMP frustum-to-segments distance when native kernel is available."""
    fn = getattr(_native_mod, "profile_to_segments_distance_batch", None)
    if fn is None:
        return None
    return fn(
        np.asarray(tip, dtype=np.float64),
        np.asarray(axis, dtype=np.float64),
        np.asarray(profile, dtype=np.float64),
        np.asarray(starts, dtype=np.float64),
        np.asarray(ends, dtype=np.float64),
    )


def native_xyzac_rotary_batch(
    nax: np.ndarray,
    a_off: float,
    a_lo: float,
    a_hi: float,
    c_off: float,
    c_lo: float,
    c_hi: float,
    c_eq_lo: float,
    c_eq_hi: float,
    pref_a: np.ndarray | None,
    pref_c: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, int, int] | None:
    """Run C++17 XYZAC rotary unwrapping when native kernel is available."""
    fn = getattr(_native_mod, "solve_xyzac_rotary_batch", None)
    if fn is None:
        return None
    has_pref = pref_a is not None and pref_c is not None
    empty = np.empty(0, dtype=np.float64)
    return fn(
        np.asarray(nax, dtype=np.float64),
        float(a_off),
        float(a_lo),
        float(a_hi),
        float(c_off),
        float(c_lo),
        float(c_hi),
        float(c_eq_lo),
        float(c_eq_hi),
        bool(has_pref),
        empty if pref_a is None else np.asarray(pref_a, dtype=np.float64),
        empty if pref_c is None else np.asarray(pref_c, dtype=np.float64),
    )


def native_ipw_collisions(
    tp_pos: np.ndarray,
    tp_axis: np.ndarray,
    mot_pos: np.ndarray,
    mot_axis: np.ndarray,
    is_dep: np.ndarray,
    bead_rad: np.ndarray,
    profile: np.ndarray,
    obs_bounds: np.ndarray,
    obs_is_sub: np.ndarray,
    sample_error: float,
    check_ipw: bool,
    stop_on_collision: bool,
    checkpoint: Callable[[], None] | None,
) -> tuple[int, list[tuple[int, int, int, int]]] | None:
    """Run C++17 incremental IPW + obstacle collision check when available."""
    fn = getattr(_native_mod, "check_ipw_and_obstacle_collisions", None)
    if fn is None:
        return None
    return fn(
        tp_pos,
        tp_axis,
        mot_pos,
        mot_axis,
        is_dep,
        bead_rad,
        profile,
        obs_bounds,
        obs_is_sub,
        float(sample_error),
        bool(check_ipw),
        bool(stop_on_collision),
        checkpoint,
    )


def native_build_prusaslicer_buffers(
    starts: np.ndarray,
    ends: np.ndarray,
    layers: np.ndarray,
    steps: np.ndarray,
    move_codes: np.ndarray,
    role_codes: np.ndarray,
    feedrates: np.ndarray,
    delta_es: np.ndarray,
    widths: np.ndarray,
    heights: np.ndarray,
    axes: np.ndarray,
    spatial: np.ndarray,
    *,
    requested_sides: int = 6,
    filament_diameter_mm: float = 1.75,
    filament_density_g_cm3: float = 1.24,
) -> dict[str, Any] | None:
    """Run C++17 OpenMP PrusaSlicer bead/line packer when native extension is available."""
    fn = getattr(_native_mod, "build_prusaslicer_path_buffers", None)
    if fn is None:
        return None
    return fn(
        starts, ends, layers, steps, move_codes, role_codes,
        feedrates, delta_es, widths, heights, axes, spatial,
        int(requested_sides), float(filament_diameter_mm), float(filament_density_g_cm3),
    )


__all__ = [
    "native_build_prusaslicer_buffers",
    "native_ipw_collisions",
    "native_profile_distance_batch",
    "native_xyzac_rotary_batch",
]
