"""Bit-identical, cached replacement for the per-substep tool AABB.

Uses the run's FK cache (same ``forward_kinematics`` values) and evaluates
``RigidTransform.transform_point`` for all mesh vertices with numpy in the
same per-element operation order, so query boxes and candidates are equal.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import numpy as np

from .contracts import SceneInstance, SimulationScene
from .geometry import CollisionGeometry
from .material_sweep import transformed_geometry_bounds
from .motion_pose import MotionPoseCache

_VERTICES: dict[int, tuple[CollisionGeometry, tuple[np.ndarray, np.ndarray, np.ndarray]]] = {}


def _columns(geometry: CollisionGeometry) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    cached = _VERTICES.get(id(geometry))
    if cached is None or cached[0] is not geometry:
        array = np.asarray(geometry.vertices_mm, dtype=np.float64)
        if len(_VERTICES) > 256:
            _VERTICES.clear()
        cached = (geometry, (array[:, 0].copy(), array[:, 1].copy(), array[:, 2].copy()))
        _VERTICES[id(geometry)] = cached
    return cached[1]


def mesh_bounds(geometry: CollisionGeometry, matrix: Any) -> tuple[list[float], list[float]]:
    x, y, z = _columns(geometry)
    lower, upper = [], []
    for row in range(3):
        m = matrix[row]
        values = m[0] * x + m[1] * y + m[2] * z + m[3]
        lower.append(float(values.min()))
        upper.append(float(values.max()))
    return lower, upper


def fast_tool_bounds(pose_cache: MotionPoseCache, scene: SimulationScene,
                     geometries: Mapping[str, CollisionGeometry],
                     tool_items: Sequence[SceneInstance],
                     positions: Sequence[Mapping[str, float]], link_id: str,
                     ) -> tuple[list[float], list[float]]:
    minimum = [float("inf")] * 3
    maximum = [float("-inf")] * 3
    for q in positions:
        fk = pose_cache.fk(q)
        link_from_world = fk[link_id].inverse()
        for tool in tool_items:
            link_from_tool = link_from_world @ pose_cache.transform(scene, tool, fk)
            geometry = geometries[tool.instance_id]
            if geometry.kind == "mesh":
                lower, upper = mesh_bounds(geometry, link_from_tool.matrix)
            else:
                lower, upper = (list(v) for v in transformed_geometry_bounds(geometry,
                                                                             link_from_tool))
            pad = geometry.approximation_mm + 1e-6
            for axis in range(3):
                minimum[axis] = min(minimum[axis], lower[axis] - pad)
                maximum[axis] = max(maximum[axis], upper[axis] + pad)
    return minimum, maximum
