"""Clean 5-step Windows 2000 chevron workflow bar & single-source page router.

极简 5 步燕尾箭头主导航条（白底 Win2000 立体斜边，一步一界面，100% 绑定底层真实状态）：
1. 导入模型 → 2. 硬件与耗材 → 3. 坐标系装夹 → 4. 切片与参数 → 5. 仿真与导出
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from PyQt5.QtCore import QPointF, QRectF, QSize, Qt
from PyQt5.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .glossary import install_glossary_tooltips
from .recommender import (
    WORKBENCH_DISPLAY,
    IssueGuidance,
    WorkbenchMismatchNotice,
    WorkbenchRecommendation,
    check_workbench_mismatch,
    recommend_workbench_for_step,
    translate_issue_to_guidance,
)
from .setup_initializer import auto_initialize_model_setup, ensure_default_hardware, real_setup_flags

_CHEVRON_COLORS = {
    "done": ("#EDF5F2", "#DCECE6", "#14634C", True),
    "missing": ("#FBEEEC", "#F6DCD7", "#B83D24", True),
    "default": ("#F0F1F3", "#E8F3F5", "#111418", False),
    "optional": ("#F4F5F7", "#E8F3F5", "#4E555E", False),
}

_STEP_DEFS: tuple[tuple[str, str, str], ...] = (
    ("model", "1. 导入模型", "1. Import Model"),
    ("hardware", "2. 硬件与耗材", "2. Hardware"),
    ("coords", "3. 坐标系装夹", "3. Coordinates"),
    ("slice", "4. 切片与参数", "4. Slicing"),
    ("export", "5. 仿真与导出", "5. Simulation & Export"),
)

_WORKBENCH_KEYS = ("planar", "freeform", "tube", "rotary", "curve")


@dataclass(frozen=True, slots=True)
class StepSnapshot:
    """Computed status for one workflow step. / 单个步骤的真实状态快照。"""

    key: str
    state: str
    badge_zh: str
    badge_en: str
    tip_zh: str
    tip_en: str


class _ChevronStepButton(QPushButton):
    """Win2000 3D beveled interlocking chevron step button. / Win2000 立体燕尾箭头按钮。"""

    def __init__(self, text: str, parent: QWidget | None = None, *, is_first: bool = False) -> None:
        super().__init__(text, parent)
        self._is_first = is_first
        self._step_state = "optional"
        self._active = False
        self._hovered = False
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setMinimumHeight(32)

    def set_step_state(self, state: str, *, active: bool = False) -> None:
        self._step_state = state if state in _CHEVRON_COLORS else "optional"
        self._active = active
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        text_w = self.fontMetrics().horizontalAdvance(self.text())
        return QSize(max(142, text_w + 42), 32)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802 - Qt API
        w, h = float(self.width()), float(self.height())
        tip = 11.0
        left_notch = 0.0 if self._is_first else tip
        pts = [
            QPointF(1.0, 1.0), QPointF(w - tip, 1.0), QPointF(w - 1.0, h * 0.5),
            QPointF(w - tip, h - 1.0), QPointF(1.0, h - 1.0),
        ]
        if not self._is_first:
            pts.append(QPointF(left_notch, h * 0.5))

        bg_hex, hover_hex, fg_hex, bold = _CHEVRON_COLORS[self._step_state]
        pressed = self.isDown()
        if self._active:
            bg = QColor("#145662" if pressed else "#1C7383")
            fg_hex, bold = "#FFFFFF", True
            hi = QColor("#0E3E47" if pressed else "#6BBAC6")
            lo = QColor("#6BBAC6" if pressed else "#0E3E47")
        else:
            bg = QColor("#D5E8EC") if pressed else QColor(hover_hex if self._hovered else bg_hex)
            hi = QColor("#4A5058" if pressed else "#FFFFFF")
            lo = QColor("#FFFFFF" if pressed else ("#1C7383" if self._hovered else "#4A5058"))

        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawPolygon(QPolygonF(pts))

        p.setPen(QPen(hi, 1.8))
        p.drawLine(pts[0], pts[1])
        p.drawLine(pts[1], pts[2])
        p.drawLine(pts[4] if self._is_first else pts[5], pts[0])
        p.setPen(QPen(lo, 1.8))
        p.drawLine(pts[2], pts[3])
        p.drawLine(pts[3], pts[4])
        if not self._is_first:
            p.drawLine(pts[4], pts[5])

        font = QFont(self.font())
        font.setBold(bold)
        p.setFont(font)
        p.setPen(QColor(fg_hex))
        shift = 1.0 if pressed else 0.0
        p.drawText(
            QRectF(left_notch + 6.0 + shift, shift, w - left_notch - tip - 10.0, h),
            Qt.AlignCenter,
            self.text(),
        )
        p.end()


class WorkflowStepperBar(QFrame):
    """Top 5-step chevron workflow bar + context-sensitive slicing bar & mismatch banner."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        on_step_clicked: Callable[[str], None] | None = None,
        on_switch_workbench: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("workflowStepperBar")
        self.setStyleSheet(
            "QFrame#workflowStepperBar{background:#FFFFFF;"
            "border-top:1px solid #E6E8EC;border-bottom:2px solid #B0B5BC;}"
        )
        self._language = "zh"
        self._on_step_clicked = on_step_clicked
        self._on_switch_workbench = on_switch_workbench
        self._target_workbench: str | None = None
        self._last_model_id: int | None = None
        self._cached_rec: WorkbenchRecommendation | None = None
        self._glossary_key: tuple[str, int] | None = None
        self.slicing_bar: Any | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 6, 10, 6)
        root.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(-6)
        self._buttons: dict[str, _ChevronStepButton] = {}
        for idx, (key, zh, _en) in enumerate(_STEP_DEFS):
            btn = _ChevronStepButton(zh, self, is_first=(idx == 0))
            btn.clicked.connect(lambda _c=False, k=key: self._handle_step_click(k))
            self._buttons[key] = btn
            row.addWidget(btn)
        row.addStretch(1)
        root.addLayout(row)

        self._banner = QFrame(self)
        self._banner.setVisible(False)
        b_lay = QHBoxLayout(self._banner)
        b_lay.setContentsMargins(10, 4, 10, 4)
        self._banner_label = QLabel("", self._banner)
        self._banner_label.setWordWrap(True)
        self._banner_action = QPushButton("", self._banner)
        self._banner_action.setCursor(Qt.PointingHandCursor)
        self._banner_action.clicked.connect(self._handle_banner_action)
        b_lay.addWidget(self._banner_label, 1)
        b_lay.addWidget(self._banner_action, 0)
        root.addWidget(self._banner)

    def set_language(self, language: str) -> None:
        self._language = "en" if language == "en" else "zh"

    def recommendation_for(self, model: Any | None) -> WorkbenchRecommendation | None:
        if model is None:
            self._last_model_id = None
            self._cached_rec = None
            return None
        if id(model) != self._last_model_id:
            self._last_model_id = id(model)
            self._cached_rec = recommend_workbench_for_step(model)
        return self._cached_rec

    def apply_state(
        self,
        steps: tuple[StepSnapshot, ...],
        *,
        active_key: str = "model",
        mismatch: WorkbenchMismatchNotice | None = None,
        guidance: IssueGuidance | None = None,
    ) -> None:
        is_en = self._language == "en"
        titles = {k: (en if is_en else zh) for k, zh, en in _STEP_DEFS}
        for snap in steps:
            btn = self._buttons.get(snap.key)
            if btn is None:
                continue
            badge = snap.badge_en if is_en else snap.badge_zh
            btn.setText(f"{titles[snap.key]}  {badge}")
            btn.setToolTip(snap.tip_en if is_en else snap.tip_zh)
            btn.set_step_state(snap.state, active=(snap.key == active_key))
            btn.updateGeometry()
        self._update_banner(mismatch=mismatch, guidance=guidance, is_en=is_en)

    def sync_from_window(self, host: Any) -> None:
        from ..i18n_catalog import apply_i18n_to_window, base_ui_language
        from .step_pages import retranslate_docked_sidebar

        raw_lang = str(getattr(host, "language", "en"))
        base_lang = base_ui_language(raw_lang)
        prev_lang = self._language
        self.set_language(base_lang)
        lang_changed = (
            self._language != prev_lang
            or raw_lang != getattr(self, "_last_raw_language", None)
            or not getattr(self, "_lang_synced_once", False)
        )
        self._last_raw_language = raw_lang
        self._lang_synced_once = True
        model = getattr(host, "model", None)
        wb_key = str(getattr(host, "current_workbench_key", "planar"))
        rec = self.recommendation_for(model)

        landing = getattr(host, "import_landing_page", None)
        if landing is not None:
            if lang_changed and hasattr(landing, "set_language"):
                landing.set_language(self._language)
            landing.sync_model(model, rec, self._language)
        for attr in ("step2_hardware_page", "step3_coords_page"):
            sub = getattr(host, attr, None)
            if sub is None:
                continue
            if lang_changed and hasattr(sub, "set_language"):
                sub.set_language(self._language)
            elif getattr(host, "stack", None) is not None and host.stack.currentWidget() is sub:
                sub.refresh_from_host()

        hud = getattr(host, "slice_progress_hud", None)
        if lang_changed and hud is not None and hasattr(hud, "set_language"):
            hud.set_language(self._language)

        if lang_changed:
            for wk in _WORKBENCH_KEYS:
                wb_page = getattr(host, f"{wk}_page", None)
                if wb_page is None:
                    continue
                retranslate_docked_sidebar(wb_page, self._language)
                for picker_attr in (
                    "hub_blades_picker",
                    "tube_picker",
                    "planar_picker",
                    "curve_picker",
                    "rotary_picker",
                ):
                    picker = getattr(wb_page, picker_attr, None)
                    if picker is not None and hasattr(picker, "set_language"):
                        picker.set_language(self._language)

        part_ok, hw_ok, cs_ok = real_setup_flags(host)
        has_result, has_export, first_error = _inspect_active_workbench(host, wb_key)
        active_key = _detect_active_step(host)
        steps = _build_step_snapshots(model is not None, part_ok, hw_ok, cs_ok, has_result, has_export, first_error)

        if self.slicing_bar is not None:
            on_slice_step = active_key == "slice"
            self.slicing_bar.setVisible(on_slice_step)
            if on_slice_step or lang_changed:
                self.slicing_bar.sync(
                    wb_key,
                    None if rec is None else rec.workbench_key,
                    self._language,
                    can_export=bool(has_export or has_result),
                )

        mismatch = (
            check_workbench_mismatch(wb_key, rec)
            if (model is not None and active_key == "slice")
            else None
        )
        guidance = (
            translate_issue_to_guidance(first_error, wb_key, rec)
            if (first_error and active_key == "slice")
            else None
        )
        self.apply_state(steps, active_key=active_key, mismatch=mismatch, guidance=guidance)
        self._sync_glossary(host)
        if raw_lang not in {"zh", "en"} and not getattr(self, "_applying_i18n", False):
            self._applying_i18n = True
            try:
                apply_i18n_to_window(host, raw_lang)
            finally:
                self._applying_i18n = False

    def _sync_glossary(self, host: Any) -> None:
        stack = getattr(host, "stack", None)
        cur_w = None if stack is None else stack.currentWidget()
        if cur_w is None:
            return
        gkey = (self._language, id(cur_w))
        if gkey != self._glossary_key:
            self._glossary_key = gkey
            install_glossary_tooltips(cur_w, self._language)

    def _update_banner(
        self,
        *,
        mismatch: WorkbenchMismatchNotice | None,
        guidance: IssueGuidance | None,
        is_en: bool,
    ) -> None:
        if guidance is not None:
            self._target_workbench = guidance.target_workbench
            title = guidance.title_en if is_en else guidance.title_zh
            sugg = guidance.suggestion_en if is_en else guidance.suggestion_zh
            self._banner.setStyleSheet(
                "QFrame{background:#FFE8E8;border-top:2px solid #808080;border-left:2px solid #808080;"
                "border-right:2px solid #FFFFFF;border-bottom:2px solid #FFFFFF;}"
            )
            self._banner_label.setText(f"✕ {title} — {sugg}")
            self._banner_action.setVisible(self._target_workbench is not None)
            self._banner_action.setText("Switch Workbench" if is_en else "保留模型，一键切换推荐策略")
            self._banner.setVisible(True)
            return
        if mismatch is not None:
            self._target_workbench = mismatch.recommended_key
            bg = "#FFE8E8" if mismatch.blocking else "#FFFFE1"
            self._banner.setStyleSheet(
                f"QFrame{{background:{bg};border-top:2px solid #808080;border-left:2px solid #808080;"
                "border-right:2px solid #FFFFFF;border-bottom:2px solid #FFFFFF;}"
            )
            self._banner_label.setText(mismatch.message_en if is_en else mismatch.message_zh)
            self._banner_action.setVisible(True)
            self._banner_action.setText("Switch Now" if is_en else "保留模型，一键切换")
            self._banner.setVisible(True)
            return
        self._target_workbench = None
        self._banner.setVisible(False)

    def _handle_step_click(self, step_key: str) -> None:
        if self._on_step_clicked is not None:
            self._on_step_clicked(step_key)

    def _handle_banner_action(self) -> None:
        if self._target_workbench and self._on_switch_workbench is not None:
            self._on_switch_workbench(self._target_workbench)


