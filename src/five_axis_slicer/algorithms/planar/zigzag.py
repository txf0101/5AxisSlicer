"""Deterministic perimeter-first rectilinear fill for planar regions."""

from __future__ import annotations

from dataclasses import dataclass
import math

from ...manufacturing.toolpath import GeneratedToolpath, ToolpathEvent, ToolpathPoint
from ...models import Vector3
from .combing_travel import CombingParameters, route_intra_layer_travel
from .medial_thin_wall import is_unprintable_sliver
from .region import PlanarRegion, PlanarSliceLayer
from .offset import _contains, inset_region
from .seam_wipe import SEAM_POSITIONS, rotate_loop_to_seam, split_retract_lengths, wipe_points_along_loop

_EPSILON = 1.0e-8


class PlanarZigzagError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True, slots=True)
class ZigzagParameters:
    line_spacing_mm: float
    bead_width_mm: float
    layer_height_mm: float
    deposition_feedrate_mm_min: float = 600.0
    travel_feedrate_mm_min: float = 1800.0
    retract_length_mm: float = 1.0
    # 连续折返连接同一填充岛内相邻填充线，减少起停回抽 / Link adjacent hatches in each island.
    link_adjacent_hatches: bool = True
    # 非沉积空移抬刀高度（0 表示不抬刀）/ Non-deposition travel Z-hop height in mm (0 disables).
    z_hop_mm: float = 0.0
    # 闭合外轮廓接缝位置策略 / Closed-perimeter Z-seam placement mode.
    seam_position: str = "default"
    # 回抽前沿外轮廓无挤出擦嘴距离（mm，0 表示关闭）/ Wipe-on-retract distance along closed perimeter (mm).
    wipe_distance_mm: float = 0.0

    def __post_init__(self) -> None:
        for name in (
            "line_spacing_mm",
            "bead_width_mm",
            "layer_height_mm",
            "deposition_feedrate_mm_min",
            "travel_feedrate_mm_min",
            "retract_length_mm",
        ):
            value = getattr(self, name)
            if not math.isfinite(value) or value <= 0.0:
                raise PlanarZigzagError("planar.zigzag_parameter_invalid", name)
        if not math.isfinite(self.z_hop_mm) or self.z_hop_mm < 0.0:
            raise PlanarZigzagError("planar.zigzag_parameter_invalid", "z_hop_mm")
        if self.seam_position not in SEAM_POSITIONS:
            raise PlanarZigzagError("planar.zigzag_parameter_invalid", "seam_position")
        if not math.isfinite(self.wipe_distance_mm) or self.wipe_distance_mm < 0.0:
            raise PlanarZigzagError("planar.zigzag_parameter_invalid", "wipe_distance_mm")


def generate_zigzag_toolpath(
    operation_id: str, layers: tuple[PlanarSliceLayer, ...], parameters: ZigzagParameters
) -> GeneratedToolpath:
    """Create every boundary before clipped alternating infill.

    Separate contour and hatch paths are never bridged with deposition: each
    has an explicit retract/travel/prime transition and zero-volume travel.
    """
    if not layers:
        raise PlanarZigzagError("planar.zigzag_layers_missing", "at least one layer is required")
    builder = _ZigzagBuilder(operation_id, parameters)
    for layer_idx, layer in enumerate(sorted(layers, key=lambda item: (item.z_mm, item.layer_id))):
        for region in sorted(layer.regions, key=_region_key):
            builder.add_region(layer, region, layer_index=layer_idx)
    if not builder.points:
        raise PlanarZigzagError("planar.zigzag_empty", "sections contain no fillable region")
    return GeneratedToolpath(
        f"{operation_id}-zigzag-v3",
        operation_id,
        points=tuple(builder.points),
        events=tuple(builder.events),
    )


