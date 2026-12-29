"""User preset customization dialogs for Step 2: Filament, Nozzle, and 5-Axis Machine."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..manufacturing.hardware_plausibility import (
    PlausibilityIssue,
    check_machine_plausibility,
    check_nozzle_plausibility,
    format_plausibility_prompt,
)
from ..manufacturing.library import UserResourceLibrary, default_user_resource_library_root
from ..manufacturing.preset_catalog import (
    filament_extra_spec,
    machine_c_limits_deg,
    machine_summary_tuple,
    save_custom_machine,
    save_custom_material,
    save_custom_nozzle,
)

_MATERIAL_TYPES: tuple[str, ...] = ("PLA", "PETG", "ABS", "ASA", "TPU", "PA-CF", "PC", "Custom")


def _dspin(
    lo: float, hi: float, step: float, val: float, dec: int = 2, suffix: str = ""
) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(lo, hi)
    box.setSingleStep(step)
    box.setDecimals(dec)
    box.setValue(val)
    if suffix:
        box.setSuffix(suffix)
    return box


def _split_name(raw: str, is_en: bool) -> str:
    if " / " not in raw:
        return raw
    parts = raw.split(" / ", 1)
    return parts[1].strip() if is_en else parts[0].strip()


def _make_warn_label(parent: QWidget) -> QLabel:
    lbl = QLabel("", parent)
    lbl.setWordWrap(True)
    lbl.setStyleSheet(
        "background:#FFF8E6;border:1px solid #D6A848;padding:6px;font-size:11px;color:#5A3E00;"
    )
    lbl.hide()
    return lbl


def _update_warn_label(lbl: QLabel, issues: tuple[PlausibilityIssue, ...], is_en: bool) -> None:
    if not issues:
        lbl.hide()
        return
    lbl.setText(format_plausibility_prompt(issues, "en" if is_en else "zh"))
    lbl.show()


def confirm_plausibility_issues(
    parent: QWidget, issues: tuple[PlausibilityIssue, ...], language: str
) -> bool:
    """Ask user confirmation before accepting physically unrealistic hardware dimensions."""
    if not issues:
        return True
    from ..i18n_catalog import tr_text

    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle(tr_text("Confirm Unusual Dimensions", language, "尺寸合理性确认"))
    box.setText(format_plausibility_prompt(issues, language))
    yes_btn = box.addButton(tr_text("Use Anyway", language, "确认使用"), QMessageBox.YesRole)
    no_btn = box.addButton(tr_text("Go Back", language, "返回修改"), QMessageBox.NoRole)
    box.setDefaultButton(no_btn)
    box.exec_()
    return box.clickedButton() is yes_btn


def _finish_dialog(
    dialog: QDialog,
    form: QFormLayout,
    on_save: Any,
    warn_label: QLabel | None = None,
    confirm_chk: QCheckBox | None = None,
) -> None:
    lay = QVBoxLayout(dialog)
    lay.addLayout(form)
    if warn_label is not None:
        lay.addWidget(warn_label)
    if confirm_chk is not None:
        lay.addWidget(confirm_chk)
    buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel, dialog)
    buttons.accepted.connect(on_save)
    buttons.rejected.connect(dialog.reject)
    lay.addWidget(buttons)


def _make_confirm_chk(parent: QWidget, is_en: bool) -> QCheckBox:
    chk = QCheckBox(
        "Confirm unusual dimensions above" if is_en else "确认使用上述非常规尺寸",
        parent,
    )
    chk.hide()
    return chk


def _show_inline_error(lbl: QLabel, msg: str) -> None:
    lbl.setStyleSheet(
        "background:#FFE8E8;border:1px solid #C84B31;padding:6px;font-size:11px;color:#7A2312;"
    )
    lbl.setText(msg)
    lbl.show()


def _refresh_inline_plausibility(
    lbl: QLabel, chk: QCheckBox, issues: tuple[PlausibilityIssue, ...], is_en: bool
) -> None:
    lbl.setStyleSheet(
        "background:#FFF8E6;border:1px solid #D6A848;padding:6px;font-size:11px;color:#5A3E00;"
    )
    _update_warn_label(lbl, issues, is_en)
    chk.setChecked(False)
    chk.setVisible(bool(issues))


def _check_inline_save_ready(
    name: str,
    lbl: QLabel,
    chk: QCheckBox | None,
    issues: tuple[PlausibilityIssue, ...],
    is_en: bool,
) -> bool:
    if not name:
        _show_inline_error(lbl, "Please enter a preset name." if is_en else "请先输入预设名称。")
        return False
    if issues and chk is not None and not chk.isChecked():
        _refresh_inline_plausibility(lbl, chk, issues, is_en)
        return False
    return True


def _build_diameter_row(
    parent: QWidget,
    spin: QDoubleSpinBox,
) -> QWidget:
    row_w = QWidget(parent)
    row = QHBoxLayout(row_w)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(4)
    row.addWidget(spin, 1)
    for preset in (1.75, 2.85):
        btn = QPushButton(f"{preset:.2f}", row_w)
        btn.setFixedWidth(44)
        btn.clicked.connect(lambda _c=False, v=preset: spin.setValue(v))
        row.addWidget(btn)
    return row_w


def _read_rz_table(table: QTableWidget, orifice_mm: float) -> tuple[tuple[float, float], ...]:
    pts: list[tuple[float, float]] = []
    for r_idx in range(table.rowCount()):
        r_item, z_item = table.item(r_idx, 0), table.item(r_idx, 1)
        r_val = float((r_item.text() if r_item else "").strip())
        z_val = float((z_item.text() if z_item else "").strip())
        if r_val <= 0.0 or z_val < 0.0:
            raise ValueError("Nozzle (R, Z) coordinates must be positive R and non-negative Z.")
        if r_val + 1e-6 < orifice_mm * 0.5:
            raise ValueError(f"Nozzle outer radius ({r_val:.2f} mm) must be >= orifice radius ({orifice_mm * 0.5:.2f} mm).")
        pts.append((r_val, z_val))
    if len(pts) < 2:
        raise ValueError("Nozzle outer profile requires at least 2 (R, Z) points.")
    pts.sort(key=lambda pair: pair[1])
    if abs(pts[0][1]) > 1e-6:
        raise ValueError("First nozzle profile point must start at Z = 0.0 mm.")
    for idx in range(1, len(pts)):
        if pts[idx][1] <= pts[idx - 1][1]:
            raise ValueError("Nozzle profile Z heights must be strictly increasing.")
    return tuple(pts)


def _fill_rz_table(table: QTableWidget, points: list[tuple[float, float]]) -> None:
    table.setRowCount(len(points))
    for r_idx, (r_val, z_val) in enumerate(points):
        table.setItem(r_idx, 0, QTableWidgetItem(f"{float(r_val):.3f}"))
        table.setItem(r_idx, 1, QTableWidgetItem(f"{float(z_val):.3f}"))


class FilamentPresetDialog(QDialog):
    """Create or edit a reusable custom filament preset."""

    def __init__(
        self, parent: QWidget | None, base_profile: Any | None = None, language: str = "zh"
    ) -> None:
        super().__init__(parent)
        from ..i18n_catalog import apply_i18n_to_window, normalize_language_code
        from .glossary import install_glossary_tooltips

        self._locale = normalize_language_code(language)
        is_en = self._locale != "zh"
        self._base = base_profile
        self.saved_profile: Any | None = None
        self.setWindowTitle("Custom Filament Preset" if is_en else "自定义耗材预设")
        self.setMinimumWidth(380)
        self._is_en = is_en
        self.warn_label = _make_warn_label(self)
        _finish_dialog(self, self._build_filament_form(is_en), self._save, self.warn_label)
        install_glossary_tooltips(self, self._locale)
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    def _build_filament_form(self, is_en: bool) -> QFormLayout:
        base = self._base
        raw = getattr(base, "display_name", "My Filament") if base else "My Filament"
        extras, rec = filament_extra_spec(base), getattr(base, "recommendations", None)
        self.name_edit = QLineEdit(_split_name(raw, is_en), self)
        self.type_combo = QComboBox(self)
        self.type_combo.addItems(_MATERIAL_TYPES)
        cur_mat = str(getattr(base, "material", "PLA"))
        if self.type_combo.findText(cur_mat) >= 0:
            self.type_combo.setCurrentText(cur_mat)
        noz_t = float(rec.nozzle_temperature_c if rec else 210.0)
        bed_t = float(rec.build_plate_temperature_c if rec else 60.0)
        self.diam_spin = _dspin(1.0, 3.5, 0.05, float(getattr(base, "filament_diameter_mm", 1.75)), 2, " mm")
        self.density_spin = _dspin(0.5, 4.0, 0.01, float(getattr(base, "density_g_cm3", 1.24)), 2, " g/cm³")
        self.noz_temp_spin = _dspin(150.0, 360.0, 5.0, noz_t, 0, " °C")
        self.bed_temp_spin = _dspin(0.0, 140.0, 5.0, bed_t, 0, " °C")
        self.flow_spin = _dspin(0.70, 1.30, 0.01, extras.flow_ratio, 2)
        self.fan_spin = QSpinBox(self)
        self.fan_spin.setRange(0, 100)
        self.fan_spin.setSuffix(" %")
        self.fan_spin.setValue(extras.fan_percent)
        self.max_vol_spin = _dspin(
            0.5, 150.0, 0.5, float(extras.max_volumetric_speed_mm3_s or 15.0), 1, " mm³/s"
        )
        self.pa_spin = _dspin(0.0, 2.0, 0.01, float(extras.pressure_advance or 0.04), 3)
        labels = (
            ("Name:", "Material:", "Diameter:", "Density:", "Nozzle Temp:", "Bed Temp:", "Flow:", "Fan:", "Max Vol. Speed:", "Pressure Advance:")
            if is_en
            else ("耗材名称:", "材质类别:", "线材直径:", "材料密度:", "喷嘴温度:", "热床温度:", "默认流量:", "默认风扇:", "最大体积流量:", "压力提前 (PA):")
        )
        widgets = (
            self.name_edit,
            self.type_combo,
            _build_diameter_row(self, self.diam_spin),
            self.density_spin,
            self.noz_temp_spin,
            self.bed_temp_spin,
            self.flow_spin,
            self.fan_spin,
            self.max_vol_spin,
            self.pa_spin,
        )
        form = QFormLayout()
        for lbl, w in zip(labels, widgets, strict=True):
            form.addRow(lbl, w)
        return form

    def _save(self) -> None:
        name = self.name_edit.text().strip()
        if not _check_inline_save_ready(name, self.warn_label, None, (), self._is_en):
            return
        try:
            existing = getattr(self._base, "resource_id", None) if self._base is not None else None
            self.saved_profile = save_custom_material(
                name=name,
                material_type=self.type_combo.currentText(),
                diameter_mm=self.diam_spin.value(),
                density_g_cm3=self.density_spin.value(),
                nozzle_temp_c=self.noz_temp_spin.value(),
                bed_temp_c=self.bed_temp_spin.value(),
                flow_ratio=self.flow_spin.value(),
                fan_percent=self.fan_spin.value(),
                pressure_advance=self.pa_spin.value(),
                max_volumetric_speed_mm3_s=self.max_vol_spin.value(),
                existing_id=existing,
            )
            self.accept()
        except Exception as exc:
            _show_inline_error(self.warn_label, str(exc))


class NozzlePresetDialog(QDialog):
    """Create or edit a custom nozzle profile with editable outer collision cone."""

    def __init__(
        self, parent: QWidget | None, base_profile: Any | None = None, language: str = "zh"
    ) -> None:
        super().__init__(parent)
        from ..i18n_catalog import apply_i18n_to_window, normalize_language_code
        from .glossary import install_glossary_tooltips

        self._locale = normalize_language_code(language)
        self._is_en = self._locale != "zh"
        self._language = self._locale
        self._base = base_profile
        self.saved_profile: Any | None = None
        self.setWindowTitle("Custom Nozzle Preset" if self._is_en else "自定义喷嘴参数")
        self.setMinimumWidth(390)
        self.warn_label = _make_warn_label(self)
        self.confirm_unusual_chk = _make_confirm_chk(self, self._is_en)
        _finish_dialog(
            self, self._build_nozzle_form(self._is_en), self._save,
            self.warn_label, self.confirm_unusual_chk,
        )
        self._connect_nozzle_checks()
        self._refresh_nozzle_warnings()
        install_glossary_tooltips(self, self._locale)
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    def _build_nozzle_form(self, is_en: bool) -> QFormLayout:
        base = self._base
        orifice = float(getattr(base, "orifice_diameter_mm", 0.4)) if base else 0.4
        fil_diam = float(getattr(base, "filament_diameter_mm", 1.75)) if base else 1.75
        length = float(getattr(base, "length_mm", None) or 12.5)
        pts = list(getattr(base, "outer_profile_rz_mm", ()) or ())
        tip_r = float(pts[0][0]) if pts else orifice * 0.5 + 0.15
        cone_z = float(pts[1][1]) if len(pts) >= 2 else min(3.2, length * 0.3)
        upper_r = float(pts[-1][0]) if pts else 3.0
        tmax = float(getattr(base, "temperature_limit_c", None) or 300.0)
        self.name_edit = QLineEdit(f"{orifice:.2f} mm Custom Nozzle", self)
        self.orifice_spin = _dspin(0.08, 3.00, 0.05, orifice, 2, " mm")
        self.filament_diam_spin = _dspin(1.0, 3.5, 0.05, fil_diam, 2, " mm")
        self.length_spin = _dspin(3.0, 120.0, 0.5, length, 1, " mm")
        self.tip_r_spin = _dspin(0.10, 4.0, 0.05, tip_r, 2, " mm")
        self.cone_z_spin = _dspin(1.0, 40.0, 0.2, cone_z, 1, " mm")
        self.upper_r_spin = _dspin(1.0, 12.0, 0.2, upper_r, 1, " mm")
        self.temp_lim_spin = _dspin(200.0, 500.0, 10.0, tmax, 0, " °C")
        self.profile_table = QTableWidget(0, 2, self)
        self.profile_table.setHorizontalHeaderLabels(["R (mm)", "Z (mm)"])
        self.profile_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.profile_table.setMinimumHeight(115)
        init_pts = pts if len(pts) >= 2 else [(tip_r, 0.0), (max(tip_r, upper_r * 0.84), cone_z), (upper_r, length)]
        _fill_rz_table(self.profile_table, [(float(r), float(z)) for r, z in init_pts])
        tbl_btns = QHBoxLayout()
        add_pt = QPushButton("Add (R,Z)" if is_en else "添加轮廓点", self)
        rem_pt = QPushButton("Remove Point" if is_en else "删除末点", self)
        add_pt.clicked.connect(self._add_profile_point)
        rem_pt.clicked.connect(self._remove_profile_point)
        tbl_btns.addWidget(add_pt)
        tbl_btns.addWidget(rem_pt)
        labels = (
            ("Name:", "Orifice:", "Filament Dia.:", "Length:", "Tip Radius:", "Cone Height:", "Upper Radius:", "Max Temp:", "Profile (R, Z):")
            if is_en
            else ("喷嘴名称:", "喷孔口径:", "适配线径:", "伸出总长:", "尖端外半径:", "锥体高度:", "上部外半径:", "最高耐温:", "多点外轮廓 (R,Z):")
        )
        widgets = (
            self.name_edit,
            self.orifice_spin,
            _build_diameter_row(self, self.filament_diam_spin),
            self.length_spin,
            self.tip_r_spin,
            self.cone_z_spin,
            self.upper_r_spin,
            self.temp_lim_spin,
            self.profile_table,
        )
        form = QFormLayout()
        for lbl, w in zip(labels, widgets, strict=True):
            form.addRow(lbl, w)
        form.addRow("", tbl_btns)
        return form

    def _add_profile_point(self) -> None:
        r = self.profile_table.rowCount()
        last_z = float(self.profile_table.item(r - 1, 1).text()) if r > 0 and self.profile_table.item(r - 1, 1) else 0.0
        last_r = float(self.profile_table.item(r - 1, 0).text()) if r > 0 and self.profile_table.item(r - 1, 0) else 2.5
        self.profile_table.insertRow(r)
        self.profile_table.setItem(r, 0, QTableWidgetItem(f"{last_r:.3f}"))
        self.profile_table.setItem(r, 1, QTableWidgetItem(f"{last_z + 2.0:.3f}"))

    def _remove_profile_point(self) -> None:
        if self.profile_table.rowCount() > 2:
            self.profile_table.removeRow(self.profile_table.rowCount() - 1)

    def _nozzle_issues(self) -> tuple[PlausibilityIssue, ...]:
        return check_nozzle_plausibility(
            orifice_mm=self.orifice_spin.value(),
            length_mm=self.length_spin.value(),
            tip_radius_mm=self.tip_r_spin.value(),
            upper_radius_mm=self.upper_r_spin.value(),
        )

    def _connect_nozzle_checks(self) -> None:
        for sp in (self.orifice_spin, self.length_spin, self.tip_r_spin, self.upper_r_spin):
            sp.valueChanged.connect(self._refresh_nozzle_warnings)

    def _refresh_nozzle_warnings(self) -> None:
        _refresh_inline_plausibility(
            self.warn_label, self.confirm_unusual_chk, self._nozzle_issues(), self._is_en
        )

    def _save(self) -> None:
        name = self.name_edit.text().strip()
        issues = self._nozzle_issues()
        if not _check_inline_save_ready(
            name, self.warn_label, self.confirm_unusual_chk, issues, self._is_en
        ):
            return
        try:
            custom_pts = _read_rz_table(self.profile_table, self.orifice_spin.value())
            existing = getattr(self._base, "resource_id", None) if self._base is not None else None
            saved = save_custom_nozzle(
                name=name,
                orifice_mm=self.orifice_spin.value(),
                length_mm=max(self.length_spin.value(), custom_pts[-1][1]),
                tip_radius_mm=custom_pts[0][0],
                cone_z_mm=custom_pts[1][1],
                upper_radius_mm=custom_pts[-1][0],
                temp_limit_c=self.temp_lim_spin.value(),
                existing_id=existing,
            )
            enriched = replace(
                saved,
                filament_diameter_mm=float(self.filament_diam_spin.value()),
                length_mm=float(custom_pts[-1][1]),
                outer_profile_rz_mm=custom_pts,
            )
            UserResourceLibrary(default_user_resource_library_root()).save(enriched)
            self.saved_profile = enriched
            self.accept()
        except Exception as exc:
            _show_inline_error(self.warn_label, str(exc))


class MachinePresetDialog(QDialog):
    """Create or edit a custom 5-axis machine configuration."""

    def __init__(
        self, parent: QWidget | None, base_profile: Any | None = None, language: str = "zh"
    ) -> None:
        super().__init__(parent)
        from ..i18n_catalog import apply_i18n_to_window, normalize_language_code
        from .glossary import install_glossary_tooltips

        self._locale = normalize_language_code(language)
        self._is_en = self._locale != "zh"
        self._language = self._locale
        self._base = base_profile
        self.saved_profile: Any | None = None
        self.setWindowTitle("Custom 5-Axis Machine" if self._is_en else "自定义五轴机床参数")
        self.setMinimumWidth(420)
        self.warn_label = _make_warn_label(self)
        self.confirm_unusual_chk = _make_confirm_chk(self, self._is_en)
        _finish_dialog(
            self, self._build_machine_form(self._is_en), self._save,
            self.warn_label, self.confirm_unusual_chk,
        )
        self._connect_machine_checks()
        self._refresh_machine_warnings()
        install_glossary_tooltips(self, self._locale)
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    def _machine_form_labels(self, is_en: bool) -> tuple[str, ...]:
        if is_en:
            return (
                "Name:",
                "Architecture:",
                "Travel X:",
                "Travel Y:",
                "Travel Z:",
                "C-Table Dia.:",
                "Tilt Min (A/B):",
                "Tilt Max (A/B):",
                "C-Axis Cable:",
                "C-Table Min:",
                "C-Table Max:",
                "Max Speed:",
            )
        return (
            "机床名称:",
            "运动构型:",
            "X 行程:",
            "Y 行程:",
            "Z 行程:",
            "C 转台直径:",
            "A/B 倾斜下限:",
            "A/B 倾斜上限:",
            "C 轴导线/滑环:",
            "C 转台下限:",
            "C 转台上限:",
            "最大速度:",
        )

    def _build_machine_form(self, is_en: bool) -> QFormLayout:
        arch, tx, ty, tz, diam, t_lo, t_hi, max_vel = machine_summary_tuple(self._base)
        c_lo, c_hi = machine_c_limits_deg(self._base)
        c_unlim = c_lo is None and c_hi is None
        raw = getattr(self._base, "name", "Custom 5-Axis") if self._base else "Custom 5-Axis"
        self.name_edit = QLineEdit(_split_name(raw, is_en), self)
        self.arch_combo = QComboBox(self)
        self.arch_combo.addItem("CoreXY + AC" if is_en else "CoreXY + AC 双转台", "corexy_ac")
        self.arch_combo.addItem("i3 Gantry + AC" if is_en else "i3 龙门 + AC 双转台", "i3_ac")
        self.arch_combo.addItem("B-Head + C-Table" if is_en else "B 摆头 + C 转台", "head_table_bc")
        self.arch_combo.addItem("6-Axis AM Robot Arm" if is_en else "六轴增材制造机械臂", "robotic_arm_6axis")
        if (a_idx := self.arch_combo.findData(arch)) >= 0:
            self.arch_combo.setCurrentIndex(a_idx)
        self.tx_spin = _dspin(40.0, 2000.0, 10.0, tx, 0, " mm")
        self.ty_spin = _dspin(40.0, 2000.0, 10.0, ty, 0, " mm")
        self.tz_spin = _dspin(40.0, 2000.0, 10.0, tz, 0, " mm")
        self.diam_spin = _dspin(40.0, 1000.0, 10.0, diam, 0, " mm")
        self.tlo_spin = _dspin(-135.0, 0.0, 5.0, t_lo, 0, " °")
        self.thi_spin = _dspin(0.0, 135.0, 5.0, t_hi, 0, " °")
        self.slip_ring_chk = QCheckBox(
            "Slip-ring (unlimited continuous C)"
            if is_en
            else "配备导电滑环（C 轴无限回转，无导线限位）",
            self,
        )
        self.slip_ring_chk.setChecked(c_unlim)
        self.c_lo_spin = _dspin(-1440.0, 0.0, 15.0, -360.0 if c_lo is None else c_lo, 0, " °")
        self.c_hi_spin = _dspin(0.0, 1440.0, 15.0, 360.0 if c_hi is None else c_hi, 0, " °")
        self.c_lo_spin.setEnabled(not c_unlim)
        self.c_hi_spin.setEnabled(not c_unlim)
        self.vel_spin = _dspin(5.0, 1000.0, 10.0, max_vel, 0, " mm/s")
        widgets = (
            self.name_edit,
            self.arch_combo,
            self.tx_spin,
            self.ty_spin,
            self.tz_spin,
            self.diam_spin,
            self.tlo_spin,
            self.thi_spin,
            self.slip_ring_chk,
            self.c_lo_spin,
            self.c_hi_spin,
            self.vel_spin,
        )
        form = QFormLayout()
        for lbl, w in zip(self._machine_form_labels(is_en), widgets, strict=True):
            form.addRow(lbl, w)
        return form

    def _on_slip_ring_toggled(self, checked: bool) -> None:
        self.c_lo_spin.setEnabled(not checked)
        self.c_hi_spin.setEnabled(not checked)
        self._refresh_machine_warnings()

    def _machine_issues(self) -> tuple[PlausibilityIssue, ...]:
        unlim = self.slip_ring_chk.isChecked()
        return check_machine_plausibility(
            architecture=str(self.arch_combo.currentData() or "corexy_ac"),
            travel_x_mm=self.tx_spin.value(),
            travel_y_mm=self.ty_spin.value(),
            travel_z_mm=self.tz_spin.value(),
            table_diameter_mm=self.diam_spin.value(),
            tilt_min_deg=self.tlo_spin.value(),
            tilt_max_deg=self.thi_spin.value(),
            c_min_deg=None if unlim else self.c_lo_spin.value(),
            c_max_deg=None if unlim else self.c_hi_spin.value(),
            c_unlimited=unlim,
            max_speed_mm_s=self.vel_spin.value(),
        )

    def _connect_machine_checks(self) -> None:
        self.arch_combo.currentIndexChanged.connect(self._refresh_machine_warnings)
        self.slip_ring_chk.toggled.connect(self._on_slip_ring_toggled)
        for sp in (
            self.tx_spin,
            self.ty_spin,
            self.tz_spin,
            self.diam_spin,
            self.tlo_spin,
            self.thi_spin,
            self.c_lo_spin,
            self.c_hi_spin,
            self.vel_spin,
        ):
            sp.valueChanged.connect(self._refresh_machine_warnings)

    def _refresh_machine_warnings(self) -> None:
        _refresh_inline_plausibility(
            self.warn_label, self.confirm_unusual_chk, self._machine_issues(), self._is_en
        )

    def _save(self) -> None:
        name = self.name_edit.text().strip()
        issues = self._machine_issues()
        if not _check_inline_save_ready(
            name, self.warn_label, self.confirm_unusual_chk, issues, self._is_en
        ):
            return
        try:
            existing = getattr(self._base, "profile_id", None) if self._base is not None else None
            unlim = self.slip_ring_chk.isChecked()
            self.saved_profile = save_custom_machine(
                name=name,
                architecture=str(self.arch_combo.currentData() or "corexy_ac"),
                travel_x_mm=self.tx_spin.value(),
                travel_y_mm=self.ty_spin.value(),
                travel_z_mm=self.tz_spin.value(),
                table_diameter_mm=self.diam_spin.value(),
                tilt_min_deg=self.tlo_spin.value(),
                tilt_max_deg=self.thi_spin.value(),
                c_min_deg=None if unlim else self.c_lo_spin.value(),
                c_max_deg=None if unlim else self.c_hi_spin.value(),
                c_unlimited=unlim,
                max_speed_mm_s=self.vel_spin.value(),
                existing_id=existing,
            )
            self.accept()
        except Exception as exc:
            _show_inline_error(self.warn_label, str(exc))


__all__ = [
    "FilamentPresetDialog",
    "MachinePresetDialog",
    "NozzlePresetDialog",
    "confirm_plausibility_issues",
]
