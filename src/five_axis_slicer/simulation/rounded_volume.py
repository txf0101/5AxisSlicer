"""Signed volume of matching rounded sections joined by straight rulings."""
from __future__ import annotations

import math

from .geometry import Point3


def _cross3(a: Point3, b: Point3) -> Point3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _section_frames(vector: Point3, normals: tuple[Point3, Point3]
                    ) -> tuple[tuple[Point3, Point3], tuple[Point3, Point3]]:
    vx, vy, vz = float(vector[0]), float(vector[1]), float(vector[2])
    length = math.sqrt(vx * vx + vy * vy + vz * vz)
    if length <= 1e-12:
        raise ValueError("nominal rounded volume requires a tangent")
    direction: Point3 = (vx / length, vy / length, vz / length)
    frames: list[tuple[Point3, Point3]] = []
    for normal in normals:
        nx, ny, nz = float(normal[0]), float(normal[1]), float(normal[2])
        normal_length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if normal_length <= 1e-12:
            raise ValueError("nominal rounded normal is zero")
        unit_n: Point3 = (nx / normal_length, ny / normal_length, nz / normal_length)
        lat = _cross3(unit_n, direction)
        norm = math.sqrt(lat[0] * lat[0] + lat[1] * lat[1] + lat[2] * lat[2])
        if norm <= 1e-12:
            raise ValueError("nominal rounded normal is parallel to tangent")
        frames.append(((lat[0] / norm, lat[1] / norm, lat[2] / norm), unit_n))
    return frames[0], frames[1]


def ruled_round_volume(vector: Point3, widths: tuple[float, float],
                       heights: tuple[float, float], normals: tuple[Point3, Point3],
                       lo: float = 0, hi: float = 1) -> float:
    """Boundary-integral formula; it does not certify absence of self-intersection."""
    if not 0 <= lo < hi <= 1:
        raise ValueError("invalid nominal rounded volume interval")
    if any(not math.isfinite(x) for x in (*vector, *widths, *heights, *normals[0], *normals[1])):
        raise ValueError("nonfinite nominal rounded section")
    if min(*widths, *heights) <= 0:
        raise ValueError("invalid nominal rounded section dimensions")
    (l0, n0), (l1, n1) = _section_frames(vector, normals)
    a0, a1 = (widths[0] - heights[0]) / 2, (widths[1] - heights[1]) / 2
    r0, r1 = heights[0] / 2, heights[1] / 2
    area0 = 4 * a0 * r0 + math.pi * r0 * r0
    area1 = 4 * a1 * r1 + math.pi * r1 * r1
    k01 = 4 * a0 * r1 + math.pi * r0 * r1
    k10 = 4 * a1 * r0 + math.pi * r0 * r1
    c00, c11 = _cross3(l0, n0), _cross3(l1, n1)
    c01, c10 = _cross3(l0, n1), _cross3(l1, n0)
    ca = (hi - hi * hi + hi**3 / 3) - (lo - lo * lo + lo**3 / 3)
    cb = (hi * hi / 2 - hi**3 / 3) - (lo * lo / 2 - lo**3 / 3)
    cc = (hi**3 - lo**3) / 3
    result = (
        vector[0] * (ca * area0 * c00[0] + cb * (k01 * c01[0] + k10 * c10[0]) + cc * area1 * c11[0])
        + vector[1] * (ca * area0 * c00[1] + cb * (k01 * c01[1] + k10 * c10[1]) + cc * area1 * c11[1])
        + vector[2] * (ca * area0 * c00[2] + cb * (k01 * c01[2] + k10 * c10[2]) + cc * area1 * c11[2])
    )
    if not math.isfinite(result):
        raise ValueError("nonfinite nominal rounded volume")
    return result


def volume_width_correction(vector: Point3, widths: tuple[float, float],
                            heights: tuple[float, float], normals: tuple[Point3, Point3],
                            target_mm3: float) -> float:
    base = ruled_round_volume(vector, widths, heights, normals)
    slope = ruled_round_volume(vector, (widths[0] + 1, widths[1] + 1), heights, normals) - base
    if not math.isfinite(target_mm3) or target_mm3 <= 0 or slope <= 1e-12:
        raise ValueError("nominal round section has no positive volume fit")
    correction = (target_mm3 - base) / slope
    minimum = max(heights[i] - widths[i] for i in range(2))
    if correction < minimum - 1e-10:
        raise ValueError("nominal round section cannot preserve material volume")
    return max(correction, minimum)