class _ZigzagBuilder:
    def __init__(self, operation_id: str, parameters: ZigzagParameters) -> None:
        self.operation_id = operation_id
        self.parameters = parameters
        self.points: list[ToolpathPoint] = []
        self.events: list[ToolpathEvent] = []
        self.warnings: list[str] = []
        self.sequence = 0
        self._last_wipe_done = False

    def add_region(
        self, layer: PlanarSliceLayer, region: PlanarRegion, *, layer_index: int = 0
    ) -> None:
        width = self.parameters.bead_width_mm
        perimeters = inset_region(region, width / 2)
        if not perimeters:
            sliver = is_unprintable_sliver(region, width)
            if sliver is not None:
                self.warnings.append(sliver.code)
                return
            from .thin_wall_fill import thin_wall_medial_paths

            thin_paths, thin_warnings = thin_wall_medial_paths(region, width, layer.z_mm)
            self.warnings.extend(w.code for w in thin_warnings)
            for mpath in thin_paths:
                self._add_path(layer, region, tuple((mp.x, mp.y) for mp in mpath.points), "thin_wall")
            if not thin_paths:
                self.warnings.append("planar.micro_sliver_skipped")
            return
        for island in perimeters:
            for loop in (island.outer, *sorted(island.holes, key=_loop_key)):
                loop_2d = rotate_loop_to_seam(
                    tuple(point[:2] for point in loop),
                    self.parameters.seam_position,
                    layer_index=layer_index,
                )
                self._add_path(layer, region, loop_2d, "skin", wipe_loop=loop_2d)
        origin = self.points[-1].position[:2]
        max_link = max(self.parameters.line_spacing_mm * 1.85, width * 2.1)
        for island in inset_region(region, width):
            segments = _hatch_segments(island, self.parameters.line_spacing_mm)
            ordered = tuple(_ordered_segments(segments, origin))
            if not ordered:
                continue
            can_link = (
                self.parameters.link_adjacent_hatches
                and self.parameters.line_spacing_mm > width + _EPSILON
            )
            polylines = _link_island_hatches(island, ordered, max_link) if can_link else ordered
            for polyline in polylines:
                self._add_path(layer, region, polyline, "infill")
                origin = polyline[-1]

    def _add_path(
        self,
        layer: PlanarSliceLayer,
        region: PlanarRegion,
        points: tuple[tuple[float, float], ...],
        role: str,
        stage_id: str = "planar",
        wipe_loop: tuple[tuple[float, float], ...] | None = None,
    ) -> None:
        if len(points) < 2:
            return
        start = _at_z(points[0], layer.z_mm)
        tangent = _unit(_subtract(_at_z(points[1], layer.z_mm), start))
        if self.points:
            if self._last_wipe_done:
                _relief, tail = split_retract_lengths(self.parameters.retract_length_mm)
                if tail > _EPSILON:
                    self._event("retract", layer, region, stage_id, amount_override=-tail)
                self._last_wipe_done = False
            else:
                self._event("retract", layer, region, stage_id)
            self._emit_travel(layer, region, start, tangent, stage_id)
        else:
            self._point(layer, region, start, tangent, "approach", stage_id=stage_id)
        self._event("prime", layer, region, stage_id)
        previous = start
        for point in points[1:]:
            current = _at_z(point, layer.z_mm)
            length = math.dist(previous, current)
            if length <= _EPSILON:
                continue
            tangent = _unit(_subtract(current, previous))
            self._point(
                layer,
                region,
                current,
                tangent,
                "deposition",
                length * self.parameters.bead_width_mm * self.parameters.layer_height_mm,
                role,
                stage_id,
            )
            previous = current
        if wipe_loop is not None and self.parameters.wipe_distance_mm > 0.0:
            # Pre-retract 80% for pressure relief *before* wiping without extrusion.
            relief, _tail = split_retract_lengths(self.parameters.retract_length_mm)
            if relief > _EPSILON:
                self._event("retract", layer, region, stage_id, amount_override=-relief)
            for wpt in wipe_points_along_loop(wipe_loop, self.parameters.wipe_distance_mm):
                target = _at_z(wpt, layer.z_mm)
                if math.dist(previous, target) > _EPSILON:
                    self._point(layer, region, target, _unit(_subtract(target, previous)), "travel", stage_id=stage_id)
                    previous = target
            self._last_wipe_done = True

    def _emit_travel(
        self,
        layer: PlanarSliceLayer,
        region: PlanarRegion,
        target: Vector3,
        target_tangent: Vector3,
        stage_id: str,
    ) -> None:
        """Emit combed intra-layer travel or Z-hop (lift -> horizontal traverse -> plunge)."""
        previous = self.points[-1].position
        hop = self.parameters.z_hop_mm
        same_layer = abs(target[2] - previous[2]) <= _EPSILON
        if hop > 0.0 and math.hypot(target[0] - previous[0], target[1] - previous[1]) > _EPSILON:
            route = (
                route_intra_layer_travel(previous[:2], target[:2], region, CombingParameters(z_hop_mm=hop))
                if same_layer
                else None
            )
            if route is not None and route.used_combing and not route.needs_z_hop:
                prev_pt = previous
                for wpt in route.waypoints[1:-1]:
                    mid = (wpt[0], wpt[1], target[2])
                    if math.dist(prev_pt, mid) > _EPSILON:
                        self._point(layer, region, mid, _unit(_subtract(mid, prev_pt)), "travel", stage_id=stage_id)
                        prev_pt = mid
            else:
                hop_z = max(previous[2], target[2]) + hop
                lift = (previous[0], previous[1], hop_z)
                over = (target[0], target[1], hop_z)
                self._point(layer, region, lift, (0.0, 0.0, 1.0), "travel", stage_id=stage_id)
                self._point(
                    layer, region, over, _unit(_subtract(over, lift)), "travel", stage_id=stage_id
                )
        self._point(layer, region, target, target_tangent, "travel", stage_id=stage_id)

    def _point(
        self,
        layer: PlanarSliceLayer,
        region: PlanarRegion,
        position: Vector3,
        tangent: Vector3,
        point_type: str,
        volume: float = 0.0,
        role: str = "none",
        stage_id: str = "planar",
    ) -> None:
        self.sequence += 1
        deposition = point_type == "deposition"
        self.points.append(
            ToolpathPoint(
                f"point-{self.sequence:07d}",
                position,
                tangent,
                (0.0, 0.0, -1.0),
                self.operation_id,
                stage_id,
                layer.layer_id,
                region.region_id,
                point_type,
                extrusion_role=role if deposition else "none",
                surface_normal=(0.0, 0.0, 1.0),
                feedrate_mm_min=(
                    self.parameters.deposition_feedrate_mm_min
                    if deposition
                    else self.parameters.travel_feedrate_mm_min
                ),
                bead_width_mm=self.parameters.bead_width_mm if deposition else None,
                layer_height_mm=self.parameters.layer_height_mm if deposition else None,
                material_volume_mm3=volume,
            )
        )

    def _event(
        self,
        event_type: str,
        layer: PlanarSliceLayer,
        region: PlanarRegion,
        stage_id: str = "planar",
        *,
        amount_override: float | None = None,
    ) -> None:
        amount = (
            amount_override
            if amount_override is not None
            else self.parameters.retract_length_mm * (-1.0 if event_type == "retract" else 1.0)
        )
        self.events.append(
            ToolpathEvent(
                f"event-{len(self.events) + 1:07d}",
                event_type,
                self.operation_id,
                stage_id,
                layer.layer_id,
                region.region_id,
                context={"sequence_index": self.sequence, "extrusion_length_mm": amount},
            )
        )


