"""Vectorised separation certificates that the exact interval path would also reach.

A pair is skipped only when every node that ``MotionValidator`` could visit is
proved separated from lower distance bounds with the same thresholds, so the
exact path would emit no collision, clearance or indeterminate cell. Bottom
contact is mirrored only away from its round-off threshold. Anything else is
deferred unchanged to the exact path, preserving report order and statistics.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Callable, Mapping, Sequence

import numpy as np

from ..manufacturing.machine import MachineProfile
from .contracts import SceneInstance, SimulationScene
from .geometry import CollisionGeometry
from .material import DepositedBead
from .motion import MotionValidator
from .motion_bounds import displacement_bound
from .process_contact import _ROUND_OFF_MM, _has_bottom_rule, _supported_tip
from .screen_beads import COVER, BeadArrays, BeadTable
from .screen_geometry import Enclosure, FastKinematics, pair_distance_lower, rigid_inverse

SLACK_MM = 1e-5
BAND_MM = 1e-10
MAX_DEPTH = 6
DEFER, CERTIFIED, ALLOWED = 0, 1, 2


def interval_depth(minimum_u_span: float) -> int:
    """Deepest bisection level before the exact path would emit a leaf."""
    depth = 0
    while depth < MAX_DEPTH and 2.0 ** -depth > minimum_u_span:
        depth += 1
    return depth


def certify_nodes(distance: Callable[..., np.ndarray],
                  threshold: Callable[[np.ndarray, np.ndarray], np.ndarray],
                  count: int, depth: int) -> np.ndarray:
    """Replay the validator's bisection; distances are lower bounds."""
    certified = np.ones(count, dtype=bool)
    pair: np.ndarray = np.arange(count)
    lo: np.ndarray = np.zeros(count)
    hi: np.ndarray = np.ones(count)
    for level in range(depth + 1):
        if not len(pair):
            break
        need_left = threshold(pair, hi - lo)
        rest = ~(_call_distance(distance, pair, lo, need_left) > need_left)
        pair, lo, hi = pair[rest], lo[rest], hi[rest]
        if not len(pair):
            break
        mid = (lo + hi) / 2
        need_mid = threshold(pair, (hi - lo) / 2)
        rest = ~(_call_distance(distance, pair, mid, need_mid) > need_mid)
        pair, lo, hi, mid = pair[rest], lo[rest], hi[rest], mid[rest]
        if level == depth:
            break
        pair = np.concatenate((pair, pair))
        lo, hi = np.concatenate((lo, mid)), np.concatenate((mid, hi))
    certified[pair] = False
    return certified


def _call_distance(distance: Callable[..., np.ndarray], pair: np.ndarray,
                   u: np.ndarray, need: np.ndarray) -> np.ndarray:
    try:
        return distance(pair, u, need)
    except TypeError:
        return distance(pair, u)


class _PoseSampler:
    """Batched FK at interval fractions, cached for one joint interval."""

    def __init__(self, kinematics: FastKinematics, start: Mapping[str, float],
                 end: Mapping[str, float]) -> None:
        self.kinematics, self.start, self.end = kinematics, start, end
        self.cache: dict[float, dict[str, np.ndarray] | None] = {}

    def poses(self, values: np.ndarray) -> list[dict[str, np.ndarray] | None]:
        missing = [v for v in dict.fromkeys(values.tolist()) if v not in self.cache]
        if missing:
            batch = self.kinematics.fk_batch(self.start, self.end, np.asarray(missing))
            for n, value in enumerate(missing):
                self.cache[value] = (None if batch is None else
                                     {link: pose[n] for link, pose in batch.items()})
        return [self.cache[v] for v in values.tolist()]