def _step(key: str, cond: bool, ok: tuple[str, str, str, str], fail: tuple[str, str, str, str]) -> StepSnapshot:
    state, b_zh, b_en, tip_zh = ok if cond else fail
    return StepSnapshot(key, state, b_zh, b_en, tip_zh, b_en)


def _build_step_snapshots(
    has_model: bool,
    part_ok: bool,
    hw_ok: bool,
    cs_ok: bool,
    has_result: bool,
    has_export: bool,
    first_error: str | None,
) -> tuple[StepSnapshot, ...]:
    if has_result:
        slice_snap = StepSnapshot("slice", "done", "✓ 已生成", "✓ Ready", "刀路已生成并通过检查", "Toolpath ready")
    elif first_error:
        slice_snap = StepSnapshot("slice", "missing", "✕ 待处理", "✕ Issue", "切片校验发现问题，请看下方提示", "Issue found")
    else:
        slice_snap = StepSnapshot("slice", "optional", "○ 待切片", "○ Pending", "选择切片策略、点选几何并生成刀路", "Configure & slice")

    cs_fail = ("missing", "✕ 必做", "✕ Required", "请确认模型基准原点与转台装夹") if has_model else ("optional", "○ 待导入", "○ Pending", "导入模型后自动对齐底面中心")
    return (
        _step(
            "model", has_model and part_ok,
            ("done", "✓", "✓", "模型与打印零件已就绪"),
            ("missing", "✕ 必做", "✕ Required", "第 1 步：请导入 STEP 模型"),
        ),
        _step(
            "hardware", hw_ok,
            ("done", "✓ 已就绪", "✓ Ready", "机床、喷嘴与耗材已有效配置"),
            ("missing", "✕ 待配置", "✕ Setup", "第 2 步：请确认机床、喷嘴与耗材"),
        ),
        _step(
            "coords", cs_ok,
            ("done", "✓ 已就绪", "✓ Ready", "模型坐标系与转台装夹已有效对齐"),
            cs_fail,
        ),
        slice_snap,
        _step(
            "export", has_export,
            ("done", "✓ 可导出", "✓ Ready", "可逐层预览刀路、运行碰撞仿真并导出 G-code"),
            ("optional", "○ 待导出", "○ Pending", "切片完成后在此仿真并导出 G-code"),
        ),
    )


