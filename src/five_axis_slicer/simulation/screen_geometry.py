"""Array kinematics and enclosing proxies for conservative separation screens.

Nothing here decides a collision. Every distance is a lower bound on the
distance between the saved collision proxies; callers add an explicit slack.
"""

from __future__ import annotations

import math
from typing import Mapping

import numpy as np

from ..manufacturing.machine import MachineProfile
from .contracts import SceneInstance, SimulationScene
from .geometry import CollisionGeometry

LIMIT_EPSILON = 1.0e-9  # Same tolerance as MachineProfile soft limits.
ENVELOPE_BINS = 32


class FastKinematics:
    """Matrix FK for screening; None whenever the exact FK could raise."""

    def __init__(self, profile: MachineProfile) -> None:
        self.root = profile.root_link_id
        self.joint_ids = frozenset(joint.joint_id for joint in profile.joints)
        order, known, pending = [], {self.root}, list(profile.joints)
        while pending:
            remaining = [joint for joint in pending if joint.parent_link_id not in known]
            if len(remaining) == len(pending):
                raise ValueError("kinematic chain not resolvable")
            for joint in pending:
                if joint.parent_link_id in known:
                    order.append(joint)
                    known.add(joint.child_link_id)
            pending = remaining
        self._order = []
        for joint in order:
            assert joint.T_parent_from_child_zero is not None
            self._order.append((
                joint.joint_id, joint.parent_link_id, joint.child_link_id,
                joint.joint_type == "rotary", tuple(map(float, joint.axis_direction)),
                tuple(map(float, joint.rotation_center_mm)), float(joint.zero_offset),
                joint.soft_limit_min, joint.soft_limit_max,
                np.asarray(joint.T_parent_from_child_zero.matrix, dtype=float),
            ))

    def fk(self, positions: Mapping[str, float]) -> dict[str, np.ndarray] | None:
        if any(key not in self.joint_ids for key in positions):
            return None
        out = {self.root: np.eye(4)}
        for jid, parent, child, rotary, axis, centre, zero, low, high, zero_pose in self._order:
            value = float(positions.get(jid, 0.0)) + zero
            if (not math.isfinite(value) or (low is not None and value < low - LIMIT_EPSILON)
                    or (high is not None and value > high + LIMIT_EPSILON)):
                return None
            motion = _rotation(axis, centre, value) if rotary else _translation(axis, value)
            out[child] = out[parent] @ (motion @ zero_pose)
        return out

    def fk_batch(self, start: Mapping[str, float], end: Mapping[str, float],
                 u: np.ndarray) -> dict[str, np.ndarray] | None:
        """Link poses (N, 4, 4) at q = start + u (end - start), or None."""
        if any(key not in self.joint_ids for key in (*start, *end)):
            return None
        u = np.asarray(u, dtype=float)
        out = {self.root: np.broadcast_to(np.eye(4), (len(u), 4, 4))}
        for jid, parent, child, rotary, axis, centre, zero, low, high, zero_pose in self._order:
            a, b = float(start.get(jid, 0.0)), float(end.get(jid, 0.0))
            value = a + u * (b - a) + zero
            if (not np.all(np.isfinite(value))
                    or (low is not None and np.any(value < low - LIMIT_EPSILON))
                    or (high is not None and np.any(value > high + LIMIT_EPSILON))):
                return None
            motion = (_rotation_batch(axis, centre, value) if rotary
                      else _translation_batch(axis, value))
            out[child] = np.matmul(out[parent], motion @ zero_pose)
        return out

    def instance_pose(self, scene: SimulationScene, instance: SceneInstance,
                      fk: Mapping[str, np.ndarray]) -> np.ndarray:
        if instance.placement_status == "baked_source" and scene.T_machine_from_source is not None:
            return np.asarray(scene.T_machine_from_source.matrix, dtype=float)
        return fk[instance.link_id] @ np.asarray(instance.T_link_from_part.matrix, dtype=float)


def _translation(axis: tuple[float, ...], distance: float) -> np.ndarray:
    matrix = np.eye(4)
    matrix[:3, 3] = (axis[0] * distance, axis[1] * distance, axis[2] * distance)
    return matrix


