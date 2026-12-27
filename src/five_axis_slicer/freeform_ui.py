"""Bilingual thin GUI adapter for the restricted Freeform controller."""

from __future__ import annotations

import json
from typing import Any, cast

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QComboBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QSizePolicy,
)

from .curve_ui import CurvePage
from .freeform_commands import FreeformCommandService
from .freeform_controller import FreeformController
from .material_plan_editor import MaterialPlanEditor, stage_candidates_for_operation
from .manufacturing.freeform_solid_parameters import SOLID_FILL_OPERATION_TYPES
from .models import PickRequest
from .tool_change_station_editor import ToolChangeStationEditor
from .ux import CollapsibleSection
from .ux.hub_blades_picker import attach_hub_blades_picker

_OPERATION_LABELS = {
    "freeform_surface": ("Surface / 曲面贴合", "Surface"),
    "freeform_thin_wall": ("Thin Wall / 薄壁", "Thin Wall"),
    "spherical_solid_fill": ("Spherical Solid / 球面实体", "Spherical Solid"),
    "surface_solid_fill": ("Surface Solid / 曲面实体", "Surface Solid"),
    "radial_solid_fill": ("Radial Solid / 径向实体", "Radial Solid"),
}


def _set_operation_labels(combo, language):
    for index in range(combo.count()):
        labels = _OPERATION_LABELS.get(combo.itemData(index))
        if labels is not None:
            combo.setItemText(index, labels[0 if language == "zh" else 1])


def _build_advanced_json_section(page) -> CollapsibleSection:
    section = CollapsibleSection("高级 / 开发者 JSON 选项", "Advanced / Developer JSON", page)
    form = QFormLayout()
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    for lbl, fld in (
        (page.guides_json_label, page.guides_json_edit),
        (page.solid_geometry_label, page.solid_geometry_edit),
        (page.solid_parameters_label, page.solid_parameters_edit),
        (page.material_plan_label, page.material_plan_edit),
        (page.tool_change_station_label, page.tool_change_station_edit),
    ):
        form.addRow(lbl, fld)
    section.add_layout(form)
    return section


class _JsonEditor(QPlainTextEdit):
    """Show complete structured inputs while keeping the editor's text API."""

    def __init__(self) -> None:
        super().__init__()
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.setTabChangesFocus(True)
        self.setFixedHeight(112)

    def text(self) -> str:
        return self.toPlainText()

    def setText(self, value: str) -> None:  # noqa: N802 - QLineEdit-compatible adapter
        self.setPlainText(value)


