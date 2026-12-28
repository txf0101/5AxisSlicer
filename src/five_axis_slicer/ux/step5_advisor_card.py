"""Actionable Step 5 Path Diagnosis & Adjustment Prescription Card + Step 2/3/4 jump actions."""

from __future__ import annotations

from collections.abc import Callable
import html
from typing import Any

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..i18n_catalog import normalize_language_code, tr_text
from ..simulation.path_advisor import PathPrescription


_STEP_KEYS = ("model", "hardware", "coords", "slice", "export")
_ADVISOR_PANEL_STYLE = (
    "QFrame#simPathAdvisorCard {"
    "  background-color: #F5F6F8;"
    "  border-top: 2px solid #FFFFFF;"
    "  border-left: 2px solid #FFFFFF;"
    "  border-right: 2px solid #4A5058;"
    "  border-bottom: 2px solid #4A5058;"
    "  border-radius: 0px;"
    "}"
)
_ADVISOR_SCROLL_STYLE = (
    "QScrollArea {"
    "  background-color: #FFFFFF;"
    "  border-top: 2px solid #7C828A;"
    "  border-left: 2px solid #7C828A;"
    "  border-right: 2px solid #E5E7EB;"
    "  border-bottom: 2px solid #E5E7EB;"
    "  border-radius: 0px;"
    "}"
)
_CARD_STYLE = (
    "QFrame#advisorPrescriptionCard {"
    "  background-color: #F0F1F3;"
    "  border-top: 2px solid #FFFFFF;"
    "  border-left: 2px solid #FFFFFF;"
    "  border-right: 2px solid #4A5058;"
    "  border-bottom: 2px solid #4A5058;"
    "  border-radius: 0px;"
    "}"
)
_CARD_BODY_STYLE = (
    "QFrame#advisorPrescriptionBody {"
    "  background-color: #FFFFFF;"
    "  border-top: 1px solid #808080;"
    "  border-left: 1px solid #808080;"
    "  border-right: 1px solid #DFDFDF;"
    "  border-bottom: 1px solid #DFDFDF;"
    "  border-radius: 0px;"
    "}"
)


