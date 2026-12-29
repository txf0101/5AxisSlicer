"""Visual solid-body & reference-plane selector for NX-style Planar Additive Slicing.

平面工作台“实体与参考平面”可视化选择器（遵循 Siemens NX Multi-Axis Planar Additive 规范）：
- 自动识别所有可打印实体（按体积降序排列），点击即在 3D 视口高亮预览；
- 自动识别底面/顶面及主要平面特征作为建造方向（默认 +Z）或区域参考面；
- 根据零件几何自动推荐平面沉积策略（往复填充 / 偏置轮廓 / 薄壁 / 螺旋 / 支撑 / 区域预览）与默认 Z 层区间。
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
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

PLANAR_STRATEGY_INFO: dict[str, tuple[str, str, str, str]] = {
    "planar_zigzag": (
        "平面往复填充 (Zigzag)",
        "Planar Zigzag Infill",
        "通用实体分层往复填充，适合绝大多数块状与结构件。",
        "Standard layer-by-layer zigzag infill for general solid parts.",
    ),
    "planar_offset": (
        "平面偏置轮廓 (Offset)",
        "Planar Contour Offset",
        "沿截面轮廓逐圈向内偏置沉积，适合壳体与高精度外壁。",
        "Concentric inward contour offsets for shells and precision walls.",
    ),
    "planar_thin_wall": (
        "平面薄壁沉积 (Thin Wall)",
        "Planar Thin Wall",
        "针对薄壁/筋板截面自动规划中心线或等宽薄壁道次。",
        "Dedicated center-line / multi-pass strategy for thin-walled ribs.",
    ),
    "planar_spiral": (
        "平面连续螺旋 (Spiral)",
        "Planar Continuous Spiral",
        "相邻层平滑螺旋上升，消除换层接缝，适合回转壳体。",
        "Continuous helical rise across layers to eliminate seam marks.",
    ),
    "planar_support": (
        "平面悬垂支撑 (Support)",
        "Planar Overhang Support",
        "自动识别悬垂区域并生成底板可达的支撑结构。",
        "Generates buildplate-reachable supports under overhang regions.",
    ),
    "planar_region": (
        "平面区域预览 (Region)",
        "Planar Region Preview",
        "仅计算并预览各层平面截面轮廓，不生成最终 G-code。",
        "Slices and previews planar cross-section regions without G-code.",
    ),
}


def _body_volume(body: Any) -> float:
    vol = getattr(body, "volume", None)
    if vol is not None and math.isfinite(float(vol)) and float(vol) > 0.0:
        return float(vol)
    bb = getattr(body, "bounds", None)
    if bb is not None:
        dx = max(0.0, float(bb.maximum[0]) - float(bb.minimum[0]))
        dy = max(0.0, float(bb.maximum[1]) - float(bb.minimum[1]))
        dz = max(0.0, float(bb.maximum[2]) - float(bb.minimum[2]))
        return dx * dy * dz
    return 0.0


def _body_bounds_z(body: Any) -> tuple[float, float] | None:
    bb = getattr(body, "bounds", None)
    if bb is None:
        return None
    z0 = float(bb.minimum[2])
    z1 = float(bb.maximum[2])
    if not (math.isfinite(z0) and math.isfinite(z1)):
        return None
    return (min(z0, z1), max(z0, z1))


def _body_dims(body: Any) -> tuple[float, float, float]:
    bb = getattr(body, "bounds", None)
    if bb is None:
        return (0.0, 0.0, 0.0)
    return (
        max(0.0, float(bb.maximum[0]) - float(bb.minimum[0])),
        max(0.0, float(bb.maximum[1]) - float(bb.minimum[1])),
        max(0.0, float(bb.maximum[2]) - float(bb.minimum[2])),
    )


def _normalize_vec3(vec: Any) -> tuple[float, float, float] | None:
    if vec is None or len(vec) < 3:
        return None
    x, y, z = float(vec[0]), float(vec[1]), float(vec[2])
    mag = math.sqrt(x * x + y * y + z * z)
    if mag < 1e-9 or not math.isfinite(mag):
        return None
    return (x / mag, y / mag, z / mag)


def _recommend_operation_type(body: Any) -> str:
    dx, dy, dz = _body_dims(body)
    min_xy = min(dx, dy)
    max_xy = max(dx, dy)
    # 薄壁特征：XY 某向极薄或表面积/体积比极高
    if min_xy > 0.0 and max_xy > 0.0 and (min_xy <= 2.4 and max_xy / min_xy >= 4.0):
        return "planar_thin_wall"
    vol = _body_volume(body)
    area = float(getattr(body, "surface_area", 0.0) or 0.0)
    if vol > 0.0 and area > 0.0 and dz > 2.0 and (area / vol) > 2.5 and min_xy <= 3.0:
        return "planar_thin_wall"
    return "planar_zigzag"


def compute_build_cs_from_reference_face(
    face_normal: Any,
    *,
    align_to: str = "-z",
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Return orthonormal ``(z_axis, x_axis)`` in source frame for a Build CS from *face_normal*."""
    n = _normalize_vec3(face_normal)
    if n is None:
        return (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)
    z_axis = (-n[0], -n[1], -n[2]) if align_to.lower() == "-z" else n
    ref = (1.0, 0.0, 0.0) if abs(z_axis[0]) < 0.9 else (0.0, 1.0, 0.0)
    dot = ref[0] * z_axis[0] + ref[1] * z_axis[1] + ref[2] * z_axis[2]
    proj = (ref[0] - dot * z_axis[0], ref[1] - dot * z_axis[1], ref[2] - dot * z_axis[2])
    x_axis = _normalize_vec3(proj) or (1.0, 0.0, 0.0)
    return z_axis, x_axis


