"""Accelerated XYZAC rotary branch solver with C++17 native path and Python fallback."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import math
from typing import Any

import numpy as np

from .._native_accel import native_xyzac_rotary_batch
from ..manufacturing.machine import JointSpec


def solve_rotary_arrays(
    points: tuple[Any, ...],
    nax: np.ndarray,
    a_axis: JointSpec,
    c_axis: JointSpec,
    *,
    preferred_joint_positions: tuple[Mapping[str, float], ...] | None,
    checkpoint: Callable[[], None] | None,
    error_cls: type[Exception],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Solve continuous (A, C, singular_mask) arrays for every toolpath point."""
    eps = 1.0e-12
    a_off = a_axis.zero_offset
    a_lo = -math.inf if a_axis.soft_limit_min is None else a_axis.soft_limit_min - eps
    a_hi = math.inf if a_axis.soft_limit_max is None else a_axis.soft_limit_max + eps
    c_off = c_axis.zero_offset
    c_lo = -math.inf if c_axis.soft_limit_min is None else c_axis.soft_limit_min - eps
    c_hi = math.inf if c_axis.soft_limit_max is None else c_axis.soft_limit_max + eps
    c_eq_lo = -2.0 * math.pi if c_axis.soft_limit_min is None else c_axis.soft_limit_min
    c_eq_hi = 2.0 * math.pi if c_axis.soft_limit_max is None else c_axis.soft_limit_max

    pref_a: np.ndarray | None = None
    pref_c: np.ndarray | None = None
    if preferred_joint_positions is not None:
        pref_a = np.array([float(p["A"]) for p in preferred_joint_positions], dtype=np.float64)
        pref_c = np.array([float(p["C"]) for p in preferred_joint_positions], dtype=np.float64)

    native = native_xyzac_rotary_batch(
        nax, a_off, a_lo, a_hi, c_off, c_lo, c_hi, c_eq_lo, c_eq_hi, pref_a, pref_c
    )
    if native is not None:
        a_arr, c_arr, sing_u8, status, err_idx = native
        if status == 1:
            raise error_cls("xyzac.orientation_unreachable", points[int(err_idx)].point_id)
        if status == 2:
            raise error_cls("xyzac.axis_limit", points[int(err_idx)].point_id, "C")
        return a_arr, c_arr, sing_u8.astype(bool)

    return _solve_rotary_python(
        points, nax, a_off, a_lo, a_hi, c_off, c_lo, c_hi, c_eq_lo, c_eq_hi,
        preferred_joint_positions, checkpoint, error_cls,
    )


def _best_rotary_candidate(
    ang: float,
    c_pos: float,
    c_neg: float,
    seed_a: float,
    seed_c: float,
    a_off: float,
    a_lo: float,
    a_hi: float,
    c_off: float,
    c_lo: float,
    c_hi: float,
    c_eq_lo: float,
    c_eq_hi: float,
) -> tuple[bool, float, float]:
    two_pi = 2.0 * math.pi
    best_cost, best_a, best_c, found = math.inf, 0.0, 0.0, False
    for a_cand, base_c in ((ang, c_pos), (-ang, c_neg)):
        eff_a = a_cand + a_off
        if eff_a < a_lo or eff_a > a_hi:
            continue
        da = abs(a_cand - seed_a)
        k_min = math.floor((c_eq_lo - base_c) / two_pi) - 1
        k_max = math.ceil((c_eq_hi - base_c) / two_pi) + 1
        k_near = round((seed_c - base_c) / two_pi)
        cands = (k_near, k_near - 1, k_near + 1) if k_min <= k_near <= k_max else (k_min, k_max)
        local_found = False
        for k in cands:
            if k_min <= k <= k_max:
                cv = base_c + k * two_pi
                if c_lo <= cv + c_off <= c_hi:
                    cost = da + abs(cv - seed_c)
                    if cost < best_cost:
                        best_cost, best_a, best_c, found = cost, a_cand, cv, True
                    local_found = True
        if not local_found:
            for k in range(k_min, k_max + 1):
                cv = base_c + k * two_pi
                if c_lo <= cv + c_off <= c_hi:
                    cost = da + abs(cv - seed_c)
                    if cost < best_cost:
                        best_cost, best_a, best_c, found = cost, a_cand, cv, True
    return found, best_a, best_c


def _solve_rotary_python(
    points: tuple[Any, ...],
    nax: np.ndarray,
    a_off: float,
    a_lo: float,
    a_hi: float,
    c_off: float,
    c_lo: float,
    c_hi: float,
    c_eq_lo: float,
    c_eq_hi: float,
    preferred_joint_positions: tuple[Mapping[str, float], ...] | None,
    checkpoint: Callable[[], None] | None,
    error_cls: type[Exception],
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    n = len(points)
    qx, qy, qz = nax[:, 0], nax[:, 1], nax[:, 2]
    singular_mask = np.hypot(qx, qy) <= 1.0e-8
    angles = np.arccos(np.clip(-qz, -1.0, 1.0))
    c_pos = np.arctan2(-qx, -qy)
    c_neg = np.arctan2(qx, qy)
    a_arr = np.empty(n, dtype=np.float64)
    c_arr = np.empty(n, dtype=np.float64)
    prev_a, prev_c, has_prev = 0.0, 0.0, False
    sing_l, qz_l = singular_mask.tolist(), qz.tolist()
    ang_l, cp_l, cn_l = angles.tolist(), c_pos.tolist(), c_neg.tolist()

    for i in range(n):
        if checkpoint is not None and (i & 8191) == 0:
            checkpoint()
        if sing_l[i]:
            if qz_l[i] > 0.0:
                raise error_cls("xyzac.orientation_unreachable", points[i].point_id)
            cv = (
                float(preferred_joint_positions[i]["C"])
                if preferred_joint_positions is not None
                else (prev_c if has_prev else 0.0)
            )
            eff_c = cv + c_off
            if not math.isfinite(eff_c) or eff_c < c_lo or eff_c > c_hi:
                raise error_cls("xyzac.axis_limit", points[i].point_id, "C")
            a_arr[i], c_arr[i], prev_a, prev_c, has_prev = 0.0, cv, 0.0, cv, True
            continue
        if preferred_joint_positions is not None:
            seed_a = float(preferred_joint_positions[i]["A"])
            seed_c = float(preferred_joint_positions[i]["C"])
        else:
            seed_a, seed_c = (prev_a, prev_c) if has_prev else (0.0, 0.0)
        found, best_a, best_c = _best_rotary_candidate(
            ang_l[i], cp_l[i], cn_l[i], seed_a, seed_c,
            a_off, a_lo, a_hi, c_off, c_lo, c_hi, c_eq_lo, c_eq_hi,
        )
        if not found:
            raise error_cls("xyzac.orientation_unreachable", points[i].point_id)
        a_arr[i], c_arr[i], prev_a, prev_c, has_prev = best_a, best_c, best_a, best_c, True
    return a_arr, c_arr, singular_mask


__all__ = ["solve_rotary_arrays"]
