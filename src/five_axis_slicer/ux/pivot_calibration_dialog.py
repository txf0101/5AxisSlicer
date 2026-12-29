"""4-point (to 8-point) rotary pivot eccentricity calibration dialog for Step 2."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace

import numpy as np
from PyQt5.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..manufacturing.library import UserResourceLibrary, default_user_resource_library_root
from ..manufacturing.machine import MachineProfile
from ..manufacturing.pivot_calibration import (
    PivotCalibrationResult,
    PivotProbeSample,
    apply_pivot_calibration_to_machine,
    solve_pivot_eccentricity_from_probes,
)

_MIN_ROWS = 4
_MAX_ROWS = 8
_EXAMPLE_ANGLES: tuple[tuple[float, float], ...] = (
    (0.0, 0.0),
    (0.0, 90.0),
    (0.0, 180.0),
    (0.0, 270.0),
    (30.0, 0.0),
    (-30.0, 90.0),
)
_EXAMPLE_PIN_MM: tuple[float, float, float] = (35.0, 0.0, 25.0)


def _rodrigues(axis: Sequence[float], deg: float) -> np.ndarray:
    vec = np.asarray(axis, dtype=np.float64)
    norm = float(np.linalg.norm(vec))
    if norm <= 1.0e-12:
        return np.eye(3, dtype=np.float64)
    u = vec / norm
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    x, y, z = float(u[0]), float(u[1]), float(u[2])
    skew = np.array([[0.0, -z, y], [z, 0.0, -x], [-y, x, 0.0]], dtype=np.float64)
    return c * np.eye(3, dtype=np.float64) + s * skew + (1.0 - c) * np.outer(u, u)


def extract_workpiece_rotary_axes(
    profile: MachineProfile | None,
) -> tuple[tuple[str, tuple[float, float, float]], ...]:
    """Extract workpiece rotary ``(joint_id, axis_direction)`` pairs from *profile*."""
    if profile is not None:
        axes: list[tuple[str, tuple[float, float, float]]] = [
            (
                j.joint_id,
                (
                    float(j.axis_direction[0]),
                    float(j.axis_direction[1]),
                    float(j.axis_direction[2]),
                ),
            )
            for j in profile.joints
            if j.joint_type == "rotary" and j.motion_side == "workpiece"
        ]
        if len(axes) >= 2:
            return (axes[0], axes[1])
        if len(axes) == 1:
            return (axes[0], ("C", (0.0, 0.0, 1.0)))
    return (("A", (1.0, 0.0, 0.0)), ("C", (0.0, 0.0, 1.0)))


def make_example_probe_rows(
    rotary_axes: Sequence[tuple[str, tuple[float, float, float]]],
    pin_mm: tuple[float, float, float] = _EXAMPLE_PIN_MM,
) -> list[tuple[float, float, float, float, float]]:
    """Build 6 clean example ``(tilt_deg, c_deg, X, Y, Z)`` rows for *rotary_axes*."""
    pin = np.asarray(pin_mm, dtype=np.float64)
    rows: list[tuple[float, float, float, float, float]] = []
    for a_deg, c_deg in _EXAMPLE_ANGLES:
        rot = np.eye(3, dtype=np.float64)
        for idx, (_jid, axis_dir) in enumerate(rotary_axes):
            deg = a_deg if idx == 0 else c_deg
            rot = rot @ _rodrigues(axis_dir, deg)
        xyz = rot @ pin
        rows.append((a_deg, c_deg, round(float(xyz[0]), 3), round(float(xyz[1]), 3), round(float(xyz[2]), 3)))
    return rows


def compute_pivot_calibration_from_rows(
    rows: Sequence[Sequence[float]],
    rotary_axes: Sequence[tuple[str, tuple[float, float, float]]],
) -> PivotCalibrationResult:
    """Solve pivot offset from ``(tilt_deg, c_deg, X, Y, Z)`` table rows."""
    axis_0 = rotary_axes[0][0]
    axis_1 = rotary_axes[1][0] if len(rotary_axes) > 1 else axis_0
    probes: list[PivotProbeSample] = []
    for row in rows:
        if len(row) != 5:
            raise ValueError("Each probe row must have 5 numeric values: (tilt, C, X, Y, Z).")
        angles = {axis_0: float(row[0]), axis_1: float(row[1])}
        probes.append(
            PivotProbeSample(
                machine_xyz_mm=(float(row[2]), float(row[3]), float(row[4])),
                rotary_angles_deg=angles,
            )
        )
    return solve_pivot_eccentricity_from_probes(probes, rotary_axes)


def save_calibrated_machine_profile(
    base_profile: MachineProfile,
    result: PivotCalibrationResult,
    new_name: str,
) -> MachineProfile:
    """Clone *base_profile* with calibrated pivot offset and save into user library."""
    calibrated = apply_pivot_calibration_to_machine(base_profile, result)
    base_slug = "".join(ch if ch.isalnum() else "_" for ch in new_name.lower()).strip("_") or "calibrated"
    profile_id = f"user.machine.{base_slug}"
    if profile_id == base_profile.profile_id and base_profile.profile_id.startswith("user.machine."):
        saved = replace(calibrated, name=new_name.strip() or base_profile.name, reference_only=False)
    else:
        saved = replace(
            calibrated,
            profile_id=profile_id,
            name=new_name.strip() or f"{base_profile.name} (Calibrated)",
            reference_only=False,
            source_uri=f"user://machine/{base_slug}",
        )
    UserResourceLibrary(default_user_resource_library_root()).save(saved)
    return saved


def _format_calibration_result(res: PivotCalibrationResult, is_en: bool) -> str:
    dx, dy, dz = res.pivot_offset_mm
    px, py, pz = res.pin_local_mm
    if is_en:
        return (
            f"Solved ({res.sample_count} probes) | "
            f"Offset (δx, δy, δz) = ({dx:+.3f}, {dy:+.3f}, {dz:+.3f}) mm | "
            f"Pin = ({px:.3f}, {py:.3f}, {pz:.3f}) mm | "
            f"RMS = {res.rms_error_mm:.4f} mm | Max = {res.max_error_mm:.4f} mm"
        )
    return (
        f"解算完成（{res.sample_count} 点）｜"
        f"偏心误差 (δx, δy, δz) = ({dx:+.3f}, {dy:+.3f}, {dz:+.3f}) mm｜"
        f"标定针 = ({px:.3f}, {py:.3f}, {pz:.3f}) mm｜"
        f"RMS = {res.rms_error_mm:.4f} mm｜Max = {res.max_error_mm:.4f} mm"
    )


class PivotCalibrationDialog(QDialog):
    """Interactive 4–8 point pin-tip touch-off rotary pivot calibration dialog."""

    def __init__(
        self,
        parent: QWidget | None,
        machine_profile: MachineProfile | None,
        language: str = "zh",
    ) -> None:
        super().__init__(parent)
        from ..i18n_catalog import apply_i18n_to_window, base_ui_language, normalize_language_code

        self._locale = normalize_language_code(language)
        self._language = base_ui_language(self._locale)
        self._is_en = self._language == "en"
        self._machine = machine_profile
        self._rotary_axes = extract_workpiece_rotary_axes(machine_profile)
        self.last_result: PivotCalibrationResult | None = None
        self.saved_profile: MachineProfile | None = None

        self.setWindowTitle(
            "4-Point Rotary Pivot Calibration" if self._is_en else "旋转中心四点标定"
        )
        self.resize(640, 440)
        self._build_ui()
        self._load_example_rows()
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    def _build_ui(self) -> None:
        is_en = self._is_en
        root = QVBoxLayout(self)
        hint = QLabel(
            (
                "Enter 4–8 probe touch-off machine coordinates (X, Y, Z mm) on a fixed platter pin "
                "at distinct rotary angles on BOTH axes."
                if is_en
                else "在转台固定标定针上于不同双轴角度触碰读取 4–8 组机床坐标 (X, Y, Z mm)，"
                "需同时包含倾转轴与 C 轴的角度变化。"
            ),
            self,
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        ax0, ax1 = self._rotary_axes[0][0], self._rotary_axes[1][0]
        self.table = QTableWidget(0, 5, self)
        self.table.setHorizontalHeaderLabels(
            [f"{ax0} (°)", f"{ax1} (°)", "X (mm)", "Y (mm)", "Z (mm)"]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        root.addWidget(self.table, 1)

        root.addLayout(self._build_table_buttons(is_en))
        root.addLayout(self._build_name_row(is_en))

        self.result_label = QLabel("", self)
        self.result_label.setWordWrap(True)
        self.result_label.setStyleSheet(
            "background:#F4F6F8;border:1px solid #B8BDC4;padding:6px;font-family:Consolas,monospace;font-size:11px;"
        )
        root.addWidget(self.result_label)

        buttons = QDialogButtonBox(self)
        self.apply_save_btn = QPushButton(
            "Apply & Save Machine" if is_en else "应用并保存为新机型", self
        )
        self.apply_save_btn.setObjectName("primaryButton")
        self.apply_save_btn.clicked.connect(self._apply_and_save)
        buttons.addButton(self.apply_save_btn, QDialogButtonBox.AcceptRole)
        buttons.addButton(QDialogButtonBox.Cancel)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _build_table_buttons(self, is_en: bool) -> QHBoxLayout:
        row = QHBoxLayout()
        self.add_row_btn = QPushButton("Add Point" if is_en else "添加测点", self)
        self.add_row_btn.clicked.connect(self._add_row)
        self.remove_row_btn = QPushButton("Remove Point" if is_en else "删除末行", self)
        self.remove_row_btn.clicked.connect(self._remove_row)
        self.reset_example_btn = QPushButton("Load Example" if is_en else "恢复示例", self)
        self.reset_example_btn.clicked.connect(self._load_example_rows)
        self.solve_btn = QPushButton("Solve Pivot Offset" if is_en else "解算旋转中心", self)
        self.solve_btn.clicked.connect(self.solve)
        for btn in (self.add_row_btn, self.remove_row_btn, self.reset_example_btn):
            row.addWidget(btn)
        row.addStretch(1)
        row.addWidget(self.solve_btn)
        return row

    def _build_name_row(self, is_en: bool) -> QHBoxLayout:
        row = QHBoxLayout()
        lbl = QLabel("New Machine Name:" if is_en else "新机型名称:", self)
        base_name = getattr(self._machine, "name", "5-Axis Machine") if self._machine else "5-Axis Machine"
        short_name = base_name.split(" / ", 1)[1 if is_en else 0].strip() if " / " in base_name else base_name
        suffix = " (Calibrated)" if is_en else "（已标定）"
        self.machine_name_edit = QLineEdit(f"{short_name}{suffix}", self)
        row.addWidget(lbl)
        row.addWidget(self.machine_name_edit, 1)
        return row

    def _load_example_rows(self) -> None:
        examples = make_example_probe_rows(self._rotary_axes)
        self.table.setRowCount(len(examples))
        for r_idx, vals in enumerate(examples):
            for c_idx, val in enumerate(vals):
                self.table.setItem(r_idx, c_idx, QTableWidgetItem(f"{val:.3f}"))
        self.result_label.setText(
            "Example data loaded. Click [Solve Pivot Offset] to verify."
            if self._is_en
            else "已填入示例角度与参考坐标，点击【解算旋转中心】查看结果。"
        )
        self.last_result = None

    def _add_row(self) -> None:
        if self.table.rowCount() >= _MAX_ROWS:
            return
        r = self.table.rowCount()
        self.table.insertRow(r)
        for c_idx in range(5):
            self.table.setItem(r, c_idx, QTableWidgetItem("0.000"))

    def _remove_row(self) -> None:
        if self.table.rowCount() <= _MIN_ROWS:
            return
        self.table.removeRow(self.table.rowCount() - 1)

    def read_probe_rows(self) -> list[tuple[float, float, float, float, float]]:
        rows: list[tuple[float, float, float, float, float]] = []
        for r_idx in range(self.table.rowCount()):
            vals: list[float] = []
            for c_idx in range(5):
                item = self.table.item(r_idx, c_idx)
                text = "" if item is None else item.text().strip()
                vals.append(float(text))
            rows.append((vals[0], vals[1], vals[2], vals[3], vals[4]))
        return rows

    def solve(self) -> PivotCalibrationResult | None:
        try:
            rows = self.read_probe_rows()
            res = compute_pivot_calibration_from_rows(rows, self._rotary_axes)
        except Exception as exc:
            self.last_result = None
            self.result_label.setStyleSheet(
                "background:#FFE8E8;border:1px solid #C84B31;color:#7A2312;padding:6px;font-size:11px;"
            )
            self.result_label.setText(str(exc))
            return None
        self.last_result = res
        self.result_label.setStyleSheet(
            "background:#EAF8F3;border:1px solid #1C7383;color:#11363E;padding:6px;"
            "font-family:Consolas,monospace;font-size:11px;"
        )
        self.result_label.setText(_format_calibration_result(res, self._is_en))
        return res

    def _apply_and_save(self) -> None:
        if self._machine is None:
            self.result_label.setText(
                "No active machine profile selected." if self._is_en else "当前未选中有效机型。"
            )
            return
        res = self.last_result or self.solve()
        if res is None:
            return
        try:
            self.saved_profile = save_calibrated_machine_profile(
                self._machine,
                res,
                self.machine_name_edit.text().strip(),
            )
            self.accept()
        except Exception as exc:
            self.result_label.setStyleSheet(
                "background:#FFE8E8;border:1px solid #C84B31;color:#7A2312;padding:6px;font-size:11px;"
            )
            self.result_label.setText(str(exc))


__all__ = [
    "PivotCalibrationDialog",
    "compute_pivot_calibration_from_rows",
    "extract_workpiece_rotary_axes",
    "make_example_probe_rows",
    "save_calibrated_machine_profile",
]