def apply_planar_reference_face_to_controller(
    controller: Any,
    payload: dict[str, Any] | None,
    *,
    align_to: str = "+z",
) -> bool:
    """Update *controller*'s ``BUILD_CS_NODE`` from *payload*'s selected reference face normal."""
    if controller is None or not payload:
        return False
    from ..manufacturing.setup import BUILD_CS_NODE

    bdir = payload.get("build_direction")
    if bdir is None:
        return False
    z_axis, x_axis = compute_build_cs_from_reference_face(bdir, align_to=align_to)
    controller.begin_coordinate_draft(BUILD_CS_NODE)
    controller.set_numeric_origin(BUILD_CS_NODE, (0.0, 0.0, 0.0), input_frame="source", confirmed=True)
    controller.set_numeric_direction(BUILD_CS_NODE, "z", z_axis, input_frame="source", confirmed=True)
    controller.set_numeric_direction(BUILD_CS_NODE, "x", x_axis, input_frame="source", confirmed=True)
    controller.apply_coordinate_draft(BUILD_CS_NODE)
    return True


def _build_all_part_bodies(ranked: list[Any], shape_ids: list[str] | None = None) -> list[str]:
    if ranked:
        return [str(b.body_id) for b in ranked]
    return list(shape_ids or ())


def _fallback_planar_payload(shape_ids: list[str], body_id: str | None) -> dict[str, Any]:
    chosen_id = body_id if body_id in shape_ids else shape_ids[0]
    return {
        "body_id": chosen_id,
        "ranked_body_ids": shape_ids,
        "part_bodies": _build_all_part_bodies([], shape_ids),
        "bodies": [
            {"body_id": sid, "name": sid, "volume_mm3": 0.0, "z_min_mm": 0.0, "z_max_mm": 0.2, "is_solid": True}
            for sid in shape_ids
        ],
        "reference_face_id": None,
        "bottom_face_id": None,
        "top_face_id": None,
        "planar_faces": [],
        "build_direction": [0.0, 0.0, 1.0],
        "recommended_operation_type": "planar_zigzag",
        "z_range_mm": [0.0, 0.2],
        "first_layer_z_mm": 0.2,
        "last_layer_z_mm": 0.2,
    }