class FreeformPage(CurvePage):
    """Reuse the proven Curve editor shell while exposing Freeform semantics."""

    def __init__(self, parent=None, *, controller: FreeformController, viewer_factory=None):
        self._apply_failed = False
        super().__init__(
            parent,
            controller=cast(Any, controller),
            viewer_factory=viewer_factory,
        )
        self.editor_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.editor_scroll.setMinimumWidth(400)
        self.editor_scroll.setMaximumWidth(500)
        if self.editor_scroll.widget() is not None:
            self.editor_scroll.widget().setSizePolicy(
                QSizePolicy.Ignored, QSizePolicy.MinimumExpanding
            )
        self.commands = cast(Any, FreeformCommandService(controller))
        self.operation_type_combo.clear()
        self.operation_type_combo.addItem("Surface / 曲面贴合", "freeform_surface")
        self.operation_type_combo.addItem("Thin Wall / 薄壁", "freeform_thin_wall")
        self.operation_type_combo.addItem("Spherical Solid / 球面实体", "spherical_solid_fill")
        self.operation_type_combo.addItem("Surface Solid / 曲面实体", "surface_solid_fill")
        self.operation_type_combo.addItem("Radial Solid / 径向实体", "radial_solid_fill")
        self.normal_mode_combo.setVisible(False)
        self.specified_normal_edit.setVisible(False)
        self._install_generation_event_pump()
        self.hub_blades_picker = attach_hub_blades_picker(self)
        self.set_language(self.language)
        self.refresh()

    def auto_prepare_for_slice(self) -> bool:
        """Override CurvePage.auto_prepare_for_slice with Freeform Hub+Blades preparation."""
        model = self.controller.cad_model
        if model is None:
            return False
        picker = getattr(self, "hub_blades_picker", None)
        if picker is not None:
            if getattr(picker, "_model", None) is not model:
                picker.set_model(model, auto_populate=False)
            if not self.solid_geometry_edit.text().strip() and len(getattr(model, "bodies", ())) >= 2:
                picker.auto_detect_and_apply(highlight=False)
            elif picker.latest_json and not self.solid_geometry_edit.text().strip():
                self.solid_geometry_edit.setText(picker.latest_json)
        if not self.controller.operations and self.create_button.isEnabled():
            self._create()
        if self.apply_button.isEnabled():
            self._apply()
        return bool(self.generate_button.isEnabled())

    def _build_parameter_form(self, layout):
        super()._build_parameter_form(layout)
        extra = QFormLayout()
        extra.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        extra.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        self.face_ids_edit = QLineEdit()
        self.guides_json_edit = _JsonEditor()
        guides_example = '[{"edge_ids":["..."],"reversed_flags":[false],"face_id":"..."}]'
        self.guides_json_edit.setPlaceholderText("[{...}]")
        self.guides_json_edit.setToolTip(guides_example)
        self.material_plan_edit = _JsonEditor()
        self.material_plan_edit.setPlaceholderText("{...}")
        self.material_plan_edit.setToolTip('{"schema_version":1,"plan_id":"..."}')
        self.material_plan_button = QPushButton()
        self.material_plan_button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.material_plan_button.clicked.connect(self._edit_material_plan)
        self.tool_change_station_edit = _JsonEditor()
        self.tool_change_station_edit.setPlaceholderText('{"clearance_z_mm":...,"cutter_xyz_mm":[...]}')
        self.tool_change_station_button = QPushButton()
        self.tool_change_station_button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.tool_change_station_button.clicked.connect(self._edit_tool_change_station)
        self.face_ids_label = QLabel()
        self.guides_json_label = QLabel()
        self.material_plan_label = QLabel()
        self.tool_change_station_label = QLabel()
        self.solid_geometry_edit = _JsonEditor()
        self.solid_geometry_edit.setFixedHeight(180)
        self.solid_geometry_edit.setPlaceholderText('{"body_ids":["..."]}')
        self.solid_geometry_summary = QLabel()
        self.solid_geometry_summary.setWordWrap(True)
        self.solid_geometry_edit.textChanged.connect(self._update_solid_geometry_summary)
        self.solid_parameters_edit = _JsonEditor()
        self.solid_parameters_edit.setFixedHeight(148)
        self.solid_parameters_edit.setPlaceholderText('{"substrate_radius_mm":40.0}')
        self.surface_growth_label = QLabel()
        self.surface_growth_combo = QComboBox()
        self.surface_growth_combo.addItem("", "surface_thickness")
        self.surface_growth_combo.addItem("", "root_edge_outward")
        self.solid_geometry_label = QLabel()
        self.solid_parameters_label = QLabel()
        extra.addRow(self.face_ids_label, self.face_ids_edit)
        extra.addRow(self.solid_geometry_summary)
        extra.addRow(self.surface_growth_label, self.surface_growth_combo)
        extra.addRow(self.material_plan_button)
        extra.addRow(self.tool_change_station_button)
        layout.addLayout(extra)

        self.advanced_json_section = _build_advanced_json_section(self)
        layout.addWidget(self.advanced_json_section)

    def set_language(self, language):
        super().set_language(language)
        if not hasattr(self, "face_ids_label"):
            return
        zh = self.language == "zh"
        _set_operation_labels(self.operation_type_combo, self.language)
        self.title_label.setText("自由曲面离线工作台" if zh else "Freeform Offline Workbench")
        self.face_ids_label.setText("受限面组 ID" if zh else "Bounded face IDs")
        self.guides_json_label.setText("多导引线 JSON" if zh else "Multiple guides JSON")
        self.material_plan_label.setText("材料计划 JSON" if zh else "Material plan JSON")
        self.material_plan_button.setText(
            "编辑材料表…" if zh else "Edit material table…"
        )
        self.tool_change_station_label.setText(
            "换料站坐标 JSON" if zh else "Tool-change station JSON"
        )
        self.tool_change_station_button.setText(
            "编辑换料站…" if zh else "Edit tool-change station…"
        )
        self.solid_geometry_label.setText(
            "实体曲层选择 JSON" if zh else "Solid-fill selection JSON"
        )
        self.solid_parameters_label.setText(
            "实体曲层附加参数 JSON" if zh else "Solid-fill extra parameters JSON"
        )
        self.surface_growth_label.setText("曲面实体生长方式" if zh else "Surface-solid growth")
        self.surface_growth_combo.setItemText(
            0, "沿侧面厚度叠层" if zh else "Layers through surface thickness"
        )
        self.surface_growth_combo.setItemText(
            1, "从根边向外生长" if zh else "Grow outward from root edge"
        )
        self._update_solid_geometry_summary()
        self.advanced_json_section.set_language(self.language)
        self._refresh_mode_text(self._selected_operation())
        if not zh:
            self.generate_button.setText("Generate")
            self.export_button.setText("Export bundle")

    def set_controller(self, controller):
        self.controller = controller
        self.commands = cast(Any, FreeformCommandService(controller))
        self._selected_operation_id = None
        self._last_error = None
        self._loaded_preview_key = None
        self._precomputed_preview = None
        self._install_generation_event_pump()
        # A result preview belongs to its source project; the VTK viewer otherwise
        # repaints the previous project's paths over the newly loaded STEP.
        self.viewer.clear_gcode_preview()
        if controller.cad_model is None:
            self.viewer.clear_model()
        else:
            self.viewer.load_model(controller.cad_model)
        if hasattr(self, "hub_blades_picker"):
            m = controller.cad_model
            multi = m is not None and len(getattr(m, "bodies", ())) >= 2
            self.hub_blades_picker.setVisible(multi)
            if multi:
                self.hub_blades_picker.set_model(m, auto_populate=not controller.operations)
        self._set_pick_kind()
        self.refresh()

    def _set_pick_kind(self, *_ignored):
        kind = self.pick_kind_combo.currentData()
        if kind is None:
            return
        operation = self._selected_operation()
        solid = operation is not None and operation.operation_type in SOLID_FILL_OPERATION_TYPES
        self.viewer.set_pick_request(
            PickRequest(kind, multiple=kind in {"body", "edge"} or (kind == "face" and solid))
        )

    def _apply(self):
        operation = self._selected_operation()
        if operation is None:
            return
        try:
            if operation.operation_type in SOLID_FILL_OPERATION_TYPES:
                self._apply_solid(operation)
                self._last_error = None
                self.refresh()
                return
            edge_ids, flags = self._directed_edge_inputs()
            guide_face = self.normal_face_edit.text().strip()
            face_ids = tuple(
                item.strip() for item in self.face_ids_edit.text().split(",") if item.strip()
            )
            if not face_ids and guide_face:
                face_ids = (guide_face,)
            material_text = self.material_plan_edit.text().strip()
            material = None if not material_text else json.loads(material_text)
            station_text = self.tool_change_station_edit.text().strip()
            station = None if not station_text else json.loads(station_text)
            guides_text = self.guides_json_edit.text().strip()
            guides = (
                tuple(json.loads(guides_text))
                if guides_text
                else ({"edge_ids": edge_ids, "reversed_flags": flags, "face_id": guide_face},)
            )
            if not guides or any(not isinstance(item, dict) for item in guides):
                raise ValueError("multiple guides JSON must be a non-empty array of objects")
            values = {name: widget.value() for name, widget in self._spins.items()}
            parameters = {
                "sampling_step_mm": values["sampling_step_mm"],
                "chord_error_mm": values["chord_error_mm"],
                "chain_tolerance_mm": values["chain_tolerance_mm"],
                "bead_width_mm": values["bead_width_mm"],
                "layer_height_mm": values["layer_height_mm"],
                "feedrate_mm_min": values["feedrate_mm_min"],
                "travel_feedrate_mm_min": values["travel_feedrate_mm_min"],
                "retract_length_mm": values["retract_length_mm"],
                "path_spacing_mm": values["offset_spacing_mm"],
                "path_count": values["offset_pass_count"],
                "layer_count": values["layer_count"],
            }
            self.commands.execute_command(
                "set_operation",
                operation_id=operation.operation_id,
                face_ids=face_ids,
                guides=guides,
                material_plan=material,
                tool_change_station=station,
                origin="gui",
                **parameters,
            )
            self._last_error = None
        except Exception as exc:
            self._last_error = str(exc)
            self._apply_failed = True
            self.refresh(reload_controls=False)
            return
        self.refresh()

    def _edit_material_plan(self):
        try:
            source = self.material_plan_edit.text().strip()
            payload = {} if not source else json.loads(source)
            if not isinstance(payload, dict):
                raise ValueError("material plan JSON must be an object")
        except (TypeError, ValueError) as exc:
            self._last_error = str(exc)
            self.status_label.setText(self._last_error)
            return
        operation = self._selected_operation()
        result = None if operation is None else self.controller.product_result(operation.operation_id)
        product_state = (
            None if operation is None else self.controller.product_state(operation.operation_id)
        )
        if product_state is None or product_state.status not in {"ready", "warning"}:
            result = None
        editor = MaterialPlanEditor(
            payload,
            language=self.language,
            stage_candidates=stage_candidates_for_operation(
                operation,
                language=self.language,
                toolpath=None if result is None else result.toolpath,
            ),
            parent=self,
        )
        if editor.exec_() and editor.result_payload is not None:
            self.material_plan_edit.setText(
                json.dumps(editor.result_payload, ensure_ascii=False, indent=2)
            )

    def _edit_tool_change_station(self):
        try:
            source = self.tool_change_station_edit.text().strip()
            payload = {} if not source else json.loads(source)
            if not isinstance(payload, dict):
                raise ValueError("tool-change station JSON must be an object")
        except (TypeError, ValueError) as exc:
            self._last_error = str(exc)
            self.status_label.setText(self._last_error)
            return
        editor = ToolChangeStationEditor(payload, language=self.language, parent=self)
        if editor.exec_() and editor.result_payload is not None:
            self.tool_change_station_edit.setText(
                json.dumps(editor.result_payload, ensure_ascii=False, indent=2)
            )
            self._last_error = None

    def _apply_solid(self, operation):
        geometry_text = self.solid_geometry_edit.text().strip()
        if not geometry_text:
            raise ValueError("solid-fill selection JSON is required")
        geometry = json.loads(geometry_text)
        if not isinstance(geometry, dict):
            raise ValueError("solid-fill selection JSON must be an object")
        extra_text = self.solid_parameters_edit.text().strip()
        extra = {} if not extra_text else json.loads(extra_text)
        if not isinstance(extra, dict):
            raise ValueError("solid-fill extra parameters JSON must be an object")
        values = {name: widget.value() for name, widget in self._spins.items()}
        parameters = {
            "sampling_step_mm": values["sampling_step_mm"],
            "bead_width_mm": values["bead_width_mm"],
            "layer_height_mm": values["layer_height_mm"],
            "deposition_feedrate_mm_min": values["feedrate_mm_min"],
            "travel_feedrate_mm_min": values["travel_feedrate_mm_min"],
            "retract_length_mm": values["retract_length_mm"],
            "path_spacing_mm": values["offset_spacing_mm"],
            **extra,
        }
        if operation.operation_type == "surface_solid_fill":
            parameters["surface_growth_strategy"] = self.surface_growth_combo.currentData()
        material_text = self.material_plan_edit.text().strip()
        material = None if not material_text else json.loads(material_text)
        station_text = self.tool_change_station_edit.text().strip()
        station = None if not station_text else json.loads(station_text)
        self.commands.execute_command(
            "set_operation",
            operation_id=operation.operation_id,
            solid_geometry=geometry,
            material_plan=material,
            tool_change_station=station,
            origin="gui",
            **parameters,
        )

    def _load_controls(self, operation):
        self._apply_failed = False
        self._set_pick_kind()
        is_solid = operation.operation_type in SOLID_FILL_OPERATION_TYPES
        self._set_mode_visibility(is_solid)
        self._refresh_mode_text(operation)
        self.solid_geometry_edit.setText(
            "" if operation.solid_geometry is None else _solid_geometry_input_json(operation)
        )
        self.solid_parameters_edit.setText(
            ""
            if not is_solid or operation.solid_parameters is None
            else json.dumps(
                _solid_extra_parameters(operation.solid_parameters),
                ensure_ascii=False,
                indent=2,
            )
        )
        growth_strategy = (
            "surface_thickness" if operation.solid_parameters is None
            else operation.solid_parameters.surface_growth_strategy
        )
        self.surface_growth_combo.setCurrentIndex(
            self.surface_growth_combo.findData(growth_strategy)
        )
        guide = operation.geometry.guides[0] if operation.geometry.guides else None
        self.face_ids_edit.setText(",".join(item.object_id for item in operation.geometry.faces))
        self.edge_ids_edit.setText(
            "" if guide is None else ",".join(item.edge.object_id for item in guide.edges)
        )
        self.reverse_flags_edit.setText(
            "" if guide is None else ",".join("1" if item.reversed else "0" for item in guide.edges)
        )
        self.normal_face_edit.setText(
            "" if guide is None or guide.normal_face is None else guide.normal_face.object_id
        )
        self.guides_json_edit.setText(_guides_json(operation))
        self.material_plan_edit.setText(
            ""
            if operation.material_plan is None
            else json.dumps(
                operation.material_plan.to_json(), ensure_ascii=False, indent=2
            )
        )
        station = cast(FreeformController, self.controller).controller_profile.tool_change_station
        self.tool_change_station_edit.setText(
            "" if station is None else json.dumps(
                station.to_json(), ensure_ascii=False, indent=2
            )
        )
        self._load_numeric_controls(operation, is_solid)

    def _load_numeric_controls(self, operation, is_solid: bool) -> None:
        source_parameters = (
            operation.solid_parameters if is_solid else operation.parameters
        )
        mapping = {
            "sampling_step_mm": source_parameters.sampling_step_mm,
            "chord_error_mm": operation.parameters.chord_error_mm,
            "chain_tolerance_mm": operation.parameters.chain_tolerance_mm,
            "bead_width_mm": source_parameters.bead_width_mm,
            "layer_height_mm": source_parameters.layer_height_mm,
            "feedrate_mm_min": (
                source_parameters.deposition_feedrate_mm_min
                if is_solid
                else source_parameters.feedrate_mm_min
            ),
            "travel_feedrate_mm_min": source_parameters.travel_feedrate_mm_min,
            "retract_length_mm": source_parameters.retract_length_mm,
            "dwell_s": 0.0,
            "offset_spacing_mm": source_parameters.path_spacing_mm,
            "layer_count": 1 if is_solid else operation.parameters.layer_count,
            "offset_pass_count": 1 if is_solid else operation.parameters.path_count,
        }
        for name, widget in self._spins.items():
            widget.setValue(mapping[name])

    def _set_mode_visibility(self, is_solid: bool) -> None:
        hidden_for_solid = {
            "edges", "reverse", "normal_mode", "face", "normal", "chord",
            "tolerance", "dwell", "layers", "passes",
        }
        for form, label, key in self._rows:
            row, _role = form.getWidgetPosition(label)
            if row is None:
                continue
            field = form.itemAt(row, QFormLayout.ItemRole.FieldRole)
            visible = key not in hidden_for_solid if is_solid else key != "normal_mode"
            label.setVisible(visible)
            widget = field.widget() if field is not None else None
            if widget is not None:
                widget.setVisible(visible)
        for label, field in (
            (self.face_ids_label, self.face_ids_edit),
            (self.guides_json_label, self.guides_json_edit),
        ):
            label.setVisible(not is_solid)
            field.setVisible(not is_solid)
        for label, field in (
            (self.solid_geometry_label, self.solid_geometry_edit),
            (self.solid_parameters_label, self.solid_parameters_edit),
        ):
            label.setVisible(is_solid)
            field.setVisible(is_solid)
        self.solid_geometry_summary.setVisible(is_solid)
        is_surf = is_solid and self._selected_operation() is not None and self._selected_operation().operation_type == "surface_solid_fill"
        self.surface_growth_label.setVisible(is_surf)
        self.surface_growth_combo.setVisible(is_surf)
        for attr, flag in (("pick_kind_label", not is_solid), ("pick_kind_combo", not is_solid)):
            if hasattr(self, attr):
                getattr(self, attr).setVisible(flag)

    def _update_solid_geometry_summary(self) -> None:
        zh = self.language == "zh"
        source = self.solid_geometry_edit.text().strip()
        if not source:
            summary = "未选择实体角色" if zh else "No solid roles selected"
        else:
            try:
                payload = json.loads(source)
                if not isinstance(payload, dict):
                    raise ValueError("solid roles must be an object")
            except (ValueError, TypeError):
                summary = "角色 JSON 格式有误" if zh else "Invalid role JSON"
            else:
                parts = []
                substrate = payload.get("substrate_body_id")
                if substrate:
                    parts.append(("基体" if zh else "Substrate") + f": {substrate}")
                hub = payload.get("hub_body_id")
                if hub:
                    parts.append(("轮毂" if zh else "Hub") + f": {hub}")
                bodies = payload.get("blades", payload.get("bodies", payload.get("body_ids", [])))
                if isinstance(bodies, list):
                    ids = [
                        item.get("body_id", "") if isinstance(item, dict) else str(item)
                        for item in bodies
                    ]
                    ids = [item for item in ids if item]
                    if ids:
                        label = (
                            ("叶片" if zh else "Blades")
                            if "blades" in payload
                            else ("实体" if zh else "Bodies")
                        )
                        parts.append(f"{label}: {', '.join(ids)}")
                separator = "；" if zh else "; "
                summary = (
                    ("待核对角色：" if zh else "Review roles: ") + separator.join(parts)
                    if parts
                    else ("未选择实体角色" if zh else "No solid roles selected")
                )
        self.solid_geometry_summary.setText(summary)

    def _refresh_mode_text(self, operation) -> None:
        solid = operation is not None and operation.operation_type in SOLID_FILL_OPERATION_TYPES
        zh = self.language == "zh"
        if solid:
            self.use_selection_button.setText(
                "从 Viewer 已选几何建立候选" if zh else "Use selected geometry"
            )
            self.help_label.setText(
                "核对实体、基体、面和根边的角色及生长轴，再应用。多实体自动候选按体积推断基体，必须人工复核。实际参数与打印效果以设备调试为准。"
                if zh else
                "Confirm feature/substrate bodies, surface/root roles and growth axis before Apply. The multi-body candidate guesses the substrate by volume; verify it. Actual settings and print results depend on testing with your equipment."
            )
        else:
            self.use_selection_button.setText(
                "采用 Viewer 已选边" if zh else "Use selected edges"
            )
            self.help_label.setText(
                "选择受限面组和贴附于明确邻面的导引边链。可用普通字段编辑一条导引线，也可用 JSON 一次提交多条。实际参数与打印效果以设备调试为准。"
                if zh else
                "Select a bounded face group and guide chains attached to explicit faces. Edit one guide with the normal fields or submit multiple guides as JSON. Actual settings and print results depend on testing with your equipment."
            )

    def _refresh_buttons(self, operation, result, state):
        super()._refresh_buttons(operation, result, state)
        if operation is not None and operation.operation_type in SOLID_FILL_OPERATION_TYPES:
            complete = operation.solid_geometry is not None
            self.generate_button.setEnabled(complete and not self._generation_in_progress)
        if self._apply_failed:
            self.generate_button.setEnabled(False)
            self.export_button.setEnabled(False)

    def _use_selected_edges(self):
        operation = self._selected_operation()
        if operation is not None and operation.operation_type in SOLID_FILL_OPERATION_TYPES:
            try:
                payload = _solid_selection_from_viewer(operation.operation_type, self.controller.cad_model, self.viewer.selection)
                self.solid_geometry_edit.setText(
                    json.dumps(payload, ensure_ascii=False, indent=2)
                )
                self._last_error = None
            except Exception as exc:
                self._last_error = str(exc)
            self.status_label.setText(self._last_error or "Selection captured; apply to persist it.")
            return
        super()._use_selected_edges()
        faces = sorted(self.viewer.selection.face_ids)
        if faces:
            self.face_ids_edit.setText(",".join(faces))
            self.normal_face_edit.setText(faces[0])


