"""Lightweight interactive 3D placement viewport & exact transform helpers for Step 3."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from PyQt5.QtCore import QPoint, QPointF, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPen, QPolygonF
from PyQt5.QtWidgets import (
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..manufacturing.coordinates import LocalAdjustment, RigidTransform
from ..manufacturing.preset_catalog import machine_summary_tuple


def _as_mat4(tf: Any) -> np.ndarray:
    if isinstance(tf, RigidTransform):
        return np.asarray(tf.matrix, dtype=np.float64).copy()
    arr = np.asarray(tf, dtype=np.float64)
    if arr.shape != (4, 4):
        raise ValueError(f"Expected 4x4 transform matrix, got shape {arr.shape}")
    return arr.copy()


def _to_matrix4(mat: np.ndarray) -> tuple[
    tuple[float, float, float, float],
    tuple[float, float, float, float],
    tuple[float, float, float, float],
    tuple[float, float, float, float],
]:
    return (
        (float(mat[0, 0]), float(mat[0, 1]), float(mat[0, 2]), float(mat[0, 3])),
        (float(mat[1, 0]), float(mat[1, 1]), float(mat[1, 2]), float(mat[1, 3])),
        (float(mat[2, 0]), float(mat[2, 1]), float(mat[2, 2]), float(mat[2, 3])),
        (float(mat[3, 0]), float(mat[3, 1]), float(mat[3, 2]), float(mat[3, 3])),
    )


def _from_mat4(mat: np.ndarray, template: Any) -> Any:
    if isinstance(template, RigidTransform):
        return RigidTransform(
            _to_matrix4(mat),
            source_frame=template.source_frame,
            target_frame=template.target_frame,
        )
    return mat.copy()


def _rotation_matrix_aligning(
    src: Sequence[float] | np.ndarray,
    dst: Sequence[float] | np.ndarray,
) -> np.ndarray:
    a = np.asarray(src, dtype=np.float64)
    b = np.asarray(dst, dtype=np.float64)
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na <= 1.0e-12 or nb <= 1.0e-12:
        raise ValueError("Direction vector must be non-zero")
    u, v = a / na, b / nb
    dot = float(np.clip(np.dot(u, v), -1.0, 1.0))
    if dot > 1.0 - 1.0e-12:
        return np.eye(3, dtype=np.float64)
    if dot < -1.0 + 1.0e-12:
        ref = np.array([1.0, 0.0, 0.0]) if abs(u[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
        axis = np.cross(u, ref)
        axis /= float(np.linalg.norm(axis))
        x, y, z = float(axis[0]), float(axis[1]), float(axis[2])
        return np.array(
            [
                [2.0 * x * x - 1.0, 2.0 * x * y, 2.0 * x * z],
                [2.0 * x * y, 2.0 * y * y - 1.0, 2.0 * y * z],
                [2.0 * x * z, 2.0 * y * z, 2.0 * z * z - 1.0],
            ],
            dtype=np.float64,
        )
    cross = np.cross(u, v)
    skew = np.array(
        [[0.0, -cross[2], cross[1]], [cross[2], 0.0, -cross[0]], [-cross[1], cross[0], 0.0]],
        dtype=np.float64,
    )
    return np.eye(3, dtype=np.float64) + skew + (skew @ skew) / (1.0 + dot)


def _unpack_bounds_xy(bounds_xy: Sequence[Any]) -> tuple[float, float, float, float]:
    if len(bounds_xy) == 2 and hasattr(bounds_xy[0], "__len__"):
        lo, hi = bounds_xy[0], bounds_xy[1]
        return float(lo[0]), float(hi[0]), float(lo[1]), float(hi[1])
    if len(bounds_xy) == 4:
        return float(bounds_xy[0]), float(bounds_xy[1]), float(bounds_xy[2]), float(bounds_xy[3])
    raise ValueError("bounds_xy must be (min_x, max_x, min_y, max_y) or ((min_x, min_y), (max_x, max_y))")


def compute_drop_to_bed_transform(bounds_min_z: float, current_tf: Any) -> Any:
    """Shift *current_tf* along world Z so ``bounds_min_z`` lands at ``Z = 0``."""
    mat = _as_mat4(current_tf)
    mat[2, 3] -= float(bounds_min_z)
    return _from_mat4(mat, current_tf)


def compute_center_xy_transform(bounds_xy: Sequence[Any], current_tf: Any) -> Any:
    """Shift *current_tf* in world XY so the bounding-box center lands at ``(0, 0)``."""
    min_x, max_x, min_y, max_y = _unpack_bounds_xy(bounds_xy)
    mat = _as_mat4(current_tf)
    mat[0, 3] -= 0.5 * (min_x + max_x)
    mat[1, 3] -= 0.5 * (min_y + max_y)
    return _from_mat4(mat, current_tf)


def compute_lay_on_face_transform(
    face_normal: Sequence[float],
    face_point: Sequence[float],
    current_tf: Any,
) -> Any:
    """Rotate *current_tf* so *face_normal* aligns to ``(0, 0, -1)`` and drop *face_point* to ``Z = 0``."""
    mat = _as_mat4(current_tf)
    r_cur, t_cur = mat[:3, :3], mat[:3, 3]
    n_world = r_cur @ np.asarray(face_normal, dtype=np.float64)
    p_world = r_cur @ np.asarray(face_point, dtype=np.float64) + t_cur
    r_align = _rotation_matrix_aligning(n_world, (0.0, 0.0, -1.0))
    r_new = r_align @ r_cur
    t_new = r_align @ t_cur
    t_new[2] -= float((r_align @ p_world)[2])
    out = np.eye(4, dtype=np.float64)
    out[:3, :3] = r_new
    out[:3, 3] = t_new
    return _from_mat4(out, current_tf)


def compute_align_rotary_axis_transform(
    axis_origin: Sequence[float],
    axis_dir: Sequence[float],
    current_tf: Any,
) -> Any:
    """Rotate *current_tf* so *axis_dir* aligns to ``(0, 0, +1)`` passing through ``(0, 0, z)``."""
    mat = _as_mat4(current_tf)
    r_cur, t_cur = mat[:3, :3], mat[:3, 3]
    d_world = r_cur @ np.asarray(axis_dir, dtype=np.float64)
    o_world = r_cur @ np.asarray(axis_origin, dtype=np.float64) + t_cur
    r_align = _rotation_matrix_aligning(d_world, (0.0, 0.0, 1.0))
    r_new = r_align @ r_cur
    t_new = r_align @ t_cur
    o_rot = r_align @ o_world
    t_new[0] -= float(o_rot[0])
    t_new[1] -= float(o_rot[1])
    out = np.eye(4, dtype=np.float64)
    out[:3, :3] = r_new
    out[:3, 3] = t_new
    return _from_mat4(out, current_tf)


def offset_and_euler_deg_to_matrix(
    offset_xyz: Sequence[float],
    rot_deg_xyz: Sequence[float],
) -> np.ndarray:
    """Build 4x4 homogeneous transform matching ``LocalAdjustment.from_euler_xyz``."""
    rot_rad = tuple(math.radians(float(a)) for a in rot_deg_xyz)
    adj = LocalAdjustment.from_euler_xyz(offset_xyz, rot_rad)
    return np.asarray(adj.to_transform().matrix, dtype=np.float64)


def matrix_to_offset_and_euler_deg(
    mat: Any,
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Extract ``(offset_xyz_mm, rot_deg_xyz)`` from a 4x4 rigid transform."""
    arr = _as_mat4(mat)
    rt = RigidTransform(_to_matrix4(arr))
    tx, ty, tz = float(arr[0, 3]), float(arr[1, 3]), float(arr[2, 3])
    rot3 = tuple(tuple(float(rt.matrix[r][c]) for c in range(3)) for r in range(3))
    adj = LocalAdjustment.from_euler_xyz((tx, ty, tz), _euler_xyz_from_rot3(rot3))
    rx, ry, rz = (math.degrees(v) for v in adj.euler_xyz_rad)
    return (tx, ty, tz), (rx, ry, rz)


