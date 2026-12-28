"""Visual Hub + Blades selector for 5-axis radial/surface solid-fill slicing.

五轴“中心轮毂 + 外围叶片”可视化选择器（告别手写 JSON）：
- 自动识别中心基体（轮毂）与周围各叶片实体，并自动匹配每片叶片的根面与外端面；
- 支持下拉重选轮毂、勾选/取消单个叶片，实时同步回 Freeform 的底层数据结构。
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any

from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def _body_center_xy(body: Any) -> tuple[float, float]:
    bb = getattr(body, "bounds", None)
    if bb is None:
        return (0.0, 0.0)
    return (
        (bb.minimum[0] + bb.maximum[0]) * 0.5,
        (bb.minimum[1] + bb.maximum[1]) * 0.5,
    )


def _face_radial_dist(face: Any, cx: float, cy: float) -> float:
    c = getattr(face, "centroid", None)
    if c is None:
        return 0.0
    return math.hypot(c[0] - cx, c[1] - cy)


def _face_radial_bounds(model: Any, face: Any, cx: float, cy: float) -> tuple[float, float]:
    face_shapes = getattr(model, "face_shapes", None)
    shape = face_shapes.get(face.face_id) if isinstance(face_shapes, dict) else None
    if shape is None:
        d = _face_radial_dist(face, cx, cy)
        return d, d
    try:
        from OCP.BRep import BRep_Tool
        from OCP.BRepTools import BRepTools

        u0, u1, v0, v1 = BRepTools.UVBounds_s(shape)
        surf = BRep_Tool.Surface_s(shape)
        r_min, r_max = math.inf, -math.inf
        steps = 8
        for i in range(steps + 1):
            u = u0 + (u1 - u0) * i / steps
            for j in range(steps + 1):
                v = v0 + (v1 - v0) * j / steps
                pt = surf.Value(u, v)
                r = math.hypot(pt.X() - cx, pt.Y() - cy)
                r_min = min(r_min, r)
                r_max = max(r_max, r)
        if math.isfinite(r_min) and math.isfinite(r_max):
            return r_min, r_max
    except Exception:  # noqa: BLE001 - fall back to centroid on non-OCCT stubs
        pass
    d = _face_radial_dist(face, cx, cy)
    return d, d


def _select_blade_face_pair(model: Any, bfaces: list[Any], cx: float, cy: float) -> tuple[Any, Any]:
    ranges = {f.face_id: _face_radial_bounds(model, f, cx, cy) for f in bfaces}
    root_face = min(bfaces, key=lambda f: (ranges[f.face_id][1], ranges[f.face_id][0]))
    outer_face = max(bfaces, key=lambda f: (ranges[f.face_id][0], ranges[f.face_id][1]))
    return root_face, outer_face


def detect_hub_and_blades_payload(
    model: Any,
    *,
    hub_body_id: str | None = None,
    blade_body_ids: list[str] | None = None,
    include_hub_toolpath: bool = True,
) -> dict[str, Any] | None:
    """Build a valid `radial_solid_fill` geometry dict from *model* automatically.
    根据几何中心与体积自动识别中心轮毂和外围叶片，并匹配每片叶片的根面与外端面。
    """
    bodies = list(getattr(model, "bodies", ()))
    if len(bodies) < 2:
        return None
    if hub_body_id is None:
        # 优先选择最靠近 (0,0) 且体积较大的中心实体作为轮毂 / Pick central body nearest axis.
        hub = min(
            bodies,
            key=lambda b: (math.hypot(*_body_center_xy(b)), -(float(getattr(b, "volume", 0.0) or 0.0))),
        )
        hub_body_id = hub.body_id
    else:
        hub = next((b for b in bodies if b.body_id == hub_body_id), bodies[0])

    cx, cy = _body_center_xy(hub)
    selected_blades = (
        [b for b in bodies if b.body_id in set(blade_body_ids) and b.body_id != hub_body_id]
        if blade_body_ids is not None
        else [b for b in bodies if b.body_id != hub_body_id]
    )
    if not selected_blades:
        return None

    faces_by_body: dict[str, list[Any]] = {}
    for face in getattr(model, "faces", ()):
        faces_by_body.setdefault(face.body_id, []).append(face)

    blade_entries = []
    for blade in selected_blades:
        bfaces = faces_by_body.get(blade.body_id, [])
        if len(bfaces) < 2:
            continue
        root_face, outer_face = _select_blade_face_pair(model, bfaces, cx, cy)
        blade_entries.append(
            {
                "body_id": blade.body_id,
                "root_face_id": root_face.face_id,
                "outer_face_id": outer_face.face_id,
            }
        )
    if not blade_entries:
        return None
    axis_origin = [0.0, 0.0, 0.0] if math.hypot(cx, cy) < 5.0 else [round(cx, 4), round(cy, 4), 0.0]
    payload: dict[str, Any] = {
        "hub_body_id": hub_body_id,
        "axis_origin_mm": axis_origin,
        "axis_direction": [0.0, 0.0, 1.0],
        "blades": blade_entries,
    }
    if include_hub_toolpath:
        payload["substrate_body_id"] = hub_body_id
    return payload


class _FullRowCheckFilter(QObject):
    """Toggle checkable QListWidgetItem when clicking the row text outside the checkbox box."""

    def __init__(self, list_widget: QListWidget) -> None:
        super().__init__(list_widget)
        self._list = list_widget

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.MouseButtonRelease and getattr(event, "button", lambda: None)() == Qt.LeftButton:
            pos = event.pos()
            item = self._list.itemAt(pos)
            if item is not None and bool(item.flags() & Qt.ItemIsUserCheckable):
                rect = self._list.visualItemRect(item)
                if pos.x() > rect.left() + 24:
                    item.setCheckState(Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked)
        return super().eventFilter(obj, event)


def install_full_row_check_toggle(list_widget: QListWidget) -> None:
    """Allow clicking anywhere on a checkable row (not just its small checkbox) to toggle it."""
    flt = _FullRowCheckFilter(list_widget)
    list_widget.viewport().installEventFilter(flt)
    list_widget._full_row_check_filter = flt  # type: ignore[attr-defined]


class HubBladesPickerWidget(QGroupBox):
    """Compact visual selector for central hub + surrounding blades (zero manual JSON).
    中心轮毂 + 四周围叶片可视化选区控件，彻底替代手写 JSON。
    """

    def __init__(
        self,
        parent: QWidget,
        *,
        on_payload_changed: Callable[[str], None],
        on_highlight_bodies: Callable[[list[str]], None] | None = None,
    ) -> None:
        super().__init__("中心轮毂与周围叶片 (Hub / Blades)", parent)
        self._model: Any | None = None
        self._language = "zh"
        self._last_payload: dict[str, Any] | None = None
        self._on_payload_changed = on_payload_changed
        self._on_highlight_bodies = on_highlight_bodies
        self._updating = False
        self.latest_json: str = ""

        lay = QVBoxLayout(self)
        lay.setSpacing(6)

        top = QHBoxLayout()
        self.auto_btn = QPushButton("⚡ 自动识别轮毂与叶片", self)
        self.auto_btn.setObjectName("primaryButton")
        self.auto_btn.clicked.connect(lambda: self.auto_detect_and_apply(highlight=False))
        top.addWidget(self.auto_btn)
        lay.addLayout(top)

        hub_row = QHBoxLayout()
        self._hub_label = QLabel("中心轮毂体:", self)
        hub_row.addWidget(self._hub_label)
        self.hub_combo = QComboBox(self)
        self.hub_combo.currentIndexChanged.connect(self._on_hub_changed)
        self.hub_combo.highlighted.connect(self._highlight_hub_index)
        hub_row.addWidget(self.hub_combo, 1)
        lay.addLayout(hub_row)

        self.include_hub_checkbox = QCheckBox("同时打印中心轮毂/基体圆柱（与叶片一体成型）", self)
        self.include_hub_checkbox.setChecked(True)
        self.include_hub_checkbox.toggled.connect(lambda _c: self._emit_current())
        lay.addWidget(self.include_hub_checkbox)

        self._blades_label = QLabel("周围叶片体（勾选参与切片，点击高亮预览）:", self)
        lay.addWidget(self._blades_label)
        self.blade_list = QListWidget(self)
        self.blade_list.setMaximumHeight(110)
        self.blade_list.setMouseTracking(True)
        self.blade_list.itemChanged.connect(self._on_blade_checked_changed)
        self.blade_list.currentItemChanged.connect(self._highlight_blade_item)
        self.blade_list.itemClicked.connect(self._highlight_blade_item)
        self.blade_list.itemEntered.connect(self._highlight_blade_item)
        install_full_row_check_toggle(self.blade_list)
        lay.addWidget(self.blade_list)

        self.status_label = QLabel("导入多体模型后点上方【自动识别】即可完成选区。", self)
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import base_ui_language

        self._language = base_ui_language(language)
        is_en = self._language == "en"
        self.setTitle("Hub & Surrounding Blades" if is_en else "中心轮毂与周围叶片 (Hub / Blades)")
        self.auto_btn.setText(
            "⚡ Auto-Detect Hub & Blades" if is_en else "⚡ 自动识别轮毂与叶片"
        )
        self._hub_label.setText("Center Hub Body:" if is_en else "中心轮毂体:")
        self.include_hub_checkbox.setText(
            "Also print center hub / base cylinder (monolithic with blades)"
            if is_en
            else "同时打印中心轮毂/基体圆柱（与叶片一体成型）"
        )
        self._blades_label.setText(
            "Blade Bodies (check to slice, click to highlight):"
            if is_en
            else "周围叶片体（勾选参与切片，点击高亮预览）:"
        )
        if self._last_payload is not None:
            self._update_status_from_payload(self._last_payload)
        else:
            self.status_label.setText(
                "Load a multi-body model and click [Auto-Detect] above."
                if is_en
                else "导入多体模型后点上方【自动识别】即可完成选区。"
            )

    def _highlight(self, body_ids: list[str]) -> None:
        if self._on_highlight_bodies is not None:
            self._on_highlight_bodies(body_ids)

    def _highlight_hub_index(self, index: int) -> None:
        bid = self.hub_combo.itemData(index)
        if bid:
            self._highlight([str(bid)])

    def _on_hub_changed(self, index: int) -> None:
        if self._updating:
            return
        self._highlight_hub_index(index)
        self._emit_current()

    def _highlight_blade_item(self, item: QListWidgetItem | None, _prev: QListWidgetItem | None = None) -> None:
        if item is None:
            return
        bid = item.data(Qt.UserRole)
        if bid:
            self._highlight([str(bid)])

    def _on_blade_checked_changed(self, item: QListWidgetItem) -> None:
        if self._updating:
            return
        self._emit_current()
        checked_ids = [
            str(self.blade_list.item(r).data(Qt.UserRole))
            for r in range(self.blade_list.count())
            if self.blade_list.item(r).checkState() == Qt.Checked
        ]
        if checked_ids:
            self._highlight(checked_ids)
        else:
            self._highlight_blade_item(item)

    def _default_status_text(self, body_count: int) -> str:
        is_en = self._language == "en"
        if body_count == 1:
            return (
                "Current model has fewer than 2 bodies; cannot split into Hub + Blades."
                if is_en
                else "当前模型少于 2 个实体，无法按“轮毂+叶片”拆分。"
            )
        return (
            "Load a multi-body model and click [Auto-Detect] above."
            if is_en
            else "导入多体模型后点上方【自动识别】即可完成选区。"
        )

    def set_model(self, model: Any | None, *, auto_populate: bool = False) -> None:
        self._model = model
        self._last_payload = None
        self.latest_json = ""
        self._updating = True
        self.hub_combo.clear()
        self.blade_list.clear()
        bodies = list(getattr(model, "bodies", ())) if model is not None else []
        for b in bodies:
            label = f"{b.body_id} ({b.name})" if getattr(b, "name", "") else b.body_id
            self.hub_combo.addItem(label, b.body_id)
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, b.body_id)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked)
            self.blade_list.addItem(item)
        self._updating = False
        self._highlight([])
        self.status_label.setText(self._default_status_text(len(bodies) if model is not None else 0))
        if len(bodies) < 2:
            return
        if auto_populate:
            self.auto_detect_and_apply(highlight=False)

    def auto_detect_and_apply(self, *, highlight: bool = False) -> None:
        if self._model is None:
            return
        payload = detect_hub_and_blades_payload(
            self._model, include_hub_toolpath=self.include_hub_checkbox.isChecked()
        )
        if payload is None:
            self.status_label.setText(
                "Current model has fewer than 2 bodies; cannot split into Hub + Blades."
                if self._language == "en"
                else "当前模型少于 2 个实体，无法按“轮毂+叶片”拆分。"
            )
            return
        hub_id = payload["hub_body_id"]
        blade_ids = {item["body_id"] for item in payload["blades"]}
        self._updating = True
        idx = self.hub_combo.findData(hub_id)
        if idx >= 0:
            self.hub_combo.setCurrentIndex(idx)
        for row in range(self.blade_list.count()):
            item = self.blade_list.item(row)
            bid = item.data(Qt.UserRole)
            item.setCheckState(Qt.Checked if bid in blade_ids else Qt.Unchecked)
        self.blade_list.clearSelection()
        self._updating = False
        self._publish(payload)
        self._highlight([item["body_id"] for item in payload["blades"]] if highlight else [])

    def _emit_current(self) -> None:
        if self._updating or self._model is None:
            return
        hub_id = self.hub_combo.currentData()
        if not hub_id:
            return
        blade_ids = [
            str(self.blade_list.item(r).data(Qt.UserRole))
            for r in range(self.blade_list.count())
            if self.blade_list.item(r).checkState() == Qt.Checked
            and str(self.blade_list.item(r).data(Qt.UserRole)) != str(hub_id)
        ]
        payload = detect_hub_and_blades_payload(
            self._model,
            hub_body_id=str(hub_id),
            blade_body_ids=blade_ids,
            include_hub_toolpath=self.include_hub_checkbox.isChecked(),
        )
        if payload is None:
            self.status_label.setText(
                "Check at least 1 non-hub blade body."
                if self._language == "en"
                else "请至少勾选 1 个非轮毂叶片体。"
            )
            return
        self._publish(payload)

    def _update_status_from_payload(self, payload: dict[str, Any]) -> None:
        is_en = self._language == "en"
        if is_en:
            hub_note = " (including hub toolpath)" if payload.get("substrate_body_id") else " (blades only)"
            self.status_label.setText(
                f"✓ Selected hub {payload['hub_body_id']} + {len(payload['blades'])} blade(s){hub_note}"
            )
        else:
            hub_note = "（含中心轮毂打印路径）" if payload.get("substrate_body_id") else "（仅叶片，不含中心轮毂路径）"
            self.status_label.setText(
                f"✓ 已选定中心轮毂 {payload['hub_body_id']} + {len(payload['blades'])} 个外围叶片{hub_note}"
            )

    def _publish(self, payload: dict[str, Any]) -> None:
        self._last_payload = payload
        text = json.dumps(payload, ensure_ascii=False, indent=2)
        self.latest_json = text
        self._update_status_from_payload(payload)
        self._on_payload_changed(text)


def attach_hub_blades_picker(page: Any) -> HubBladesPickerWidget:
    """Attach visual Hub+Blades selector to the top of *page* (FreeformPage) with zero JSON editing.
    将“中心轮毂 + 外围叶片”可视化选择器挂载到自由曲面工作台顶部，自动联动径向实体切片。
    """

    def _on_payload(json_text: str) -> None:
        idx = page.operation_type_combo.findData("radial_solid_fill")
        if idx >= 0 and page.operation_type_combo.currentIndex() != idx:
            page.operation_type_combo.setCurrentIndex(idx)
        if not page.controller.operations and hasattr(page, "_create"):
            page._create()
        page.solid_geometry_edit.setText(json_text)
        # 立即应用到 controller，防止后续 refresh() 用空草稿覆盖掉 solid_geometry_edit！
        if (
            getattr(page.controller, "cad_model", None) is not None
            and getattr(page, "apply_button", None) is not None
            and page.apply_button.isEnabled()
            and hasattr(page, "_apply")
        ):
            page._apply()

    def _highlight_in_viewer(body_ids: list[str]) -> None:
        viewer = getattr(page, "viewer", None)
        if viewer is not None and hasattr(viewer, "set_selection"):
            viewer.set_selection(body_ids=body_ids, face_ids=[], edge_ids=[], vertex_ids=[])

    picker = HubBladesPickerWidget(
        page,
        on_payload_changed=_on_payload,
        on_highlight_bodies=_highlight_in_viewer,
    )
    editor = page.editor_scroll.widget()
    if editor is not None and editor.layout() is not None:
        editor.layout().insertWidget(1, picker)
    model = getattr(page.controller, "cad_model", None)
    has_multi = model is not None and len(getattr(model, "bodies", ())) >= 2
    picker.setVisible(has_multi)
    if has_multi:
        picker.set_model(model, auto_populate=not page.controller.operations)
    return picker


__all__ = ["HubBladesPickerWidget", "attach_hub_blades_picker", "detect_hub_and_blades_payload"]
