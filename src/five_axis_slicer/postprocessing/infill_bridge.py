"""Shared bridge propagating PrintCraftPanel shell & sparse-infill settings to all workbenches.

Stays ``None`` during legacy headless tests (preserving 100% backward compatibility
with existing test baselines) and activates automatically whenever ``PrintCraftPanel``
is mounted in the desktop UI or when explicitly activated via :func:`use_infill_settings`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from ..algorithms.planar.feature_fill import FeatureFillParameters, plan_feature_fill
from ..algorithms.planar.feature_toolpath import FeatureToolpathParameters, generate_feature_toolpath
from ..algorithms.planar.infill_patterns import normalize_infill_pattern


@dataclass(frozen=True, slots=True)
class ActiveInfillSettings:
    wall_loops: int = 2
    top_shell_layers: int = 4
    bottom_shell_layers: int = 3
    infill_density_percent: int = 20
    infill_pattern: str = "grid"
    infill_angle_deg: float = 45.0
    infill_wall_overlap_percent: int = 15
    link_zigzag: bool = True

    def to_feature_fill_parameters(self, bead_width_mm: float) -> FeatureFillParameters:
        return FeatureFillParameters(
            bead_width_mm=float(bead_width_mm),
            wall_count=max(1, int(self.wall_loops)),
            infill_fraction=max(0.0, min(1.0, float(self.infill_density_percent) / 100.0)),
            top_solid_layers=max(0, int(self.top_shell_layers)),
            bottom_solid_layers=max(0, int(self.bottom_shell_layers)),
            infill_pattern=normalize_infill_pattern(self.infill_pattern),
            infill_angle_deg=float(self.infill_angle_deg),
            infill_overlap_fraction=max(0.0, min(0.5, float(self.infill_wall_overlap_percent) / 100.0)),
        )


_ACTIVE_SETTINGS: ActiveInfillSettings | None = None


def set_active_infill_settings(raw: Mapping[str, Any] | ActiveInfillSettings | None) -> None:
    """Update the process-wide active shell/infill settings from PrintCraftPanel."""
    global _ACTIVE_SETTINGS
    if raw is None:
        _ACTIVE_SETTINGS = None
        return
    if isinstance(raw, ActiveInfillSettings):
        _ACTIVE_SETTINGS = raw
        return
    _ACTIVE_SETTINGS = ActiveInfillSettings(
        wall_loops=max(1, int(raw.get("wall_loops", 2))),
        top_shell_layers=max(0, int(raw.get("top_shell_layers", 4))),
        bottom_shell_layers=max(0, int(raw.get("bottom_shell_layers", 3))),
        infill_density_percent=max(0, min(100, int(raw.get("infill_density_percent", 20)))),
        infill_pattern=normalize_infill_pattern(raw.get("infill_pattern", "grid")),
        infill_angle_deg=float(raw.get("infill_angle_deg", 45.0)),
        infill_wall_overlap_percent=max(0, min(50, int(raw.get("infill_wall_overlap_percent", 15)))),
        link_zigzag=bool(raw.get("link_zigzag", True)),
    )


def get_active_infill_settings() -> ActiveInfillSettings | None:
    """Return active shell/infill settings if configured by PrintCraftPanel or tests."""
    return _ACTIVE_SETTINGS


@contextmanager
def use_infill_settings(raw: Mapping[str, Any] | ActiveInfillSettings | None) -> Iterator[None]:
    """Temporarily override active shell/infill settings within a ``with`` block."""
    prev = _ACTIVE_SETTINGS
    set_active_infill_settings(raw)
    try:
        yield
    finally:
        set_active_infill_settings(prev)


def try_build_planar_feature_toolpath(operation: Any, layers: Any) -> Any | None:
    """Build a wall + top/bottom shell + multi-pattern sparse infill toolpath when active."""
    active = _ACTIVE_SETTINGS
    if active is None:
        return None
    p = operation.parameters
    fill_params = active.to_feature_fill_parameters(p.bead_width_mm)
    filled = plan_feature_fill(layers, fill_params)
    return generate_feature_toolpath(
        operation.operation_id,
        filled,
        FeatureToolpathParameters(
            bead_width_mm=p.bead_width_mm,
            layer_height_mm=p.layer_height_mm,
            deposition_feedrate_mm_min=p.feedrate_mm_min,
            travel_feedrate_mm_min=p.travel_feedrate_mm_min,
            retract_length_mm=p.retract_length_mm,
            z_hop_mm=max(0.4, 2.0 * p.layer_height_mm),
        ),
        stage_prefix="planar",
    )


def radial_infill_kwargs() -> dict[str, Any]:
    """Return optional RadialSolidFillParameters infill overrides when craft settings are active."""
    active = _ACTIVE_SETTINGS
    if active is None:
        return {}
    return {
        "wall_count": active.wall_loops,
        "infill_fraction": active.infill_density_percent / 100.0,
        "top_solid_layers": active.top_shell_layers,
        "bottom_solid_layers": active.bottom_shell_layers,
        "infill_pattern": active.infill_pattern,
        "infill_angle_deg": active.infill_angle_deg,
        "infill_overlap_fraction": active.infill_wall_overlap_percent / 100.0,
    }


def active_substrate_fill_params(bead_width_mm: float) -> FeatureFillParameters | None:
    """Return FeatureFillParameters for hub/substrate cylinders when craft settings are active."""
    return None if _ACTIVE_SETTINGS is None else _ACTIVE_SETTINGS.to_feature_fill_parameters(bead_width_mm)


__all__ = [
    "ActiveInfillSettings",
    "active_substrate_fill_params",
    "get_active_infill_settings",
    "radial_infill_kwargs",
    "set_active_infill_settings",
    "try_build_planar_feature_toolpath",
    "use_infill_settings",
]