def _detect_active_step(host: Any) -> str:
    stack = getattr(host, "stack", None)
    if stack is None:
        return "model"
    cur = stack.currentWidget()
    if cur in {getattr(host, "home_page", None), getattr(host, "import_landing_page", None)}:
        return "model"
    if cur is getattr(host, "step2_hardware_page", None):
        return "hardware"
    if cur is getattr(host, "step3_coords_page", None):
        return "coords"
    if cur is getattr(host, "tube_page", None) and getattr(cur, "_common_setup_mode", False):
        return "coords"
    if cur in {getattr(host, "result_page", None), getattr(host, "simulation_page", None)}:
        return "export"
    return "slice"


def _inspect_active_workbench(host: Any, key: str) -> tuple[bool, bool, str | None]:
    page = getattr(host, f"{key}_page", None)
    controller = getattr(page, "controller", None)
    if controller is None or not hasattr(controller, "product_state"):
        return False, False, None

    op_id: str | None = None
    sel_fn = getattr(page, "_selected_operation", None)
    if callable(sel_fn):
        try:
            sel_op = sel_fn()
            if sel_op is not None and hasattr(sel_op, "operation_id"):
                op_id = str(sel_op.operation_id)
        except Exception:
            op_id = None
    if op_id is None:
        ops = getattr(controller, "operations", ()) or ()
        if ops:
            op_id = str(getattr(ops[-1], "operation_id", "") or "") or None

    state = None
    try:
        state = controller.product_state(op_id) if op_id is not None else controller.product_state()
    except TypeError:
        try:
            state = controller.product_state()
        except Exception:
            return False, False, None
    except Exception:
        return False, False, None
    if state is None:
        return False, False, None
    status = str(getattr(state, "status", ""))
    payload = getattr(state, "result_payload", None) or {}
    manifest = payload.get("manifest") if isinstance(payload, dict) else None
    issues = manifest.get("issues", ()) if isinstance(manifest, dict) else ()
    first_err = str(issues[0]) if (status == "error" and issues) else (
        str(payload.get("error")) if (status == "error" and isinstance(payload, dict) and payload.get("error")) else None
    )
    ready = status in {"ready", "warning"}
    exportable = bool(manifest.get("ready_for_export")) if isinstance(manifest, dict) else ready
    if not exportable and op_id is not None and hasattr(controller, "product_result"):
        try:
            res = controller.product_result(op_id)
            if res is not None and bool(getattr(res, "gcode", "")):
                exportable = True
        except Exception:
            pass
    return ready, exportable, first_err


