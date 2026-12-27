"""Clean Step 5 5-Axis Motion & Collision Simulation page built on PrusaSlicer OpenGLViewer.

Focused strictly on attitude singularity and collision verification:
- Uses OpenGLModelViewer with PrusaSlicer 3D volumetric beads + floating Slicing Result HUD
  (zero duplicate visibility or decorative parameter clutter)
- Renders live 3D 5-axis XYZAC machine (frame, Y gantry, A cradle, C table, real R-Z nozzle)
- Accepts G-code automatically from Step 4 slicing OR imported existing ``.gcode`` files
- Owns its own dedicated bottom Simulation Calculation Status Bar (distinct from Step 4's slice HUD)
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PyQt5.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..gcode_preview import ROLE_LABELS_EN, ROLE_LABELS_ZH, ROLE_NAMES, GCodePreview, load_gcode
from ..opengl_viewer import OpenGLModelViewer
from ..simulation.quick_sim_engine import (
    QuickSimCancelled,
    QuickSimReport,
    SimIssue,
    run_quick_simulation,
)
from ..theme import LIGHT_THEME

_PLAY_SPEEDS: tuple[tuple[str, int], ...] = (
    ("1×", 1),
    ("5×", 5),
    ("20×", 20),
    ("100×", 100),
)


class _SimWorker(QThread):
    progressed = pyqtSignal(int, str)
    finished_report = pyqtSignal(object, object)

    def __init__(
        self,
        preview: GCodePreview,
        machine_profile: Any | None,
        nozzle_profile: Any | None,
        cancel_event: threading.Event,
        architecture: str = "corexy_ac",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._preview = preview
        self._machine_profile = machine_profile
        self._nozzle_profile = nozzle_profile
        self._cancel = cancel_event
        self._architecture = architecture

    def run(self) -> None:
        try:
            report = run_quick_simulation(
                self._preview,
                machine_profile=self._machine_profile,
                nozzle_profile=self._nozzle_profile,
                architecture=self._architecture,
                progress=self.progressed.emit,
                is_cancelled=self._cancel.is_set,
            )
            self.finished_report.emit(report, None)
        except QuickSimCancelled:
            self.finished_report.emit(None, "cancelled")
        except Exception as exc:
            self.finished_report.emit(None, f"{type(exc).__name__}: {exc}")


class SimStatusBar(QFrame):
    """Dedicated bottom simulation calculation status bar belonging solely to Step 5."""

    def __init__(self, parent: QWidget, *, on_cancel: Callable[[], None]) -> None:
        super().__init__(parent)
        self.setObjectName("simStatusBar")
        self._language = "en"
        self._started, self._state = 0.0, "idle"
        self._last_report: QuickSimReport | None = None
        self.setStyleSheet(
            "QFrame#simStatusBar {"
            "  background-color: #EEF0F3; border-top: 2px solid #FFFFFF;"
            "  border-bottom: 1px solid #8A919A;"
            "}"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 6, 12, 6)
        root.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.stage_label = QLabel("", self)
        self.stage_label.setStyleSheet("font-weight: 700; color: #111418; font-size: 12px;")
        self.elapsed_label = QLabel("", self)
        self.elapsed_label.setStyleSheet(
            "font-family: Consolas, monospace; font-size: 11px; color: #4E555E;"
        )
        self.cancel_btn = QPushButton("", self)
        self.cancel_btn.setFixedHeight(22)
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(on_cancel)
        top.addWidget(self.stage_label, 1)
        top.addWidget(self.elapsed_label, 0)
        top.addWidget(self.cancel_btn, 0)
        root.addLayout(top)

        bot = QHBoxLayout()
        bot.setSpacing(8)
        self.progress = QProgressBar(self)
        self.progress.setFixedHeight(14)
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setStyleSheet(
            "QProgressBar { background: #FFFFFF; border: 1px solid #7C828A; }"
            f"QProgressBar::chunk {{ background: {LIGHT_THEME.primary}; }}"
        )
        self.percent_label = QLabel("0%", self)
        self.percent_label.setFixedWidth(36)
        self.percent_label.setStyleSheet(
            "font-family: Consolas, monospace; font-size: 11px; font-weight: 700; color: #145562;"
        )
        self.detail_label = QLabel("", self)
        self.detail_label.setStyleSheet("font-size: 11px; color: #363C44;")
        bot.addWidget(self.progress, 2)
        bot.addWidget(self.percent_label, 0)
        bot.addWidget(self.detail_label, 3)
        root.addLayout(bot)

        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._tick)
        self.set_idle()

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import base_ui_language, normalize_language_code

        self._locale = normalize_language_code(language)
        self._language = base_ui_language(self._locale)
        is_en = self._language == "en"
        self.cancel_btn.setText("Cancel" if is_en else "取消检查")
        if self._state == "idle":
            self.set_idle()
        elif self._state == "done" and self._last_report is not None:
            self.finish_report(self._last_report)
        elif self._state == "running":
            self.stage_label.setText(
                "Running 5-axis singularity & collision simulation..."
                if is_en
                else "正在执行五轴奇异点与碰撞仿真计算..."
            )
            self.detail_label.setText(
                "Checking rotary pole flips, axis limits, table clearance, and deposited material."
                if is_en
                else "正在检查旋转奇异点、轴限位、转台干涉与已沉积材料碰撞。"
            )

    def set_idle(self) -> None:
        self._state = "idle"
        self._last_report = None
        self._timer.stop()
        self.cancel_btn.setVisible(False)
        self.progress.setValue(0)
        self.percent_label.setText("0%")
        self.elapsed_label.setText("")
        is_en = self._language == "en"
        self.stage_label.setText(
            "Simulation ready: click [Run Simulation Check] to verify singularities & collisions."
            if is_en
            else "仿真就绪：点击左侧【▶ 开始仿真检查】，执行奇异点与喷嘴碰撞核验。"
        )
        self.detail_label.setText("")

    def start_running(self) -> None:
        self._state = "running"
        self._last_report = None
        self._started = time.perf_counter()
        self.progress.setValue(5)
        self.percent_label.setText("5%")
        self.cancel_btn.setVisible(True)
        self.elapsed_label.setText("0.0s")
        is_en = self._language == "en"
        self.stage_label.setText(
            "Running 5-axis singularity & collision simulation..."
            if is_en
            else "正在执行五轴奇异点与碰撞仿真计算..."
        )
        self.detail_label.setText(
            "Checking rotary pole flips, axis limits, table clearance, and deposited material."
            if is_en
            else "正在检查旋转奇异点、轴限位、转台干涉与已沉积材料碰撞。"
        )
        self._timer.start()

    def update_stage(self, pct: int, stage_code: str) -> None:
        clamped = max(0, min(100, int(pct)))
        self.progress.setValue(clamped)
        self.percent_label.setText(f"{clamped}%")
        is_en = self._language == "en"
        labels = {
            "extract": ("Extracting 5-axis motion trajectory...", "正在提取五轴运动轨迹..."),
            "singularity": ("Checking singularities & axis limits...", "正在检测奇异点与轴限位..."),
            "collision": (
                "Running C++17 nozzle collision check...",
                "正在执行 C++17 喷嘴与材料碰撞检测...",
            ),
            "done": ("Finalizing simulation report...", "正在汇总仿真核验报告..."),
        }
        en_t, zh_t = labels.get(stage_code, ("Simulating...", "仿真计算中..."))
        self.stage_label.setText(en_t if is_en else zh_t)

    def finish_report(self, report: QuickSimReport) -> None:
        self._state = "done"
        self._last_report = report
        self._timer.stop()
        self.cancel_btn.setVisible(False)
        self.progress.setValue(100)
        self.percent_label.setText("100%")
        self.elapsed_label.setText(f"{report.elapsed_s:.2f}s")
        is_en = self._language == "en"
        if report.status == "pass":
            self.stage_label.setText(
                f"✓ Simulation PASSED ({report.checked_steps:,} steps: 0 singularities, 0 collisions, 0 limits)"
                if is_en
                else f"✓ 仿真核验通过（共 {report.checked_steps:,} 步：0 奇异点、0 碰撞、0 超限）"
            )
            self.detail_label.setText(
                f"A=[{report.a_range[0]:.1f}°, {report.a_range[1]:.1f}°], C=[{report.c_range[0]:.1f}°, {report.c_range[1]:.1f}°]"
            )
        else:
            self.stage_label.setText(
                f"✕ Issues found: {report.singularity_count} singularities, {report.collision_count} collisions, {report.limit_count} limits"
                if is_en
                else f"✕ 检出异常：{report.singularity_count} 处奇异点、{report.collision_count} 处碰撞、{report.limit_count} 处超限"
            )
            self.detail_label.setText(
                "Click any event on the left to jump nozzle & machine to that pose."
                if is_en
                else "点击左侧异常事件列表，即可定位喷嘴与机床到对应冲突姿态。"
            )

    def finish_error(self, message: str) -> None:
        self._state = "error"
        self._last_report = None
        self._timer.stop()
        self.cancel_btn.setVisible(False)
        self.stage_label.setText(message)
        self.detail_label.setText("")

    def _tick(self) -> None:
        self.elapsed_label.setText(f"{time.perf_counter() - self._started:.1f}s")


def _format_source_tag(
    source_label: str,
    arch: str,
    hardware_config: Any | None,
    language: str,
) -> str:
    from ..manufacturing.machine_catalog import FIRMWARE_SPECS

    fw_key = getattr(hardware_config, "firmware_key", "") if hardware_config is not None else ""
    fw_spec = FIRMWARE_SPECS.get(fw_key)
    fw_tag = (
        ""
        if fw_spec is None
        else f" · {fw_spec.title_en if language == 'en' else fw_spec.title_zh}"
    )
    return f"{source_label} [{arch}{fw_tag}]" if source_label else f"[{arch}{fw_tag}]"


def _resolve_sim_machine_config(
    machine_profile: Any | None,
    hardware_config: Any | None,
    source_label: str,
    language: str,
) -> tuple[str, float, dict[str, Any], str]:
    from ..manufacturing.machine_catalog import infer_machine_architecture
    from ..simulation.custom_machine_loader import load_custom_machine_meshes

    arch = infer_machine_architecture(machine_profile, hardware_config)
    custom_meshes: dict[str, Any] = {}
    if hardware_config is not None and getattr(hardware_config, "has_custom_cad", False):
        custom_meshes, _warns = load_custom_machine_meshes(hardware_config)
    pivot_arm = (
        float(getattr(hardware_config, "head_pivot_arm_mm", 42.0))
        if hardware_config is not None
        else 42.0
    )
    label = _format_source_tag(source_label, arch, hardware_config, language)
    return arch, pivot_arm, custom_meshes, label


def _extract_tilt_from_row(rot: Any, row_idx: int, cols: int, architecture: str) -> float:
    raw_a = float(rot[row_idx, 0]) if cols >= 1 else 0.0
    a_ok = raw_a == raw_a
    if architecture == "head_table_bc" and cols >= 2:
        raw_b = float(rot[row_idx, 1])
        if raw_b == raw_b and (abs(raw_b) > 1e-6 or not (a_ok and abs(raw_a) > 1e-6)):
            return raw_b
    return raw_a if a_ok else 0.0


def _extract_step_pose(
    preview: GCodePreview, step_idx: int, architecture: str = "corexy_ac"
) -> tuple[tuple[float, float, float], float, float, int, str]:
    ta = preview.timeline_arrays
    if ta is not None and ta.count > 0:
        i = max(0, min(ta.count - 1, int(step_idx)))
        end = (float(ta.ends[i, 0]), float(ta.ends[i, 1]), float(ta.ends[i, 2]))
        rot = ta.rotary_ends
        cols = int(rot.shape[1]) if rot.ndim == 2 else 0
        a_deg = _extract_tilt_from_row(rot, i, cols, architecture)
        raw_c = float(rot[i, 2]) if cols >= 3 else 0.0
        c_deg = raw_c if raw_c == raw_c else 0.0
        rc = int(ta.role_codes[i])
        role = ROLE_NAMES[rc] if 0 <= rc < len(ROLE_NAMES) else "unknown"
        return end, a_deg, c_deg, int(ta.layers[i]), role
    seq: Any = preview.timeline if preview.timeline else preview.segments
    if not seq:
        return (0.0, 0.0, 0.0), 0.0, 0.0, 0, "unknown"
    s = seq[max(0, min(len(seq) - 1, int(step_idx)))]
    tilt = (
        float(s.rotary_end.get("B", s.rotary_end.get("A", 0.0)))
        if architecture == "head_table_bc"
        else float(s.rotary_end.get("A", 0.0))
    )
    return (
        s.end,
        tilt,
        float(s.rotary_end.get("C", 0.0)),
        int(s.layer),
        s.extrusion_role,
    )


def _retranslate_step5_dynamic(page: Any) -> None:
    page._refresh_source_label()
    page._refresh_verdict_labels()
    if page._report is not None:
        row = page.issue_list.currentRow()
        page._populate_issue_list(page._report)
        if 0 <= row < page.issue_list.count():
            page.issue_list.setCurrentRow(row)
    if page._preview is not None and page._step_count > 0:
        idx = max(0, min(page._step_count - 1, page.step_slider.value()))
        tcp, a_deg, c_deg, layer, role = _extract_step_pose(
            page._preview, idx, page._architecture
        )
        page._refresh_pose_readout(idx, tcp=tcp, a_deg=a_deg, c_deg=c_deg, layer=layer, role=role)
    else:
        page._refresh_pose_readout(page.step_slider.value())


def _build_verdict_section(page: Any, panel: QFrame, lay: QVBoxLayout) -> None:
    page.verdict_heading = QLabel(panel)
    page.verdict_heading.setStyleSheet("font-weight: 700; color: #111418; font-size: 12px; margin-top: 4px;")
    lay.addWidget(page.verdict_heading)
    page.sing_label, page.coll_label, page.limit_label = QLabel(panel), QLabel(panel), QLabel(panel)
    for lbl in (page.sing_label, page.coll_label, page.limit_label):
        lbl.setStyleSheet("background: #FFFFFF; border: 1px solid #D0D5DC; padding: 4px 6px; font-size: 11px;")
        lay.addWidget(lbl)
    page.issues_heading = QLabel(panel)
    page.issues_heading.setStyleSheet("font-weight: 700; color: #111418; font-size: 12px; margin-top: 4px;")
    page.issue_list = QListWidget(panel)
    page.issue_list.setStyleSheet("QListWidget { background: #FFFFFF; border: 1px solid #C2C7CE; font-size: 11px; }")
    page.issue_list.itemClicked.connect(page._on_issue_clicked)
    lay.addWidget(page.issues_heading)
    lay.addWidget(page.issue_list, 1)
    from .step5_repair_panel import SimLimitRepairCard

    page.repair_card = SimLimitRepairCard(
        panel,
        on_apply_repair=page._apply_repair_action,
        on_restore=page._restore_original_toolpath,
    )
    lay.addWidget(page.repair_card, 0)


def _build_left_panel(page: Any) -> QFrame:
    panel = QFrame(page)
    panel.setObjectName("simLeftPanel")
    panel.setFixedWidth(284)
    panel.setStyleSheet("QFrame#simLeftPanel { background: #F5F6F8; border: 1px solid #C2C7CE; }")
    lay = QVBoxLayout(panel)
    lay.setContentsMargins(10, 10, 10, 10)
    lay.setSpacing(8)
    page.source_heading = QLabel(panel)
    page.source_heading.setStyleSheet("font-weight: 700; color: #111418; font-size: 12px;")
    page.source_value = QLabel(panel)
    page.source_value.setWordWrap(True)
    page.source_value.setStyleSheet("background: #FFFFFF; border: 1px solid #C2C7CE; padding: 5px; font-size: 11px;")
    lay.addWidget(page.source_heading)
    lay.addWidget(page.source_value)
    import_row = QHBoxLayout()
    import_row.setSpacing(6)
    page.import_gcode_btn, page.import_step_btn = QPushButton(panel), QPushButton(panel)
    page.import_gcode_btn.clicked.connect(page.open_gcode_dialog)
    page.import_step_btn.clicked.connect(page._handle_import_step)
    import_row.addWidget(page.import_gcode_btn)
    import_row.addWidget(page.import_step_btn)
    lay.addLayout(import_row)
    page.run_sim_btn = QPushButton(panel)
    page.run_sim_btn.setObjectName("primaryButton")
    page.run_sim_btn.setMinimumHeight(34)
    page.run_sim_btn.clicked.connect(page.start_simulation)
    page.export_btn = QPushButton(panel)
    page.export_btn.setMinimumHeight(30)
    page.export_btn.clicked.connect(page._handle_export)
    lay.addWidget(page.run_sim_btn)
    lay.addWidget(page.export_btn)
    _build_verdict_section(page, panel, lay)
    page.pose_label = QLabel(panel)
    page.pose_label.setWordWrap(True)
    page.pose_label.setStyleSheet(
        "background: #EEF0F3; border: 1px solid #C2C7CE; padding: 5px; "
        "font-family: Consolas, monospace; font-size: 11px; color: #111418;"
    )
    lay.addWidget(page.pose_label)
    return panel


class Step5SimulationPage(QWidget):
    """Minimal, focused Step 5 5-Axis Simulation & Export workbench."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        on_export_gcode: Callable[[], None] | None = None,
        on_import_step: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("step5SimulationPage")
        self._language = "en"
        self._on_export_gcode = on_export_gcode
        self._on_import_step = on_import_step
        self._preview: GCodePreview | None = None
        self._orig_preview: GCodePreview | None = None
        self._orig_gcode_text: str | None = None
        self._repaired_gcode_text: str | None = None
        self._is_repaired = False
        self._model: Any | None = None
        self._machine_profile: Any | None = None
        self._nozzle_profile: Any | None = None
        self._hardware_config: Any | None = None
        self._architecture = "corexy_ac"
        self._raw_source_label = ""
        self._source_label_text = ""
        self._gcode_path: Path | None = None
        self._report: QuickSimReport | None = None
        self._worker: _SimWorker | None = None
        self._cancel_event = threading.Event()
        self._handoff_sig: tuple[Any, ...] | None = None
        self._handoff_model_id: int | None = None
        self._step_count = 0

        self.viewer = OpenGLModelViewer(self)
        self.viewer._prusa.machine.enabled = True
        self.viewer.set_grid_visible(False)
        self.viewer.set_quality_mode("interactive")

        self._play_timer = QTimer(self)
        self._play_timer.setInterval(33)
        self._play_timer.timeout.connect(self._advance_playback)

        self._build_ui()
        self.set_language("en")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(8, 8, 8, 6)
        body.setSpacing(8)
        body.addWidget(_build_left_panel(self), 0)
        body.addWidget(self._build_center_panel(), 1)
        root.addLayout(body, 1)

        self.sim_status_bar = SimStatusBar(self, on_cancel=self.cancel_simulation)
        root.addWidget(self.sim_status_bar, 0)

    def _build_center_panel(self) -> QWidget:
        wrap = QWidget(self)
        lay = QVBoxLayout(wrap)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.fit_btn = QPushButton("FIT", wrap)
        self.fit_btn.setFixedWidth(56)
        self.fit_btn.clicked.connect(self.viewer.fit_view)
        self.iso_btn = QPushButton("ISO", wrap)
        self.iso_btn.setFixedWidth(56)
        self.iso_btn.clicked.connect(self.viewer.home_view)
        self.progressive_check = QCheckBox(wrap)
        self.progressive_check.setChecked(False)
        self.progressive_check.toggled.connect(self._on_progressive_toggled)
        self.machine_check = QCheckBox(wrap)
        self.machine_check.setChecked(True)
        self.machine_check.toggled.connect(self._on_machine_toggled)
        bar.addWidget(self.fit_btn)
        bar.addWidget(self.iso_btn)
        bar.addSpacing(8)
        bar.addWidget(self.progressive_check)
        bar.addWidget(self.machine_check)
        bar.addStretch(1)
        lay.addLayout(bar)

        lay.addWidget(self.viewer, 1)

        play = QHBoxLayout()
        play.setSpacing(6)
        self.prev_btn = QPushButton("⏮", wrap)
        self.prev_btn.setFixedWidth(34)
        self.prev_btn.clicked.connect(lambda: self._step_by(-1))
        self.play_btn = QPushButton("▶", wrap)
        self.play_btn.setFixedWidth(64)
        self.play_btn.clicked.connect(self.toggle_playback)
        self.next_btn = QPushButton("⏭", wrap)
        self.next_btn.setFixedWidth(34)
        self.next_btn.clicked.connect(lambda: self._step_by(1))
        self.speed_combo = QComboBox(wrap)
        self.speed_combo.setFixedWidth(68)
        for text, mult in _PLAY_SPEEDS:
            self.speed_combo.addItem(text, mult)
        self.speed_combo.setCurrentIndex(2)
        self.step_slider = QSlider(Qt.Horizontal, wrap)
        self.step_slider.setRange(0, 0)
        self.step_slider.valueChanged.connect(self._on_slider_changed)
        self.step_readout = QLabel("0 / 0", wrap)
        self.step_readout.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
        play.addWidget(self.prev_btn)
        play.addWidget(self.play_btn)
        play.addWidget(self.next_btn)
        play.addWidget(self.speed_combo)
        play.addWidget(self.step_slider, 1)
        play.addWidget(self.step_readout)
        lay.addLayout(play)
        return wrap

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import apply_i18n_to_window, base_ui_language, normalize_language_code

        self._locale = normalize_language_code(language)
        self._language = base_ui_language(self._locale)
        is_en = self._language == "en"
        self.source_heading.setText("G-code Source" if is_en else "G-code 来源")
        self.import_gcode_btn.setText("Import G-code" if is_en else "导入 G-code")
        self.import_step_btn.setText("Import STEP" if is_en else "导入 STEP")
        self.run_sim_btn.setText("▶ Run Simulation Check" if is_en else "▶ 开始仿真检查")
        self.export_btn.setText("↓ Export G-code..." if is_en else "↓ 导出 G-code...")
        self.verdict_heading.setText("Attitude & Collision Check" if is_en else "姿态与碰撞核验")
        self.issues_heading.setText("Detected Issues" if is_en else "异常事件定位")
        self.progressive_check.setText("Progressive Deposition" if is_en else "随喷嘴逐步沉积")
        self.machine_check.setText("Show Machine & Nozzle" if is_en else "显示机床与喷嘴")
        self.play_btn.setText("⏸" if self._play_timer.isActive() else "▶")
        self.sim_status_bar.set_language(self._locale)
        if hasattr(self, "repair_card"):
            self.repair_card.set_language(self._locale)
        if self.viewer._slicing_hud is not None:
            self.viewer._slicing_hud.set_language(self._locale)
        _retranslate_step5_dynamic(self)
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    @property
    def repaired_gcode_text(self) -> str | None:
        return self._repaired_gcode_text if self._is_repaired else None

    @property
    def active_gcode_text(self) -> str | None:
        return self._repaired_gcode_text if self._is_repaired else self._orig_gcode_text

    def load_simulation_input(
        self,
        *,
        preview: GCodePreview | None,
        model: Any | None = None,
        source_label: str = "",
        gcode_path: Path | None = None,
        machine_profile: Any | None = None,
        nozzle_profile: Any | None = None,
        auto_run: bool = False,
        shared_prusa: Any | None = None,
        hardware_config: Any | None = None,
        gcode_text: str | None = None,
    ) -> None:
        self.shutdown(timeout_ms=500)
        self._machine_profile, self._nozzle_profile, self._hardware_config = (
            machine_profile,
            nozzle_profile,
            hardware_config,
        )
        arch, pivot_arm, custom_meshes, full_label = _resolve_sim_machine_config(
            machine_profile, hardware_config, source_label, self._language
        )
        self._raw_source_label = source_label
        self._architecture, self._source_label_text, self._gcode_path, self._report = (
            arch,
            full_label,
            gcode_path,
            None,
        )
        self._orig_preview, self._orig_gcode_text = preview, gcode_text
        self._repaired_gcode_text, self._is_repaired = None, False
        self.issue_list.clear()
        self.repair_card.sync_state(preview, None, machine_profile, arch, has_repaired=False)
        if model is not None:
            self._model = model
            self.viewer.set_model_visible(False)
        self._preview = preview
        if preview is not None:
            self._load_preview_into_viewer(
                preview, shared_prusa, nozzle_profile, arch, pivot_arm, custom_meshes
            )
        else:
            self.viewer.clear_gcode_preview()
            self._step_count = 0
            self.step_slider.setRange(0, 0)
        self.run_sim_btn.setEnabled(preview is not None)
        self._refresh_source_label()
        self._refresh_verdict_labels()
        self.sim_status_bar.set_idle()
        if auto_run and preview is not None:
            self.start_simulation()

    def _load_preview_into_viewer(
        self,
        preview: GCodePreview,
        shared_prusa: Any | None,
        nozzle_profile: Any | None,
        arch: str,
        pivot_arm: float,
        custom_meshes: dict[str, Any],
    ) -> None:
        if shared_prusa is not None and getattr(shared_prusa, "has_data", False):
            self.viewer.load_gcode_preview(preview, shared_prusa=shared_prusa)
        else:
            self.viewer.load_gcode_preview(preview)
        self.viewer.set_quality_mode("interactive")
        self.viewer.preview_settings.show_upcoming = not self.progressive_check.isChecked()
        self.viewer._prusa.machine.configure_for_bounds(
            preview.bounds,
            nozzle_profile,
            architecture=arch,
            pivot_arm_mm=pivot_arm,
            custom_meshes=custom_meshes,
            machine_profile=self._machine_profile,
        )
        self._step_count = (
            preview.timeline_arrays.count
            if (preview.timeline_arrays is not None and preview.timeline_arrays.count > 0)
            else len(preview.timeline or preview.segments)
        )
        self.step_slider.blockSignals(True)
        self.step_slider.setRange(0, max(0, self._step_count - 1))
        self.step_slider.setValue(max(0, self._step_count - 1))
        self.step_slider.blockSignals(False)
        self._apply_step(self.step_slider.value())
        self._frame_machine_view()

    def _frame_machine_view(self) -> None:
        import math as _math

        import numpy as _np

        mach = self.viewer._prusa.machine
        cx, cy, cz = mach.scene_focus_center()
        self.viewer._yaw = _math.radians(38.0)
        self.viewer._pitch = _math.radians(50.0)
        self.viewer._view_up = _np.array([0.0, 0.0, 1.0], dtype=_np.float32)
        self.viewer._center = _np.array([cx, cy, cz], dtype=_np.float32)
        self.viewer._pan = _np.array([0.0, 0.0, 0.0], dtype=_np.float32)
        rad = max(mach.bounding_radius(), 80.0)
        self.viewer._radius = rad
        self.viewer._distance = rad * 2.25
        self.viewer.update()

    def open_gcode_dialog(self) -> None:
        is_en = self._language == "en"
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Open G-code for Simulation" if is_en else "导入已有 G-code 进行仿真",
            "",
            "G-code Files (*.gcode *.nc *.tap);;All Files (*.*)",
        )
        if not chosen:
            return
        path = Path(chosen)
        preview = load_gcode(path)
        self._handoff_sig = ("imported", str(path.resolve()))
        self._handoff_model_id = id(self._model) if self._model is not None else 0
        self.load_simulation_input(
            preview=preview,
            model=self._model,
            source_label=path.name,
            gcode_path=path,
            machine_profile=self._machine_profile,
            nozzle_profile=self._nozzle_profile,
            auto_run=True,
            hardware_config=self._hardware_config,
            gcode_text=path.read_text(encoding="utf-8", errors="replace"),
        )

    def start_simulation(self) -> None:
        if self._preview is None:
            return
        if self._worker is not None and self._worker.isRunning():
            return
        try:
            self._cancel_event.clear()
            self.run_sim_btn.setEnabled(False)
            self.sim_status_bar.start_running()
            worker = _SimWorker(
                self._preview,
                self._machine_profile,
                self._nozzle_profile,
                self._cancel_event,
                architecture=getattr(self, "_architecture", "corexy_ac"),
                parent=self,
            )
            worker.progressed.connect(self.sim_status_bar.update_stage)
            worker.finished_report.connect(self._on_sim_finished)
            worker.finished.connect(worker.deleteLater)
            self._worker = worker
            worker.start()
        except Exception as exc:
            self._worker = None
            self.run_sim_btn.setEnabled(True)
            self.sim_status_bar.finish_error(f"{type(exc).__name__}: {exc}")

    def cancel_simulation(self) -> None:
        self._cancel_event.set()

    def shutdown(self, timeout_ms: int = 1500) -> None:
        self._play_timer.stop()
        self._cancel_event.set()
        if self._worker is not None:
            try:
                if self._worker.isRunning():
                    self._worker.wait(timeout_ms)
            except RuntimeError:
                pass
            self._worker = None

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self.shutdown(timeout_ms=1500)
        super().closeEvent(event)

    def _on_sim_finished(self, report: QuickSimReport | None, error: str | None) -> None:
        self._worker = None
        self.run_sim_btn.setEnabled(self._preview is not None)
        is_en = self._language == "en"
        if error == "cancelled":
            self.sim_status_bar.finish_error(
                "Simulation cancelled." if is_en else "已取消仿真检查。"
            )
            return
        if error is not None or report is None:
            self.sim_status_bar.finish_error(str(error or "Simulation failed"))
            return
        self._report = report
        self.sim_status_bar.finish_report(report)
        self._refresh_verdict_labels()
        self._populate_issue_list(report)
        self.repair_card.sync_state(
            self._preview, report, self._machine_profile, self._architecture,
            has_repaired=self._is_repaired,
        )
        self._apply_step(self.step_slider.value())

    def _reload_active_preview(self) -> None:
        if self._preview is None:
            return
        _a, arm, meshes, _lbl = _resolve_sim_machine_config(
            self._machine_profile, self._hardware_config, self._raw_source_label, self._language
        )
        self._load_preview_into_viewer(
            self._preview, None, self._nozzle_profile, self._architecture, arm, meshes
        )

    def _apply_repair_action(self, kind: str) -> None:
        from .step5_repair_panel import execute_page_repair

        execute_page_repair(self, kind)

    def _restore_original_toolpath(self) -> None:
        if self._orig_preview is None:
            return
        self._preview = self._orig_preview
        self._repaired_gcode_text, self._is_repaired = None, False
        self._reload_active_preview()
        self.start_simulation()

    def _populate_issue_list(self, report: QuickSimReport) -> None:
        self.issue_list.clear()
        is_en = self._language == "en"
        for issue in report.issues:
            title = issue.title_en if is_en else issue.title_zh
            detail = issue.detail_en if is_en else issue.detail_zh
            item = QListWidgetItem(f"[#{issue.step_index} L{issue.layer}] {title}\n{detail}")
            item.setData(Qt.UserRole, issue)
            self.issue_list.addItem(item)

    def _on_issue_clicked(self, item: QListWidgetItem) -> None:
        issue = item.data(Qt.UserRole)
        if isinstance(issue, SimIssue):
            self._play_timer.stop()
            self.play_btn.setText("▶")
            self.step_slider.setValue(max(0, min(max(0, self._step_count - 1), issue.step_index)))
            self.viewer.update()

    def toggle_playback(self) -> None:
        if self._step_count <= 1:
            return
        if self._play_timer.isActive():
            self._play_timer.stop()
            self.play_btn.setText("▶")
        else:
            if self.step_slider.value() >= self._step_count - 1:
                self.step_slider.setValue(0)
            self._play_timer.start()
            self.play_btn.setText("⏸")

    def _advance_playback(self) -> None:
        mult = int(self.speed_combo.currentData() or 1)
        stride = max(1, mult * max(1, self._step_count // 1200))
        nxt = self.step_slider.value() + stride
        if nxt >= self._step_count - 1:
            self.step_slider.setValue(max(0, self._step_count - 1))
            self._play_timer.stop()
            self.play_btn.setText("▶")
            return
        self.step_slider.setValue(nxt)

    def _step_by(self, delta: int) -> None:
        if self._step_count <= 0:
            return
        self._play_timer.stop()
        self.play_btn.setText("▶")
        self.step_slider.setValue(
            max(0, min(self._step_count - 1, self.step_slider.value() + delta))
        )

    def _on_slider_changed(self, value: int) -> None:
        self._apply_step(value)

    def _apply_step(self, step_idx: int) -> None:
        if self._preview is None or self._step_count <= 0:
            self.step_readout.setText("0 / 0")
            return
        try:
            idx = max(0, min(self._step_count - 1, int(step_idx)))
            tcp, a_deg, c_deg, layer, role = _extract_step_pose(
                self._preview, idx, getattr(self, "_architecture", "corexy_ac")
            )
            alert = self._report is not None and idx in self._report.alert_steps
            self.viewer._prusa.machine.set_pose(tcp, a_deg, c_deg, alert=alert)
            self.viewer.set_preview_progress(idx, interactive=False)
            self.step_readout.setText(f"{idx + 1:,} / {self._step_count:,}")
            self._refresh_pose_readout(
                idx, tcp=tcp, a_deg=a_deg, c_deg=c_deg, layer=layer, role=role
            )
        except Exception as exc:
            self.sim_status_bar.finish_error(f"{type(exc).__name__}: {exc}")

    def _on_progressive_toggled(self, checked: bool) -> None:
        self.viewer.preview_settings.show_upcoming = not checked
        self.viewer.update()

    def _on_machine_toggled(self, checked: bool) -> None:
        self.viewer._prusa.machine.enabled = checked
        self.viewer.update()

    def _handle_export(self) -> None:
        if callable(self._on_export_gcode):
            self._on_export_gcode()

    def _handle_import_step(self) -> None:
        if callable(self._on_import_step):
            self._on_import_step()

    def _refresh_source_label(self) -> None:
        from .step5_repair_panel import update_source_label

        update_source_label(self, _format_source_tag)

    def _refresh_verdict_labels(self) -> None:
        from .step5_repair_panel import update_verdict_labels

        update_verdict_labels(self)

    def _refresh_pose_readout(
        self,
        step_idx: int,
        *,
        tcp: tuple[float, float, float] | None = None,
        a_deg: float = 0.0,
        c_deg: float = 0.0,
        layer: int = 0,
        role: str = "unknown",
    ) -> None:
        from .step5_repair_panel import update_pose_readout

        del step_idx
        update_pose_readout(
            self, tcp=tcp, a_deg=a_deg, c_deg=c_deg, layer=layer, role=role,
            role_labels_en=ROLE_LABELS_EN, role_labels_zh=ROLE_LABELS_ZH,
        )


__all__ = ["SimStatusBar", "Step5SimulationPage"]
