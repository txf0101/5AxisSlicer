"""PrusaSlicer / Bambu Studio style floating Slicing Result HUD for OpenGLModelViewer.

Styled in 5AxisSclicer's cool monochrome Win2000 + cerulean (#1C7383) design language:
- Collapsible top-right viewport overlay
- Color Scheme selector (Line Type / Speed / Layer Height / Line Width / Flow / Filament)
- Live Turbo colorbar legend for scalar schemes
- Per-role & special-move (travel/retract/prime/wipe/seam) table with time, %, filament & 0-ms GPU toggle
- Summary totals and live 0-ms GPU layer-cap slider
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtGui import QColor, QLinearGradient, QPainter, QPaintEvent, QPen
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..gcode_preview import ROLE_COLORS, ROLE_LABELS_EN, ROLE_LABELS_ZH
from ..opengl_prusaslicer import (
    COLOR_SCHEME_KEYS,
    SECTION_CUT_KEYS,
    SPECIAL_COLORS,
    SlicingPathStats,
)

_CUT_LABELS_ZH: dict[str, str] = {
    "z_plane": "Z 平面剖切（默认）",
    "x_plane": "X 平面剖切",
    "y_plane": "Y 平面剖切",
    "cyl_r": "圆柱极坐标（R 径向）",
    "cyl_theta": "圆柱极坐标（θ 扇区）",
    "sphere_rho": "球坐标（ρ 球壳）",
    "layer_seq": "沉积层序（五轴生长）",
}
_CUT_LABELS_EN: dict[str, str] = {
    "z_plane": "Z-Plane Cut (Default)",
    "x_plane": "X-Plane Cut",
    "y_plane": "Y-Plane Cut",
    "cyl_r": "Cylindrical Polar (R)",
    "cyl_theta": "Cylindrical Polar (θ)",
    "sphere_rho": "Spherical Shell (ρ)",
    "layer_seq": "Deposition Order (5-Axis)",
}

_SCHEME_LABELS_ZH: dict[str, str] = {
    "role": "走线类型",
    "speed": "速度 (mm/s)",
    "height": "层高 (mm)",
    "width": "线宽 (mm)",
    "flow": "流量 (mm³/s)",
    "filament": "耗材",
}
_SCHEME_LABELS_EN: dict[str, str] = {
    "role": "Line Type",
    "speed": "Speed (mm/s)",
    "height": "Layer Height (mm)",
    "width": "Line Width (mm)",
    "flow": "Flow (mm³/s)",
    "filament": "Filament",
}
_SPECIAL_LABELS_ZH: dict[str, str] = {
    "travel": "空驶",
    "retract": "回抽",
    "prime": "装填回抽",
    "wipe": "擦拭",
    "seam": "缝",
}
_SPECIAL_LABELS_EN: dict[str, str] = {
    "travel": "Travel",
    "retract": "Retract",
    "prime": "Unretract",
    "wipe": "Wipe",
    "seam": "Seam",
}
_SCALAR_UNITS: dict[str, str] = {
    "speed": "mm/s",
    "height": "mm",
    "width": "mm",
    "flow": "mm³/s",
}
_ROLE_ORDER: tuple[str, ...] = (
    "external_perimeter",
    "perimeter",
    "overhang_perimeter",
    "internal_infill",
    "solid_infill",
    "top_solid_infill",
    "bridge_infill",
    "gap_fill",
    "skirt_brim",
    "support_material",
    "support_interface",
    "wipe_tower",
    "custom",
    "unknown",
)


def format_duration_compact(seconds: float) -> str:
    """Format seconds concisely like Bambu Studio (e.g. '<1s', '47s', '3m26s', '1h12m')."""
    if seconds <= 0.0:
        return "0s"
    if seconds < 1.0:
        return "<1s"
    total = int(round(seconds))
    hrs, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}h{mins:02d}m"
    if mins > 0:
        return f"{mins}m{secs:02d}s"
    return f"{secs}s"


def _rgb_css(rgb: tuple[float, ...]) -> str:
    r = max(0, min(255, int(round(rgb[0] * 255.0))))
    g = max(0, min(255, int(round(rgb[1] * 255.0))))
    b = max(0, min(255, int(round(rgb[2] * 255.0))))
    return f"rgb({r},{g},{b})"


class _ScalarColorbar(QWidget):
    """Compact horizontal PrusaSlicer Turbo gradient bar with min/max labels."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._min_text = "0.0"
        self._max_text = "60.0"
        self.setFixedHeight(26)

    def set_range(self, lo: float, hi: float, unit: str) -> None:
        self._min_text = f"{lo:.2f} {unit}"
        self._max_text = f"{hi:.2f} {unit}"
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        w = self.width()
        bar_rect = (0, 2, max(1, w - 1), 8)
        grad = QLinearGradient(0.0, 0.0, float(w), 0.0)
        grad.setColorAt(0.00, QColor(31, 71, 204))
        grad.setColorAt(0.25, QColor(23, 168, 199))
        grad.setColorAt(0.50, QColor(41, 199, 89))
        grad.setColorAt(0.75, QColor(245, 196, 33))
        grad.setColorAt(1.00, QColor(230, 46, 36))
        painter.fillRect(*bar_rect, grad)
        painter.setPen(QPen(QColor("#7C828A"), 1))
        painter.drawRect(*bar_rect)
        painter.setPen(QColor("#363C44"))
        font = painter.font()
        font.setPointSize(8)
        painter.setFont(font)
        painter.drawText(0, 22, self._min_text)
        max_w = painter.fontMetrics().horizontalAdvance(self._max_text)
        painter.drawText(max(0, w - max_w), 22, self._max_text)


