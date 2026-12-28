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


def _part_nozzle_axes(
    a_deg: np.ndarray,
    c_deg: np.ndarray,
    architecture: str = "corexy_ac",
    b_deg: np.ndarray | None = None,
) -> np.ndarray:
    """Compute unit upward tool axis ``up_part`` (tip -> hotend) per machine architecture.

    At vertical zero pose, ``up_part = (0, 0, +1)``.
    - AC trunnion (``corexy_ac`` / ``i3_ac`` / ``own_ac``): ``Rz(-C) @ Rx(-A) @ [0, 0, 1]``
    - BC head-table (``head_table_bc``): ``Rz(-C) @ Ry(B) @ [0, 0, 1]``
    - 6-axis robot (``robotic_arm_6axis``): ZYX RPY ``Rz(C) @ Ry(B) @ Rx(A) @ [0, 0, 1]``
    """
    if architecture == "head_table_bc":
        br = np.deg2rad(a_deg)
        cr = np.deg2rad(c_deg)
        sb, cb = np.sin(br), np.cos(br)
        sc, cc = np.sin(cr), np.cos(cr)
        return np.ascontiguousarray(np.column_stack((sb * cc, -sb * sc, cb)), dtype=np.float64)
    if architecture == "robotic_arm_6axis":
        ar = np.deg2rad(a_deg)
        br = np.deg2rad(b_deg if b_deg is not None else np.zeros_like(a_deg))
        cr = np.deg2rad(c_deg)
        ca, sa = np.cos(ar), np.sin(ar)
        cb, sb = np.cos(br), np.sin(br)
        cc, sc = np.cos(cr), np.sin(cr)
        ux = cc * sb * ca + sc * sa
        uy = sc * sb * ca - cc * sa
        uz = cb * ca
        return np.ascontiguousarray(np.column_stack((ux, uy, uz)), dtype=np.float64)
    ar = np.deg2rad(a_deg)
    cr = np.deg2rad(c_deg)
    sa, ca = np.sin(ar), np.cos(ar)
    sc, cc = np.sin(cr), np.cos(cr)
    return np.ascontiguousarray(np.column_stack((sa * sc, sa * cc, ca)), dtype=np.float64)