def _rotation(axis: tuple[float, ...], centre: tuple[float, ...], angle: float) -> np.ndarray:
    x, y, z = axis
    c, s = math.cos(angle), math.sin(angle)
    k = 1.0 - c
    rotation = np.array([[c + x * x * k, x * y * k - z * s, x * z * k + y * s],
                         [y * x * k + z * s, c + y * y * k, y * z * k - x * s],
                         [z * x * k - y * s, z * y * k + x * s, c + z * z * k]])
    matrix = np.eye(4)
    matrix[:3, :3] = rotation
    matrix[:3, 3] = np.asarray(centre) - rotation @ np.asarray(centre)
    return matrix


def _translation_batch(axis: tuple[float, ...], distance: np.ndarray) -> np.ndarray:
    matrix = np.broadcast_to(np.eye(4), (len(distance), 4, 4)).copy()
    matrix[:, :3, 3] = np.outer(distance, axis)
    return matrix


def _rotation_batch(axis: tuple[float, ...], centre: tuple[float, ...],
                    angle: np.ndarray) -> np.ndarray:
    x, y, z = axis
    c, s = np.cos(angle), np.sin(angle)
    k = 1.0 - c
    matrix = np.broadcast_to(np.eye(4), (len(angle), 4, 4)).copy()
    rotation = matrix[:, :3, :3]
    rotation[:, 0, 0], rotation[:, 0, 1], rotation[:, 0, 2] = c + x * x * k, x * y * k - z * s, x * z * k + y * s
    rotation[:, 1, 0], rotation[:, 1, 1], rotation[:, 1, 2] = y * x * k + z * s, c + y * y * k, y * z * k - x * s
    rotation[:, 2, 0], rotation[:, 2, 1], rotation[:, 2, 2] = z * x * k - y * s, z * y * k + x * s, c + z * z * k
    point = np.asarray(centre, dtype=float)
    matrix[:, :3, 3] = point - rotation @ point
    return matrix


def rigid_inverse_batch(matrix: np.ndarray) -> np.ndarray:
    inverse = np.broadcast_to(np.eye(4), matrix.shape).copy()
    rotation_t = np.swapaxes(matrix[:, :3, :3], 1, 2)
    inverse[:, :3, :3] = rotation_t
    inverse[:, :3, 3] = -np.einsum("nij,nj->ni", rotation_t, matrix[:, :3, 3])
    return inverse


def rigid_inverse(matrix: np.ndarray) -> np.ndarray:
    inverse = np.eye(4)
    inverse[:3, :3] = matrix[:3, :3].T
    inverse[:3, 3] = -matrix[:3, :3].T @ matrix[:3, 3]
    return inverse


