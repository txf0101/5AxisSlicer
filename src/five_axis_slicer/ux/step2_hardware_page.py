"""Step 2: Clean 3-column 5-Axis Hardware & Filament page (Parameters | 3D Machine | G-code)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from ..manufacturing.fff_physics import scale_nozzle_outer_profile
from ..manufacturing.hardware_plausibility import (
    PlausibilityIssue,
    check_machine_plausibility,
    check_nozzle_plausibility,
)
from ..manufacturing.hardware_prefs import HardwareSelectionPrefs, save_hardware_selection
from ..manufacturing.machine_catalog import load_hardware_output_config
from ..manufacturing.preset_catalog import (
    build_nozzle_envelope,
    clean_resource_display_name,
    filament_extra_spec,
    list_step2_machines,
    list_step2_materials,
    list_step2_nozzles,
    machine_summary_tuple,
)
from ..manufacturing.resources import MaterialRecommendations
from .hardware_customizer import (
    FilamentPresetDialog,
    MachinePresetDialog,
    NozzlePresetDialog,
    confirm_plausibility_issues,
)
from .pivot_calibration_dialog import PivotCalibrationDialog
from .setup_initializer import apply_hardware_choices, real_setup_flags
from .step2_hardware_panel import Step2FirmwareAndPreviewSection


def _dspin(lo: float, hi: float, step: float, val: float, decimals: int = 2) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(lo, hi)
    box.setSingleStep(step)
    box.setDecimals(decimals)
    box.setValue(val)
    return box


def _pair_row(combo: QComboBox, btn: QPushButton) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    lay.addWidget(combo, 1)
    lay.addWidget(btn)
    return w


def _snap_id(snap: Any | None) -> str:
    return "" if snap is None else str(getattr(snap, "resource_id", ""))


def _fill_clean_combo(combo: QComboBox, profiles: list[Any], active_id: str, language: str) -> None:
    combo.clear()
    selected = 0
    for idx, p in enumerate(profiles):
        pid = str(getattr(p, "profile_id", None) or getattr(p, "resource_id", ""))
        combo.addItem(clean_resource_display_name(p, language), pid)
        if active_id and pid == active_id:
            selected = idx
    if profiles:
        combo.setCurrentIndex(selected)


def _resolved_refresh_temps(
    mat: Any | None,
    ctrl: Any,
    select_material_id: str | None,
) -> tuple[float | None, float | None]:
    rec_payload = None
    if select_material_id is None and ctrl.setup.material is not None:
        raw_rec = ctrl.setup.material.payload.get("recommendations")
        if isinstance(raw_rec, Mapping):
            rec_payload = raw_rec
    fallback_noz = float(mat.recommendations.nozzle_temperature_c) if mat is not None else None
    fallback_bed = float(mat.recommendations.build_plate_temperature_c) if mat is not None else None
    noz_val = rec_payload.get("nozzle_temperature_c") if rec_payload is not None else None
    bed_val = rec_payload.get("build_plate_temperature_c") if rec_payload is not None else None
    return (
        float(noz_val) if isinstance(noz_val, int | float) else fallback_noz,
        float(bed_val) if isinstance(bed_val, int | float) else fallback_bed,
    )


def _resolved_refresh_nozzle_len(
    raw_noz: Any | None,
    ctrl: Any,
    select_nozzle_id: str | None,
) -> float | None:
    noz_len = getattr(raw_noz, "length_mm", None) if raw_noz is not None else None
    if select_nozzle_id is not None and isinstance(noz_len, int | float) and noz_len > 0:
        return float(noz_len)
    if ctrl.setup.nozzle is not None:
        length = ctrl.setup.nozzle.payload.get("length_mm")
        if isinstance(length, int | float) and length > 0:
            return float(length)
    return float(noz_len) if isinstance(noz_len, int | float) and noz_len > 0 else None


class Step2HardwarePage(QWidget):
    """Step 2: 3-column hardware & filament configurator (Form | 3D Machine | G-code)."""

    def __init__(self, parent: QWidget, *, host: Any, on_next_step: Callable[[], None]) -> None:
        super().__init__(parent)
        self._host = host
        self._language = "zh"
        self._on_next_step = on_next_step
        self._machines: list[Any] = []
        self._nozzles: list[Any] = []
        self._materials: list[Any] = []
        self._syncing_combos = False

        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(10)

        self.card = QGroupBox("2. 硬件与耗材参数", self)
        self.card.setMinimumWidth(365)
        self.card.setMaximumWidth(425)
        form = QFormLayout(self.card)
        form.setSpacing(7)
        self._build_top_rows(form)

        self.hw_ext = Step2FirmwareAndPreviewSection(
            self,
            form,
            on_change=self._save_hw_config,
            active_machine_fn=self._selected_machine_profile,
            active_nozzle_fn=self._selected_nozzle_with_length,
            active_material_fn=self._selected_material_profile,
        )
        self.hw_ext.load_config(load_hardware_output_config())
        from .session_state import get_session_state

        get_session_state(self._host).update_hardware_output_config(
            self.hw_ext.current_config(), window=self._host, persist=False
        )
        form.addRow(self._lbl_status, self.status_label)

        self.pivot_cal_btn = QPushButton("旋转中心四点标定...", self.card)
        self.pivot_cal_btn.clicked.connect(self._open_pivot_calibration)
        form.addRow(self.pivot_cal_btn)

        self.apply_next_btn = QPushButton("应用硬件并下一步：3. 坐标系装夹 →", self.card)
        self.apply_next_btn.setObjectName("primaryButton")
        self.apply_next_btn.setMinimumHeight(34)
        self.apply_next_btn.clicked.connect(self._apply_and_next)
        form.addRow(self.apply_next_btn)

        outer.addWidget(self.card, 0)
        outer.addWidget(self.hw_ext.machine_preview_card, 1)
        outer.addWidget(self.hw_ext.preview_card, 1)

    def _build_top_rows(self, form: QFormLayout) -> None:
        self.machine_combo = QComboBox(self.card)
        self.machine_combo.currentIndexChanged.connect(self._on_machine_combo_changed)
        self.machine_edit_btn = QPushButton("改参数...", self.card)
        self.machine_edit_btn.setFixedWidth(78)
        self.machine_edit_btn.clicked.connect(self._edit_machine_preset)

        self.nozzle_combo = QComboBox(self.card)
        self.nozzle_combo.currentIndexChanged.connect(self._on_nozzle_combo_changed)
        self.nozzle_edit_btn = QPushButton("改参数...", self.card)
        self.nozzle_edit_btn.setFixedWidth(78)
        self.nozzle_edit_btn.clicked.connect(self._edit_nozzle_preset)

        self.nozzle_len_spin = _dspin(3.0, 120.0, 0.5, 12.5)
        self.nozzle_len_spin.setSuffix(" mm")
        self.nozzle_len_spin.valueChanged.connect(self._on_nozzle_len_changed)

        self.material_combo = QComboBox(self.card)
        self.material_combo.currentIndexChanged.connect(self._on_material_combo_changed)
        self.material_edit_btn = QPushButton("改参数...", self.card)
        self.material_edit_btn.setFixedWidth(78)
        self.material_edit_btn.clicked.connect(self._edit_material_preset)

        temp_row = QHBoxLayout()
        self.noz_temp_spin = _dspin(150.0, 360.0, 5.0, 210.0, 0)
        self.noz_temp_spin.setSuffix(" °C")
        self.noz_temp_spin.valueChanged.connect(self._on_temp_changed)
        self.bed_temp_spin = _dspin(0.0, 140.0, 5.0, 60.0, 0)
        self.bed_temp_spin.setSuffix(" °C")
        self.bed_temp_spin.valueChanged.connect(self._on_temp_changed)
        self._lbl_temp_sep = QLabel("/", self.card)
        temp_row.addWidget(self.noz_temp_spin, 1)
        temp_row.addWidget(self._lbl_temp_sep)
        temp_row.addWidget(self.bed_temp_spin, 1)

        self.status_label = QLabel("", self.card)
        self.status_label.setWordWrap(True)
        self._lbl_machine = QLabel("五轴机床:", self.card)
        self._lbl_nozzle = QLabel("喷嘴口径:", self.card)
        self._lbl_nozzle_len = QLabel("喷嘴伸出总长:", self.card)
        self._lbl_material = QLabel("打印耗材:", self.card)
        self._lbl_temps = QLabel("喷嘴 / 热床:", self.card)
        self._lbl_status = QLabel("校验状态:", self.card)

        form.addRow(self._lbl_machine, _pair_row(self.machine_combo, self.machine_edit_btn))
        form.addRow(self._lbl_nozzle, _pair_row(self.nozzle_combo, self.nozzle_edit_btn))
        form.addRow(self._lbl_nozzle_len, self.nozzle_len_spin)
        form.addRow(self._lbl_material, _pair_row(self.material_combo, self.material_edit_btn))
        form.addRow(self._lbl_temps, temp_row)

    def _selected_machine_profile(self) -> Any | None:
        i = self.machine_combo.currentIndex()
        return self._machines[i] if 0 <= i < len(self._machines) else None

    def _selected_material_profile(self) -> Any | None:
        i = self.material_combo.currentIndex()
        return self._materials[i] if 0 <= i < len(self._materials) else None

    def _selected_nozzle_with_length(self) -> Any | None:
        i = self.nozzle_combo.currentIndex()
        base = self._nozzles[i] if 0 <= i < len(self._nozzles) else None
        if base is None:
            return None
        length = float(self.nozzle_len_spin.value())
        env = base.outer_profile_rz_mm or build_nozzle_envelope(base.orifice_diameter_mm, length)
        if abs(float(base.length_mm or length) - length) > 0.05:
            env = scale_nozzle_outer_profile(env, float(base.orifice_diameter_mm), length) or build_nozzle_envelope(
                base.orifice_diameter_mm, length
            )
        return replace(base, length_mm=length, outer_profile_rz_mm=env)

    def _on_machine_combo_changed(self) -> None:
        if not self._syncing_combos and hasattr(self, "hw_ext"):
            from ..manufacturing.machine_catalog import infer_machine_architecture

            arch = infer_machine_architecture(self._selected_machine_profile())
            cur_fw = str(self.hw_ext.fw_combo.currentData() or "")
            if arch == "robotic_arm_6axis" and cur_fw != "robot_6axis_am":
                idx = self.hw_ext.fw_combo.findData("robot_6axis_am")
                if idx >= 0:
                    self.hw_ext.fw_combo.setCurrentIndex(idx)
            elif arch != "robotic_arm_6axis" and cur_fw == "robot_6axis_am":
                idx = self.hw_ext.fw_combo.findData("klipper_5axis")
                if idx >= 0:
                    self.hw_ext.fw_combo.setCurrentIndex(idx)
            self.hw_ext.refresh_preview()
            self._save_hw_config()
            self._persist_hardware_selection()
            self.sync_active_hardware_to_host()

    def _on_nozzle_combo_changed(self) -> None:
        if self._syncing_combos or not hasattr(self, "hw_ext"):
            return
        i = self.nozzle_combo.currentIndex()
        if 0 <= i < len(self._nozzles) and self._nozzles[i].length_mm:
            self._syncing_combos = True
            self.nozzle_len_spin.setValue(float(self._nozzles[i].length_mm))
            self._syncing_combos = False
        self.hw_ext.refresh_preview()
        self._persist_hardware_selection()
        self.sync_active_hardware_to_host()

    def _on_nozzle_len_changed(self) -> None:
        if not self._syncing_combos and hasattr(self, "hw_ext"):
            self.hw_ext.refresh_preview()
            self._persist_hardware_selection()
            self.sync_active_hardware_to_host()

    def _on_material_combo_changed(self) -> None:
        if self._syncing_combos or not hasattr(self, "hw_ext"):
            return
        mat = self._selected_material_profile()
        if mat is not None:
            self._syncing_combos = True
            self.noz_temp_spin.setValue(float(mat.recommendations.nozzle_temperature_c))
            self.bed_temp_spin.setValue(float(mat.recommendations.build_plate_temperature_c))
            self._syncing_combos = False
            self.hw_ext.set_temperatures(self.noz_temp_spin.value(), self.bed_temp_spin.value())
            self._save_hw_config()
            self._persist_hardware_selection()
            self.sync_active_hardware_to_host()

    def _on_temp_changed(self) -> None:
        if not self._syncing_combos and hasattr(self, "hw_ext"):
            self.hw_ext.set_temperatures(self.noz_temp_spin.value(), self.bed_temp_spin.value())
            self._save_hw_config()
            self._persist_hardware_selection()
            self.sync_active_hardware_to_host()

    def _open_pivot_calibration(self) -> None:
        loc = getattr(self, "_locale", self._language)
        dlg = PivotCalibrationDialog(self, self._selected_machine_profile(), loc)
        if dlg.exec_() == QDialog.Accepted and dlg.saved_profile is not None:
            self.refresh_from_host(select_machine_id=dlg.saved_profile.profile_id)
            self._persist_hardware_selection()
            self.sync_active_hardware_to_host()

    def _edit_machine_preset(self) -> None:
        loc = getattr(self, "_locale", self._language)
        dlg = MachinePresetDialog(self, self._selected_machine_profile(), loc)
        if dlg.exec_() == QDialog.Accepted and dlg.saved_profile is not None:
            self.refresh_from_host(select_machine_id=dlg.saved_profile.profile_id)
            self._persist_hardware_selection()

    def _edit_nozzle_preset(self) -> None:
        loc = getattr(self, "_locale", self._language)
        dlg = NozzlePresetDialog(self, self._selected_nozzle_with_length(), loc)
        if dlg.exec_() == QDialog.Accepted and dlg.saved_profile is not None:
            self.refresh_from_host(select_nozzle_id=dlg.saved_profile.resource_id)
            self._persist_hardware_selection()

    def _edit_material_preset(self) -> None:
        loc = getattr(self, "_locale", self._language)
        dlg = FilamentPresetDialog(self, self._selected_material_profile(), loc)
        if dlg.exec_() == QDialog.Accepted and dlg.saved_profile is not None:
            self.refresh_from_host(select_material_id=dlg.saved_profile.resource_id)
            self._persist_hardware_selection()

    def _persist_hardware_selection(self) -> None:
        save_hardware_selection(
            HardwareSelectionPrefs(
                machine_profile_id=str(self.machine_combo.currentData() or ""),
                nozzle_profile_id=str(self.nozzle_combo.currentData() or ""),
                nozzle_length_mm=float(self.nozzle_len_spin.value()),
                material_profile_id=str(self.material_combo.currentData() or ""),
                nozzle_temp_c=float(self.noz_temp_spin.value()),
                bed_temp_c=float(self.bed_temp_spin.value()),
            )
        )

    def _save_hw_config(self) -> None:
        from .session_state import get_session_state

        cfg = self.hw_ext.current_config()
        get_session_state(self._host).update_hardware_output_config(
            cfg, window=self._host, persist=True
        )
        if not self._syncing_combos and (self._machines or self._nozzles or self._materials):
            self.sync_active_hardware_to_host()

    def _material_with_ui_temps(self) -> Any | None:
        mat = self._selected_material_profile()
        if mat is None:
            return None
        return replace(
            mat,
            recommendations=MaterialRecommendations(
                self.noz_temp_spin.value(), self.bed_temp_spin.value()
            ),
            review_confirmed=True,
        )

    def _sync_material_to_process_settings(self, mat: Any | None) -> None:
        if mat is None or getattr(self._host, "process_gcode_settings", None) is None:
            return
        extra = filament_extra_spec(mat)
        self._host.process_gcode_settings = replace(
            self._host.process_gcode_settings,
            flow_ratio=float(extra.flow_ratio),
            fan_speed_percent=float(extra.fan_percent),
            filament_density_g_cm3=float(mat.density_g_cm3),
        )

    def sync_active_hardware_to_host(self) -> None:
        """Atomically push active Machine, Nozzle, Material, and Firmware to Setup & all workbenches."""
        if self._syncing_combos or not hasattr(self._host, "tube_page"):
            return
        machine = self._selected_machine_profile()
        nozzle = self._selected_nozzle_with_length()
        mat = self._material_with_ui_temps()
        if machine is None and nozzle is None and mat is None:
            return
        self._syncing_combos = True
        try:
            self._sync_material_to_process_settings(mat)
            apply_hardware_choices(
                self._host,
                machine_profile=machine,
                nozzle_profile=nozzle,
                nozzle_length_mm=self.nozzle_len_spin.value(),
                material_profile=mat,
            )
            _, hw_ok, _ = real_setup_flags(self._host)
            is_en = self._language == "en"
            self.status_label.setText(
                ("✓ Ready" if hw_ok else "✕ Pending apply")
                if is_en
                else ("✓ 已就绪" if hw_ok else "✕ 待应用确认")
            )
        finally:
            self._syncing_combos = False

    def hideEvent(self, event: Any) -> None:
        self.sync_active_hardware_to_host()
        super().hideEvent(event)

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import apply_i18n_to_window, base_ui_language, normalize_language_code
        from .glossary import install_glossary_tooltips

        self._locale = normalize_language_code(language)
        self._language = base_ui_language(self._locale)
        is_en = self._language == "en"
        self.card.setTitle("2. Printer, Nozzle && Material" if is_en else "2. 硬件与耗材参数")
        self._lbl_machine.setText("5-Axis Machine:" if is_en else "五轴机床:")
        self._lbl_nozzle.setText("Nozzle Orifice:" if is_en else "喷嘴口径:")
        self._lbl_nozzle_len.setText("Nozzle Length:" if is_en else "喷嘴伸出总长:")
        self._lbl_material.setText("Filament:" if is_en else "打印耗材:")
        self._lbl_temps.setText("Nozzle / Bed:" if is_en else "喷嘴 / 热床:")
        self._lbl_temp_sep.setText("/")
        self._lbl_status.setText("Status:" if is_en else "校验状态:")
        edit_txt = "Customize..." if is_en else "改参数..."
        for btn in (self.machine_edit_btn, self.nozzle_edit_btn, self.material_edit_btn):
            btn.setText(edit_txt)
        self.pivot_cal_btn.setText(
            "4-Point Pivot Calibration..." if is_en else "旋转中心四点标定..."
        )
        self.apply_next_btn.setText("Apply && Next: 3. Coordinates →" if is_en else "应用硬件并下一步：3. 坐标系装夹 →")
        self.hw_ext.set_language(self._locale)
        self._refresh_preserving_edits()
        install_glossary_tooltips(self, self._locale)
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    def _refresh_preserving_edits(self) -> None:
        if not (self._machines or self._nozzles or self._materials):
            self.refresh_from_host()
            return
        sel = tuple(
            str(c.currentData() or "") or None
            for c in (self.machine_combo, self.nozzle_combo, self.material_combo)
        )
        noz_len, t_noz, t_bed = (
            self.nozzle_len_spin.value(),
            self.noz_temp_spin.value(),
            self.bed_temp_spin.value(),
        )
        self.refresh_from_host(
            select_machine_id=sel[0],
            select_nozzle_id=sel[1],
            select_material_id=sel[2],
        )
        self._syncing_combos = True
        self.nozzle_len_spin.setValue(noz_len)
        self.noz_temp_spin.setValue(t_noz)
        self.bed_temp_spin.setValue(t_bed)
        self._syncing_combos = False
        self.hw_ext.set_temperatures(t_noz, t_bed)

    def refresh_from_host(
        self,
        *,
        select_machine_id: str | None = None,
        select_nozzle_id: str | None = None,
        select_material_id: str | None = None,
    ) -> None:
        is_en = self._language == "en"
        ctrl = self._host.tube_page.controller
        self._syncing_combos = True
        self._machines = list_step2_machines(ctrl)
        self._nozzles = list_step2_nozzles(ctrl)
        self._materials = list_step2_materials(ctrl)
        _fill_clean_combo(self.machine_combo, self._machines, select_machine_id or _snap_id(ctrl.setup.machine), self._language)
        _fill_clean_combo(self.nozzle_combo, self._nozzles, select_nozzle_id or _snap_id(ctrl.setup.nozzle), self._language)
        _fill_clean_combo(self.material_combo, self._materials, select_material_id or _snap_id(ctrl.setup.material), self._language)
        noz_t, bed_t = _resolved_refresh_temps(
            self._selected_material_profile(), ctrl, select_material_id
        )
        if noz_t is not None:
            self.noz_temp_spin.setValue(noz_t)
        if bed_t is not None:
            self.bed_temp_spin.setValue(bed_t)
        noz_idx = self.nozzle_combo.currentIndex()
        raw_noz = self._nozzles[noz_idx] if 0 <= noz_idx < len(self._nozzles) else None
        noz_len = _resolved_refresh_nozzle_len(raw_noz, ctrl, select_nozzle_id)
        if noz_len is not None:
            self.nozzle_len_spin.setValue(noz_len)
        self._syncing_combos = False
        _, hw_ok, _ = real_setup_flags(self._host)
        self.status_label.setText(
            ("✓ Ready" if hw_ok else "✕ Pending apply") if is_en else ("✓ 已就绪" if hw_ok else "✕ 待应用确认")
        )
        self.hw_ext.set_temperatures(self.noz_temp_spin.value(), self.bed_temp_spin.value())

    def _collect_plausibility_issues(self) -> tuple[PlausibilityIssue, ...]:
        machine = self._selected_machine_profile()
        noz = self._selected_nozzle_with_length()
        cfg = self.hw_ext.current_config()
        issues: list[PlausibilityIssue] = []
        if noz is not None:
            pts = noz.outer_profile_rz_mm or ()
            issues.extend(
                check_nozzle_plausibility(
                    orifice_mm=noz.orifice_diameter_mm,
                    length_mm=self.nozzle_len_spin.value(),
                    tip_radius_mm=float(pts[0][0]) if pts else None,
                    upper_radius_mm=float(pts[-1][0]) if pts else 3.0,
                )
            )
        if machine is not None:
            arch, tx, ty, tz, diam, t_lo, t_hi, max_vel = machine_summary_tuple(machine)
            issues.extend(
                check_machine_plausibility(
                    architecture=arch,
                    travel_x_mm=tx,
                    travel_y_mm=ty,
                    travel_z_mm=tz,
                    table_diameter_mm=diam,
                    tilt_min_deg=t_lo,
                    tilt_max_deg=t_hi,
                    max_speed_mm_s=max_vel,
                    pivot_arm_mm=cfg.head_pivot_arm_mm,
                    skip_tilt_check=(
                        str(getattr(machine, "profile_id", "")) == "builtin.machine.own_ac_fdm.v1"
                    ),
                )
            )
        return tuple(issues)

    def _apply_and_next(self) -> None:
        if not confirm_plausibility_issues(
            self, self._collect_plausibility_issues(), self._language
        ):
            return
        self._save_hw_config()
        self._persist_hardware_selection()
        self.sync_active_hardware_to_host()
        self.refresh_from_host()
        self._on_next_step()


__all__ = ["Step2HardwarePage"]