def _hide_redundant_subpage_controls(window: Any) -> None:
    """Hide legacy duplicate sidebars and duplicate open/back buttons inside workbench pages.
    隐藏各子工作台内部重复的“制造设置侧栏”与重复的“返回/打开STEP”按钮，保持一屏一职责。
    """
    for panel in getattr(window, "_setup_panels", {}).values():
        panel.hide()
    for key in _WORKBENCH_KEYS:
        page = getattr(window, f"{key}_page", None)
        if page is None or key == "tube":
            continue
        for btn_attr in ("back_button", "open_button", "open_step_button"):
            btn = getattr(page, btn_attr, None)
            if btn is not None:
                btn.hide()


def _install_step_pages(window: Any, stepper: WorkflowStepperBar, switch_wb: Callable[[str], None]) -> None:
    """Create and register Step 1 / Step 2 / Step 3 pages on *window.stack*."""
    from ..postprocessing.process_gcode import ProcessGCodeSettings
    from ..viewer import ModelViewer
    from .craft_presets import load_last_process_settings
    from .step_pages import (
        ProcessSettingsDialog,
        SlicingModeBar,
        Step1ModelPage,
        Step2HardwarePage,
        Step3CoordinatesPage,
        dock_craft_panel_into_workbench,
    )

    window.process_gcode_settings = load_last_process_settings()
    has_full_shell = hasattr(window, "tube_page") and hasattr(window, "viewer")
    if has_full_shell:
        ensure_default_hardware(window.tube_page.controller)
        _hide_redundant_subpage_controls(window)

    def _interactive_open_dialog() -> None:
        window._interactive_import_pending = True
        window.open_model_dialog()

    def _interactive_load_path(path_str: str) -> None:
        window._interactive_import_pending = True
        if hasattr(window, "start_model_load"):
            window.start_model_load(path_str, prompt_for_unknown_unit=True)

    viewer_factory = getattr(window, "_model_viewer_factory", None) or (ModelViewer if has_full_shell else QWidget)
    landing = Step1ModelPage(
        window,
        viewer=viewer_factory(window),
        on_open_step=_interactive_open_dialog,
        on_load_step_path=_interactive_load_path,
        on_next_step=lambda: _navigate_step(window, stepper, "hardware", switch_wb),
        root_dir=Path(__file__).resolve().parents[3],
    )
    window.import_landing_page = landing
    window.stack.addWidget(landing)

    if has_full_shell:
        hw_page = Step2HardwarePage(
            window,
            host=window,
            on_next_step=lambda: _navigate_step(window, stepper, "coords", switch_wb),
        )
        cs_page = Step3CoordinatesPage(
            window,
            host=window,
            on_next_step=lambda: _navigate_step(window, stepper, "slice", switch_wb),
            on_open_advanced_3d_cs=lambda: _open_advanced_3d_cs(window),
        )
        window.step2_hardware_page = hw_page
        window.step3_coords_page = cs_page
        window.stack.addWidget(hw_page)
        window.stack.addWidget(cs_page)

        def _open_craft() -> None:
            dlg = ProcessSettingsDialog(window, window.process_gcode_settings, getattr(window, "language", "zh"))
            if dlg.exec_() == dlg.Accepted:
                window.process_gcode_settings = dlg.result_settings

        slicing_bar = SlicingModeBar(
            stepper,
            on_select_workbench=switch_wb,
            on_open_process_dialog=_open_craft,
            on_slice_now=lambda: _trigger_active_slice(window, stepper),
            on_export_gcode=lambda: _export_active_gcode(window, stepper),
        )
        slicing_bar.setVisible(False)
        stepper.layout().addWidget(slicing_bar)
        stepper.slicing_bar = slicing_bar

        for wb_key in ("planar", "curve", "freeform", "rotary"):
            wb_page = getattr(window, f"{wb_key}_page", None)
            if wb_page is not None:
                dock_craft_panel_into_workbench(
                    wb_page, window, default_craft_tab=(wb_key == "planar")
                )


