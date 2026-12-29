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
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..gcode_preview import ROLE_LABELS_EN, ROLE_LABELS_ZH, ROLE_NAMES, GCodePreview
from ..opengl_viewer import OpenGLModelViewer
from ..simulation.quick_sim_engine import (
    QuickSimCancelled,
    QuickSimReport,
    SimIssue,
    run_quick_simulation,
)
from ..i18n_catalog import base_ui_language, normalize_language_code, tr_text
from ..theme import LIGHT_THEME
from .progress_i18n import localize_progress_text

_PLAY_SPEEDS: tuple[tuple[str, float], ...] = (
    ("0.2×", 0.2),
    ("1×", 1.0),
    ("2×", 2.0),
    ("5×", 5.0),
    ("20×", 20.0),
    ("100×", 100.0),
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
        self._locale = self._language = "en"
        self._started, self._state, self._last_stage_code, self._run_mode = 0.0, "idle", "", "sim"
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

    _MODE_TEXT = {
        "repair": ("Applying rotary path repair...", ""),
        "import": ("Importing G-code trajectory...", "Processing in background; UI stays responsive. Click Cancel anytime."),
        "sim": (
            "Running 5-axis singularity & collision simulation...",
            "Checking rotary pole flips, axis limits, table clearance, and deposited material.",
        ),
    }

    def set_language(self, language: str) -> None:
        self._locale = normalize_language_code(language)
        self._language = base_ui_language(self._locale)
        self.cancel_btn.setText(tr_text("Cancel", self._locale, "取消检查"))
        if self._state == "idle":
            self.set_idle()
        elif self._state == "done" and self._last_report is not None:
            self.finish_report(self._last_report)
        elif self._state == "running":
            st_en, dt_en = self._MODE_TEXT.get(self._run_mode, self._MODE_TEXT["sim"])
            if self._last_stage_code:
                self.update_stage(self.progress.value(), self._last_stage_code)
            else:
                self.stage_label.setText(localize_progress_text(st_en, self._locale))
            self.detail_label.setText(localize_progress_text(dt_en, self._locale) if dt_en else "")

    def set_idle(self) -> None:
        self._state, self._last_report, self._last_stage_code, self._run_mode = "idle", None, "", "sim"
        self._timer.stop()
        self.cancel_btn.setVisible(False)
        self.progress.setValue(0)
        self.percent_label.setText("0%")
        self.elapsed_label.setText("")
        self.stage_label.setText(localize_progress_text("Simulation ready: click [Run Simulation Check] to verify singularities & collisions.", self._locale))
        self.detail_label.setText("")

    def start_running(self, *, mode: str = "sim") -> None:
        self._state, self._last_report, self._last_stage_code, self._run_mode = "running", None, "", mode
        self._started = time.perf_counter()
        self.progress.setValue(5)
        self.percent_label.setText("5%")
        self.cancel_btn.setVisible(True)
        self.elapsed_label.setText("0.0s")
        st_en, dt_en = self._MODE_TEXT.get(mode, self._MODE_TEXT["sim"])
        self.stage_label.setText(localize_progress_text(st_en, self._locale))
        self.detail_label.setText(localize_progress_text(dt_en, self._locale) if dt_en else "")
        self._timer.start()

    def update_stage(self, pct: int, stage_code: str) -> None:
        clamped = max(0, min(100, int(pct)))
        self._last_stage_code = stage_code
        self.progress.setValue(clamped)
        self.percent_label.setText(f"{clamped}%")
        labels = {
            "extract": "Extracting 5-axis motion trajectory...",
            "singularity": "Checking singularities & axis limits...",
            "collision": "Running C++17 nozzle collision check...",
            "done": "Finalizing simulation report...",
            "repair_prepare": "Preparing G-code trajectory for repair...",
            "repair_subdivide": "Subdividing large rotary jumps...",
            "repair_apply": "Applying rotary axis repair...",
            "repair_preview": "Updating 3D toolpath preview...",
            "import_parse": "Parsing G-code motion lines...",
            "import_text": "Caching G-code text for export...",
            "import_preview": "Building 3D toolpath preview...",
        }
        fallback = self._MODE_TEXT.get(self._run_mode, ("Simulating...", ""))[0]
        self.stage_label.setText(localize_progress_text(labels.get(stage_code, fallback), self._locale))

    def finish_report(self, report: QuickSimReport) -> None:
        self._state, self._last_report, self._last_stage_code = "done", report, ""
        self._timer.stop()
        self.cancel_btn.setVisible(False)
        self.progress.setValue(100)
        self.percent_label.setText("100%")
        self.elapsed_label.setText(f"{report.elapsed_s:.2f}s")
        is_zh = self._locale == "zh"
        if report.status == "pass":
            en_msg = f"✓ Simulation PASSED ({report.checked_steps:,} steps: 0 singularities, 0 collisions, 0 limits)"
            zh_msg = f"✓ 仿真核验通过（共 {report.checked_steps:,} 步：0 奇异点、0 碰撞、0 超限）"
            self.stage_label.setText(zh_msg if is_zh else tr_text(en_msg, self._locale))
            self.detail_label.setText(f"A=[{report.a_range[0]:.1f}°, {report.a_range[1]:.1f}°], C=[{report.c_range[0]:.1f}°, {report.c_range[1]:.1f}°]")
        else:
            en_msg = f"✕ Issues found: {report.singularity_count} singularities, {report.collision_count} collisions, {report.limit_count} limits"
            zh_msg = f"✕ 检出异常：{report.singularity_count} 处奇异点、{report.collision_count} 处碰撞、{report.limit_count} 处超限"
            self.stage_label.setText(zh_msg if is_zh else tr_text(en_msg, self._locale))
            self.detail_label.setText(localize_progress_text("Click any event on the left to jump nozzle & machine to that pose.", self._locale))

    def finish_error(self, message: str) -> None:
        self._state, self._last_report, self._last_stage_code = "error", None, ""
        self._timer.stop()
        self.cancel_btn.setVisible(False)
        self.stage_label.setText(localize_progress_text(message, self._locale))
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


def _extract_rotary_pair(ta: Any, i: int, use_start: bool, architecture: str) -> tuple[float, float]:
    has_start = use_start and ta.rotary_starts.shape == ta.rotary_ends.shape
    rot = ta.rotary_starts if has_start else ta.rotary_ends
    cols = int(rot.shape[1]) if rot.ndim == 2 else 0
    if has_start and cols >= 1 and not (float(rot[i, 0]) == float(rot[i, 0])):
        rot = ta.rotary_ends
        cols = int(rot.shape[1]) if rot.ndim == 2 else 0
    a_deg = _extract_tilt_from_row(rot, i, cols, architecture)
    raw_c = float(rot[i, 2]) if cols >= 3 else 0.0
    return a_deg, (raw_c if raw_c == raw_c else 0.0)


def _extract_step_pose(
    preview: GCodePreview, step_idx: int, architecture: str = "corexy_ac"
) -> tuple[tuple[float, float, float], float, float, int, str]:
    ta = preview.timeline_arrays
    if ta is not None and ta.count > 0:
        i = max(0, min(ta.count - 1, int(step_idx)))
        use_start = i == 0 and ta.count > 1
        pt = ta.starts[i] if use_start else ta.ends[i]
        a_deg, c_deg = _extract_rotary_pair(ta, i, use_start, architecture)
        rc = int(ta.role_codes[i])
        role = ROLE_NAMES[rc] if 0 <= rc < len(ROLE_NAMES) else "unknown"
        return (float(pt[0]), float(pt[1]), float(pt[2])), a_deg, c_deg, int(ta.layers[i]), role
    seq: Any = preview.timeline if preview.timeline else preview.segments
    if not seq:
        return (0.0, 0.0, 0.0), 0.0, 0.0, 0, "unknown"
    i = max(0, min(len(seq) - 1, int(step_idx)))
    s = seq[i]
    use_start = i == 0 and len(seq) > 1
    rmap = s.rotary_start if (use_start and s.rotary_start) else s.rotary_end
    tilt = float(rmap.get("B", rmap.get("A", 0.0))) if architecture == "head_table_bc" else float(rmap.get("A", 0.0))
    return (s.start if use_start else s.end), tilt, float(rmap.get("C", 0.0)), int(s.layer), s.extrusion_role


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
    page.issue_filter_combo = QComboBox(panel)
    page.issue_filter_combo.addItem("All Issues", "all")
    page.issue_filter_combo.addItem("Collisions", "collision")
    page.issue_filter_combo.addItem("Singularities", "singularity")
    page.issue_filter_combo.addItem("Axis Limits", "limit")
    page.issue_filter_combo.currentIndexChanged.connect(page._on_issue_filter_changed)
    page.issue_list = QListWidget(panel)
    page.issue_list.setMinimumHeight(48)
    page.issue_list.setStyleSheet("QListWidget { background: #FFFFFF; border: 1px solid #C2C7CE; font-size: 11px; }")
    page.issue_list.itemClicked.connect(page._on_issue_clicked)
    lay.addWidget(page.issues_heading)
    lay.addWidget(page.issue_filter_combo)
    from .step5_repair_panel import SimLimitRepairCard

    lay.addWidget(page.issue_list, 1)
    page.repair_card = SimLimitRepairCard(
        panel,
        on_apply_repair=page._apply_repair_action,
        on_restore=page._restore_original_toolpath,
    )
    lay.addWidget(page.repair_card, 0)


def _build_left_panel(page: Any) -> QFrame:
    panel = QFrame(page)
    panel.setObjectName("simLeftPanel")
    panel.setMinimumWidth(275)
    panel.setMaximumWidth(420)
    panel.setStyleSheet("QFrame#simLeftPanel { background: #F5F6F8; border: 1px solid #C2C7CE; }")
    lay = QVBoxLayout(panel)
    lay.setContentsMargins(8, 8, 8, 8)
    lay.setSpacing(6)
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


def _build_main_splitter(page: Any, center: QWidget) -> QSplitter:
    from .step5_advisor_card import SimPathAdvisorCard, jump_to_workflow_step

    splitter = QSplitter(Qt.Horizontal, page)
    splitter.setChildrenCollapsible(False)
    splitter.setOpaqueResize(False)
    splitter.setHandleWidth(5)
    splitter.setStyleSheet("QSplitter::handle { background: #CFD5DC; }")
    splitter.addWidget(_build_left_panel(page))
    page.advisor_card = SimPathAdvisorCard(
        splitter,
        on_jump_step=lambda idx: jump_to_workflow_step(page, idx),
        on_subdivide_rotary=lambda: page._apply_repair_action("subdivide_rotary"),
    )
    splitter.addWidget(page.advisor_card)
    splitter.addWidget(center)
    splitter.setStretchFactor(0, 0)
    splitter.setStretchFactor(1, 0)
    splitter.setStretchFactor(2, 1)
    splitter.setSizes([300, 310, 750])
    return splitter


def _build_playback_bar(page: Any, wrap: QWidget) -> QHBoxLayout:
    play = QHBoxLayout()
    play.setSpacing(6)
    page.reset_btn = QPushButton("|◀", wrap)
    page.reset_btn.setFixedWidth(36)
    page.reset_btn.clicked.connect(lambda: page._jump_to_step(0))
    page.prev_btn = QPushButton("◂", wrap)
    page.prev_btn.setFixedWidth(30)
    page.prev_btn.clicked.connect(lambda: page._step_by(-1))
    page.play_btn = QPushButton("▶", wrap)
    page.play_btn.setFixedWidth(56)
    page.play_btn.clicked.connect(page.toggle_playback)
    page.next_btn = QPushButton("▸", wrap)
    page.next_btn.setFixedWidth(30)
    page.next_btn.clicked.connect(lambda: page._step_by(1))
    page.end_btn = QPushButton("▶|", wrap)
    page.end_btn.setFixedWidth(36)
    page.end_btn.clicked.connect(lambda: page._jump_to_step(max(0, page._step_count - 1)))
    page.speed_combo = QComboBox(wrap)
    page.speed_combo.setFixedWidth(68)
    for text, mult in _PLAY_SPEEDS:
        page.speed_combo.addItem(text, mult)
    page.speed_combo.setCurrentIndex(1)
    page.step_slider = QSlider(Qt.Horizontal, wrap)
    page.step_slider.setRange(0, 0)
    page.step_slider.valueChanged.connect(page._on_slider_changed)
    page.step_readout = QLabel("0 / 0", wrap)
    page.step_readout.setStyleSheet("font-family: Consolas, monospace; font-size: 11px;")
    for w in (page.reset_btn, page.prev_btn, page.play_btn, page.next_btn, page.end_btn, page.speed_combo):
        play.addWidget(w)
    play.addWidget(page.step_slider, 1)
    play.addWidget(page.step_readout)
    return play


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
        self._play_accum = 0.0

        self._build_ui()
        self.set_language("en")

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(8, 8, 8, 6)
        body.setSpacing(0)
        self.main_splitter = _build_main_splitter(self, self._build_center_panel())
        from .viewport_ux_helpers import install_step5_legend_and_ghost

        install_step5_legend_and_ghost(self, self.verdict_heading.parentWidget().layout(), self._sim_bar_lay)
        body.addWidget(self.main_splitter, 1)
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
        self.fit_btn = QPushButton("Fit View", wrap)
        self.fit_btn.setFixedWidth(68)
        self.fit_btn.clicked.connect(self.viewer.fit_view)
        self.iso_btn = QPushButton("Iso View", wrap)
        self.iso_btn.setFixedWidth(68)
        self.iso_btn.clicked.connect(self.viewer.home_view)
        self.progressive_check = QCheckBox(wrap)
        self.progressive_check.setChecked(True)
        self.progressive_check.toggled.connect(self._on_progressive_toggled)
        self.machine_check = QCheckBox(wrap)
        self.machine_check.setChecked(True)
        self.machine_check.toggled.connect(self._on_machine_toggled)
        bar.addWidget(self.fit_btn)
        bar.addWidget(self.iso_btn)
        bar.addSpacing(8)
        bar.addWidget(self.progressive_check)
        bar.addWidget(self.machine_check)
        self._sim_bar_lay = bar
        bar.addStretch(1)
        lay.addLayout(bar)
        lay.addWidget(self.viewer, 1)
        lay.addLayout(_build_playback_bar(self, wrap))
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
        self.machine_check.setText("Show Machine && Nozzle" if is_en else "显示机床与喷嘴")
        self.play_btn.setText("||" if self._play_timer.isActive() else "▶")
        from .step5_repair_panel import apply_step5_button_copy

        apply_step5_button_copy(self, is_en)
        self.sim_status_bar.set_language(self._locale)
        from .step5_advisor_card import sync_step5_advisor_language
        sync_step5_advisor_language(self, self._locale, is_en)
        if hasattr(self, "repair_card"):
            self.repair_card.set_language(self._locale)
        from .viewport_ux_helpers import retranslate_step5_legend_and_ghost

        retranslate_step5_legend_and_ghost(self, is_en)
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
        auto_play: bool = False,
        shared_prusa: Any | None = None,
        hardware_config: Any | None = None,
        gcode_text: str | None = None,
    ) -> None:
        self.shutdown(timeout_ms=500)
        self.play_btn.setText("▶")
        self._play_accum = 0.0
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
        if hasattr(self, "advisor_card"):
            self.advisor_card.set_prescriptions(())
        self.repair_card.sync_state(preview, None, machine_profile, arch, has_repaired=False)
        if model is not None:
            from .viewport_ux_helpers import ensure_step5_ghost_model_loaded

            ensure_step5_ghost_model_loaded(self, model)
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
        if auto_play and preview is not None and self._step_count > 1:
            self.start_growth_playback()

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
        if hasattr(self, "color_legend"):
            self.color_legend.update_from_preview(preview)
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
        self.step_slider.setValue(0)
        self.step_slider.blockSignals(False)
        self._apply_step(0)
        self._frame_machine_view()

    def _frame_machine_view(self) -> None:
        from .step5_repair_panel import frame_sim_machine_view

        frame_sim_machine_view(self.viewer)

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
        from .step5_repair_panel import run_step5_gcode_import_async

        run_step5_gcode_import_async(self, Path(chosen))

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

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        from .step5_repair_panel import handle_step5_key

        if not handle_step5_key(self, event):
            super().keyPressEvent(event)

    def closeEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        self.shutdown(timeout_ms=1500)
        super().closeEvent(event)

    def _on_sim_finished(self, report: QuickSimReport | None, error: str | None) -> None:
        self._worker = None
        self.run_sim_btn.setEnabled(self._preview is not None)
        if error == "cancelled":
            self.sim_status_bar.finish_error("Simulation cancelled.")
            return
        if error is not None or report is None:
            self.sim_status_bar.finish_error(str(error or "Simulation failed"))
            return
        self._report = report
        self.sim_status_bar.finish_report(report)
        self._refresh_verdict_labels()
        self._populate_issue_list(report)
        if hasattr(self, "advisor_card"):
            from ..simulation.path_advisor import diagnose_path_prescriptions
            prescriptions = diagnose_path_prescriptions(
                report, machine_profile=self._machine_profile,
                nozzle_profile=self._nozzle_profile, architecture=self._architecture)
            self.advisor_card.set_prescriptions(prescriptions)
            if prescriptions and hasattr(self, "main_splitter"):
                total_w = max(960, self.main_splitter.width())
                w0 = max(275, min(360, self.main_splitter.sizes()[0] or 300))
                w1 = 310
                self.main_splitter.setSizes([w0, w1, max(320, total_w - w0 - w1)])
        self.repair_card.sync_state(self._preview, report, self._machine_profile, self._architecture, has_repaired=self._is_repaired)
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
        if kind == "subdivide_rotary":
            from .step5_advisor_card import run_step5_subdivide_repair
            return run_step5_subdivide_repair(self)
        from .step5_repair_panel import execute_page_repair
        execute_page_repair(self, kind)

    def _restore_original_toolpath(self) -> None:
        if self._orig_preview is None:
            return
        self._preview = self._orig_preview
        self._repaired_gcode_text, self._is_repaired = None, False
        self._reload_active_preview()
        self.start_simulation()

    def _on_issue_filter_changed(self) -> None:
        if self._report is not None:
            self._populate_issue_list(self._report)

    def _populate_issue_list(self, report: QuickSimReport) -> None:
        self.issue_list.clear()
        is_en = self._language == "en"
        flt = str(self.issue_filter_combo.currentData() or "all") if hasattr(self, "issue_filter_combo") else "all"
        for issue in report.issues:
            if flt == "all" or issue.kind == flt:
                t, d = (issue.title_en, issue.detail_en) if is_en else (issue.title_zh, issue.detail_zh)
                item = QListWidgetItem(f"[#{issue.step_index} L{issue.layer}] {t}\n{d}")
                item.setData(Qt.UserRole, issue)
                self.issue_list.addItem(item)

    def _on_issue_clicked(self, item: QListWidgetItem) -> None:
        issue = item.data(Qt.UserRole)
        if isinstance(issue, SimIssue):
            self._play_timer.stop()
            self.play_btn.setText("▶")
            self.step_slider.setValue(max(0, min(max(0, self._step_count - 1), issue.step_index)))
            self.viewer.update()

    def start_growth_playback(self) -> None:
        if self._step_count <= 1:
            return
        self._play_accum = 0.0
        self._play_timer.start()
        self.play_btn.setText("||")

    def toggle_playback(self) -> None:
        if self._step_count <= 1:
            return
        if self._play_timer.isActive():
            self._play_timer.stop()
            self.play_btn.setText("▶")
        else:
            if self.step_slider.value() >= self._step_count - 1:
                self.step_slider.setValue(0)
            self.start_growth_playback()

    def _advance_playback(self) -> None:
        mult = float(self.speed_combo.currentData() or 1.0)
        self._play_accum += max(0.15, mult * max(1.0, self._step_count / 900.0))
        stride = int(self._play_accum)
        if stride <= 0:
            return
        self._play_accum -= stride
        nxt = self.step_slider.value() + stride
        if nxt >= self._step_count - 1:
            self.step_slider.setValue(max(0, self._step_count - 1))
            self._play_timer.stop()
            self.play_btn.setText("▶")
            return
        self.step_slider.setValue(nxt)

    def _jump_to_step(self, target: int) -> None:
        if self._step_count <= 0:
            return
        self._play_timer.stop()
        self._play_accum = 0.0
        self.play_btn.setText("▶")
        self.step_slider.setValue(max(0, min(self._step_count - 1, int(target))))

    def _step_by(self, delta: int) -> None:
        self._jump_to_step(self.step_slider.value() + delta)

    def _on_slider_changed(self, value: int) -> None:
        self._apply_step(value)

    def _apply_step(self, step_idx: int) -> None:
        from .step5_repair_panel import apply_viewer_step_growth, extract_step_b_deg

        if self._preview is None or self._step_count <= 0:
            self.step_readout.setText("0 / 0")
            return
        try:
            idx = max(0, min(self._step_count - 1, int(step_idx)))
            arch = getattr(self, "_architecture", "corexy_ac")
            tcp, a_deg, c_deg, layer, role = _extract_step_pose(self._preview, idx, arch)
            b_deg = extract_step_b_deg(self._preview, idx, arch)
            alert = self._report is not None and idx in self._report.alert_steps
            self.viewer._prusa.machine.set_pose(tcp, a_deg, c_deg, b_deg=b_deg, alert=alert)
            apply_viewer_step_growth(
                self.viewer, self._preview, idx, self._step_count,
                progressive=self.progressive_check.isChecked(),
            )
            self.step_readout.setText(f"{idx + 1:,} / {self._step_count:,}")
            self._refresh_pose_readout(
                idx, tcp=tcp, a_deg=a_deg, c_deg=c_deg, layer=layer, role=role
            )
        except Exception as exc:
            self.sim_status_bar.finish_error(f"{type(exc).__name__}: {exc}")

    def _on_progressive_toggled(self, _checked: bool) -> None:
        self._apply_step(self.step_slider.value())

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