class Enclosure:
    """Convex or binned envelope that contains a proxy solid and its surface."""

    def __init__(self, geometry: CollisionGeometry) -> None:
        self.kind = geometry.kind
        self.dimensions = tuple(float(v) for v in geometry.dimensions_mm)
        self.radius = float(geometry.radius_bound_mm)
        self.cone_normals = np.empty((0, 2), dtype=float)
        if self.kind == "mesh":
            self._prepare_mesh(geometry)
        self.spheres = self._cover_spheres()
        eye = np.eye(3)
        self.axis_high = self.support(eye)
        self.axis_low = -self.support(-eye)

    def _prepare_mesh(self, geometry: CollisionGeometry) -> None:
        vertices = np.asarray(geometry.vertices_mm, dtype=float)
        faces = np.asarray(geometry.triangles, dtype=np.int64)
        self.vertices = vertices
        self.low, self.high = vertices.min(axis=0), vertices.max(axis=0)
        rho = np.hypot(vertices[:, 0], vertices[:, 1])
        z = vertices[:, 2]
        tri_z0, tri_z1 = z[faces].min(axis=1), z[faces].max(axis=1)
        # Radial distance is convex, so a triangle's maximum is at a vertex.
        tri_rho = rho[faces].max(axis=1)
        span = max(float(self.high[2] - self.low[2]), 1e-9)
        edges = self.low[2] + span * np.arange(ENVELOPE_BINS + 1) / ENVELOPE_BINS
        edges[-1] = self.high[2]
        radii = np.zeros(ENVELOPE_BINS)
        first = np.clip(np.searchsorted(edges, tri_z0, side="right") - 1, 0, ENVELOPE_BINS - 1)
        last = np.clip(np.searchsorted(edges, tri_z1, side="left") - 1, 0, ENVELOPE_BINS - 1)
        for a, b, value in zip(first, last, tri_rho):
            np.maximum.at(radii, np.arange(a, max(a, b) + 1), value)
        # Any interior point has a horizontal radial ray that exits through a
        # triangle at the same height, so the solid is inside these bins too.
        self.bin_low, self.bin_high, self.bin_radius = edges[:-1], edges[1:], radii
        # The solid of revolution of the convex (rho, z) hull is convex and
        # contains every vertex, hence the mesh's convex hull and the mesh.
        self.hull = _meridian_hull(np.column_stack((np.concatenate((rho, np.zeros(len(z)))),
                                                    np.concatenate((z, z)))))
        self.cone_normals = _hull_cone_normals(self.hull)

    def distance(self, points: np.ndarray) -> np.ndarray:
        """Lower bound from local points to the proxy (zero inside)."""
        if self.kind == "sphere":
            return np.maximum(np.linalg.norm(points, axis=1) - self.dimensions[0], 0.0)
        if self.kind == "box":
            half = np.asarray(self.dimensions) / 2
            return np.linalg.norm(np.maximum(np.abs(points) - half, 0.0), axis=1)
        if self.kind == "cylinder":
            radius, height = self.dimensions
            radial = np.maximum(np.hypot(points[:, 0], points[:, 1]) - radius, 0.0)
            axial = np.maximum(np.abs(points[:, 2]) - height / 2, 0.0)
            return np.hypot(radial, axial)
        box = np.linalg.norm(np.maximum(np.maximum(self.low - points, points - self.high), 0.0),
                             axis=1)
        rho = np.hypot(points[:, 0], points[:, 1])[:, None]
        z = points[:, 2][:, None]
        radial = np.maximum(rho - self.bin_radius[None, :], 0.0)
        axial = np.maximum(np.maximum(self.bin_low[None, :] - z, z - self.bin_high[None, :]), 0.0)
        envelope = np.hypot(radial, axial).min(axis=1)
        hull = _polygon_distance(self.hull, np.column_stack((rho[:, 0], z[:, 0])))
        return np.maximum(np.maximum(box, envelope), hull)

    def support(self, axes: np.ndarray) -> np.ndarray:
        """Maximum of a.x over the proxy for local unit axes (rows)."""
        if self.kind == "sphere":
            return np.full(len(axes), self.dimensions[0])
        if self.kind == "box":
            return np.abs(axes) @ (np.asarray(self.dimensions) / 2)
        if self.kind == "cylinder":
            radius, height = self.dimensions
            axial = np.clip(np.abs(axes[:, 2]), 0.0, 1.0)
            return radius * np.sqrt(np.maximum(1.0 - axial * axial, 0.0)) + height / 2 * axial
        return (self.vertices @ axes.T).max(axis=0)

    def fast_support(self, axes: np.ndarray) -> np.ndarray:
        """O(1) conservative upper support bound for unit local axes (rows)."""
        if self.kind != "mesh":
            return self.support(axes)
        box_sup = np.where(axes >= 0.0, axes * self.high, axes * self.low).sum(axis=1)
        if len(self.hull) < 3:
            return box_sup
        rho_dir = np.hypot(axes[:, 0], axes[:, 1])
        meridian = (rho_dir[:, None] * self.hull[None, :, 0]
                    + axes[:, 2:3] * self.hull[None, :, 1]).max(axis=1) + 1e-9
        return np.minimum(meridian, box_sup)

    def _cover_spheres(self) -> tuple[np.ndarray, np.ndarray]:
        """Spheres whose union contains the proxy, used against another body."""
        if self.kind == "sphere":
            return np.zeros((1, 3)), np.array([self.dimensions[0]])
        if self.kind == "box":
            return _box_cover(np.asarray(self.dimensions) / 2)
        if self.kind == "cylinder":
            radius, height = self.dimensions
            count = int(min(16, max(1, math.ceil(height / max(radius, 1e-9)))))
            z = -height / 2 + height * (np.arange(count) + 0.5) / count
            centres = np.column_stack((np.zeros(count), np.zeros(count), z))
            return centres, np.full(count, math.hypot(radius, height / count / 2))
        centres = np.column_stack((np.zeros(ENVELOPE_BINS), np.zeros(ENVELOPE_BINS),
                                   (self.bin_low + self.bin_high) / 2))
        radii = np.hypot(self.bin_radius, (self.bin_high - self.bin_low) / 2)
        return centres, radii


