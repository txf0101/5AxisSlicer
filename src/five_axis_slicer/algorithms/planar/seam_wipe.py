"""Closed-loop Z-seam placement and wipe-on-retract helpers.

闭合轮廓接缝（Z-Seam）选点与回抽前擦嘴（Wipe）辅助模块：
- default：保持原始轮廓起点不变 / Preserve original loop start vertex.
- aligned：对齐到指定参考点最近顶点（如后侧隐藏接缝）/ Align seam to vertex nearest reference XY.
- sharpest_corner：隐藏在最尖锐转角处 / Hide seam at sharpest convex/concave corner.
- random：按层确定性伪随机分散接缝 / Deterministic per-layer pseudo-random seam placement.
"""

from __future__ import annotations

import hashlib
import math

SEAM_POSITIONS = ("default", "aligned", "sharpest_corner", "random")
_EPS = 1.0e-8


def rotate_loop_to_seam(
    loop_2d: tuple[tuple[float, float], ...],
    mode: str,
    *,
    layer_index: int = 0,
    reference_xy: tuple[float, float] = (0.0, 1.0e6),
) -> tuple[tuple[float, float], ...]:
    """Rotate a closed 2D loop so its start/end vertex matches the chosen seam rule.
    按指定接缝策略旋转闭合二维轮廓的起止顶点。
    """
    if mode not in SEAM_POSITIONS:
        raise ValueError(f"seam_position must be one of {SEAM_POSITIONS}")
    if mode == "default" or len(loop_2d) < 4:
        return loop_2d
    is_closed = math.dist(loop_2d[0], loop_2d[-1]) <= _EPS
    verts = list(loop_2d[:-1] if is_closed else loop_2d)
    if len(verts) < 3:
        return loop_2d
    idx = _choose_seam_index(verts, mode, layer_index=layer_index, reference_xy=reference_xy)
    rotated = verts[idx:] + verts[:idx]
    return tuple([*rotated, rotated[0]]) if is_closed else tuple(rotated)


def _choose_seam_index(
    verts: list[tuple[float, float]],
    mode: str,
    *,
    layer_index: int,
    reference_xy: tuple[float, float],
) -> int:
    n = len(verts)
    if mode == "aligned":
        return min(range(n), key=lambda i: math.dist(verts[i], reference_xy))
    if mode == "sharpest_corner":
        return min(range(n), key=lambda i: _corner_dot(verts[(i - 1) % n], verts[i], verts[(i + 1) % n]))
    # deterministic pseudo-random per layer / 按层确定性伪随机
    digest = hashlib.sha256(f"seam:{layer_index}:{n}".encode("ascii")).digest()
    return int.from_bytes(digest[:4], "big") % n


def _corner_dot(
    prev_p: tuple[float, float],
    curr_p: tuple[float, float],
    next_p: tuple[float, float],
) -> float:
    """Cosine of turn angle: smaller (closer to -1) means sharper corner.
    转角余弦值：越小（越接近 -1）表示拐角越尖锐。
    """
    ax, ay = curr_p[0] - prev_p[0], curr_p[1] - prev_p[1]
    bx, by = next_p[0] - curr_p[0], next_p[1] - curr_p[1]
    la, lb = math.hypot(ax, ay), math.hypot(bx, by)
    if la <= _EPS or lb <= _EPS:
        return 1.0
    return (ax * bx + ay * by) / (la * lb)


def wipe_points_along_loop(
    loop_2d: tuple[tuple[float, float], ...],
    wipe_distance_mm: float,
) -> tuple[tuple[float, float], ...]:
    """Trace forward along *loop_2d* for *wipe_distance_mm* without extrusion (wipe-on-retract).
    沿闭合轮廓起始方向无挤出续行指定距离，用于回抽前擦嘴泄压以减少拉丝。
    """
    if wipe_distance_mm <= _EPS or len(loop_2d) < 2:
        return ()
    remaining = wipe_distance_mm
    out: list[tuple[float, float]] = []
    for a, b in zip(loop_2d, loop_2d[1:], strict=False):
        seg = math.dist(a, b)
        if seg <= _EPS:
            continue
        if seg >= remaining:
            frac = remaining / seg
            out.append((a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac))
            break
        out.append(b)
        remaining -= seg
    return tuple(out)


def split_retract_lengths(
    retract_length_mm: float,
    relief_fraction: float = 0.8,
) -> tuple[float, float]:
    """Split a retract into pre-wipe pressure relief (default 80%) and post-wipe finish (20%)."""
    total = max(0.0, float(retract_length_mm))
    frac = max(0.0, min(1.0, float(relief_fraction)))
    relief = total * frac
    return relief, total - relief


__all__ = [
    "SEAM_POSITIONS",
    "rotate_loop_to_seam",
    "split_retract_lengths",
    "wipe_points_along_loop",
]
