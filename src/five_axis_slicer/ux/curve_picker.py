"""Visual Guiding Curves & Support Face selector for 5-axis Curve Deposition.

五轴曲线沉积“导引曲线 + 支撑面”可视化选择器（对标 Siemens NX Variable Contour / Guiding Curves）：
- 自动识别最适合沉积的导引边（优先平滑空间曲线 / 顶部脊线，自动避开底面贴合边）与相邻支撑面；
- 支持一键自动识别、3D 点击/列表高亮双向同步、单边/全链反转方向、清空曲线及支撑面下拉重选；
- 当所选导引边存在公共相邻支撑面时自动推荐曲面法向（surface_normal / adjacent_face），否则退回固定 +Z（fixed_z / specified）。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import Any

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

_CURVED_EDGE_TYPES = frozenset(
    {
        "bsplinecurve",
        "beziercurve",
        "circle",
        "ellipse",
        "hyperbola",
        "parabola",
        "offsetcurve",
    }
)
_BSPLINE_EDGE_TYPES = frozenset({"bsplinecurve", "beziercurve"})
_FREEFORM_FACE_TYPES = frozenset(
    {
        "bsplinesurface",
        "beziersurface",
        "sphere",
        "torus",
        "cone",
        "cylinder",
        "surface_of_revolution",
        "surface_of_extrusion",
    }
)


def _edge_length(edge: Any) -> float:
    exact = getattr(edge, "exact_length", None)
    if exact is not None and float(exact) > 0.0:
        return float(exact)
    hint = getattr(edge, "length_hint", None)
    if hint is not None and float(hint) > 0.0:
        return float(hint)
    endpoints = getattr(edge, "endpoints", None)
    if endpoints is not None and len(endpoints) == 2:
        return float(math.dist(endpoints[0], endpoints[1]))
    return 0.0


def _edge_z(edge: Any, fallback_z: float) -> float:
    mid = getattr(edge, "arc_length_midpoint", None)
    if mid is not None and len(mid) >= 3:
        return float(mid[2])
    endpoints = getattr(edge, "endpoints", None)
    if endpoints is not None and len(endpoints) == 2:
        return 0.5 * (float(endpoints[0][2]) + float(endpoints[1][2]))
    return fallback_z


def _model_z_range(model: Any) -> tuple[float, float]:
    bounds = getattr(model, "bounds", None)
    if bounds is not None:
        return float(bounds.minimum[2]), float(bounds.maximum[2])
    zs: list[float] = []
    for face in getattr(model, "faces", ()):
        centroid = getattr(face, "centroid", None)
        if centroid is not None and len(centroid) >= 3:
            zs.append(float(centroid[2]))
    if zs:
        return min(zs), max(zs)
    return 0.0, 1.0


def _is_downward_plane(face: Any) -> bool:
    surface_type = str(getattr(face, "surface_type", "")).lower()
    normal = getattr(face, "normal", None)
    return surface_type == "plane" and normal is not None and len(normal) >= 3 and float(normal[2]) < -0.85


def _is_freeform_face(face: Any) -> bool:
    return str(getattr(face, "surface_type", "")).lower() in _FREEFORM_FACE_TYPES


def _face_rank_key(face: Any) -> tuple[int, int, int, float, float]:
    not_bottom = 0 if _is_downward_plane(face) else 1
    freeform = 1 if _is_freeform_face(face) else 0
    normal = getattr(face, "normal", None)
    upward = 1 if (normal is not None and len(normal) >= 3 and float(normal[2]) > 0.3) else 0
    centroid = getattr(face, "centroid", None)
    z_val = float(centroid[2]) if (centroid is not None and len(centroid) >= 3) else 0.0
    area = float(getattr(face, "area", 0.0) or 0.0)
    return (not_bottom, freeform, upward, round(z_val, 3), round(area, 3))


def best_support_face_for_edges(
    model: Any, edge_ids: Sequence[str]
) -> Any | None:
    """Return the best common adjacent face for *edge_ids*, or None if none exists."""
    if model is None or not edge_ids:
        return None
    edge_map = getattr(model, "edge_map", None) or {
        e.edge_id: e for e in getattr(model, "edges", ())
    }
    face_map = getattr(model, "face_map", None) or {
        f.face_id: f for f in getattr(model, "faces", ())
    }
    common_face_ids: set[str] | None = None
    for eid in edge_ids:
        edge = edge_map.get(eid)
        if edge is None:
            return None
        adj = {fid for fid in getattr(edge, "face_ids", ()) if fid in face_map}
        common_face_ids = adj if common_face_ids is None else (common_face_ids & adj)
    if not common_face_ids:
        return None
    candidates = [face_map[fid] for fid in common_face_ids]
    return max(candidates, key=_face_rank_key)


def support_face_ids_for_edges(model: Any, edge_ids: Sequence[str]) -> tuple[str, ...]:
    """Return ordered support face IDs covering *edge_ids* across CAD seams."""
    if model is None or not edge_ids:
        return ()
    common = best_support_face_for_edges(model, edge_ids)
    if common is not None:
        return (common.face_id,)
    edge_map = getattr(model, "edge_map", None) or {
        e.edge_id: e for e in getattr(model, "edges", ())
    }
    face_map = getattr(model, "face_map", None) or {
        f.face_id: f for f in getattr(model, "faces", ())
    }
    collected: list[str] = []
    seen: set[str] = set()
    for eid in edge_ids:
        edge = edge_map.get(eid)
        if edge is None:
            continue
        adj = [face_map[fid] for fid in getattr(edge, "face_ids", ()) if fid in face_map]
        if adj:
            best = max(adj, key=_face_rank_key)
            if best.face_id not in seen:
                seen.add(best.face_id)
                collected.append(best.face_id)
    return tuple(collected)


def detect_curve_geometry(model: Any) -> dict[str, Any] | None:
    """Inspect a CadModel and automatically identify the best guide curve and support face.

    自动识别最适合曲线沉积的导引边与相邻支撑面：
    - 过滤退化短边并避开底面贴合圆/边（优先高位平滑空间曲线或顶部脊线）；
    - 在同体相邻面中匹配最佳支撑面用于 NX 曲面法向驱动（surface_normal / adjacent_face）；
    - 无相邻支撑面时自动推荐固定 +Z 法向（fixed_z / specified）。
    """
    if model is None:
        return None
    edges = list(getattr(model, "edges", ()))
    if not edges:
        return None
    face_map = getattr(model, "face_map", None) or {
        f.face_id: f for f in getattr(model, "faces", ())
    }
    z_min, z_max = _model_z_range(model)
    z_span = max(z_max - z_min, 1e-6)

    scored: list[tuple[tuple[int, int, int, int, float, float], Any, Any | None, float]] = []
    for edge in edges:
        length = _edge_length(edge)
        if length <= 1e-4:
            continue
        adj_faces = [face_map[fid] for fid in getattr(edge, "face_ids", ()) if fid in face_map]
        support = max(adj_faces, key=_face_rank_key) if adj_faces else None
        z_val = _edge_z(edge, z_min)
        z_rel = (z_val - z_min) / z_span
        is_bottom_base = (z_rel <= 0.03) and any(_is_downward_plane(f) for f in adj_faces)
        has_support = 1 if (support is not None and not _is_downward_plane(support)) else 0
        has_freeform_support = 1 if (support is not None and _is_freeform_face(support)) else 0
        ctype = str(getattr(edge, "curve_type", "other")).lower()
        is_curved = 1 if ctype in _CURVED_EDGE_TYPES else 0
        effective_length = length * (1.25 if ctype in _BSPLINE_EDGE_TYPES else 1.0)
        score = (
            0 if is_bottom_base else 1,
            has_support,
            has_freeform_support,
            is_curved,
            round(effective_length, 4),
            round(z_rel, 4),
        )
        scored.append((score, edge, support, length))

    if not scored:
        return None

    scored.sort(key=lambda item: item[0], reverse=True)
    _, best_edge, best_face, best_length = scored[0]
    has_face = best_face is not None
    return {
        "edge_ids": [best_edge.edge_id],
        "reversed_flags": [False],
        "support_face_id": best_face.face_id if best_face is not None else None,
        "body_id": getattr(best_edge, "body_id", None),
        "normal_source": "surface_normal" if has_face else "fixed_z",
        "normal_mode": "adjacent_face" if has_face else "specified",
        "specified_normal": [0.0, 0.0, 1.0],
        "curve_type": str(getattr(best_edge, "curve_type", "other")),
        "length_mm": round(best_length, 4),
        "support_face_type": str(getattr(best_face, "surface_type", "")) if has_face else None,
        "candidate_edge_ids": [item[1].edge_id for item in scored[:12]],
    }


class CurveGeometryPickerWidget(QGroupBox):
    """Compact visual selector for NX Guiding Curves & Support Face (Curve Workbench only)."""

    def __init__(
        self,
        parent: QWidget,
        *,
        on_selection_changed: Callable[[dict[str, Any]], None],
        on_highlight_geometry: Callable[[list[str], list[str]], None] | None = None,
    ) -> None:
        super().__init__("导引曲线与支撑面 (NX Guiding Curves)", parent)
        self._model: Any | None = None
        self._language = "zh"
        self._on_selection_changed = on_selection_changed
        self._on_highlight_geometry = on_highlight_geometry
        self._updating = False
        self._edge_ids: list[str] = []
        self._reversed_flags: list[bool] = []
        self._normal_mode: str = "adjacent_face"
        self._support_face_id: str | None = None

        lay = QVBoxLayout(self)
        lay.setSpacing(6)

        top = QHBoxLayout()
        self.auto_btn = QPushButton("⚡ 自动识别导引曲线与支撑面", self)
        self.auto_btn.setObjectName("primaryButton")
        self.auto_btn.clicked.connect(lambda: self.auto_detect_and_apply(highlight=True))
        top.addWidget(self.auto_btn)
        lay.addLayout(top)

        self.hint_label = QLabel(self)
        self.hint_label.setWordWrap(True)
        self.hint_label.hide()
        lay.addWidget(self.hint_label)

        self.edge_list_label = QLabel(self)
        lay.addWidget(self.edge_list_label)

        self.edge_list = QListWidget(self)
        self.edge_list.setMaximumHeight(110)
        self.edge_list.setMouseTracking(True)
        self.edge_list.currentItemChanged.connect(self._highlight_edge_item)
        self.edge_list.itemClicked.connect(self._highlight_edge_item)
        self.edge_list.itemEntered.connect(self._highlight_edge_item)
        lay.addWidget(self.edge_list)

        btn_row = QHBoxLayout()
        self.reverse_btn = QPushButton(self)
        self.reverse_btn.clicked.connect(self._reverse_direction)
        self.clear_btn = QPushButton(self)
        self.clear_btn.clicked.connect(self._clear_edges)
        btn_row.addWidget(self.reverse_btn)
        btn_row.addWidget(self.clear_btn)
        lay.addLayout(btn_row)

        face_row = QHBoxLayout()
        self.face_label = QLabel(self)
        self.face_combo = QComboBox(self)
        self.face_combo.currentIndexChanged.connect(self._on_face_changed)
        self.face_combo.highlighted.connect(self._highlight_face_index)
        face_row.addWidget(self.face_label)
        face_row.addWidget(self.face_combo, 1)
        lay.addLayout(face_row)

        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)

        self.set_language("zh")

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import base_ui_language

        self._language = base_ui_language(language)
        zh = self._language == "zh"
        self.setTitle(
            "导引曲线与支撑面 (NX Guiding Curves)"
            if zh
            else "Guiding Curves & Support Face (NX)"
        )
        self.auto_btn.setText(
            "⚡ 自动识别导引曲线与支撑面"
            if zh
            else "⚡ Auto-detect Guide Curve & Support Face"
        )
        self.hint_label.setText(
            "NX Guiding Curves：选定一条或多条相连导引边，并指定相邻支撑面以驱动五轴曲面法向（无邻面时自动退回固定 +Z）。"
            if zh
            else "NX Guiding Curves: select connected guide edge(s) and an adjacent support face for 5-axis surface-normal orientation (falls back to fixed +Z if none)."
        )
        self.edge_list_label.setText(
            "已选导引边（点击高亮 3D 预览）:"
            if zh
            else "Selected guide edges (click to highlight in 3D):"
        )
        self.reverse_btn.setText("⇄ 反转方向" if zh else "⇄ Reverse direction")
        self.clear_btn.setText("✕ 清空曲线" if zh else "✕ Clear curves")
        self.face_label.setText("支撑参考面:" if zh else "Support face:")
        self._rebuild_edge_list_ui()
        self._rebuild_face_combo_ui()
        self._update_status_label()

    def set_model(self, model: Any | None, *, auto_populate: bool = False) -> None:
        self._model = model
        self._updating = True
        self._edge_ids = []
        self._reversed_flags = []
        self._support_face_id = None
        self._normal_mode = "adjacent_face"
        self._rebuild_edge_list_ui()
        self._rebuild_face_combo_ui()
        self._update_status_label()
        self._updating = False
        if auto_populate and model is not None:
            self.auto_detect_and_apply(highlight=False)

    def auto_detect_and_apply(self, *, highlight: bool = True) -> dict[str, Any] | None:
        if self._model is None:
            self._update_status_label(empty_model=True)
            return None
        detected = detect_curve_geometry(self._model)
        if detected is None:
            zh = self._language == "zh"
            self.status_label.setText(
                "当前模型未找到可用导引边，请检查 STEP 几何。"
                if zh
                else "No valid guide edge found in the current STEP model."
            )
            return None
        self._updating = True
        self._edge_ids = list(detected["edge_ids"])
        self._reversed_flags = list(detected["reversed_flags"])
        self._support_face_id = detected["support_face_id"]
        self._normal_mode = str(detected["normal_mode"])
        self._rebuild_edge_list_ui()
        self._rebuild_face_combo_ui()
        self._update_status_label()
        self._updating = False
        payload = self.current_selection()
        self._on_selection_changed(payload)
        if highlight:
            self._highlight(
                self._edge_ids,
                [self._support_face_id] if self._support_face_id else [],
            )
        return detected

    def sync_from_selection(
        self,
        edge_ids: Sequence[str],
        reversed_flags: Sequence[bool] | None = None,
        *,
        normal_mode: str = "adjacent_face",
        normal_face_id: str | None = None,
    ) -> None:
        """Update widget visuals from CurvePage / controller state without emitting loops."""
        edges = [str(eid).strip() for eid in edge_ids if str(eid).strip()]
        flags = (
            [bool(f) for f in reversed_flags]
            if reversed_flags is not None and len(reversed_flags) == len(edges)
            else [False for _ in edges]
        )
        self._updating = True
        self._edge_ids = edges
        self._reversed_flags = flags
        self._normal_mode = str(normal_mode or "adjacent_face")
        self._support_face_id = (str(normal_face_id).strip() or None) if normal_face_id else None
        self._rebuild_edge_list_ui()
        self._rebuild_face_combo_ui()
        self._update_status_label()
        self._updating = False

    def apply_viewer_edges(self, edge_ids: Sequence[str]) -> None:
        """Accept newly picked 3D edges, auto-match best support face, and emit."""
        edges = [str(eid).strip() for eid in edge_ids if str(eid).strip()]
        old_flags = dict(zip(self._edge_ids, self._reversed_flags, strict=False))
        flags = [old_flags.get(eid, False) for eid in edges]
        best_face = best_support_face_for_edges(self._model, edges)
        self._updating = True
        self._edge_ids = edges
        self._reversed_flags = flags
        if best_face is not None:
            self._support_face_id = best_face.face_id
            self._normal_mode = "adjacent_face"
        else:
            self._support_face_id = None
            self._normal_mode = "specified"
        self._rebuild_edge_list_ui()
        self._rebuild_face_combo_ui()
        self._update_status_label()
        self._updating = False
        self._on_selection_changed(self.current_selection())

    def apply_viewer_face(self, face_id: str) -> None:
        """Accept a 3D picked support face and emit."""
        fid = str(face_id).strip()
        if not fid:
            return
        self._updating = True
        self._support_face_id = fid
        self._normal_mode = "adjacent_face"
        self._rebuild_face_combo_ui()
        self._update_status_label()
        self._updating = False
        self._on_selection_changed(self.current_selection())

    def current_selection(self) -> dict[str, Any]:
        has_face = self._normal_mode == "adjacent_face" and bool(self._support_face_id)
        return {
            "edge_ids": list(self._edge_ids),
            "reversed_flags": list(self._reversed_flags),
            "support_face_id": self._support_face_id if has_face else None,
            "normal_mode": "adjacent_face" if has_face else "specified",
            "normal_source": "surface_normal" if has_face else "fixed_z",
            "specified_normal": [0.0, 0.0, 1.0],
        }

    def _highlight(self, edge_ids: list[str], face_ids: list[str]) -> None:
        if self._on_highlight_geometry is not None:
            self._on_highlight_geometry(edge_ids, face_ids)

    def _highlight_edge_item(
        self, item: QListWidgetItem | None, _prev: QListWidgetItem | None = None
    ) -> None:
        if self._updating or item is None:
            return
        eid = item.data(Qt.UserRole)
        if eid:
            self._highlight(
                [str(eid)],
                [self._support_face_id] if self._support_face_id else [],
            )

    def _highlight_face_index(self, index: int) -> None:
        if self._updating or index < 0:
            return
        fid = self.face_combo.itemData(index)
        self._highlight(list(self._edge_ids), [str(fid)] if fid else [])

    def _on_face_changed(self, index: int) -> None:
        if self._updating or index < 0:
            return
        fid = self.face_combo.itemData(index)
        if fid:
            self._support_face_id = str(fid)
            self._normal_mode = "adjacent_face"
        else:
            self._support_face_id = None
            self._normal_mode = "specified"
        self._update_status_label()
        self._highlight(list(self._edge_ids), [self._support_face_id] if self._support_face_id else [])
        self._on_selection_changed(self.current_selection())

    def _reverse_direction(self) -> None:
        if not self._edge_ids:
            return
        row = self.edge_list.currentRow()
        if 0 <= row < len(self._reversed_flags):
            self._reversed_flags[row] = not self._reversed_flags[row]
        else:
            self._reversed_flags = [not flag for flag in self._reversed_flags]
        self._updating = True
        self._rebuild_edge_list_ui()
        if 0 <= row < self.edge_list.count():
            self.edge_list.setCurrentRow(row)
        self._update_status_label()
        self._updating = False
        self._on_selection_changed(self.current_selection())

    def _clear_edges(self) -> None:
        if not self._edge_ids and self._support_face_id is None:
            return
        self._updating = True
        self._edge_ids = []
        self._reversed_flags = []
        self._support_face_id = None
        self._normal_mode = "adjacent_face"
        self._rebuild_edge_list_ui()
        self._rebuild_face_combo_ui()
        self._update_status_label()
        self._updating = False
        self._highlight([], [])
        self._on_selection_changed(self.current_selection())

    def _rebuild_edge_list_ui(self) -> None:
        zh = self._language == "zh"
        self.edge_list.clear()
        edge_map = (
            getattr(self._model, "edge_map", None)
            or {e.edge_id: e for e in getattr(self._model, "edges", ())}
            if self._model is not None
            else {}
        )
        for idx, (eid, rev) in enumerate(zip(self._edge_ids, self._reversed_flags, strict=False), start=1):
            edge = edge_map.get(eid)
            dir_text = ("← 反向" if rev else "→ 正向") if zh else ("← Rev" if rev else "→ Fwd")
            if edge is not None:
                length = _edge_length(edge)
                ctype = str(getattr(edge, "curve_type", "edge"))
                label = f"{idx}. {eid}  [{ctype}, {length:.1f} mm]  {dir_text}"
            else:
                label = f"{idx}. {eid}  {dir_text}"
            item = QListWidgetItem(label)
            item.setData(Qt.UserRole, eid)
            self.edge_list.addItem(item)
        has_edges = bool(self._edge_ids)
        self.reverse_btn.setEnabled(has_edges)
        self.clear_btn.setEnabled(has_edges)

    def _rebuild_face_combo_ui(self) -> None:
        zh = self._language == "zh"
        prev_block = self.face_combo.blockSignals(True)
        self.face_combo.clear()

        face_map = (
            getattr(self._model, "face_map", None)
            or {f.face_id: f for f in getattr(self._model, "faces", ())}
            if self._model is not None
            else {}
        )
        edge_map = (
            getattr(self._model, "edge_map", None)
            or {e.edge_id: e for e in getattr(self._model, "edges", ())}
            if self._model is not None
            else {}
        )

        # Prioritize faces adjacent to all selected guide edges, then same-body faces.
        common_adj: set[str] = set()
        body_ids: set[str] = set()
        if self._edge_ids:
            sets: list[set[str]] = []
            for eid in self._edge_ids:
                edge = edge_map.get(eid)
                if edge is not None:
                    if getattr(edge, "body_id", None):
                        body_ids.add(edge.body_id)
                    sets.append({fid for fid in getattr(edge, "face_ids", ()) if fid in face_map})
            if sets:
                common_adj = set.intersection(*sets)

        adj_faces = sorted(
            (face_map[fid] for fid in common_adj),
            key=_face_rank_key,
            reverse=True,
        )
        added: set[str] = set()
        for f in adj_faces:
            tag = "邻面" if zh else "Adjacent"
            self.face_combo.addItem(
                f"{tag} {f.face_id} ({f.surface_type}, {f.area:.0f} mm²)",
                f.face_id,
            )
            added.add(f.face_id)

        other_faces = [
            f
            for f in face_map.values()
            if f.face_id not in added and (not body_ids or getattr(f, "body_id", None) in body_ids)
        ]
        other_faces.sort(key=_face_rank_key, reverse=True)
        for f in other_faces[:24]:
            self.face_combo.addItem(
                f"{f.face_id} ({f.surface_type}, {f.area:.0f} mm²)",
                f.face_id,
            )
            added.add(f.face_id)

        if self._support_face_id and self._support_face_id not in added:
            self.face_combo.insertItem(0, self._support_face_id, self._support_face_id)

        self.face_combo.addItem(
            "无支撑面（固定 +Z 法向）" if zh else "No support face (Fixed +Z normal)",
            "",
        )

        target_data = self._support_face_id if (self._normal_mode == "adjacent_face" and self._support_face_id) else ""
        idx = self.face_combo.findData(target_data)
        self.face_combo.setCurrentIndex(idx if idx >= 0 else self.face_combo.count() - 1)
        self.face_combo.blockSignals(prev_block)

    def _update_status_label(self, *, empty_model: bool = False) -> None:
        zh = self._language == "zh"
        if empty_model or self._model is None:
            self.status_label.setText(
                "导入 STEP 模型后，点击上方【自动识别】或直接在 3D 视图点选导引边。"
                if zh
                else "Load a STEP model, then click Auto-detect or pick guide edges in the 3D view."
            )
            return
        if not self._edge_ids:
            self.status_label.setText(
                "尚未选定导引曲线：点击【⚡ 自动识别导引曲线与支撑面】或在 3D 视图中点选边。"
                if zh
                else "No guide curve selected: click Auto-detect or pick edges in the 3D view."
            )
            return
        count = len(self._edge_ids)
        if self._normal_mode == "adjacent_face" and self._support_face_id:
            self.status_label.setText(
                f"✓ 已选定 {count} 条导引边 + 支撑面 {self._support_face_id}（曲面法向）"
                if zh
                else f"✓ Selected {count} guide edge(s) + support face {self._support_face_id} (surface normal)"
            )
        else:
            self.status_label.setText(
                f"✓ 已选定 {count} 条导引边（固定 +Z 法向）"
                if zh
                else f"✓ Selected {count} guide edge(s) (fixed +Z normal)"
            )


def _write_curve_controls(page: Any, payload: dict[str, Any]) -> list[str]:
    edges = payload.get("edge_ids") or []
    flags = payload.get("reversed_flags") or []
    normal_mode = str(payload.get("normal_mode") or "adjacent_face")
    support_face_id = payload.get("support_face_id") or ""
    if (
        edges
        and getattr(page.controller, "cad_model", None) is not None
        and not page.controller.operations
        and hasattr(page, "_create")
    ):
        page._create()
    page.edge_ids_edit.setText(",".join(edges))
    page.reverse_flags_edit.setText(",".join("1" if f else "0" for f in flags))
    mode_idx = page.normal_mode_combo.findData(normal_mode)
    if mode_idx >= 0:
        page.normal_mode_combo.setCurrentIndex(mode_idx)
    page.normal_face_edit.setText(str(support_face_id))
    if normal_mode == "specified":
        normal = payload.get("specified_normal") or [0.0, 0.0, 1.0]
        page.specified_normal_edit.setText(",".join(f"{float(v):g}" for v in normal))
    return edges


def attach_curve_picker(page: Any) -> CurveGeometryPickerWidget:
    """Attach CurveGeometryPickerWidget to CurvePage (never call on FreeformPage)."""

    def _on_selection_changed(payload: dict[str, Any]) -> None:
        if getattr(page, "_syncing_curve_picker", False):
            return
        page._syncing_curve_picker = True
        try:
            edges = _write_curve_controls(page, payload)
            if (
                edges
                and getattr(page.controller, "cad_model", None) is not None
                and getattr(page, "apply_button", None) is not None
                and page.apply_button.isEnabled()
                and hasattr(page, "_apply")
            ):
                page._apply()
        finally:
            page._syncing_curve_picker = False

    def _highlight_in_viewer(edge_ids: list[str], face_ids: list[str]) -> None:
        viewer = getattr(page, "viewer", None)
        if viewer is None or not hasattr(viewer, "set_selection"):
            return
        prev_sync = getattr(page, "_syncing_curve_picker", False)
        page._syncing_curve_picker = True
        try:
            viewer.set_selection(body_ids=[], face_ids=face_ids, edge_ids=edge_ids, vertex_ids=[])
        finally:
            page._syncing_curve_picker = prev_sync

    picker = CurveGeometryPickerWidget(
        page,
        on_selection_changed=_on_selection_changed,
        on_highlight_geometry=_highlight_in_viewer,
    )
    editor = page.editor_scroll.widget()
    if editor is not None and editor.layout() is not None:
        editor.layout().insertWidget(2, picker)
    model = getattr(page.controller, "cad_model", None)
    if model is not None:
        picker.set_model(model, auto_populate=False)
    return picker


__all__ = [
    "CurveGeometryPickerWidget",
    "attach_curve_picker",
    "best_support_face_for_edges",
    "detect_curve_geometry",
]
