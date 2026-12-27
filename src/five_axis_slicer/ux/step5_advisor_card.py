"""Actionable Step 5 Path Diagnosis & Adjustment Prescription Card + Step 2/3/4 jump actions."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..i18n_catalog import normalize_language_code, tr_text
from ..simulation.path_advisor import PathPrescription


class SimPathAdvisorCard(QFrame):
    """Shows root-cause diagnosis & concrete parameter/placement/CAD prescriptions."""

    def __init__(
        self,
        parent: QWidget,
        *,
        on_jump_step: Callable[[int], None],
        on_subdivide_rotary: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self.setObjectName("simPathAdvisorCard")
        self.setStyleSheet(
            "QFrame#simPathAdvisorCard {"
            "  background: #F4F9FA; border: 1px solid #145562; padding: 2px;"
            "}"
        )
        self._locale = "zh"
        self._on_jump_step = on_jump_step
        self._on_subdivide = on_subdivide_rotary
        self._prescriptions: tuple[PathPrescription, ...] = ()

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(4)

        self.heading = QLabel(self)
        self.heading.setStyleSheet("font-weight: 700; color: #145562; font-size: 11px;")
        root.addWidget(self.heading)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setMaximumHeight(168)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._body = QWidget(self._scroll)
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 0, 0, 0)
        self._body_lay.setSpacing(5)
        self._scroll.setWidget(self._body)
        root.addWidget(self._scroll)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(3)
        self.jump2_btn = QPushButton(self)
        self.jump3_btn = QPushButton(self)
        self.jump4_btn = QPushButton(self)
        self.jump2_btn.clicked.connect(lambda: self._on_jump_step(1))
        self.jump3_btn.clicked.connect(lambda: self._on_jump_step(2))
        self.jump4_btn.clicked.connect(lambda: self._on_jump_step(3))
        for b in (self.jump2_btn, self.jump3_btn, self.jump4_btn):
            b.setMinimumHeight(24)
            b.setStyleSheet("font-size: 10px; padding: 2px 4px;")
            btn_row.addWidget(b, 1)
        root.addLayout(btn_row)

        self.subdiv_btn = QPushButton(self)
        self.subdiv_btn.setMinimumHeight(25)
        self.subdiv_btn.setStyleSheet("font-size: 11px;")
        self.subdiv_btn.clicked.connect(self._on_subdivide)
        root.addWidget(self.subdiv_btn)

        self.setVisible(False)
        self.set_language("zh")

    def set_language(self, language: str) -> None:
        self._locale = normalize_language_code(language)
        loc = self._locale
        self.heading.setText(tr_text("Path Diagnosis & Adjustments", loc, "问题诊断与调整建议"))
        self.jump2_btn.setText(tr_text("Step 2: Hardware", loc, "调硬件/喷嘴"))
        self.jump3_btn.setText(tr_text("Step 3: Placement", loc, "调装夹位置"))
        self.jump4_btn.setText(tr_text("Step 4: Params", loc, "调切片参数"))
        self.subdiv_btn.setText(
            tr_text("⚡ Auto Subdivide Rotary Jumps", loc, "⚡ 一键细分旋转跨步")
        )
        self._render_cards()

    def set_prescriptions(self, prescriptions: tuple[PathPrescription, ...]) -> None:
        self._prescriptions = prescriptions
        self.setVisible(bool(prescriptions))
        has_subdiv = any(p.auto_repair_kind == "subdivide_rotary" for p in prescriptions)
        self.subdiv_btn.setVisible(has_subdiv)
        self._render_cards()

    def _clear_body(self) -> None:
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _render_cards(self) -> None:
        self._clear_body()
        is_en = self._locale != "zh"
        for p in self._prescriptions:
            card = QFrame(self._body)
            border = "#B91C1C" if p.severity == "error" else "#B45309"
            card.setStyleSheet(
                f"QFrame {{ background: #FFFFFF; border: 1px solid {border}; padding: 3px; }}"
            )
            clay = QVBoxLayout(card)
            clay.setContentsMargins(4, 3, 4, 3)
            clay.setSpacing(2)
            head = QLabel(p.headline_en if is_en else p.headline_zh, card)
            head.setWordWrap(True)
            head.setStyleSheet(f"font-weight: 700; font-size: 11px; color: {border}; border: none;")
            clay.addWidget(head)
            for label_zh, label_en, txt in (
                ("诊断:", "Cause:", p.diagnosis_en if is_en else p.diagnosis_zh),
                ("参数:", "Params:", p.param_fix_en if is_en else p.param_fix_zh),
                ("装夹:", "Setup:", p.placement_fix_en if is_en else p.placement_fix_zh),
                ("模型:", "CAD:", p.model_fix_en if is_en else p.model_fix_zh),
            ):
                lbl = QLabel(f"{label_en if is_en else label_zh} {txt}", card)
                lbl.setWordWrap(True)
                lbl.setStyleSheet("font-size: 10px; color: #1F2937; border: none;")
                clay.addWidget(lbl)
            self._body_lay.addWidget(card)
        self._body_lay.addStretch(1)


def jump_to_workflow_step(widget: QWidget, step_index: int) -> None:
    """Navigate the host MainWindow's workflow stepper to *step_index* (0..4)."""
    node: Any = widget
    while node is not None:
        stepper = getattr(node, "workflow_stepper", None)
        if stepper is not None and hasattr(stepper, "set_active_step"):
            stepper.set_active_step(step_index)
            return
        if stepper is not None and hasattr(stepper, "_go_to_step"):
            stepper._go_to_step(step_index)
            return
        node = node.parent()


def sync_step5_advisor_language(page: Any, locale: str, is_en: bool) -> None:
    """Retranslate Step 5 advisor card and issue filter combo without bloating page class."""
    if hasattr(page, "advisor_card"):
        page.advisor_card.set_language(locale)
    if hasattr(page, "issue_filter_combo"):
        page.issue_filter_combo.blockSignals(True)
        lbls = (
            ("All Issues", "Collisions", "Singularities", "Axis Limits")
            if is_en
            else ("全部异常", "碰撞干涉", "奇异点 / 突变", "轴行程超限")
        )
        for i, text in enumerate(lbls):
            page.issue_filter_combo.setItemText(i, text)
        page.issue_filter_combo.blockSignals(False)


def run_step5_subdivide_repair(page: Any) -> None:
    """Apply rotary-jump subdivision auto-repair directly inside Step 5."""
    from ..gcode_preview import parse_gcode_lines
    from ..simulation.path_advisor import apply_rotary_jump_subdivision
    from ..simulation.rotary_limit_repair import ensure_canonical_gcode_text

    if page._preview is None:
        return
    src = ensure_canonical_gcode_text(page._preview, page.active_gcode_text)
    repaired, count = apply_rotary_jump_subdivision(src, max_rotary_step_deg=10.0)
    if count > 0:
        page._repaired_gcode_text, page._is_repaired = repaired, True
        page._preview = parse_gcode_lines(repaired.splitlines())
        page._reload_active_preview()
        page.start_simulation()


__all__ = [
    "SimPathAdvisorCard",
    "jump_to_workflow_step",
    "run_step5_subdivide_repair",
    "sync_step5_advisor_language",
]
