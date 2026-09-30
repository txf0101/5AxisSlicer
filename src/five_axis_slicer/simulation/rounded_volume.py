"""Signed volume of matching rounded sections joined by straight rulings."""
from __future__ import annotations

import math

import numpy as np

from .geometry import Point3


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
    direction = np.asarray(vector, dtype=float)
    length = float(np.linalg.norm(direction))
    if length <= 1e-12:
        raise ValueError("nominal rounded volume requires a tangent")
    frames = []
    for normal in normals:
        n = np.asarray(normal, dtype=float)
        normal_length = float(np.linalg.norm(n))
        if normal_length <= 1e-12:
            raise ValueError("nominal rounded normal is zero")
        n /= normal_length
        lateral = np.cross(n, direction / length)
        norm = float(np.linalg.norm(lateral))
        if norm <= 1e-12:
            raise ValueError("nominal rounded normal is parallel to tangent")
        frames.append((lateral / norm, n))
    (l0, n0), (l1, n1) = frames
    a0, a1 = ((w-h)/2 for w, h in zip(widths, heights, strict=True))
    r0, r1 = (h/2 for h in heights)
    area0, area1 = 4*a0*r0+math.pi*r0*r0, 4*a1*r1+math.pi*r1*r1
    mixed = ((4*a0*r1+math.pi*r0*r1)*np.cross(l0, n1)
             + (4*a1*r0+math.pi*r0*r1)*np.cross(l1, n0))
    def primitives(u: float) -> tuple[float, float, float]:
        return u-u*u+u**3/3, u*u/2-u**3/3, u**3/3
    a, b, c = (y-x for x, y in zip(primitives(lo), primitives(hi), strict=True))
    result = float(direction @ (a*area0*np.cross(l0, n0)+b*mixed+c*area1*np.cross(l1, n1)))
    if not math.isfinite(result):
        raise ValueError("nonfinite nominal rounded volume")
    return result


def volume_width_correction(vector: Point3, widths: tuple[float, float],
                            heights: tuple[float, float], normals: tuple[Point3, Point3],
                            target_mm3: float) -> float:
    base = ruled_round_volume(vector, widths, heights, normals)
    slope = ruled_round_volume(vector, (widths[0]+1, widths[1]+1), heights, normals)-base
    if not math.isfinite(target_mm3) or target_mm3 <= 0 or slope <= 1e-12:
        raise ValueError("nominal round section has no positive volume fit")
    correction = (target_mm3-base)/slope
    minimum = max(heights[i]-widths[i] for i in range(2))
    if correction < minimum-1e-10:
        raise ValueError("nominal round section cannot preserve material volume")
    return max(correction, minimum)
