"""Volume-preserving ruled bead meshes with explicit endpoint sections."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from ..manufacturing.coordinates import RigidTransform
from .geometry import CollisionGeometry, Point3, Triangle
from .rounded_volume import ruled_round_volume, volume_width_correction


@dataclass(frozen=True, slots=True)
class BeadSweep:
    start_mm: Point3
    end_mm: Point3
    start_width_mm: float
    start_height_mm: float
    end_width_mm: float
    end_height_mm: float
    start_normal: Point3
    end_normal: Point3
    width_adjust_mm: float
    arc_segments: int = 16
    nominal_material_mm3: float | None = None

    def __post_init__(self) -> None:
        # JSON endpoints arrive as lists; immutable cache keys retain no aliases.
        for name in ("start_mm", "end_mm", "start_normal", "end_normal"):
            object.__setattr__(self, name, tuple(getattr(self, name)))

    @classmethod
    def fitted(cls, start: Point3, end: Point3, widths: tuple[float, float],
               heights: tuple[float, float], normals: tuple[Point3, Point3],
               material_mm3: float, *, arc_segments: int = 16) -> BeadSweep:
        if arc_segments < 4:
            raise ValueError("rounded bead requires at least four chords per semicircle")
        if math.dist(start, end) < 1e-9:
            raise ValueError("rounded bead requires a nonzero deposition move")
        sweep = cls(start, end, widths[0], heights[0], widths[1], heights[1],
                    *normals, 0.0, arc_segments)
        if min(widths[i] - heights[i] for i in range(2)) < -1e-9:
            raise ValueError("rounded bead width is smaller than layer thickness")
        # Every vertex is affine in the width correction. Its cubic volume
        # coefficient vanishes because all width directions are perpendicular
        # to the common tangent. Three volumes therefore determine the quadratic.
        volumes = [sweep.volume(delta) for delta in (0.0, 1.0, 2.0)]
        quadratic = (volumes[2] - 2 * volumes[1] + volumes[0]) / 2
        linear = volumes[1] - volumes[0] - quadratic
        constant = volumes[0] - material_mm3
        candidates = _volume_roots(quadratic, linear, constant)
        minimum = max(heights[i] - widths[i] for i in range(2))
        candidates = [value for value in candidates if math.isfinite(value)
                      and value >= minimum - 1e-9]
        if not candidates:
            raise ValueError("material volume cannot fit the declared bead thickness")
        delta = min(candidates, key=abs)
        if abs(sweep.volume(delta) - material_mm3) > max(1e-9, material_mm3 * 1e-8):
            raise ValueError("rounded bead volume fit failed")
        return cls(start, end, widths[0], heights[0], widths[1], heights[1],
                   *normals, delta, arc_segments)

    def rings(self, delta: float | None = None) -> tuple[np.ndarray, np.ndarray]:
        correction = self.width_adjust_mm if delta is None else delta
        tangent = _unit(np.asarray(self.end_mm) - np.asarray(self.start_mm))
        rings = []
        for width, height, normal in (
            (self.start_width_mm, self.start_height_mm, self.start_normal),
            (self.end_width_mm, self.end_height_mm, self.end_normal),
        ):
            n = _unit(np.asarray(normal))
            lateral = _unit(np.cross(n, tangent))
            cosine, sine, signs = _arc_parameters(self.arc_segments)
            y = signs * (width + correction - height) / 2 + cosine * height / 2
            z = sine * height / 2
            rings.append(y[:, None] * lateral + z[:, None] * n)
        return rings[0], rings[1]

    @classmethod
    def fitted_nominal(cls, start: Point3, end: Point3, widths: tuple[float, float],
                       heights: tuple[float, float], normals: tuple[Point3, Point3],
                       material_mm3: float, *, arc_segments: int = 16) -> BeadSweep:
        if arc_segments < 4 or min(*heights, *widths) <= 0:
            raise ValueError("invalid nominal rounded section dimensions")
        if min(widths[i]-heights[i] for i in range(2)) < -1e-9:
            raise ValueError("rounded bead width is smaller than layer thickness")
        vector: Point3 = tuple(b-a for a, b in zip(start, end))  # type: ignore[assignment]
        correction = volume_width_correction(vector, widths, heights, normals, material_mm3)
        return cls(start, end, widths[0], heights[0], widths[1], heights[1],
                   *normals, correction, arc_segments, material_mm3)

    def volume(self, delta: float | None = None) -> float:
        return self.slice_volume(0.0, 1.0, delta)

    def slice_volume(self, lo: float = 0.0, hi: float = 1.0,
                     delta: float | None = None) -> float:
        """Exact signed-sum mesh volume of _closed_loft / _slice_loft on [lo, hi]."""
        correction = self.width_adjust_mm if delta is None else delta
        return _polygonal_loft_volume(
            self.start_mm, self.end_mm,
            (self.start_width_mm + correction, self.end_width_mm + correction),
            (self.start_height_mm, self.end_height_mm),
            (self.start_normal, self.end_normal), self.arc_segments, lo, hi,
        )

    # Immutable sweep inputs make this fit independent of pose and time. Bound
    # retained sweeps while reusing the exact fit across nearby collision queries.
    @lru_cache(maxsize=4096)
    def nominal_width_adjustment(self) -> float:
        vector: Point3 = tuple(b-a for a, b in zip(self.start_mm, self.end_mm))  # type: ignore[assignment]
        return volume_width_correction(vector, (self.start_width_mm, self.end_width_mm),
            (self.start_height_mm, self.end_height_mm), (self.start_normal, self.end_normal),
            self.volume() if self.nominal_material_mm3 is None else self.nominal_material_mm3)

    def nominal_volume(self, lo: float = 0, hi: float = 1) -> float:
        correction = self.nominal_width_adjustment()
        vector: Point3 = tuple(b-a for a, b in zip(self.start_mm, self.end_mm))  # type: ignore[assignment]
        return ruled_round_volume(vector,
            (self.start_width_mm+correction, self.end_width_mm+correction),
            (self.start_height_mm, self.end_height_mm), (self.start_normal, self.end_normal), lo, hi)

    def support_bound(self, direction: Point3, lo: float, hi: float) -> float:
        """Upper support of the continuous rounded loft in link coordinates."""
        dx, dy, dz = float(direction[0]), float(direction[1]), float(direction[2])
        tangent = _unit3((self.end_mm[0] - self.start_mm[0],
                          self.end_mm[1] - self.start_mm[1],
                          self.end_mm[2] - self.start_mm[2]))
        correction = max(self.width_adjust_mm, self.nominal_width_adjustment())
        supports = []
        for center, width, height, normal in (
            (self.start_mm, self.start_width_mm, self.start_height_mm, self.start_normal),
            (self.end_mm, self.end_width_mm, self.end_height_mm, self.end_normal),
        ):
            n = _unit3(normal)
            lateral = _unit3(_cross3(n, tangent))
            side = dx * lateral[0] + dy * lateral[1] + dz * lateral[2]
            thickness = dx * n[0] + dy * n[1] + dz * n[2]
            base = dx * center[0] + dy * center[1] + dz * center[2]
            supports.append(base + abs(side) * (width + correction - height) / 2
                            + height / 2 * math.hypot(side, thickness))
        return max((1 - u) * supports[0] + u * supports[1] for u in (lo, hi))

    def geometry(self, lo: float, hi: float,
                 link_from_bead: RigidTransform) -> CollisionGeometry:
        a, b = self.rings()
        vector = np.asarray(self.end_mm) - np.asarray(self.start_mm)
        vertices, faces = (_closed_loft(a - vector / 2, b + vector / 2)
                           if lo == 0 and hi == 1 else
                           _slice_loft(a - vector / 2, b + vector / 2, lo, hi))
        rotation = np.asarray(link_from_bead.rotation)
        center = vector * ((lo + hi) / 2 - 0.5)
        local = (np.asarray(vertices) - center) @ rotation
        vertices = tuple((float(p[0]), float(p[1]), float(p[2])) for p in local)
        error = max(self.start_height_mm, self.end_height_mm) / 2 * (
            1 - math.cos(math.pi / (2 * self.arc_segments)))
        # The two triangles of a nonplanar side approximate its bilinear ruled
        # surface. Keep that geometric error independently of time subdivision.
        edge_change = (b - np.roll(b, -1, axis=0)) - (a - np.roll(a, -1, axis=0))
        error += float(np.linalg.norm(edge_change, axis=1).max()) / 4
        # The circular and polygonal volume fits differ even when normals change.
        error += abs(self.width_adjust_mm - self.nominal_width_adjustment()) / 2
        return CollisionGeometry("mesh", vertices_mm=vertices, triangles=faces,
                                 approximation_mm=error)


def _volume_roots(quadratic: float, linear: float, constant: float) -> list[float]:
    if abs(quadratic) < 1e-10 * max(abs(linear), 1e-12):
        return [-constant / linear] if abs(linear) > 1e-12 else []
    discriminant = linear * linear - 4 * quadratic * constant
    return ([] if discriminant < 0 else
            [(-linear + sign * math.sqrt(discriminant)) / (2 * quadratic)
             for sign in (-1, 1)])


def mesh_volume(vertices: tuple[Point3, ...], faces: tuple[Triangle, ...]) -> float:
    points = np.asarray(vertices)
    indices = np.asarray(faces)
    a, b, c = (points[indices[:, i]] for i in range(3))
    return abs(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum())) / 6


def _unit(vector: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector))
    if not math.isfinite(norm) or norm < 1e-10:
        raise ValueError("bead section normal is parallel to the deposition tangent")
    return vector / norm


@lru_cache(maxsize=8)
def _arc_parameters(segments: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    angles = np.concatenate((np.linspace(-math.pi / 2, math.pi / 2, segments + 1),
                             np.linspace(math.pi / 2, 3 * math.pi / 2, segments + 1)))
    signs = np.concatenate((np.ones(segments + 1), -np.ones(segments + 1)))
    return np.cos(angles), np.sin(angles), signs


def _unit3(vector: Point3) -> Point3:
    norm = math.sqrt(vector[0] * vector[0] + vector[1] * vector[1] + vector[2] * vector[2])
    if not math.isfinite(norm) or norm < 1e-10:
        raise ValueError("bead section normal is parallel to the deposition tangent")
    return (vector[0] / norm, vector[1] / norm, vector[2] / norm)


def _cross3(a: Point3, b: Point3) -> Point3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


@lru_cache(maxsize=8)
def _polygon_volume_constants(segments: int) -> tuple[float, ...]:
    c, s, sg = _arc_parameters(segments)
    dc = np.roll(c, -1) - c
    ds = np.roll(s, -1) - s
    dsg = np.roll(sg, -1) - sg
    return (
        float(np.sum(sg * ds - s * dsg)), float(np.sum(c * ds - s * dc)),
        float(np.sum(sg * ds)), float(np.sum(c * ds)),
        float(np.sum(s * dsg)), float(np.sum(s * dc)),
        float(np.sum(sg * dsg)), float(np.sum(sg * dc)),
        float(np.sum(c * dsg)), float(np.sum(c * dc)), float(np.sum(s * ds)),
    )


def _polygonal_loft_volume(start: Point3, end: Point3, widths: tuple[float, float],
                           heights: tuple[float, float], normals: tuple[Point3, Point3],
                           segments: int, lo: float, hi: float) -> float:
    vector: Point3 = (end[0] - start[0], end[1] - start[1], end[2] - start[2])
    tangent = _unit3(vector)
    n0, n1 = _unit3(normals[0]), _unit3(normals[1])
    l0, l1 = _unit3(_cross3(n0, tangent)), _unit3(_cross3(n1, tangent))
    f0, f1 = (widths[0] - heights[0]) / 2, (widths[1] - heights[1]) / 2
    r0, r1 = heights[0] / 2, heights[1] / 2
    k = _polygon_volume_constants(segments)
    a0, a1 = f0 * r0 * k[0] + r0 * r0 * k[1], f1 * r1 * k[0] + r1 * r1 * k[1]
    m_ll = f0 * f1 * k[6] + f0 * r1 * k[7] + r0 * f1 * k[8] + r0 * r1 * k[9]
    m_ln, m_nl, m_nn = (f0 * k[2] + r0 * k[3]) * r1, r0 * (f1 * k[4] + r1 * k[5]), r0 * r1 * k[10]
    w0 = 3 * ((hi - hi * hi + hi**3 / 3) - (lo - lo * lo + lo**3 / 3))
    wm = 6 * ((hi * hi / 2 - hi**3 / 3) - (lo * lo / 2 - lo**3 / 3))
    w1 = hi**3 - lo**3
    c00, c11 = _cross3(l0, n0), _cross3(l1, n1)
    cll, cln, cnl, cnn = _cross3(l0, l1), _cross3(l0, n1), _cross3(n0, l1), _cross3(n0, n1)
    dot = sum(vector[i] * (w0 * a0 * c00[i] + w1 * a1 * c11[i]
                           + wm * (m_ll * cll[i] + m_ln * cln[i] + m_nl * cnl[i] + m_nn * cnn[i]))
              for i in range(3))
    return abs(dot) / 6.0


def _closed_loft(a: np.ndarray, b: np.ndarray
                 ) -> tuple[tuple[Point3, ...], tuple[Triangle, ...]]:
    count = len(a)
    points = np.concatenate((a, b, a.mean(axis=0)[None, :], b.mean(axis=0)[None, :]))
    faces: list[Triangle] = []
    for i in range(count):
        j = (i + 1) % count
        faces.extend(((i, j, j + count), (i, j + count, i + count),
                      (2 * count, j, i), (2 * count + 1, i + count, j + count)))
    return tuple((float(p[0]), float(p[1]), float(p[2])) for p in points), tuple(faces)


def _slice_loft(a: np.ndarray, b: np.ndarray, lo: float, hi: float
                ) -> tuple[tuple[Point3, ...], tuple[Triangle, ...]]:
    """Clip the parent's triangles, keeping identical surfaces at every split."""
    vertices: list[Point3] = []
    indices: dict[Point3, int] = {}
    faces: list[Triangle] = []

    def add_face(points: list[np.ndarray]) -> None:
        ids = []
        for point in points:
            key = (round(float(point[0]), 12), round(float(point[1]), 12),
                   round(float(point[2]), 12))
            if key not in indices:
                indices[key] = len(vertices)
                vertices.append((float(point[0]), float(point[1]), float(point[2])))
            ids.append(indices[key])
        for i in range(1, len(ids) - 1):
            if len({ids[0], ids[i], ids[i + 1]}) == 3:
                faces.append((ids[0], ids[i], ids[i + 1]))

    count = len(a)
    # All side triangles share parameter boundaries; clip their coordinates in
    # batches, then keep the original face order and rounded vertex merging.
    next_a, next_b = np.roll(a, -1, axis=0), np.roll(b, -1, axis=0)
    polygons = []
    for triangle in (((a, 0.0), (next_a, 0.0), (next_b, 1.0)),
                     ((a, 0.0), (next_b, 1.0), (b, 1.0))):
        polygon = _clip_parameter(list(triangle), lo, True)
        polygons.append(_clip_parameter(polygon, hi, False))
    for i in range(count):
        for polygon in polygons:
            add_face([point[i] for point, _ in polygon])
    for u, reverse in ((lo, True), (hi, False)):
        ring = np.stack(((1 - u) * a + u * b,
                         (1 - u) * a + u * next_b), axis=1).reshape(-1, 3)
        # The original list of rows was contiguous, fixing reduction order.
        center = np.mean(np.ascontiguousarray(ring), axis=0)
        for i in range(len(ring)):
            edge = [ring[i], ring[(i + 1) % len(ring)]]
            add_face([center, *(reversed(edge) if reverse else edge)])
    return tuple(vertices), tuple(faces)


def _clip_parameter(polygon: list[tuple[np.ndarray, float]], boundary: float,
                    greater: bool) -> list[tuple[np.ndarray, float]]:
    result = []
    for current, following in zip(polygon, polygon[1:] + polygon[:1]):
        inside = current[1] >= boundary if greater else current[1] <= boundary
        next_inside = following[1] >= boundary if greater else following[1] <= boundary
        if inside:
            result.append(current)
        if inside != next_inside:
            fraction = (boundary - current[1]) / (following[1] - current[1])
            result.append(((1 - fraction) * current[0] + fraction * following[0], boundary))
    return result