def _euler_xyz_from_rot3(rot: Sequence[Sequence[float]]) -> tuple[float, float, float]:
    y_angle = math.asin(max(-1.0, min(1.0, float(rot[0][2]))))
    if abs(math.cos(y_angle)) > 1.0e-10:
        x_angle = math.atan2(-float(rot[1][2]), float(rot[2][2]))
        z_angle = math.atan2(-float(rot[0][1]), float(rot[0][0]))
    elif y_angle > 0.0:
        x_angle = math.atan2(float(rot[1][0]), float(rot[1][1]))
        z_angle = 0.0
    else:
        x_angle = -math.atan2(float(rot[1][0]), float(rot[1][1]))
        z_angle = 0.0
    return (x_angle, y_angle, z_angle)


def _model_bbox_corners(model: Any) -> np.ndarray:
    bb = getattr(model, "bounds", None)
    if bb is None:
        return np.zeros((0, 3), dtype=np.float64)
    lo, hi = bb.minimum, bb.maximum
    return np.array(
        [[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])],
        dtype=np.float64,
    )


def _extract_model_vertices(model: Any, max_points: int = 800) -> np.ndarray:
    pts: list[tuple[float, float, float]] = []
    for face in getattr(model, "faces", ()):
        c = getattr(face, "centroid", None)
        if c is not None and len(c) == 3:
            pts.append((float(c[0]), float(c[1]), float(c[2])))
    if not pts:
        return _model_bbox_corners(model)
    arr = np.asarray(pts, dtype=np.float64)
    if len(arr) > max_points:
        step = max(1, len(arr) // max_points)
        arr = arr[::step]
    return np.vstack((arr, _model_bbox_corners(model))) if _model_bbox_corners(model).size else arr


def transform_bounds_summary(
    model: Any,
    mat: np.ndarray,
) -> tuple[float, float, float, float, float, float] | None:
    """Return transformed ``(min_x, max_x, min_y, max_y, min_z, max_z)`` or None."""
    if model is None:
        return None
    pts = _extract_model_vertices(model)
    if pts.size == 0:
        return None
    world = (mat[:3, :3] @ pts.T).T + mat[:3, 3]
    return (
        float(world[:, 0].min()),
        float(world[:, 0].max()),
        float(world[:, 1].min()),
        float(world[:, 1].max()),
        float(world[:, 2].min()),
        float(world[:, 2].max()),
    )


_BOX_EDGES: tuple[tuple[int, int], ...] = (
    (0, 1), (0, 2), (0, 4), (1, 3), (1, 5), (2, 3),
    (2, 6), (3, 7), (4, 5), (4, 6), (5, 7), (6, 7),
)


class Step3PlacementViewport(QWidget):
    """Headless-safe interactive 3D build-plate placement canvas using QPainter projection."""

    facePicked = pyqtSignal(str, object, object)
    axisPicked = pyqtSignal(str, object, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(360, 320)
        self.setMouseTracking(True)
        self._language = "zh"
        self._model: Any | None = None
        self._machine: Any | None = None
        self._transform = np.eye(4, dtype=np.float64)
        self._yaw = math.radians(38.0)
        self._pitch = math.radians(26.0)
        self._zoom = 1.65
        self._drag_pos: QPoint | None = None
        self._pick_mode = ""  # "" | "lay_on_face" | "align_axis"
        self._last_screen_faces: list[tuple[QPointF, Any, str]] = []

    def set_language(self, language: str) -> None:
        self._language = "en" if language == "en" else "zh"
        self.update()

    def set_pick_mode(self, mode: str) -> None:
        self._pick_mode = mode
        self.setCursor(Qt.CrossCursor if mode else Qt.OpenHandCursor)
        self.update()

    def set_scene(
        self,
        *,
        model: Any | None,
        machine_profile: Any | None,
        transform: np.ndarray,
    ) -> None:
        self._model = model
        self._machine = machine_profile
        self._transform = np.asarray(transform, dtype=np.float64).copy()
        self.update()

    def _machine_dims(self) -> tuple[float, float, float, float]:
        if self._machine is None:
            return 220.0, 220.0, 220.0, 180.0
        _arch, tx, ty, tz, diam, _tlo, _thi, _vel = machine_summary_tuple(self._machine)
        return float(tx), float(ty), float(tz), float(diam)

    def _project(self, pt: np.ndarray | Sequence[float]) -> QPointF:
        x, y, z = float(pt[0]), float(pt[1]), float(pt[2]) - 50.0
        cy, sy = math.cos(self._yaw), math.sin(self._yaw)
        cp, sp = math.cos(self._pitch), math.sin(self._pitch)
        xr = cy * x - sy * y
        yr = sy * x + cy * y
        zp = cp * z - sp * yr
        scale = min(self.width(), self.height()) * self._zoom / max(self._machine_dims()[3] * 1.4, 180.0)
        return QPointF(self.width() * 0.5 + xr * scale, self.height() * 0.56 - zp * scale)

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#F5F7FA"))
        tx, ty, tz, diam = self._machine_dims()
        self._draw_build_volume(painter, tx, ty, tz)
        self._draw_build_plate(painter, diam * 0.5)
        self._draw_axes(painter, diam * 0.55)
        self._last_screen_faces = []
        if self._model is not None:
            self._draw_model(painter)
        self._draw_overlay_label(painter)

    def _draw_build_volume(self, painter: QPainter, tx: float, ty: float, tz: float) -> None:
        hx, hy = tx * 0.5, ty * 0.5
        corners = [
            (x, y, z)
            for x in (-hx, hx)
            for y in (-hy, hy)
            for z in (0.0, tz)
        ]
        painter.setPen(QPen(QColor("#B9C4D0"), 1.0, Qt.DashLine))
        for i, j in _BOX_EDGES:
            painter.drawLine(self._project(corners[i]), self._project(corners[j]))

    def _draw_build_plate(self, painter: QPainter, radius: float) -> None:
        pts = [
            self._project((radius * math.cos(a), radius * math.sin(a), 0.0))
            for a in (i * 2.0 * math.pi / 48.0 for i in range(48))
        ]
        painter.setPen(QPen(QColor("#5C7080"), 1.4))
        painter.setBrush(QColor(28, 115, 131, 38))
        painter.drawPolygon(QPolygonF(pts))

    def _draw_axes(self, painter: QPainter, span: float) -> None:
        origin = self._project((0.0, 0.0, 0.0))
        axes = (
            ((span, 0.0, 0.0), "#C84B31", "X / A"),
            ((0.0, span, 0.0), "#2E8540", "Y"),
            ((0.0, 0.0, span), "#1C7383", "Z / C"),
        )
        for vec, color, label in axes:
            end = self._project(vec)
            painter.setPen(QPen(QColor(color), 1.8))
            painter.drawLine(origin, end)
            painter.drawText(end + QPointF(4.0, 4.0), label)

    def _draw_model(self, painter: QPainter) -> None:
        corners = _model_bbox_corners(self._model)
        if corners.size:
            wc = (self._transform[:3, :3] @ corners.T).T + self._transform[:3, 3]
            painter.setPen(QPen(QColor("#145562"), 1.6))
            for i, j in _BOX_EDGES:
                painter.drawLine(self._project(wc[i]), self._project(wc[j]))
        for face in getattr(self._model, "faces", ()):
            c = getattr(face, "centroid", None)
            if c is None or len(c) != 3:
                continue
            wp = self._transform[:3, :3] @ np.asarray(c, dtype=np.float64) + self._transform[:3, 3]
            sp = self._project(wp)
            stype = str(getattr(face, "surface_type", "")).lower()
            is_match = (
                (self._pick_mode == "lay_on_face" and stype == "plane")
                or (self._pick_mode == "align_axis" and stype in {"cylinder", "cone"})
            )
            if is_match:
                painter.setPen(QPen(QColor("#D97706"), 1.5))
                painter.setBrush(QColor(245, 158, 11, 180))
                painter.drawEllipse(sp, 5.0, 5.0)
                self._last_screen_faces.append((sp, face, stype))
            else:
                painter.setPen(QPen(QColor(28, 115, 131, 120), 1.0))
                painter.setBrush(QColor(28, 115, 131, 60))
                painter.drawEllipse(sp, 2.5, 2.5)

    def _draw_overlay_label(self, painter: QPainter) -> None:
        is_en = self._language == "en"
        if self._pick_mode == "lay_on_face":
            msg = "Pick a highlighted plane marker to lay flat on Z=0" if is_en else "点击高亮平面标记点以贴平热床 Z=0"
        elif self._pick_mode == "align_axis":
            msg = "Pick a highlighted cylinder/cone marker to align with C axis" if is_en else "点击高亮圆柱/圆锥标记点以对齐回转轴"
        else:
            msg = "Drag: orbit · Scroll: zoom" if is_en else "拖拽旋转视角 · 滚轮缩放"
        painter.setPen(QColor("#2A3138"))
        painter.drawText(10, 18, msg)

    def mousePressEvent(self, event: Any) -> None:
        if self._pick_mode and event.button() == Qt.LeftButton:
            self._handle_pick(event.pos())
            return
        self._drag_pos = event.pos()

    def mouseMoveEvent(self, event: Any) -> None:
        if self._drag_pos is None or self._pick_mode:
            return
        delta = event.pos() - self._drag_pos
        self._drag_pos = event.pos()
        self._yaw += delta.x() * 0.012
        self._pitch = max(-1.3, min(1.3, self._pitch + delta.y() * 0.012))
        self.update()

    def mouseReleaseEvent(self, _event: Any) -> None:
        self._drag_pos = None

    def wheelEvent(self, event: Any) -> None:
        step = 1.12 if event.angleDelta().y() > 0 else (1.0 / 1.12)
        self._zoom = max(0.5, min(6.0, self._zoom * step))
        self.update()

    def _handle_pick(self, pos: QPoint) -> None:
        if not self._last_screen_faces:
            return
        best = min(
            self._last_screen_faces,
            key=lambda item: math.hypot(item[0].x() - pos.x(), item[0].y() - pos.y()),
        )
        sp, face, _stype = best
        if math.hypot(sp.x() - pos.x(), sp.y() - pos.y()) > 28.0:
            return
        fid = str(getattr(face, "face_id", ""))
        centroid = tuple(float(v) for v in getattr(face, "centroid", (0.0, 0.0, 0.0)))
        if self._pick_mode == "lay_on_face":
            normal = tuple(float(v) for v in getattr(face, "normal", (0.0, 0.0, -1.0)))
            self.set_pick_mode("")
            self.facePicked.emit(fid, normal, centroid)
        elif self._pick_mode == "align_axis":
            raw_dir = getattr(face, "axis_direction", None)
            if raw_dir is None:
                raw_dir = getattr(face, "normal", None)
            if raw_dir is None:
                axis_dir = (0.0, 0.0, 1.0)
            else:
                axis_dir = (float(raw_dir[0]), float(raw_dir[1]), float(raw_dir[2]))
            self.set_pick_mode("")
            self.axisPicked.emit(fid, centroid, axis_dir)


def _spin(lo: float, hi: float, step: float, val: float) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(lo, hi)
    box.setSingleStep(step)
    box.setDecimals(2)
    box.setValue(val)
    return box


def _xyz_row(a: QDoubleSpinBox, b: QDoubleSpinBox, c: QDoubleSpinBox) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    for box in (a, b, c):
        lay.addWidget(box)
    return w


def _build_flip_row(page: Any, card: QGroupBox) -> QHBoxLayout:
    flip_row = QHBoxLayout()
    page._flip_buttons = []
    for axis, delta in (("Rx", -90.0), ("Rx", 90.0), ("Ry", -90.0), ("Ry", 90.0), ("Rz", -90.0), ("Rz", 90.0)):
        btn = QPushButton(f"{axis}{'+' if delta > 0 else ''}{int(delta)}°", card)
        btn.clicked.connect(lambda _c=False, a=axis, d=delta: page._nudge_rotation(a, d))
        flip_row.addWidget(btn)
        page._flip_buttons.append(btn)
    return flip_row


def build_step3_placement_ui(page: Any, on_open_advanced_3d_cs: Any, on_apply_and_next: Any) -> None:
    """Populate *page* (`Step3CoordinatesPage`) with 6-DOF controls, quick actions, and 3D viewport."""
    outer = QHBoxLayout(page)
    outer.setContentsMargins(12, 10, 12, 10)
    outer.setSpacing(12)

    card = QGroupBox("3. 坐标系与转台装夹", page)
    card.setMinimumWidth(410)
    card.setMaximumWidth(500)
    lay = QVBoxLayout(card)
    page.card = card

    preset_row = QHBoxLayout()
    page.b_world = QPushButton("恢复 CAD 原点", card)
    page.b_center = QPushButton("XY 居中", card)
    page.drop_bed_btn = QPushButton("贴平热床 Z=0", card)
    for b in (page.b_world, page.b_center, page.drop_bed_btn):
        preset_row.addWidget(b)
    lay.addLayout(preset_row)

    pick_row = QHBoxLayout()
    page.lay_face_btn = QPushButton("点选底面贴平", card)
    page.align_axis_btn = QPushButton("点选回转面同轴", card)
    pick_row.addWidget(page.lay_face_btn)
    pick_row.addWidget(page.align_axis_btn)
    lay.addLayout(pick_row)

    form = QFormLayout()
    page.ox, page.oy, page.oz = _spin(-999, 999, 1.0, 0.0), _spin(-999, 999, 1.0, 0.0), _spin(-999, 999, 1.0, 0.0)
    page.dx, page.dy, page.dz = _spin(-500, 500, 1.0, 0.0), _spin(-500, 500, 1.0, 0.0), _spin(-500, 500, 1.0, 0.0)
    page.rx, page.ry, page.rz = _spin(-360, 360, 5.0, 0.0), _spin(-360, 360, 5.0, 0.0), _spin(-360, 360, 5.0, 0.0)
    page._lbl_origin = QLabel("模型基准原点 X/Y/Z (mm):", card)
    page._lbl_offset = QLabel("转台平移 Tx/Ty/Tz (mm):", card)
    page._lbl_rot = QLabel("转台旋转 Rx/Ry/Rz (°):", card)
    page._lbl_status = QLabel("坐标校验状态:", card)
    page.status_label = QLabel("", card)
    page.status_label.setWordWrap(True)
    form.addRow(page._lbl_origin, _xyz_row(page.ox, page.oy, page.oz))
    form.addRow(page._lbl_offset, _xyz_row(page.dx, page.dy, page.dz))
    form.addRow(page._lbl_rot, _xyz_row(page.rx, page.ry, page.rz))
    form.addRow(page._lbl_status, page.status_label)
    lay.addLayout(form)
    lay.addLayout(_build_flip_row(page, card))

    page.adv_btn = QPushButton("高级：在 3D 视图中拾取面/边定义坐标轴与查看机床装夹...", card)
    page.adv_btn.clicked.connect(on_open_advanced_3d_cs)
    page.apply_next_btn = QPushButton("应用坐标并下一步：4. 切片与打印参数 →", card)
    page.apply_next_btn.setObjectName("primaryButton")
    page.apply_next_btn.setMinimumHeight(36)
    page.apply_next_btn.clicked.connect(on_apply_and_next)
    lay.addWidget(page.adv_btn)
    lay.addWidget(page.apply_next_btn)
    lay.addStretch(1)

    page.placement_viewport = Step3PlacementViewport(page)
    outer.addWidget(card, 0)
    outer.addWidget(page.placement_viewport, 1)


def retranslate_step3_placement_ui(page: Any, is_en: bool) -> None:
    """Retranslate Step 3 controls and viewport cleanly."""
    page.card.setTitle("3. Coordinate System && Placement" if is_en else "3. 坐标系与转台装夹")
    page.b_world.setText("Reset CAD Origin" if is_en else "恢复 CAD 原点")
    page.b_center.setText("Center XY" if is_en else "XY 居中")
    page.drop_bed_btn.setText("Drop to Bed Z=0" if is_en else "贴平热床 Z=0")
    page.lay_face_btn.setText("Lay on Face" if is_en else "点选底面贴平")
    page.align_axis_btn.setText("Align Rotary Axis" if is_en else "点选回转面同轴")
    page._lbl_origin.setText("Model Origin X/Y/Z (mm):" if is_en else "模型基准原点 X/Y/Z (mm):")
    page._lbl_offset.setText("Placement Tx/Ty/Tz (mm):" if is_en else "转台平移 Tx/Ty/Tz (mm):")
    page._lbl_rot.setText("Rotation Rx/Ry/Rz (°):" if is_en else "转台旋转 Rx/Ry/Rz (°):")
    page._lbl_status.setText("Validation Status:" if is_en else "坐标校验状态:")
    page.adv_btn.setText(
        "Advanced: Pick Faces/Edges in 3D View && Inspect Machine Placement..."
        if is_en
        else "高级：在 3D 视图中拾取面/边定义坐标轴与查看机床装夹..."
    )
    page.apply_next_btn.setText(
        "Apply Coordinates && Next: 4. Slice && Parameters →"
        if is_en
        else "应用坐标并下一步：4. 切片与打印参数 →"
    )
    page.placement_viewport.set_language("en" if is_en else "zh")


__all__ = [
    "Step3PlacementViewport",
    "build_step3_placement_ui",
    "compute_align_rotary_axis_transform",
    "compute_center_xy_transform",
    "compute_drop_to_bed_transform",
    "compute_lay_on_face_transform",
    "matrix_to_offset_and_euler_deg",
    "offset_and_euler_deg_to_matrix",
    "retranslate_step3_placement_ui",
    "transform_bounds_summary",
]
