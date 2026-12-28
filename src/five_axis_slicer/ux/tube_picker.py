"""Visual Tube + Reference Ports + Base/Substrate selector for 5-axis bent-pipe slicing.

五轴弯管“管体 + 起止参考端面 + 底座基体”可视化选择器（对标 Freeform 的 HubBladesPickerWidget）：
- 自动识别弯管主体与可选平面底座/法兰基体（按端面环状特征、面数与高宽比区分）；
- 自动识别标准起始面（入口端面/外圆端口）与终止参考面（出口端面/外圆端口），计算弯曲夹角与壁厚；
- 支持下拉重选管体/基体、勾选是否一体打印底座、切换切片策略（加厚实体 / 分度薄壁 / 连续螺旋），
  并实时同步到 Tube 操作配置。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

TUBE_STRATEGY_CHOICES: tuple[tuple[str, str], ...] = (
    ("tube_buildup", "Tube 加厚实体 (Buildup)"),
    ("tube_thin_wall_indexed", "Tube 分度薄壁 (Indexed)"),
    ("tube_continuous", "Tube 连续螺旋 (Continuous)"),
)


@dataclass(frozen=True, slots=True)
class TubeDetectionResult:
    """Detected geometry roles for a 5-axis bent-pipe CAD model."""

    tube_body_id: str
    substrate_body_id: str | None
    entry_port_id: str
    exit_port_id: str
    inlet_face_id: str | None = None
    outlet_face_id: str | None = None
    inlet_normal: tuple[float, float, float] | None = None
    outlet_normal: tuple[float, float, float] | None = None
    bend_angle_deg: float = 0.0
    outer_radius_mm: float | None = None
    inner_radius_mm: float | None = None
    wall_thickness_mm: float | None = None
    centerline_edge_ids: tuple[str, ...] = ()
    reference_plane_summary: str = ""
    recommended_operation_type: str = "tube_buildup"

    def to_dict(self) -> dict[str, Any]:
        return {
            "tube_body_id": self.tube_body_id,
            "substrate_body_id": self.substrate_body_id,
            "entry_port_id": self.entry_port_id,
            "exit_port_id": self.exit_port_id,
            "inlet_face_id": self.inlet_face_id,
            "outlet_face_id": self.outlet_face_id,
            "inlet_normal": list(self.inlet_normal) if self.inlet_normal is not None else None,
            "outlet_normal": list(self.outlet_normal) if self.outlet_normal is not None else None,
            "bend_angle_deg": round(self.bend_angle_deg, 2),
            "outer_radius_mm": self.outer_radius_mm,
            "inner_radius_mm": self.inner_radius_mm,
            "wall_thickness_mm": self.wall_thickness_mm,
            "centerline_edge_ids": list(self.centerline_edge_ids),
            "reference_plane_summary": self.reference_plane_summary,
            "recommended_operation_type": self.recommended_operation_type,
        }


def _body_dims(body: Any) -> tuple[float, float, float, float]:
    """Return `(sx, sy, sz, z_min)` for *body*."""
    bb = getattr(body, "bounds", None)
    if bb is None:
        return (0.0, 0.0, 0.0, 0.0)
    sx = max(0.0, float(bb.maximum[0]) - float(bb.minimum[0]))
    sy = max(0.0, float(bb.maximum[1]) - float(bb.minimum[1]))
    sz = max(0.0, float(bb.maximum[2]) - float(bb.minimum[2]))
    return (sx, sy, sz, float(bb.minimum[2]))


def _body_aspect_z(body: Any) -> float:
    sx, sy, sz, _zmin = _body_dims(body)
    xy = max(sx, sy, 1.0e-6)
    return sz / xy


def _unit_vec(v: tuple[float, float, float] | None) -> tuple[float, float, float] | None:
    if v is None:
        return None
    norm = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if norm < 1.0e-9:
        return None
    return (v[0] / norm, v[1] / norm, v[2] / norm)


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _dist3(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)


def _point_to_bbox_distance(pt: tuple[float, float, float], bb: Any) -> float:
    if bb is None:
        return 0.0
    dx = max(float(bb.minimum[0]) - pt[0], 0.0, pt[0] - float(bb.maximum[0]))
    dy = max(float(bb.minimum[1]) - pt[1], 0.0, pt[1] - float(bb.maximum[1]))
    dz = max(float(bb.minimum[2]) - pt[2], 0.0, pt[2] - float(bb.maximum[2]))
    return math.sqrt(dx * dx + dy * dy + dz * dz)


def _annular_planar_faces_for_body(
    model: Any,
    body_id: str,
) -> list[tuple[Any, list[Any]]]:
    """Return planar faces on *body_id* paired with their circular edges (sorted outer-first)."""
    edge_map = getattr(model, "edge_map", None) or {
        e.edge_id: e for e in getattr(model, "edges", ())
    }
    result: list[tuple[Any, list[Any]]] = []
    for face in getattr(model, "faces", ()):
        if getattr(face, "body_id", None) != body_id:
            continue
        if getattr(face, "surface_type", None) != "plane":
            continue
        circ_edges = []
        for eid in getattr(face, "edge_ids", ()):
            edge = edge_map.get(eid)
            if (
                edge is not None
                and getattr(edge, "body_id", None) == body_id
                and getattr(edge, "curve_type", None) == "circle"
                and getattr(edge, "radius", None) is not None
            ):
                circ_edges.append(edge)
        if circ_edges:
            circ_edges.sort(key=lambda e: float(e.radius or 0.0), reverse=True)
            result.append((face, circ_edges))
    return result


def _is_annular_face(circ_edges: list[Any]) -> bool:
    """True when a planar face has at least 2 concentric circular edges (tube wall end-face)."""
    if len(circ_edges) < 2:
        return False
    outer, inner = circ_edges[0], circ_edges[-1]
    if outer.radius is None or inner.radius is None:
        return False
    if outer.radius - inner.radius <= 1.0e-4:
        return False
    if outer.center is not None and inner.center is not None:
        return _dist3(outer.center, inner.center) < max(0.5, outer.radius * 0.2)
    return True


def _format_normal(normal: tuple[float, float, float] | None) -> str:
    if normal is None:
        return "(?, ?, ?)"
    vals = tuple(0.0 if abs(v) < 1.0e-6 else v for v in normal)
    return f"({vals[0]:.2f}, {vals[1]:.2f}, {vals[2]:.2f})"


def detect_tube_geometry(
    model: Any,
    *,
    tube_body_id: str | None = None,
    substrate_body_id: str | None = None,
) -> TubeDetectionResult | None:
    """Automatically detect tube body, optional base substrate, and entry/exit reference ports.

    自动识别弯管主体、可选底座/法兰基体，以及起止参考端面（外圆端口边、法向、壁厚与弯曲角度）。
    """
    if model is None:
        return None
    solid_bodies = [
        b for b in getattr(model, "bodies", ()) if getattr(b, "is_solid", True)
    ]
    if not solid_bodies:
        return None

    # 1. Identify tube body vs flat base/flange substrate.
    faces_by_body: dict[str, list[Any]] = {}
    for f in getattr(model, "faces", ()):
        faces_by_body.setdefault(f.body_id, []).append(f)
    circ_edges_by_body: dict[str, list[Any]] = {}
    for e in getattr(model, "edges", ()):
        if getattr(e, "curve_type", None) == "circle":
            circ_edges_by_body.setdefault(e.body_id, []).append(e)

    def _tube_score(body: Any) -> tuple[int, int, int, float]:
        planar_circ = _annular_planar_faces_for_body(model, body.body_id)
        annular_count = sum(1 for _f, edges in planar_circ if _is_annular_face(edges))
        circ_count = len(circ_edges_by_body.get(body.body_id, ()))
        face_count = len(faces_by_body.get(body.body_id, ()))
        return (
            1 if annular_count >= 2 else 0,
            1 if circ_count >= 4 else 0,
            face_count,
            _body_aspect_z(body),
        )

    if tube_body_id is None:
        tube_body = max(solid_bodies, key=_tube_score)
        tube_body_id = tube_body.body_id
    else:
        tube_body = next((b for b in solid_bodies if b.body_id == tube_body_id), solid_bodies[0])
        tube_body_id = tube_body.body_id

    other_solids = [b for b in solid_bodies if b.body_id != tube_body_id]
    substrate_body: Any | None = None
    if substrate_body_id is not None:
        substrate_body = next((b for b in other_solids if b.body_id == substrate_body_id), None)
    elif other_solids:
        # Prefer the lowest, flattest solid body (typical circular flange or planar base plate).
        substrate_body = min(
            other_solids,
            key=lambda b: (_body_dims(b)[3], _body_aspect_z(b), len(faces_by_body.get(b.body_id, ()))),
        )
    resolved_substrate_id = substrate_body.body_id if substrate_body is not None else None

    # 2. Identify inlet/outlet planar reference faces and circular port edges on tube_body.
    assert tube_body_id is not None
    planar_circ = _annular_planar_faces_for_body(model, tube_body_id)
    annular_faces = [(f, edges) for f, edges in planar_circ if _is_annular_face(edges)]

    inlet_face: Any | None = None
    outlet_face: Any | None = None
    entry_edge: Any | None = None
    exit_edge: Any | None = None
    outer_r: float | None = None
    inner_r: float | None = None

    candidate_faces = annular_faces if len(annular_faces) >= 2 else planar_circ
    if len(candidate_faces) >= 2:
        # If more than 2 planar circular faces exist, pick the pair with maximal centroid distance.
        if len(candidate_faces) > 2:
            best_pair = (candidate_faces[0], candidate_faces[1])
            best_dist = -1.0
            for i in range(len(candidate_faces)):
                for j in range(i + 1, len(candidate_faces)):
                    d = _dist3(candidate_faces[i][0].centroid, candidate_faces[j][0].centroid)
                    if d > best_dist:
                        best_dist = d
                        best_pair = (candidate_faces[i], candidate_faces[j])
            pair = [best_pair[0], best_pair[1]]
        else:
            pair = list(candidate_faces[:2])

        # Order entry (inlet) vs exit (outlet): closest to substrate, or lower centroid Z.
        def _entry_key(item: tuple[Any, list[Any]]) -> tuple[float, float]:
            face = item[0]
            sub_dist = (
                _point_to_bbox_distance(face.centroid, getattr(substrate_body, "bounds", None))
                if substrate_body is not None
                else 0.0
            )
            return (round(sub_dist, 3), float(face.centroid[2]))

        pair.sort(key=_entry_key)
        (inlet_face, inlet_edges), (outlet_face, outlet_edges) = pair[0], pair[1]
        entry_edge = inlet_edges[0]
        exit_edge = outlet_edges[0]
        outer_r = float(entry_edge.radius) if entry_edge.radius is not None else None
        if len(inlet_edges) >= 2 and inlet_edges[-1].radius is not None:
            inner_r = float(inlet_edges[-1].radius)
    else:
        # Fallback: pick circular edges directly on tube_body at lowest/highest Z.
        tube_circ = [
            e
            for e in circ_edges_by_body.get(tube_body_id, ())
            if getattr(e, "center", None) is not None and getattr(e, "radius", None) is not None
        ]
        if len(tube_circ) < 2:
            return None
        max_r = max(float(e.radius or 0.0) for e in tube_circ)
        outer_edges = [e for e in tube_circ if abs(float(e.radius or 0.0) - max_r) <= 1.0e-3]
        if len(outer_edges) < 2:
            outer_edges = tube_circ
        outer_edges.sort(key=lambda e: float(e.center[2]))
        entry_edge = outer_edges[0]
        exit_edge = outer_edges[-1]
        if entry_edge.edge_id == exit_edge.edge_id:
            return None
        outer_r = float(entry_edge.radius) if entry_edge.radius is not None else None
        smaller_radii = [float(e.radius) for e in tube_circ if e.radius is not None and e.radius < max_r - 1.0e-3]
        if smaller_radii:
            inner_r = max(smaller_radii)

    # 3. Compute reference plane normals, wall thickness, and bend angle.
    inlet_normal = _unit_vec(getattr(inlet_face, "normal", None)) if inlet_face is not None else _unit_vec(getattr(entry_edge, "axis_direction", None))
    outlet_normal = _unit_vec(getattr(outlet_face, "normal", None)) if outlet_face is not None else _unit_vec(getattr(exit_edge, "axis_direction", None))

    bend_angle_deg = 0.0
    if inlet_normal is not None and outlet_normal is not None:
        # Entry outward normal points out of the pipe, so inward flow direction is -inlet_normal.
        inward = (-inlet_normal[0], -inlet_normal[1], -inlet_normal[2])
        cos_theta = max(-1.0, min(1.0, _dot(inward, outlet_normal)))
        bend_angle_deg = math.degrees(math.acos(cos_theta))

    wall_thickness_mm: float | None = None
    if outer_r is not None and inner_r is not None and outer_r > inner_r:
        wall_thickness_mm = round(outer_r - inner_r, 4)

    # 4. Build concise reference-plane summary and strategy recommendation.
    inlet_desc = (
        f"{inlet_face.face_id} (法向 {_format_normal(inlet_normal)})"
        if inlet_face is not None
        else f"{entry_edge.edge_id}"
    )
    outlet_desc = (
        f"{outlet_face.face_id} (法向 {_format_normal(outlet_normal)})"
        if outlet_face is not None
        else f"{exit_edge.edge_id}"
    )
    dim_parts: list[str] = []
    if outer_r is not None:
        dim_parts.append(f"外径 Ø{outer_r * 2.0:.1f} mm")
    if wall_thickness_mm is not None:
        dim_parts.append(f"壁厚 {wall_thickness_mm:.2f} mm")
    dim_parts.append(f"弯角 {bend_angle_deg:.1f}°")
    summary = (
        f"起始参考面：{inlet_desc}\n"
        f"终止参考面：{outlet_desc}\n"
        f"特征：{' · '.join(dim_parts)} | 中心线自动拟合"
    )

    recommended = (
        "tube_buildup"
        if (resolved_substrate_id is not None or (wall_thickness_mm is not None and wall_thickness_mm >= 0.75))
        else "tube_thin_wall_indexed"
    )

    return TubeDetectionResult(
        tube_body_id=tube_body_id,
        substrate_body_id=resolved_substrate_id,
        entry_port_id=entry_edge.edge_id,
        exit_port_id=exit_edge.edge_id,
        inlet_face_id=inlet_face.face_id if inlet_face is not None else None,
        outlet_face_id=outlet_face.face_id if outlet_face is not None else None,
        inlet_normal=inlet_normal,
        outlet_normal=outlet_normal,
        bend_angle_deg=bend_angle_deg,
        outer_radius_mm=outer_r,
        inner_radius_mm=inner_r,
        wall_thickness_mm=wall_thickness_mm,
        centerline_edge_ids=(),
        reference_plane_summary=summary,
        recommended_operation_type=recommended,
    )


class TubeGeometryPickerWidget(QGroupBox):
    """Compact visual selector for Tube body + reference ports + optional planar base.

    五轴弯管可视化选区控件（对标 HubBladesPickerWidget）：
    自动识别管体、起止参考端面与底座基体，支持下拉切换、3D 高亮联动与策略选择。
    """

    def __init__(
        self,
        parent: QWidget,
        *,
        on_selection_changed: Callable[[TubeDetectionResult, str, bool], None],
        on_highlight_entities: Callable[[list[str], list[str], list[str]], None] | None = None,
        on_pick_port: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__("管体、参考端面与基体 (Tube / Ports / Base)", parent)
        self._model: Any | None = None
        self._language = "zh"
        self._on_selection_changed = on_selection_changed
        self._on_highlight_entities = on_highlight_entities
        self._on_pick_port = on_pick_port
        self._updating = False
        self._port_candidates: list[Any] = []
        self.latest_detection: TubeDetectionResult | None = None

        lay = QVBoxLayout(self)
        lay.setSpacing(6)
        self.auto_btn = QPushButton("⚡ 自动识别管体、参考端面与基体", self)
        self.auto_btn.setObjectName("primaryButton")
        self.auto_btn.clicked.connect(lambda: self.auto_detect_and_apply(highlight=True))
        lay.addWidget(self.auto_btn)

        tube_row = QHBoxLayout()
        self._tube_label = QLabel("弯管主体:", self)
        tube_row.addWidget(self._tube_label)
        self.tube_body_combo = QComboBox(self)
        self.tube_body_combo.currentIndexChanged.connect(self._on_tube_body_changed)
        self.tube_body_combo.highlighted.connect(self._highlight_tube_index)
        tube_row.addWidget(self.tube_body_combo, 1)
        lay.addLayout(tube_row)

        self._build_port_selectors(lay)

        self.include_substrate_checkbox = QCheckBox("同时打印底座/法兰基体", self)
        self.include_substrate_checkbox.setChecked(True)
        self.include_substrate_checkbox.toggled.connect(self._on_substrate_toggled)
        lay.addWidget(self.include_substrate_checkbox)

        sub_row = QHBoxLayout()
        self._substrate_label = QLabel("底座/基体:", self)
        sub_row.addWidget(self._substrate_label)
        self.substrate_combo = QComboBox(self)
        self.substrate_combo.currentIndexChanged.connect(self._on_substrate_changed)
        self.substrate_combo.highlighted.connect(self._highlight_substrate_index)
        sub_row.addWidget(self.substrate_combo, 1)
        lay.addLayout(sub_row)

        strat_row = QHBoxLayout()
        self._strategy_label = QLabel("切片策略:", self)
        strat_row.addWidget(self._strategy_label)
        self.strategy_combo = QComboBox(self)
        for op_type, label in TUBE_STRATEGY_CHOICES:
            self.strategy_combo.addItem(label, op_type)
        self.strategy_combo.currentIndexChanged.connect(self._on_strategy_changed)
        strat_row.addWidget(self.strategy_combo, 1)
        lay.addLayout(strat_row)

        self.ports_summary_label = QLabel("尚未识别起止参考端面与中心线。", self)
        self.ports_summary_label.setWordWrap(True)
        self.ports_summary_label.setStyleSheet(
            "background:#F4F6F8;border:1px solid #C6CCD4;color:#202730;padding:5px 7px;font-size:12px;"
        )
        lay.addWidget(self.ports_summary_label)
        self.status_label = QLabel("导入弯管模型后点上方【自动识别】即可完成选区。", self)
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

    def _build_port_selectors(self, lay: QVBoxLayout) -> None:
        in_row = QHBoxLayout()
        in_row.setSpacing(4)
        self._inlet_label = QLabel("● 起始端面:", self)
        self._inlet_label.setStyleSheet("color:#0E9E5D;font-weight:700;")
        self.inlet_combo = QComboBox(self)
        self.inlet_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.inlet_combo.setMinimumContentsLength(12)
        self.inlet_combo.currentIndexChanged.connect(self._on_port_combo_changed)
        self.pick_inlet_btn = QPushButton("点选", self)
        self.pick_inlet_btn.setFixedWidth(48)
        self.pick_inlet_btn.clicked.connect(lambda: self._request_port_pick("entry_port_id"))
        in_row.addWidget(self._inlet_label)
        in_row.addWidget(self.inlet_combo, 1)
        in_row.addWidget(self.pick_inlet_btn)
        lay.addLayout(in_row)

        out_row = QHBoxLayout()
        out_row.setSpacing(4)
        self._outlet_label = QLabel("● 终止端面:", self)
        self._outlet_label.setStyleSheet("color:#DC4C22;font-weight:700;")
        self.outlet_combo = QComboBox(self)
        self.outlet_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.outlet_combo.setMinimumContentsLength(12)
        self.outlet_combo.currentIndexChanged.connect(self._on_port_combo_changed)
        self.pick_outlet_btn = QPushButton("点选", self)
        self.pick_outlet_btn.setFixedWidth(48)
        self.pick_outlet_btn.clicked.connect(lambda: self._request_port_pick("exit_port_id"))
        out_row.addWidget(self._outlet_label)
        out_row.addWidget(self.outlet_combo, 1)
        out_row.addWidget(self.pick_outlet_btn)
        lay.addLayout(out_row)

        self.swap_ports_btn = QPushButton("⇄ 交换起止端面", self)
        self.swap_ports_btn.clicked.connect(self.swap_ports)
        lay.addWidget(self.swap_ports_btn)

    def _request_port_pick(self, field: str) -> None:
        if self._on_pick_port is not None:
            self._on_pick_port(field)

    def _populate_port_combos(self, tube_body_id: str | None, detection: TubeDetectionResult | None) -> None:
        from .tube_port_preview import list_tube_port_candidates

        is_en = self._language == "en"
        self._port_candidates = list_tube_port_candidates(self._model, tube_body_id)
        self.inlet_combo.clear()
        self.outlet_combo.clear()
        for cand in self._port_candidates:
            txt = cand.label_en if is_en else cand.label_zh
            self.inlet_combo.addItem(txt, cand.port_key)
            self.outlet_combo.addItem(txt, cand.port_key)
        if detection is not None:
            in_key = detection.inlet_face_id or detection.entry_port_id
            out_key = detection.outlet_face_id or detection.exit_port_id
            if (idx := self.inlet_combo.findData(in_key)) >= 0:
                self.inlet_combo.setCurrentIndex(idx)
            if (idx := self.outlet_combo.findData(out_key)) >= 0:
                self.outlet_combo.setCurrentIndex(idx)

    def _on_port_combo_changed(self) -> None:
        if self._updating or self._model is None or self.latest_detection is None:
            return
        from .tube_port_preview import build_detection_with_ports

        in_idx = self.inlet_combo.currentIndex()
        out_idx = self.outlet_combo.currentIndex()
        if not (0 <= in_idx < len(self._port_candidates) and 0 <= out_idx < len(self._port_candidates)):
            return
        if in_idx == out_idx:
            return
        updated = build_detection_with_ports(
            self.latest_detection, self._port_candidates[in_idx], self._port_candidates[out_idx]
        )
        self._publish(updated)
        self._highlight_detection(updated)

    def swap_ports(self) -> None:
        """Swap inlet and outlet end-faces and update the 3D dual-color preview immediately."""
        if self.inlet_combo.count() < 2 or self.latest_detection is None:
            return
        i_in, i_out = self.inlet_combo.currentIndex(), self.outlet_combo.currentIndex()
        self._updating = True
        self.inlet_combo.setCurrentIndex(i_out)
        self.outlet_combo.setCurrentIndex(i_in)
        self._updating = False
        self._on_port_combo_changed()

    def _highlight_detection(self, detection: TubeDetectionResult) -> None:
        face_ids = [fid for fid in (detection.inlet_face_id, detection.outlet_face_id) if fid]
        self._highlight(
            body_ids=[detection.tube_body_id],
            face_ids=face_ids,
            edge_ids=[detection.entry_port_id, detection.exit_port_id],
        )

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import base_ui_language

        self._language = base_ui_language(language)
        is_en = self._language == "en"
        self.setTitle("Tube, Reference Ports & Base" if is_en else "管体、参考端面与基体 (Tube / Ports / Base)")
        self.auto_btn.setText(
            "⚡ Auto-Detect Tube, Ports & Base" if is_en else "⚡ 自动识别管体、参考端面与基体"
        )
        self._tube_label.setText("Tube Body:" if is_en else "弯管主体:")
        self._retranslate_port_controls(is_en)
        self.include_substrate_checkbox.setText(
            "Also print flange / base substrate" if is_en else "同时打印底座/法兰基体"
        )
        self._substrate_label.setText("Base / Flange:" if is_en else "底座/基体:")
        self._strategy_label.setText("Strategy:" if is_en else "切片策略:")
        strat_en = {
            "tube_buildup": "Tube Buildup (Thickened)",
            "tube_thin_wall_indexed": "Tube Thin Wall (Indexed)",
            "tube_continuous": "Tube Continuous Spiral",
        }
        strat_zh = dict(TUBE_STRATEGY_CHOICES)
        for i in range(self.strategy_combo.count()):
            key = str(self.strategy_combo.itemData(i) or "")
            self.strategy_combo.setItemText(i, strat_en.get(key, key) if is_en else strat_zh.get(key, key))
        if self.substrate_combo.count() > 0 and self.substrate_combo.itemData(0) is None:
            self.substrate_combo.setItemText(
                0, "No separate base (tube only)" if is_en else "无独立底座（仅管体）"
            )
        if self.latest_detection is None:
            self.ports_summary_label.setText(
                "Reference end faces and centerline not detected yet."
                if is_en
                else "尚未识别起止参考端面与中心线。"
            )
            self.status_label.setText(
                "Load a tube model and click [Auto-Detect] above."
                if is_en
                else "导入弯管模型后点上方【自动识别】即可完成选区。"
            )
        else:
            self._update_detection_labels(self.latest_detection)

    def _update_detection_labels(self, detection: TubeDetectionResult) -> None:
        is_en = self._language == "en"
        if is_en:
            inlet_desc = (
                f"{detection.inlet_face_id} (normal {_format_normal(detection.inlet_normal)})"
                if detection.inlet_face_id
                else detection.entry_port_id
            )
            outlet_desc = (
                f"{detection.outlet_face_id} (normal {_format_normal(detection.outlet_normal)})"
                if detection.outlet_face_id
                else detection.exit_port_id
            )
            dim_parts: list[str] = []
            if detection.outer_radius_mm is not None:
                dim_parts.append(f"OD Ø{detection.outer_radius_mm * 2.0:.1f} mm")
            if detection.wall_thickness_mm is not None:
                dim_parts.append(f"Wall {detection.wall_thickness_mm:.2f} mm")
            dim_parts.append(f"Bend {detection.bend_angle_deg:.1f}°")
            self.ports_summary_label.setText(
                f"Inlet Face: {inlet_desc}\n"
                f"Outlet Face: {outlet_desc}\n"
                f"Features: {' · '.join(dim_parts)} | Auto centerline fit"
            )
            base_note = (
                f" + base {detection.substrate_body_id}"
                if self.include_planar_base() and detection.substrate_body_id
                else " (tube only)"
            )
            self.status_label.setText(
                f"✓ Selected tube {detection.tube_body_id}{base_note} | "
                f"Ports {detection.entry_port_id} → {detection.exit_port_id}"
            )
        else:
            self.ports_summary_label.setText(detection.reference_plane_summary)
            base_note = (
                f" + 底座 {detection.substrate_body_id}"
                if self.include_planar_base() and detection.substrate_body_id
                else "（仅管体）"
            )
            self.status_label.setText(
                f"✓ 已选定弯管 {detection.tube_body_id}{base_note} | "
                f"端口 {detection.entry_port_id} → {detection.exit_port_id}"
            )

    def selected_strategy(self) -> str:
        val = self.strategy_combo.currentData()
        return str(val) if val else "tube_buildup"

    def include_planar_base(self) -> bool:
        return bool(
            self.include_substrate_checkbox.isChecked()
            and self.substrate_combo.currentData()
        )

    def _highlight(
        self,
        *,
        body_ids: list[str] | None = None,
        face_ids: list[str] | None = None,
        edge_ids: list[str] | None = None,
    ) -> None:
        if self._on_highlight_entities is not None:
            self._on_highlight_entities(
                list(body_ids or ()),
                list(face_ids or ()),
                list(edge_ids or ()),
            )

    def _highlight_tube_index(self, index: int) -> None:
        bid = self.tube_body_combo.itemData(index)
        if bid:
            self._highlight(body_ids=[str(bid)])

    def _highlight_substrate_index(self, index: int) -> None:
        bid = self.substrate_combo.itemData(index)
        if bid:
            self._highlight(body_ids=[str(bid)])

    def _on_tube_body_changed(self, index: int) -> None:
        if self._updating:
            return
        self._highlight_tube_index(index)
        self._emit_current()

    def _on_substrate_changed(self, index: int) -> None:
        if self._updating:
            return
        self._highlight_substrate_index(index)
        self._emit_current()

    def _on_substrate_toggled(self, _checked: bool) -> None:
        if self._updating:
            return
        self._emit_current()

    def _on_strategy_changed(self, _index: int) -> None:
        if self._updating:
            return
        self._emit_current()

    def set_model(self, model: Any | None, *, auto_populate: bool = False) -> None:
        self._model = model
        self.latest_detection = None
        self._updating = True
        self.tube_body_combo.clear()
        self.substrate_combo.clear()
        self.substrate_combo.addItem(
            "No separate base (tube only)" if self._language == "en" else "无独立底座（仅管体）",
            None,
        )
        bodies = [b for b in getattr(model, "bodies", ()) if getattr(b, "is_solid", True)] if model is not None else []
        for b in bodies:
            label = f"{b.body_id} ({b.name})" if getattr(b, "name", "") else b.body_id
            self.tube_body_combo.addItem(label, b.body_id)
            self.substrate_combo.addItem(label, b.body_id)
        has_multi = len(bodies) >= 2
        self.include_substrate_checkbox.setEnabled(has_multi)
        self.include_substrate_checkbox.setChecked(has_multi)
        self.substrate_combo.setEnabled(has_multi)
        self._updating = False
        if model is None:
            is_en = self._language == "en"
            self._port_candidates = []
            self.inlet_combo.clear()
            self.outlet_combo.clear()
            self.ports_summary_label.setText(
                "No curved tube model loaded yet." if is_en else "尚未导入弯管模型。"
            )
            self.status_label.setText(
                "Load a tube model and click [Auto-Detect] above to complete selection."
                if is_en
                else "导入弯管模型后点上方【自动识别】即可完成选区。"
            )
            return
        if auto_populate and bodies:
            self.auto_detect_and_apply(highlight=True)
        elif bodies:
            self._updating = True
            self._populate_port_combos(bodies[0].body_id, None)
            self._updating = False

    def auto_detect_and_apply(self, *, highlight: bool = False) -> TubeDetectionResult | None:
        is_en = self._language == "en"
        if self._model is None:
            self.status_label.setText(
                "Import a curved tube STEP model in Step 1 first."
                if is_en
                else "请先在第 1 步导入弯管 STEP 模型。"
            )
            return None
        detection = detect_tube_geometry(self._model)
        if detection is None:
            self.ports_summary_label.setText(
                "Could not detect valid circular tube end ports in this model."
                if is_en
                else "未能在当前模型中识别到有效的圆管端面端口。"
            )
            self.status_label.setText(
                "Check that the model contains a hollow tube body, or pick port edges manually below."
                if is_en
                else "请检查模型是否包含空心管体，或在下方手动选择端口边。"
            )
            return None

        self._updating = True
        t_idx = self.tube_body_combo.findData(detection.tube_body_id)
        if t_idx >= 0:
            self.tube_body_combo.setCurrentIndex(t_idx)
        if detection.substrate_body_id is not None:
            s_idx = self.substrate_combo.findData(detection.substrate_body_id)
            if s_idx >= 0:
                self.substrate_combo.setCurrentIndex(s_idx)
            self.include_substrate_checkbox.setEnabled(True)
            self.include_substrate_checkbox.setChecked(True)
        else:
            self.substrate_combo.setCurrentIndex(0)
            self.include_substrate_checkbox.setChecked(False)
            self.include_substrate_checkbox.setEnabled(False)
        st_idx = self.strategy_combo.findData(detection.recommended_operation_type)
        if st_idx >= 0:
            self.strategy_combo.setCurrentIndex(st_idx)
        self._updating = False
        self._populate_port_combos(detection.tube_body_id, detection)
        self._publish(detection)
        if highlight:
            self._highlight_detection(detection)
        return detection

    def _emit_current(self) -> None:
        if self._updating or self._model is None:
            return
        tube_id = self.tube_body_combo.currentData()
        if not tube_id:
            return
        sub_id = self.substrate_combo.currentData()
        if sub_id == tube_id:
            sub_id = None
        detection = detect_tube_geometry(
            self._model,
            tube_body_id=str(tube_id),
            substrate_body_id=str(sub_id) if sub_id else None,
        )
        if detection is None:
            self.status_label.setText(
                "No valid circular start/end ports found on the selected body; choose another tube body."
                if self._language == "en"
                else "所选实体未找到有效的起止圆形端口，请重新选择管体。"
            )
            return
        self._updating = True
        self._populate_port_combos(detection.tube_body_id, detection)
        self._updating = False
        self._publish(detection)
        self._highlight_detection(detection)

    def _retranslate_port_controls(self, is_en: bool) -> None:
        self._inlet_label.setText("● Inlet Face:" if is_en else "● 起始端面:")
        self._outlet_label.setText("● Outlet Face:" if is_en else "● 终止端面:")
        pick_txt = "Pick" if is_en else "点选"
        self.pick_inlet_btn.setText(pick_txt)
        self.pick_outlet_btn.setText(pick_txt)
        self.swap_ports_btn.setText("⇄ Swap Inlet / Outlet" if is_en else "⇄ 交换起止端面")

    def _publish(self, detection: TubeDetectionResult) -> None:
        self.latest_detection = detection
        self._update_detection_labels(detection)
        self._on_selection_changed(
            detection,
            self.selected_strategy(),
            self.include_planar_base(),
        )


__all__ = [
    "TUBE_STRATEGY_CHOICES",
    "TubeDetectionResult",
    "TubeGeometryPickerWidget",
    "detect_tube_geometry",
]
