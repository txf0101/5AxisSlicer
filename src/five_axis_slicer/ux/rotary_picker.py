"""Visual Rotary Mandrel + Features + Axis selector for 5-axis rotary additive slicing.

五轴“回转基体 + 回转特征面/边 + 回转轴”可视化选择器（遵循 Siemens NX Rotary Additive / Cylindrical Mandrel 习惯）：
- 自动识别中心回转基体（芯轴/轮毂）、圆柱/圆锥回转特征面与特征边、以及主回转轴原点与方向；
- 支持下拉重选回转基体、勾选/高亮回转特征面、快速切换 Z/X/Y 回转轴预设，实时同步回 Rotary 表单与 3D 视口。
"""

from __future__ import annotations

import math
from typing import Any, Callable

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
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

from .hub_blades_picker import install_full_row_check_toggle

from ..manufacturing.rotary_parameters import RotaryGeometrySelection
from ..rotary_operation_service import bind_rotary_geometry_references


_AXIS_PRESETS: dict[str, tuple[float, float, float]] = {
    "Z": (0.0, 0.0, 1.0),
    "X": (1.0, 0.0, 0.0),
    "Y": (0.0, 1.0, 0.0),
}


def _unit3(vec: tuple[float, float, float]) -> tuple[float, float, float] | None:
    length = math.sqrt(vec[0] * vec[0] + vec[1] * vec[1] + vec[2] * vec[2])
    if length <= 1.0e-12:
        return None
    return (vec[0] / length, vec[1] / length, vec[2] / length)


def _dot3(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _preset_from_direction(direction: tuple[float, float, float]) -> str:
    ax, ay, az = abs(direction[0]), abs(direction[1]), abs(direction[2])
    if ax >= ay and ax >= az:
        return "X"
    if ay >= ax and ay >= az:
        return "Y"
    return "Z"


def _zero_direction_for(axis_direction: tuple[float, float, float]) -> tuple[float, float, float]:
    preset = _preset_from_direction(axis_direction)
    seed = (0.0, 1.0, 0.0) if preset == "X" else ((0.0, 0.0, 1.0) if preset == "Y" else (1.0, 0.0, 0.0))
    proj = _dot3(seed, axis_direction)
    perp = (
        seed[0] - proj * axis_direction[0],
        seed[1] - proj * axis_direction[1],
        seed[2] - proj * axis_direction[2],
    )
    return _unit3(perp) or (1.0, 0.0, 0.0)


def _body_center(body: Any) -> tuple[float, float, float]:
    bb = getattr(body, "bounds", None)
    if bb is not None:
        return (
            (bb.minimum[0] + bb.maximum[0]) * 0.5,
            (bb.minimum[1] + bb.maximum[1]) * 0.5,
            (bb.minimum[2] + bb.maximum[2]) * 0.5,
        )
    centroid = getattr(body, "centroid", None)
    if centroid is not None:
        return (float(centroid[0]), float(centroid[1]), float(centroid[2]))
    return (0.0, 0.0, 0.0)


def _transverse_distance(
    origin_a: tuple[float, float, float],
    origin_b: tuple[float, float, float],
    axis_dir: tuple[float, float, float],
) -> float:
    delta = (origin_a[0] - origin_b[0], origin_a[1] - origin_b[1], origin_a[2] - origin_b[2])
    axial = _dot3(delta, axis_dir)
    tx = delta[0] - axial * axis_dir[0]
    ty = delta[1] - axial * axis_dir[1]
    tz = delta[2] - axial * axis_dir[2]
    return math.sqrt(tx * tx + ty * ty + tz * tz)


def _pick_mandrel_body(model: Any, mandrel_body_id: str | None) -> Any | None:
    bodies = list(getattr(model, "bodies", ()))
    if not bodies:
        return None
    if mandrel_body_id is not None:
        matched = next((b for b in bodies if b.body_id == mandrel_body_id), None)
        if matched is not None:
            return matched
    if len(bodies) == 1:
        return bodies[0]
    # Prefer central body nearest symmetry axis (0, 0) in XY, breaking ties by largest volume.
    return min(
        bodies,
        key=lambda b: (
            round(math.hypot(_body_center(b)[0], _body_center(b)[1]), 2),
            -(float(getattr(b, "volume", 0.0) or 0.0)),
        ),
    )


def _faces_compatible(primary: Any, candidate: Any, axis_dir: tuple[float, float, float]) -> bool:
    if candidate.surface_type != primary.surface_type:
        return False
    if candidate.axis_direction is None or candidate.axis_origin is None:
        return False
    cand_dir = _unit3(candidate.axis_direction)
    if cand_dir is None or abs(_dot3(cand_dir, axis_dir)) < 1.0 - 1.0e-5:
        return False
    if _transverse_distance(candidate.axis_origin, primary.axis_origin, axis_dir) > 1.0e-4:
        return False
    if primary.surface_type == "cylinder":
        if primary.radius is None or candidate.radius is None:
            return False
        return abs(float(primary.radius) - float(candidate.radius)) <= 1.0e-5
    if primary.surface_type == "cone":
        if (
            primary.radius is None
            or primary.semi_angle_rad is None
            or candidate.radius is None
            or candidate.semi_angle_rad is None
        ):
            return False
        return abs(float(primary.semi_angle_rad) - float(candidate.semi_angle_rad)) <= 1.0e-5
    return False


def _pick_best_axis_edge(
    model: Any,
    axis_dir: tuple[float, float, float],
    mandrel_body_id: str | None,
    surface_face_ids: set[str],
) -> Any | None:
    candidates = []
    for edge in getattr(model, "edges", ()):
        if edge.axis_direction is None:
            continue
        edir = _unit3(edge.axis_direction)
        if edir is None or abs(_dot3(edir, axis_dir)) < 1.0 - 1.0e-5:
            continue
        on_surface = any(fid in surface_face_ids for fid in getattr(edge, "face_ids", ()))
        on_mandrel = mandrel_body_id is not None and edge.body_id == mandrel_body_id
        is_line = edge.curve_type == "line"
        length = float(edge.exact_length or edge.length_hint or 0.0)
        candidates.append((on_surface, on_mandrel, is_line, length, edge))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)
    return candidates[0][4]


