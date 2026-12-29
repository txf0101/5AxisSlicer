"""PrusaSlicer / Bambu Studio style Strength (Shell & Sparse Infill) tab helpers.

Extracted cleanly outside ``ux/step_pages.py`` to stay comfortably within context
budgets while equipping all 5 workbenches with unified shell + sparse infill controls.
"""

from __future__ import annotations

from typing import Any

from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QSpinBox,
    QWidget,
)

from ..algorithms.planar.infill_patterns import (
    INFILL_PATTERN_LABELS_EN,
    INFILL_PATTERN_LABELS_ZH,
    INFILL_PATTERNS,
    normalize_infill_pattern,
)


def build_strength_tab(panel: Any) -> QWidget:
    """Populate PrusaSlicer-style Top/Bottom Shells + Sparse Infill controls on *panel*."""
    tab = QWidget(panel)
    form = QFormLayout(tab)
    form.setVerticalSpacing(6)

    panel.wall_loops_spin = QSpinBox(tab)
    panel.wall_loops_spin.setRange(1, 10)
    panel.wall_loops_spin.setValue(2)

    panel.top_shells_spin = QSpinBox(tab)
    panel.top_shells_spin.setRange(0, 20)
    panel.top_shells_spin.setValue(4)

    panel.bottom_shells_spin = QSpinBox(tab)
    panel.bottom_shells_spin.setRange(0, 20)
    panel.bottom_shells_spin.setValue(3)

    panel.density_spin = QSpinBox(tab)
    panel.density_spin.setRange(0, 100)
    panel.density_spin.setValue(20)
    panel.density_spin.setSuffix(" %")

    panel.infill_pattern_combo = QComboBox(tab)
    for key in INFILL_PATTERNS:
        panel.infill_pattern_combo.addItem(INFILL_PATTERN_LABELS_ZH[key], key)

    panel.infill_angle_spin = QDoubleSpinBox(tab)
    panel.infill_angle_spin.setRange(0.0, 180.0)
    panel.infill_angle_spin.setSingleStep(15.0)
    panel.infill_angle_spin.setDecimals(0)
    panel.infill_angle_spin.setValue(45.0)
    panel.infill_angle_spin.setSuffix(" °")

    panel.infill_overlap_spin = QSpinBox(tab)
    panel.infill_overlap_spin.setRange(0, 50)
    panel.infill_overlap_spin.setValue(15)
    panel.infill_overlap_spin.setSuffix(" %")

    panel.link_zigzag_chk = QCheckBox("稀疏填充连续蛇形折返（减少拉丝）", tab)
    panel.link_zigzag_chk.setChecked(True)

    panel._lbl_wall_loops = QLabel("外墙圈数:", tab)
    panel._lbl_top_shells = QLabel("顶部壳体层数:", tab)
    panel._lbl_bottom_shells = QLabel("底部壳体层数:", tab)
    panel._lbl_density = QLabel("稀疏填充密度:", tab)
    panel._lbl_infill_pattern = QLabel("稀疏填充图案:", tab)
    panel._lbl_infill_angle = QLabel("填充方向:", tab)
    panel._lbl_infill_overlap = QLabel("填充/墙重叠:", tab)

    form.addRow(panel._lbl_wall_loops, panel.wall_loops_spin)
    form.addRow(panel._lbl_top_shells, panel.top_shells_spin)
    form.addRow(panel._lbl_bottom_shells, panel.bottom_shells_spin)
    form.addRow(panel._lbl_density, panel.density_spin)
    form.addRow(panel._lbl_infill_pattern, panel.infill_pattern_combo)
    form.addRow(panel._lbl_infill_angle, panel.infill_angle_spin)
    form.addRow(panel._lbl_infill_overlap, panel.infill_overlap_spin)
    form.addRow("", panel.link_zigzag_chk)
    return tab