class SimulationScreen:
    """Per-run conservative screen shared by material and scene pairs."""

    def __init__(self, scene: SimulationScene, profile: MachineProfile,
                 geometries: Mapping[str, CollisionGeometry], validator: MotionValidator,
                 *, minimum_u_span: float, max_queries: int, fast_fcl: bool,
                 bead_table: BeadTable | None = None) -> None:
        self.scene, self.profile, self.geometries = scene, profile, geometries
        self.validator = validator
        self.kinematics = FastKinematics(profile)
        self.instances = {item.instance_id: item for item in scene.instances}
        self.enclosures = {key: Enclosure(geometry) for key, geometry in geometries.items()
                           if key in self.instances and geometry.watertight}
        self.beads = bead_table if bead_table is not None else BeadTable()
        self.fast_fcl = fast_fcl
        self.material_depth = interval_depth(max(minimum_u_span, 1 / 64))
        self.scene_depth = interval_depth(validator.minimum_u_span)
        self._bottom: dict[tuple[str, str], tuple[bool, float]] = {}
        self.links = {profile.root_link_id, *(joint.child_link_id for joint in profile.joints)}
        self.enabled = (not validator._invalid_pose
                        and min(max_queries, validator.max_queries) > 2 ** (MAX_DEPTH + 1) + 1)
        self.counts: Counter[str] = Counter()

    def _positions(self, start: Mapping[str, float], end: Mapping[str, float]
                   ) -> tuple[dict[str, float], dict[str, float]] | None:
        joints = self.profile.joint_map
        if any(key not in joints for key in set(start) | set(end)):
            return None
        a = {key: float(start.get(key, 0.0)) for key in joints}
        b = {key: float(end.get(key, 0.0)) for key in joints}
        if any(not math.isfinite(v) for v in (*a.values(), *b.values())):
            return None
        return a, b

    def _bound(self, instance: SceneInstance, geometry: CollisionGeometry,
               a: Mapping[str, float], b: Mapping[str, float]) -> float:
        return displacement_bound(self.profile, instance, geometry, a, b, 1.0) - 1e-9

    def scene_pairs(self, pairs: Sequence[tuple[str, str]], start: Mapping[str, float],
                    end: Mapping[str, float], clearance_mm: float) -> list[bool]:
        """Per pair: True if the exact check would certify the whole segment."""
        result = [False] * len(pairs)
        positions = self._positions(start, end) if self.enabled else None
        usable = [i for i, (x, y) in enumerate(pairs)
                  if x in self.enclosures and y in self.enclosures]
        if positions is None or not usable:
            return result
        a, b = positions
        sampler = _PoseSampler(self.kinematics, a, b)
        uncertainty = np.asarray([self.geometries[pairs[i][0]].approximation_mm
                                  + self.geometries[pairs[i][1]].approximation_mm
                                  for i in usable])
        motion = np.asarray([sum(self._bound(self.instances[key], self.geometries[key], a, b)
                                 for key in pairs[i]) for i in usable])

        def distance(local: np.ndarray, u: np.ndarray) -> np.ndarray:
            out = np.full(len(local), -math.inf)
            for n, (k, fk) in enumerate(zip(local.tolist(), sampler.poses(u))):
                if fk is None:
                    continue
                first, second = pairs[usable[k]]
                out[n] = pair_distance_lower(
                    self.enclosures[first], self.enclosures[second],
                    self.kinematics.instance_pose(self.scene, self.instances[first], fk),
                    self.kinematics.instance_pose(self.scene, self.instances[second], fk))
            return out - SLACK_MM

        def threshold(local: np.ndarray, width: np.ndarray) -> np.ndarray:
            return clearance_mm + uncertainty[local] + width * motion[local] + 2e-9

        passed = certify_nodes(distance, threshold, len(usable), self.scene_depth)
        self.counts["scene_certified"] += int(passed.sum())
        self.counts["scene_deferred"] += int((~passed).sum())
        for k, ok in zip(usable, passed.tolist()):
            result[k] = bool(ok)
        return result

    def material_codes(self, existing: Sequence[DepositedBead], q0: Mapping[str, float],
                       q1: Mapping[str, float], event_type: str) -> dict[tuple[int, str], int]:
        """Decision per (bead position, tool id); missing keys mean defer."""
        if not self.enabled or not existing:
            return {}
        link = existing[0].link_id
        if link not in self.links or any(bead.link_id != link for bead in existing):
            return {}
        positions = self._positions(q0, q1)
        if positions is None:
            return {}
        table = self.beads.arrays(existing)
        if table is None:
            return {}
        sampler = _PoseSampler(self.kinematics, *positions)
        codes: dict[tuple[int, str], int] = {}
        for tool in self.scene.instances:
            if tool.role != "tool" or tool.link_id == link or tool.instance_id not in self.enclosures:
                continue
            decided = self._tool_codes(tool, table, link, positions, sampler, q0, q1, event_type)
            if decided is None:
                continue
            for i in np.flatnonzero(decided).tolist():
                codes[(i, tool.instance_id)] = int(decided[i])
        return codes

    def _tool_codes(self, tool: SceneInstance, table: BeadArrays, link: str,
                    positions: tuple[dict[str, float], dict[str, float]],
                    sampler: _PoseSampler, q0: Mapping[str, float], q1: Mapping[str, float],
                    event_type: str) -> np.ndarray | None:
        allowed = self._allowed(tool, table, link, sampler, q0, q1, event_type)
        if allowed is None:
            self.counts["pose_unavailable"] += len(table.rows)
            return None
        codes = np.where(allowed == 1, ALLOWED, DEFER)
        candidates = np.flatnonzero(allowed == 0)
        self.counts["allowed"] += int((allowed == 1).sum())
        self.counts["contact_ambiguous"] += int((allowed == -1).sum())
        if not len(candidates):
            return codes
        certified = self._certify_material(tool, table, link, positions, sampler, candidates)
        self.counts["certified"] += int(certified.sum())
        self.counts["uncertified"] += int((~certified).sum())
        codes[candidates[certified]] = CERTIFIED
        return codes

    def _tool_from_link(self, tool: SceneInstance, link: str,
                        poses: Sequence[dict[str, np.ndarray] | None]) -> np.ndarray:
        out = np.full((len(poses), 4, 4), np.nan)
        for n, fk in enumerate(poses):
            if fk is not None:
                out[n] = rigid_inverse(self.kinematics.instance_pose(self.scene, tool, fk)) @ fk[link]
        return out

    def _certify_material(self, tool: SceneInstance, table: BeadArrays, link: str,
                          positions: tuple[dict[str, float], dict[str, float]],
                          sampler: _PoseSampler, candidates: np.ndarray) -> np.ndarray:
        geometry = self.geometries[tool.instance_id]
        enclosure = self.enclosures[tool.instance_id]
        nominal = not self.fast_fcl and geometry.nozzle_profile is not None
        tool_motion = self._bound(tool, geometry, *positions)
        alpha, beta = _chain_coefficients(self.profile, link, *positions)
        rows = table.rows[candidates]
        motion = tool_motion + alpha + beta * (rows[:, 3] + np.linalg.norm(rows[:, 0:3], axis=1))
        uncertainty = geometry.approximation_mm + rows[:, 4]
        floor = np.where(nominal & (rows[:, 5] > 0.5), uncertainty, 0.0)
        centres, radii, _ = table.cover(candidates)
        transforms: dict[float, np.ndarray] = {}

        def distance(local: np.ndarray, u: np.ndarray, need: np.ndarray) -> np.ndarray:
            missing = [v for v in np.unique(u).tolist() if v not in transforms]
            if missing:
                found = self._tool_from_link(tool, link, sampler.poses(np.asarray(missing)))
                transforms.update(zip(missing, found))
            matrix = np.stack([transforms[v] for v in u.tolist()])
            return _material_distance_lower(enclosure, table, candidates, local, matrix,
                                            centres, radii, need)

        def threshold(local: np.ndarray, width: np.ndarray) -> np.ndarray:
            return uncertainty[local] + np.maximum(floor[local], width * motion[local]) + 2e-9

        return certify_nodes(distance, threshold, len(candidates), self.material_depth)

    def _allowed(self, tool: SceneInstance, table: BeadArrays, link: str,
                 sampler: _PoseSampler, q0: Mapping[str, float], q1: Mapping[str, float],
                 event_type: str) -> np.ndarray | None:
        count = len(table.rows)
        ok, bottom = self._bottom_precondition(tool, event_type)
        if not ok or any(j.joint_type == "rotary" and q0.get(j.joint_id, 0) != q1.get(j.joint_id, 0)
                         for j in self.profile.joints):
            return np.zeros(count, dtype=np.int64)
        matrices = self._tool_from_link(tool, link, sampler.poses(np.array([0.0, 1.0])))
        if not np.all(np.isfinite(matrices)):
            return None
        h0, h1 = (table.top(matrix) - bottom for matrix in matrices)
        bad = ~(np.isfinite(h0) & np.isfinite(h1))
        h0, h1 = np.where(bad, 0.0, h0), np.where(bad, 0.0, h1)
        limit = _ROUND_OFF_MM
        near = [_le(np.abs(h), limit) for h in (h0, h1)]
        if event_type == "extrude":
            value = _and(*near)
        else:
            below = [_le(h, limit) for h in (h0, h1)]
            entering = [_le(h, -limit) for h in (h0, h1)]
            value = _and(_and(*below), _or(*near), _or(*entering))
        return np.where(bad, -1, value)

    def _bottom_precondition(self, tool: SceneInstance, event_type: str) -> tuple[bool, float]:
        key = (tool.instance_id, event_type)
        if key not in self._bottom:
            self._bottom[key] = _bottom_rule(self.validator, tool, event_type)
        return self._bottom[key]


