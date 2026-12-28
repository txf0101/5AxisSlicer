"""Single source of truth for active workbench session state (hardware, firmware, craft, infill)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..manufacturing.machine_catalog import (
    HardwareOutputConfig,
    load_hardware_output_config,
    save_hardware_output_config,
)
from ..postprocessing.infill_bridge import set_active_infill_settings
from ..postprocessing.process_gcode import ProcessGCodeSettings
from .craft_presets import (
    DEFAULT_CRAFT_PARAMS,
    craft_params_to_process_settings,
    load_craft_state,
    normalize_craft_params,
    save_last_craft_state,
)
from .craft_strength_tab import sync_craft_to_all_workbenches

_INFILL_KEYS: tuple[str, ...] = (
    "wall_loops",
    "top_shell_layers",
    "bottom_shell_layers",
    "infill_density_percent",
    "infill_pattern",
    "infill_angle_deg",
    "infill_wall_overlap_percent",
    "link_zigzag",
)


def _extract_infill_dict(norm: Mapping[str, Any]) -> dict[str, Any]:
    return {k: norm[k] for k in _INFILL_KEYS if k in norm}


@dataclass
class WorkbenchSessionState:
    """Explicit shared session state synchronized across all 5 workbenches and Step 2/4/5."""

    hardware_output_config: HardwareOutputConfig = field(default_factory=HardwareOutputConfig)
    process_gcode_settings: ProcessGCodeSettings = field(default_factory=ProcessGCodeSettings)
    active_craft_preset: str = "standard"
    last_craft_params: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_CRAFT_PARAMS))
    infill_params: dict[str, Any] = field(
        default_factory=lambda: _extract_infill_dict(DEFAULT_CRAFT_PARAMS)
    )

    def update_hardware_output_config(
        self,
        cfg: HardwareOutputConfig,
        *,
        window: Any | None = None,
        persist: bool = True,
    ) -> None:
        self.hardware_output_config = cfg
        if window is not None:
            window.hardware_output_config = cfg
        if persist:
            save_hardware_output_config(cfg)

    def apply_craft_params(
        self,
        params: Mapping[str, Any],
        *,
        active_preset: str | None = None,
        window: Any | None = None,
        persist: bool = False,
    ) -> None:
        norm = normalize_craft_params(params)
        if active_preset is not None:
            self.active_craft_preset = str(active_preset or "standard")
        self.last_craft_params = norm
        self.process_gcode_settings = craft_params_to_process_settings(norm)
        self.infill_params = _extract_infill_dict(norm)
        set_active_infill_settings(self.infill_params)
        if persist:
            save_last_craft_state(self.active_craft_preset, norm)
        if window is not None:
            window.process_gcode_settings = self.process_gcode_settings
            window.active_infill_params = dict(self.infill_params)
            sync_craft_to_all_workbenches(window, norm)


def get_session_state(window: Any) -> WorkbenchSessionState:
    """Return the window's singleton :class:`WorkbenchSessionState`, initializing if absent."""
    existing = getattr(window, "session_state", None)
    if isinstance(existing, WorkbenchSessionState):
        return existing
    raw_cfg = getattr(window, "hardware_output_config", None)
    cfg = raw_cfg if isinstance(raw_cfg, HardwareOutputConfig) else load_hardware_output_config()
    active_key, last_used, _ = load_craft_state()
    state = WorkbenchSessionState(
        hardware_output_config=cfg,
        process_gcode_settings=craft_params_to_process_settings(last_used),
        active_craft_preset=active_key,
        last_craft_params=last_used,
        infill_params=_extract_infill_dict(last_used),
    )
    window.session_state = state
    window.hardware_output_config = state.hardware_output_config
    window.process_gcode_settings = state.process_gcode_settings
    window.active_infill_params = dict(state.infill_params)
    return state


__all__ = [
    "WorkbenchSessionState",
    "get_session_state",
]