def _trigger_active_slice(window: Any, stepper: WorkflowStepperBar) -> None:
    """Trigger slice/generate on the active workbench from the pinned top-right Slice button.
    从右上角常驻“开始切片”按钮直接触发当前工作台的应用与生成刀路，并在底部播报实时进度。
    """
    from .preflight import run_pre_slice_preflight

    is_en = str(getattr(window, "language", "zh")).lower().startswith("en")
    wb_key = str(getattr(window, "current_workbench_key", "planar"))
    page = getattr(window, f"{wb_key}_page", None)
    if page is None:
        return
    hud = getattr(window, "slice_progress_hud", None)
    if hud is not None and hasattr(hud, "set_language"):
        hud.set_language("en" if is_en else "zh")
    wb_zh, wb_en = WORKBENCH_DISPLAY.get(wb_key, (wb_key, wb_key))
    wb_name = wb_en if is_en else wb_zh

    # 切片前通用快速自检（<50 ms）：发现配置/尺寸/选区问题立刻提示，绝不等算完才报错！
    check = run_pre_slice_preflight(window, wb_key)
    if not check.ok:
        if hud is not None:
            hud.setVisible(True)
            hud.finish_error(check.summary, check.detail)
        bar = getattr(window, "statusBar", None)
        if callable(bar):
            bar().showMessage(
                (f"Preflight check failed: {check.summary}" if is_en else f"切片前自检未通过：{check.summary}"),
                5000,
            )
        return

    if hud is not None:
        hud.start_slicing(wb_name)

    # 统一一键准备逻辑：若工作台提供可视化选区自动准备方法（Tube / Planar / Curve / Rotary），先自动建操作并应用几何选区。
    ctrl = getattr(page, "controller", None)
    create_btn = getattr(page, "create_button", None)
    auto_prepare = getattr(page, "auto_prepare_for_slice", None)
    auto_prepared = False
    if callable(auto_prepare):
        if hud is not None:
            hud.set_stage(
                6,
                f"⚙ [1/5] Auto-applying [{wb_name}] geometry & process..."
                if is_en
                else f"⚙ [1/5] 正在自动应用【{wb_name}】几何选区与工艺参数...",
            )
        try:
            auto_prepared = bool(auto_prepare())
        except Exception:
            auto_prepared = False

    if not auto_prepared:
        # 若平面工作台尚未创建操作，自动以当前默认实体新建一次操作，实现第三方零件一键开切。
        if wb_key == "planar" and ctrl is not None and not getattr(ctrl, "operations", None):
            if create_btn is not None and create_btn.isEnabled():
                create_btn.click()

        # 若自由曲面工作台已由轮毂/叶片选择器识别出选区但输入框被刷新清空，自动补回再应用。
        if wb_key == "freeform":
            picker = getattr(page, "hub_blades_picker", None)
            latest_json = str(getattr(picker, "latest_json", "")) if picker is not None else ""
            if latest_json and not page.solid_geometry_edit.text().strip():
                page.solid_geometry_edit.setText(latest_json)
            if ctrl is not None and not getattr(ctrl, "operations", None) and create_btn is not None and create_btn.isEnabled():
                create_btn.click()
                if latest_json:
                    page.solid_geometry_edit.setText(latest_json)

    gen_btn = getattr(page, "operation_generate_button", None) if wb_key == "tube" else getattr(page, "generate_button", None)
    apply_btn = getattr(page, "operation_apply_button", None) if wb_key == "tube" else getattr(page, "apply_button", None)
    if not auto_prepared and apply_btn is not None and apply_btn.isEnabled():
        if hud is not None:
            hud.set_stage(
                6,
                f"⚙ [1/5] Applying [{wb_name}] geometry & process..."
                if is_en
                else f"⚙ [1/5] 正在应用【{wb_name}】几何选区与工艺参数...",
            )
        apply_btn.click()

    if gen_btn is not None and gen_btn.isEnabled():
        if hud is not None:
            hud.set_stage(
                8,
                (
                    f"⚙ [1/5] Computing [{wb_name}] 5-axis toolpath..."
                    if is_en
                    else f"⚙ [1/5] 正在后台计算【{wb_name}】五轴切片刀路..."
                ),
                (
                    "UI stays responsive; click Cancel anytime..."
                    if is_en
                    else "窗口保持响应，可随时点击右侧取消..."
                ),
            )
        gen_btn.click()
        ready, _exp, err = _inspect_active_workbench(window, wb_key)
        last_err = getattr(page, "_last_error", None)
        if hud is not None:
            if ready:
                hud.finish_success(
                    f"[{wb_name}] Slicing complete! Toolpath rendered in 3D viewport"
                    if is_en
                    else f"【{wb_name}】切片完成！刀路已渲染到 3D 视口"
                )
            elif last_err or err:
                hud.finish_error(str(last_err or err))
            else:
                hud.finish_success(
                    f"[{wb_name}] Slicing pipeline finished"
                    if is_en
                    else f"【{wb_name}】切片流程已执行完毕"
                )
    else:
        reason = getattr(page, "_last_error", None) or (
            "Select geometry (hub/blades/edges/faces) on the left and ensure parameters are valid"
            if is_en
            else "请先在左侧选定切片几何（轮毂/叶片/边/面）并确保参数有效"
        )
        if hud is not None:
            hud.finish_error(str(reason))
        bar = getattr(window, "statusBar", None)
        if callable(bar):
            bar().showMessage(
                (f"Cannot start slicing: {reason}" if is_en else f"无法开始切片：{reason}"),
                5000,
            )
    stepper.sync_from_window(window)


