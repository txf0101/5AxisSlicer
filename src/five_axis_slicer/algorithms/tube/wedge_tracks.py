"""Attach wall-track widths to bounded-column candidates without qualification."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math

import numpy as np

from ...models import Vector3
from .bounded_wedge_paths import build_bounded_candidates
from .wall_tracks import WallTrackPoint
from .wedge_layers import LayerBand
from .wedge_path_candidates import ResidualTask


@dataclass(frozen=True, slots=True)
class WedgeTrackPoint:
    position: Vector3
    height_mm: float
    width_mm: float
    outward_normal: Vector3
    build_axis: Vector3


@dataclass(frozen=True, slots=True)
class WedgeTrackCandidates:
    paths: tuple[tuple[WedgeTrackPoint, ...], ...]
    residual_tasks: tuple[ResidualTask, ...]
    ready_for_export: bool = False
    limitations: tuple[str, ...] = (
        "finite_width_volume_coverage_support_and_collision_not_verified",
        "interpolated_section_width_not_calibrated_printability",
    )


def _unit(normal: Vector3) -> Vector3:
    length = math.hypot(*normal)
    if len(normal) != 3 or not math.isfinite(length) or length <= 1e-12:
        raise ValueError("wall-track normal must be finite and nonzero")
    return tuple(v / length for v in normal)  # type: ignore[return-value]


def _attributes(
    position: Vector3, projected: tuple[Vector3, ...], track: Sequence[WallTrackPoint],
) -> tuple[float, Vector3]:
    matches = []
    for index, (a, b) in enumerate(zip(projected, projected[1:])):
        delta = tuple(y - x for x, y in zip(a, b))
        length2 = math.fsum(v * v for v in delta)
        if length2 <= 1e-24:
            continue
        t = max(0., min(1., math.fsum((p - x) * v for p, x, v in zip(position, a, delta)) / length2))
        nearest = tuple(x + t * v for x, v in zip(a, delta))
        distance = math.dist(position, nearest)
        if distance <= 1e-8:
            first, last = track[index], track[index + 1]
            width = (1 - t) * first.width_mm + t * last.width_mm
            normal = _unit(tuple((1 - t) * x + t * y for x, y in zip(
                first.outward_normal, last.outward_normal)))  # type: ignore[arg-type]
            matches.append((distance, width, normal))
    if not matches:
        raise ValueError("bounded point has no matching projected wall-track segment")
    _, width, normal = min(matches, key=lambda item: item[0])
    if any(abs(w - width) > 1e-8 or math.dist(n, normal) > 1e-8 for _, w, n in matches):
        raise ValueError("ambiguous overlapping wall-track attributes")
    return width, normal


def _batch_attributes(
    query_positions: np.ndarray,
    seg_a: np.ndarray,
    seg_ab: np.ndarray,
    seg_len2: np.ndarray,
    seg_valid: np.ndarray,
    track: Sequence[WallTrackPoint],
) -> list[tuple[float, Vector3]]:
    """Exact vectorized equivalent of calling ``_attributes`` on each query point."""
    # (Q, K, 3)
    pa = query_positions[:, None, :] - seg_a[None, :, :]
    safe_len2 = np.where(seg_valid, seg_len2, 1.0)
    t = np.clip(np.einsum("qki,ki->qk", pa, seg_ab) / safe_len2[None, :], 0.0, 1.0)
    nearest = seg_a[None, :, :] + t[:, :, None] * seg_ab[None, :, :]
    diff = query_positions[:, None, :] - nearest
    dist = np.sqrt(np.einsum("qki,qki->qk", diff, diff))
    hit_mask = (dist <= 1e-8) & seg_valid[None, :]
    results: list[tuple[float, Vector3]] = []
    for q_idx in range(query_positions.shape[0]):
        hit_indices = np.flatnonzero(hit_mask[q_idx])
        if hit_indices.size == 0:
            raise ValueError("bounded point has no matching projected wall-track segment")
        matches = []
        for idx in hit_indices:
            i = int(idx)
            ti = float(t[q_idx, i])
            first, last = track[i], track[i + 1]
            width = (1.0 - ti) * first.width_mm + ti * last.width_mm
            normal = _unit((
                (1.0 - ti) * first.outward_normal[0] + ti * last.outward_normal[0],
                (1.0 - ti) * first.outward_normal[1] + ti * last.outward_normal[1],
                (1.0 - ti) * first.outward_normal[2] + ti * last.outward_normal[2],
            ))
            matches.append((float(dist[q_idx, i]), width, normal))
        _, width, normal = min(matches, key=lambda item: item[0])
        if any(abs(w - width) > 1e-8 or math.dist(n, normal) > 1e-8 for _, w, n in matches):
            raise ValueError("ambiguous overlapping wall-track attributes")
        results.append((width, normal))
    return results


def build_wedge_tracks(
    band: LayerBand, track: Sequence[WallTrackPoint], nominal_height: float,
) -> WedgeTrackCandidates:
    """Reuse bounded geometry; recover attributes only on matching projections."""
    for point in track:
        if not math.isfinite(point.width_mm) or point.width_mm <= 0:
            raise ValueError("wall-track width must be finite and positive")
        if len(point.position) != 3 or not all(math.isfinite(v) for v in point.position):
            raise ValueError("wall-track positions must be finite 3D points")
        _unit(point.outward_normal)
    positions = tuple(p.position for p in track)
    bounded = build_bounded_candidates(band, positions, nominal_height)
    if not bounded.paths:
        return WedgeTrackCandidates((), bounded.residual_tasks)
    origin_arr = np.asarray(band.origin, dtype=np.float64)
    axis_arr = np.asarray(band.build_axis, dtype=np.float64)
    pos_arr = np.asarray(positions, dtype=np.float64)
    proj_arr = pos_arr - np.einsum("ni,i->n", pos_arr - origin_arr, axis_arr)[:, None] * axis_arr
    seg_a = proj_arr[:-1]
    seg_ab = proj_arr[1:] - seg_a
    seg_len2 = np.einsum("ki,ki->k", seg_ab, seg_ab)
    seg_valid = seg_len2 > 1e-24
    paths: list[tuple[WedgeTrackPoint, ...]] = []
    for path in bounded.paths:
        if not path:
            paths.append(())
            continue
        q_raw = np.asarray([r.position for r in path], dtype=np.float64)
        q_proj = q_raw - np.einsum("qi,i->q", q_raw - origin_arr, axis_arr)[:, None] * axis_arr
        attrs = _batch_attributes(q_proj, seg_a, seg_ab, seg_len2, seg_valid, track)
        points = [
            WedgeTrackPoint(residual.position, residual.height_mm, width, normal, residual.build_axis)
            for residual, (width, normal) in zip(path, attrs, strict=True)
        ]
        paths.append(tuple(points))
    return WedgeTrackCandidates(tuple(paths), bounded.residual_tasks)