def retranslate_strength_tab(panel: Any, is_en: bool) -> None:
    panel._lbl_wall_loops.setText("Wall Loops:" if is_en else "外墙圈数:")
    panel._lbl_top_shells.setText("Top Shell Layers:" if is_en else "顶部壳体层数:")
    panel._lbl_bottom_shells.setText("Bottom Shell Layers:" if is_en else "底部壳体层数:")
    panel._lbl_density.setText("Sparse Infill Density:" if is_en else "稀疏填充密度:")
    panel._lbl_infill_pattern.setText("Sparse Infill Pattern:" if is_en else "稀疏填充图案:")
    panel._lbl_infill_angle.setText("Infill Direction:" if is_en else "填充方向:")
    panel._lbl_infill_overlap.setText("Infill/Wall Overlap:" if is_en else "填充/墙重叠:")
    panel.link_zigzag_chk.setText(
        "Continuous zigzag infill (reduce stringing)"
        if is_en
        else "稀疏填充连续蛇形折返（减少拉丝）"
    )
    labels = INFILL_PATTERN_LABELS_EN if is_en else INFILL_PATTERN_LABELS_ZH
    for i, key in enumerate(INFILL_PATTERNS):
        if i < panel.infill_pattern_combo.count():
            panel.infill_pattern_combo.setItemText(i, labels[key])


def connect_strength_signals(panel: Any, slot: Any) -> None:
    for widget in (
        panel.wall_loops_spin,
        panel.top_shells_spin,
        panel.bottom_shells_spin,
        panel.density_spin,
        panel.infill_angle_spin,
        panel.infill_overlap_spin,
    ):
        widget.valueChanged.connect(slot)
    panel.infill_pattern_combo.currentIndexChanged.connect(slot)
    panel.link_zigzag_chk.toggled.connect(slot)


def read_strength_params(panel: Any) -> dict[str, Any]:
    return {
        "wall_loops": int(panel.wall_loops_spin.value()),
        "top_shell_layers": int(panel.top_shells_spin.value()),
        "bottom_shell_layers": int(panel.bottom_shells_spin.value()),
        "infill_density_percent": int(panel.density_spin.value()),
        "infill_pattern": normalize_infill_pattern(panel.infill_pattern_combo.currentData()),
        "infill_angle_deg": float(panel.infill_angle_spin.value()),
        "infill_wall_overlap_percent": int(panel.infill_overlap_spin.value()),
        "link_zigzag": bool(panel.link_zigzag_chk.isChecked()),
    }


def apply_strength_params(panel: Any, norm: dict[str, Any]) -> None:
    panel.wall_loops_spin.setValue(int(norm["wall_loops"]))
    panel.top_shells_spin.setValue(int(norm["top_shell_layers"]))
    panel.bottom_shells_spin.setValue(int(norm["bottom_shell_layers"]))
    panel.density_spin.setValue(int(norm["infill_density_percent"]))
    pat = normalize_infill_pattern(norm.get("infill_pattern"))
    idx = panel.infill_pattern_combo.findData(pat)
    if idx >= 0:
        panel.infill_pattern_combo.setCurrentIndex(idx)
    panel.infill_angle_spin.setValue(float(norm["infill_angle_deg"]))
    panel.infill_overlap_spin.setValue(int(norm["infill_wall_overlap_percent"]))
    panel.link_zigzag_chk.setChecked(bool(norm["link_zigzag"]))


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


def _sync_spins_dict(spins_map: dict[str, Any], vals: dict[str, Any]) -> None:
    for key in ("layer_height_mm", "bead_width_mm", "feedrate_mm_min", "travel_feedrate_mm_min"):
        sp = spins_map.get(key)
        if sp is not None and key in vals and hasattr(sp, "setValue"):
            sp.setValue(vals[key])
    wall_loops = vals.get("wall_loops")
    if wall_loops is not None:
        for pass_key in ("lateral_passes", "radial_passes"):
            sp = spins_map.get(pass_key)
            if sp is not None and hasattr(sp, "setValue"):
                sp.setValue(max(sp.minimum(), min(sp.maximum(), int(wall_loops))))


def _sync_named_spins(page: Any, vals: dict[str, Any]) -> None:
    for attr, key in (
        ("layer_height_spin", "layer_height_mm"),
        ("bead_width_spin", "bead_width_mm"),
        ("feedrate_spin", "feedrate_mm_min"),
        ("travel_feedrate_spin", "travel_feedrate_mm_min"),
        ("offset_pass_count_spin", "wall_loops"),
        ("radial_passes_spin", "wall_loops"),
    ):
        spin = getattr(page, attr, None)
        if spin is not None and key in vals and hasattr(spin, "setValue"):
            val = vals[key]
            spin.setValue(int(val) if isinstance(spin, QSpinBox) else float(val))


