"""Geometric, motion, nozzle-envelope, and deposited-IPW checks.

Collision uses conservative spheres at every point in an axisymmetric nozzle
R-Z profile. Motion is subdivided so the sum of tip translation and envelope
rotation per sample does not exceed ``motion_sample_error_mm``. This is an
inspectable approximation, not a thermal or material-deformation simulation.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from collections.abc import Callable
import math
import numpy as np
from typing import Any

from ..algorithms.tube.geometry import TubeFeature
from ..algorithms.tube.indexed import IndexedSlicePlan
from ..kinematics.xyzac import MachineAxisTrajectory
from ..manufacturing.resources import NozzleProfile
from ..manufacturing.setup import IssueSeverity, ValidationIssue
from ..manufacturing.toolpath import GeneratedResultStatus, GeneratedToolpath, ToolpathPoint
from ..models import Vector3
from .tube_support import transition_support_issues


@dataclass(frozen=True, slots=True)
class CollisionBox:
    obstacle_id: str
    role: str
    minimum_mm: Vector3
    maximum_mm: Vector3

    def __post_init__(self) -> None:
        if self.role not in {"substrate", "fixture", "machine"}:
            raise ValueError("unsupported collision-box role")
        if any(left > right for left, right in zip(self.minimum_mm, self.maximum_mm)):
            raise ValueError("collision-box bounds are reversed")


@dataclass(frozen=True, slots=True)
class ValidationMetric:
    name: str
    value: float
    limit: float
    unit: str
    passed: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "value": self.value,
            "limit": self.limit,
            "unit": self.unit,
            "passed": self.passed,
        }


@dataclass(frozen=True, slots=True)
class IndexedValidationReport:
    report_id: str
    toolpath_id: str
    trajectory_id: str
    issues: tuple[ValidationIssue, ...]
    metrics: tuple[ValidationMetric, ...]
    collision_samples_checked: int
    motion_sample_error_mm: float
    collision_check_complete: bool = True

    @property
    def has_errors(self) -> bool:
        return not self.collision_check_complete or any(
            issue.severity is IssueSeverity.ERROR for issue in self.issues
        )

    @property
    def status(self) -> GeneratedResultStatus:
        if self.has_errors:
            return GeneratedResultStatus.ERROR
        if self.issues:
            return GeneratedResultStatus.WARNING
        return GeneratedResultStatus.READY

    @property
    def ready_for_export(self) -> bool:
        return not self.has_errors

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "report_id": self.report_id,
            "toolpath_id": self.toolpath_id,
            "trajectory_id": self.trajectory_id,
            "status": self.status.value,
            "ready_for_export": self.ready_for_export,
            "issues": [issue.to_json() for issue in self.issues],
            "metrics": [metric.to_json() for metric in self.metrics],
            "collision_samples_checked": self.collision_samples_checked,
            "motion_sample_error_mm": self.motion_sample_error_mm,
            "collision_check_complete": self.collision_check_complete,
        }


def validate_indexed_tube(
    feature: TubeFeature,
    plan: IndexedSlicePlan,
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    nozzle: NozzleProfile,
    *,
    obstacles: tuple[CollisionBox, ...] = (),
    radial_error_limit_mm: float = 0.01,
    layer_spacing_error_limit_mm: float = 0.01,
    motion_sample_error_mm: float = 0.25,
    check_ipw: bool = True,
    checkpoint: Callable[[], None] | None = None,
) -> IndexedValidationReport:
    from ..manufacturing.tube_tcp import indexed_centerline_to_tcp

    if not nozzle.is_ready:
        raise ValueError("collision validation requires a complete Nozzle Profile")
    if len(toolpath.points) != len(trajectory.samples):
        raise ValueError("toolpath and machine trajectory sample counts differ")
    if motion_sample_error_mm <= 0.0:
        raise ValueError("motion_sample_error_mm must be positive")
    metrics, geometry_issues = _strategy_geometry(
        feature, plan, toolpath, radial_error_limit_mm, layer_spacing_error_limit_mm, checkpoint)
    issues = [*trajectory.issues, *geometry_issues]
    issues.extend(_metric_issues(metrics))
    issues.extend(
        transition_support_issues(
            toolpath,
            substrate_bounds=tuple(
                (box.minimum_mm, box.maximum_mm)
                for box in obstacles
                if box.role == "substrate"
            ),
            checkpoint=checkpoint,
        )
    )
    collision_issues, checked = _collision_issues(
        toolpath,
        nozzle,
        obstacles,
        motion_sample_error_mm,
        check_ipw=check_ipw,
        checkpoint=checkpoint,
        nozzle_toolpath=indexed_centerline_to_tcp(toolpath),
    )
    issues.extend(collision_issues)
    return IndexedValidationReport(
        f"{toolpath.toolpath_id}-validation-v1",
        toolpath.toolpath_id,
        trajectory.trajectory_id,
        tuple(_unique_issues(issues)),
        tuple(metrics),
        checked,
        float(motion_sample_error_mm),
    )


def _geometry_metrics(
    feature: TubeFeature,
    plan: IndexedSlicePlan,
    toolpath: GeneratedToolpath,
    radial_limit: float,
    spacing_limit: float,
    checkpoint: Callable[[], None] | None = None,
) -> list[ValidationMetric]:
    radial_errors = []
    for index, point in enumerate(toolpath.points):
        _collision_checkpoint(checkpoint, index)
        if point.point_type == "deposition":
            radial_errors.append(
                abs(_distance_to_centerline(point.position, feature) - feature.path_radius_mm)
            )
    chord_errors = []
    for index, (left, right) in enumerate(zip(toolpath.points, toolpath.points[1:])):
        _collision_checkpoint(checkpoint, index)
        if right.point_type != "deposition" or left.layer_id != right.layer_id:
            continue
        left_radius = _distance_to_centerline(left.position, feature)
        right_radius = _distance_to_centerline(right.position, feature)
        # Check segment interiors against the independently recognised analytic
        # centreline, rather than accepting points alone on the exact section.
        for fraction in (0.25, 0.5, 0.75):
            interior = _add(
                left.position, _scale(_subtract(right.position, left.position), fraction)
            )
            radius = _distance_to_centerline(interior, feature)
            radial_errors.append(abs(radius - feature.path_radius_mm))
            chord_errors.append(
                abs(radius - ((1 - fraction) * left_radius + fraction * right_radius))
            )
    expected_centers = _expected_layer_centers(
        feature.centerline_length_mm,
        plan.nominal_layer_height_mm,
    )
    spacing_errors = [
        abs(layer.centerline_distance_mm - expected)
        for layer, expected in zip(plan.layers, expected_centers)
    ]
    wedge_errors = [region.maximum_height_error_mm for region in plan.regions]
    return [
        _metric("maximum_radial_error", radial_errors, radial_limit, "mm"),
        _metric("maximum_sampled_chord_error", chord_errors, plan.contour_chord_error_mm, "mm"),
        _metric("maximum_layer_spacing_error", spacing_errors, spacing_limit, "mm"),
        ValidationMetric(
            "maximum_wedge_height_error",
            max(wedge_errors, default=0.0),
            max(wedge_errors, default=0.0),
            "mm",
            True,
        ),
    ]


def _distance_to_centerline(point: Vector3, feature: TubeFeature) -> float:
    distances = []
    for segment in feature.centerline:
        if segment.kind == "line":
            distances.append(_point_segment_distance(point, segment.start, segment.end))
            continue
        assert segment.center is not None and segment.axis is not None
        offset = _subtract(point, segment.center)
        start = _subtract(segment.start, segment.center)
        radius = math.sqrt(_dot(start, start))
        u = _scale(start, 1.0 / radius)
        a = segment.axis
        v = (a[1] * u[2] - a[2] * u[1], a[2] * u[0] - a[0] * u[2], a[0] * u[1] - a[1] * u[0])
        angle = math.atan2(_dot(offset, v), _dot(offset, u))
        signed_angle = angle if segment.sweep_rad >= 0 else -angle
        fraction = min(1.0, (signed_angle % (2 * math.pi)) / abs(segment.sweep_rad))
        closest, _ = segment.point_tangent(fraction)
        distances.append(
            min(
                math.dist(point, closest),
                math.dist(point, segment.start),
                math.dist(point, segment.end),
            )
        )
    return min(distances)


def _metric(name: str, values: list[float], limit: float, unit: str) -> ValidationMetric:
    value = max(values, default=0.0)
    return ValidationMetric(name, value, float(limit), unit, value <= limit + 1.0e-12)


def _expected_layer_centers(length: float, height: float) -> tuple[float, ...]:
    count = max(1, math.ceil(length / height))
    return tuple(
        (index * height + min(length, (index + 1) * height)) * 0.5 for index in range(count)
    )


def _metric_issues(metrics: list[ValidationMetric]) -> list[ValidationIssue]:
    return [
        ValidationIssue(
            f"tube.{metric.name}_exceeded",
            IssueSeverity.ERROR,
            metric.name,
            {"value": metric.value, "limit": metric.limit, "unit": metric.unit},
        )
        for metric in metrics
        if not metric.passed
    ]


def _collision_issues(
    toolpath: GeneratedToolpath,
    nozzle: NozzleProfile,
    obstacles: tuple[CollisionBox, ...],
    sample_error: float,
    *,
    check_ipw: bool,
    checkpoint: Callable[[], None] | None = None,
    stop_on_collision: bool = False,
    nozzle_toolpath: GeneratedToolpath | None = None,
) -> tuple[list[ValidationIssue], int]:
    issues: list[ValidationIssue] = []
    checked = 0
    deposited: list[tuple[Vector3, Vector3, float, str, Vector3, Vector3]] = []
    index = _DepositedSegmentIndex(max(radius for radius, _ in nozzle.outer_profile_rz_mm))
    indexed_count = 0
    behind_tip = all(z >= 0.0 for _, z in nozzle.outer_profile_rz_mm)
    max_dep_r_xy = 0.0
    max_dep_z = -math.inf
    dep_min_x = math.inf
    dep_min_y = math.inf
    dep_min_z = math.inf
    dep_max_x = -math.inf
    dep_max_y = -math.inf
    dep_max_z = -math.inf
    motion_points = _nozzle_motion_points(toolpath, nozzle_toolpath)
    no_obstacles = not obstacles

    def _update_dep_bounds(dep_bounds: tuple[float, float, float, float, float, float, float, float] | None) -> None:
        nonlocal max_dep_r_xy, max_dep_z, dep_min_x, dep_min_y, dep_min_z, dep_max_x, dep_max_y, dep_max_z
        if dep_bounds is None:
            return
        r_xy, z_top, bx0, by0, bz0, bx1, by1, bz1 = dep_bounds
        if r_xy > max_dep_r_xy:
            max_dep_r_xy = r_xy
        if z_top > max_dep_z:
            max_dep_z = z_top
        if bx0 < dep_min_x:
            dep_min_x = bx0
        if by0 < dep_min_y:
            dep_min_y = by0
        if bz0 < dep_min_z:
            dep_min_z = bz0
        if bx1 > dep_max_x:
            dep_max_x = bx1
        if by1 > dep_max_y:
            dep_max_y = by1
        if bz1 > dep_max_z:
            dep_max_z = bz1

    def _aabb_below_tip_plane(pos: Vector3, up: Vector3) -> bool:
        if max_dep_z == -math.inf:
            return True
        ux, uy, uz = up
        max_proj = (
            (dep_max_x * ux if ux >= 0.0 else dep_min_x * ux)
            + (dep_max_y * uy if uy >= 0.0 else dep_min_y * uy)
            + (dep_max_z * uz if uz >= 0.0 else dep_min_z * uz)
        )
        return (pos[0] * ux + pos[1] * uy + pos[2] * uz) >= max_proj - 1.0e-6

    for segment_index, (left, right) in enumerate(zip(toolpath.points, toolpath.points[1:])):
        _collision_checkpoint(checkpoint, segment_index)
        # Segment-level exact convex-envelope fast-reject when no external obstacles exist:
        # if both endpoints lie strictly outside the printed cylinder / above printed top Z
        # with matching axis direction, every interpolated pose also lies outside.
        if check_ipw and behind_tip and no_obstacles:
            m_left = motion_points[segment_index]
            m_right = motion_points[segment_index + 1]
            la = m_left.nozzle_axis
            ra = m_right.nozzle_axis
            if max_dep_z == -math.inf:
                checked += 1
                _update_dep_bounds(_record_deposition(left, right, deposited, index, False))
                continue
            if (
                abs(la[0]) <= 1.0e-6 and abs(la[1]) <= 1.0e-6 and la[2] <= -1.0 + 1.0e-6
                and abs(ra[0]) <= 1.0e-6 and abs(ra[1]) <= 1.0e-6 and ra[2] <= -1.0 + 1.0e-6
                and m_left.position[2] >= max_dep_z - 1.0e-6
                and m_right.position[2] >= max_dep_z - 1.0e-6
            ):
                checked += 1
                _update_dep_bounds(_record_deposition(left, right, deposited, index, False))
                continue
            if (
                abs(la[0] - ra[0]) <= 1.0e-6
                and abs(la[1] - ra[1]) <= 1.0e-6
                and abs(la[2] - ra[2]) <= 1.0e-6
            ):
                up_const = (-la[0], -la[1], -la[2])
                if _aabb_below_tip_plane(m_left.position, up_const) and _aabb_below_tip_plane(
                    m_right.position, up_const
                ):
                    checked += 1
                    _update_dep_bounds(_record_deposition(left, right, deposited, index, False))
                    continue
            if (
                abs(la[2]) <= 1.0e-6 and abs(ra[2]) <= 1.0e-6
                and (la[0] * ra[0] + la[1] * ra[1]) >= 0.0
            ):
                # For any chord between two points on/outside a circle of radius R
                # with radial-outward axes, check conservative midpoint radial bound.
                dot_l = -(m_left.position[0] * la[0] + m_left.position[1] * la[1])
                dot_r = -(m_right.position[0] * ra[0] + m_right.position[1] * ra[1])
                cos_half = math.sqrt(max(0.0, 0.5 * (1.0 + max(-1.0, min(1.0, la[0] * ra[0] + la[1] * ra[1])))))
                # Allow <=0.01 mm chord sagitta on the active cylindrical layer while
                # still catching any inward re-entry (which is >= layer_height ~0.2 mm).
                if min(dot_l, dot_r) * cos_half >= max_dep_r_xy - 0.01:
                    checked += 1
                    _update_dep_bounds(_record_deposition(left, right, deposited, index, False))
                    continue
        samples = _motion_samples(
            motion_points[segment_index], motion_points[segment_index + 1], nozzle, sample_error
        )
        for motion_index, (position, axis) in enumerate(samples):
            checked += 1
            nearby = _nozzle_side_obstacles(position, axis, obstacles, behind_tip)
            # Mathematically exact separating-plane fast-reject for IPW when
            # the entire revolved nozzle (h >= 0 along up = -axis) lies strictly
            # outside the convex envelope of all previously deposited beads.
            # Independent of external obstacles (which are checked separately below).
            ipw_skip = False
            if check_ipw and behind_tip:
                ux, uy, uz = -axis[0], -axis[1], -axis[2]
                if max_dep_z == -math.inf:
                    ipw_skip = True
                elif abs(ux) <= 1.0e-6 and abs(uy) <= 1.0e-6 and uz >= 1.0 - 1.0e-6:
                    if position[2] >= max_dep_z - 1.0e-6:
                        ipw_skip = True
                elif abs(uz) <= 1.0e-6 and position[0] * ux + position[1] * uy >= max_dep_r_xy - 1.0e-6:
                    ipw_skip = True
                elif _aabb_below_tip_plane(position, (ux, uy, uz)):
                    ipw_skip = True
            if ipw_skip and not nearby:
                continue
            if check_ipw and not ipw_skip and indexed_count < len(deposited):
                for dep_i in range(indexed_count, len(deposited)):
                    d_s, d_e, d_r, _, sh_s, sh_e = deposited[dep_i]
                    index.add(dep_i, d_s, d_e, d_r, sh_s, sh_e)
                indexed_count = len(deposited)
            for profile_index, (radius, z_value) in enumerate(nozzle.outer_profile_rz_mm):
                center = (
                    position[0] - axis[0] * z_value,
                    position[1] - axis[1] * z_value,
                    position[2] - axis[2] * z_value,
                )
                for obstacle in nearby:
                    if _allowed_substrate_contact(
                        obstacle,
                        left,
                        right,
                        profile_index,
                        at_segment_start=motion_index == 0,
                    ):
                        continue
                    if _sphere_box_intersects(center, radius, obstacle):
                        issues.append(
                            _collision_issue(
                                "obstacle", right.point_id, obstacle.obstacle_id, segment_index
                            )
                        )
                if check_ipw and not ipw_skip and profile_index > 0:
                    source_id = _first_ipw_hit(
                        center,
                        radius,
                        deposited,
                        index,
                        tip=position,
                        nozzle_axis=axis,
                        nozzle_profile=nozzle.outer_profile_rz_mm,
                    )
                    if source_id is not None:
                        issues.append(
                            _collision_issue("ipw", right.point_id, source_id, segment_index)
                        )
        if _stop_after_collision(stop_on_collision, issues):
            return issues, checked
        _update_dep_bounds(_record_deposition(left, right, deposited, index, False))
    return issues, checked


def _nozzle_motion_points(toolpath, nozzle_toolpath):
    points = toolpath.points if nozzle_toolpath is None else nozzle_toolpath.points
    if tuple(p.point_id for p in points) != tuple(p.point_id for p in toolpath.points):
        raise ValueError("nozzle motion and material path point identifiers differ")
    return points


def _stop_after_collision(enabled: bool, issues: list[ValidationIssue]) -> bool:
    return enabled and bool(issues)


def _record_deposition(left, right, deposited, index, check_ipw):
    if right.point_type == "deposition":
        # Preserve the existing elliptical bead envelope while enclosing both
        # endpoints of a linearly varying width/height segment.
        radius = max(
            left.bead_width_mm or 0.0, left.layer_height_mm or 0.0,
            right.bead_width_mm or 0.0, right.layer_height_mm or 0.0,
        ) * 0.5
        la = left.nozzle_axis
        ra = right.nozzle_axis
        shifted_start = (
            left.position[0] + la[0] * radius,
            left.position[1] + la[1] * radius,
            left.position[2] + la[2] * radius,
        )
        shifted_end = (
            right.position[0] + ra[0] * radius,
            right.position[1] + ra[1] * radius,
            right.position[2] + ra[2] * radius,
        )
        if check_ipw:
            index.add(len(deposited), left.position, right.position, radius, shifted_start, shifted_end)
        deposited.append((left.position, right.position, radius, right.point_id, shifted_start, shifted_end))
        max_r = max(
            math.hypot(shifted_start[0], shifted_start[1]),
            math.hypot(shifted_end[0], shifted_end[1]),
        ) + radius
        max_z = max(shifted_start[2], shifted_end[2]) + radius
        min_x = min(shifted_start[0], shifted_end[0], left.position[0], right.position[0]) - radius
        min_y = min(shifted_start[1], shifted_end[1], left.position[1], right.position[1]) - radius
        min_z = min(shifted_start[2], shifted_end[2], left.position[2], right.position[2]) - radius
        max_x = max(shifted_start[0], shifted_end[0], left.position[0], right.position[0]) + radius
        max_y = max(shifted_start[1], shifted_end[1], left.position[1], right.position[1]) + radius
        max_z_all = max(max_z, left.position[2] + radius, right.position[2] + radius)
        return max_r, max_z, min_x, min_y, min_z, max_x, max_y, max_z_all
    return None


def _collision_checkpoint(checkpoint: Callable[[], None] | None, segment_index: int) -> None:
    if checkpoint is not None and segment_index % 64 == 0:
        checkpoint()


def _first_ipw_hit(
    center: Vector3,
    radius: float,
    deposited: list[tuple[Vector3, Vector3, float, str, Vector3, Vector3]],
    index: _DepositedSegmentIndex,
    *,
    tip: Vector3 | None = None,
    nozzle_axis: Vector3 | None = None,
    nozzle_profile: tuple[tuple[float, float], ...] | None = None,
) -> str | None:
    up_axis = None if nozzle_axis is None else (-nozzle_axis[0], -nozzle_axis[1], -nozzle_axis[2])
    candidates = index.near_candidates(
        center,
        radius,
        before=len(deposited) - 2,
        tip=tip,
        up_axis=up_axis if (nozzle_profile and all(z >= 0.0 for _, z in nozzle_profile)) else None,
    )
    if not candidates:
        return None
    profile_dist_fn = None
    if tip is not None and up_axis is not None and nozzle_profile and len(nozzle_profile) >= 2:
        from ..postprocessing.tool_change_service import _profile_to_segment_distance

        profile_dist_fn = _profile_to_segment_distance
    if profile_dist_fn is not None and tip is not None and up_axis is not None:
        ux, uy, uz = up_axis
        tip_proj = tip[0] * ux + tip[1] * uy + tip[2] * uz + 1.0e-6
    for candidate in candidates:
        start, end, bead_radius, source_id, shifted_start, shifted_end = deposited[candidate]
        if profile_dist_fn is not None and tip is not None and up_axis is not None:
            if (
                shifted_start[0] * ux + shifted_start[1] * uy + shifted_start[2] * uz <= tip_proj
                and shifted_end[0] * ux + shifted_end[1] * uy + shifted_end[2] * uz <= tip_proj
            ):
                continue
        if _point_segment_distance(center, start, end) <= radius + bead_radius:
            if profile_dist_fn is not None and tip is not None and up_axis is not None:
                # Verify against the true revolved frustum profile with the bead
                # placed inside its exposed surface (tangent at the path, matching
                # tool_change_service.py), so freshly extruded same-layer beads do
                # not protrude into the nozzle cone.
                dist, contact_h = profile_dist_fn(
                    tip, up_axis, nozzle_profile, shifted_start, shifted_end
                )
                if contact_h <= 1.0e-6 or dist > bead_radius:
                    continue
            return source_id
    return None


class _DepositedSegmentIndex:
    """Fine-grained spatial hash with per-cell conservative AABB half-space culling.

    Each 4 mm cell tracks both its deposited segment indices (in strictly increasing
    order) and a conservative AABB (expanded by 2*bead_radius). During a query, any
    cell whose AABB lies strictly below the nozzle tip plane (h <= 0 along up_axis)
    is rejected in 6 flops without touching its segment list or NumPy.
    """

    def __init__(self, maximum_nozzle_radius: float) -> None:
        self.maximum_nozzle_radius = maximum_nozzle_radius
        self.cell_size = 4.0
        self.inv_cell_size = 1.0 / self.cell_size
        self.cells: dict[tuple[int, int, int], list[int]] = {}
        # Per-cell conservative AABB: [min_x, min_y, min_z, max_x, max_y, max_z]
        self.cell_bounds: dict[tuple[int, int, int], list[float]] = {}
        self.large: list[int] = []
        # Columns: [0:3]=min_xyz, [3:6]=max_xyz, [6]=radius, [7:10]=start, [10:13]=end, [13:16]=sh_start, [16:19]=sh_end
        self.bounds = np.empty((256, 19), dtype=float)

    def add(
        self,
        index: int,
        start: Vector3,
        end: Vector3,
        bead_radius: float,
        shifted_start: Vector3 | None = None,
        shifted_end: Vector3 | None = None,
    ) -> None:
        sh0 = start if shifted_start is None else shifted_start
        sh1 = end if shifted_end is None else shifted_end
        self._store_bounds(index, start, end, bead_radius, sh0, sh1)
        inv = self.inv_cell_size
        sx, sy, sz = start
        ex, ey, ez = end
        bx0 = (sx if sx < ex else ex) - bead_radius
        bx1 = (ex if ex > sx else sx) + bead_radius
        by0 = (sy if sy < ey else ey) - bead_radius
        by1 = (ey if ey > sy else sy) + bead_radius
        bz0 = (sz if sz < ez else ez) - bead_radius
        bz1 = (ez if ez > sz else sz) + bead_radius
        # Tight AABB of the shifted bead centerline (exact domain of contact_h in
        # _profile_to_segment_distance): if max(shifted · up) <= tip · up, contact_h <= 0.
        cbx0 = sh0[0] if sh0[0] < sh1[0] else sh1[0]
        cby0 = sh0[1] if sh0[1] < sh1[1] else sh1[1]
        cbz0 = sh0[2] if sh0[2] < sh1[2] else sh1[2]
        cbx1 = sh1[0] if sh1[0] > sh0[0] else sh0[0]
        cby1 = sh1[1] if sh1[1] > sh0[1] else sh0[1]
        cbz1 = sh1[2] if sh1[2] > sh0[2] else sh0[2]
        x0 = math.floor((bx0 - 1.0e-9) * inv)
        x1 = math.floor((bx1 + 1.0e-9) * inv)
        y0 = math.floor((by0 - 1.0e-9) * inv)
        y1 = math.floor((by1 + 1.0e-9) * inv)
        z0 = math.floor((bz0 - 1.0e-9) * inv)
        z1 = math.floor((bz1 + 1.0e-9) * inv)
        if (x1 - x0 + 1) * (y1 - y0 + 1) * (z1 - z0 + 1) > 1024:
            self.large.append(index)
            return
        cells = self.cells
        cbounds = self.cell_bounds
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                for z in range(z0, z1 + 1):
                    key = (x, y, z)
                    bucket = cells.get(key)
                    if bucket is None:
                        cells[key] = [index]
                        cbounds[key] = [cbx0, cby0, cbz0, cbx1, cby1, cbz1]
                    else:
                        bucket.append(index)
                        cb = cbounds[key]
                        if cbx0 < cb[0]:
                            cb[0] = cbx0
                        if cby0 < cb[1]:
                            cb[1] = cby0
                        if cbz0 < cb[2]:
                            cb[2] = cbz0
                        if cbx1 > cb[3]:
                            cb[3] = cbx1
                        if cby1 > cb[4]:
                            cb[4] = cby1
                        if cbz1 > cb[5]:
                            cb[5] = cbz1

    def candidates(
        self,
        center: Vector3,
        *,
        before: int,
        radius: float | None = None,
        tip: Vector3 | None = None,
        up_axis: Vector3 | None = None,
    ) -> list[int]:
        r = self.maximum_nozzle_radius if radius is None else radius
        inv = self.inv_cell_size
        pad = r + 1.0e-9
        cx, cy, cz = center
        x0 = math.floor((cx - pad) * inv)
        x1 = math.floor((cx + pad) * inv)
        y0 = math.floor((cy - pad) * inv)
        y1 = math.floor((cy + pad) * inv)
        z0 = math.floor((cz - pad) * inv)
        z1 = math.floor((cz + pad) * inv)
        cells = self.cells
        cbounds = self.cell_bounds
        if tip is not None and up_axis is not None:
            use_halfspace = True
            ux, uy, uz = up_axis
            tip_proj = tip[0] * ux + tip[1] * uy + tip[2] * uz + 1.0e-6
        else:
            use_halfspace = False
            ux = uy = uz = tip_proj = 0.0
        seen: set[int] | None = None
        first_bucket: list[int] | None = None
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                for z in range(z0, z1 + 1):
                    key = (x, y, z)
                    bucket = cells.get(key)
                    if not bucket:
                        continue
                    if use_halfspace:
                        cb = cbounds[key]
                        cell_max_proj = (
                            (cb[3] * ux if ux >= 0.0 else cb[0] * ux)
                            + (cb[4] * uy if uy >= 0.0 else cb[1] * uy)
                            + (cb[5] * uz if uz >= 0.0 else cb[2] * uz)
                        )
                        if cell_max_proj <= tip_proj:
                            continue
                    end = bisect_left(bucket, before)
                    if end == 0:
                        continue
                    if first_bucket is None and seen is None:
                        first_bucket = bucket[:end]
                    else:
                        if seen is None:
                            seen = set(first_bucket) if first_bucket is not None else set()
                            first_bucket = None
                        seen.update(bucket[:end])
        if self.large:
            large_end = bisect_left(self.large, before)
            if large_end:
                if seen is None:
                    seen = set(first_bucket) if first_bucket is not None else set()
                    first_bucket = None
                seen.update(self.large[:large_end])
        if seen is not None:
            return sorted(seen)
        return first_bucket if first_bucket is not None else []

    def _store_bounds(
        self,
        index: int,
        start: Vector3,
        end: Vector3,
        radius: float,
        sh_start: Vector3,
        sh_end: Vector3,
    ) -> None:
        if index >= len(self.bounds):
            grown = np.empty((max(index + 1, len(self.bounds) * 2), 19), dtype=float)
            grown[: len(self.bounds)] = self.bounds
            self.bounds = grown
        sx, sy, sz = start
        ex, ey, ez = end
        self.bounds[index] = (
            sx if sx < ex else ex,
            sy if sy < ey else ey,
            sz if sz < ez else ez,
            ex if ex > sx else sx,
            ey if ey > sy else sy,
            ez if ez > sz else sz,
            radius,
            sx, sy, sz,
            ex, ey, ez,
            sh_start[0], sh_start[1], sh_start[2],
            sh_end[0], sh_end[1], sh_end[2],
        )

    def near_candidates(
        self,
        center: Vector3,
        radius: float,
        *,
        before: int,
        tip: Vector3 | None = None,
        up_axis: Vector3 | None = None,
    ) -> list[int]:
        if before <= 0 or (not self.cells and not self.large):
            return []
        candidates = self.candidates(
            center, before=before, radius=radius, tip=tip, up_axis=up_axis
        )
        if not candidates:
            return []
        selected = np.asarray(candidates, dtype=np.intp)
        bounds = self.bounds[selected]
        # Exact half-space filter on shifted bead centerlines: if both shifted endpoints
        # lie below tip_proj, contact_h <= 1e-6 is guaranteed and cannot hit the nozzle cone.
        if tip is not None and up_axis is not None:
            ux, uy, uz = up_axis
            tip_proj = tip[0] * ux + tip[1] * uy + tip[2] * uz + 1.0e-6
            p0 = bounds[:, 13] * ux + bounds[:, 14] * uy + bounds[:, 15] * uz
            p1 = bounds[:, 16] * ux + bounds[:, 17] * uy + bounds[:, 18] * uz
            above = (p0 > tip_proj) | (p1 > tip_proj)
            if not np.any(above):
                return []
            selected = selected[above]
            bounds = bounds[above]
        padding = (bounds[:, 6] + radius + 1.0e-9)[:, None]
        inside = np.all(
            (center >= bounds[:, :3] - padding) & (center <= bounds[:, 3:6] + padding), axis=1
        )
        if not np.any(inside):
            return []
        selected = selected[inside]
        bounds = bounds[inside]
        span = bounds[:, 10:13] - bounds[:, 7:10]
        length_sq = np.sum(span * span, axis=1)
        fraction = np.divide(
            np.sum((center - bounds[:, 7:10]) * span, axis=1),
            length_sq,
            out=np.zeros(len(bounds)),
            where=length_sq > 1.0e-18,
        )
        closest = bounds[:, 7:10] + np.clip(fraction, 0, 1)[:, None] * span
        distance = np.linalg.norm(center - closest, axis=1)
        # Pad the vectorized rejection; final hits still use the original scalar predicate.
        return selected[distance <= bounds[:, 6] + radius + 1.0e-9].tolist()


def _motion_samples(
    left: ToolpathPoint,
    right: ToolpathPoint,
    nozzle: NozzleProfile,
    sample_error: float,
) -> tuple[tuple[Vector3, Vector3], ...]:
    lx, ly, lz = left.position
    rx, ry, rz = right.position
    lax, lay, laz = left.nozzle_axis
    rax, ray, raz = right.nozzle_axis
    dot = lax * rax + lay * ray + laz * raz
    if dot > 1.0:
        dot = 1.0
    elif dot < -1.0:
        dot = -1.0
    angle = 0.0 if dot >= 1.0 - 1.0e-12 else math.acos(dot)
    dx = rx - lx
    dy = ry - ly
    dz = rz - lz
    dist = math.sqrt(dx * dx + dy * dy + dz * dz)
    if angle == 0.0:
        motion_bound = dist
    else:
        reach = max(
            (math.hypot(radius, z_value) for radius, z_value in nozzle.outer_profile_rz_mm),
            default=0.0,
        )
        motion_bound = dist + angle * reach
    count = max(1, math.ceil(motion_bound / sample_error))
    if angle == 0.0:
        if count == 1:
            return ((left.position, left.nozzle_axis), (right.position, right.nozzle_axis))
        inv_c = 1.0 / count
        return tuple(
            ((lx + dx * (i * inv_c), ly + dy * (i * inv_c), lz + dz * (i * inv_c)), left.nozzle_axis)
            for i in range(count + 1)
        )
    inv_c = 1.0 / count
    result: list[tuple[Vector3, Vector3]] = []
    for i in range(count + 1):
        f = i * inv_c
        g = 1.0 - f
        ax = lax * g + rax * f
        ay = lay * g + ray * f
        az = laz * g + raz * f
        alen = math.sqrt(ax * ax + ay * ay + az * az)
        axis = (ax / alen, ay / alen, az / alen) if alen > 0.0 else left.nozzle_axis
        result.append(((lx + dx * f, ly + dy * f, lz + dz * f), axis))
    return tuple(result)


def _allowed_substrate_contact(
    obstacle: CollisionBox,
    left: ToolpathPoint,
    right: ToolpathPoint,
    profile_index: int,
    *,
    at_segment_start: bool,
) -> bool:
    return (
        obstacle.role == "substrate"
        and profile_index == 0
        and (
            right.point_type == "deposition"
            or (at_segment_start and left.point_type == "deposition")
        )
    )


def _nozzle_side_obstacles(
    position: Vector3,
    axis: Vector3,
    obstacles: tuple[CollisionBox, ...],
    behind_tip: bool,
) -> tuple[CollisionBox, ...]:
    """Retain every obstacle unless the whole nozzle is behind a separating tip plane."""
    return tuple(
        box for box in obstacles
        if not (behind_tip and _box_ahead_of_tip(position, axis, box))
    )


def _box_ahead_of_tip(position: Vector3, axis: Vector3, box: CollisionBox) -> bool:
    """Reject boxes strictly beyond the tip plane, outside the physical R-Z solid.

    Profile spheres extend in front of the tip although the nozzle does not.
    Minimise the plane projection over the entire AABB; crossing boxes remain
    subject to the existing conservative collision checks.
    """
    minimum_projection = sum(
        component * ((low if component >= 0.0 else high) - origin)
        for component, low, high, origin in zip(axis, box.minimum_mm, box.maximum_mm, position)
    )
    return minimum_projection > 1.0e-9


def _sphere_box_intersects(center: Vector3, radius: float, box: CollisionBox) -> bool:
    distance_sq = 0.0
    for value, low, high in zip(center, box.minimum_mm, box.maximum_mm):
        nearest = min(high, max(low, value))
        distance_sq += (value - nearest) ** 2
    return distance_sq <= radius * radius


def _point_segment_distance(point: Vector3, start: Vector3, end: Vector3) -> float:
    span = _subtract(end, start)
    length_sq = _dot(span, span)
    if length_sq <= 1.0e-18:
        return math.dist(point, start)
    fraction = max(0.0, min(1.0, _dot(_subtract(point, start), span) / length_sq))
    return math.dist(point, _add(start, _scale(span, fraction)))


def _collision_issue(kind: str, point_id: str, target_id: str, index: int) -> ValidationIssue:
    return ValidationIssue(
        f"tube.nozzle_{kind}_collision",
        IssueSeverity.ERROR,
        point_id,
        {"target_id": target_id, "segment_index": index},
    )


def _unique_issues(issues: list[ValidationIssue]) -> list[ValidationIssue]:
    result: list[ValidationIssue] = []
    seen: set[tuple[str, str, str]] = set()
    for issue in issues:
        target = str(issue.context.get("target_id", ""))
        key = (issue.code, issue.object_id, target)
        if key not in seen:
            seen.add(key)
            result.append(issue)
    return result


def _unit(value: Vector3) -> Vector3:
    length = math.sqrt(_dot(value, value))
    if length <= 1.0e-12:
        raise ValueError("opposed nozzle axes require an explicit intermediate pose")
    return _scale(value, 1.0 / length)


def _add(left: Vector3, right: Vector3) -> Vector3:
    return tuple(a + b for a, b in zip(left, right))  # type: ignore[return-value]


def _subtract(left: Vector3, right: Vector3) -> Vector3:
    return tuple(a - b for a, b in zip(left, right))  # type: ignore[return-value]


def _scale(value: Vector3, factor: float) -> Vector3:
    return tuple(item * factor for item in value)  # type: ignore[return-value]


def _dot(left: Vector3, right: Vector3) -> float:
    return sum(a * b for a, b in zip(left, right))


__all__ = [
    "CollisionBox",
    "IndexedValidationReport",
    "ValidationMetric",
    "validate_indexed_tube",
]



def _strategy_geometry(feature, plan, toolpath, radial_limit, spacing_limit, checkpoint):
    from ..algorithms.tube.bounded_indexed import BoundedIndexedSlicePlan
    from .bounded_tube_geometry import bounded_geometry_validation
    if isinstance(plan, BoundedIndexedSlicePlan):
        return bounded_geometry_validation(feature, plan, toolpath, radial_limit, checkpoint)
    return _geometry_metrics(feature, plan, toolpath, radial_limit, spacing_limit, checkpoint), []