def detect_planar_geometry(
    model: Any,
    *,
    body_id: str | None = None,
    reference_face_id: str | None = None,
    layer_height_mm: float = 0.2,
) -> dict[str, Any] | None:
    """Inspect *model* (`CadModel`) and detect printable solids, planar reference faces, and Z range.

    自动分析 STEP 模型中的可打印实体（按体积降序）、底面/顶面参考平面与推荐平面切片策略。
    """
    if model is None:
        return None

    all_bodies = list(getattr(model, "bodies", ()))
    solid_bodies = [b for b in all_bodies if getattr(b, "is_solid", True)]
    candidates = solid_bodies or all_bodies

    if not candidates:
        shape_ids = sorted(getattr(model, "shapes", {}) or {})
        return _fallback_planar_payload(shape_ids, body_id) if shape_ids else None

    ranked = sorted(
        candidates,
        key=lambda b: (-_body_volume(b), str(getattr(b, "body_id", ""))),
    )
    selected_body = (
        next((b for b in ranked if b.body_id == body_id), ranked[0])
        if body_id is not None
        else ranked[0]
    )

    body_entries: list[dict[str, Any]] = []
    for b in ranked:
        z_bounds = _body_bounds_z(b)
        body_entries.append(
            {
                "body_id": b.body_id,
                "name": str(getattr(b, "name", "") or b.body_id),
                "volume_mm3": round(_body_volume(b), 3),
                "z_min_mm": None if z_bounds is None else round(z_bounds[0], 4),
                "z_max_mm": None if z_bounds is None else round(z_bounds[1], 4),
                "is_solid": bool(getattr(b, "is_solid", True)),
            }
        )

    # 检测所选实体的平面特征（底面、顶面及其他参考平面）
    raw_faces = [
        f
        for f in getattr(model, "faces", ())
        if getattr(f, "body_id", None) == selected_body.body_id
    ]
    planar_faces_raw = [
        f
        for f in raw_faces
        if str(getattr(f, "surface_type", "")).lower() == "plane"
    ]

    horizontal_faces = []
    other_planes = []
    for f in planar_faces_raw:
        normal = _normalize_vec3(getattr(f, "normal", None))
        if normal is not None and abs(normal[2]) >= 0.85:
            horizontal_faces.append((f, normal))
        else:
            other_planes.append((f, normal))

    bottom_face = None
    top_face = None
    if horizontal_faces:
        bottom_face = min(
            horizontal_faces,
            key=lambda pair: (
                float(getattr(pair[0], "centroid", (0.0, 0.0, 0.0))[2]),
                -float(getattr(pair[0], "area", 0.0) or 0.0),
            ),
        )[0]
        top_face = max(
            horizontal_faces,
            key=lambda pair: (
                float(getattr(pair[0], "centroid", (0.0, 0.0, 0.0))[2]),
                float(getattr(pair[0], "area", 0.0) or 0.0),
            ),
        )[0]
        if top_face.face_id == bottom_face.face_id and len(horizontal_faces) == 1:
            top_face = None

    planar_face_entries: list[dict[str, Any]] = []
    seen_face_ids: set[str] = set()

    def _append_face(face: Any, role: str) -> None:
        if face is None or face.face_id in seen_face_ids:
            return
        seen_face_ids.add(face.face_id)
        normal = _normalize_vec3(getattr(face, "normal", None))
        centroid = getattr(face, "centroid", (0.0, 0.0, 0.0))
        planar_face_entries.append(
            {
                "face_id": face.face_id,
                "body_id": face.body_id,
                "role": role,
                "area_mm2": round(float(getattr(face, "area", 0.0) or 0.0), 3),
                "z_mm": round(float(centroid[2]), 4),
                "normal": [0.0, 0.0, 1.0] if normal is None else [round(v, 5) for v in normal],
            }
        )

    _append_face(bottom_face, "bottom")
    _append_face(top_face, "top")
    for face, _normal in sorted(
        horizontal_faces + other_planes,
        key=lambda pair: -float(getattr(pair[0], "area", 0.0) or 0.0),
    ):
        _append_face(face, "plane")

    # 确定参考面与建造方向（默认 +Z）
    chosen_ref_face_id: str | None = None
    build_direction = [0.0, 0.0, 1.0]
    if reference_face_id is not None:
        matched = next(
            (item for item in planar_face_entries if item["face_id"] == reference_face_id),
            None,
        )
        if matched is not None:
            chosen_ref_face_id = matched["face_id"]
            n = matched["normal"]
            if matched["role"] == "bottom" and n[2] < 0.0:
                build_direction = [-n[0], -n[1], -n[2]]
            else:
                build_direction = list(n)
    elif bottom_face is not None:
        chosen_ref_face_id = bottom_face.face_id

    z_bounds = _body_bounds_z(selected_body)
    if z_bounds is not None:
        z_min, z_max = z_bounds
        lh = max(0.05, float(layer_height_mm))
        if (z_max - z_min) >= lh * 1.5:
            first_z = round(z_min + lh, 4)
            last_z = round(z_max, 4)
        else:
            mid_z = round((z_min + z_max) * 0.5, 4)
            first_z = mid_z
            last_z = mid_z
    else:
        z_min, z_max = 0.0, 0.2
        first_z, last_z = 0.2, 0.2

    return {
        "body_id": selected_body.body_id,
        "ranked_body_ids": [b.body_id for b in ranked],
        "part_bodies": _build_all_part_bodies(ranked),
        "bodies": body_entries,
        "reference_face_id": chosen_ref_face_id,
        "bottom_face_id": None if bottom_face is None else bottom_face.face_id,
        "top_face_id": None if top_face is None else top_face.face_id,
        "planar_faces": planar_face_entries,
        "build_direction": build_direction,
        "recommended_operation_type": _recommend_operation_type(selected_body),
        "z_range_mm": [round(z_min, 4), round(z_max, 4)],
        "first_layer_z_mm": first_z,
        "last_layer_z_mm": last_z,
    }


