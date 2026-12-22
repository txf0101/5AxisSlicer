"""Command-backed bilingual Curve C01-C05 editor and Toolpath viewer."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Callable

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .build_surface_presentation import refresh_source_platform
from .command_kernel import CommandError
from .curve_commands import CurveCommandService
from .curve_controller import CurveController
from .gcode_preview import GCodePreview
from .generation_event_pump import throttled_event_pump
from .manufacturing.toolpath import GeneratedToolpath
from .ui_controls import ScrollSafeDoubleSpinBox, ScrollSafeSpinBox
from .viewer import ModelViewer
from .workbench_issue_ui import jump_to_issue, operation_status_text, refresh_issue_list


_TEXT = {
    "zh": {
        "title": "曲线沉积工作台",
        "back": "返回",
        "open": "打开 STEP",
        "show_model": "显示模型",
        "path_lines": "完整线条（快速）",
        "path_beads": "沉积道宽",
        "type": "新建操作类型",
        "existing": "现有操作",
        "edges": "有向边链（逗号分隔）",
        "reverse": "反向标志（0/1，逗号分隔）",
        "normal_mode": "法向来源",
        "adjacent": "明确邻面",
        "specified": "用户指定方向",
        "face": "法向邻面 ID",
        "normal": "指定法向 X,Y,Z",
        "sampling": "弧长采样步长 (mm)",
        "chord": "弦误差 (mm)",
        "tolerance": "链连接容差 (mm)",
        "bead": "道宽 (mm)",
        "height": "层高 (mm)",
        "feed": "沉积进给 (mm/min)",
        "travel": "空移进给 (mm/min)",
        "retract": "回抽长度 (mm)",
        "dwell": "层间停留 (s)",
        "layers": "层数",
        "passes": "横向道数",
        "spacing": "横向道间距 (mm)",
        "selected": "采用 Viewer 已选边",
        "create": "新建操作",
        "apply": "应用",
        "generate": "生成与检查",
        "cancel": "取消生成",
        "export": "导出六件套",
        "undo": "撤销",
        "redo": "重做",
        "help": "按路径顺序填写边 ID；反向标志与边一一对应。双邻面必须明确选择，或改用用户指定法向。修改输入后结果变为 Stale，Error 禁止导出。",
        "no_issues": "当前没有可定位问题。",
    },
    "en": {
        "title": "Curve Deposition Workbench",
        "back": "Back",
        "open": "Open STEP",
        "show_model": "Show model",
        "path_lines": "Full lines (fast)",
        "path_beads": "Bead width",
        "type": "New operation type",
        "existing": "Existing operation",
        "edges": "Directed edge chain (comma-separated)",
        "reverse": "Reverse flags (0/1, comma-separated)",
        "normal_mode": "Normal source",
        "adjacent": "Explicit adjacent face",
        "specified": "User-specified direction",
        "face": "Normal face ID",
        "normal": "Specified normal X,Y,Z",
        "sampling": "Arc-length sample step (mm)",
        "chord": "Chord error (mm)",
        "tolerance": "Chain tolerance (mm)",
        "bead": "Bead width (mm)",
        "height": "Layer height (mm)",
        "feed": "Deposition feed (mm/min)",
        "travel": "Travel feed (mm/min)",
        "retract": "Retract length (mm)",
        "dwell": "Inter-layer dwell (s)",
        "layers": "Layer count",
        "passes": "Lateral pass count",
        "spacing": "Lateral spacing (mm)",
        "selected": "Use Viewer-selected edges",
        "create": "Create operation",
        "apply": "Apply",
        "generate": "Generate and validate",
        "cancel": "Cancel generation",
        "export": "Export six-file bundle",
        "undo": "Undo",
        "redo": "Redo",
        "help": "Enter edge IDs in traversal order and one reverse flag per edge. Choose an explicit face for ambiguous adjacency, or use a specified normal. Input edits make results Stale; Error blocks export.",
        "no_issues": "No locatable issues.",
    },
}


class CurvePage(QWidget):
    back_requested = pyqtSignal()
    open_step_requested = pyqtSignal()
    preview_ready = pyqtSignal(object)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        controller: CurveController,
        viewer_factory: Callable[[QWidget], QWidget] | None = None,
    ) -> None:
        super().__init__(parent)
        self.controller = controller
        self.commands = CurveCommandService(controller)
        self.language = "zh"
        self._selected_operation_id: str | None = None
        self._last_error: str | None = None
        self._generation_in_progress = False
        self._auto_hide_model_on_result = True
        self._syncing_curve_picker = False
        self.curve_picker: Any | None = None
        self.viewer = (viewer_factory or ModelViewer)(self)
        if controller.cad_model is not None:
            self.viewer.load_model(controller.cad_model)
        self._build_ui()
        self._install_generation_event_pump()
        self.refresh()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        self.editor_scroll = QScrollArea(self)
        self.editor_scroll.setWidgetResizable(True)
        editor = QWidget(self.editor_scroll)
        layout = QVBoxLayout(editor)
        self.title_label = QLabel()
        self.title_label.setStyleSheet("font-size: 18px; font-weight: 600;")
        layout.addWidget(self.title_label)
        nav = QHBoxLayout()
        self.back_button = QPushButton()
        self.open_button = QPushButton()
        nav.addWidget(self.back_button)
        nav.addWidget(self.open_button)
        layout.addLayout(nav)
        pick_row = QHBoxLayout()
        self.pick_kind_label = QLabel()
        self.pick_kind_combo = QComboBox()
        for kind in ("edge", "face", "body", "vertex"):
            self.pick_kind_combo.addItem("", kind)
        pick_row.addWidget(self.pick_kind_label)
        pick_row.addWidget(self.pick_kind_combo, 1)
        layout.addLayout(pick_row)
        self._build_parameter_form(layout)
        self._build_action_area(layout)
        self.editor_scroll.setWidget(editor)
        self.editor_scroll.setMinimumWidth(450)
        self.editor_scroll.setMaximumWidth(620)
        root.addWidget(self.editor_scroll, 0)
        viewer_panel = QWidget(self)
        viewer_layout = QVBoxLayout(viewer_panel)
        viewer_layout.setContentsMargins(0, 0, 0, 0)
        display_row = QHBoxLayout()
        self.show_model_checkbox = QCheckBox()
        self.show_model_checkbox.setChecked(True)
        self.path_display_combo = QComboBox()
        self.path_display_combo.addItem("", "paper")
        self.path_display_combo.addItem("", "interactive")
        display_row.addWidget(self.show_model_checkbox)
        display_row.addWidget(self.path_display_combo)
        display_row.addStretch(1)
        viewer_layout.addLayout(display_row)
        viewer_layout.addWidget(self.viewer, 1)
        root.addWidget(viewer_panel, 1)
        self._connect_controls()
        if type(self) is CurvePage:
            from .ux.curve_picker import attach_curve_picker

            self.curve_picker = attach_curve_picker(self)
            if hasattr(self.viewer, "set_selection_callback"):
                self.viewer.set_selection_callback(self._on_viewer_picked)
        self.set_language("zh")

    def _build_parameter_form(self, layout: QVBoxLayout) -> None:
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.operation_type_combo = QComboBox()
        self.operation_type_combo.addItem("Buildup", "curve_buildup")
        self.operation_type_combo.addItem("Multi-pass Buildup", "curve_multi_pass")
        self.operation_type_combo.addItem("Offset Buildup", "curve_offset_buildup")
        self.operation_combo = QComboBox()
        self.edge_ids_edit = QLineEdit()
        self.reverse_flags_edit = QLineEdit()
        self.normal_mode_combo = QComboBox()
        self.normal_mode_combo.addItem("", "adjacent_face")
        self.normal_mode_combo.addItem("", "specified")
        self.normal_face_edit = QLineEdit()
        self.specified_normal_edit = QLineEdit("0,0,1")
        self._spins: dict[str, QDoubleSpinBox | QSpinBox] = {}
        self._add_primary_rows(form)
        self._add_numeric_rows(form)
        layout.addLayout(form)

    def _add_primary_rows(self, form: QFormLayout) -> None:
        self._rows: list[tuple[QFormLayout, QWidget, str]] = []
        for widget, label in (
            (self.operation_type_combo, "type"),
            (self.operation_combo, "existing"),
            (self.edge_ids_edit, "edges"),
            (self.reverse_flags_edit, "reverse"),
            (self.normal_mode_combo, "normal_mode"),
            (self.normal_face_edit, "face"),
            (self.specified_normal_edit, "normal"),
        ):
            self._add_row(form, widget, label)

    def _add_numeric_rows(self, form: QFormLayout) -> None:
        defaults = (
            ("sampling_step_mm", 1.0, 0.001),
            ("chord_error_mm", 0.05, 0.0001),
            ("chain_tolerance_mm", 0.01, 0.0001),
            ("bead_width_mm", 0.6, 0.01),
            ("layer_height_mm", 0.2, 0.01),
            ("feedrate_mm_min", 900.0, 1.0),
            ("travel_feedrate_mm_min", 1800.0, 1.0),
            ("retract_length_mm", 1.0, 0.001),
            ("dwell_s", 0.0, 0.0),
            ("offset_spacing_mm", 0.6, 0.001),
        )
        labels = (
            "sampling",
            "chord",
            "tolerance",
            "bead",
            "height",
            "feed",
            "travel",
            "retract",
            "dwell",
            "spacing",
        )
        for (name, value, minimum), label in zip(defaults, labels, strict=True):
            spin = ScrollSafeDoubleSpinBox()
            spin.setDecimals(4)
            spin.setRange(minimum, 1_000_000.0)
            spin.setValue(value)
            self._spins[name] = spin
            self._add_row(form, spin, label)
        for name, value, label in (
            ("layer_count", 3, "layers"),
            ("offset_pass_count", 3, "passes"),
        ):
            spin = ScrollSafeSpinBox()
            spin.setRange(1, 100)
            spin.setValue(value)
            self._spins[name] = spin
            self._add_row(form, spin, label)

    def _build_action_area(self, layout: QVBoxLayout) -> None:
        self.use_selection_button = QPushButton()
        layout.addWidget(self.use_selection_button)
        actions = QGridLayout()
        self.create_button = QPushButton()
        self.apply_button = QPushButton()
        self.generate_button = QPushButton()
        self.cancel_button = QPushButton()
        self.export_button = QPushButton()
        self.undo_button = QPushButton()
        self.redo_button = QPushButton()
        for index, button in enumerate(
            (
                self.create_button,
                self.apply_button,
                self.generate_button,
                self.cancel_button,
                self.export_button,
                self.undo_button,
                self.redo_button,
            )
        ):
            actions.addWidget(button, index // 2, index % 2)
        layout.addLayout(actions)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        self.issue_list = QListWidget()
        self.issue_list.setMinimumHeight(110)
        self.issue_list.setWordWrap(True)
        self.issue_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.issue_list)
        self.help_label = QLabel()
        self.help_label.setWordWrap(True)
        layout.addWidget(self.help_label)
        layout.addStretch(1)

    def _connect_controls(self) -> None:
        self.back_button.clicked.connect(self.back_requested.emit)
        self.open_button.clicked.connect(self.open_step_requested.emit)
        self.create_button.clicked.connect(self._create)
        self.apply_button.clicked.connect(self._apply)
        self.generate_button.clicked.connect(self._generate)
        self.cancel_button.clicked.connect(self._cancel)
        self.export_button.clicked.connect(self._export)
        self.undo_button.clicked.connect(self._undo)
        self.redo_button.clicked.connect(self._redo)
        self.operation_combo.currentIndexChanged.connect(self._operation_changed)
        self.use_selection_button.clicked.connect(self._use_selected_edges)
        self.pick_kind_combo.currentIndexChanged.connect(self._set_pick_kind)
        self.issue_list.itemDoubleClicked.connect(lambda _item: self._jump_to_issue())
        self.show_model_checkbox.toggled.connect(self._set_model_visible)
        self.path_display_combo.currentIndexChanged.connect(self._set_path_display)

    def _set_model_visible(self, visible: bool) -> None:
        if hasattr(self.viewer, "set_model_visible"):
            self.viewer.set_model_visible(visible)

    def _set_path_display(self, _index: int) -> None:
        if (
            hasattr(self.viewer, "set_quality_mode")
            and getattr(self.viewer, "gcode_preview", None) is not None
        ):
            self.viewer.set_quality_mode(str(self.path_display_combo.currentData()))

    def _add_row(self, form: QFormLayout, widget: QWidget, key: str) -> None:
        label = QLabel()
        label.setWordWrap(True)
        form.addRow(label, widget)
        self._rows.append((form, label, key))

    def set_language(self, language: str) -> None:
        self.language = language if language in _TEXT else "zh"
        text = _TEXT[self.language]
        self.title_label.setText(text["title"])
        self.show_model_checkbox.setText(text["show_model"])
        self.path_display_combo.setItemText(0, text["path_lines"])
        self.path_display_combo.setItemText(1, text["path_beads"])
        self.pick_kind_label.setText(
            "Viewer 选取类型" if self.language == "zh" else "Viewer selection type"
        )
        for index, kind in enumerate(("edge", "face", "body", "vertex")):
            names = {"edge": "边", "face": "面", "body": "实体", "vertex": "顶点"}
            self.pick_kind_combo.setItemText(
                index, names[kind] if self.language == "zh" else kind.title()
            )
        for _, label, key in self._rows:
            label.setText(text[key])
        self.normal_mode_combo.setItemText(0, text["adjacent"])
        self.normal_mode_combo.setItemText(1, text["specified"])
        for button, key in (
            (self.back_button, "back"),
            (self.open_button, "open"),
            (self.use_selection_button, "selected"),
            (self.create_button, "create"),
            (self.apply_button, "apply"),
            (self.generate_button, "generate"),
            (self.cancel_button, "cancel"),
            (self.export_button, "export"),
            (self.undo_button, "undo"),
            (self.redo_button, "redo"),
        ):
            button.setText(text[key])
        self.help_label.setText(text["help"])
        if getattr(self, "curve_picker", None) is not None:
            self.curve_picker.set_language(self.language)
        if hasattr(self, "controller"):
            operation = self._selected_operation()
            result = (
                None
                if operation is None
                else self.controller.product_result(operation.operation_id)
            )
            self._refresh_issues(self.controller.validation_report().issues, result)
            self._update_status_label()

    def set_controller(self, controller: CurveController) -> None:
        self.controller = controller
        self.commands = CurveCommandService(controller)
        self._selected_operation_id = None
        self._loaded_preview_key = None
        self._precomputed_preview = None
        self._last_error = None
        self._auto_hide_model_on_result = True
        self._install_generation_event_pump()
        if controller.cad_model is None:
            self.viewer.clear_model()
        else:
            self.viewer.load_model(controller.cad_model)
        if getattr(self, "curve_picker", None) is not None:
            self.curve_picker.set_model(controller.cad_model, auto_populate=False)
        self._set_pick_kind()
        self.refresh()

    def _set_pick_kind(self, *_ignored: Any) -> None:
        kind = self.pick_kind_combo.currentData()
        if kind is not None:
            self.viewer.set_mode(kind)

    def state_json(self) -> dict[str, Any]:
        state = self.controller.state_json()
        state.update(
            selected_operation_id=self._selected_operation_id,
            viewer=self.viewer.preview_state(),
            last_error=self._last_error,
            generation_in_progress=self._generation_in_progress,
        )
        return state

    def refresh(self, *_ignored: Any, reload_controls: bool = True) -> None:
        refresh_source_platform(self)
        self._refresh_operation_combo()
        operation = self._selected_operation()
        if operation is not None and reload_controls:
            self._load_controls(operation)
        result = (
            None if operation is None else self.controller.product_result(operation.operation_id)
        )
        state = None if operation is None else self.controller.product_state(operation.operation_id)
        self._refresh_issues(self.controller.validation_report().issues, result)
        self._refresh_buttons(operation, result, state)
        self._update_status_label(state)
        if result is not None and state is not None and state.status in {"ready", "warning"}:
            preview_key = (operation.operation_id, id(result.preview_toolpath))
            if getattr(self, "_loaded_preview_key", None) != preview_key:
                cached = getattr(self, "_precomputed_preview", None)
                if cached is not None and cached[0] == preview_key:
                    preview_obj = cached[1]
                else:
                    preview_obj = _preview_from_toolpath(result.preview_toolpath)
                if hasattr(self.viewer, "set_quality_mode"):
                    self.viewer.set_quality_mode(str(self.path_display_combo.currentData()))
                self.viewer.load_gcode_preview(preview_obj)
                self._loaded_preview_key = preview_key
                if self._auto_hide_model_on_result:
                    self.show_model_checkbox.setChecked(False)
                    self._auto_hide_model_on_result = False

    def _update_status_label(self, state: Any = None) -> None:
        if self._generation_in_progress:
            self.status_label.setText(
                "正在生成并检查路径，完成前请保留当前结果。"
                if self.language == "zh"
                else "Generating and checking paths. Keep the current result until completion."
            )
            return
        if state is None:
            operation = self._selected_operation()
            state = (
                None if operation is None else self.controller.product_state(operation.operation_id)
            )
        status = "draft" if state is None else state.status
        self.status_label.setText(operation_status_text(status, self._last_error, self.language))
        self.status_label.setToolTip(self._last_error or "")

    def _refresh_operation_combo(self) -> None:
        operations = self.controller.operations
        ids = {item.operation_id for item in operations}
        if self._selected_operation_id not in ids:
            self._selected_operation_id = operations[-1].operation_id if operations else None
        self.operation_combo.blockSignals(True)
        self.operation_combo.clear()
        for item in operations:
            self.operation_combo.addItem(item.name, item.operation_id)
        index = self.operation_combo.findData(self._selected_operation_id)
        if index >= 0:
            self.operation_combo.setCurrentIndex(index)
        self.operation_combo.blockSignals(False)

    def _refresh_buttons(self, operation: Any, result: Any, state: Any) -> None:
        complete = bool(operation and operation.geometry.is_complete)
        self.apply_button.setEnabled(operation is not None and not self._generation_in_progress)
        self.generate_button.setEnabled(complete and not self._generation_in_progress)
        exportable = bool(
            result and result.exportable and state and state.status in {"ready", "warning"}
        )
        self.export_button.setEnabled(exportable and not self._generation_in_progress)
        self.cancel_button.setEnabled(self._generation_in_progress)
        self.create_button.setEnabled(
            self.controller.can_create_operation and not self._generation_in_progress
        )
        self.undo_button.setEnabled(self.commands.kernel.can_undo)
        self.redo_button.setEnabled(self.commands.kernel.can_redo)

    def _create(self) -> None:
        try:
            result = self.commands.execute_command(
                "create_operation", str(self.operation_type_combo.currentData()), origin="gui"
            )
            self._selected_operation_id = str(result.payload["operation_id"])
            self._last_error = None
        except (CommandError, KeyError, ValueError, TypeError) as exc:
            self._last_error = str(exc)
        self.refresh()

    def _apply(self) -> None:
        operation = self._selected_operation()
        if operation is None:
            return
        try:
            edge_ids, flags = self._directed_edge_inputs()
            normal_mode = str(self.normal_mode_combo.currentData())
            normal = tuple(
                float(item.strip()) for item in self.specified_normal_edit.text().split(",")
            )
            kwargs = {name: widget.value() for name, widget in self._spins.items()}
            self.commands.execute_command(
                "set_operation",
                operation_id=operation.operation_id,
                edge_ids=edge_ids,
                reversed_flags=flags,
                normal_mode=normal_mode,
                normal_face_id=self.normal_face_edit.text().strip() or None,
                specified_normal=normal if normal_mode == "specified" else None,
                origin="gui",
                **kwargs,
            )
            self._last_error = None
        except (CommandError, KeyError, ValueError, TypeError) as exc:
            self._last_error = str(exc)
            # Keep the rejected draft available so the user can correct one field.
            self.refresh(reload_controls=False)
            return
        self.refresh()

    def _directed_edge_inputs(self) -> tuple[tuple[str, ...], tuple[bool, ...]]:
        edge_ids = tuple(
            item.strip() for item in self.edge_ids_edit.text().split(",") if item.strip()
        )
        raw = tuple(
            item.strip() for item in self.reverse_flags_edit.text().split(",") if item.strip()
        )
        flags = tuple(item.lower() in {"1", "true", "yes", "y"} for item in raw)
        if flags and len(flags) != len(edge_ids):
            raise ValueError("one reverse flag is required for each edge")
        return edge_ids, flags or tuple(False for _ in edge_ids)

    def _generate(self) -> None:
        from .ux.background_runner import run_in_background_thread

        operation = self._selected_operation()
        if operation is None:
            return
        self._generation_in_progress = True
        self._loaded_preview_key = None
        self._precomputed_preview = None
        self.refresh()
        win = self.window()
        hud = getattr(win, "slice_progress_hud", None) if win is not None else None
        op_id = operation.operation_id

        def _job():
            resp = self.commands.execute_command("generate_operation", op_id, origin="gui")
            res = self.controller.product_result(op_id)
            precomputed = None
            if res is not None and getattr(res, "preview_toolpath", None) is not None:
                precomputed = ((op_id, id(res.preview_toolpath)), _preview_from_toolpath(res.preview_toolpath))
            return resp, res, precomputed

        try:
            response, result, precomputed = run_in_background_thread(
                _job, parent=self, controller=self.controller, hud=hud
            )
            self._precomputed_preview = precomputed
            self._last_error = (
                None
                if response.payload.get("status") != "cancelled"
                else (
                    "已取消生成；先前可用的结果仍会保留。"
                    if self.language == "zh"
                    else "Generation cancelled; previous valid result retained."
                )
            )
            if result is not None:
                self.preview_ready.emit(result.preview_toolpath)
        except (CommandError, ValueError, TypeError) as exc:
            self._last_error = str(exc)
        finally:
            self._generation_in_progress = False
            self.refresh()

    def _cancel(self) -> None:
        self.commands.execute_command("cancel_generation", origin="gui")

    def _export(self) -> None:
        from pathlib import Path
        from .postprocessing.indexed_tube import GenerationCancelled
        from .ux.background_runner import run_export_with_hud

        operation = self._selected_operation()
        if operation is None:
            return
        destination = QFileDialog.getExistingDirectory(self, self._t("export"))
        if not destination:
            return
        win = self.window() if hasattr(self, "window") else None
        hud = getattr(win, "slice_progress_hud", None) if win is not None else None
        op_id = operation.operation_id

        def _do_export(cancelled, progress_cb):
            if hasattr(self.controller, "export_operation_product"):
                try:
                    return self.controller.export_operation_product(
                        op_id, destination, cancelled=cancelled, progress_callback=progress_cb
                    )
                except TypeError:
                    return self.controller.export_operation_product(op_id, destination)
            return self.commands.execute_command("export_operation", op_id, destination, origin="gui")

        try:
            run_export_with_hud(
                _do_export,
                parent=self,
                target_name=Path(destination).name or destination,
                hud=hud,
                language=self.language,
            )
            self._last_error = None
        except GenerationCancelled:
            self._last_error = None
        except (CommandError, ValueError, TypeError, OSError) as exc:
            self._last_error = str(exc)
        self.refresh()

    def _undo(self) -> None:
        if self.commands.kernel.can_undo:
            self.commands.execute_command("undo", origin="gui")
            self.refresh()

    def _redo(self) -> None:
        if self.commands.kernel.can_redo:
            self.commands.execute_command("redo", origin="gui")
            self.refresh()

    def _operation_changed(self) -> None:
        value = self.operation_combo.currentData()
        self._selected_operation_id = None if value is None else str(value)
        self._last_error = None
        self.refresh()

    def _use_selected_edges(self) -> None:
        edges = self.viewer.selection.ordered_edge_ids()
        self.edge_ids_edit.setText(",".join(edges))
        self.reverse_flags_edit.setText(",".join("0" for _ in edges))
        if getattr(self, "curve_picker", None) is not None and not self._syncing_curve_picker:
            self.curve_picker.sync_from_selection(
                edges,
                [False for _ in edges],
                normal_mode=str(self.normal_mode_combo.currentData() or "adjacent_face"),
                normal_face_id=self.normal_face_edit.text().strip() or None,
            )

    def _on_viewer_picked(self, kind: str | None, entity_id: str | None) -> None:
        if (
            self.curve_picker is None
            or self._syncing_curve_picker
            or kind is None
            or not entity_id
        ):
            return
        if kind == "edge":
            edges = list(self.viewer.selection.ordered_edge_ids())
            if not edges:
                edges = [entity_id]
            self.curve_picker.apply_viewer_edges(edges)
        elif kind == "face":
            self.curve_picker.apply_viewer_face(entity_id)

    def auto_prepare_for_slice(self) -> bool:
        """Ensure CurvePage has an operation with complete guide-curve geometry before slicing."""
        if self.controller.cad_model is None:
            return False
        if not self.controller.operations:
            self._create()
        operation = self._selected_operation()
        if operation is None:
            return False
        if not operation.geometry.is_complete:
            if not self.edge_ids_edit.text().strip():
                if self.curve_picker is not None:
                    if getattr(self.curve_picker, "_model", None) is not self.controller.cad_model:
                        self.curve_picker.set_model(self.controller.cad_model, auto_populate=False)
                    self.curve_picker.auto_detect_and_apply(highlight=False)
                else:
                    from .ux.curve_picker import detect_curve_geometry

                    detected = detect_curve_geometry(self.controller.cad_model)
                    if detected is not None:
                        self.edge_ids_edit.setText(",".join(detected["edge_ids"]))
                        self.reverse_flags_edit.setText(
                            ",".join("1" if f else "0" for f in detected["reversed_flags"])
                        )
                        idx = self.normal_mode_combo.findData(detected["normal_mode"])
                        if idx >= 0:
                            self.normal_mode_combo.setCurrentIndex(idx)
                        self.normal_face_edit.setText(detected["support_face_id"] or "")
            operation = self._selected_operation()
            if (
                operation is not None
                and not operation.geometry.is_complete
                and self.edge_ids_edit.text().strip()
            ):
                self._apply()
        operation = self._selected_operation()
        return bool(operation is not None and operation.geometry.is_complete)

    def _load_controls(self, operation: Any) -> None:
        self.edge_ids_edit.setText(
            ",".join(item.edge.object_id for item in operation.geometry.edges)
        )
        self.reverse_flags_edit.setText(
            ",".join("1" if item.reversed else "0" for item in operation.geometry.edges)
        )
        self.normal_mode_combo.setCurrentIndex(
            max(0, self.normal_mode_combo.findData(operation.geometry.normal_mode))
        )
        self.normal_face_edit.setText(
            ""
            if operation.geometry.normal_face is None
            else operation.geometry.normal_face.object_id
        )
        if operation.geometry.specified_normal is not None:
            self.specified_normal_edit.setText(
                ",".join(f"{item:g}" for item in operation.geometry.specified_normal)
            )
        for name, widget in self._spins.items():
            widget.setValue(getattr(operation.parameters, name))
        if getattr(self, "curve_picker", None) is not None and not self._syncing_curve_picker:
            self.curve_picker.sync_from_selection(
                [item.edge.object_id for item in operation.geometry.edges],
                [bool(item.reversed) for item in operation.geometry.edges],
                normal_mode=operation.geometry.normal_mode,
                normal_face_id=(
                    None
                    if operation.geometry.normal_face is None
                    else operation.geometry.normal_face.object_id
                ),
            )

    def _selected_operation(self):
        if self._selected_operation_id is None:
            return None
        try:
            return self.controller.operation(self._selected_operation_id)
        except ValueError:
            return None

    def _refresh_issues(self, setup_issues: Any, result: Any) -> None:
        refresh_issue_list(
            self.issue_list, setup_issues, result, self.language, self._t("no_issues")
        )

    def _jump_to_issue(self) -> None:
        jump_to_issue(self.issue_list, self.viewer, self.status_label)

    def _install_generation_event_pump(self) -> None:
        self.controller.set_generation_event_pump(throttled_event_pump(QApplication.processEvents))

    def _t(self, key: str) -> str:
        return _TEXT[self.language][key]


def _preview_from_toolpath(toolpath: GeneratedToolpath) -> GCodePreview:
    import numpy as np
    from .gcode_preview import (
        GCodeTimelineArrays,
        MOVE_CODES,
        ROLE_CODES,
        TIMELINE_FLAG_HAS_SPATIAL_AXIS,
        TIMELINE_FLAG_HAS_SPATIAL_LENGTH,
    )

    segments = toolpath.to_preview_segments()
    count = len(segments)
    move_counts: Counter[str] = Counter()
    role_counts: Counter[str] = Counter()
    bounds = None
    layer_min = 0
    layer_max = -1
    timeline_arrays: GCodeTimelineArrays | None = None
    if count:
        starts_arr = np.empty((count, 3), dtype=np.float32)
        ends_arr = np.empty((count, 3), dtype=np.float32)
        layers_arr = np.empty(count, dtype=np.int32)
        line_numbers_arr = np.empty(count, dtype=np.int64)
        move_codes_arr = np.empty(count, dtype=np.uint8)
        role_codes_arr = np.empty(count, dtype=np.uint8)
        feedrates_arr = np.empty(count, dtype=np.float32)
        delta_es_arr = np.empty(count, dtype=np.float32)
        widths_arr = np.empty(count, dtype=np.float32)
        heights_arr = np.empty(count, dtype=np.float32)
        flags_arr = np.empty(count, dtype=np.uint8)
        default_move = MOVE_CODES["noop"]
        default_role = ROLE_CODES["unknown"]
        spatial_flags = np.uint8(TIMELINE_FLAG_HAS_SPATIAL_AXIS | TIMELINE_FLAG_HAS_SPATIAL_LENGTH)
        zero_flag = np.uint8(TIMELINE_FLAG_HAS_SPATIAL_AXIS)
        for i, segment in enumerate(segments):
            starts_arr[i] = segment.start
            ends_arr[i] = segment.end
            layers_arr[i] = segment.layer
            line_numbers_arr[i] = segment.line_number
            mt = segment.move_type
            er = segment.extrusion_role
            move_counts[mt] += 1
            role_counts[er] += 1
            move_codes_arr[i] = MOVE_CODES.get(mt, default_move)
            role_codes_arr[i] = ROLE_CODES.get(er, default_role)
            feedrates_arr[i] = segment.feedrate or 0.0
            delta_es_arr[i] = segment.delta_e
            widths_arr[i] = segment.width
            heights_arr[i] = segment.height
            flags_arr[i] = spatial_flags if segment.has_spatial_length else zero_flag
        layer_min = int(layers_arr.min())
        layer_max = int(layers_arr.max())
        s_min = np.minimum(starts_arr.min(axis=0), ends_arr.min(axis=0))
        s_max = np.maximum(starts_arr.max(axis=0), ends_arr.max(axis=0))
        bounds = (
            (float(s_min[0]), float(s_min[1]), float(s_min[2])),
            (float(s_max[0]), float(s_max[1]), float(s_max[2])),
        )
        empty_rot = np.zeros((count, 2), dtype=np.float32)
        timeline_arrays = GCodeTimelineArrays(
            line_numbers=line_numbers_arr,
            layers=layers_arr,
            starts=starts_arr,
            ends=ends_arr,
            rotary_starts=empty_rot,
            rotary_ends=empty_rot,
            move_codes=move_codes_arr,
            role_codes=role_codes_arr,
            feedrates=feedrates_arr,
            delta_es=delta_es_arr,
            widths=widths_arr,
            heights=heights_arr,
            machine_starts=starts_arr,
            machine_ends=ends_arr,
            flags=flags_arr,
            path_segment_indices=np.arange(count, dtype=np.int32),
        )
    return GCodePreview(
        source_path=Path(f"<generated:{toolpath.operation_id}>"),
        segments=segments,
        total_segment_count=count,
        layer_min=layer_min,
        layer_max=layer_max,
        bounds=bounds,
        move_counts=dict(move_counts),
        role_counts=dict(role_counts),
        rotary_axes=[],
        coordinate_transform=toolpath.coordinate_frame,
        timeline_arrays=timeline_arrays,
    )


__all__ = ["CurvePage"]
