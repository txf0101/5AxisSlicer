"""C++17 native dispatch helper for incremental IPW and obstacle collision checks."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np

from .._native_accel import native_ipw_collisions
from ..manufacturing.resources import NozzleProfile
from ..manufacturing.setup import IssueSeverity, ValidationIssue
from ..manufacturing.toolpath import GeneratedToolpath


def _pack_collision_arrays(
    points: tuple[Any, ...], motion_points: tuple[Any, ...], obstacles: tuple[Any, ...]
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    n = len(points)
    tp_pos = np.array([p.position for p in points], dtype=np.float64)
    tp_axis = np.array([p.nozzle_axis for p in points], dtype=np.float64)
    if motion_points is points:
        mot_pos, mot_axis = tp_pos, tp_axis
    else:
        mot_pos = np.array([p.position for p in motion_points], dtype=np.float64)
        mot_axis = np.array([p.nozzle_axis for p in motion_points], dtype=np.float64)
    is_dep = np.fromiter(
        (1 if p.point_type == "deposition" else 0 for p in points), dtype=np.uint8, count=n
    )
    bead_rad = _bead_radius_array(points, is_dep)
    obs_bounds = (
        np.array([[*o.minimum_mm, *o.maximum_mm] for o in obstacles], dtype=np.float64)
        if obstacles
        else np.empty((0, 6), dtype=np.float64)
    )
    obs_is_sub = np.fromiter(
        (1 if o.role == "substrate" else 0 for o in obstacles),
        dtype=np.uint8,
        count=len(obstacles),
    )
    return tp_pos, tp_axis, mot_pos, mot_axis, is_dep, bead_rad, obs_bounds, obs_is_sub


def _hits_to_issues(
    raw_hits: list[tuple[int, int, int, int]],
    points: tuple[Any, ...],
    obstacles: tuple[Any, ...],
) -> list[ValidationIssue]:
    return [
        ValidationIssue(
            "tube.nozzle_obstacle_collision" if kind == 0 else "tube.nozzle_ipw_collision",
            IssueSeverity.ERROR,
            points[right_idx].point_id,
            {
                "target_id": (
                    obstacles[target_idx].obstacle_id if kind == 0 else points[target_idx].point_id
                ),
                "segment_index": seg_idx,
            },
        )
        for kind, right_idx, target_idx, seg_idx in raw_hits
    ]


def try_native_collision_issues(
    toolpath: GeneratedToolpath,
    motion_points: tuple[Any, ...],
    nozzle: NozzleProfile,
    obstacles: tuple[Any, ...],
    sample_error: float,
    *,
    check_ipw: bool,
    checkpoint: Callable[[], None] | None,
    stop_on_collision: bool,
) -> tuple[list[ValidationIssue], int] | None:
    """Run C++17 incremental collision check when available; return None to fall back."""
    points = toolpath.points
    if len(points) < 2 or not nozzle.outer_profile_rz_mm:
        return None
    if not obstacles and check_ipw and all(z >= 0.0 for _, z in nozzle.outer_profile_rz_mm):
        return None
    tp_pos, tp_axis, mot_pos, mot_axis, is_dep, bead_rad, obs_bounds, obs_is_sub = (
        _pack_collision_arrays(points, motion_points, obstacles)
    )
    profile = np.asarray(nozzle.outer_profile_rz_mm, dtype=np.float64)
    result = native_ipw_collisions(
        tp_pos, tp_axis, mot_pos, mot_axis, is_dep, bead_rad, profile,
        obs_bounds, obs_is_sub, sample_error, check_ipw, stop_on_collision, checkpoint,
    )
    if result is None:
        return None
    checked, raw_hits = result
    return _hits_to_issues(raw_hits, points, obstacles), int(checked)


def _bead_radius_array(points: tuple[Any, ...], is_dep: np.ndarray) -> np.ndarray:
    n = len(points)
    widths = np.fromiter((p.bead_width_mm or 0.0 for p in points), dtype=np.float64, count=n)
    heights = np.fromiter((p.layer_height_mm or 0.0 for p in points), dtype=np.float64, count=n)
    per_pt = np.maximum(widths, heights)
    bead_rad = np.zeros(n, dtype=np.float64)
    bead_rad[1:] = np.maximum(per_pt[:-1], per_pt[1:]) * 0.5
    bead_rad[is_dep == 0] = 0.0
    return bead_rad


__all__ = ["try_native_collision_issues"]
