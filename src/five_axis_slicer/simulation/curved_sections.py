"""Finite-width envelope for a nominal swept section with uniform command flow."""
from __future__ import annotations

from dataclasses import dataclass
import math

from .bead_geometry import BeadSweep
from .curve_jet import Point3, _cross, _norm
from .deposition_curve import DepositionCurve


@dataclass(frozen=True, slots=True)
class SectionEnvelope:
    geometry_error_mm: float
    projection_speed_bounds_mm: tuple[float, float]
    half_width_bounds_mm: tuple[float, float]
    lateral_error: float


def section_envelope(curve: DepositionCurve, sweep: BeadSweep,
                     material_rate_mm3: float) -> SectionEnvelope:
    """Bound every matching boundary point, including caps, over this interval."""
    if len(curve.intervals) != 1 or len(curve.knots) != 2:
        raise ValueError("section envelope requires one certified interval")
    cell = curve.intervals[0]
    d = cell.hi - cell.lo
    n0, n1 = curve.knots[0].normal, curve.knots[1].normal
    c0, c1 = curve.knots[0].center_mm, curve.knots[1].center_mm
    slope: Point3 = ((c1[0] - c0[0]) / d, (c1[1] - c0[1]) / d, (c1[2] - c0[2]) / d)
    z0, z1 = _cross(n0, slope), _cross(n1, slope)
    zmin = _minimum_norm3(z0, z1)
    zerror = cell.normal_error * _norm(slope) + 4.0 * cell.center_error_mm / d
    low = zmin - zerror
    high = max(_norm(z0), _norm(z1)) + zerror
    if cell.projection_speed_bounds_mm is not None:
        low = max(low, cell.projection_speed_bounds_mm[0])
        high = min(high, cell.projection_speed_bounds_mm[1])
    if low <= 0 or not math.isfinite(material_rate_mm3) or material_rate_mm3 <= 0:
        raise ValueError("nominal curved section has no positive projection-speed bound")
    h0, h1 = sweep.start_height_mm, sweep.end_height_mm
    hmin, hmax = min(h0, h1), max(h0, h1)
    amin = material_rate_mm3 / (2 * hmax * high) - math.pi * hmax / 8
    amax = material_rate_mm3 / (2 * hmin * low) - math.pi * hmin / 8
    if amin < 0:
        raise ValueError("nominal curved flow cannot certify the declared layer thickness")
    correction = sweep.nominal_width_adjustment()
    a0 = (sweep.start_width_mm + correction - h0) / 2
    a1 = (sweep.end_width_mm + correction - h1) / 2
    nz0, nz1 = _norm(z0), _norm(z1)
    dl: Point3 = (z1[0] / nz1 - z0[0] / nz0, z1[1] / nz1 - z0[1] / nz0, z1[2] / nz1 - z0[2] / nz0)
    dz0, dz1, dz2 = z1[0] - z0[0], z1[1] - z0[1], z1[2] - z0[2]
    lateral_error = min(2.0, 2 * zerror / zmin + 3 * (dz0 * dz0 + dz1 * dz1 + dz2 * dz2) / (8 * zmin * zmin))
    if cell.lateral_error_bound is not None:
        lateral_error = min(lateral_error, cell.lateral_error_bound)
    width_error = max(abs(amin - max(a0, a1)), abs(amax - min(a0, a1)))
    dl_norm = _norm(dl)
    dn_norm = _norm((n1[0] - n0[0], n1[1] - n0[1], n1[2] - n0[2]))
    error = (
        cell.center_error_mm + amax * lateral_error + width_error
        + abs(a1 - a0) * dl_norm / 4
        + hmax / 2 * (lateral_error + cell.normal_error)
        + abs(h1 - h0) / 8 * (dl_norm + dn_norm)
    )
    error = error * (1 + 1e-12) + 1e-10
    if not math.isfinite(error):
        raise ValueError("nominal curved section envelope overflow")
    return SectionEnvelope(error, (low, high), (amin, amax), lateral_error)


def _minimum_norm3(start: Point3, end: Point3) -> float:
    dx, dy, dz = end[0] - start[0], end[1] - start[1], end[2] - start[2]
    squared = dx * dx + dy * dy + dz * dz
    dot = start[0] * dx + start[1] * dy + start[2] * dz
    u = 0.0 if squared == 0.0 else min(1.0, max(0.0, -dot / squared))
    return _norm((start[0] + u * dx, start[1] + u * dy, start[2] + u * dz))
