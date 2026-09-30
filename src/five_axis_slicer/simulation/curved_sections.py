"""Finite-width envelope for a nominal swept section with uniform command flow."""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from .bead_geometry import BeadSweep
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
    d = cell.hi-cell.lo
    n0, n1 = (np.asarray(k.normal) for k in curve.knots)
    slope = (np.asarray(curve.knots[1].center_mm)-np.asarray(curve.knots[0].center_mm))/d
    z0, z1 = np.cross(n0, slope), np.cross(n1, slope)
    zmin = _minimum_norm(z0, z1)
    zerror = cell.normal_error*float(np.linalg.norm(slope))+4*cell.center_error_mm/d
    low, high = zmin-zerror, max(float(np.linalg.norm(z0)), float(np.linalg.norm(z1)))+zerror
    if cell.projection_speed_bounds_mm is not None:
        low = max(low, cell.projection_speed_bounds_mm[0])
        high = min(high, cell.projection_speed_bounds_mm[1])
    if low <= 0 or not math.isfinite(material_rate_mm3) or material_rate_mm3 <= 0:
        raise ValueError("nominal curved section has no positive projection-speed bound")
    h0, h1 = sweep.start_height_mm, sweep.end_height_mm
    hmin, hmax = min(h0, h1), max(h0, h1)
    amin = material_rate_mm3/(2*hmax*high)-math.pi*hmax/8
    amax = material_rate_mm3/(2*hmin*low)-math.pi*hmin/8
    if amin < 0:
        raise ValueError("nominal curved flow cannot certify the declared layer thickness")
    correction = sweep.nominal_width_adjustment()
    a0, a1 = (sweep.start_width_mm+correction-h0)/2, (sweep.end_width_mm+correction-h1)/2
    l0, l1 = z0/np.linalg.norm(z0), z1/np.linalg.norm(z1)
    lateral_error = min(2.0, 2*zerror/zmin+3*float((z1-z0)@(z1-z0))/(8*zmin*zmin))
    if cell.lateral_error_bound is not None:
        lateral_error = min(lateral_error, cell.lateral_error_bound)
    width_error = max(abs(amin-max(a0, a1)), abs(amax-min(a0, a1)))
    error = (cell.center_error_mm + amax*lateral_error + width_error
             + abs(a1-a0)*float(np.linalg.norm(l1-l0))/4
             + hmax/2*(lateral_error+cell.normal_error)
             + abs(h1-h0)/8*(float(np.linalg.norm(l1-l0))+float(np.linalg.norm(n1-n0))))
    # Numeric padding also covers normalization of endpoint FK roundoff.
    error = error*(1+1e-12)+1e-10
    if not math.isfinite(error):
        raise ValueError("nominal curved section envelope overflow")
    return SectionEnvelope(error, (low, high), (amin, amax), lateral_error)


def _minimum_norm(start: np.ndarray, end: np.ndarray) -> float:
    delta = end-start
    squared = float(delta@delta)
    u = 0.0 if squared == 0 else min(1.0, max(0.0, -float(start@delta)/squared))
    return float(np.linalg.norm(start+u*delta))