def _default_export_directory(window: Any) -> Path:
    """Return the folder containing the loaded model file, or current working dir as fallback."""
    from pathlib import Path

    model = getattr(window, "model", None)
    source_path = getattr(model, "source_path", None) if model is not None else None
    if source_path:
        try:
            parent = Path(str(source_path)).expanduser().resolve().parent
            if parent.is_dir():
                return parent
        except OSError:
            pass
    return Path.cwd()


def _resolve_active_export_target(window: Any) -> tuple[Any, Any, str, Any] | None:
    """Locate `(page, controller, operation_id, result)` for the active workbench's ready slice."""
    wb_key = str(getattr(window, "current_workbench_key", "planar"))
    page = getattr(window, f"{wb_key}_page", None)
    if page is None:
        return None
    ctrl = getattr(page, "controller", None)
    if ctrl is None:
        return None
    sel_fn = getattr(page, "_selected_operation", None)
    selected_op = sel_fn() if callable(sel_fn) else None
    candidates: list[str] = []
    if selected_op is not None and hasattr(selected_op, "operation_id"):
        candidates.append(str(selected_op.operation_id))
    for op in getattr(ctrl, "operations", ()):
        op_id = str(getattr(op, "operation_id", ""))
        if op_id and op_id not in candidates:
            candidates.append(op_id)
    for op_id in candidates:
        res = ctrl.product_result(op_id) if hasattr(ctrl, "product_result") else None
        if res is not None and getattr(res, "gcode", ""):
            return page, ctrl, op_id, res
    return None