def _hull_cone_normals(hull: np.ndarray) -> np.ndarray:
    """Sloped outward (alpha_rho, beta_z) normals of a CCW 2D meridian hull."""
    if len(hull) < 3:
        return np.empty((0, 2), dtype=float)
    edge = np.roll(hull, -1, axis=0) - hull
    lengths = np.hypot(edge[:, 0], edge[:, 1])
    valid = lengths > 1e-12
    edge, lengths = edge[valid], lengths[valid]
    normals = np.column_stack((edge[:, 1] / lengths, -edge[:, 0] / lengths))
    sloped = (normals[:, 0] > 1e-6) & (np.abs(normals[:, 1]) > 1e-6)
    return normals[sloped]


def _meridian_hull(points: np.ndarray) -> np.ndarray:
    """Counter-clockwise convex hull (monotone chain) of 2D points."""
    unique = np.unique(np.round(points, 12), axis=0)
    ordered = sorted(map(tuple, unique.tolist()))
    if len(ordered) < 3:
        return np.asarray(ordered, dtype=float)

    def cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in ordered:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(ordered):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return np.asarray(lower[:-1] + upper[:-1], dtype=float)


def _polygon_distance(polygon: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Distance to a convex CCW polygon (zero inside); rounding is inward-safe."""
    if len(polygon) < 3:
        return np.zeros(len(points))
    start = polygon
    edge = np.roll(polygon, -1, axis=0) - polygon
    relative = points[:, None, :] - start[None, :, :]
    cross = edge[None, :, 0] * relative[:, :, 1] - edge[None, :, 1] * relative[:, :, 0]
    inside = (cross >= -1e-12).all(axis=1)
    length2 = np.maximum((edge * edge).sum(axis=1), 1e-300)
    t = np.clip((relative * edge[None]).sum(axis=2) / length2[None], 0.0, 1.0)
    nearest = relative - t[:, :, None] * edge[None]
    distance = np.sqrt((nearest * nearest).sum(axis=2)).min(axis=1)
    # Hull vertices were rounded to 1e-12 mm; subtract that from the bound.
    return np.where(inside, 0.0, np.maximum(distance - 1e-9, 0.0))


def _box_cover(half: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    smallest = max(float(half.min()) * 2, 1e-9)
    counts = [int(min(8, max(1, math.ceil(2 * h / smallest)))) for h in half]
    axes = [(-h + 2 * h * (np.arange(n) + 0.5) / n) for h, n in zip(half, counts)]
    grid = np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, 3)
    cell = half / np.asarray(counts)
    return grid, np.full(len(grid), float(np.linalg.norm(cell)))


def pair_distance_lower(first: Enclosure, second: Enclosure,
                        first_pose: np.ndarray, second_pose: np.ndarray) -> float:
    """Lower bound between two posed proxies from sphere covers and axis gaps."""
    second_in_first = rigid_inverse(first_pose) @ second_pose
    first_in_second = rigid_inverse(second_in_first)
    best = 0.0
    for target, source, transform in ((first, second, second_in_first),
                                      (second, first, first_in_second)):
        centres, radii = source.spheres
        local = centres @ transform[:3, :3].T + transform[:3, 3]
        best = max(best, float((target.distance(local) - radii).min()))
    offset = second_in_first[:3, 3]
    axes = [np.eye(3), second_in_first[:3, :3].T]
    norm = float(np.linalg.norm(offset))
    if norm > 1e-9:
        axes.append((offset / norm)[None, :])
    directions = np.concatenate(axes)
    upper_first = first.support(directions)
    lower_second = (directions @ offset
                    - second.support(-directions @ second_in_first[:3, :3]))
    upper_second = (directions @ offset
                    + second.support(directions @ second_in_first[:3, :3]))
    lower_first = -first.support(-directions)
    gaps = np.maximum(lower_second - upper_first, lower_first - upper_second)
    return max(best, float(gaps.max()))