def _material_distance_lower(enclosure: Enclosure, table: BeadArrays,
                             candidates: np.ndarray, local: np.ndarray,
                             matrix: np.ndarray, centres: np.ndarray,
                             radii: np.ndarray, need: np.ndarray) -> np.ndarray:
    """Progressive separating-hyperplane + concave sphere-cover distance bound."""
    valid = np.isfinite(matrix[:, 0, 0])
    out = np.full(len(local), -math.inf)
    active = np.flatnonzero(valid)
    if not len(active):
        return out
    # Stage 1: tool Z, X, Y separating planes (O(1) tool bounds, kills lower layers first).
    for axis in (2, 0, 1):
        if not len(active):
            return out - SLACK_MM
        sub_idx = candidates[local[active]]
        d_link = matrix[active, axis, :3]
        t_axis = matrix[active, axis, 3]
        low, high = table.projection_bounds(sub_idx, d_link)
        gap = np.maximum((t_axis + low) - enclosure.axis_high[axis],
                         enclosure.axis_low[axis] - (t_axis + high))
        out[active] = np.maximum(out[active], gap)
        active = active[out[active] - SLACK_MM <= need[active]]
    if not len(active):
        return out - SLACK_MM
    # Stage 2: closest-approach radial, cone frustum and bead cross-section SAT axes.
    out[active] = np.maximum(out[active], _oriented_sat_gap(enclosure, table, candidates,
                                                            local[active], matrix[active]))
    active = active[out[active] - SLACK_MM <= need[active]]
    if not len(active):
        return out - SLACK_MM
    # Stage 3: 4-sphere cover against non-convex Z-binned tool profile.
    spheres = local[active, None] * len(COVER) + np.arange(len(COVER))[None, :]
    points = centres[spheres]
    moved = (np.einsum("nij,nkj->nki", matrix[active, :3, :3], points)
             + matrix[active, None, :3, 3])
    gaps = enclosure.distance(moved.reshape(-1, 3)).reshape(len(active), len(COVER))
    best = (gaps - radii[spheres]).min(axis=1)
    out[active] = np.maximum(out[active], np.where(np.isfinite(best), best, -math.inf))
    return out - SLACK_MM