def _check_singularities(m: _MotionArrays, architecture: str = "corexy_ac") -> tuple[list[SimIssue], set[int]]:
    issues: list[SimIssue] = []
    alerts: set[int] = set()
    if m.n < 2:
        return issues, alerts
    da = np.abs(np.diff(m.a_deg))
    dc = np.abs(np.diff(m.c_deg))
    a_mid = 0.5 * (np.abs(m.a_deg[:-1]) + np.abs(m.a_deg[1:]))
    ds = np.linalg.norm(m.ends[1:] - m.starts[1:], axis=1)
    is_dep_move = m.is_dep[1:] != 0
    # During deposition, pole flips & rotary jumps leave surface blemishes or stall axes.
    pole_flip = (a_mid <= 6.0) & (dc >= 30.0) & is_dep_move
    dep_jump = ((dc >= 45.0) | (da >= 30.0)) & is_dep_move & (ds > 1.0e-4)
    # During air travel, only flag large unsubdivided single-chord rotary sweeps.
    air_jump = (~is_dep_move) & ((dc >= 65.0) | (da >= 45.0)) & (ds > 1.0e-4)
    sing_mask = pole_flip | dep_jump | air_jump
    ax_lbl = "B" if architecture == "head_table_bc" else "A"
    last = -20
    for idx in np.flatnonzero(sing_mask):
        step = int(idx) + 1
        alerts.add(step)
        if step - last < 8 and len(issues) >= 16:
            continue
        last = step
        is_pole = bool(pole_flip[idx])
        is_air = bool(air_jump[idx])
        if is_pole:
            t_zh, t_en, sev = "奇异点 / C 轴翻转", "Pole Singularity / C-Flip", "error" if dc[idx] >= 70.0 else "warning"
        elif is_air:
            t_zh, t_en, sev = "空移旋转跨步过大", "Large Air-Travel Rotary Sweep", "warning"
        else:
            t_zh, t_en = "旋转姿态突变", "Rotary Attitude Jump"
            sev = "error" if (dc[idx] >= 70.0 or da[idx] >= 45.0) else "warning"
        issues.append(
            SimIssue(
                step_index=step,
                line_number=int(m.lines[step]),
                layer=int(m.layers[step]),
                kind="singularity",
                severity=sev,
                title_zh=t_zh,
                title_en=t_en,
                detail_zh=f"{ax_lbl}={m.a_deg[step]:.1f}°, Δ{ax_lbl}={da[idx]:.1f}°, ΔC={dc[idx]:.1f}°",
                detail_en=f"{ax_lbl}={m.a_deg[step]:.1f}°, d{ax_lbl}={da[idx]:.1f}°, dC={dc[idx]:.1f}°",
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
    up_axes: np.ndarray | None = None,
    nozzle_length_mm: float = 12.5,
) -> tuple[list[SimIssue], list[SimIssue], set[int]]:
    if architecture == "robotic_arm_6axis" and up_axes is not None:
        from .robot_arm_sim_check import check_robot_arm_motion

        return check_robot_arm_motion(
            m.ends, up_axes, m.is_dep, m.layers, m.lines,
            machine_profile, SimIssue, tool_length_mm=nozzle_length_mm,
        )
    sing_issues, a1 = _check_singularities(m, architecture)
    limit_issues, a2 = _check_axis_limits(m, machine_profile, architecture)
    return sing_issues, limit_issues, a1 | a2


def _nozzle_profile_array(nozzle_profile: Any | None) -> np.ndarray:
    pts = getattr(nozzle_profile, "outer_profile_rz_mm", None)
    if not pts or len(pts) < 2:
        pts = _DEFAULT_NOZZLE_RZ
    z_min = min(float(z) for _, z in pts)
    arr = [(max(0.0, float(r)), float(z) - z_min) for r, z in pts]
    noz_top = max(z for _, z in arr)
    # Include conservative heater-block clearance collar above nozzle cone.
    arr.append((8.5, noz_top + 2.0))
    arr.append((9.5, noz_top + 11.0))
    return np.ascontiguousarray(arr, dtype=np.float64)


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


def _decimate_ipw_stream(
    pos: np.ndarray,
    ax: np.ndarray,
    dep_v: np.ndarray,
    rad_v: np.ndarray,
    step_map: np.ndarray,
    max_chord_mm: float = 1.2,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Subsample dense smooth runs while preserving deposition flips and turns."""
    nv = len(pos)
    if nv <= 80_000:
        return pos, ax, dep_v, rad_v, step_map
    chord = 2.0 if nv > 150_000 else max_chord_mm
    keep = np.zeros(nv, dtype=bool)
    keep[0] = True
    keep[-1] = True
    dep_flip = dep_v[1:] != dep_v[:-1]
    keep[1:] |= dep_flip
    keep[:-1] |= dep_flip
    ax_turn = np.einsum("ij,ij->i", ax[1:], ax[:-1]) < 0.9962
    keep[1:] |= ax_turn
    seg = pos[1:] - pos[:-1]
    seg_len = np.linalg.norm(seg, axis=1)
    keep[1:] |= seg_len >= chord
    if nv >= 3:
        inv_l = 1.0 / np.maximum(seg_len, 1.0e-12)
        u_dir = seg * inv_l[:, None]
        dir_turn = np.einsum("ij,ij->i", u_dir[1:], u_dir[:-1]) < 0.9945
        keep[1:-1] |= dir_turn
    cum_s = np.cumsum(seg_len)
    bins = np.floor(cum_s / chord).astype(np.int64)
    keep[1:] |= np.concatenate(([True], bins[1:] != bins[:-1]))
    idx = np.flatnonzero(keep)
    return (
        np.ascontiguousarray(pos[idx], dtype=np.float64),
        np.ascontiguousarray(ax[idx], dtype=np.float64),
        np.ascontiguousarray(dep_v[idx], dtype=np.uint8),
        np.ascontiguousarray(rad_v[idx], dtype=np.float64),
        np.ascontiguousarray(step_map[idx], dtype=np.int64),
    )


def _build_ipw_vertex_stream(
    m: _MotionArrays, down_axes: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """Build the contiguous vertex polyline expected by C++ ``native_ipw_collisions``.

    In the native kernel, edge ``j -> j+1`` deposits material iff ``dep_v[j+1] != 0``
    from ``pos[j]`` to ``pos[j+1]``. Passing segment ``(starts, ends)`` directly caused
    an off-by-one shift that extruded solid spikes along preceding ``G0`` travel moves.
    """
    n = m.n
    pos: np.ndarray = np.empty((n + 1, 3), dtype=np.float64)
    pos[0], pos[1:] = m.starts[0], m.ends
    ax: np.ndarray = np.empty((n + 1, 3), dtype=np.float64)
    ax[0], ax[1:] = down_axes[0], down_axes
    dep_v: np.ndarray = np.zeros(n + 1, dtype=np.uint8)
    dep_v[1:] = m.is_dep
    rad_v: np.ndarray = np.empty(n + 1, dtype=np.float64)
    rad_v[0], rad_v[1:] = m.bead_rad[0], m.bead_rad
    step_map: np.ndarray = np.empty(n + 1, dtype=np.int64)
    step_map[0], step_map[1:] = 0, np.arange(n, dtype=np.int64)
    gap_idx = np.flatnonzero(np.any(np.abs(m.starts[1:] - m.ends[:-1]) > 1.0e-6, axis=1)) + 1
    if gap_idx.size > 0:
        ins = gap_idx + 1
        pos = np.insert(pos, ins, m.starts[gap_idx], axis=0)
        ax = np.insert(ax, ins, down_axes[gap_idx], axis=0)
        dep_v = np.insert(dep_v, ins, np.zeros(gap_idx.size, dtype=np.uint8), axis=0)
        rad_v = np.insert(rad_v, ins, m.bead_rad[gap_idx], axis=0)
        step_map = np.insert(step_map, ins, gap_idx, axis=0)
    pos, ax, dep_v, rad_v, step_map = _decimate_ipw_stream(pos, ax, dep_v, rad_v, step_map)
    sample_err = 0.25 if len(pos) <= 60_000 else (0.5 if len(pos) <= 150_000 else 0.75)
    return pos, ax, dep_v, rad_v, step_map, sample_err


def _check_ipw_collisions(
    m: _MotionArrays,
    axes: np.ndarray,
    nozzle_rz: np.ndarray,
    is_cancelled: CancelFn | None,
    progress: ProgressFn | None = None,
) -> tuple[list[SimIssue], set[int]]:
    issues: list[SimIssue] = []
    alerts: set[int] = set()
    upper = nozzle_rz[nozzle_rz[:, 1] >= 0.8]
    if upper.shape[0] < 2:
        return issues, alerts

    # Negate upward axes: native_ipw_collisions expects downward extrusion vector.
    down_axes = np.ascontiguousarray(-axes, dtype=np.float64)
    pos, ax, dep_v, rad_v, step_map, sample_err = _build_ipw_vertex_stream(m, down_axes)
    total_ckpts = max(1, (len(pos) - 1 + 2047) // 2048)
    state = [0, 68]

    def _ckpt() -> None:
        if is_cancelled is not None and is_cancelled():
            raise QuickSimCancelled("Simulation cancelled")
        state[0] += 1
        pct = min(94, 68 + int(26 * state[0] / total_ckpts))
        if progress is not None and pct > state[1]:
            state[1] = pct
            progress(pct, "collision")

    native_out = native_ipw_collisions(
        pos, ax, pos, ax, dep_v, rad_v,
        np.ascontiguousarray(upper, dtype=np.float64),
        np.empty((0, 6), dtype=np.float64), np.empty((0,), dtype=np.uint8),
        sample_err, True, False, _ckpt,
    )
    if native_out is None:
        return issues, alerts
    last_ipw = -20
    for _kind, right_idx, target_idx, _seg_idx in native_out[1]:
        step = int(step_map[min(int(right_idx), len(step_map) - 1)])
        alerts.add(step)
        if step - last_ipw < 12:
            continue
        last_ipw = step
        hit_step = int(step_map[min(int(target_idx), len(step_map) - 1)])
        issues.append(SimIssue(
            step_index=step, line_number=int(m.lines[step]), layer=int(m.layers[step]),
            kind="collision", severity="error",
            title_zh="喷嘴与已沉积层干涉", title_en="Nozzle-Material Collision",
            detail_zh=f"喷嘴锥体撞击第 {int(m.layers[hit_step])} 层已打印料条",
            detail_en=f"Nozzle cone interferes with deposited bead on layer {int(m.layers[hit_step])}",
            tcp_xyz=(float(m.ends[step, 0]), float(m.ends[step, 1]), float(m.ends[step, 2])),
            a_deg=float(m.a_deg[step]), c_deg=float(m.c_deg[step]),
        ))
    return issues, alerts


def _check_table_and_ipw_collisions(
    m: _MotionArrays,
    axes: np.ndarray,
    nozzle_rz: np.ndarray,
    is_cancelled: CancelFn | None,
    progress: ProgressFn | None = None,
) -> tuple[list[SimIssue], set[int]]:
    if m.n < 2:
        return [], set()
    t_issues, t_alerts = _check_table_collisions(m, axes, nozzle_rz)
    i_issues, i_alerts = _check_ipw_collisions(m, axes, nozzle_rz, is_cancelled, progress)
    return [*t_issues, *i_issues], t_alerts | i_alerts


def _make_sim_report(
    motion: _MotionArrays,
    sing_issues: list[SimIssue],
    limit_issues: list[SimIssue],
    coll_issues: list[SimIssue],
    alerts: set[int],
    elapsed_s: float,
) -> QuickSimReport:
    # Balanced per-category quota so early collisions never starve singularities or limits.
    balanced = sorted(
        (*coll_issues[:90], *sing_issues[:70], *limit_issues[:60]),
        key=lambda it: it.step_index,
    )
    has_err = bool(coll_issues or limit_issues or any(i.severity == "error" for i in sing_issues))
    status = "fail" if has_err else ("warning" if sing_issues else "pass")
    return QuickSimReport(
        checked_steps=motion.n,
        singularity_count=len(sing_issues),
        limit_count=len(limit_issues),
        collision_count=len(coll_issues),
        issues=tuple(balanced),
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
    """Run full 5-axis/6-axis singularity, limit, and nozzle collision checks on *preview*."""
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
            0, 0, 0, 0, (), frozenset(), time.perf_counter() - started, "pass", (0.0, 0.0), (0.0, 0.0)
        )
    b_col: np.ndarray | None = None
    if architecture == "robotic_arm_6axis" and preview.timeline_arrays is not None:
        rot = preview.timeline_arrays.rotary_ends
        if rot.ndim == 2 and rot.shape[1] >= 2:
            b_col = np.where(np.isfinite(rot[:, 1]), rot[:, 1], 0.0).astype(np.float64)
    axes = _part_nozzle_axes(motion.a_deg, motion.c_deg, architecture=architecture, b_deg=b_col)
    noz_len = float(getattr(nozzle_profile, "length_mm", None) or 12.5)
    _emit(38, "singularity")
    sing_issues, limit_issues, alerts1 = _check_singularities_and_limits(
        motion, machine_profile, architecture, up_axes=axes, nozzle_length_mm=noz_len
    )
    _emit(68, "collision")
    nozzle_rz = _nozzle_profile_array(nozzle_profile)
    coll_issues, alerts2 = _check_table_and_ipw_collisions(
        motion, axes, nozzle_rz, is_cancelled, progress
    )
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
