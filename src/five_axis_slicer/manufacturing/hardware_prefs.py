"""Persistent JSON store for last-used hardware selection and firmware output config.

Mirror of ``ux/craft_presets.py`` for hardware choices (machine, nozzle, nozzle length,
filament, nozzle/bed temperatures) and firmware output configuration. Uses atomic JSON
writes under ``~/.five_axis_slicer/hardware_prefs.json`` with ``FIVE_AXIS_HARDWARE_STORE``
override for isolated tests.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


def hardware_prefs_path() -> Path:
    """Return the JSON file path used to persist hardware selections and output config."""
    override = os.environ.get("FIVE_AXIS_HARDWARE_STORE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".five_axis_slicer" / "hardware_prefs.json"


def _clamped_float(raw: Any, lo: float, hi: float) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return max(lo, min(hi, val))


@dataclass(frozen=True, slots=True)
class HardwareSelectionPrefs:
    """User's last-used hardware selections and numeric overrides."""

    machine_profile_id: str = ""
    nozzle_profile_id: str = ""
    nozzle_length_mm: float | None = None
    material_profile_id: str = ""
    nozzle_temp_c: float | None = None
    bed_temp_c: float | None = None
    pressure_advance: float | None = None
    max_volumetric_speed_mm3_s: float | None = None

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "machine_profile_id": str(self.machine_profile_id or "").strip(),
            "nozzle_profile_id": str(self.nozzle_profile_id or "").strip(),
            "nozzle_length_mm": self.nozzle_length_mm,
            "material_profile_id": str(self.material_profile_id or "").strip(),
            "nozzle_temp_c": self.nozzle_temp_c,
            "bed_temp_c": self.bed_temp_c,
        }
        if self.pressure_advance is not None:
            payload["pressure_advance"] = self.pressure_advance
        if self.max_volumetric_speed_mm3_s is not None:
            payload["max_volumetric_speed_mm3_s"] = self.max_volumetric_speed_mm3_s
        return payload

    @classmethod
    def from_json(cls, data: Mapping[str, Any] | None) -> HardwareSelectionPrefs:
        if not isinstance(data, Mapping):
            return cls()
        return cls(
            machine_profile_id=str(data.get("machine_profile_id") or "").strip(),
            nozzle_profile_id=str(data.get("nozzle_profile_id") or "").strip(),
            nozzle_length_mm=_clamped_float(data.get("nozzle_length_mm"), 3.0, 120.0),
            material_profile_id=str(data.get("material_profile_id") or "").strip(),
            nozzle_temp_c=_clamped_float(data.get("nozzle_temp_c"), 150.0, 360.0),
            bed_temp_c=_clamped_float(data.get("bed_temp_c"), 0.0, 140.0),
            pressure_advance=_clamped_float(data.get("pressure_advance"), 0.0, 2.0),
            max_volumetric_speed_mm3_s=_clamped_float(
                data.get("max_volumetric_speed_mm3_s"), 0.1, 200.0
            ),
        )


def _empty_store() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "selection": HardwareSelectionPrefs().to_json(),
        "hardware_output_config": None,
        "filament_extra_spec": None,
        "craft_settings": None,
    }


def _read_store(path: Path | None = None) -> dict[str, Any]:
    target = hardware_prefs_path() if path is None else path
    if not target.is_file():
        return _empty_store()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _empty_store()
    except Exception:
        return _empty_store()
    raw_sel = data.get("selection")
    raw_hw = data.get("hardware_output_config")
    raw_fil = data.get("filament_extra_spec")
    raw_craft = data.get("craft_settings")
    return {
        "schema_version": SCHEMA_VERSION,
        "selection": HardwareSelectionPrefs.from_json(
            raw_sel if isinstance(raw_sel, Mapping) else None
        ).to_json(),
        "hardware_output_config": dict(raw_hw) if isinstance(raw_hw, Mapping) else None,
        "filament_extra_spec": dict(raw_fil) if isinstance(raw_fil, Mapping) else None,
        "craft_settings": dict(raw_craft) if isinstance(raw_craft, Mapping) else None,
    }


def _write_store(payload: Mapping[str, Any], path: Path | None = None) -> None:
    target = hardware_prefs_path() if path is None else path
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(tmp, target)
    except OSError:
        return


def load_hardware_selection(path: Path | None = None) -> HardwareSelectionPrefs:
    """Load persisted hardware selections, falling back to empty defaults."""
    data = _read_store(path)
    return HardwareSelectionPrefs.from_json(data.get("selection"))


def save_hardware_selection(prefs: HardwareSelectionPrefs, *, path: Path | None = None) -> None:
    """Persist *prefs* while preserving any stored ``hardware_output_config``."""
    data = _read_store(path)
    data["selection"] = prefs.to_json()
    _write_store(data, path)


def load_hardware_output_dict(path: Path | None = None) -> dict[str, Any] | None:
    """Load raw persisted ``hardware_output_config`` dict, or ``None`` if absent."""
    data = _read_store(path)
    raw = data.get("hardware_output_config")
    return dict(raw) if isinstance(raw, Mapping) and raw else None


def save_hardware_output_dict(config_data: Mapping[str, Any], *, path: Path | None = None) -> None:
    """Persist raw ``hardware_output_config`` dict while preserving ``selection``."""
    data = _read_store(path)
    data["hardware_output_config"] = dict(config_data)
    _write_store(data, path)


def load_filament_extra_dict(path: Path | None = None) -> dict[str, Any] | None:
    """Load raw persisted ``filament_extra_spec`` dict, or ``None`` if absent."""
    raw = _read_store(path).get("filament_extra_spec")
    return dict(raw) if isinstance(raw, Mapping) and raw else None


def save_filament_extra_dict(extra_data: Mapping[str, Any], *, path: Path | None = None) -> None:
    """Persist raw ``filament_extra_spec`` dict while preserving other store keys."""
    data = _read_store(path)
    data["filament_extra_spec"] = dict(extra_data)
    _write_store(data, path)


def load_craft_settings_dict(path: Path | None = None) -> dict[str, Any] | None:
    """Load raw persisted ``craft_settings`` dict, or ``None`` if absent."""
    raw = _read_store(path).get("craft_settings")
    return dict(raw) if isinstance(raw, Mapping) and raw else None


def save_craft_settings_dict(craft_data: Mapping[str, Any], *, path: Path | None = None) -> None:
    """Persist raw ``craft_settings`` dict while preserving other store keys."""
    data = _read_store(path)
    data["craft_settings"] = dict(craft_data)
    _write_store(data, path)


__all__ = [
    "HardwareSelectionPrefs",
    "hardware_prefs_path",
    "load_craft_settings_dict",
    "load_filament_extra_dict",
    "load_hardware_output_dict",
    "load_hardware_selection",
    "save_craft_settings_dict",
    "save_filament_extra_dict",
    "save_hardware_output_dict",
    "save_hardware_selection",
]