class _RowToggleFilter(QObject):
    """Toggle a checkbox when clicking anywhere on its row labels/container."""

    def __init__(self, target: QCheckBox, parent: QObject | None = None) -> None:
        super().__init__(parent or target)
        self._target = target

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.MouseButtonPress and getattr(event, "button", lambda: None)() == Qt.LeftButton:
            self._target.toggle()
            return True
        return super().eventFilter(obj, event)


class _HeaderToggleFilter(QObject):
    """Toggle all extrusion roles on/off when clicking the Show header cell."""

    def __init__(self, callback: Callable[[], None], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._callback = callback

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.MouseButtonPress and getattr(event, "button", lambda: None)() == Qt.LeftButton:
            self._callback()
            return True
        return super().eventFilter(obj, event)


class SlicingResultHUD(QFrame):
    """Floating top-right PrusaSlicer-style legend, color scheme & visibility HUD."""

    def __init__(
        self,
        parent: QWidget,
        *,
        on_color_scheme: Callable[[str], None],
        on_role_toggled: Callable[[str, bool], None],
        on_special_toggled: Callable[[str, bool], None],
        on_layer_max_changed: Callable[[int], None],
        on_section_cut_changed: Callable[[str, float], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("slicingResultHud")
        self._on_color_scheme = on_color_scheme
        self._on_role_toggled = on_role_toggled
        self._on_special_toggled = on_special_toggled
        self._on_layer_max_changed = on_layer_max_changed
        self._on_section_cut_changed = on_section_cut_changed
        self._language = "zh"
        self._collapsed = False
        self._stats: SlicingPathStats | None = None
        self._role_checks: dict[str, QCheckBox] = {}
        self._special_checks: dict[str, QCheckBox] = {}
        self._syncing = False

        self.setFixedWidth(292)
        self.setStyleSheet(
            "QFrame#slicingResultHud {"
            "  background-color: rgba(247, 248, 250, 245);"
            "  border-top: 2px solid #FFFFFF;"
            "  border-left: 2px solid #FFFFFF;"
            "  border-right: 2px solid #4A5058;"
            "  border-bottom: 2px solid #4A5058;"
            "}"
            "QFrame#slicingResultHud QLabel { background: transparent; color: #111418; font-size: 11px; }"
            "QFrame#slicingResultHud QComboBox {"
            "  background-color: #FFFFFF; color: #111418; font-size: 11px;"
            "  border: 1px solid #8A919A; padding: 1px 6px;"
            "}"
            "QFrame#slicingResultHud QCheckBox { spacing: 0px; padding: 0px; }"
            "QFrame#slicingResultHud QCheckBox::indicator {"
            "  width: 13px; height: 13px; border: 1px solid #68707A; background-color: #FFFFFF;"
            "}"
            "QFrame#slicingResultHud QCheckBox::indicator:checked {"
            "  background-color: #1C7383; border: 1px solid #0E3E47;"
            "}"
        )
        self._build_ui()
        self.hide()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())

        self._body = QWidget(self)
        body_lay = QVBoxLayout(self._body)
        body_lay.setContentsMargins(8, 6, 8, 8)
        body_lay.setSpacing(6)
        body_lay.addLayout(self._build_controls())

        self._colorbar = _ScalarColorbar(self._body)
        self._colorbar.hide()
        body_lay.addWidget(self._colorbar)

        self._scroll = QScrollArea(self._body)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setMaximumHeight(230)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; border: 0; }")
        self._table_host = QWidget()
        self._table_host.setStyleSheet("background: transparent;")
        self._table_grid = QGridLayout(self._table_host)
        self._table_grid.setContentsMargins(0, 0, 2, 0)
        self._table_grid.setHorizontalSpacing(5)
        self._table_grid.setVerticalSpacing(2)
        self._scroll.setWidget(self._table_host)
        body_lay.addWidget(self._scroll)

        body_lay.addWidget(self._build_summary_panel())
        body_lay.addWidget(self._build_layer_bar())
        root.addWidget(self._body)

    def _build_header(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("hudHeader")
        bar.setFixedHeight(26)
        bar.setStyleSheet(
            "QFrame#hudHeader { background-color: #ECEEF1; border-bottom: 1px solid #C2C7CE; }"
        )
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(8, 0, 4, 0)
        lay.setSpacing(4)
        self.title_label = QLabel("切片结果", bar)
        self.title_label.setStyleSheet("font-weight: 700; color: #111418; font-size: 12px;")

        self.collapse_btn = QPushButton("▲", bar)
        self.collapse_btn.setFixedSize(22, 20)
        self.collapse_btn.setStyleSheet(
            "QPushButton { font-size: 10px; padding: 0px; background-color: #F4F5F7; color: #22262C; border: 1px solid #7C848E; }"
        )
        self.collapse_btn.clicked.connect(self._toggle_collapse)

        lay.addWidget(self.title_label)
        lay.addStretch(1)
        lay.addWidget(self.collapse_btn)
        return bar

    def _build_controls(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.scheme_label = QLabel("颜色方案", self._body)
        self.scheme_label.setStyleSheet("font-weight: 600; color: #363C44;")
        self.scheme_combo = QComboBox(self._body)
        self.scheme_combo.setFixedHeight(24)
        for key in COLOR_SCHEME_KEYS:
            self.scheme_combo.addItem(_SCHEME_LABELS_ZH[key], key)
        self.scheme_combo.currentIndexChanged.connect(self._handle_scheme_changed)
        row.addWidget(self.scheme_label, 0)
        row.addWidget(self.scheme_combo, 1)
        return row

    def _build_summary_panel(self) -> QFrame:
        panel = QFrame(self._body)
        panel.setObjectName("hudSummary")
        panel.setStyleSheet(
            "QFrame#hudSummary { background-color: #EEF0F3; border-top: 1px solid #C2C7CE; padding: 4px; }"
        )
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)
        self.summary_fil_label = QLabel("", panel)
        self.summary_fil_label.setStyleSheet("font-family: Consolas, monospace; font-size: 11px; font-weight: 600;")
        self.summary_time_label = QLabel("", panel)
        self.summary_time_label.setStyleSheet("font-family: Consolas, monospace; font-size: 11px; color: #145562; font-weight: 700;")
        lay.addWidget(self.summary_fil_label)
        lay.addWidget(self.summary_time_label)
        return panel

    def _build_layer_bar(self) -> QWidget:
        wrap = QWidget(self._body)
        outer = QVBoxLayout(wrap)
        outer.setContentsMargins(0, 2, 0, 0)
        outer.setSpacing(4)

        cut_row = QHBoxLayout()
        cut_row.setContentsMargins(0, 0, 0, 0)
        cut_row.setSpacing(6)
        self.cut_mode_label = QLabel("剖面方式", wrap)
        self.cut_mode_label.setStyleSheet("font-weight: 600; color: #363C44;")
        self.cut_mode_combo = QComboBox(wrap)
        self.cut_mode_combo.setFixedHeight(22)
        for key in SECTION_CUT_KEYS:
            self.cut_mode_combo.addItem(_CUT_LABELS_ZH[key], key)
        self.cut_mode_combo.currentIndexChanged.connect(self._handle_cut_mode_changed)
        cut_row.addWidget(self.cut_mode_label, 0)
        cut_row.addWidget(self.cut_mode_combo, 1)
        outer.addLayout(cut_row)

        lay = QHBoxLayout()
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.layer_prefix_label = QLabel("剖切", wrap)
        self.layer_slider = QSlider(Qt.Horizontal, wrap)
        self.layer_slider.setMinimum(0)
        self.layer_slider.setMaximum(0)
        self.layer_slider.valueChanged.connect(self._handle_layer_changed)
        self.layer_value_label = QLabel("0/0", wrap)
        self.layer_value_label.setStyleSheet("font-family: Consolas, monospace; font-size: 10px;")
        lay.addWidget(self.layer_prefix_label, 0)
        lay.addWidget(self.layer_slider, 1)
        lay.addWidget(self.layer_value_label, 0)
        outer.addLayout(lay)
        self._layer_bar = wrap
        return wrap

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import apply_i18n_to_window, base_ui_language, normalize_language_code
        from .glossary import install_glossary_tooltips

        self._locale = normalize_language_code(language)
        self._language = base_ui_language(self._locale)
        is_en = self._language == "en"
        self.title_label.setText("Slicing Result" if is_en else "切片结果")
        self.scheme_label.setText("Color Scheme" if is_en else "颜色方案")
        self.cut_mode_label.setText("Section Cut" if is_en else "剖面方式")
        self.layer_prefix_label.setText("Cut" if is_en else "剖切")
        labels = _SCHEME_LABELS_EN if is_en else _SCHEME_LABELS_ZH
        cut_labels = _CUT_LABELS_EN if is_en else _CUT_LABELS_ZH
        self._syncing = True
        for i, key in enumerate(COLOR_SCHEME_KEYS):
            self.scheme_combo.setItemText(i, labels[key])
        for i, key in enumerate(SECTION_CUT_KEYS):
            self.cut_mode_combo.setItemText(i, cut_labels[key])
        self._syncing = False
        if self._stats is not None:
            self._rebuild_rows()
        install_glossary_tooltips(self, self._locale)
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    def set_stats(
        self,
        stats: SlicingPathStats,
        *,
        visible_roles: set[str],
        special_visible: dict[str, bool],
        solid_mode: bool,
        layer_max_current: int,
    ) -> None:
        del solid_mode
        self._stats = stats
        self._syncing = True
        self._visible_roles_snapshot = set(visible_roles)
        self._special_snapshot = dict(special_visible)
        self.cut_mode_combo.setCurrentIndex(0)
        self.layer_slider.setRange(0, 1000)
        self.layer_slider.setValue(1000)
        self._layer_bar.setVisible(True)
        self._update_layer_label(self.layer_slider.value())
        self._rebuild_rows()
        self._update_colorbar()
        self._syncing = False
        self.adjustSize()
        self.reposition()
        loc = getattr(self, "_locale", self._language)
        if loc not in {"zh", "en"}:
            from ..i18n_catalog import apply_i18n_to_window

            apply_i18n_to_window(self, loc)

    def sync_solid_mode(self, _solid_mode: bool) -> None:
        return

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.adjustSize()
        x = max(8, parent.width() - self.width() - 10)
        self.move(x, 10)
        host = parent.parentWidget()
        cube = getattr(host, "orientation_cube", None)
        if cube is not None and host is not None:
            offset = self.width() + 12 if self.isVisible() else 0
            cube.move(max(12, host.width() - cube.width() - 12 - offset), cube.y())

    def _clear_grid(self) -> None:
        while self._table_grid.count():
            item = self._table_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        self._role_checks.clear()
        self._special_checks.clear()

    def _rebuild_rows(self) -> None:
        self._clear_grid()
        stats = self._stats
        if stats is None:
            return
        is_en = self._language == "en"
        headers = ("Line Type", "Time", "%", "Fil.", "Show") if is_en else ("走线类型", "时间", "占比", "耗材", "显")
        for col, text in enumerate(headers):
            lbl = QLabel(text, self._table_host)
            lbl.setStyleSheet("color: #4E555E; font-weight: 700; font-size: 10px;")
            if col == 4:
                lbl.setCursor(Qt.PointingHandCursor)
                lbl.setToolTip("Toggle all line types" if is_en else "一键全选/隐藏所有走线类型")
                flt = _HeaderToggleFilter(self._toggle_all_roles, lbl)
                lbl.installEventFilter(flt)
            align = Qt.AlignRight if col in (1, 2, 3) else (Qt.AlignCenter if col == 4 else Qt.AlignLeft)
            self._table_grid.addWidget(lbl, 0, col, align)
        row_idx = self._add_role_rows(stats, is_en, start_row=1)
        sep = QFrame(self._table_host)
        sep.setFixedHeight(1)
        sep.setStyleSheet("background-color: #C8CDD4; border: 0;")
        self._table_grid.addWidget(sep, row_idx, 0, 1, 5)
        total_rows = self._add_special_rows(stats, is_en, start_row=row_idx + 1)
        self._scroll.setFixedHeight(max(56, min(230, total_rows * 21 + 10)))
        self._update_summary_labels(stats, is_en)

    def _add_role_rows(self, stats: SlicingPathStats, is_en: bool, *, start_row: int) -> int:
        row_idx = start_row
        by_key = {row.role_key: row for row in stats.role_rows}
        total_t = max(1.0e-6, stats.total_time_s)
        role_names = ROLE_LABELS_EN if is_en else ROLE_LABELS_ZH
        for key in _ROLE_ORDER:
            row = by_key.get(key)
            if row is None:
                continue
            pct = 100.0 * row.time_s / total_t
            pct_text = "<0.1%" if 0.0 < pct < 0.1 else f"{pct:.1f}%"
            fil_text = f"{row.filament_g:.1f}g" if row.filament_g >= 0.05 else f"{row.filament_mm * 1e-3:.2f}m"
            self._add_row(
                row_idx, ROLE_COLORS.get(key, (0.7, 0.7, 0.7)), role_names.get(key, key),
                format_duration_compact(row.time_s), pct_text, fil_text,
                key in self._visible_roles_snapshot, is_role=True, key=key,
            )
            row_idx += 1
        return row_idx

    def _add_special_rows(self, stats: SlicingPathStats, is_en: bool, *, start_row: int) -> int:
        row_idx = start_row
        total_t = max(1.0e-6, stats.total_time_s)
        sp_names = _SPECIAL_LABELS_EN if is_en else _SPECIAL_LABELS_ZH
        for sp in stats.special_rows:
            if sp.count == 0 and sp.key != "travel":
                continue
            pct = 100.0 * sp.time_s / total_t
            self._add_row(
                row_idx, SPECIAL_COLORS[sp.key], sp_names[sp.key],
                format_duration_compact(sp.time_s) if sp.time_s > 0.0 else str(sp.count),
                f"{pct:.1f}%" if sp.key == "travel" and sp.time_s > 0 else "",
                "", bool(self._special_snapshot.get(sp.key, False)), is_role=False, key=sp.key,
            )
            row_idx += 1
        return row_idx

    def _update_summary_labels(self, stats: SlicingPathStats, is_en: bool) -> None:
        if is_en:
            self.summary_fil_label.setText(f"Filament: {stats.total_filament_m:.2f} m · {stats.total_filament_g:.2f} g")
            self.summary_time_label.setText(f"Est. Time: {format_duration_compact(stats.total_time_s)}  |  {stats.extrude_count:,} segs")
        else:
            self.summary_fil_label.setText(f"总耗材丝: {stats.total_filament_m:.2f} m · {stats.total_filament_g:.2f} g")
            self.summary_time_label.setText(f"预计时间: {format_duration_compact(stats.total_time_s)}  |  {stats.extrude_count:,} 段")

    def _toggle_all_roles(self) -> None:
        if not self._role_checks:
            return
        target_state = not all(chk.isChecked() for chk in self._role_checks.values())
        for chk in self._role_checks.values():
            chk.setChecked(target_state)

    def _add_row(
        self,
        row_idx: int,
        color_rgb: tuple[float, ...],
        label: str,
        time_text: str,
        pct_text: str,
        fil_text: str,
        checked: bool,
        *,
        is_role: bool,
        key: str,
    ) -> None:
        name_wrap = QWidget(self._table_host)
        nl = QHBoxLayout(name_wrap)
        nl.setContentsMargins(0, 0, 0, 0)
        nl.setSpacing(5)
        swatch = QFrame(name_wrap)
        swatch.setFixedSize(9, 9)
        swatch.setStyleSheet(f"background-color: {_rgb_css(color_rgb)}; border: 1px solid #4A5058;")
        lbl = QLabel(label, name_wrap)
        nl.addWidget(swatch, 0, Qt.AlignVCenter)
        nl.addWidget(lbl, 1)
        self._table_grid.addWidget(name_wrap, row_idx, 0)

        metric_labels: list[QLabel] = []
        for col, txt in ((1, time_text), (2, pct_text), (3, fil_text)):
            val = QLabel(txt, self._table_host)
            val.setStyleSheet("font-family: Consolas, monospace; font-size: 10px; color: #363C44;")
            self._table_grid.addWidget(val, row_idx, col, Qt.AlignRight)
            metric_labels.append(val)

        chk = QCheckBox(self._table_host)
        chk.setChecked(checked)
        if is_role:
            self._role_checks[key] = chk
            chk.toggled.connect(lambda state, k=key: self._handle_role_toggle(k, state))
        else:
            self._special_checks[key] = chk
            chk.toggled.connect(lambda state, k=key: self._handle_special_toggle(k, state))
        for cell in (name_wrap, lbl, *metric_labels):
            cell.setCursor(Qt.PointingHandCursor)
            cell.installEventFilter(_RowToggleFilter(chk, cell))
        self._table_grid.addWidget(chk, row_idx, 4, Qt.AlignCenter)

    def _toggle_collapse(self) -> None:
        self._collapsed = not self._collapsed
        self._body.setVisible(not self._collapsed)
        self.collapse_btn.setText("▼" if self._collapsed else "▲")
        self.reposition()

    def _handle_scheme_changed(self, _index: int) -> None:
        if self._syncing:
            return
        scheme = str(self.scheme_combo.currentData() or "role")
        self._update_colorbar()
        self._on_color_scheme(scheme)
        self.reposition()

    def _update_colorbar(self) -> None:
        scheme = str(self.scheme_combo.currentData() or "role")
        if self._stats is None or scheme not in _SCALAR_UNITS:
            self._colorbar.hide()
            return
        lo, hi = self._stats.scalar_ranges.get(scheme, (0.0, 1.0))
        self._colorbar.set_range(lo, hi, _SCALAR_UNITS[scheme])
        self._colorbar.show()

    def _handle_role_toggle(self, key: str, checked: bool) -> None:
        if not self._syncing:
            self._on_role_toggled(key, checked)

    def _handle_special_toggle(self, key: str, checked: bool) -> None:
        if not self._syncing:
            self._on_special_toggled(key, checked)

    def _handle_cut_mode_changed(self, _index: int) -> None:
        if self._syncing or self._stats is None:
            return
        mode = str(self.cut_mode_combo.currentData() or "z_plane")
        self._syncing = True
        if mode == "layer_seq":
            self.layer_slider.setRange(self._stats.layer_min, self._stats.layer_max)
            self.layer_slider.setValue(self._stats.layer_max)
        else:
            self.layer_slider.setRange(0, 1000)
            self.layer_slider.setValue(1000)
        self._syncing = False
        self._update_layer_label(self.layer_slider.value())
        if self._on_section_cut_changed is not None:
            self._on_section_cut_changed(mode, 1.0)
        if mode == "layer_seq":
            self._on_layer_max_changed(self._stats.layer_max)

    def _handle_layer_changed(self, value: int) -> None:
        self._update_layer_label(value)
        if self._syncing:
            return
        mode = str(self.cut_mode_combo.currentData() or "z_plane")
        if mode == "layer_seq":
            if self._on_section_cut_changed is not None:
                self._on_section_cut_changed("layer_seq", 1.0)
            self._on_layer_max_changed(value)
        elif self._on_section_cut_changed is not None:
            self._on_section_cut_changed(mode, max(0.0, min(1.0, value / 1000.0)))

    def _update_layer_label(self, value: int) -> None:
        if self._stats is None:
            return
        mode = str(self.cut_mode_combo.currentData() or "z_plane")
        is_en = self._language == "en"
        if mode == "layer_seq":
            self.layer_prefix_label.setText("Seq" if is_en else "层序")
            self.layer_value_label.setText(f"{value}/{self._stats.layer_max}")
            return
        self.layer_prefix_label.setText("Cut" if is_en else "剖切")
        frac = max(0.0, min(1.0, value / 1000.0))
        bmin, bmax = self._stats.bounds_min, self._stats.bounds_max
        if mode == "z_plane":
            val = bmin[2] + frac * max(1e-3, bmax[2] - bmin[2])
            self.layer_value_label.setText(f"Z {val:.1f}mm")
        elif mode == "x_plane":
            val = bmin[0] + frac * max(1e-3, bmax[0] - bmin[0])
            self.layer_value_label.setText(f"X {val:.1f}mm")
        elif mode == "y_plane":
            val = bmin[1] + frac * max(1e-3, bmax[1] - bmin[1])
            self.layer_value_label.setText(f"Y {val:.1f}mm")
        elif mode == "cyl_theta":
            self.layer_value_label.setText(f"θ {value * 0.36:.0f}°")
        else:
            self.layer_value_label.setText(f"{value * 0.1:.0f}%")


def _create_viewer_hud(viewer: Any) -> SlicingResultHUD:
    def _on_scheme(scheme: str) -> None:
        viewer._prusa.color_scheme = scheme
        viewer.update()

    def _on_role(role_key: str, visible: bool) -> None:
        roles = set(viewer.preview_settings.visible_roles)
        roles.add(role_key) if visible else roles.discard(role_key)
        viewer.preview_settings.visible_roles = roles
        viewer.update()

    def _on_special(key: str, visible: bool) -> None:
        if key == "travel":
            viewer.preview_settings.show_travel = visible
        else:
            viewer._prusa.special_visible[key] = visible
        viewer.update()

    def _on_layer_max(val: int) -> None:
        viewer.preview_settings.layer_max = int(val)
        viewer.update()

    def _on_section_cut(mode: str, frac: float) -> None:
        viewer._prusa.section_cut_mode = mode
        viewer._prusa.section_cut_fraction = float(frac)
        if mode != "layer_seq" and viewer._prusa.stats is not None:
            viewer.preview_settings.layer_max = int(viewer._prusa.stats.layer_max)
        viewer.update()

    return SlicingResultHUD(
        viewer,
        on_color_scheme=_on_scheme,
        on_role_toggled=_on_role,
        on_special_toggled=_on_special,
        on_layer_max_changed=_on_layer_max,
        on_section_cut_changed=_on_section_cut,
    )


def sync_viewer_slicing_hud(viewer: Any, stats: SlicingPathStats | None) -> None:
    """Create, update, or hide the floating PrusaSlicer HUD attached to *viewer*."""
    hud: SlicingResultHUD | None = getattr(viewer, "_slicing_hud", None)
    if stats is None or stats.extrude_count <= 0:
        if hud is not None:
            hud.hide()
        return
    if hud is None:
        hud = _create_viewer_hud(viewer)
        viewer._slicing_hud = hud
    win = viewer.window()
    hud.set_language(str(getattr(win, "language", "zh")) if win is not None else "zh")
    special = {**viewer._prusa.special_visible, "travel": bool(viewer.preview_settings.show_travel)}
    hud.set_stats(
        stats,
        visible_roles=set(viewer.preview_settings.visible_roles),
        special_visible=special,
        solid_mode=viewer.quality_mode != "paper",
        layer_max_current=int(viewer.preview_settings.layer_max),
    )
    if viewer.width() >= 380 or not viewer.isVisible():
        hud.show()
        hud.raise_()
    hud.reposition()


__all__ = ["SlicingResultHUD", "format_duration_compact", "sync_viewer_slicing_hud"]
