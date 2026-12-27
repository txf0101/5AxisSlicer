"""Conservative spatial candidate index for previously deposited segments."""

from bisect import bisect_left
from itertools import product
import math

import numpy as np


class _PrintedSegmentIndex:
    """Conservative spatial cache for deposited segments before a service move.

    Precomputes vectorized shifted-bead arrays and monotone prefix envelopes in
    NumPy, while deferring spatial cell insertion until ``candidates()`` is
    actually queried (skipped entirely when O(1) separating-plane culling clears
    all travel moves).
    """

    def __init__(self, toolpath, maximum_radius, *, checkpoint=None):
        self.cell_size = max(1.0, 4.0 * maximum_radius)
        self.planar_xy_size = max(1.0, 2.0 * maximum_radius)
        self.planar_z_size = 1.0
        self.nonplanar_cells: dict[tuple[int, ...], list[int]] = {}
        self.planar_cells: dict[tuple[int, ...], list[int]] = {}
        self.planar_broad_cells = None
        self._broad_built_internally = False
        self._planar_bounds: list[tuple[int, tuple[float, float, float], tuple[float, float, float], float]] = []
        self._planar_aabb: tuple[float, float, float, float, float, float] | None = None
        self.maximum_radius = maximum_radius
        self._points = toolpath.points
        self._cells_built = False

        points = toolpath.points
        n_pts = len(points)
        self.is_deposition: np.ndarray = np.zeros(n_pts, dtype=bool)
        self.shifted_starts: np.ndarray = np.zeros((n_pts, 3), dtype=np.float64)
        self.shifted_ends: np.ndarray = np.zeros((n_pts, 3), dtype=np.float64)
        self.bead_radii: np.ndarray = np.zeros(n_pts, dtype=np.float64)
        self.prefix_max_r_xy: np.ndarray = np.zeros(n_pts, dtype=np.float64)
        self.prefix_max_z: np.ndarray = np.full(n_pts, -np.inf, dtype=np.float64)
        self.prefix_min_z: np.ndarray = np.full(n_pts, np.inf, dtype=np.float64)
        if n_pts <= 1:
            self._cells_built = True
            return
        if checkpoint is not None:
            checkpoint()
        pos = np.array([p.position for p in points], dtype=np.float64)
        axes = np.array([p.nozzle_axis for p in points], dtype=np.float64)
        dep = np.fromiter((p.point_type == "deposition" for p in points), dtype=bool, count=n_pts)
        dep[0] = False
        self.is_deposition = dep
        dep_idx = np.flatnonzero(dep)
        if dep_idx.size == 0:
            self._cells_built = True
            return
        br = np.fromiter(
            (max(p.bead_width_mm or 0.0, p.layer_height_mm or 0.0) * 0.5 for p in points),
            dtype=np.float64,
            count=n_pts,
        )
        br[~dep] = 0.0
        self.bead_radii = br
        sh_s = pos[dep_idx - 1] + axes[dep_idx - 1] * br[dep_idx, None]
        sh_e = pos[dep_idx] + axes[dep_idx] * br[dep_idx, None]
        self.shifted_starts[dep_idx] = sh_s
        self.shifted_ends[dep_idx] = sh_e

        r_seg = np.zeros(n_pts, dtype=np.float64)
        r_seg[dep_idx] = (
            np.maximum(np.hypot(sh_s[:, 0], sh_s[:, 1]), np.hypot(sh_e[:, 0], sh_e[:, 1]))
            + br[dep_idx]
        )
        self.prefix_max_r_xy = np.maximum.accumulate(r_seg)
        z_hi = np.full(n_pts, -np.inf, dtype=np.float64)
        z_lo = np.full(n_pts, np.inf, dtype=np.float64)
        z_hi[dep_idx] = np.maximum(sh_s[:, 2], sh_e[:, 2]) + br[dep_idx]
        z_lo[dep_idx] = np.minimum(sh_s[:, 2], sh_e[:, 2]) - br[dep_idx]
        self.prefix_max_z = np.maximum.accumulate(z_hi)
        self.prefix_min_z = np.minimum.accumulate(z_lo)
        self._dep_indices = dep_idx

    def _ensure_cells_built(self, checkpoint=None) -> None:
        if self._cells_built or self.nonplanar_cells or self.planar_cells:
            self._cells_built = True
            return
        self._cells_built = True
        pbox = [math.inf, math.inf, math.inf, -math.inf, -math.inf, -math.inf]
        for ordinal, raw_index in enumerate(self._dep_indices.tolist()):
            if checkpoint is not None and (ordinal & 4095) == 0:
                checkpoint()
            self._index_one_segment(int(raw_index), pbox)
        if self._planar_bounds:
            self._planar_aabb = (pbox[0], pbox[1], pbox[2], pbox[3], pbox[4], pbox[5])

    def _index_one_segment(self, index: int, pbox: list[float]) -> None:
        right = self._points[index]
        start = self._points[index - 1].position
        end = right.position
        ra = right.nozzle_axis
        padding = float(self.bead_radii[index]) + self.maximum_radius + 0.5
        x_lo, x_hi = (start[0], end[0]) if start[0] < end[0] else (end[0], start[0])
        y_lo, y_hi = (start[1], end[1]) if start[1] < end[1] else (end[1], start[1])
        is_planar = (
            right.bead_width_mm is not None
            and right.layer_height_mm is not None
            and abs(start[2] - end[2]) <= 1.0e-6
            and abs(ra[0]) <= 1.0e-6
            and abs(ra[1]) <= 1.0e-6
            and abs(ra[2] + 1.0) <= 1.0e-6
        )
        floor = math.floor
        if is_planar:
            self._planar_bounds.append((index, start, end, padding))
            inv_pxy = 1.0 / self.planar_xy_size
            pbox[0], pbox[3] = min(pbox[0], x_lo - padding), max(pbox[3], x_hi + padding)
            pbox[1], pbox[4] = min(pbox[1], y_lo - padding), max(pbox[4], y_hi + padding)
            pbox[2], pbox[5] = min(pbox[2], end[2] - padding), max(pbox[5], end[2] + padding)
            self._insert_2d(
                self.planar_cells, index,
                floor((x_lo - padding) * inv_pxy), floor((x_hi + padding) * inv_pxy),
                floor((y_lo - padding) * inv_pxy), floor((y_hi + padding) * inv_pxy),
                floor(end[2] / self.planar_z_size),
            )
            return
        z_lo, z_hi = (start[2], end[2]) if start[2] < end[2] else (end[2], start[2])
        inv_cell = 1.0 / self.cell_size
        self._insert_3d(
            self.nonplanar_cells, index,
            floor((x_lo - padding) * inv_cell), floor((x_hi + padding) * inv_cell),
            floor((y_lo - padding) * inv_cell), floor((y_hi + padding) * inv_cell),
            floor((z_lo - padding) * inv_cell), floor((z_hi + padding) * inv_cell),
        )

    @staticmethod
    def _insert_2d(cells, index, x0, x1, y0, y1, z_bucket):
        for ix in range(x0, x1 + 1):
            for iy in range(y0, y1 + 1):
                key = (ix, iy, z_bucket)
                bucket = cells.get(key)
                if bucket is None:
                    cells[key] = [index]
                else:
                    bucket.append(index)

    @staticmethod
    def _insert_3d(cells, index, x0, x1, y0, y1, z0, z1):
        for ix in range(x0, x1 + 1):
            for iy in range(y0, y1 + 1):
                for iz in range(z0, z1 + 1):
                    key = (ix, iy, iz)
                    bucket = cells.get(key)
                    if bucket is None:
                        cells[key] = [index]
                    else:
                        bucket.append(index)

    def _build_planar_broad_cells(self, checkpoint=None):
        if self.planar_broad_cells is not None:
            return
        broad: dict[tuple[int, ...], list[int]] = {}
        for ordinal, (index, start, end, padding) in enumerate(self._planar_bounds):
            if checkpoint is not None and ordinal % 1024 == 0:
                checkpoint()
            ranges = tuple(
                range(
                    math.floor((min(start[axis], end[axis]) - padding) / self.cell_size),
                    math.floor((max(start[axis], end[axis]) + padding) / self.cell_size) + 1,
                )
                for axis in range(3)
            )
            for key in product(*ranges):
                broad.setdefault(key, []).append(index)
        self.planar_broad_cells = broad
        self._broad_built_internally = True

    def candidates(
        self, service_samples, sequence, *, planar_exact=True, maximum_height=None,
        checkpoint=None,
    ):
        self._ensure_cells_built(checkpoint=checkpoint)
        candidate_indices: set[int] = set()
        visited_cells = set()

        def collect(cells, key):
            identity = (id(cells), key)
            if identity in visited_cells:
                return
            visited_cells.add(identity)
            bucket = cells.get(key, ())
            stop = bisect_left(bucket, sequence)
            for start in range(0, stop, 4096):
                if checkpoint is not None:
                    checkpoint()
                candidate_indices.update(bucket[start:min(start + 4096, stop)])

        vertical_tip_positions = set()
        need_planar_broad = False
        has_planar = bool(self._planar_bounds or self.planar_cells or self.planar_broad_cells)
        inv_cell = 1.0 / self.cell_size
        floor = math.floor
        ncells = self.nonplanar_cells
        if maximum_height is None:
            maximum_height = max(sample[7] for sample in service_samples)
        for ordinal, sample in enumerate(service_samples):
            if checkpoint is not None and (ordinal & 1023) == 0:
                checkpoint()
            center, _radius, axis, _lower, _upper, _label, _exempt, height, _remaining = sample
            key = (floor(center[0] * inv_cell), floor(center[1] * inv_cell), floor(center[2] * inv_cell))
            collect(ncells, key)
            if has_planar:
                if planar_exact and abs(axis[0]) <= 1.0e-6 and abs(axis[1]) <= 1.0e-6 and abs(axis[2] - 1.0) <= 1.0e-6:
                    if height <= 1.0e-9:
                        vertical_tip_positions.add(tuple(center))
                else:
                    need_planar_broad = True
        for ordinal, tip in enumerate(vertical_tip_positions):
            if checkpoint is not None and (ordinal & 1023) == 0:
                checkpoint()
            x_bucket = floor(tip[0] / self.planar_xy_size)
            y_bucket = floor(tip[1] / self.planar_xy_size)
            low_z = floor((tip[2] - 1.0e-6) / self.planar_z_size)
            high_z = floor((tip[2] + maximum_height + 1.0) / self.planar_z_size)
            for z_bucket in range(low_z, high_z + 1):
                collect(self.planar_cells, (x_bucket, y_bucket, z_bucket))
        if need_planar_broad:
            self._collect_planar_broad(service_samples, inv_cell, collect, checkpoint)
        return sorted(candidate_indices)

    def _collect_planar_broad(self, service_samples, inv_cell, collect, checkpoint) -> None:
        if self.planar_broad_cells is None and self._planar_aabb is not None:
            ax0, ay0, az0, ax1, ay1, az1 = self._planar_aabb
            if not any(
                ax0 <= s[0][0] <= ax1 and ay0 <= s[0][1] <= ay1 and az0 <= s[0][2] <= az1
                for s in service_samples
            ):
                return
        self._build_planar_broad_cells(checkpoint=checkpoint)
        if not self.planar_broad_cells:
            return
        floor = math.floor
        for ordinal, sample in enumerate(service_samples):
            if checkpoint is not None and (ordinal & 1023) == 0:
                checkpoint()
            center = sample[0]
            collect(
                self.planar_broad_cells,
                (floor(center[0] * inv_cell), floor(center[1] * inv_cell), floor(center[2] * inv_cell)),
            )