def _oriented_sat_gap(enclosure: Enclosure, table: BeadArrays,
                      candidates: np.ndarray, sub_local: np.ndarray,
                      sub_matrix: np.ndarray) -> np.ndarray:
    idx = candidates[sub_local]
    rows = table.rows[idx]
    rot, tr = sub_matrix[:, :3, :3], sub_matrix[:, :3, 3]
    c_xy = np.einsum("nij,nj->ni", rot[:, :2, :3], rows[:, 0:3]) + tr[:, :2]
    a_xy = np.einsum("nij,nj->ni", rot[:, :2, :3], rows[:, 43:46])
    s_xy, d_xy = c_xy - a_xy, 2.0 * a_xy
    denom = np.maximum((d_xy * d_xy).sum(axis=1), 1e-30)
    tau = np.clip(-(s_xy * d_xy).sum(axis=1) / denom, 0.0, 1.0)
    p_xy = s_xy + tau[:, None] * d_xy
    p_norm = np.hypot(p_xy[:, 0], p_xy[:, 1])
    ux = np.where(p_norm > 1e-12, p_xy[:, 0] / np.maximum(p_norm, 1e-30), 1.0)
    uy = np.where(p_norm > 1e-12, p_xy[:, 1] / np.maximum(p_norm, 1e-30), 0.0)
    axes_tool = [np.column_stack((ux, uy, np.zeros(len(idx))))]
    for alpha, beta in enclosure.cone_normals.tolist():
        axes_tool.append(np.column_stack((alpha * ux, alpha * uy, np.full(len(idx), beta))))
    is_sw = (rows[:, 5] > 0.5)[:, None]
    for sw_col, box_col in ((30, 12), (24, 9)):
        link_ax = np.where(is_sw, rows[:, sw_col:sw_col + 3], rows[:, box_col:box_col + 3])
        tool_ax = np.einsum("nij,nj->ni", rot, link_ax)
        norms = np.linalg.norm(tool_ax, axis=1)
        safe = np.where(norms[:, None] > 1e-12, tool_ax / np.maximum(norms[:, None], 1e-30),
                        np.array([[0.0, 0.0, 1.0]]))
        axes_tool.append(safe)
    best = np.full(len(idx), -math.inf)
    for u_tool in axes_tool:
        d_link = np.einsum("nji,nj->ni", rot, u_tool)
        t_proj = np.einsum("ni,ni->n", tr, u_tool)
        low, high = table.projection_bounds(idx, d_link)
        sup_pos = enclosure.fast_support(u_tool)
        sup_neg = enclosure.fast_support(-u_tool)
        gap = np.maximum((t_proj + low) - sup_pos, -sup_neg - (t_proj + high))
        best = np.maximum(best, gap)
    return best


