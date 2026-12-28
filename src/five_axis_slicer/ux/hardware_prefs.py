"""Re-export hardware selection and output config JSON persistence helpers.

Implementation lives in ``five_axis_slicer.manufacturing.hardware_prefs`` to avoid
circular imports with ``manufacturing.machine_catalog``.
"""

from __future__ import annotations

from ..manufacturing.hardware_prefs import (
    HardwareSelectionPrefs,
    hardware_prefs_path,
    load_hardware_output_dict,
    load_hardware_selection,
    save_hardware_output_dict,
    save_hardware_selection,
)

__all__ = [
    "HardwareSelectionPrefs",
    "hardware_prefs_path",
    "load_hardware_output_dict",
    "load_hardware_selection",
    "save_hardware_output_dict",
    "save_hardware_selection",
]
