"""Step 2 Firmware Dialect, Custom Machine CAD Dialog, Live 3D Machine Preview & G-code Preview."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..manufacturing.machine_catalog import (
    ARCHITECTURE_LABELS_EN,
    ARCHITECTURE_LABELS_ZH,
    FIRMWARE_DIALECT_KEYS,
    FIRMWARE_SPECS,
    ROTARY_PAIR_PRESETS,
    HardwareOutputConfig,
    infer_machine_architecture,
)
from ..postprocessing.firmware_post import build_sample_gcode_preview
from ..simulation.custom_machine_loader import (
    LINK_LABELS_EN,
    LINK_LABELS_ZH,
    MACHINE_LINK_SLOTS,
    inspect_step_bodies,
    load_custom_machine_meshes,
)

_GUIDE_ZH = (
    "【自定义机床模型规范】\n"
    "1. 按运动部件独立拆分（机架、滑台、A 摇篮、C 转台、打印头、喷嘴），禁止合并为单块 STL。\n"
    "2. 全部零件在零位（A=0°, C=0°）共用同一装配坐标系导出（mm，+Z 朝上，原点置于 C 转台顶面圆心）。\n"
    "3. 仅保留外包络（隐藏螺丝/皮带齿/内部转子，单件 < 2 万三角面）。\n"
    "4. 必须保留易干涉附件：风扇风道、探针、转台压板与夹具。"
)
_GUIDE_EN = (
    "[Custom Machine CAD Rules]\n"
    "1. Split by moving link (frame, gantry, A-cradle, C-table, head, nozzle) — never one merged STL.\n"
    "2. Export all links in ONE shared Home frame (A=0°, C=0°, mm, +Z up, origin at C-table top center).\n"
    "3. Keep outer envelope only (hide screws/belts/rotors; < 20k triangles per link).\n"
    "4. Keep collision-critical parts: fan ducts, probes, bed clamps, and fixtures."
)


class CustomMachineImportDialog(QDialog):
    """Dialog to import a multi-body STEP assembly or per-link STL machine models."""

    def __init__(self, parent: QWidget | None, config: HardwareOutputConfig, language: str = "en") -> None:
        super().__init__(parent)
        from ..i18n_catalog import apply_i18n_to_window, base_ui_language, normalize_language_code

        self._locale = normalize_language_code(language)
        self._language = base_ui_language(self._locale)
        self._config = config
        self._step_path = config.custom_step_path
        self._step_map = dict(config.custom_step_link_map)
        self._stl_edits: dict[str, QLineEdit] = {}
        self.result_config: HardwareOutputConfig | None = None
        is_en = self._language == "en"
        self.setWindowTitle("Import Custom 5-Axis Machine Model" if is_en else "导入自定义五轴机床模型 (STEP / STL)")
        self.resize(720, 560)
        self._build_ui(is_en)
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    def _build_ui(self, is_en: bool) -> None:
        root = QVBoxLayout(self)
        guide = QLabel(_GUIDE_EN if is_en else _GUIDE_ZH, self)
        guide.setWordWrap(True)
        guide.setStyleSheet(
            "background: #FFFCE8; border: 1px solid #C8B86A; padding: 8px; font-size: 11px; color: #2A2616;"
        )
        root.addWidget(guide)

        tabs = QTabWidget(self)
        tabs.addTab(self._build_step_tab(is_en), "Multi-Body STEP Assembly" if is_en else "多实体 STEP 装配体")
        tabs.addTab(self._build_stl_tab(is_en), "Per-Link STL Files" if is_en else "分件 STL 模型")
        root.addWidget(tabs, 1)

        foot = QHBoxLayout()
        reset_btn = QPushButton("Reset to Built-in Parametric" if is_en else "恢复内置参数化机型", self)
        reset_btn.clicked.connect(self._reset_to_builtin)
        foot.addWidget(reset_btn)
        foot.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        buttons.accepted.connect(self._commit)
        buttons.rejected.connect(self.reject)
        foot.addWidget(buttons)
        root.addLayout(foot)

    def _build_step_tab(self, is_en: bool) -> QWidget:
        w = QWidget(self)
        lay = QVBoxLayout(w)
        row = QHBoxLayout()
        self.step_edit = QLineEdit(self._step_path, w)
        self.step_edit.setPlaceholderText(".step / .stp")
        browse = QPushButton("Browse STEP..." if is_en else "选择 STEP 文件...", w)
        browse.clicked.connect(self._browse_step)
        row.addWidget(self.step_edit, 1)
        row.addWidget(browse)
        lay.addLayout(row)

        self.step_error_label = QLabel("", w)
        self.step_error_label.setWordWrap(True)
        self.step_error_label.setStyleSheet(
            "background:#FFE8E8;border:1px solid #C84B31;color:#7A2312;padding:5px;font-size:11px;"
        )
        self.step_error_label.setVisible(False)
        lay.addWidget(self.step_error_label)

        self.body_table = QTableWidget(0, 3, w)
        self.body_table.setHorizontalHeaderLabels(
            ["Body ID", "Name / Tris", "Assigned Link Slot"]
            if is_en
            else ["实体 ID", "名称 / 三角面", "绑定运动槽位"]
        )
        self.body_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        lay.addWidget(self.body_table, 1)
        if self._step_path and Path(self._step_path).exists():
            self._populate_step_table(self._step_path)
        return w

    def _build_stl_tab(self, is_en: bool) -> QWidget:
        w = QWidget(self)
        form = QFormLayout(w)
        labels = LINK_LABELS_EN if is_en else LINK_LABELS_ZH
        existing = dict(self._config.custom_stl_links)
        for slot in MACHINE_LINK_SLOTS:
            row = QHBoxLayout()
            edit = QLineEdit(existing.get(slot, ""), w)
            btn = QPushButton("Select..." if is_en else "选择...", w)
            btn.setFixedWidth(62)
            btn.clicked.connect(lambda _c=False, e=edit: self._browse_stl(e))
            clr = QPushButton("Clear" if is_en else "清除", w)
            clr.setFixedWidth(46)
            clr.clicked.connect(edit.clear)
            row.addWidget(edit, 1)
            row.addWidget(btn)
            row.addWidget(clr)
            self._stl_edits[slot] = edit
            form.addRow(labels[slot], row)
        return w

    def _browse_step(self) -> None:
        is_en = self._language == "en"
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select Multi-Body STEP Machine Assembly" if is_en else "选择多实体 STEP 机床装配体",
            "",
            "STEP Files (*.step *.stp);;All Files (*.*)",
        )
        if not chosen:
            return
        self._step_path = chosen
        self.step_edit.setText(chosen)
        self._populate_step_table(chosen)

    def _populate_step_table(self, path_str: str) -> None:
        is_en = self._language == "en"
        try:
            rows = inspect_step_bodies(path_str)
            self.step_error_label.setVisible(False)
            self.step_error_label.setText("")
        except Exception as exc:
            self.body_table.setRowCount(0)
            self.step_error_label.setText(str(exc))
            self.step_error_label.setVisible(True)
            return
        labels = LINK_LABELS_EN if is_en else LINK_LABELS_ZH
        self.body_table.setRowCount(len(rows))
        for r_idx, (body_id, name, tri_count) in enumerate(rows):
            self.body_table.setItem(r_idx, 0, QTableWidgetItem(body_id))
            self.body_table.setItem(r_idx, 1, QTableWidgetItem(f"{name} ({tri_count:,} tris)"))
            combo = QComboBox(self.body_table)
            combo.addItem("Ignore" if is_en else "忽略", "")
            for slot in MACHINE_LINK_SLOTS:
                combo.addItem(labels[slot], slot)
            mapped = self._step_map.get(body_id, "")
            pos = combo.findData(mapped)
            if pos >= 0:
                combo.setCurrentIndex(pos)
            self.body_table.setCellWidget(r_idx, 2, combo)

    def _browse_stl(self, edit: QLineEdit) -> None:
        chosen, _ = QFileDialog.getOpenFileName(self, "Select Link STL", "", "STL Files (*.stl);;All Files (*.*)")
        if chosen:
            edit.setText(chosen)

    def _reset_to_builtin(self) -> None:
        self._step_path = ""
        self._step_map = {}
        self.step_edit.clear()
        self.body_table.setRowCount(0)
        for edit in self._stl_edits.values():
            edit.clear()

    def _commit(self) -> None:
        step_pairs: list[tuple[str, str]] = []
        for r_idx in range(self.body_table.rowCount()):
            bid_item = self.body_table.item(r_idx, 0)
            combo = self.body_table.cellWidget(r_idx, 2)
            if bid_item is not None and isinstance(combo, QComboBox):
                slot = str(combo.currentData() or "")
                if slot:
                    step_pairs.append((bid_item.text(), slot))
        stl_pairs = tuple((slot, edit.text().strip()) for slot, edit in self._stl_edits.items() if edit.text().strip())
        self.result_config = replace(
            self._config,
            custom_step_path=self.step_edit.text().strip(),
            custom_step_link_map=tuple(step_pairs),
            custom_stl_links=stl_pairs,
        )
        self.accept()


class Step2MachinePreviewCard(QGroupBox):
    """Interactive 3D machine + nozzle preview card with live A/B & C pose test sliders."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("设备模型预览", parent)
        from ..opengl_viewer import OpenGLModelViewer

        self._last_sig: tuple[Any, ...] | None = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        self.viewer = OpenGLModelViewer(self)
        self.viewer.set_grid_visible(False)
        self.viewer._prusa.machine.enabled = True
        self.viewer.setMinimumWidth(260)
        lay.addWidget(self.viewer, 1)

        ctrl = QHBoxLayout()
        ctrl.setSpacing(6)
        self.tilt_label = QLabel("A 0°", self)
        self.tilt_label.setFixedWidth(40)
        self.tilt_label.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
        self.tilt_slider = QSlider(Qt.Horizontal, self)
        self.tilt_slider.setRange(-90, 90)
        self.tilt_slider.setValue(0)
        self.tilt_slider.valueChanged.connect(self._update_pose)

        self.rot_label = QLabel("C 0°", self)
        self.rot_label.setFixedWidth(44)
        self.rot_label.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
        self.rot_slider = QSlider(Qt.Horizontal, self)
        self.rot_slider.setRange(-180, 180)
        self.rot_slider.setValue(0)
        self.rot_slider.valueChanged.connect(self._update_pose)

        self.zero_btn = QPushButton("回零位", self)
        self.zero_btn.setFixedWidth(64)
        self.zero_btn.clicked.connect(self._reset_pose)
        ctrl.addWidget(self.tilt_label)
        ctrl.addWidget(self.tilt_slider, 1)
        ctrl.addWidget(self.rot_label)
        ctrl.addWidget(self.rot_slider, 1)
        ctrl.addWidget(self.zero_btn)
        lay.addLayout(ctrl)
        self._arch = "corexy_ac"

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import apply_i18n_to_window, base_ui_language, normalize_language_code

        self._locale = normalize_language_code(language)
        is_en = base_ui_language(self._locale) == "en"
        self.setTitle("Machine Preview" if is_en else "设备模型预览")
        self.zero_btn.setText("Reset 0°" if is_en else "回零位")
        self._update_labels()
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    def update_machine(
        self,
        *,
        arch: str,
        nozzle_profile: Any | None,
        pivot_arm_mm: float,
        config: HardwareOutputConfig,
        machine_profile: Any | None = None,
    ) -> None:
        self._arch = arch
        from ..manufacturing.preset_catalog import machine_c_limits_deg, machine_summary_tuple

        m_sig = machine_summary_tuple(machine_profile) if machine_profile is not None else ()
        c_sig = (
            machine_c_limits_deg(machine_profile)
            if machine_profile is not None
            else (-360.0, 360.0)
        )
        sig = (
            arch,
            getattr(machine_profile, "profile_id", ""),
            m_sig,
            c_sig,
            getattr(nozzle_profile, "resource_id", ""),
            getattr(nozzle_profile, "length_mm", None),
            getattr(nozzle_profile, "orifice_diameter_mm", None),
            getattr(nozzle_profile, "outer_profile_rz_mm", ()),
            round(pivot_arm_mm, 2),
            config.custom_step_path,
            config.custom_step_link_map,
            config.custom_stl_links,
        )
        if sig == self._last_sig:
            return
        self._last_sig = sig
        self._apply_rotary_slider_limits(m_sig, c_sig)
        custom_meshes = load_custom_machine_meshes(config)[0] if config.has_custom_cad else {}
        mach = self.viewer._prusa.machine
        mach.enabled = True
        mach.configure_for_bounds(
            ((-48.0, -48.0, 0.0), (48.0, 48.0, 62.0)),
            nozzle_profile,
            architecture=arch,
            pivot_arm_mm=pivot_arm_mm,
            custom_meshes=custom_meshes,
            machine_profile=machine_profile,
        )
        self._update_pose()
        self.frame_camera()

    def _apply_rotary_slider_limits(
        self,
        m_sig: tuple[Any, ...],
        c_sig: tuple[float | None, float | None],
    ) -> None:
        if self._arch == "robotic_arm_6axis":
            self.tilt_slider.setRange(-65, 65)
            self.tilt_slider.setToolTip("Tilt: [-65°, 65°]")
            self.rot_slider.setRange(-180, 180)
            self.rot_slider.setToolTip("Azimuth: [-180°, 180°]")
            return
        if len(m_sig) >= 7:
            t_lo, t_hi = int(round(float(m_sig[5]))), int(round(float(m_sig[6])))
        else:
            t_lo, t_hi = (-95, 95)
        self.tilt_slider.setRange(t_lo, max(t_lo + 1, t_hi))
        axis_word = "B" if self._arch == "head_table_bc" else "A"
        self.tilt_slider.setToolTip(f"{axis_word}: [{t_lo}°, {t_hi}°]")
        if c_sig[0] is None and c_sig[1] is None:
            self.rot_slider.setRange(-360, 360)
            self.rot_slider.setToolTip("C: unlimited (slip-ring)")
        else:
            c_lo = -360 if c_sig[0] is None else int(round(float(c_sig[0])))
            c_hi = 360 if c_sig[1] is None else int(round(float(c_sig[1])))
            self.rot_slider.setRange(c_lo, max(c_lo + 1, c_hi))
            self.rot_slider.setToolTip(f"C: [{c_lo}°, {c_hi}°]")

    def frame_camera(self) -> None:
        mach = self.viewer._prusa.machine
        cx, cy, cz = mach.scene_focus_center()
        self.viewer._yaw = math.radians(38.0)
        self.viewer._pitch = math.radians(50.0)
        self.viewer._view_up = np.array([0.0, 0.0, 1.0], dtype=np.float32)
        self.viewer._center = np.array([cx, cy, cz], dtype=np.float32)
        self.viewer._pan = np.array([0.0, 0.0, 0.0], dtype=np.float32)
        rad = max(mach.bounding_radius(), 80.0)
        self.viewer._radius = rad
        self.viewer._distance = rad * 2.60
        self.viewer.update()

    def _reset_pose(self) -> None:
        self.tilt_slider.setValue(0)
        self.rot_slider.setValue(0)

    def _update_labels(self) -> None:
        if self._arch == "robotic_arm_6axis":
            self.tilt_label.setText(f"Tilt {self.tilt_slider.value()}°")
            self.rot_label.setText(f"Az {self.rot_slider.value()}°")
            return
        axis_word = "B" if self._arch == "head_table_bc" else "A"
        self.tilt_label.setText(f"{axis_word} {self.tilt_slider.value()}°")
        self.rot_label.setText(f"C {self.rot_slider.value()}°")

    def _update_pose(self) -> None:
        self._update_labels()
        a_deg = float(self.tilt_slider.value())
        c_deg = float(self.rot_slider.value())
        self.viewer._prusa.machine.set_pose((0.0, 0.0, 26.0), a_deg, c_deg, alert=False)
        self.viewer.update()


