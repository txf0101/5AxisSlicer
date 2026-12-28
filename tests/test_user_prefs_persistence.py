"""Persistence & startup restoration tests for hardware prefs and craft presets."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt5.QtWidgets import QApplication, QWidget

from five_axis_slicer.manufacturing.hardware_prefs import (
    HardwareSelectionPrefs,
    hardware_prefs_path,
    load_hardware_selection,
    save_hardware_selection,
)
from five_axis_slicer.manufacturing.machine_catalog import (
    HardwareOutputConfig,
    load_hardware_output_config,
    save_hardware_output_config,
)
from five_axis_slicer.manufacturing.preset_catalog import list_step2_machines
from five_axis_slicer.postprocessing.process_gcode import ProcessGCodeSettings
from five_axis_slicer.tube_controller import TubeSetupController
from five_axis_slicer.ux.setup_initializer import ensure_default_hardware
from five_axis_slicer.ux.step2_hardware_page import Step2HardwarePage
from five_axis_slicer.ux.step_pages import PrintCraftPanel

_APP_REF: QApplication | None = None


def _qapp() -> QApplication:
    global _APP_REF
    if _APP_REF is None:
        _APP_REF = QApplication.instance() or QApplication([])
    return _APP_REF


def _make_fake_host(ctrl: TubeSetupController) -> SimpleNamespace:
    return SimpleNamespace(
        tube_page=SimpleNamespace(controller=ctrl, refresh=lambda: None),
        hardware_output_config=None,
        process_gcode_settings=ProcessGCodeSettings(),
        model=None,
    )


def _find_machine_id(ctrl: TubeSetupController, keyword: str) -> str:
    for m in list_step2_machines(ctrl):
        if keyword in str(m.profile_id).lower():
            return str(m.profile_id)
    pytest.fail(f"No machine profile matching {keyword!r}")


def test_hardware_prefs_json_roundtrip_clamping_and_malformed_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "hardware_prefs.json"
    monkeypatch.setenv("FIVE_AXIS_HARDWARE_STORE", str(store))
    assert hardware_prefs_path() == store

    sel = HardwareSelectionPrefs(
        machine_profile_id="builtin.machine.head_table_bc.v1",
        nozzle_profile_id="builtin.nozzle.catalog.0_6.v1",
        nozzle_length_mm=24.0,
        material_profile_id="builtin.material.catalog.petg.v1",
        nozzle_temp_c=242.0,
        bed_temp_c=78.0,
    )
    save_hardware_selection(sel)
    cfg = HardwareOutputConfig(firmware_key="rrf_duet_5axis", pressure_advance=0.06)
    save_hardware_output_config(cfg)

    loaded_sel = load_hardware_selection()
    loaded_cfg = load_hardware_output_config()
    assert loaded_sel == sel
    assert loaded_cfg.firmware_key == "rrf_duet_5axis"
    assert loaded_cfg.pressure_advance == pytest.approx(0.06)

    # Saving selection again must preserve hardware_output_config.
    save_hardware_selection(HardwareSelectionPrefs(machine_profile_id="m2"))
    assert load_hardware_output_config().firmware_key == "rrf_duet_5axis"

    # Clamping and invalid numeric handling.
    clamped = HardwareSelectionPrefs.from_json(
        {
            "nozzle_length_mm": 999.0,
            "nozzle_temp_c": 10.0,
            "bed_temp_c": "bad",
        }
    )
    assert clamped.nozzle_length_mm == pytest.approx(120.0)
    assert clamped.nozzle_temp_c == pytest.approx(150.0)
    assert clamped.bed_temp_c is None

    # Malformed JSON falls back cleanly.
    store.write_text("{corrupt", encoding="utf-8")
    assert load_hardware_selection() == HardwareSelectionPrefs()
    assert load_hardware_output_config().firmware_key == HardwareOutputConfig().firmware_key


def test_ensure_default_hardware_restores_saved_and_falls_back_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIVE_AXIS_HARDWARE_STORE", str(tmp_path / "hw.json"))
    monkeypatch.setenv("FIVE_AXIS_SLICER_RESOURCE_LIBRARY", str(tmp_path / "reslib"))

    probe = TubeSetupController()
    bc_id = _find_machine_id(probe, "head_table_bc")

    save_hardware_selection(
        HardwareSelectionPrefs(
            machine_profile_id=bc_id,
            nozzle_profile_id="builtin.nozzle.catalog.0_6.v1",
            nozzle_length_mm=24.0,
            material_profile_id="builtin.material.catalog.petg.v1",
            nozzle_temp_c=242.0,
            bed_temp_c=78.0,
        )
    )

    ctrl = TubeSetupController()
    ensure_default_hardware(ctrl)
    assert ctrl.setup.machine is not None and ctrl.setup.machine.resource_id == bc_id
    assert (
        ctrl.setup.nozzle is not None
        and ctrl.setup.nozzle.resource_id == "builtin.nozzle.catalog.0_6.v1"
    )
    assert ctrl.setup.nozzle.payload["length_mm"] == pytest.approx(24.0)
    assert (
        ctrl.setup.material is not None
        and ctrl.setup.material.resource_id == "builtin.material.catalog.petg.v1"
    )
    rec = ctrl.setup.material.payload["recommendations"]
    assert rec["nozzle_temperature_c"] == pytest.approx(242.0)
    assert rec["build_plate_temperature_c"] == pytest.approx(78.0)

    # Missing IDs fall back gracefully to valid default catalog items.
    save_hardware_selection(
        HardwareSelectionPrefs(
            machine_profile_id="nonexistent.machine.v1",
            nozzle_profile_id="nonexistent.nozzle.v1",
            material_profile_id="nonexistent.material.v1",
        )
    )
    ctrl2 = TubeSetupController()
    ensure_default_hardware(ctrl2)
    assert ctrl2.setup.machine is not None
    assert ctrl2.setup.nozzle is not None
    assert ctrl2.setup.material is not None


def test_step2_and_craft_panel_full_qt_restart_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FIVE_AXIS_HARDWARE_STORE", str(tmp_path / "hw.json"))
    monkeypatch.setenv("FIVE_AXIS_PRESET_STORE", str(tmp_path / "craft.json"))
    monkeypatch.setenv("FIVE_AXIS_SLICER_RESOURCE_LIBRARY", str(tmp_path / "reslib"))

    _qapp()
    parent = QWidget()
    try:
        # Session 1: customize hardware and craft settings.
        ctrl1 = TubeSetupController()
        ensure_default_hardware(ctrl1)
        host1 = _make_fake_host(ctrl1)
        hw1 = Step2HardwarePage(parent, host=host1, on_next_step=lambda: None)
        hw1.refresh_from_host()

        bc_id = _find_machine_id(ctrl1, "head_table_bc")
        hw1.machine_combo.setCurrentIndex(hw1.machine_combo.findData(bc_id))
        hw1.nozzle_combo.setCurrentIndex(
            hw1.nozzle_combo.findData("builtin.nozzle.catalog.0_6.v1")
        )
        hw1.nozzle_len_spin.setValue(24.0)
        hw1.material_combo.setCurrentIndex(
            hw1.material_combo.findData("builtin.material.catalog.petg.v1")
        )
        hw1.noz_temp_spin.setValue(242.0)
        hw1.bed_temp_spin.setValue(78.0)
        fw_idx = hw1.hw_ext.fw_combo.findData("rrf_duet_5axis")
        assert fw_idx >= 0
        hw1.hw_ext.fw_combo.setCurrentIndex(fw_idx)

        craft1 = PrintCraftPanel(parent, ProcessGCodeSettings(), "zh")
        craft1.layer_h_spin.setValue(0.16)
        craft1.density_spin.setValue(35)
        pat_idx = craft1.infill_pattern_combo.findData("gyroid")
        assert pat_idx >= 0
        craft1.infill_pattern_combo.setCurrentIndex(pat_idx)
        preset_key = craft1.save_current_as_preset("PETG_Custom")

        # Session 2: fresh controller, Step2HardwarePage, and PrintCraftPanel.
        ctrl2 = TubeSetupController()
        ensure_default_hardware(ctrl2)
        host2 = _make_fake_host(ctrl2)
        hw2 = Step2HardwarePage(parent, host=host2, on_next_step=lambda: None)
        hw2.refresh_from_host()

        assert hw2.machine_combo.currentData() == bc_id
        assert hw2.nozzle_combo.currentData() == "builtin.nozzle.catalog.0_6.v1"
        assert hw2.nozzle_len_spin.value() == pytest.approx(24.0)
        assert hw2.material_combo.currentData() == "builtin.material.catalog.petg.v1"
        assert hw2.noz_temp_spin.value() == pytest.approx(242.0)
        assert hw2.bed_temp_spin.value() == pytest.approx(78.0)
        assert hw2.hw_ext.fw_combo.currentData() == "rrf_duet_5axis"
        assert host2.hardware_output_config.firmware_key == "rrf_duet_5axis"

        craft2 = PrintCraftPanel(parent, ProcessGCodeSettings(), "zh")
        assert craft2.preset_combo.currentData() == preset_key
        assert craft2.layer_h_spin.value() == pytest.approx(0.16)
        assert craft2.density_spin.value() == 35
        assert craft2.infill_pattern_combo.currentData() == "gyroid"
    finally:
        parent.close()
