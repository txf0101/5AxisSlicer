"""First-layer bed adhesion generators (Skirt & Brim) for planar and 5-axis builds.

首层热床粘附路径生成模块（Skirt 裙边 / Brim 边缘）：
- Skirt（裙边）：沿首层所有轮廓的凸包外扩指定距离，用于打印前排料稳压。
- Brim（边缘）：紧贴首层各外轮廓逐圈向外偏移，增大首层接触面积防止翘边。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math

from ...manufacturing.toolpath import GeneratedToolpath, ToolpathEvent, ToolpathPoint
from .region import PlanarSliceLayer

ADHESION_TYPES = ("none", "skirt", "brim")
_EPS = 1.0e-8


@dataclass(frozen=True, slots=True)
class AdhesionParameters:
    """Parameters for first-layer Skirt or Brim adhesion loops. / 首层裙边与边缘参数。"""

    adhesion_type: str = "skirt"
    line_count: int = 2
    skirt_distance_mm: float = 3.0
    bead_width_mm: float = 0.4
    layer_height_mm: float = 0.2
    deposition_feedrate_mm_min: float = 900.0
    travel_feedrate_mm_min: float = 2400.0
    retract_length_mm: float = 1.0

    def __post_init__(self) -> None:
        if self.adhesion_type not in ADHESION_TYPES:
            raise ValueError(f"adhesion_type must be one of {ADHESION_TYPES}")
        if self.line_count < 0:
            raise ValueError("line_count must be non-negative")
        for name in (
            "skirt_distance_mm",
            "bead_width_mm",
            "layer_height_mm",
            "deposition_feedrate_mm_min",
            "travel_feedrate_mm_min",
            "retract_length_mm",
        ):
            val = getattr(self, name)
            if not math.isfinite(val) or val < 0.0 or (name != "skirt_distance_mm" and val <= 0.0):
                raise ValueError(f"{name} must be finite and positive")


def generate_adhesion_toolpath(
    operation_id: str,
    first_layer: PlanarSliceLayer,
    params: AdhesionParameters,
) -> GeneratedToolpath:
    """Generate Skirt or Brim loops for *first_layer*. / 为首层切片生成裙边或边缘刀路。"""
    if params.adhesion_type == "none" or params.line_count == 0 or not first_layer.regions:
        return GeneratedToolpath(f"{operation_id}-adhesion", operation_id, points=(), events=())

    loops_2d = _build_adhesion_loops(first_layer, params)
    points: list[ToolpathPoint] = []
    events: list[ToolpathEvent] = []
    seq = 0
    z = first_layer.z_mm
    for loop in loops_2d:
        if len(loop) < 3:
            continue
        closed = loop if math.dist(loop[0], loop[-1]) <= _EPS else (*loop, loop[0])
        if points:
            events.append(_event(events, "retract", operation_id, first_layer.layer_id, seq, -params.retract_length_mm))
        t0 = _tangent_2d(closed[0], closed[1])
        seq += 1
        points.append(_pt(seq, operation_id, first_layer.layer_id, (closed[0][0], closed[0][1], z), t0, "travel", params, 0.0))
        events.append(_event(events, "prime", operation_id, first_layer.layer_id, seq, params.retract_length_mm))
        for prev_xy, curr_xy in zip(closed, closed[1:], strict=False):
            seg_len = math.dist(prev_xy, curr_xy)
            if seg_len <= _EPS:
                continue
            seq += 1
            vol = seg_len * params.bead_width_mm * params.layer_height_mm
            tan = _tangent_2d(prev_xy, curr_xy)
            points.append(_pt(seq, operation_id, first_layer.layer_id, (curr_xy[0], curr_xy[1], z), tan, "deposition", params, vol))
    return GeneratedToolpath(f"{operation_id}-adhesion", operation_id, points=tuple(points), events=tuple(events))


def prepend_adhesion_to_toolpath(
    adhesion: GeneratedToolpath,
    main_toolpath: GeneratedToolpath,
    *,
    retract_length_mm: float = 1.0,
) -> GeneratedToolpath:
    """Prepend adhesion points/events before *main_toolpath* with a clean retract transition.
    将首层粘附刀路前置拼接到主刀路之前，并自动补齐回抽过渡事件与连续序号。
    """
    if not adhesion.points:
        return main_toolpath
    offset = len(adhesion.points)
    events = list(adhesion.events)
    if main_toolpath.points:
        events.append(
            ToolpathEvent(
                f"event-adh-end-{len(events) + 1:05d}",
                "retract",
                main_toolpath.operation_id,
                "adhesion",
                adhesion.points[-1].layer_id,
                "adhesion",
                context={"sequence_index": offset, "extrusion_length_mm": -retract_length_mm},
            )
        )
    shifted_points = [
        replace(pt, point_id=f"point-{offset + i + 1:07d}")
        for i, pt in enumerate(main_toolpath.points)
    ]
    for ev in main_toolpath.events:
        ctx = dict(ev.context)
        if "sequence_index" in ctx:
            ctx["sequence_index"] = int(ctx["sequence_index"]) + offset
        events.append(
            replace(ev, event_id=f"event-{len(events) + 1:07d}", context=ctx)
        )
    return replace(
        main_toolpath,
        points=(*adhesion.points, *shifted_points),
        events=tuple(events),
    )


def _build_adhesion_loops(
    first_layer: PlanarSliceLayer,
    params: AdhesionParameters,
) -> list[tuple[tuple[float, float], ...]]:
    """Build outward-offset 2D loops for Skirt (convex hull) or Brim (unioned outward offset)."""
    loops: list[tuple[tuple[float, float], ...]] = []
    if params.adhesion_type == "skirt":
        all_pts = [(p[0], p[1]) for reg in first_layer.regions for p in reg.outer[:-1]]
        hull = _convex_hull_2d(all_pts)
        if len(hull) < 3:
            return loops
        for idx in range(params.line_count):
            dist = params.skirt_distance_mm + (idx + 0.5) * params.bead_width_mm
            loops.append(_offset_ccw_loop_outward(hull, dist))
        return loops
    return _build_unioned_brim_loops(first_layer, params)


def _build_unioned_brim_loops(
    first_layer: PlanarSliceLayer,
    params: AdhesionParameters,
) -> list[tuple[tuple[float, float], ...]]:
    """Generate Brim rings via outward polygon offset + union so adjacent islands merge cleanly."""
    from .support_geometry import PlanarSupportError, layer_shape, offset_shape, shape_regions

    loops: list[tuple[tuple[float, float], ...]] = []
    try:
        base_shape = layer_shape(first_layer)
        for idx in range(params.line_count):
            dist = (idx + 0.5) * params.bead_width_mm
            expanded = offset_shape(base_shape, dist)
            for reg in shape_regions(expanded, first_layer.z_mm, f"brim-{idx}"):
                loops.append(tuple((p[0], p[1]) for p in reg.outer[:-1]))
        if loops:
            return loops
    except (PlanarSupportError, ValueError, RuntimeError):
        loops.clear()
    for reg in first_layer.regions:
        outer = _ensure_ccw([(p[0], p[1]) for p in reg.outer[:-1]])
        if len(outer) < 3:
            continue
        for idx in range(params.line_count):
            loops.append(_offset_ccw_loop_outward(outer, (idx + 0.5) * params.bead_width_mm))
    return loops


def _convex_hull_2d(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Andrew's monotone chain 2D convex hull in CCW order. / 二维凸包（逆时针序）。"""
    pts = sorted(set(points))
    if len(pts) <= 2:
        return pts

    def _cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= _EPS:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= _EPS:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _ensure_ccw(loop: list[tuple[float, float]]) -> list[tuple[float, float]]:
    area2 = sum(
        a[0] * b[1] - b[0] * a[1]
        for a, b in zip(loop, [*loop[1:], loop[0]], strict=True)
    )
    return list(reversed(loop)) if area2 < 0.0 else list(loop)