def _bottom_rule(validator: MotionValidator, tool: SceneInstance,
                 event_type: str) -> tuple[bool, float]:
    scene = validator.scene
    geometry = validator.geometries.get(tool.instance_id)
    if (not _supported_tip(validator, tool, event_type)
            or not _has_bottom_rule(validator, tool.instance_id, event_type)):
        return False, 0.0
    assert geometry is not None and scene.T_tool_from_tcp is not None
    bottom = (-geometry.dimensions_mm[1] / 2 if geometry.kind == "cylinder"
              else min(vertex[2] for vertex in geometry.vertices_mm))
    tcp = (tool.T_link_from_part.inverse() @ scene.T_tool_from_tcp).translation
    if max(abs(tcp[0]), abs(tcp[1]), abs(tcp[2] - bottom)) > _ROUND_OFF_MM:
        return False, 0.0
    return True, bottom


def _le(x: np.ndarray | float, y: np.ndarray | float) -> np.ndarray:
    """Three-valued x <= y (equivalently x < y) outside an indifference band."""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    yes = x < y - BAND_MM
    no = x > y + BAND_MM
    return np.where(yes, 1, np.where(no, 0, -1))


def _and(*values: np.ndarray) -> np.ndarray:
    stack = np.stack(values)
    return np.where((stack == 0).any(axis=0), 0, np.where((stack == -1).any(axis=0), -1, 1))


def _or(*values: np.ndarray) -> np.ndarray:
    stack = np.stack(values)
    return np.where((stack == 1).any(axis=0), 1, np.where((stack == -1).any(axis=0), -1, 0))


def _chain_coefficients(profile: MachineProfile, link_id: str, start: Mapping[str, float],
                        end: Mapping[str, float]) -> tuple[float, float]:
    """displacement_bound(width=1) of a body on ``link_id`` is alpha + beta*r0."""
    by_child = {joint.child_link_id: joint for joint in profile.joints}
    child, radius, alpha, beta = link_id, 0.0, 0.0, 0.0
    while child in by_child:
        joint = by_child[child]
        assert joint.T_parent_from_child_zero is not None
        radius += math.sqrt(sum(row[3] * row[3] for row in joint.T_parent_from_child_zero.matrix[:3]))
        delta = abs(end[joint.joint_id] - start[joint.joint_id])
        if joint.joint_type == "rotary":
            centre = math.sqrt(sum(v * v for v in joint.rotation_center_mm))
            alpha += delta * (radius + centre)
            beta += delta
            radius += 2 * centre
        else:
            axis_norm = math.sqrt(sum(v * v for v in joint.axis_direction))
            alpha += delta * axis_norm
            radius += max(abs(start[joint.joint_id] + joint.zero_offset),
                          abs(end[joint.joint_id] + joint.zero_offset)) * axis_norm
        child = joint.parent_link_id
    return alpha * (1 + 1e-12) + 1e-12, beta * (1 + 1e-12)