def sync_craft_to_workbench(page: Any, window: Any, vals: dict[str, Any]) -> None:
    """Propagate shared craft & shell/infill values into any of the 5 workbenches."""
    from ..postprocessing.infill_bridge import set_active_infill_settings
    from .viewport_ux_helpers import active_strategy_for_page, apply_craft_field_applicability

    infill = {k: vals[k] for k in _INFILL_KEYS if k in vals}
    window.active_infill_params = infill
    window.active_craft_params = dict(vals)
    page._active_infill_params = dict(infill)
    page._active_craft_params = dict(vals)
    if infill:
        set_active_infill_settings(infill)
    spins_map = getattr(page, "_spins", None) or getattr(page, "spins", None)
    if isinstance(spins_map, dict):
        _sync_spins_dict(spins_map, vals)
    _sync_named_spins(page, vals)
    panel = getattr(page, "craft_panel", None)
    if panel is not None:
        wb_key = next(
            (k for k in ("planar", "curve", "freeform", "rotary", "tube") if getattr(window, f"{k}_page", None) is page),
            "",
        )
        if wb_key:
            apply_craft_field_applicability(
                panel,
                wb_key,
                active_strategy_for_page(page, wb_key),
                language=str(getattr(page, "language", "zh")),
            )


def sync_tube_craft_values(page: Any, vals: dict[str, Any]) -> None:
    """Apply craft & shell/infill values into TubeSetupPage operation spins."""
    from ..postprocessing.infill_bridge import set_active_infill_settings
    from .viewport_ux_helpers import active_strategy_for_page, apply_craft_field_applicability

    page._active_craft_params = dict(vals)
    if "wall_loops" in vals:
        set_active_infill_settings(vals)
    spins = getattr(page, "_operation_parameter_spins", {})
    for src_key, dst_key in (
        ("layer_height_mm", "layer_height_mm"),
        ("bead_width_mm", "bead_width_mm"),
        ("feedrate_mm_min", "deposition_feedrate_mm_min"),
        ("travel_feedrate_mm_min", "travel_feedrate_mm_min"),
    ):
        if src_key in vals and dst_key in spins:
            spins[dst_key].setValue(float(vals[src_key]))
    if "wall_loops" in vals and "radial_passes" in spins:
        sp = spins["radial_passes"]
        sp.setValue(max(sp.minimum(), min(sp.maximum(), int(vals["wall_loops"]))))
    bead_w = vals.get("bead_width_mm")
    max_pass = getattr(page, "operation_maximum_pass_spacing_mm", None)
    if bead_w is not None and max_pass is not None and max_pass.value() > float(bead_w):
        max_pass.setValue(float(bead_w))
    panel = getattr(page, "craft_panel", None)
    if panel is not None:
        apply_craft_field_applicability(
            panel,
            "tube",
            active_strategy_for_page(page, "tube"),
            language=str(getattr(page, "language", "zh")),
        )


def sync_craft_to_all_workbenches(window: Any, params: dict[str, Any]) -> None:
    """Propagate normalized craft parameters across all mounted workbenches (including Tube)."""
    vals = dict(params)
    if "print_speed_mm_s" in vals and "feedrate_mm_min" not in vals:
        vals["feedrate_mm_min"] = float(vals["print_speed_mm_s"]) * 60.0
    if "travel_speed_mm_s" in vals and "travel_feedrate_mm_min" not in vals:
        vals["travel_feedrate_mm_min"] = float(vals["travel_speed_mm_s"]) * 60.0
    for wb_key in ("planar", "curve", "freeform", "rotary"):
        wb_page = getattr(window, f"{wb_key}_page", None)
        if wb_page is not None:
            sync_craft_to_workbench(wb_page, window, vals)
    tube_page = getattr(window, "tube_page", None)
    if tube_page is not None:
        sync_tube_craft_values(tube_page, vals)


__all__ = [
    "apply_strength_params",
    "build_strength_tab",
    "connect_strength_signals",
    "read_strength_params",
    "retranslate_strength_tab",
    "sync_craft_to_all_workbenches",
    "sync_craft_to_workbench",
    "sync_tube_craft_values",
]
