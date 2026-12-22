"""Adaptive nominal material cells retaining the original NC parameter and flow."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Mapping

from .bead_geometry import BeadSweep
from .curve_jet import FullJet
from .curved_sections import section_envelope
from .deposition_curve import CurveResolutionError, DepositionCurveSampler


@dataclass(frozen=True, slots=True)
class CurvedDepositCell:
    lo: float
    hi: float
    sweep: BeadSweep
    geometry_error_mm: float

    def __post_init__(self) -> None:
        if not 0 <= self.lo < self.hi <= 1:
            raise ValueError("invalid curved material parameter cell")
        if not math.isfinite(self.geometry_error_mm) or self.geometry_error_mm < 0:
            raise ValueError("invalid curved material geometry bound")
        if self.sweep.nominal_material_mm3 is None or self.sweep.nominal_material_mm3 <= 0:
            raise ValueError("curved material requires nominal flow volume")


def curved_deposit_cells(sampler: DepositionCurveSampler, start: Mapping[str, float],
                         end: Mapping[str, float], widths_mm: tuple[float, float],
                         heights_mm: tuple[float, float], material_mm3: float, *,
                         geometry_tolerance_mm: float = 0.001,
                         max_cells: int = 4096) -> tuple[CurvedDepositCell, ...]:
    """The sweep is an approximant; geometry_error bounds the true flow boundary."""
    _validate(widths_mm, heights_mm, material_mm3, geometry_tolerance_mm, max_cells)
    a, delta = sampler._inputs(start, end, heights_mm, 1, 1, 1)
    jets: dict[float, FullJet] = {}
    pending = [(0.0, 1.0)]
    accepted = []
    reason = "finite-width error exceeds budget"
    while pending:
        lo, hi = pending.pop()
        curve = sampler.certify_interval_cached(a, delta, heights_mm, lo, hi, jets)
        widths = _values(widths_mm, lo, hi)
        heights = _values(heights_mm, lo, hi)
        try:
            sweep = BeadSweep.fitted_nominal(curve.knots[0].center_mm, curve.knots[1].center_mm,
                widths, heights, (curve.knots[0].normal, curve.knots[1].normal), material_mm3*(hi-lo))
            bound = section_envelope(curve, sweep, material_mm3)
            if bound.geometry_error_mm <= geometry_tolerance_mm:
                accepted.append(CurvedDepositCell(lo, hi, sweep, bound.geometry_error_mm))
                continue
            reason = "finite-width error exceeds budget"
        except ValueError as exc:
            reason = str(exc)
        if len(accepted)+len(pending)+2 > max_cells:
            raise CurveResolutionError("curved material cell budget exhausted: "+reason)
        mid = (lo+hi)/2
        if mid in (lo, hi):
            raise CurveResolutionError("curved material parameter resolution exhausted: "+reason)
        pending.extend(((mid, hi), (lo, mid)))
    return tuple(sorted(accepted, key=lambda item: item.lo))


def _values(values: tuple[float, float], lo: float, hi: float) -> tuple[float, float]:
    return (1-lo)*values[0]+lo*values[1], (1-hi)*values[0]+hi*values[1]


def _validate(widths: tuple[float, float], heights: tuple[float, float], material: float,
              tolerance: float, budget: int) -> None:
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("invalid curved material geometry tolerance")
    if isinstance(budget, bool) or not isinstance(budget, int) or budget < 1:
        raise ValueError("invalid curved material cell budget")
    if any(not math.isfinite(v) or v <= 0 for v in (*widths, *heights, material)):
        raise ValueError("invalid curved material dimensions or flow")
