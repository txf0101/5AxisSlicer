"""Intra-layer combing travel router with Z-hop fallback.

Routes non-deposition intra-layer travels inside the current layer's solid
polygon (avoiding outer perimeters and holes) whenever a valid interior path
exists within ``max_detour_ratio * direct_distance`` (default 2.5x).  When a
travel must cross a boundary, jump between disconnected islands, or exceeds
the detour ratio, the router signals ``needs_z_hop=True`` so the caller emits
retract + Z-hop lift -> horizontal traverse -> unhop + prime.
"""

from __future__ import annotations

from dataclasses import dataclass
import heapq
import math

from .region import PlanarRegion

Point2 = tuple[float, float]
_EPS = 1.0e-8


@dataclass(frozen=True, slots=True)
class CombingParameters:
    """Controls combing detour allowance and Z-hop lift height."""

    z_hop_mm: float = 0.4
    max_detour_ratio: float = 2.5
    max_graph_nodes: int = 96


@dataclass(frozen=True, slots=True)
class CombingRoute:
    """Result of routing one intra-layer travel segment."""

    waypoints: tuple[Point2, ...]
    used_combing: bool
    needs_z_hop: bool


def _point_in_loop(pt: Point2, loop: tuple[tuple[float, float, float], ...]) -> bool:
    x, y = pt
    inside = False
    for a, b in zip(loop, loop[1:], strict=False):
        if (a[1] > y) != (b[1] > y):
            x_int = a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
            if x < x_int:
                inside = not inside
    return inside


def _point_on_segment(pt: Point2, a: Point2, b: Point2, tol: float = 1.0e-7) -> bool:
    px, py = pt
    ax, ay = a
    bx, by = b
    if (
        min(ax, bx) - tol <= px <= max(ax, bx) + tol
        and min(ay, by) - tol <= py <= max(ay, by) + tol
    ):
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        if length <= tol:
            return math.hypot(px - ax, py - ay) <= tol
        return abs(dx * (py - ay) - dy * (px - ax)) <= tol * length
    return False


def _point_inside_or_on_region(pt: Point2, region: PlanarRegion) -> bool:
    on_outer = any(_point_on_segment(pt, a[:2], b[:2]) for a, b in zip(region.outer, region.outer[1:], strict=False))
    if not on_outer and not _point_in_loop(pt, region.outer):
        return False
    for hole in region.holes:
        on_hole = any(_point_on_segment(pt, a[:2], b[:2]) for a, b in zip(hole, hole[1:], strict=False))
        if _point_in_loop(pt, hole) and not on_hole:
            return False
    return True


def _orient(p: Point2, q: Point2, r: Point2) -> float:
    return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])


def _strictly_crosses(a: Point2, b: Point2, c: Point2, d: Point2) -> bool:
    o1, o2 = _orient(a, b, c), _orient(a, b, d)
    o3, o4 = _orient(c, d, a), _orient(c, d, b)
    return (o1 * o2 < -_EPS) and (o3 * o4 < -_EPS)


def segment_stays_in_region(a: Point2, b: Point2, region: PlanarRegion) -> bool:
    """Return True if segment ``a -> b`` stays inside/on *region* without crossing holes."""
    if not _point_inside_or_on_region(a, region) or not _point_inside_or_on_region(b, region):
        return False
    dist = math.hypot(b[0] - a[0], b[1] - a[1])
    if dist <= _EPS:
        return True
    for frac in (0.25, 0.5, 0.75):
        mid = (a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac)
        if not _point_inside_or_on_region(mid, region):
            return False
    for loop in (region.outer, *region.holes):
        for p, q in zip(loop, loop[1:], strict=False):
            if _strictly_crosses(a, b, p[:2], q[:2]):
                return False
    return True


def _collect_nodes(start: Point2, end: Point2, region: PlanarRegion, limit: int) -> list[Point2]:
    nodes: list[Point2] = [start, end]
    raw_verts = [p[:2] for loop in (region.outer, *region.holes) for p in loop[:-1]]
    step = max(1, math.ceil(len(raw_verts) / max(1, limit - 2)))
    for pt in raw_verts[::step]:
        if math.dist(pt, start) > 1.0e-5 and math.dist(pt, end) > 1.0e-5:
            nodes.append(pt)
    return nodes


def _dijkstra_path(
    nodes: list[Point2],
    region: PlanarRegion,
    max_len: float,
) -> tuple[Point2, ...] | None:
    target = 1
    dist_map: list[float] = [math.inf] * len(nodes)
    prev: list[int] = [-1] * len(nodes)
    dist_map[0] = 0.0
    heap: list[tuple[float, int]] = [(0.0, 0)]
    while heap:
        cur_d, u = heapq.heappop(heap)
        if cur_d > dist_map[u] or cur_d > max_len:
            continue
        if u == target:
            path: list[Point2] = []
            node = target
            while node != -1:
                path.append(nodes[node])
                node = prev[node]
            path.reverse()
            return tuple(path)
        for v in range(len(nodes)):
            if v == u:
                continue
            step_d = math.dist(nodes[u], nodes[v])
            new_d = cur_d + step_d
            if new_d >= dist_map[v] or new_d > max_len:
                continue
            if segment_stays_in_region(nodes[u], nodes[v], region):
                dist_map[v] = new_d
                prev[v] = u
                heapq.heappush(heap, (new_d, v))
    return None


def route_intra_layer_travel(
    start_xy: Point2,
    end_xy: Point2,
    region: PlanarRegion | None,
    params: CombingParameters | None = None,
) -> CombingRoute:
    """Route a non-deposition travel inside *region*, falling back to Z-hop when needed."""
    cfg = params or CombingParameters()
    direct = math.dist(start_xy, end_xy)
    if direct <= _EPS:
        return CombingRoute((start_xy, end_xy), used_combing=True, needs_z_hop=False)
    if region is None:
        return CombingRoute((start_xy, end_xy), used_combing=False, needs_z_hop=cfg.z_hop_mm > 0.0)
    if segment_stays_in_region(start_xy, end_xy, region):
        return CombingRoute((start_xy, end_xy), used_combing=True, needs_z_hop=False)
    nodes = _collect_nodes(start_xy, end_xy, region, cfg.max_graph_nodes)
    path = _dijkstra_path(nodes, region, direct * cfg.max_detour_ratio)
    if path is not None:
        return CombingRoute(path, used_combing=True, needs_z_hop=False)
    return CombingRoute((start_xy, end_xy), used_combing=False, needs_z_hop=cfg.z_hop_mm > 0.0)


__all__ = [
    "CombingParameters",
    "CombingRoute",
    "route_intra_layer_travel",
    "segment_stays_in_region",
]