def _estimate_numeric_profile(
    mandrel: Any | None,
    axis_origin: tuple[float, float, float],
    axis_dir: tuple[float, float, float],
) -> tuple[float, float, float, float]:
    bb = getattr(mandrel, "bounds", None) if mandrel is not None else None
    if bb is None:
        return (0.0, 10.0, 10.0, 10.0)
    corners = [
        (x, y, z)
        for x in (bb.minimum[0], bb.maximum[0])
        for y in (bb.minimum[1], bb.maximum[1])
        for z in (bb.minimum[2], bb.maximum[2])
    ]
    axials = [
        _dot3((p[0] - axis_origin[0], p[1] - axis_origin[1], p[2] - axis_origin[2]), axis_dir)
        for p in corners
    ]
    radial_dists = [
        _transverse_distance(p, axis_origin, axis_dir) for p in corners
    ]
    axial_start = min(axials)
    axial_end = max(axials)
    if axial_end - axial_start <= 1.0e-6:
        axial_end = axial_start + 10.0
    radius = max(1.0, max(radial_dists) * 0.5)
    return (round(axial_start, 4), round(axial_end, 4), round(radius, 4), round(radius, 4))


def detect_rotary_geometry(
    model: Any,
    *,
    mandrel_body_id: str | None = None,
    axis_preset: str | None = None,
    selected_face_ids: list[str] | None = None,
) -> dict[str, Any] | None:
    """Inspect a CadModel and automatically identify rotary mandrel, feature faces/edges, and rotary axis.

    自动识别回转增材几何：
    - 中心回转基体（mandrel_body_id）
    - 圆柱/圆锥回转特征面（surface_face_ids / candidate_face_ids）与特征边（feature_edge_ids）
    - 回转轴原点与方向（axis_origin_mm / axis_direction / axis_preset）
    - 如可稳定绑定到 CAD 拓扑真值，则通过 bind_rotary_geometry_references 校验并提取精确轮廓。
    """
    if model is None:
        return None
    bodies = list(getattr(model, "bodies", ()))
    faces = list(getattr(model, "faces", ()))
    if not bodies and not faces:
        return None

    mandrel = _pick_mandrel_body(model, mandrel_body_id)
    mandrel_id = None if mandrel is None else mandrel.body_id
    mandrel_name = "" if mandrel is None else str(getattr(mandrel, "name", "") or mandrel.body_id)

    revolved_faces = [
        f
        for f in faces
        if getattr(f, "surface_type", None) in {"cylinder", "cone"}
        and getattr(f, "axis_direction", None) is not None
        and getattr(f, "axis_origin", None) is not None
    ]

    # Sort all candidate revolved faces: mandrel faces first, then largest area first.
    revolved_faces.sort(
        key=lambda f: (
            1 if (mandrel_id is not None and f.body_id == mandrel_id) else 0,
            float(getattr(f, "area", 0.0) or 0.0),
        ),
        reverse=True,
    )
    candidate_face_ids = [f.face_id for f in revolved_faces[:60]]

    # Filter by forced axis_preset if requested.
    target_preset = axis_preset.upper() if axis_preset and axis_preset.upper() in _AXIS_PRESETS else None
    pool = revolved_faces
    if target_preset is not None:
        preset_vec = _AXIS_PRESETS[target_preset]
        aligned = [
            f
            for f in revolved_faces
            if (u := _unit3(f.axis_direction)) is not None and abs(_dot3(u, preset_vec)) >= 1.0 - 1.0e-4
        ]
        if aligned:
            pool = aligned

    # Determine selected compatible surface face group.
    chosen_faces: list[Any] = []
    if selected_face_ids is not None:
        face_map = getattr(model, "face_map", {f.face_id: f for f in faces})
        explicit = [
            face_map[fid]
            for fid in selected_face_ids
            if fid in face_map and face_map[fid].surface_type in {"cylinder", "cone"}
        ]
        if explicit:
            primary = explicit[0]
            pdir = _unit3(primary.axis_direction) if primary.axis_direction is not None else None
            if pdir is not None:
                chosen_faces = [primary] + [
                    f for f in explicit[1:] if _faces_compatible(primary, f, pdir)
                ]
    elif pool:
        # Build coaxial compatible clusters and pick best (mandrel preference + total area).
        clusters: list[list[Any]] = []
        used: set[str] = set()
        for f in pool:
            if f.face_id in used:
                continue
            fdir = _unit3(f.axis_direction)
            if fdir is None:
                continue
            group = [f]
            used.add(f.face_id)
            for other in pool:
                if other.face_id in used:
                    continue
                if _faces_compatible(f, other, fdir):
                    group.append(other)
                    used.add(other.face_id)
            clusters.append(group)
        if clusters:
            clusters.sort(
                key=lambda grp: (
                    1 if any(mandrel_id is not None and x.body_id == mandrel_id for x in grp) else 0,
                    sum(float(getattr(x, "area", 0.0) or 0.0) for x in grp),
                ),
                reverse=True,
            )
            chosen_faces = clusters[0]

    # Resolve axis origin & direction.
    if chosen_faces:
        primary = chosen_faces[0]
        raw_dir = _unit3(primary.axis_direction) or (0.0, 0.0, 1.0)
        # Canonicalize sign so positive principal axis is preferred unless bound edge overrides.
        preset = target_preset or _preset_from_direction(raw_dir)
        preset_vec = _AXIS_PRESETS[preset]
        axis_dir = raw_dir if _dot3(raw_dir, preset_vec) >= 0.0 else (-raw_dir[0], -raw_dir[1], -raw_dir[2])
        axis_origin = tuple(float(v) for v in primary.axis_origin)
    else:
        preset = target_preset or "Z"
        axis_dir = _AXIS_PRESETS[preset]
        center = _body_center(mandrel) if mandrel is not None else (0.0, 0.0, 0.0)
        if preset == "Z":
            axis_origin = (0.0, 0.0, 0.0) if math.hypot(center[0], center[1]) < 5.0 else (round(center[0], 4), round(center[1], 4), 0.0)
        elif preset == "X":
            axis_origin = (0.0, 0.0, 0.0) if math.hypot(center[1], center[2]) < 5.0 else (0.0, round(center[1], 4), round(center[2], 4))
        else:
            axis_origin = (0.0, 0.0, 0.0) if math.hypot(center[0], center[2]) < 5.0 else (round(center[0], 4), 0.0, round(center[2], 4))

    surface_ids = [f.face_id for f in chosen_faces]
    surface_id_set = set(surface_ids)
    axis_edge = _pick_best_axis_edge(model, axis_dir, mandrel_id, surface_id_set)
    axis_edge_id = "" if axis_edge is None else axis_edge.edge_id

    # Collect informative feature edges on the selected revolved surface(s) or mandrel.
    feature_edge_ids: list[str] = []
    seen_edges: set[str] = set()
    for f in chosen_faces:
        for eid in getattr(f, "edge_ids", ()):
            if eid not in seen_edges:
                seen_edges.add(eid)
                feature_edge_ids.append(eid)
    if not feature_edge_ids and axis_edge_id:
        feature_edge_ids.append(axis_edge_id)

    # Validate topology binding with bind_rotary_geometry_references when possible.
    reference_bound = False
    zero_dir = _zero_direction_for(axis_dir)
    axis_origin_v3: tuple[float, float, float] = (
        float(axis_origin[0]), float(axis_origin[1]), float(axis_origin[2])
    )
    axial_start, axial_end, radius_start, radius_end = _estimate_numeric_profile(
        mandrel, axis_origin_v3, axis_dir
    )

    if axis_edge_id and surface_ids:
        for trial_ids in (tuple(surface_ids), (surface_ids[0],)):
            try:
                bound = bind_rotary_geometry_references(
                    model,
                    RotaryGeometrySelection(),
                    axis_edge_id=axis_edge_id,
                    surface_face_ids=trial_ids,
                )
                surface_ids = list(trial_ids)
                ao = bound.frame.axis_origin_mm
                ad = bound.frame.axis_direction
                zd = bound.frame.zero_direction
                axis_origin = (float(ao[0]), float(ao[1]), float(ao[2]))
                axis_dir = (float(ad[0]), float(ad[1]), float(ad[2]))
                zero_dir = (float(zd[0]), float(zd[1]), float(zd[2]))
                preset = _preset_from_direction(axis_dir)
                axial_start = float(bound.profile.axial_start_mm)
                axial_end = float(bound.profile.axial_end_mm)
                radius_start = float(bound.profile.radius_start_mm)
                radius_end = float(bound.profile.radius_end_mm)
                reference_bound = True
                break
            except (KeyError, TypeError, ValueError):
                continue

    return {
        "mandrel_body_id": mandrel_id,
        "mandrel_body_name": mandrel_name,
        "axis_preset": preset,
        "axis_origin_mm": [round(v, 4) for v in axis_origin],
        "axis_direction": [round(v, 6) for v in axis_dir],
        "zero_direction": [round(v, 6) for v in zero_dir],
        "axis_edge_id": axis_edge_id if reference_bound else "",
        "surface_face_ids": surface_ids if reference_bound else [],
        "candidate_face_ids": candidate_face_ids,
        "contour_edge_ids": [],
        "feature_edge_ids": feature_edge_ids[:40],
        "axial_start_mm": axial_start,
        "axial_end_mm": axial_end,
        "radius_start_mm": radius_start,
        "radius_end_mm": radius_end,
        "reference_bound": reference_bound,
    }