def _offset_ccw_loop_outward(
    ccw_loop: list[tuple[float, float]],
    distance_mm: float,
) -> tuple[tuple[float, float], ...]:
    """Offset a CCW 2D polygon outward by *distance_mm* with miter clamping.
    将逆时针二维多边形向外偏移指定距离（带尖角斜接限幅）。
    """
    n = len(ccw_loop)
    out: list[tuple[float, float]] = []
    for i in range(n):
        prev_p = ccw_loop[(i - 1) % n]
        curr_p = ccw_loop[i]
        next_p = ccw_loop[(i + 1) % n]
        n1 = _outward_normal_ccw(prev_p, curr_p)
        n2 = _outward_normal_ccw(curr_p, next_p)
        bx, by = n1[0] + n2[0], n1[1] + n2[1]
        blen = math.hypot(bx, by)
        if blen <= _EPS:
            out.append((curr_p[0] + n1[0] * distance_mm, curr_p[1] + n1[1] * distance_mm))
        else:
            ux, uy = bx / blen, by / blen
            cos_half = max(0.5, ux * n1[0] + uy * n1[1])  # miter clamp <= 2x
            scale = distance_mm / cos_half
            out.append((curr_p[0] + ux * scale, curr_p[1] + uy * scale))
    return tuple(out)


def _outward_normal_ccw(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    return (dy / length, -dx / length) if length > _EPS else (0.0, -1.0)


def _tangent_2d(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float, float]:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    return (dx / length, dy / length, 0.0) if length > _EPS else (1.0, 0.0, 0.0)


def _pt(
    seq: int,
    op_id: str,
    layer_id: str,
    pos: tuple[float, float, float],
    tan: tuple[float, float, float],
    point_type: str,
    params: AdhesionParameters,
    vol: float,
) -> ToolpathPoint:
    deposition = point_type == "deposition"
    return ToolpathPoint(
        f"point-{seq:07d}",
        pos,
        tan,
        (0.0, 0.0, -1.0),
        op_id,
        "adhesion",
        layer_id,
        "adhesion",
        point_type,
        extrusion_role="support" if deposition else "none",
        surface_normal=(0.0, 0.0, 1.0),
        feedrate_mm_min=params.deposition_feedrate_mm_min if deposition else params.travel_feedrate_mm_min,
        bead_width_mm=params.bead_width_mm if deposition else None,
        layer_height_mm=params.layer_height_mm if deposition else None,
        material_volume_mm3=vol,
    )


def _event(
    existing: list[ToolpathEvent],
    event_type: str,
    op_id: str,
    layer_id: str,
    seq: int,
    amount: float,
) -> ToolpathEvent:
    return ToolpathEvent(
        f"event-adh-{len(existing) + 1:05d}",
        event_type,
        op_id,
        "adhesion",
        layer_id,
        "adhesion",
        context={"sequence_index": seq, "extrusion_length_mm": amount},
    )


__all__ = [
    "ADHESION_TYPES",
    "AdhesionParameters",
    "generate_adhesion_toolpath",
    "prepend_adhesion_to_toolpath",
]