def _export_active_gcode(window: Any, stepper: WorkflowStepperBar) -> None:
    """Prompt for a destination folder (defaulting to the model's folder) and export G-code."""
    from pathlib import Path
    from threading import Event
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QFileDialog, QMessageBox

    from ..postprocessing.artifact_io import write_gcode_streaming
    from ..postprocessing.indexed_tube import GenerationCancelled
    from .background_runner import _ProgressBridge, run_in_background_thread

    is_en = str(getattr(window, "language", "zh")).lower().startswith("en")
    target_info = _resolve_active_export_target(window)
    if target_info is None:
        QMessageBox.information(
            window,
            "No G-code to Export" if is_en else "暂无可导出的 G-code",
            "No completed slice result on the current workbench. Click [▶ Slice Now] first."
            if is_en
            else "当前工作台还没有已完成的切片结果，请先点击【▶ 开始切片】。",
        )
        return

    page, ctrl, op_id, result = target_info
    default_dir = _default_export_directory(window)
    model = getattr(window, "model", None)
    source_path = getattr(model, "source_path", None) if model is not None else None
    stem = Path(str(source_path)).stem if source_path else op_id
    safe_stem = "".join(ch if ch not in '<>:"/\\|?*' else "_" for ch in stem).strip() or op_id

    default_file = default_dir / f"{safe_stem}.gcode"
    chosen, _ = QFileDialog.getSaveFileName(
        window,
        "Export G-code (Save As)" if is_en else "导出 G-code（另存为）",
        str(default_file),
        "G-code Files (*.gcode *.nc);;All Files (*.*)"
        if is_en
        else "G-code 文件 (*.gcode *.nc);;所有文件 (*.*)",
    )
    if not chosen:
        return

    direct_gcode_path = Path(chosen)
    if direct_gcode_path.suffix.lower() not in {".gcode", ".nc"}:
        direct_gcode_path = direct_gcode_path.with_suffix(".gcode")
    direct_gcode_path.parent.mkdir(parents=True, exist_ok=True)
    gcode_text = str(getattr(result, "gcode", ""))
    bundle_dir = direct_gcode_path.parent / f"{direct_gcode_path.stem}_5axis_export"

    cancel_event = Event()
    hud = getattr(window, "slice_progress_hud", None)
    if hud is not None and hasattr(hud, "set_language"):
        hud.set_language("en" if is_en else "zh")
    bridge: _ProgressBridge | None = None
    progress_cb: Callable[[int, str, str], None] | None = None
    if hud is not None:
        hud.start_export(direct_gcode_path.name, on_cancel=cancel_event.set)
        bridge = _ProgressBridge(window)
        bridge.progress.connect(hud.set_real_progress, Qt.QueuedConnection)
        progress_cb = bridge.progress.emit

    can_export_bundle = bool(
        getattr(result, "exportable", getattr(result, "offline_exportable", False))
    )

    def _run_export() -> tuple[bool, str]:
        write_gcode_streaming(
            direct_gcode_path,
            gcode_text,
            cancelled=cancel_event.is_set,
            progress_callback=progress_cb,
            stage_title=(
                "⚙ [1/5] Writing ready-to-print G-code file..."
                if is_en
                else "⚙ [1/5] 正在写入直接可用的 G-code 文件..."
            ),
            base_pct=2,
            span_pct=8,
        )
        bundle_exported = False
        bundle_note = ""
        if can_export_bundle and hasattr(ctrl, "export_operation_product"):
            try:
                ctrl.export_operation_product(
                    op_id,
                    str(bundle_dir),
                    cancelled=cancel_event.is_set,
                    progress_callback=progress_cb,
                )
                bundle_exported = True
            except GenerationCancelled:
                raise
            except TypeError:
                # Fallback for custom/mock controllers without progress_callback kwargs
                ctrl.export_operation_product(op_id, str(bundle_dir))
                bundle_exported = True
            except Exception as exc:
                bundle_note = (
                    f"\n(Note: full verification bundle was not written: {exc})"
                    if is_en
                    else f"\n（注：完整校验包未写入：{exc}）"
                )
        return bundle_exported, bundle_note

    try:
        bundle_exported, bundle_note = run_in_background_thread(_run_export, parent=window)
        summary = (
            f"G-code exported: {direct_gcode_path}" if is_en else f"G-code 已导出：{direct_gcode_path}"
        )
        if bundle_exported:
            detail = (
                f"G-code file:\n{direct_gcode_path}\n\nFull 5-axis export bundle:\n{bundle_dir}"
                if is_en
                else f"G-code 文件：\n{direct_gcode_path}\n\n完整五轴导出包：\n{bundle_dir}"
            )
        else:
            detail = (
                f"G-code file:\n{direct_gcode_path}{bundle_note}"
                if is_en
                else f"G-code 文件：\n{direct_gcode_path}{bundle_note}"
            )
        bar = getattr(window, "statusBar", None)
        if callable(bar):
            bar().showMessage(summary, 8000)
        if hud is not None:
            hud.finish_export_success(
                (
                    f"G-code export complete: {direct_gcode_path.name}"
                    if is_en
                    else f"G-code 导出完成：{direct_gcode_path.name}"
                ),
                (
                    f"Saved to: {direct_gcode_path}"
                    + (f" (including bundle {bundle_dir.name})" if bundle_exported else "")
                )
                if is_en
                else (
                    f"已保存到：{direct_gcode_path}"
                    + (f"（含完整校验包 {bundle_dir.name}）" if bundle_exported else "")
                ),
            )
        QMessageBox.information(
            window, "G-code Exported" if is_en else "G-code 导出成功", detail
        )
    except GenerationCancelled:
        if hud is not None:
            hud.finish_export_error(
                "Export cancelled" if is_en else "已取消导出",
                "Existing files were preserved; no incomplete bundle written."
                if is_en
                else "已保留目标目录原有文件，未写入不完整的导出包。",
            )
    except Exception as exc:
        if hud is not None:
            hud.finish_export_error(str(exc))
        QMessageBox.warning(
            window,
            "G-code Export Failed" if is_en else "G-code 导出失败",
            f"An error occurred during export:\n{exc}" if is_en else f"导出过程中发生错误：\n{exc}",
        )
    finally:
        if bridge is not None:
            bridge.deleteLater()
    stepper.sync_from_window(window)