class PlanarGeometryPickerWidget(QGroupBox):
    """Compact NX-style visual selector for Planar solid bodies and reference build planes.

    平面工作台可视化几何选择器（与自由曲面 HubBladesPickerWidget 保持一致交互风格）：
    - 一键自动识别可打印实体与参考平面；
    - 交互式实体列表（按体积排序）与参考面下拉框，点击/悬停即在 3D 视口高亮；
    - 清晰的 NX Planar Additive 策略说明与实时状态反馈。
    """

    def __init__(
        self,
        parent: QWidget,
        *,
        on_selection_changed: Callable[[dict[str, Any]], None] | None = None,
        on_auto_detect_apply: Callable[[dict[str, Any]], None] | None = None,
        on_highlight_geometry: Callable[[list[str], list[str]], None] | None = None,
    ) -> None:
        super().__init__("平面增材实体与参考面 (NX Planar Additive)", parent)
        self._model: Any | None = None
        self._language = "zh"
        self._updating = False
        self._on_selection_changed = on_selection_changed
        self._on_auto_detect_apply = on_auto_detect_apply
        self._on_highlight_geometry = on_highlight_geometry
        self.latest_payload: dict[str, Any] | None = None

        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay = QVBoxLayout(self)
        lay.setSpacing(6)
        lay.setContentsMargins(8, 10, 8, 8)

        # 顶部一键自动识别按钮（与 HubBladesPickerWidget 保持一致的青色主按钮风格）
        top = QHBoxLayout()
        self.auto_btn = QPushButton("⚡ 自动识别平面切片实体与参考面", self)
        self.auto_btn.setObjectName("primaryButton")
        self.auto_btn.setCursor(Qt.PointingHandCursor)
        self.auto_btn.clicked.connect(lambda: self.auto_detect_and_apply(highlight=True, apply_to_page=True))
        top.addWidget(self.auto_btn)
        lay.addLayout(top)

        # NX Planar Additive 策略简明说明
        self.strategy_hint_label = QLabel(self)
        self.strategy_hint_label.setWordWrap(True)
        self.strategy_hint_label.hide()
        lay.addWidget(self.strategy_hint_label)

        # 实体下拉框
        body_row = QHBoxLayout()
        self.body_caption_label = QLabel("切片实体:", self)
        self.body_combo = QComboBox(self)
        self.body_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.body_combo.currentIndexChanged.connect(self._on_body_combo_changed)
        self.body_combo.highlighted.connect(self._highlight_body_index)
        body_row.addWidget(self.body_caption_label)
        body_row.addWidget(self.body_combo, 1)
        lay.addLayout(body_row)

        # 实体列表（按体积降序，点击即在 3D 视口高亮）
        self.body_list_caption = QLabel("可打印实体列表（按体积排序，点击高亮预览）:", self)
        self.body_list_caption.setWordWrap(True)
        self.body_list_caption.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self.body_list_caption)

        self.body_list = QListWidget(self)
        self.body_list.setMaximumHeight(88)
        self.body_list.setMouseTracking(True)
        self.body_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.body_list.currentItemChanged.connect(self._on_body_list_current_changed)
        self.body_list.itemClicked.connect(self._on_body_list_clicked)
        self.body_list.itemEntered.connect(self._highlight_body_item)
        lay.addWidget(self.body_list)

        # 参考建造平面 / 底面选择
        ref_row = QHBoxLayout()
        self.ref_face_caption_label = QLabel("建造参考面:", self)
        self.ref_face_combo = QComboBox(self)
        self.ref_face_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.ref_face_combo.currentIndexChanged.connect(self._on_ref_face_changed)
        self.ref_face_combo.highlighted.connect(self._highlight_ref_face_index)
        ref_row.addWidget(self.ref_face_caption_label)
        ref_row.addWidget(self.ref_face_combo, 1)
        lay.addLayout(ref_row)

        # 实时选区状态栏
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        self.status_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addWidget(self.status_label)
        self._attach_build_cs_button(lay)

        self.set_language("zh")

    def _attach_build_cs_button(self, lay: QVBoxLayout) -> None:
        self.apply_build_cs_btn = QPushButton("应用参考面至建造方向", self)
        self.apply_build_cs_btn.clicked.connect(self._on_apply_build_cs_clicked)
        lay.addWidget(self.apply_build_cs_btn)

    def _on_apply_build_cs_clicked(self) -> None:
        parent = self.parentWidget()
        while parent is not None and not hasattr(parent, "controller"):
            parent = parent.parentWidget()
        ctrl = getattr(parent, "controller", None)
        if ctrl is not None and self.latest_payload is not None:
            apply_planar_reference_face_to_controller(ctrl, self.latest_payload, align_to="+z")
            if hasattr(parent, "refresh"):
                parent.refresh()

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import base_ui_language

        self._language = base_ui_language(language)
        zh = self._language == "zh"
        self.setTitle(
            "平面增材实体与参考面 (NX Planar Additive)"
            if zh
            else "Planar Solid & Reference Plane (NX Planar Additive)"
        )
        self.auto_btn.setText(
            "⚡ 自动识别平面切片实体与参考面"
            if zh
            else "⚡ Auto-Detect Planar Solid & Reference Face"
        )
        self.strategy_hint_label.setText(
            "NX 平面增材：支持实体分层填充（往复 Zigzag / 偏置轮廓 Offset / 薄壁 Thin Wall / 螺旋 Spiral / 支撑 Support）及区域预览。"
            if zh
            else "NX Planar Additive: Solid layer deposition (Zigzag / Offset / Thin Wall / Spiral / Support) and Region preview."
        )
        self.body_caption_label.setText("切片实体:" if zh else "Target Solid:")
        self.body_list_caption.setText(
            "可打印实体列表（按体积排序，点击高亮预览）:"
            if zh
            else "Printable solids (ranked by volume, click to highlight):"
        )
        self.ref_face_caption_label.setText("建造参考面:" if zh else "Build Plane:")
        if hasattr(self, "apply_build_cs_btn"):
            self.apply_build_cs_btn.setText(
                "应用参考面至建造方向" if zh else "Apply Face to Build CS"
            )
        if self.ref_face_combo.count() > 0 and self.ref_face_combo.itemData(0) is None:
            self.ref_face_combo.setItemText(
                0,
                "默认 +Z 建造方向 (Default +Z)"
                if zh
                else "Default +Z Build Direction",
            )
        self._refresh_status_text()

    def selected_body_id(self) -> str | None:
        val = self.body_combo.currentData()
        return None if val is None else str(val)

    def selected_reference_face_id(self) -> str | None:
        val = self.ref_face_combo.currentData()
        return None if val is None else str(val)

    def set_model(self, model: Any | None, *, auto_populate: bool = False) -> None:
        self._model = model
        self._updating = True
        self.body_combo.clear()
        self.body_list.clear()
        self.ref_face_combo.clear()
        self.latest_payload = None

        payload = detect_planar_geometry(model) if model is not None else None
        if payload is not None:
            self.latest_payload = payload
            for entry in payload["bodies"]:
                bid = entry["body_id"]
                name = entry["name"]
                vol = entry["volume_mm3"]
                z_min = entry["z_min_mm"]
                z_max = entry["z_max_mm"]
                vol_str = f"{vol:.1f} mm³" if vol > 0.0 else ""
                h_str = (
                    f"Z:{z_min:.1f}~{z_max:.1f}mm"
                    if z_min is not None and z_max is not None
                    else ""
                )
                extra = " · ".join(p for p in (vol_str, h_str) if p)
                combo_label = f"{bid} ({name})" if name and name != bid else bid
                list_label = f"{combo_label}  [{extra}]" if extra else combo_label
                self.body_combo.addItem(combo_label, bid)
                item = QListWidgetItem(list_label)
                item.setData(Qt.UserRole, bid)
                self.body_list.addItem(item)
            self._populate_ref_faces(payload)
            if self.body_list.count() > 0:
                self.body_list.setCurrentRow(0)
        else:
            self._populate_ref_faces(None)

        self._updating = False
        self._refresh_status_text()
        self._highlight([], [])
        if auto_populate and payload is not None:
            self.auto_detect_and_apply(highlight=False, apply_to_page=True)

    def auto_detect_and_apply(
        self, *, highlight: bool = True, apply_to_page: bool = True
    ) -> dict[str, Any] | None:
        if self._model is None:
            self._refresh_status_text()
            return None
        payload = detect_planar_geometry(self._model)
        if payload is None:
            self._refresh_status_text()
            return None
        self.latest_payload = payload
        self._updating = True
        idx = self.body_combo.findData(payload["body_id"])
        if idx >= 0:
            self.body_combo.setCurrentIndex(idx)
            self._select_list_body(payload["body_id"])
        self._populate_ref_faces(payload)
        self._updating = False
        self._refresh_status_text()
        if highlight:
            face_ids = [payload["reference_face_id"]] if payload.get("reference_face_id") else []
            self._highlight([payload["body_id"]], face_ids)
        if apply_to_page and self._on_auto_detect_apply is not None:
            self._on_auto_detect_apply(payload)
        elif self._on_selection_changed is not None:
            self._on_selection_changed(payload)
        return payload

    def _populate_ref_faces(self, payload: dict[str, Any] | None) -> None:
        zh = self._language == "zh"
        self.ref_face_combo.clear()
        self.ref_face_combo.addItem(
            "默认 +Z 建造方向 (Default +Z)" if zh else "Default +Z Build Direction",
            None,
        )
        if payload is None:
            return
        role_zh = {"bottom": "底面参考面", "top": "顶面参考面", "plane": "平面"}
        role_en = {"bottom": "Bottom Ref", "top": "Top Ref", "plane": "Plane"}
        selected_idx = 0
        chosen_ref = payload.get("reference_face_id")
        for idx, face in enumerate(payload.get("planar_faces", ()), start=1):
            role = (role_zh if zh else role_en).get(face["role"], "Plane")
            label = f"{role} {face['face_id']} (Z={face['z_mm']:.1f}mm, {face['area_mm2']:.1f}mm²)"
            self.ref_face_combo.addItem(label, face["face_id"])
            if chosen_ref and face["face_id"] == chosen_ref:
                selected_idx = idx
        self.ref_face_combo.setCurrentIndex(selected_idx)

    def _select_list_body(self, body_id: str) -> None:
        for row in range(self.body_list.count()):
            item = self.body_list.item(row)
            if item.data(Qt.UserRole) == body_id:
                self.body_list.setCurrentRow(row)
                break

    def _highlight(self, body_ids: list[str], face_ids: list[str]) -> None:
        if self._on_highlight_geometry is not None:
            self._on_highlight_geometry(body_ids, face_ids)

    def _highlight_body_index(self, index: int) -> None:
        bid = self.body_combo.itemData(index)
        if bid:
            self._highlight([str(bid)], [])

    def _highlight_body_item(self, item: QListWidgetItem | None) -> None:
        if item is None:
            return
        bid = item.data(Qt.UserRole)
        if bid:
            self._highlight([str(bid)], [])

    def _highlight_ref_face_index(self, index: int) -> None:
        fid = self.ref_face_combo.itemData(index)
        bid = self.selected_body_id()
        if fid:
            self._highlight([bid] if bid else [], [str(fid)])
        elif bid:
            self._highlight([bid], [])

    def _on_body_combo_changed(self, _index: int) -> None:
        if self._updating or self._model is None:
            return
        bid = self.selected_body_id()
        if not bid:
            return
        self._updating = True
        self._select_list_body(bid)
        payload = detect_planar_geometry(self._model, body_id=bid)
        self.latest_payload = payload
        self._populate_ref_faces(payload)
        self._updating = False
        self._refresh_status_text()
        if payload is not None:
            self._highlight([bid], [])
            if self._on_selection_changed is not None:
                self._on_selection_changed(payload)

    def _on_body_list_current_changed(
        self, item: QListWidgetItem | None, _prev: QListWidgetItem | None = None
    ) -> None:
        if self._updating or item is None:
            return
        self._on_body_list_clicked(item)

    def _on_body_list_clicked(self, item: QListWidgetItem) -> None:
        if self._updating or self._model is None:
            return
        bid = item.data(Qt.UserRole)
        if not bid:
            return
        idx = self.body_combo.findData(str(bid))
        if idx >= 0 and self.body_combo.currentIndex() != idx:
            self.body_combo.setCurrentIndex(idx)
        else:
            self._highlight([str(bid)], [])
            if self.latest_payload is not None and self._on_selection_changed is not None:
                self._on_selection_changed(self.latest_payload)

    def _on_ref_face_changed(self, _index: int) -> None:
        if self._updating or self._model is None:
            return
        bid = self.selected_body_id()
        fid = self.selected_reference_face_id()
        payload = detect_planar_geometry(self._model, body_id=bid, reference_face_id=fid)
        self.latest_payload = payload
        self._refresh_status_text()
        if payload is not None:
            self._highlight([payload["body_id"]], [fid] if fid else [])
            if self._on_selection_changed is not None:
                self._on_selection_changed(payload)

    def _refresh_status_text(self) -> None:
        zh = self._language == "zh"
        if self.latest_payload is None:
            self.status_label.setText(
                "导入 STEP 模型后，点击上方【⚡ 自动识别】即可选定平面切片实体与建造参考面。"
                if zh
                else "Open a STEP model and click Auto-Detect to select a solid body and build plane."
            )
            return
        bid = self.latest_payload["body_id"]
        ref_fid = self.latest_payload.get("reference_face_id")
        rec_op = self.latest_payload.get("recommended_operation_type", "planar_zigzag")
        op_info = PLANAR_STRATEGY_INFO.get(rec_op, PLANAR_STRATEGY_INFO["planar_zigzag"])
        op_name = op_info[0] if zh else op_info[1]
        z0, z1 = self.latest_payload.get("z_range_mm", [0.0, 0.2])
        if zh:
            ref_note = f"参考面 {ref_fid}" if ref_fid else "默认 +Z 方向"
            self.status_label.setText(
                f"✓ 已选定实体 {bid}（Z: {z0:.1f}~{z1:.1f} mm）｜{ref_note}｜推荐: {op_name}"
            )
        else:
            ref_note = f"Ref face {ref_fid}" if ref_fid else "Default +Z"
            self.status_label.setText(
                f"✓ Selected solid {bid} (Z: {z0:.1f}~{z1:.1f} mm) | {ref_note} | Rec: {op_name}"
            )


__all__ = [
    "PLANAR_STRATEGY_INFO",
    "PlanarGeometryPickerWidget",
    "apply_planar_reference_face_to_controller",
    "compute_build_cs_from_reference_face",
    "detect_planar_geometry",
]
