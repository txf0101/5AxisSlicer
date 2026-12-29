"""Global Viterbi dynamic programming branch solver for multi-axis IK.

Selects continuous, limit-respecting rotary branch trajectories across
Table-Table (AC/BC), Head-Table (BC/AC), Head-Head (AB/BC), and 6R robotic
arm inverse-kinematics solutions.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

LimitPair = tuple[float | None, float | None]


@dataclass(frozen=True, slots=True)
class ViterbiWeights:
    """Cost weights for the discrete IK branch dynamic program."""

    joint_weights: tuple[float, ...] = (1.0, 1.0)
    flip_penalty: float = 0.25
    margin_weight: float = 0.04
    margin_eps: float = 0.08
    preferred_weight: float = 50.0


def _in_soft_limits(value: float, limit: LimitPair, eps: float = 1.0e-6) -> bool:
    lo, hi = limit
    if lo is not None and value < lo - eps:
        return False
    return hi is None or value <= hi + eps


def _limit_barrier_term(value: float, limit: LimitPair, eps: float) -> float:
    lo, hi = limit
    cost = 0.0
    if lo is not None:
        margin = max(0.0, value - lo)
        cost += 1.0 / (margin + eps)
    if hi is not None:
        margin = max(0.0, hi - value)
        cost += 1.0 / (margin + eps)
    return cost


def _node_cost(
    state: Sequence[float],
    limits: Sequence[LimitPair] | None,
    preferred: Sequence[float | None] | None,
    weights: ViterbiWeights,
) -> float:
    cost = 0.0
    if limits is not None and weights.margin_weight > 0.0:
        for val, lim in zip(state, limits):
            cost += weights.margin_weight * _limit_barrier_term(val, lim, weights.margin_eps)
    if preferred is not None and weights.preferred_weight > 0.0:
        for val, pref in zip(state, preferred):
            if pref is not None:
                cost += weights.preferred_weight * abs(val - pref)
    return cost


def _transition_cost(
    prev_state: Sequence[float],
    curr_state: Sequence[float],
    prev_tag: int,
    curr_tag: int,
    weights: ViterbiWeights,
) -> float:
    jw = weights.joint_weights
    n_w = len(jw)
    cost = 0.0
    for idx, (a, b) in enumerate(zip(prev_state, curr_state)):
        w = jw[idx] if idx < n_w else 1.0
        cost += w * abs(b - a)
    if prev_tag != curr_tag:
        cost += weights.flip_penalty
    return cost


def solve_viterbi_njoint(
    candidates_seq: Sequence[Sequence[tuple[float, ...]]],
    *,
    branch_tags_seq: Sequence[Sequence[int]] | None = None,
    limits: Sequence[LimitPair] | None = None,
    preferred_seq: Sequence[Sequence[float | None] | None] | None = None,
    weights: ViterbiWeights | None = None,
) -> list[int]:
    """Return optimal candidate index per step minimizing motion, flips, and limit proximity."""
    n_steps = len(candidates_seq)
    if n_steps == 0:
        return []
    w = weights or ViterbiWeights()
    first = candidates_seq[0]
    first_pref = None if preferred_seq is None else preferred_seq[0]
    dp = [_node_cost(cand, limits, first_pref, w) for cand in first]
    back: list[list[int]] = []

    for t in range(1, n_steps):
        prev_cands = candidates_seq[t - 1]
        curr_cands = candidates_seq[t]
        prev_tags = (
            branch_tags_seq[t - 1]
            if branch_tags_seq is not None
            else tuple(range(len(prev_cands)))
        )
        curr_tags = (
            branch_tags_seq[t]
            if branch_tags_seq is not None
            else tuple(range(len(curr_cands)))
        )
        curr_pref = None if preferred_seq is None else preferred_seq[t]
        new_dp: list[float] = []
        row_bp: list[int] = []
        for j, c_state in enumerate(curr_cands):
            u_cost = _node_cost(c_state, limits, curr_pref, w)
            best_val = math.inf
            best_i = 0
            c_tag = curr_tags[j]
            for i, p_state in enumerate(prev_cands):
                val = dp[i] + _transition_cost(p_state, c_state, prev_tags[i], c_tag, w)
                if val < best_val:
                    best_val = val
                    best_i = i
            new_dp.append(best_val + u_cost)
            row_bp.append(best_i)
        dp = new_dp
        back.append(row_bp)

    chosen = [0] * n_steps
    last_idx = min(range(len(dp)), key=dp.__getitem__)
    chosen[-1] = last_idx
    for t in range(n_steps - 2, -1, -1):
        chosen[t] = back[t][chosen[t + 1]]
    return chosen


def enumerate_2rotary_candidates(
    branches: Sequence[tuple[float, float]],
    limit_1: LimitPair,
    limit_2: LimitPair,
    *,
    ref_1: float = 0.0,
    ref_2: float = 0.0,
    max_wraps: int = 2,
    wrap_q1: bool = False,
) -> tuple[list[tuple[float, float]], list[int]]:
    """Expand base ``(q1, q2)`` branches over ``2*pi*m`` wraps inside soft limits."""
    cands: list[tuple[float, float]] = []
    tags: list[int] = []
    for tag, (q1_base, q2_base) in enumerate(branches):
        q1_vals = _expand_axis_wraps(q1_base, limit_1, ref_1, max_wraps if wrap_q1 else 0)
        q2_vals = _expand_axis_wraps(q2_base, limit_2, ref_2, max_wraps)
        for q1 in q1_vals:
            for q2 in q2_vals:
                cands.append((q1, q2))
                tags.append(tag)
    return cands, tags


def _expand_axis_wraps(
    base: float, limit: LimitPair, ref: float, max_wraps: int
) -> list[float]:
    two_pi = 2.0 * math.pi
    center = round((ref - base) / two_pi) if max_wraps > 0 else 0
    vals: list[float] = []
    for k in range(center - max_wraps, center + max_wraps + 1):
        cand = base + two_pi * k
        if _in_soft_limits(cand, limit):
            vals.append(cand)
    return vals


def solve_viterbi_2rotary(
    branches_seq: Sequence[Sequence[tuple[float, float]]],
    limit_1: LimitPair,
    limit_2: LimitPair,
    *,
    preferred_q2_seq: Sequence[float | None] | None = None,
    weights: ViterbiWeights | None = None,
    max_wraps: int = 2,
    wrap_q1: bool = False,
) -> list[tuple[float, float]]:
    """Solve globally smooth ``(q1, q2)`` trajectory across multi-branch rotary steps."""
    if not branches_seq:
        return []
    cands_seq: list[list[tuple[float, float]]] = []
    tags_seq: list[list[int]] = []
    pref_seq: list[tuple[float | None, float | None] | None] = []
    ref_1 = 0.0
    ref_2 = 0.0
    for idx, branches in enumerate(branches_seq):
        pref_2 = None if preferred_q2_seq is None else preferred_q2_seq[idx]
        cur_ref2 = ref_2 if pref_2 is None else pref_2
        cands, tags = enumerate_2rotary_candidates(
            branches,
            limit_1,
            limit_2,
            ref_1=ref_1,
            ref_2=cur_ref2,
            max_wraps=max_wraps,
            wrap_q1=wrap_q1,
        )
        if not cands:
            cands, tags = _clamped_fallback_candidates(branches, limit_1, limit_2, ref_1, cur_ref2)
        cands_seq.append(cands)
        tags_seq.append(tags)
        pref_seq.append(None if pref_2 is None else (None, pref_2))
        nearest = min(cands, key=lambda pair: abs(pair[0] - ref_1) + abs(pair[1] - cur_ref2))
        ref_1, ref_2 = nearest
    w = weights or ViterbiWeights(joint_weights=(1.0, 1.0))
    chosen = solve_viterbi_njoint(
        cands_seq,
        branch_tags_seq=tags_seq,
        limits=(limit_1, limit_2),
        preferred_seq=pref_seq,
        weights=w,
    )
    return [cands_seq[t][chosen[t]] for t in range(len(branches_seq))]


def _clamp_val(val: float, limit: LimitPair) -> float:
    lo, hi = limit
    if lo is not None and val < lo:
        return lo
    if hi is not None and val > hi:
        return hi
    return val


def _clamped_fallback_candidates(
    branches: Sequence[tuple[float, float]],
    limit_1: LimitPair,
    limit_2: LimitPair,
    ref_1: float,
    ref_2: float,
) -> tuple[list[tuple[float, float]], list[int]]:
    two_pi = 2.0 * math.pi
    cands: list[tuple[float, float]] = []
    tags: list[int] = []
    for tag, (q1_b, q2_b) in enumerate(branches):
        q1_c = _clamp_val(q1_b, limit_1)
        q2_u = q2_b + two_pi * round((ref_2 - q2_b) / two_pi)
        q2_c = _clamp_val(q2_u, limit_2)
        cands.append((q1_c, q2_c))
        tags.append(tag)
    if not cands:
        return [(_clamp_val(ref_1, limit_1), _clamp_val(ref_2, limit_2))], [0]
    return cands, tags


__all__ = [
    "LimitPair",
    "ViterbiWeights",
    "enumerate_2rotary_candidates",
    "solve_viterbi_2rotary",
    "solve_viterbi_njoint",
]
