"""Conservative spatial candidate index for previously deposited segments."""

from bisect import bisect_left
from itertools import product
import math

import numpy as np


class _PrintedSegmentIndex:
    """Conservative spatial cache for deposited segments before a service move.

    Each segment occupies every grid cell intersecting its bead/nozzle-padded
    bounding box. Querying sample-centre cells can only add candidates; the
    existing exact section-to-segment check remains the collision criterion.
    """

    def __init__(self, toolpath, maximum_radius, *, checkpoint=None):
        self.cell_size = max(1.0, 4.0 * maximum_radius)
        self.planar_xy_size = max(1.0, 2.0 * maximum_radius)
        self.planar_z_size = 1.0
        self.nonplanar_cells: dict[tuple[int, ...], list[int]] = {}
        self.planar_cells: dict[tuple[int, ...], list[int]] = {}
        self.planar_broad_cells = None
        self._broad_built_internally = False
        self._planar_bounds = []
        self._planar_aabb: tuple[float, float, float, float, float, float] | None = None
        self.maximum_radius = maximum_radius
        points = toolpath.points
        n_pts = len(points)
        self.is_deposition = np.zeros(n_pts, dtype=bool)
        self.shifted_starts = np.zeros((n_pts, 3), dtype=np.float64)
        self.shifted_ends = np.zeros((n_pts, 3), dtype=np.float64)
        self.bead_radii = np.zeros(n_pts, dtype=np.float64)
        # Prefix conservative bounding envelopes (monotone non-decreasing with point index)
        # for O(1) mathematically exact fast-reject when nozzle is strictly outside printed material.
        self.prefix_max_r_xy = np.zeros(n_pts, dtype=np.float64)
        self.prefix_max_z = np.full(n_pts, -np.inf, dtype=np.float64)
        self.prefix_min_z = np.full(n_pts, np.inf, dtype=np.float64)
        cur_max_r = 0.0
        cur_max_z = -math.inf
        cur_min_z = math.inf
        p_min_x = p_min_y = p_min_z = math.inf
        p_max_x = p_max_y = p_max_z = -math.inf
        inv_cell = 1.0 / self.cell_size
        inv_pxy = 1.0 / self.planar_xy_size
        inv_pz = 1.0 / self.planar_z_size
        floor = math.floor
        for index in range(1, n_pts):
            if checkpoint is not None and (index & 4095) == 0:
                checkpoint()
            right = points[index]
            if right.point_type != "deposition":
                self.prefix_max_r_xy[index] = cur_max_r
                self.prefix_max_z[index] = cur_max_z
                self.prefix_min_z[index] = cur_min_z
                continue
            left = points[index - 1]
            start = left.position
            end = right.position
            bead_radius = max(right.bead_width_mm or 0.0, right.layer_height_mm or 0.0) * 0.5
            self.is_deposition[index] = True
            self.bead_radii[index] = bead_radius
            la = left.nozzle_axis
            ra = right.nozzle_axis
            ss0 = start[0] + la[0] * bead_radius
            ss1 = start[1] + la[1] * bead_radius
            ss2 = start[2] + la[2] * bead_radius
            se0 = end[0] + ra[0] * bead_radius
            se1 = end[1] + ra[1] * bead_radius
            se2 = end[2] + ra[2] * bead_radius
            self.shifted_starts[index, 0] = ss0
            self.shifted_starts[index, 1] = ss1
            self.shifted_starts[index, 2] = ss2
            self.shifted_ends[index, 0] = se0
            self.shifted_ends[index, 1] = se1
            self.shifted_ends[index, 2] = se2
            # True outer radial/Z envelope of the shifted bead (tangent at exposed surface)
            r_seg = max(
                math.hypot(ss0, ss1),
                math.hypot(se0, se1),
            ) + bead_radius
            if r_seg > cur_max_r:
                cur_max_r = r_seg
            z_hi = max(ss2, se2) + bead_radius
            z_lo = min(ss2, se2) - bead_radius
            if z_hi > cur_max_z:
                cur_max_z = z_hi
            if z_lo < cur_min_z:
                cur_min_z = z_lo
            self.prefix_max_r_xy[index] = cur_max_r
            self.prefix_max_z[index] = cur_max_z
            self.prefix_min_z[index] = cur_min_z
            padding = bead_radius + maximum_radius + 0.5
            planar = (
                right.bead_width_mm is not None
                and right.layer_height_mm is not None
                and abs(start[2] - end[2]) <= 1.0e-6
                and abs(ra[0]) <= 1.0e-6
                and abs(ra[1]) <= 1.0e-6
                and abs(ra[2] + 1.0) <= 1.0e-6
            )
            if planar:
                self._planar_bounds.append((index, start, end, padding))
                sx0 = (start[0] if start[0] < end[0] else end[0]) - padding
                sx1 = (end[0] if start[0] < end[0] else start[0]) + padding
                sy0 = (start[1] if start[1] < end[1] else end[1]) - padding
                sy1 = (end[1] if start[1] < end[1] else start[1]) + padding
                sz0 = end[2] - padding
                sz1 = end[2] + padding
                if sx0 < p_min_x:
                    p_min_x = sx0
                if sx1 > p_max_x:
                    p_max_x = sx1
                if sy0 < p_min_y:
                    p_min_y = sy0
                if sy1 > p_max_y:
                    p_max_y = sy1
                if sz0 < p_min_z:
                    p_min_z = sz0
                if sz1 > p_max_z:
                    p_max_z = sz1
                x0 = floor(((start[0] if start[0] < end[0] else end[0]) - padding) * inv_pxy)
                x1 = floor(((end[0] if start[0] < end[0] else start[0]) + padding) * inv_pxy)
                y0 = floor(((start[1] if start[1] < end[1] else end[1]) - padding) * inv_pxy)
                y1 = floor(((end[1] if start[1] < end[1] else start[1]) + padding) * inv_pxy)
                top_bucket = floor(end[2] * inv_pz)
                pcells = self.planar_cells
                for ix in range(x0, x1 + 1):
                    for iy in range(y0, y1 + 1):
                        key = (ix, iy, top_bucket)
                        bucket = pcells.get(key)
                        if bucket is None:
                            pcells[key] = [index]
                        else:
                            bucket.append(index)
                continue
            x0 = floor(((start[0] if start[0] < end[0] else end[0]) - padding) * inv_cell)
            x1 = floor(((end[0] if start[0] < end[0] else start[0]) + padding) * inv_cell)
            y0 = floor(((start[1] if start[1] < end[1] else end[1]) - padding) * inv_cell)
            y1 = floor(((end[1] if start[1] < end[1] else start[1]) + padding) * inv_cell)
            z0 = floor(((start[2] if start[2] < end[2] else end[2]) - padding) * inv_cell)
            z1 = floor(((end[2] if start[2] < end[2] else start[2]) + padding) * inv_cell)
            ncells = self.nonplanar_cells
            for ix in range(x0, x1 + 1):
                for iy in range(y0, y1 + 1):
                    for iz in range(z0, z1 + 1):
                        key = (ix, iy, iz)
                        bucket = ncells.get(key)
                        if bucket is None:
                            ncells[key] = [index]
                        else:
                            bucket.append(index)
        if self._planar_bounds:
            self._planar_aabb = (p_min_x, p_min_y, p_min_z, p_max_x, p_max_y, p_max_z)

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
        candidate_indices: set[int] = set()
        visited_cells = set()

        def collect(cells, key):
            identity = (id(cells), key)
            if identity in visited_cells:
                return
            visited_cells.add(identity)
            bucket = cells.get(key, ())
            # Construction appends increasing point indices. Exclude future
            # material before copying a bucket, not after every sample query.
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
            first_z = floor((tip[2] - 1.0e-9) / self.planar_z_size)
            last_z = floor((tip[2] + maximum_height + 1.0e-9) / self.planar_z_size)
            for z_bucket in range(first_z, last_z + 1):
                collect(self.planar_cells, (x_bucket, y_bucket, z_bucket))
        if need_planar_broad:
            # Skip broad planar lookup completely if every sample lies outside the
            # padded 3D AABB of all planar segments (e.g. blade air moves far from hub),
            # except when a test directly injected custom planar_broad_cells.
            if self._planar_aabb is not None and (
                self.planar_broad_cells is None or self._broad_built_internally
            ):
                px0, py0, pz0, px1, py1, pz1 = self._planar_aabb
                if not any(
                    px0 <= s[0][0] <= px1 and py0 <= s[0][1] <= py1 and pz0 <= s[0][2] <= pz1
                    for s in service_samples
                ):
                    need_planar_broad = False
        if need_planar_broad:
            self._collect_broad(service_samples, planar_exact, collect, checkpoint)
        return sorted(candidate_indices)

    def _collect_broad(self, service_samples, planar_exact, collect, checkpoint):
        self._build_planar_broad_cells(checkpoint)
        assert self.planar_broad_cells is not None
        for ordinal, sample in enumerate(service_samples):
            if checkpoint is not None and ordinal % 1024 == 0:
                checkpoint()
            center, _radius, axis, *_ = sample
            if planar_exact and math.dist(axis, (0.0, 0.0, 1.0)) <= 1.0e-6:
                continue
            key = tuple(math.floor(value / self.cell_size) for value in center)
            collect(self.planar_broad_cells, key)