def _populate_prescription_layout(
    body: QWidget,
    layout: QVBoxLayout,
    prescriptions: tuple[PathPrescription, ...],
    locale: str,
) -> None:
    is_en = locale != "zh"
    for p in prescriptions:
        card = QFrame(body)
        card.setObjectName("advisorPrescriptionCard")
        bar_bg = "#9E2A2B" if p.severity == "error" else "#8A5A00"
        card.setStyleSheet(_CARD_STYLE)
        clay = QVBoxLayout(card)
        clay.setContentsMargins(3, 3, 3, 4)
        clay.setSpacing(3)
        head = QLabel(p.headline_en if is_en else p.headline_zh, card)
        head.setWordWrap(True)
        head.setTextInteractionFlags(Qt.TextSelectableByMouse)
        head.setStyleSheet(
            f"background-color: {bar_bg}; color: #FFFFFF; font-weight: 700; "
            "font-size: 11px; padding: 3px 6px; border: none;"
        )
        clay.addWidget(head)
        inner = QFrame(card)
        inner.setObjectName("advisorPrescriptionBody")
        inner.setStyleSheet(_CARD_BODY_STYLE)
        ilay = QVBoxLayout(inner)
        ilay.setContentsMargins(6, 5, 6, 5)
        ilay.setSpacing(4)
        for label_zh, label_en, txt in (
            ("诊断:", "Cause:", p.diagnosis_en if is_en else p.diagnosis_zh),
            ("参数:", "Params:", p.param_fix_en if is_en else p.param_fix_zh),
            ("装夹:", "Setup:", p.placement_fix_en if is_en else p.placement_fix_zh),
            ("模型:", "CAD:", p.model_fix_en if is_en else p.model_fix_zh),
        ):
            prefix = html.escape(label_en if is_en else label_zh)
            lbl = QLabel(f"<b>{prefix}</b> {html.escape(txt)}", inner)
            lbl.setTextFormat(Qt.RichText)
            lbl.setWordWrap(True)
            lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            lbl.setStyleSheet("font-size: 11px; color: #111418; border: none;")
            ilay.addWidget(lbl)
        clay.addWidget(inner)
        layout.addWidget(card)
    layout.addStretch(1)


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
        self.setMinimumSize(260, 180)
        self.setMaximumWidth(460)
        self.setStyleSheet(_ADVISOR_PANEL_STYLE)
        self._locale, self._on_jump_step, self._on_subdivide = "zh", on_jump_step, on_subdivide_rotary
        self._prescriptions: tuple[PathPrescription, ...] = ()

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(5)
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        self.heading = QLabel(self)
        self.heading.setStyleSheet("font-weight: 700; color: #111418; font-size: 12px;")
        self.expand_btn = QPushButton(self)
        self.expand_btn.setFixedHeight(22)
        self.expand_btn.setStyleSheet("font-size: 11px; padding: 2px 7px;")
        self.expand_btn.clicked.connect(self._open_detail_dialog)
        hdr.addWidget(self.heading, 1)
        hdr.addWidget(self.expand_btn, 0)
        root.addLayout(hdr)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setMinimumHeight(72)
        self._scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._scroll.setStyleSheet(_ADVISOR_SCROLL_STYLE)
        self._scroll.verticalScrollBar().setSingleStep(18)
        self._body = QWidget(self._scroll)
        self._body.setStyleSheet("background: #F0F1F3;")
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(4, 4, 4, 4)
        self._body_lay.setSpacing(6)
        self._scroll.setWidget(self._body)
        root.addWidget(self._scroll, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)
        self.jump2_btn, self.jump3_btn, self.jump4_btn = QPushButton(self), QPushButton(self), QPushButton(self)
        for btn, idx in ((self.jump2_btn, 1), (self.jump3_btn, 2), (self.jump4_btn, 3)):
            btn.clicked.connect(lambda _c=False, i=idx: self._on_jump_step(i))
            btn.setMinimumHeight(26)
            btn.setStyleSheet("font-size: 11px; padding: 3px 6px;")
            btn_row.addWidget(btn, 1)
        root.addLayout(btn_row)
        self.subdiv_btn = QPushButton(self)
        self.subdiv_btn.setMinimumHeight(26)
        self.subdiv_btn.setStyleSheet("font-size: 11px; padding: 3px 6px;")
        self.subdiv_btn.clicked.connect(self._on_subdivide)
        root.addWidget(self.subdiv_btn)
        self.setVisible(False)
        self.set_language("zh")

    def set_language(self, language: str) -> None:
        self._locale = normalize_language_code(language)
        loc = self._locale
        self.heading.setText(tr_text("Path Diagnosis & Adjustments", loc, "问题诊断与调整建议"))
        self.expand_btn.setText(tr_text("Expand", loc, "放大查看"))
        self.jump2_btn.setText(tr_text("Step 2: Hardware", loc, "调硬件/喷嘴"))
        self.jump3_btn.setText(tr_text("Step 3: Placement", loc, "调装夹位置"))
        self.jump4_btn.setText(tr_text("Step 4: Params", loc, "调切片参数"))
        self.subdiv_btn.setText(
            tr_text("Auto Subdivide Rotary Jumps", loc, "一键细分旋转跨步")
        )
        self._render_cards()

    def set_prescriptions(self, prescriptions: tuple[PathPrescription, ...]) -> None:
        self._prescriptions = prescriptions
        self.setVisible(bool(prescriptions))
        has_subdiv = any(p.auto_repair_kind == "subdivide_rotary" for p in prescriptions)
        self.subdiv_btn.setVisible(has_subdiv)
        self._render_cards()

    def build_detail_dialog(self) -> QDialog:
        loc = self._locale
        dlg = QDialog(self)
        dlg.setWindowTitle(tr_text("Path Diagnosis & Adjustments", loc, "问题诊断与调整建议"))
        dlg.setMinimumSize(480, 360)
        dlg.resize(620, 490)
        root = QVBoxLayout(dlg)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)
        scroll = QScrollArea(dlg)
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet(_ADVISOR_SCROLL_STYLE)
        body = QWidget(scroll)
        body.setStyleSheet("background: #F0F1F3;")
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(2, 2, 4, 2)
        body_lay.setSpacing(8)
        _populate_prescription_layout(body, body_lay, self._prescriptions, loc)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)
        row = self._build_dialog_buttons(dlg, loc)
        root.addLayout(row)
        return dlg

    def _build_dialog_buttons(self, dlg: QDialog, loc: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        for text_en, text_zh, idx in (
            ("Step 2: Hardware", "调硬件/喷嘴", 1),
            ("Step 3: Placement", "调装夹位置", 2),
            ("Step 4: Params", "调切片参数", 3),
        ):
            btn = QPushButton(tr_text(text_en, loc, text_zh), dlg)
            btn.setMinimumHeight(28)
            btn.clicked.connect(lambda _c=False, i=idx: (dlg.accept(), self._on_jump_step(i)))
            row.addWidget(btn)
        if any(p.auto_repair_kind == "subdivide_rotary" for p in self._prescriptions):
            sub_btn = QPushButton(tr_text("Auto Subdivide Rotary Jumps", loc, "一键细分旋转跨步"), dlg)
            sub_btn.setMinimumHeight(28)
            sub_btn.clicked.connect(lambda: (dlg.accept(), self._on_subdivide()))
            row.addWidget(sub_btn)
        row.addStretch(1)
        close_btn = QPushButton(tr_text("Close", loc, "关闭"), dlg)
        close_btn.setMinimumHeight(28)
        close_btn.clicked.connect(dlg.accept)
        row.addWidget(close_btn)
        return row

    def _open_detail_dialog(self) -> None:
        self.build_detail_dialog().exec_()

    def _clear_body(self) -> None:
        while self._body_lay.count():
            item = self._body_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _render_cards(self) -> None:
        self._clear_body()
        _populate_prescription_layout(self._body, self._body_lay, self._prescriptions, self._locale)


def jump_to_workflow_step(widget: QWidget, step_index: int) -> None:
    """Navigate the host MainWindow's workflow stepper to *step_index* (0..4)."""
    node: Any = widget
    step_key = _STEP_KEYS[max(0, min(len(_STEP_KEYS) - 1, step_index))]
    while node is not None:
        stepper = getattr(node, "workflow_stepper", None)
        if stepper is not None and hasattr(stepper, "_handle_step_click"):
            stepper._handle_step_click(step_key)
            return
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
    """Apply rotary-jump subdivision auto-repair asynchronously inside Step 5."""
    from ..gcode_preview import parse_gcode_lines
    from ..simulation.path_advisor import apply_rotary_jump_subdivision
    from ..simulation.quick_sim_engine import QuickSimCancelled
    from ..simulation.rotary_limit_repair import (
        ensure_canonical_gcode_text,
        subdivide_preview_rotary_jumps,
    )
    from .step5_repair_panel import run_step5_repair_async

    if page._preview is None:
        return
    preview = page._preview
    active_gcode = page.active_gcode_text

    def _work(
        emit: Callable[[int, str], None], is_cancelled: Callable[[], bool]
    ) -> tuple[Any, str | None, bool]:
        emit(10, "repair_prepare")
        if is_cancelled():
            raise QuickSimCancelled("Repair cancelled.")
        sub_preview, n_prev = subdivide_preview_rotary_jumps(preview, max_rotary_step_deg=10.0)
        if is_cancelled():
            raise QuickSimCancelled("Repair cancelled.")
        if active_gcode and active_gcode.strip():
            repaired, n_text = apply_rotary_jump_subdivision(
                active_gcode,
                max_rotary_step_deg=10.0,
                progress=emit,
                is_cancelled=is_cancelled,
            )
            if n_prev == 0 and n_text > 0:
                emit(85, "repair_preview")
                sub_preview = parse_gcode_lines(repaired.splitlines())
            return sub_preview, repaired, (n_prev > 0 or n_text > 0)
        if n_prev == 0:
            return preview, None, False
        emit(55, "repair_subdivide")
        synth = ensure_canonical_gcode_text(sub_preview, None)
        return sub_preview, "; ROTARY_REPAIR subdivide_rotary <= 10.0 deg\n" + synth, True

    run_step5_repair_async(page, _work)


__all__ = [
    "SimPathAdvisorCard",
    "jump_to_workflow_step",
    "run_step5_subdivide_repair",
    "sync_step5_advisor_language",
]
