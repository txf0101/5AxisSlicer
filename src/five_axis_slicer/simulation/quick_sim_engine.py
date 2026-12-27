"""Fast 5-axis singularity, axis-limit, and nozzle-collision verification engine.

Operates directly on any ``GCodePreview`` (from Step 4 slicing or an imported
``.gcode`` file), using the active ``MachineProfile`` and ``NozzleProfile`` and
accelerating incremental IPW / table-collision checks with the C++17 native kernel.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from .._native_accel import native_ipw_collisions
from ..gcode_preview import (
    DEFAULT_BEAD_WIDTH,
    DEFAULT_LAYER_HEIGHT,
    MOVE_CODES,
    GCodePreview,
)

ProgressFn = Callable[[int, str], None]
CancelFn = Callable[[], bool]

_DEFAULT_NOZZLE_RZ: tuple[tuple[float, float], ...] = (
    (0.35, 0.0),
    (1.4, 2.2),
    (3.2, 5.8),
    (3.6, 8.2),
    (2.6, 13.0),
)


class QuickSimCancelled(RuntimeError):
    """Raised when the user cancels a running Step 5 simulation check."""


@dataclass(frozen=True, slots=True)
class SimIssue:
    step_index: int
    line_number: int
    layer: int
    kind: str  # "singularity" | "limit" | "collision"
    severity: str  # "error" | "warning"
    title_zh: str
    title_en: str
    detail_zh: str
    detail_en: str
    tcp_xyz: tuple[float, float, float]
    a_deg: float
    c_deg: float


@dataclass(frozen=True, slots=True)
class QuickSimReport:
    checked_steps: int
    singularity_count: int
    limit_count: int
    collision_count: int
    issues: tuple[SimIssue, ...]
    alert_steps: frozenset[int]
    elapsed_s: float
    status: str  # "pass" | "warning" | "fail"
    a_range: tuple[float, float]
    c_range: tuple[float, float]


@dataclass(slots=True)
class _MotionArrays:
    n: int
    starts: np.ndarray
    ends: np.ndarray
    a_deg: np.ndarray
    c_deg: np.ndarray
    layers: np.ndarray
    lines: np.ndarray
    is_dep: np.ndarray
    feeds: np.ndarray
    bead_rad: np.ndarray


def _extract_from_sequence(steps: Any) -> _MotionArrays:
    n = len(steps)
    if n == 0:
        e3 = np.empty((0, 3), dtype=np.float64)
        e1 = np.empty((0,), dtype=np.float64)
        ei = np.empty((0,), dtype=np.int32)
        return _MotionArrays(0, e3, e3, e1, e1, ei, ei, np.empty((0,), dtype=np.uint8), e1, e1)
    starts = np.asarray([s.start for s in steps], dtype=np.float64).reshape((n, 3))
    ends = np.asarray([s.end for s in steps], dtype=np.float64).reshape((n, 3))
    a_deg = np.fromiter(
        (float(s.rotary_end.get("A", 0.0)) for s in steps), dtype=np.float64, count=n
    )
    c_deg = np.fromiter(
        (float(s.rotary_end.get("C", 0.0)) for s in steps), dtype=np.float64, count=n
    )
    layers = np.fromiter((int(s.layer) for s in steps), dtype=np.int32, count=n)
    lines = np.fromiter((int(s.line_number) for s in steps), dtype=np.int32, count=n)
    is_dep = np.fromiter(
        (1 if s.move_type == "extrude" else 0 for s in steps), dtype=np.uint8, count=n
    )
    feeds = np.fromiter((float(s.feedrate or 1800.0) for s in steps), dtype=np.float64, count=n)
    bead_rad = np.fromiter(
        (
            0.5 * max(float(s.width or DEFAULT_BEAD_WIDTH), float(s.height or DEFAULT_LAYER_HEIGHT))
            for s in steps
        ),
        dtype=np.float64,
        count=n,
    )
    return _MotionArrays(n, starts, ends, a_deg, c_deg, layers, lines, is_dep, feeds, bead_rad)


def _extract_motion_arrays(preview: GCodePreview) -> _MotionArrays:
    ta = preview.timeline_arrays
    if ta is not None and ta.count > 0:
        n = ta.count
        rot = ta.rotary_ends
        cols = int(rot.shape[1]) if rot.ndim == 2 else 0
        if cols >= 1:
            a_col = np.where(np.isfinite(rot[:, 0]), rot[:, 0], 0.0).astype(np.float64)
            if cols >= 2 and not bool(np.any(np.abs(a_col) > 1e-6)):
                b_col = np.where(np.isfinite(rot[:, 1]), rot[:, 1], 0.0).astype(np.float64)
                a_deg = b_col if bool(np.any(np.abs(b_col) > 1e-6)) else a_col
            else:
                a_deg = a_col
        else:
            a_deg = np.zeros(n, dtype=np.float64)
        if cols >= 3:
            c_deg = np.where(np.isfinite(rot[:, 2]), rot[:, 2], 0.0).astype(np.float64)
        else:
            c_deg = np.zeros(n, dtype=np.float64)
        w = np.where(np.isfinite(ta.widths) & (ta.widths > 0.02), ta.widths, DEFAULT_BEAD_WIDTH)
        h = np.where(
            np.isfinite(ta.heights) & (ta.heights > 0.01), ta.heights, DEFAULT_LAYER_HEIGHT
        )
        return _MotionArrays(
            n=n,
            starts=np.asarray(ta.starts, dtype=np.float64),
            ends=np.asarray(ta.ends, dtype=np.float64),
            a_deg=a_deg,
            c_deg=c_deg,
            layers=np.asarray(ta.layers, dtype=np.int32),
            lines=np.asarray(ta.line_numbers, dtype=np.int32),
            is_dep=(ta.move_codes == MOVE_CODES["extrude"]).astype(np.uint8),
            feeds=np.where(
                np.isfinite(ta.feedrates) & (ta.feedrates > 1.0), ta.feedrates, 1800.0
            ).astype(np.float64),
            bead_rad=(0.5 * np.maximum(w, h)).astype(np.float64),
        )
    return _extract_from_sequence(preview.timeline if preview.timeline else preview.segments)


def _part_nozzle_axes(a_deg: np.ndarray, c_deg: np.ndarray) -> np.ndarray:
    """Compute unit upward tool axis ``up_part`` (tip -> hotend) via Rz(-C) @ Rx(-A) @ [0, 0, +1].

    Matches ``fixed_machine_nozzle_axis = (0, 0, -1)``: when A=0°, C=0°, ``up_part = (0, 0, +1)``.
    """
    ar = np.deg2rad(a_deg)
    cr = np.deg2rad(c_deg)
    sa, ca = np.sin(ar), np.cos(ar)
    sc, cc = np.sin(cr), np.cos(cr)
    return np.ascontiguousarray(np.column_stack((sa * sc, sa * cc, ca)), dtype=np.float64)


def _check_singularities(m: _MotionArrays) -> tuple[list[SimIssue], set[int]]:
    issues: list[SimIssue] = []
    alerts: set[int] = set()
    if m.n < 2:
        return issues, alerts
    da = np.abs(np.diff(m.a_deg))
    dc = np.abs(np.diff(m.c_deg))
    a_mid = 0.5 * (np.abs(m.a_deg[:-1]) + np.abs(m.a_deg[1:]))
    ds = np.linalg.norm(m.ends[1:] - m.starts[1:], axis=1)
    active_move = (m.is_dep[1:] != 0) | (ds > 1.0e-4)
    pole_flip = (a_mid <= 6.0) & (dc >= 30.0) & active_move
    sing_mask = pole_flip | ((dc >= 45.0) & (ds > 1.0e-4)) | ((da >= 30.0) & (ds > 1.0e-4))
    last = -20
    for idx in np.flatnonzero(sing_mask):
        step = int(idx) + 1
        alerts.add(step)
        if step - last < 8 and len(issues) >= 12:
            continue
        last = step
        is_pole = bool(pole_flip[idx])
        issues.append(
            SimIssue(
                step_index=step,
                line_number=int(m.lines[step]),
                layer=int(m.layers[step]),
                kind="singularity",
                severity="error" if (dc[idx] >= 70.0 or da[idx] >= 45.0) else "warning",
                title_zh="奇异点 / C 轴翻转" if is_pole else "旋转姿态突变",
                title_en="Pole Singularity / C-Flip" if is_pole else "Rotary Attitude Jump",
                detail_zh=f"A={m.a_deg[step]:.1f}°, ΔA={da[idx]:.1f}°, ΔC={dc[idx]:.1f}°",
                detail_en=f"A={m.a_deg[step]:.1f}°, dA={da[idx]:.1f}°, dC={dc[idx]:.1f}°",
                tcp_xyz=(float(m.ends[step, 0]), float(m.ends[step, 1]), float(m.ends[step, 2])),
                a_deg=float(m.a_deg[step]),
                c_deg=float(m.c_deg[step]),
            )
        )
    return issues, alerts


def _joint_limit_deg(joint: Any | None, side: str, default: float) -> float:
    val = None if joint is None else getattr(joint, f"soft_limit_{side}", None)
    if val is None:
        return default
    fval = float(val)
    return math.degrees(fval) if abs(fval) < 7.0 else fval


def _check_c_limits(
    m: _MotionArrays,
    joint_map: dict[str, Any],
    issues: list[SimIssue],
    alerts: set[int],
) -> None:
    c_joint = joint_map.get("C")
    if (
        c_joint is not None
        and getattr(c_joint, "soft_limit_min", None) is None
        and getattr(c_joint, "soft_limit_max", None) is None
    ):
        return
    c_lo = -360.0 if (c_joint is None or c_joint.soft_limit_min is None) else math.degrees(float(c_joint.soft_limit_min))
    c_hi = 360.0 if (c_joint is None or c_joint.soft_limit_max is None) else math.degrees(float(c_joint.soft_limit_max))
    bad_c = (m.c_deg < c_lo - 1e-4) | (m.c_deg > c_hi + 1e-4)
    last_c = -20
    for idx in np.flatnonzero(bad_c):
        step = int(idx)
        alerts.add(step)
        if step - last_c < 10:
            continue
        last_c = step
        issues.append(
            SimIssue(
                step_index=step,
                line_number=int(m.lines[step]),
                layer=int(m.layers[step]),
                kind="limit",
                severity="error",
                title_zh="C 轴超限（热床导线缠绕风险）",
                title_en="C-Axis Limit Exceeded (Cable Twist Risk)",
                detail_zh=f"C={m.c_deg[step]:.1f}° 超出 [{c_lo:.1f}°, {c_hi:.1f}°]",
                detail_en=f"C={m.c_deg[step]:.1f}° outside [{c_lo:.1f}°, {c_hi:.1f}°]",
                tcp_xyz=(float(m.ends[step, 0]), float(m.ends[step, 1]), float(m.ends[step, 2])),
                a_deg=float(m.a_deg[step]),
                c_deg=float(m.c_deg[step]),
            )
        )


def _check_axis_limits(
    m: _MotionArrays, machine_profile: Any | None, architecture: str = "corexy_ac"
) -> tuple[list[SimIssue], set[int]]:
    issues: list[SimIssue] = []
    alerts: set[int] = set()
    if m.n < 1:
        return issues, alerts
    joint_map = getattr(machine_profile, "joint_map", None) or {}
    axis_name = "B" if architecture == "head_table_bc" and "B" in joint_map else "A"
    t_joint = joint_map.get(axis_name)
    default_lim = 60.0 if axis_name == "B" else 95.0
    a_lo = _joint_limit_deg(t_joint, "min", -default_lim)
    a_hi = _joint_limit_deg(t_joint, "max", default_lim)
    bad_a = (m.a_deg < a_lo - 1e-4) | (m.a_deg > a_hi + 1e-4)
    last = -20
    for idx in np.flatnonzero(bad_a):
        step = int(idx)
        alerts.add(step)
        if step - last < 10:
            continue
        last = step
        issues.append(
            SimIssue(
                step_index=step,
                line_number=int(m.lines[step]),
                layer=int(m.layers[step]),
                kind="limit",
                severity="error",
                title_zh=f"{axis_name} 轴超限",
                title_en=f"{axis_name}-Axis Limit Exceeded",
                detail_zh=f"{axis_name}={m.a_deg[step]:.1f}° 超出 [{a_lo:.1f}°, {a_hi:.1f}°]",
                detail_en=f"{axis_name}={m.a_deg[step]:.1f}° outside [{a_lo:.1f}°, {a_hi:.1f}°]",
                tcp_xyz=(float(m.ends[step, 0]), float(m.ends[step, 1]), float(m.ends[step, 2])),
                a_deg=float(m.a_deg[step]),
                c_deg=float(m.c_deg[step]),
            )
        )
    _check_c_limits(m, joint_map, issues, alerts)
    return issues, alerts


def _check_singularities_and_limits(
    m: _MotionArrays,
    machine_profile: Any | None,
    architecture: str = "corexy_ac",
) -> tuple[list[SimIssue], list[SimIssue], set[int]]:
    sing_issues, a1 = _check_singularities(m)
    limit_issues, a2 = _check_axis_limits(m, machine_profile, architecture)
    return sing_issues, limit_issues, a1 | a2


def _nozzle_profile_array(nozzle_profile: Any | None) -> np.ndarray:
    pts = getattr(nozzle_profile, "outer_profile_rz_mm", None)
    if not pts or len(pts) < 2:
        pts = _DEFAULT_NOZZLE_RZ
    z_min = min(float(z) for _, z in pts)
    return np.ascontiguousarray(
        [(max(0.0, float(r)), float(z) - z_min) for r, z in pts], dtype=np.float64
    )


def _check_table_collisions(
    m: _MotionArrays, axes: np.ndarray, nozzle_rz: np.ndarray
) -> tuple[list[SimIssue], set[int]]:
    """Check nozzle outer rings against the finite cylindrical C-axis rotary chuck."""
    issues: list[SimIssue] = []
    alerts: set[int] = set()
    part_r_xy = float(np.max(np.hypot(m.ends[:, 0], m.ends[:, 1]))) if m.n else 40.0
    chuck_r = max(35.0, min(85.0, max(32.0, part_r_xy * 0.62)))
    z_table = min(0.0, float(np.min(m.ends[:, 2]))) - 0.15
    chuck_bottom = z_table - 18.0
    tip = m.ends
    axis_z = axes[:, 2]
    sin_tilt = np.sqrt(np.maximum(0.0, 1.0 - axis_z * axis_z))
    worst_pen: np.ndarray = np.zeros(m.n, dtype=np.float64)
    for r_ring, z_ring in nozzle_rz:
        cx = tip[:, 0] + z_ring * axes[:, 0]
        cy = tip[:, 1] + z_ring * axes[:, 1]
        ring_min_z = tip[:, 2] + z_ring * axis_z - r_ring * sin_tilt
        ring_min_r = np.maximum(0.0, np.hypot(cx, cy) - r_ring)
        hit = (
            (ring_min_r < chuck_r - 0.2)
            & (ring_min_z >= chuck_bottom)
            & (ring_min_z < z_table - 0.12)
        )
        worst_pen = np.where(hit, np.maximum(worst_pen, z_table - ring_min_z), worst_pen).astype(
            np.float64, copy=False
        )
    last_tbl = -20
    for idx in np.flatnonzero(worst_pen > 0.12):
        step = int(idx)
        alerts.add(step)
        if step - last_tbl < 12 and len(issues) >= 15:
            continue
        last_tbl = step
        pen = float(worst_pen[step])
        issues.append(
            SimIssue(
                step_index=step,
                line_number=int(m.lines[step]),
                layer=int(m.layers[step]),
                kind="collision",
                severity="error",
                title_zh="喷嘴与转台卡盘碰撞",
                title_en="Nozzle-Chuck Collision",
                detail_zh=f"喷嘴外轮廓低于转台面 {pen:.2f} mm (A={m.a_deg[step]:.1f}°)",
                detail_en=f"Nozzle body penetrates rotary chuck by {pen:.2f} mm (A={m.a_deg[step]:.1f}°)",
                tcp_xyz=(float(m.ends[step, 0]), float(m.ends[step, 1]), float(m.ends[step, 2])),
                a_deg=float(m.a_deg[step]),
                c_deg=float(m.c_deg[step]),
            )
        )
    return issues, alerts


def _check_ipw_collisions(
    m: _MotionArrays, axes: np.ndarray, nozzle_rz: np.ndarray, is_cancelled: CancelFn | None
) -> tuple[list[SimIssue], set[int]]:
    issues: list[SimIssue] = []
    alerts: set[int] = set()
    upper = nozzle_rz[nozzle_rz[:, 1] >= 0.8]
    if upper.shape[0] < 2:
        return issues, alerts

    def _ckpt() -> None:
        if is_cancelled is not None and is_cancelled():
            raise QuickSimCancelled("Simulation cancelled")

    stride = max(1, m.n // 8_000)
    sub_pos = np.ascontiguousarray(m.ends[::stride], dtype=np.float64)
    sub_axes = np.ascontiguousarray(axes[::stride], dtype=np.float64)
    sample_err = 0.6 if stride > 1 else 0.15
    native_out = native_ipw_collisions(
        sub_pos,
        sub_axes,
        sub_pos,
        sub_axes,
        np.ascontiguousarray(m.is_dep[::stride], dtype=np.uint8),
        np.ascontiguousarray(m.bead_rad[::stride], dtype=np.float64),
        np.ascontiguousarray(upper, dtype=np.float64),
        np.empty((0, 6), dtype=np.float64),
        np.empty((0,), dtype=np.uint8),
        sample_err,
        True,
        False,
        _ckpt,
    )
    if native_out is None:
        return issues, alerts
    last_ipw = -20
    for _kind, right_idx, target_idx, _seg_idx in native_out[1]:
        step = min(m.n - 1, int(right_idx) * stride)
        alerts.add(step)
        if step - last_ipw < 12:
            continue
        last_ipw = step
        hit_step = min(m.n - 1, int(target_idx) * stride)
        issues.append(
            SimIssue(
                step_index=step,
                line_number=int(m.lines[step]),
                layer=int(m.layers[step]),
                kind="collision",
                severity="error",
                title_zh="喷嘴与已沉积层干涉",
                title_en="Nozzle-Material Collision",
                detail_zh=f"喷嘴锥体撞击第 {int(m.layers[hit_step])} 层已打印料条",
                detail_en=f"Nozzle cone interferes with deposited bead on layer {int(m.layers[hit_step])}",
                tcp_xyz=(float(m.ends[step, 0]), float(m.ends[step, 1]), float(m.ends[step, 2])),
                a_deg=float(m.a_deg[step]),
                c_deg=float(m.c_deg[step]),
            )
        )
    return issues, alerts


def _check_table_and_ipw_collisions(
    m: _MotionArrays,
    axes: np.ndarray,
    nozzle_rz: np.ndarray,
    is_cancelled: CancelFn | None,
) -> tuple[list[SimIssue], set[int]]:
    if m.n < 2:
        return [], set()
    t_issues, t_alerts = _check_table_collisions(m, axes, nozzle_rz)
    i_issues, i_alerts = _check_ipw_collisions(m, axes, nozzle_rz, is_cancelled)
    return [*t_issues, *i_issues], t_alerts | i_alerts


def _make_sim_report(
    motion: _MotionArrays,
    sing_issues: list[SimIssue],
    limit_issues: list[SimIssue],
    coll_issues: list[SimIssue],
    alerts: set[int],
    elapsed_s: float,
) -> QuickSimReport:
    all_issues = sorted((*sing_issues, *limit_issues, *coll_issues), key=lambda it: it.step_index)
    has_err = bool(coll_issues or limit_issues or any(i.severity == "error" for i in sing_issues))
    status = "fail" if has_err else ("warning" if sing_issues else "pass")
    return QuickSimReport(
        checked_steps=motion.n,
        singularity_count=len(sing_issues),
        limit_count=len(limit_issues),
        collision_count=len(coll_issues),
        issues=tuple(all_issues[:200]),
        alert_steps=frozenset(alerts),
        elapsed_s=elapsed_s,
        status=status,
        a_range=(float(np.min(motion.a_deg)), float(np.max(motion.a_deg))),
        c_range=(float(np.min(motion.c_deg)), float(np.max(motion.c_deg))),
    )


def run_quick_simulation(
    preview: GCodePreview,
    *,
    machine_profile: Any | None = None,
    nozzle_profile: Any | None = None,
    architecture: str = "corexy_ac",
    progress: ProgressFn | None = None,
    is_cancelled: CancelFn | None = None,
) -> QuickSimReport:
    """Run full 5-axis singularity, limit, and nozzle collision checks on *preview*."""
    started = time.perf_counter()

    def _emit(pct: int, msg: str) -> None:
        if is_cancelled is not None and is_cancelled():
            raise QuickSimCancelled("Simulation cancelled")
        if progress is not None:
            progress(pct, msg)

    _emit(12, "extract")
    motion = _extract_motion_arrays(preview)
    if motion.n == 0:
        return QuickSimReport(
            0,
            0,
            0,
            0,
            (),
            frozenset(),
            time.perf_counter() - started,
            "pass",
            (0.0, 0.0),
            (0.0, 0.0),
        )
    _emit(38, "singularity")
    sing_issues, limit_issues, alerts1 = _check_singularities_and_limits(
        motion, machine_profile, architecture
    )
    _emit(68, "collision")
    axes = _part_nozzle_axes(motion.a_deg, motion.c_deg)
    nozzle_rz = _nozzle_profile_array(nozzle_profile)
    coll_issues, alerts2 = _check_table_and_ipw_collisions(motion, axes, nozzle_rz, is_cancelled)
    _emit(100, "done")
    return _make_sim_report(
        motion,
        sing_issues,
        limit_issues,
        coll_issues,
        alerts1 | alerts2,
        time.perf_counter() - started,
    )


__all__ = ["QuickSimCancelled", "QuickSimReport", "SimIssue", "run_quick_simulation"]