class RotaryGeometryPickerWidget(QGroupBox):
    """Compact visual selector for rotary mandrel, revolved feature faces/edges, and rotary axis.

    回转工作台可视化选区控件（风格与 Freeform HubBladesPickerWidget 一致）：
    - 一键自动识别回转基体、圆柱/圆锥特征面与主回转轴；
    - 下拉切换回转基体并实时高亮 3D 模型；
    - 勾选/点击特征面列表并实时高亮 3D 面；
    - 切换 Z/X/Y 回转轴预设并显示轴原点。
    """

    def __init__(
        self,
        parent: QWidget,
        *,
        on_geometry_changed: Callable[[dict[str, Any]], None],
        on_highlight: Callable[[list[str], list[str], list[str]], None] | None = None,
    ) -> None:
        super().__init__("回转基体、特征与回转轴 (Rotary Mandrel & Axis)", parent)
        self._model: Any | None = None
        self._on_geometry_changed = on_geometry_changed
        self._on_highlight = on_highlight
        self._updating = False
        self._language = "zh"
        self.latest_detection: dict[str, Any] | None = None

        lay = QVBoxLayout(self)
        lay.setSpacing(6)

        top = QHBoxLayout()
        self.auto_btn = QPushButton("⚡ 自动识别回转基体、特征与回转轴", self)
        self.auto_btn.setObjectName("primaryButton")
        self.auto_btn.clicked.connect(lambda: self.auto_detect_and_apply(highlight=True))
        top.addWidget(self.auto_btn)
        lay.addLayout(top)

        mandrel_row = QHBoxLayout()
        self.mandrel_label = QLabel("回转基体:", self)
        self.mandrel_combo = QComboBox(self)
        self.mandrel_combo.currentIndexChanged.connect(self._on_mandrel_changed)
        self.mandrel_combo.highlighted.connect(self._highlight_mandrel_index)
        mandrel_row.addWidget(self.mandrel_label)
        mandrel_row.addWidget(self.mandrel_combo, 1)
        lay.addLayout(mandrel_row)

        axis_row = QHBoxLayout()
        self.axis_preset_label = QLabel("回转轴预设:", self)
        self.axis_preset_combo = QComboBox(self)
        for lbl, ax in (("Z 轴回转", "Z"), ("X 轴回转", "X"), ("Y 轴回转", "Y")):
            self.axis_preset_combo.addItem(lbl, ax)
        self.axis_preset_combo.currentIndexChanged.connect(self._on_axis_preset_changed)
        self.origin_label = QLabel("原点: (0, 0, 0)", self)
        axis_row.addWidget(self.axis_preset_label)
        axis_row.addWidget(self.axis_preset_combo, 1)
        axis_row.addWidget(self.origin_label)
        lay.addLayout(axis_row)

        self.feature_list_label = QLabel("回转特征面 / 边（勾选参与切片，点击高亮预览）:", self)
        lay.addWidget(self.feature_list_label)
        self.feature_list = QListWidget(self)
        self.feature_list.setMaximumHeight(110)
        self.feature_list.setMouseTracking(True)
        self.feature_list.itemChanged.connect(self._on_feature_checked_changed)
        self.feature_list.currentItemChanged.connect(self._highlight_feature_item)
        self.feature_list.itemClicked.connect(self._highlight_feature_item)
        self.feature_list.itemEntered.connect(self._highlight_feature_item)
        install_full_row_check_toggle(self.feature_list)
        lay.addWidget(self.feature_list)

        self.status_label = QLabel("导入模型后点上方【自动识别】即可完成回转基体与轴选区。", self)
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import base_ui_language

        self._language = base_ui_language(language)
        zh = self._language == "zh"
        self.setTitle(
            "回转基体、特征与回转轴 (Rotary Mandrel & Axis)"
            if zh
            else "Rotary Mandrel, Features & Axis"
        )
        self.auto_btn.setText(
            "⚡ 自动识别回转基体、特征与回转轴"
            if zh
            else "⚡ Auto-detect Mandrel, Features & Rotary Axis"
        )
        self.mandrel_label.setText("回转基体:" if zh else "Mandrel body:")
        self.axis_preset_label.setText("回转轴预设:" if zh else "Rotary axis:")
        preset_texts = (
            ("Z 轴回转", "X 轴回转", "Y 轴回转")
            if zh
            else ("Z-Axis Rotary", "X-Axis Rotary", "Y-Axis Rotary")
        )
        for idx, text in enumerate(preset_texts):
            self.axis_preset_combo.setItemText(idx, text)
        self.feature_list_label.setText(
            "回转特征面 / 边（勾选参与切片，点击高亮预览）:"
            if zh
            else "Rotary feature faces / edges (check to include, click to highlight):"
        )
        if self.latest_detection is not None:
            self._update_status_and_origin(self.latest_detection)
        else:
            self.origin_label.setText("原点: (0, 0, 0)" if zh else "Origin: (0, 0, 0)")
            self.status_label.setText(
                "导入模型后点上方【自动识别】即可完成回转基体与轴选区。"
                if zh
                else "Click Auto-detect above after loading a STEP model to populate rotary geometry."
            )

    def _highlight(
        self,
        *,
        body_ids: list[str] | None = None,
        face_ids: list[str] | None = None,
        edge_ids: list[str] | None = None,
    ) -> None:
        if self._on_highlight is not None:
            self._on_highlight(body_ids or [], face_ids or [], edge_ids or [])

    def _highlight_mandrel_index(self, index: int) -> None:
        bid = self.mandrel_combo.itemData(index)
        if bid:
            self._highlight(body_ids=[str(bid)])

    def _on_mandrel_changed(self, index: int) -> None:
        if self._updating or self._model is None:
            return
        self._highlight_mandrel_index(index)
        bid = self.mandrel_combo.currentData()
        preset = str(self.axis_preset_combo.currentData() or "Z")
        detected = detect_rotary_geometry(
            self._model,
            mandrel_body_id=None if not bid else str(bid),
            axis_preset=preset,
        )
        if detected is not None:
            self._apply_detection_to_widgets(detected)
            self._publish(detected)

    def _on_axis_preset_changed(self, _index: int) -> None:
        if self._updating or self._model is None:
            return
        bid = self.mandrel_combo.currentData()
        preset = str(self.axis_preset_combo.currentData() or "Z")
        detected = detect_rotary_geometry(
            self._model,
            mandrel_body_id=None if not bid else str(bid),
            axis_preset=preset,
        )
        if detected is not None:
            self._apply_detection_to_widgets(detected)
            self._publish(detected)

    def _highlight_feature_item(
        self, item: QListWidgetItem | None, _prev: QListWidgetItem | None = None
    ) -> None:
        if item is None:
            return
        payload = item.data(Qt.UserRole)
        if not isinstance(payload, tuple) or len(payload) != 2:
            return
        kind, obj_id = payload
        if kind == "face":
            self._highlight(face_ids=[str(obj_id)])
        elif kind == "edge":
            self._highlight(edge_ids=[str(obj_id)])

    def _on_feature_checked_changed(self, item: QListWidgetItem) -> None:
        if self._updating or self._model is None:
            return
        checked_faces: list[str] = []
        for row in range(self.feature_list.count()):
            row_item = self.feature_list.item(row)
            if row_item.checkState() != Qt.Checked:
                continue
            payload = row_item.data(Qt.UserRole)
            if isinstance(payload, tuple) and len(payload) == 2 and payload[0] == "face":
                checked_faces.append(str(payload[1]))
        bid = self.mandrel_combo.currentData()
        preset = str(self.axis_preset_combo.currentData() or "Z")
        detected = detect_rotary_geometry(
            self._model,
            mandrel_body_id=None if not bid else str(bid),
            axis_preset=preset,
            selected_face_ids=checked_faces,
        )
        if detected is not None:
            self.latest_detection = detected
            self._update_status_and_origin(detected)
            self._publish(detected)
        if checked_faces:
            self._highlight(face_ids=checked_faces)
        else:
            self._highlight_feature_item(item)

    def set_model(self, model: Any | None, *, auto_populate: bool = False) -> None:
        self._model = model
        self.latest_detection = None
        self._updating = True
        self.mandrel_combo.clear()
        self.feature_list.clear()
        bodies = list(getattr(model, "bodies", ())) if model is not None else []
        for body in bodies:
            label = f"{body.body_id} ({body.name})" if getattr(body, "name", "") else body.body_id
            self.mandrel_combo.addItem(label, body.body_id)
        self._updating = False

        if model is None:
            self.set_language(self._language)
            return

        detected = detect_rotary_geometry(model)
        if detected is not None:
            self._apply_detection_to_widgets(detected)
            self.latest_detection = detected
            self._update_status_and_origin(detected)
            if auto_populate:
                self._publish(detected)

    def auto_detect_and_apply(
        self,
        *,
        highlight: bool = False,
        apply_to_page: bool = True,
    ) -> dict[str, Any] | None:
        if self._model is None:
            self.status_label.setText(
                "请先打开 STEP 模型。" if self._language == "zh" else "Open a STEP model first."
            )
            return None
        detected = detect_rotary_geometry(self._model)
        if detected is None:
            self.status_label.setText(
                "当前模型缺少可识别的实体或回转面。"
                if self._language == "zh"
                else "No bodies or revolved faces found in the current model."
            )
            return None
        self._apply_detection_to_widgets(detected)
        self.latest_detection = detected
        self._update_status_and_origin(detected)
        if apply_to_page:
            self._publish(detected)
        if highlight:
            if detected["surface_face_ids"]:
                self._highlight(
                    face_ids=list(detected["surface_face_ids"]),
                    edge_ids=[detected["axis_edge_id"]] if detected["axis_edge_id"] else [],
                )
            elif detected["mandrel_body_id"]:
                self._highlight(body_ids=[str(detected["mandrel_body_id"])])
        return detected

    def _apply_detection_to_widgets(self, detected: dict[str, Any]) -> None:
        self._updating = True
        try:
            mandrel_id = detected.get("mandrel_body_id")
            if mandrel_id:
                idx = self.mandrel_combo.findData(mandrel_id)
                if idx >= 0:
                    self.mandrel_combo.setCurrentIndex(idx)
            preset = detected.get("axis_preset", "Z")
            pidx = self.axis_preset_combo.findData(preset)
            if pidx >= 0:
                self.axis_preset_combo.setCurrentIndex(pidx)

            self.feature_list.clear()
            face_map = getattr(self._model, "face_map", {}) if self._model is not None else {}
            selected_faces = set(detected.get("surface_face_ids") or ())
            for fid in detected.get("candidate_face_ids") or ():
                face = face_map.get(fid)
                if face is not None:
                    r_txt = f" R={face.radius:.2f}mm" if getattr(face, "radius", None) else ""
                    label = f"{fid} ({face.surface_type}{r_txt}, {face.area:.1f}mm²)"
                else:
                    label = fid
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, ("face", fid))
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked if fid in selected_faces else Qt.Unchecked)
                self.feature_list.addItem(item)

            if self.feature_list.count() == 0:
                for eid in detected.get("feature_edge_ids") or ():
                    item = QListWidgetItem(f"{eid} (edge)")
                    item.setData(Qt.UserRole, ("edge", eid))
                    item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    item.setCheckState(Qt.Checked)
                    self.feature_list.addItem(item)
            self.feature_list.clearSelection()
        finally:
            self._updating = False

    def _update_status_and_origin(self, detected: dict[str, Any]) -> None:
        ox, oy, oz = detected["axis_origin_mm"]
        preset = detected["axis_preset"]
        zh = self._language == "zh"
        self.origin_label.setText(
            f"原点: ({ox:g}, {oy:g}, {oz:g})" if zh else f"Origin: ({ox:g}, {oy:g}, {oz:g})"
        )
        mandrel_id = detected.get("mandrel_body_id") or "-"
        face_count = len(detected.get("surface_face_ids") or ())
        if detected.get("reference_bound"):
            self.status_label.setText(
                f"✓ 已选定回转基体 {mandrel_id} · {face_count} 个回转面 · {preset} 轴（拓扑绑定就绪）"
                if zh
                else f"✓ Mandrel {mandrel_id} · {face_count} rotary face(s) · {preset}-axis (bound)"
            )
        else:
            self.status_label.setText(
                f"✓ 已选定回转基体 {mandrel_id} · {preset} 轴（数值轮廓模式）"
                if zh
                else f"✓ Mandrel {mandrel_id} · {preset}-axis (numeric profile fallback)"
            )

    def _publish(self, detected: dict[str, Any]) -> None:
        self.latest_detection = detected
        self._update_status_and_origin(detected)
        self._on_geometry_changed(detected)


__all__ = ["RotaryGeometryPickerWidget", "detect_rotary_geometry"]