def _hatch_segments(
    region: PlanarRegion, spacing: float
) -> tuple[tuple[tuple[float, float], tuple[float, float]], ...]:
    """Clip horizontal lines with an even/odd rule across outer and hole loops."""
    loops = (region.outer, *region.holes)
    minimum = min(point[1] for loop in loops for point in loop[:-1])
    maximum = max(point[1] for loop in loops for point in loop[:-1])
    result = []
    for index in range(int(math.floor((maximum - minimum) / spacing + _EPSILON)) + 1):
        y = minimum + (index + 0.5) * spacing
        if y >= maximum - _EPSILON:
            continue
        crossings = _merge_nearby(sorted(x for loop in loops for x in _line_intersections(loop, y)))
        for left, right in zip(crossings[::2], crossings[1::2], strict=False):
            if right - left > _EPSILON:
                result.append(((left, y), (right, y)))
    return tuple(result)


def _link_island_hatches(
    island: PlanarRegion,
    segments: tuple[tuple[tuple[float, float], tuple[float, float]], ...],
    max_link_mm: float,
) -> tuple[tuple[tuple[float, float], ...], ...]:
    """Merge consecutive hatches into continuous zig-zag polylines inside *island*.
    当相邻填充线的短连接段完全位于填充岛内部时，合并为连续往复折线以减少回抽。
    """
    if not segments:
        return ()
    z_val = island.outer[0][2]
    chains: list[list[tuple[float, float]]] = [[segments[0][0], segments[0][1]]]
    for start, end in segments[1:]:
        prev_end = chains[-1][-1]
        if (
            math.dist(prev_end, start) <= max_link_mm
            and _connector_inside_island(island, prev_end, start, z_val)
        ):
            if math.dist(prev_end, start) > _EPSILON:
                chains[-1].append(start)
            chains[-1].append(end)
        else:
            chains.append([start, end])
    return tuple(tuple(chain) for chain in chains)


