"""Architectural contract tests for single-source-of-truth session state & multi-arch tables."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from five_axis_slicer.manufacturing.machine_catalog import (
    HardwareOutputConfig,
    load_hardware_output_config,
    resolve_builtin_machine_profile,
)
from five_axis_slicer.manufacturing.own_printer import OWN_AC_ID
from five_axis_slicer.manufacturing.preview_multi_arch import (
    MULTI_ARCH_KEYS,
    MULTI_ARCH_PREVIEW_TRANSFORMS,
)
from five_axis_slicer.postprocessing.infill_bridge import (
    get_active_infill_settings,
    set_active_infill_settings,
)
from five_axis_slicer.ux.session_state import WorkbenchSessionState, get_session_state
from five_axis_slicer.ux.step5_handoff import get_hardware_output_config


class _FakeSpin:
    def __init__(self, value: float, lo: float = 0.0, hi: float = 10000.0) -> None:
        self._value = value
        self._lo = lo
        self._hi = hi

    def value(self) -> float:
        return self._value

    def minimum(self) -> float:
        return self._lo

    def maximum(self) -> float:
        return self._hi

    def setValue(self, val: float) -> None:  # noqa: N802 - Qt-like API
        self._value = val


def test_multi_arch_tables_and_builtin_profile_resolution_are_consistent() -> None:
    assert set(MULTI_ARCH_PREVIEW_TRANSFORMS) == {f"arch.{k}.v1" for k in MULTI_ARCH_KEYS}
    assert resolve_builtin_machine_profile(OWN_AC_ID, None).profile_id == OWN_AC_ID  # type: ignore[union-attr]
    for arch in MULTI_ARCH_KEYS:
        prof = resolve_builtin_machine_profile(None, arch)
        assert prof is not None
    assert resolve_builtin_machine_profile("unknown.id", "unknown_arch") is None


def test_session_state_apply_craft_syncs_all_five_workbenches_and_bridge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIVE_AXIS_HARDWARE_STORE", str(tmp_path / "hw.json"))
    monkeypatch.setenv("FIVE_AXIS_PRESET_STORE", str(tmp_path / "craft.json"))

    prev_infill = get_active_infill_settings()
    try:
        wb_pages = {
            f"{k}_page": SimpleNamespace(
                _spins={
                    "layer_height_mm": _FakeSpin(0.20),
                    "bead_width_mm": _FakeSpin(0.42),
                    "feedrate_mm_min": _FakeSpin(2400.0),
                    "travel_feedrate_mm_min": _FakeSpin(6000.0),
                    "lateral_passes": _FakeSpin(2, 1, 10),
                }
            )
            for k in ("planar", "curve", "freeform", "rotary")
        }
        tube_page = SimpleNamespace(
            _operation_parameter_spins={
                "layer_height_mm": _FakeSpin(0.20),
                "bead_width_mm": _FakeSpin(0.42),
                "deposition_feedrate_mm_min": _FakeSpin(2400.0),
                "travel_feedrate_mm_min": _FakeSpin(6000.0),
                "radial_passes": _FakeSpin(2, 1, 10),
            },
            operation_maximum_pass_spacing_mm=_FakeSpin(0.50),
        )
        win = SimpleNamespace(**wb_pages, tube_page=tube_page)
        state = get_session_state(win)
        assert isinstance(state, WorkbenchSessionState)

        state.apply_craft_params(
            {
                "layer_height_mm": 0.16,
                "bead_width_mm": 0.40,
                "print_speed_mm_s": 55.0,
                "travel_speed_mm_s": 120.0,
                "wall_loops": 4,
                "infill_density_percent": 35,
                "infill_pattern": "gyroid",
                "flow_ratio": 0.96,
            },
            active_preset="fine",
            window=win,
            persist=True,
        )

        assert state.active_craft_preset == "fine"
        assert state.process_gcode_settings.flow_ratio == pytest.approx(0.96)
        assert win.process_gcode_settings.flow_ratio == pytest.approx(0.96)
        assert win.active_infill_params["infill_density_percent"] == 35
        active = get_active_infill_settings()
        assert active is not None and active.infill_pattern == "gyroid"

        for k in ("planar", "curve", "freeform", "rotary"):
            spins = getattr(win, f"{k}_page")._spins
            assert spins["layer_height_mm"].value() == pytest.approx(0.16)
            assert spins["bead_width_mm"].value() == pytest.approx(0.40)
            assert spins["feedrate_mm_min"].value() == pytest.approx(3300.0)
            assert spins["travel_feedrate_mm_min"].value() == pytest.approx(7200.0)
            assert spins["lateral_passes"].value() == 4

        t_spins = tube_page._operation_parameter_spins
        assert t_spins["layer_height_mm"].value() == pytest.approx(0.16)
        assert t_spins["deposition_feedrate_mm_min"].value() == pytest.approx(3300.0)
        assert t_spins["radial_passes"].value() == 4
        assert tube_page.operation_maximum_pass_spacing_mm.value() == pytest.approx(0.40)
    finally:
        set_active_infill_settings(prev_infill)


def test_session_state_hardware_config_syncs_window_handoff_and_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIVE_AXIS_HARDWARE_STORE", str(tmp_path / "hw.json"))
    monkeypatch.setenv("FIVE_AXIS_PRESET_STORE", str(tmp_path / "craft.json"))

    win = SimpleNamespace()
    state = get_session_state(win)
    cfg = HardwareOutputConfig(firmware_key="marlin_5axis", pressure_advance=0.08)
    state.update_hardware_output_config(cfg, window=win, persist=True)

    assert state.hardware_output_config == cfg
    assert win.hardware_output_config == cfg
    assert get_hardware_output_config(win) == cfg
    assert load_hardware_output_config().firmware_key == "marlin_5axis"

    # Explicit override on host attribute is still respected by get_hardware_output_config.
    override = HardwareOutputConfig(firmware_key="rrf_duet_5axis")
    win.hardware_output_config = override
    assert get_hardware_output_config(win) == override
    assert state.hardware_output_config == override