class Step2FirmwareAndPreviewSection:
    """Pairs firmware controls (Step 2 form) with live 3D Machine Preview and G-code Preview cards."""

    def __init__(
        self,
        parent: QWidget,
        form: QFormLayout,
        *,
        on_change: Callable[[], None],
        active_machine_fn: Callable[[], Any | None],
        active_nozzle_fn: Callable[[], Any | None] | None = None,
        active_material_fn: Callable[[], Any | None] | None = None,
    ) -> None:
        self._parent = parent
        self._on_change = on_change
        self._active_machine_fn = active_machine_fn
        self._active_nozzle_fn = active_nozzle_fn or (lambda: None)
        self._active_material_fn = active_material_fn or (lambda: None)
        self._language = "zh"
        self._config = HardwareOutputConfig()
        self._syncing = False
        self._build_form_controls(parent, form)
        self.machine_preview_card = Step2MachinePreviewCard(parent)
        self.preview_card = self._build_preview_card(parent)

    def _build_form_controls(self, parent: QWidget, form: QFormLayout) -> None:
        self.fw_combo = QComboBox(parent)
        for key in FIRMWARE_DIALECT_KEYS:
            self.fw_combo.addItem(FIRMWARE_SPECS[key].title_zh, key)
        self.fw_combo.currentIndexChanged.connect(self._on_fw_changed)

        self.axes_combo = QComboBox(parent)
        for w1, w2 in ROTARY_PAIR_PRESETS:
            self.axes_combo.addItem(f"{w1} / {w2}", (w1, w2))
        self.axes_combo.currentIndexChanged.connect(self._emit_change)

        self.ext_combo = QComboBox(parent)
        self.ext_combo.addItem("M83 相对挤出", "relative")
        self.ext_combo.addItem("M82 绝对挤出", "absolute")
        self.ext_combo.currentIndexChanged.connect(self._emit_change)

        self.pa_spin = _spin(0.0, 1.5, 0.01, 0.04, 3)
        self.pa_spin.valueChanged.connect(self._emit_change)
        self.pivot_spin = _spin(10.0, 150.0, 1.0, 42.0, 1, " mm")
        self.pivot_spin.valueChanged.connect(self._emit_change)
        self.norm_feed_chk = QCheckBox(parent)
        self.norm_feed_chk.setChecked(True)
        self.norm_feed_chk.toggled.connect(self._emit_change)

        self.import_cad_btn = QPushButton(parent)
        self.import_cad_btn.clicked.connect(self._open_import_dialog)
        self.cad_badge = QLabel("", parent)
        self.cad_badge.setStyleSheet("font-size: 11px; color: #4E555E;")
        cad_row = QHBoxLayout()
        cad_row.addWidget(self.import_cad_btn)
        cad_row.addWidget(self.cad_badge, 1)

        self._lbl_fw = QLabel(parent)
        self._lbl_axes = QLabel(parent)
        self._lbl_ext = QLabel(parent)
        self._lbl_pa = QLabel(parent)
        self._lbl_pivot = QLabel(parent)
        self._lbl_cad = QLabel(parent)
        form.addRow(self._lbl_fw, self.fw_combo)
        form.addRow(self._lbl_axes, self.axes_combo)
        form.addRow(self._lbl_ext, self.ext_combo)
        form.addRow(self._lbl_pa, self.pa_spin)
        form.addRow(self._lbl_pivot, self.pivot_spin)
        form.addRow("", self.norm_feed_chk)
        form.addRow(self._lbl_cad, cad_row)

    def _build_preview_card(self, parent: QWidget) -> QGroupBox:
        card = QGroupBox(parent)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)
        self.arch_summary = QLabel(card)
        self.arch_summary.setWordWrap(True)
        self.arch_summary.setStyleSheet(
            "background: #EEF4F5; border: 1px solid #9CB9BF; padding: 5px 7px; font-size: 11px; color: #145562;"
        )
        self.preview_text = QPlainTextEdit(card)
        self.preview_text.setReadOnly(True)
        self.preview_text.setStyleSheet(
            "font-family: Consolas, monospace; font-size: 11px; background: #1E242B; color: #E4ECF2; border: 1px solid #5B6672;"
        )
        lay.addWidget(self.arch_summary)
        lay.addWidget(self.preview_text, 1)
        return card

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import base_ui_language, normalize_language_code

        self._locale = normalize_language_code(language)
        self._language = base_ui_language(self._locale)
        is_en = self._language == "en"
        self._syncing = True
        for i, key in enumerate(FIRMWARE_DIALECT_KEYS):
            spec = FIRMWARE_SPECS[key]
            self.fw_combo.setItemText(i, spec.title_en if is_en else spec.title_zh)
        self.ext_combo.setItemText(0, "M83 Relative E" if is_en else "M83 相对挤出")
        self.ext_combo.setItemText(1, "M82 Absolute E" if is_en else "M82 绝对挤出")
        self._syncing = False
        labels_en = ("Firmware:", "Rotary Axes:", "Extrusion:", "PA / LA:", "Pivot Arm:", "3D Machine CAD:")
        labels_zh = ("固件后处理器:", "旋转轴字母:", "挤出模式:", "压力 / 线性提前:", "摆头枢轴臂长:", "机床 3D 模型:")
        for lbl, txt in zip((self._lbl_fw, self._lbl_axes, self._lbl_ext, self._lbl_pa, self._lbl_pivot, self._lbl_cad), labels_en if is_en else labels_zh, strict=True):
            lbl.setText(txt)
        self.norm_feed_chk.setText("Normalize 5-axis feedrate F" if is_en else "五轴联动进给 F 等效折算")
        self.import_cad_btn.setText("Import STEP / STL..." if is_en else "导入 STEP/STL...")
        self.preview_card.setTitle("G-code Preview" if is_en else "G-code 预览")
        self.machine_preview_card.set_language(self._language)
        self.refresh_preview()

    def load_config(self, config: HardwareOutputConfig) -> None:
        self._config = config
        self._syncing = True
        idx = self.fw_combo.findData(config.firmware_key)
        if idx >= 0:
            self.fw_combo.setCurrentIndex(idx)
        pair_idx = self.axes_combo.findData((config.rotary_word_1, config.rotary_word_2))
        if pair_idx >= 0:
            self.axes_combo.setCurrentIndex(pair_idx)
        e_idx = self.ext_combo.findData(config.extrusion_mode)
        if e_idx >= 0:
            self.ext_combo.setCurrentIndex(e_idx)
        self.pa_spin.setValue(config.pressure_advance)
        self.pivot_spin.setValue(config.head_pivot_arm_mm)
        self.norm_feed_chk.setChecked(config.normalize_5axis_feedrate)
        self._syncing = False
        self.refresh_preview()

    def set_temperatures(self, nozzle_temp_c: float, bed_temp_c: float) -> None:
        self._config = replace(self._config, nozzle_temp_c=float(nozzle_temp_c), bed_temp_c=float(bed_temp_c))
        self.refresh_preview()

    def current_config(self) -> HardwareOutputConfig:
        pair = self.axes_combo.currentData() or ("A", "C")
        return replace(
            self._config,
            firmware_key=str(self.fw_combo.currentData() or "klipper_5axis"),
            rotary_word_1=str(pair[0]),
            rotary_word_2=str(pair[1]),
            extrusion_mode=str(self.ext_combo.currentData() or "relative"),
            pressure_advance=float(self.pa_spin.value()),
            head_pivot_arm_mm=float(self.pivot_spin.value()),
            normalize_5axis_feedrate=bool(self.norm_feed_chk.isChecked()),
        )

    def _on_fw_changed(self) -> None:
        if self._syncing:
            return
        key = str(self.fw_combo.currentData() or "klipper_5axis")
        spec = FIRMWARE_SPECS[key]
        self._syncing = True
        e_idx = self.ext_combo.findData(spec.default_extrusion_mode)
        if e_idx >= 0:
            self.ext_combo.setCurrentIndex(e_idx)
        self.pa_spin.setValue(spec.default_pa_value)
        self._syncing = False
        self._emit_change()

    def _open_import_dialog(self) -> None:
        dlg = CustomMachineImportDialog(
            self._parent, self.current_config(), getattr(self, "_locale", self._language)
        )
        if dlg.exec_() == QDialog.Accepted and dlg.result_config is not None:
            self._config = dlg.result_config
            self.refresh_preview()
            self._on_change()

    def _emit_change(self) -> None:
        if self._syncing:
            return
        self._config = self.current_config()
        self.refresh_preview()
        self._on_change()

    def refresh_preview(self) -> None:
        is_en = self._language == "en"
        cfg = self.current_config()
        machine = self._active_machine_fn()
        nozzle = self._active_nozzle_fn()
        material = self._active_material_fn()
        arch = infer_machine_architecture(machine, cfg)
        self.pivot_spin.setEnabled(arch == "head_table_bc")
        arch_label = (ARCHITECTURE_LABELS_EN if is_en else ARCHITECTURE_LABELS_ZH).get(arch, arch)
        fw_spec = FIRMWARE_SPECS[cfg.firmware_key]
        fw_label = fw_spec.title_en if is_en else fw_spec.title_zh
        cad_text = (
            (f"Custom ({cfg.custom_link_count})" if is_en else f"自定义（{cfg.custom_link_count} 部件）")
            if cfg.has_custom_cad
            else ("Parametric" if is_en else "内置模型")
        )
        self.cad_badge.setText(cad_text)
        mat_tag = f" · {getattr(material, 'material', '')} {cfg.nozzle_temp_c:.0f}/{cfg.bed_temp_c:.0f}°C" if material else f" · {cfg.nozzle_temp_c:.0f}/{cfg.bed_temp_c:.0f}°C"
        self.arch_summary.setText(f"{arch_label} · {fw_label}{mat_tag}")
        self.preview_text.setPlainText(build_sample_gcode_preview(machine, cfg))
        self.machine_preview_card.update_machine(
            arch=arch,
            nozzle_profile=nozzle,
            pivot_arm_mm=cfg.head_pivot_arm_mm,
            config=cfg,
            machine_profile=machine,
        )


def _spin(lo: float, hi: float, step: float, val: float, dec: int, suffix: str = "") -> QDoubleSpinBox:
    s = QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setSingleStep(step)
    s.setDecimals(dec)
    s.setValue(val)
    if suffix:
        s.setSuffix(suffix)
    return s


__all__ = ["CustomMachineImportDialog", "Step2FirmwareAndPreviewSection", "Step2MachinePreviewCard"]