def _connector_inside_island(
    island: PlanarRegion,
    a: tuple[float, float],
    b: tuple[float, float],
    z_val: float,
) -> bool:
    """Verify the short stepover (a -> b) stays inside/on the island without crossing holes.
    校验连接段 (a -> b) 位于岛内或外边界上，且不穿越外轮廓外部或内孔。
    """
    if math.dist(a, b) <= _EPSILON:
        return True
    for frac in (0.25, 0.5, 0.75):
        pt = (a[0] + (b[0] - a[0]) * frac, a[1] + (b[1] - a[1]) * frac, z_val)
        if not (_contains(pt, island.outer) or _on_loop_boundary(pt, island.outer)):
            return False
        if any(_contains(pt, hole) and not _on_loop_boundary(pt, hole) for hole in island.holes):
            return False
    dx, dy = b[0] - a[0], b[1] - a[1]
    p0 = (a[0] + dx * 1.0e-4, a[1] + dy * 1.0e-4, z_val)
    p1 = (b[0] - dx * 1.0e-4, b[1] - dy * 1.0e-4, z_val)
    for loop in (island.outer, *island.holes):
        for left, right in zip(loop, loop[1:], strict=False):
            if _strictly_crosses(p0, p1, left, right):
                return False
    return True


def _on_loop_boundary(point: Vector3, loop: tuple[Vector3, ...]) -> bool:
    """Check whether *point* lies on any edge of *loop* within tolerance. / 判断点是否在轮廓边上。"""
    px, py = point[0], point[1]
    for left, right in zip(loop, loop[1:], strict=False):
        lx, ly, rx, ry = left[0], left[1], right[0], right[1]
        if (
            min(lx, rx) - _EPSILON <= px <= max(lx, rx) + _EPSILON
            and min(ly, ry) - _EPSILON <= py <= max(ly, ry) + _EPSILON
        ):
            dx, dy = rx - lx, ry - ly
            length = math.hypot(dx, dy)
            if length <= _EPSILON:
                if math.hypot(px - lx, py - ly) <= _EPSILON:
                    return True
            elif abs(dx * (py - ly) - dy * (px - lx)) <= _EPSILON * length:
                return True
    return False


def _strictly_crosses(a: Vector3, b: Vector3, c: Vector3, d: Vector3) -> bool:
    """True only when segment ab properly crosses cd (ignoring collinear boundary overlap).
    仅当线段 ab 与 cd 严格相交时返回 True（允许沿外边界共线）。
    """
    def _orient(p: Vector3, q: Vector3, r: Vector3) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1, o2 = _orient(a, b, c), _orient(a, b, d)
    o3, o4 = _orient(c, d, a), _orient(c, d, b)
    return (o1 * o2 < -_EPSILON) and (o3 * o4 < -_EPSILON)


def _ordered_segments(segments, origin):
    """Choose a nearby endpoint without extruding between disjoint intervals."""
    remaining = list(segments)
    while remaining:
        _, index, reverse = min(
            (math.dist(origin, end), index, reverse)
            for index, segment in enumerate(remaining)
            for end, reverse in ((segment[0], False), (segment[1], True))
        )
        segment = remaining.pop(index)
        if reverse:
            segment = (segment[1], segment[0])
        yield segment
        origin = segment[1]


def _line_intersections(loop: tuple[Vector3, ...], y: float) -> tuple[float, ...]:
    values = []
    for left, right in zip(loop, loop[1:], strict=False):
        # Half-open edge ownership means a vertex is counted exactly once.
        if (left[1] <= y < right[1]) or (right[1] <= y < left[1]):
            values.append(left[0] + (right[0] - left[0]) * (y - left[1]) / (right[1] - left[1]))
    return tuple(values)


def _merge_nearby(values: list[float]) -> list[float]:
    # Coincident outer/hole crossings cancel in the even/odd rule. Keeping
    # one of a pair would extrude across a hole when an inset touches itself.
    groups: list[list[float]] = []
    for value in values:
        if not groups or abs(value - groups[-1][0]) > _EPSILON:
            groups.append([value])
        else:
            groups[-1].append(value)
    return [sum(group) / len(group) for group in groups if len(group) % 2]


def _region_key(region: PlanarRegion) -> tuple[float, float, str]:
    key = _loop_key(region.outer)
    return (key[0], key[1], region.region_id)


def _loop_key(loop: tuple[Vector3, ...]) -> tuple[float, float]:
    return (min(point[1] for point in loop[:-1]), min(point[0] for point in loop[:-1]))


def _at_z(point: tuple[float, float], z: float) -> Vector3:
    return (point[0], point[1], z)


def _subtract(left: Vector3, right: Vector3) -> Vector3:
    return tuple(a - b for a, b in zip(left, right, strict=True))  # type: ignore[return-value]


def _unit(value: Vector3) -> Vector3:
    length = math.sqrt(sum(item * item for item in value))
    if length <= _EPSILON:
        raise PlanarZigzagError(
            "planar.zigzag_zero_segment", "clipping returned a zero length segment"
        )
    return tuple(item / length for item in value)  # type: ignore[return-value]