def _guides_json(operation):
    if len(operation.geometry.guides) <= 1:
        return ""
    payload = [
        {
            "edge_ids": [item.edge.object_id for item in guide.edges],
            "reversed_flags": [item.reversed for item in guide.edges],
            "face_id": guide.normal_face.object_id,
        }
        for guide in operation.geometry.guides
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _solid_geometry_input_json(operation):
    payload = operation.solid_geometry.to_json()
    operation_type = payload.pop("operation_type")
    substrate = payload.pop("substrate_body", None)
    if substrate is not None:
        payload["substrate_body_id"] = substrate["object_id"]
    if operation_type == "spherical_solid_fill":
        payload["body_ids"] = [item["object_id"] for item in payload.pop("bodies")]
    elif operation_type == "surface_solid_fill":
        payload["bodies"] = [
            {
                "body_id": item["body"]["object_id"],
                "surface_face_id": item["surface_face"]["object_id"],
                "opposite_face_id": item["opposite_face"]["object_id"],
                "root_edge_id": item["root_edge"]["object_id"],
            }
            for item in payload["bodies"]
        ]
    else:
        payload["hub_body_id"] = payload.pop("hub_body")["object_id"]
        payload["blades"] = [
            {
                "body_id": item["body"]["object_id"],
                "root_face_id": item["root_face"]["object_id"],
                "outer_face_id": item["outer_face"]["object_id"],
            }
            for item in payload["blades"]
        ]
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _solid_extra_parameters(parameters):
    common = {
        "sampling_step_mm",
        "bead_width_mm",
        "layer_height_mm",
        "deposition_feedrate_mm_min",
        "travel_feedrate_mm_min",
        "retract_length_mm",
        "path_spacing_mm",
        "surface_growth_strategy",
    }
    return {key: value for key, value in parameters.to_json().items() if key not in common}


def _solid_selection_from_viewer(operation_type, model, selection):
    if model is None:
        raise ValueError("no CAD model is attached")
    body_ids = sorted(selection.body_ids)
    face_ids = sorted(selection.face_ids)
    edge_ids = sorted(selection.edge_ids)
    if operation_type == "spherical_solid_fill":
        if not body_ids:
            raise ValueError("select at least one solid body")
        substrate = None
        if len(body_ids) > 1:
            substrate = max(
                (model.body_map[item] for item in body_ids), key=lambda item: item.volume or 0.0
            ).body_id
            body_ids.remove(substrate)
        return {
            "body_ids": body_ids,
            "center_mm": [0.0, 0.0, 0.0],
            **({} if substrate is None else {"substrate_body_id": substrate}),
        }
    if operation_type == "surface_solid_fill":
        bodies = []
        for edge_id in edge_ids:
            edge = model.edge_map[edge_id]
            selected_faces = [
                model.face_map[item]
                for item in face_ids
                if model.face_map[item].body_id == edge.body_id
            ]
            surface = next((item for item in selected_faces if item.face_id in edge.face_ids), None)
            opposite = next((item for item in selected_faces if item is not surface), None)
            if surface is None or opposite is None:
                raise ValueError("each surface-solid body needs a root edge and two selected faces")
            bodies.append(
                {
                    "body_id": edge.body_id,
                    "surface_face_id": surface.face_id,
                    "opposite_face_id": opposite.face_id,
                    "root_edge_id": edge_id,
                }
            )
        if not bodies:
            raise ValueError("select root edge plus surface and opposite face for each body")
        selected_body_ids = set(body_ids) - {item["body_id"] for item in bodies}
        substrate = (
            None
            if not selected_body_ids
            else max(
                (model.body_map[item] for item in selected_body_ids),
                key=lambda item: item.volume or 0.0,
            ).body_id
        )
        return {
            "bodies": bodies,
            **({} if substrate is None else {"substrate_body_id": substrate}),
        }
    if len(body_ids) < 2:
        raise ValueError("select the hub body and at least one blade body")
    hub = max((model.body_map[item] for item in body_ids), key=lambda item: item.volume or 0.0)
    blades = []
    for body_id in body_ids:
        if body_id == hub.body_id:
            continue
        faces = [model.face_map[item] for item in face_ids if model.face_map[item].body_id == body_id]
        if len(faces) != 2:
            raise ValueError("each radial blade needs exactly two selected radial boundary faces")
        faces.sort(key=lambda item: (item.centroid[0] ** 2 + item.centroid[1] ** 2) ** 0.5)
        blades.append(
            {
                "body_id": body_id,
                "root_face_id": faces[0].face_id,
                "outer_face_id": faces[1].face_id,
            }
        )
    return {
        "hub_body_id": hub.body_id,
        "blades": blades,
        "axis_origin_mm": [0.0, 0.0, 0.0],
        "axis_direction": [0.0, 0.0, 1.0],
        "substrate_body_id": hub.body_id,
    }


__all__ = ["FreeformPage"]