def _open_advanced_3d_cs(window: Any) -> None:
    if hasattr(window, "tube_page"):
        window.tube_page.set_common_setup_mode(True)
        if hasattr(window.tube_page, "set_advanced_cs_mode"):
            window.tube_page.set_advanced_cs_mode(True)
        window.tube_page.select_setup_node("model_cs")
        window.stack.setCurrentWidget(window.tube_page)


def _navigate_step(
    window: Any,
    stepper: WorkflowStepperBar,
    step_key: str,
    switch_wb: Callable[[str], None],
) -> None:
    landing = getattr(window, "import_landing_page", None)
    if step_key == "model" and landing is not None:
        window.stack.setCurrentWidget(landing)
    elif step_key == "hardware" and hasattr(window, "step2_hardware_page"):
        window.step2_hardware_page.refresh_from_host()
        window.stack.setCurrentWidget(window.step2_hardware_page)
    elif step_key == "coords" and hasattr(window, "step3_coords_page"):
        window.step3_coords_page.refresh_from_host()
        window.stack.setCurrentWidget(window.step3_coords_page)
    elif step_key == "export":
        if hasattr(window, "result_page"):
            window.stack.setCurrentWidget(window.result_page)
        elif hasattr(window, "open_simulation_page"):
            window.open_simulation_page()
    else:  # slice
        model = getattr(window, "model", None)
        if model is None:
            if landing is not None:
                window.stack.setCurrentWidget(landing)
            window._interactive_import_pending = True
            window.open_model_dialog()
        else:
            auto_initialize_model_setup(window, model)
            rec = stepper.recommendation_for(model)
            on_non_wb = window.stack.currentWidget() in {
                getattr(window, "home_page", None),
                landing,
                getattr(window, "step2_hardware_page", None),
                getattr(window, "step3_coords_page", None),
            }
            if on_non_wb and rec is not None:
                switch_wb(rec.workbench_key)
            else:
                switch_wb(str(getattr(window, "current_workbench_key", "planar")))
    stepper.sync_from_window(window)


def attach_workflow_stepper(window: Any) -> WorkflowStepperBar:
    """Mount the 5-step chevron bar and clean dedicated step pages onto *window*."""
    from .. import workbench_navigation
    from .slice_progress_hud import SliceProgressHUD

    def _switch_to(target_key: str) -> None:
        if hasattr(window, "tube_page") and target_key == "tube":
            window.tube_page.set_common_setup_mode(False)
            if hasattr(window.tube_page, "set_step4_slicing_mode"):
                window.tube_page.set_step4_slicing_mode(True)
        enter = getattr(window, "enter_workbench", None)
        if callable(enter):
            enter(target_key)
        stepper.sync_from_window(window)

    def _cancel_active_slice() -> None:
        wb_key = str(getattr(window, "current_workbench_key", "planar"))
        page = getattr(window, f"{wb_key}_page", None)
        cancel_btn = getattr(page, "cancel_button", None)
        if cancel_btn is not None and cancel_btn.isEnabled():
            cancel_btn.click()
        if hasattr(window, "slice_progress_hud"):
            is_en = str(getattr(window, "language", "zh")).lower().startswith("en")
            window.slice_progress_hud.finish_error(
                "Slicing cancelled by user" if is_en else "用户已手动取消切片"
            )

    container = QWidget(window)
    layout = QVBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    stepper = WorkflowStepperBar(
        container,
        on_step_clicked=lambda k: _navigate_step(window, stepper, k, _switch_to),
        on_switch_workbench=_switch_to,
    )
    _install_step_pages(window, stepper, _switch_to)
    hud = SliceProgressHUD(
        container,
        on_cancel=_cancel_active_slice,
        on_go_export=lambda: _navigate_step(window, stepper, "export", _switch_to),
        on_export_gcode=lambda: _export_active_gcode(window, stepper),
    )
    window.slice_progress_hud = hud
    layout.addWidget(stepper, 0)
    layout.addWidget(window.stack, 1)
    layout.addWidget(hud, 0)
    window.setCentralWidget(container)
    workbench_navigation.track_page_history(window)
    window.stack.currentChanged.connect(lambda _idx: stepper.sync_from_window(window))
    return stepper


__all__ = ["StepSnapshot", "WorkflowStepperBar", "attach_workflow_stepper"]
