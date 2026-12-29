"""Single source of truth for FFF/FDM extrusion physics and interface specs.

All helpers in this module are pure, deterministic, and dependency-free
(no Qt, no CAD, no numpy) so slicers, post-processors, viewers, and
validation checks share identical geometric formulas.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

DEFAULT_FILAMENT_DIAMETER_MM = 1.75
_MAX_NONGOUGING_TILT_RAD = math.radians(45.0)
_CAP_FACTOR = 1.0 - math.pi / 4.0


def stadium_area_mm2(width_mm: float, height_mm: float) -> float:
    """Return the cross-sectional area of a rounded-side stadium road (mm^2).

    For ``width_mm >= height_mm`` the road consists of a rectangular core plus
    two semicircular caps: ``w*h - (1 - pi/4)*h^2``.  For narrower tall roads
    (``width_mm < height_mm``) it smoothly degenerates to the inscribed ellipse
    ``(pi/4)*w*h``.  Non-positive or non-finite inputs safely yield ``0.0``.
    """
    if not (math.isfinite(width_mm) and math.isfinite(height_mm)):
        return 0.0
    if width_mm <= 0.0 or height_mm <= 0.0:
        return 0.0
    if width_mm >= height_mm:
        return width_mm * height_mm - _CAP_FACTOR * height_mm * height_mm
    return (math.pi / 4.0) * width_mm * height_mm


def solid_line_spacing_mm(width_mm: float, height_mm: float) -> float:
    """Return the zero-void center-to-center spacing for adjacent solid roads (mm).

    Uses Slic3r/PrusaSlicer's stadium overlap formula:
    ``max(0.2 * w, w - (1 - pi/4) * h)``.
    """
    if not math.isfinite(width_mm) or width_mm <= 0.0:
        return 0.0
    if not math.isfinite(height_mm) or height_mm <= 0.0:
        return float(width_mm)
    return max(0.2 * width_mm, width_mm - _CAP_FACTOR * height_mm)


def filament_area_mm2(filament_diameter_mm: float) -> float:
    """Return the circular cross-sectional area of raw filament (mm^2)."""
    diameter = float(filament_diameter_mm)
    area = (math.pi / 4.0) * diameter * diameter
    if not math.isfinite(diameter) or diameter <= 0.0 or not math.isfinite(area) or area <= 0.0:
        raise ValueError("filament diameter must define a finite positive cross section")
    return area


def extrusion_e_mm(
    arc_len_mm: float,
    width_mm: float,
    height_mm: float,
    filament_diameter_mm: float,
    flow_ratio: float = 1.0,
    jacobian_scale: float = 1.0,
) -> float:
    """Return required E-axis feed length (mm) for a deposited stadium bead segment."""
    if not (
        math.isfinite(arc_len_mm)
        and math.isfinite(flow_ratio)
        and math.isfinite(jacobian_scale)
    ):
        return 0.0
    if arc_len_mm <= 0.0 or flow_ratio <= 0.0 or jacobian_scale <= 0.0:
        return 0.0
    road_area = stadium_area_mm2(width_mm, height_mm)
    if road_area <= 0.0:
        return 0.0
    fil_area = filament_area_mm2(filament_diameter_mm)
    return (arc_len_mm * road_area * flow_ratio * jacobian_scale) / fil_area


def cap_feedrate_by_volumetric_flow(
    feed_mm_min: float,
    width_mm: float,
    height_mm: float,
    max_volumetric_speed_mm3_s: float | None,
    flow_ratio: float = 1.0,
) -> float:
    """Clamp feedrate (mm/min) so volumetric flow ``v * A * flow <= Q_max`` (mm^3/s)."""
    if not math.isfinite(feed_mm_min) or feed_mm_min <= 0.0:
        return 0.0
    if (
        max_volumetric_speed_mm3_s is None
        or not math.isfinite(max_volumetric_speed_mm3_s)
        or max_volumetric_speed_mm3_s <= 0.0
    ):
        return float(feed_mm_min)
    if not math.isfinite(flow_ratio) or flow_ratio <= 0.0:
        return float(feed_mm_min)
    effective_area = stadium_area_mm2(width_mm, height_mm) * flow_ratio
    if effective_area <= 0.0:
        return float(feed_mm_min)
    max_feed_mm_min = (max_volumetric_speed_mm3_s / effective_area) * 60.0
    return min(float(feed_mm_min), max_feed_mm_min)


def max_nongouging_tilt_rad(
    nozzle_tip_outer_radius_mm: float,
    orifice_radius_mm: float,
    layer_height_mm: float,
    local_curvature_inv_mm: float = 0.0,
) -> float:
    """Return the maximum non-gouging nozzle tilt angle (radians) from surface normal.

    Limits tilt ``gamma`` so the trailing edge of the flat annular nozzle land
    (width ``max(0, r_flat - r_orifice)``) does not penetrate deeper than
    ``0.25 * layer_height_mm`` below the local tangent surface, accounting for
    signed surface curvature ``kappa = 1/R`` (positive convex, negative concave).
    Clamped to ``[0, 45 deg]``.
    """
    if not (
        math.isfinite(nozzle_tip_outer_radius_mm)
        and math.isfinite(orifice_radius_mm)
        and math.isfinite(layer_height_mm)
        and math.isfinite(local_curvature_inv_mm)
    ):
        return 0.0
    allowable_dip = 0.25 * layer_height_mm
    if allowable_dip <= 0.0:
        return 0.0
    annular_land = max(0.0, nozzle_tip_outer_radius_mm - max(0.0, orifice_radius_mm))
    if annular_land <= 1.0e-9:
        return _MAX_NONGOUGING_TILT_RAD
    # Convex surface (kappa > 0) drops away beneath the trailing corner; concave rises into it.
    curvature_clearance = 0.5 * local_curvature_inv_mm * annular_land * annular_land
    effective_dip = max(0.0, allowable_dip + curvature_clearance)
    sin_gamma = min(1.0, effective_dip / annular_land)
    return max(0.0, min(_MAX_NONGOUGING_TILT_RAD, math.asin(sin_gamma)))


def scale_nozzle_outer_profile(
    outer_profile_rz_mm: Sequence[tuple[float, float]] | Sequence[Sequence[float]],
    orifice_mm: float,
    length_mm: float,
) -> tuple[tuple[float, float], ...]:
    """Preserve a custom nozzle R-Z profile while scaling length/tip if changed.

    Returns an unchanged tuple when *orifice_mm* and *length_mm* already match
    the existing profile.  When *length_mm* changes, Z coordinates are scaled
    proportionally so intermediate heater-block steps are preserved instead of
    being replaced with a synthetic cone.
    """
    if len(outer_profile_rz_mm) < 2:
        return ()
    points = tuple((float(pt[0]), float(pt[1])) for pt in outer_profile_rz_mm)
    orig_len = max(z for _r, z in points)
    if orig_len <= 1.0e-6:
        return ()
    target_len = max(1.0e-3, float(length_mm))
    min_tip_r = max(0.0, float(orifice_mm) * 0.5)
    orig_tip_r = points[0][0]
    len_unchanged = math.isclose(orig_len, target_len, rel_tol=0.0, abs_tol=0.05)
    tip_ok = orig_tip_r >= min_tip_r - 1.0e-6
    if len_unchanged and tip_ok:
        return points
    z_scale = target_len / orig_len
    scaled: list[tuple[float, float]] = []
    for idx, (radius, z_val) in enumerate(points):
        new_z = 0.0 if idx == 0 else z_val * z_scale
        new_r = max(radius, min_tip_r) if idx == 0 else radius
        scaled.append((new_r, new_z))
    if not math.isclose(scaled[-1][1], target_len, rel_tol=1.0e-9, abs_tol=1.0e-6):
        scaled[-1] = (scaled[-1][0], target_len)
    return tuple(scaled)


@dataclass(frozen=True, slots=True)
class ColdGraftingInterfaceSpec:
    """Thermal/process overrides for grafting newly printed layers onto cold substrates."""

    enabled: bool = True
    anchor_overlap_mm: float = 0.06
    interface_layers: int = 1
    speed_factor: float = 0.45
    flow_ratio: float = 1.08
    fan_pwm: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a boolean")
        if not math.isfinite(self.anchor_overlap_mm) or self.anchor_overlap_mm < 0.0:
            raise ValueError("anchor_overlap_mm must be finite and non-negative")
        if isinstance(self.interface_layers, bool) or self.interface_layers < 1:
            raise ValueError("interface_layers must be a positive integer")
        if not math.isfinite(self.speed_factor) or self.speed_factor <= 0.0:
            raise ValueError("speed_factor must be finite and positive")
        if not math.isfinite(self.flow_ratio) or self.flow_ratio <= 0.0:
            raise ValueError("flow_ratio must be finite and positive")
        if isinstance(self.fan_pwm, bool) or not (0 <= self.fan_pwm <= 255):
            raise ValueError("fan_pwm must be an integer within [0, 255]")

    def to_json(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "anchor_overlap_mm": float(self.anchor_overlap_mm),
            "interface_layers": int(self.interface_layers),
            "speed_factor": float(self.speed_factor),
            "flow_ratio": float(self.flow_ratio),
            "fan_pwm": int(self.fan_pwm),
        }

    @classmethod
    def from_json(cls, payload: Mapping[str, Any] | None) -> ColdGraftingInterfaceSpec:
        if not isinstance(payload, Mapping):
            return cls()
        raw_enabled = payload.get("enabled", True)
        if not isinstance(raw_enabled, bool):
            raise TypeError("cold grafting enabled must be a boolean")
        return cls(
            enabled=raw_enabled,
            anchor_overlap_mm=float(payload.get("anchor_overlap_mm", 0.06)),
            interface_layers=int(payload.get("interface_layers", 1)),
            speed_factor=float(payload.get("speed_factor", 0.45)),
            flow_ratio=float(payload.get("flow_ratio", 1.08)),
            fan_pwm=int(payload.get("fan_pwm", 0)),
        )


__all__ = [
    "ColdGraftingInterfaceSpec",
    "DEFAULT_FILAMENT_DIAMETER_MM",
    "cap_feedrate_by_volumetric_flow",
    "extrusion_e_mm",
    "filament_area_mm2",
    "max_nongouging_tilt_rad",
    "scale_nozzle_outer_profile",
    "solid_line_spacing_mm",
    "stadium_area_mm2",
]
