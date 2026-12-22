"""Dedicated pages for the simplified 5-step workflow (1 chevron = 1 clean page).

极简 5 步线性工作流专属界面（白底 Win2000 立体风格，一步一界面，零套娃冗余）：
1. `Step1ModelPage`：导入 STEP/STL + 零件体确认 + 右侧实时 3D 模型预览
2. `Step2HardwarePage`：机床 + 喷嘴（含总长）+ 耗材一页配齐，直写底层 ManufacturingSetup
3. `Step3CoordinatesPage`：一键底面居中 / 世界原点 + XYZ 与转台装夹微调，直写底层坐标系
4. `SlicingModeBar` + `ProcessSettingsDialog`：第 4 步切片策略切换栏与详细 FDM 工艺参数
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..mesh_loader import SUPPORTED_MESH_SUFFIXES
from ..postprocessing.process_gcode import ProcessGCodeSettings
from ..quick_slice import QuickSliceOptions, quick_slice_mesh
from ..workbenches import WORKBENCHES
from .glossary import install_glossary_tooltips
from .recommender import WORKBENCH_DISPLAY, WorkbenchRecommendation
from .setup_initializer import (
    apply_coordinate_values,
    apply_hardware_choices,
    model_bottom_center,
    real_setup_flags,
    sync_setup_to_all_workbenches,
)

_SAMPLES: tuple[tuple[str, str, str], ...] = (
    ("扇叶", "Fan Blade", "example/扇叶/风扇扇叶(1).STEP"),
    ("八叶叶轮", "8-Blade Impeller", "example/叶轮/叶轮.stp"),
    ("五轴弯管", "5-Axis Tube", "example/pipe2/弯管新.stp"),
)


def _split_bilingual_name(raw: str, language: str) -> str:
    """Split '中文 / English' profile names cleanly according to active UI language."""
    if " / " not in raw:
        return raw
    left, right = raw.split(" / ", 1)
    return right.strip() if str(language).lower().startswith("en") else left.strip()


def _dspin(lo: float, hi: float, step: float, val: float, decimals: int = 2) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(lo, hi)
    box.setSingleStep(step)
    box.setDecimals(decimals)
    box.setValue(val)
    return box


class Step1ModelPage(QWidget):
    """Step 1: Import CAD/Mesh on the left, live 3D model preview on the right.
    第 1 步：左侧导入模型并确认打印实体，右侧直接展示大画幅 3D 模型预览。
    """

    def __init__(
        self,
        parent: QWidget,
        *,
        viewer: QWidget,
        on_open_step: Callable[[], None],
        on_load_step_path: Callable[[str], None],
        on_next_step: Callable[[], None],
        root_dir: Path,
    ) -> None:
        super().__init__(parent)
        self._root_dir = root_dir
        self._language = "zh"
        self._last_model: Any | None = None
        self._last_rec: WorkbenchRecommendation | None = None
        self._sample_buttons: list[tuple[QPushButton, str, str]] = []
        self.viewer = viewer
        outer = QHBoxLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(12)
        outer.addWidget(self._build_left_column(on_open_step, on_load_step_path, on_next_step), 0)
        outer.addWidget(self.viewer, 1)

    def _build_left_column(
        self,
        on_open_step: Callable[[], None],
        on_load_step_path: Callable[[str], None],
        on_next_step: Callable[[], None],
    ) -> QWidget:
        panel = QFrame(self)
        panel.setFixedWidth(330)
        col = QVBoxLayout(panel)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)

        self.title_label = QLabel("1. 导入 3D 模型", panel)
        self.title_label.setStyleSheet("font-size:16px;font-weight:700;color:#145562;")
        col.addWidget(self.title_label)

        self.imp_box = QGroupBox("模型文件", panel)
        imp_lay = QVBoxLayout(self.imp_box)
        self.import_btn = QPushButton("导入 STEP 实体模型 (.step / .stp)...", self.imp_box)
        self.import_btn.setObjectName("primaryButton")
        self.import_btn.setMinimumHeight(34)
        self.import_btn.clicked.connect(on_open_step)
        self.mesh_btn = QPushButton("一键切三角网格 (.stl / .obj / .3mf)...", self.imp_box)
        self.mesh_btn.clicked.connect(self._run_quick_mesh_slice)
        imp_lay.addWidget(self.import_btn)
        imp_lay.addWidget(self.mesh_btn)

        self.sample_hint = QLabel("快速测试示例:", self.imp_box)
        self.sample_hint.setStyleSheet("color:#404040;font-size:12px;margin-top:2px;")
        imp_lay.addWidget(self.sample_hint)

        sample_row = QHBoxLayout()
        sample_row.setSpacing(6)
        for label_zh, label_en, rel in _SAMPLES:
            full = self._root_dir / rel
            btn = QPushButton(label_zh, self.imp_box)
            btn.setStyleSheet("padding: 4px 6px;")
            btn.setToolTip(rel)
            btn.setEnabled(full.is_file())
            btn.clicked.connect(lambda _c=False, p=str(full): on_load_step_path(p))
            sample_row.addWidget(btn)
            self._sample_buttons.append((btn, label_zh, label_en))
        imp_lay.addLayout(sample_row)
        col.addWidget(self.imp_box)

        self.info_box = QGroupBox("模型体检与打印实体", panel)
        info_lay = QVBoxLayout(self.info_box)
        self.summary_label = QLabel("请先导入 STEP 模型（右侧将实时显示 3D 预览）。", self.info_box)
        self.summary_label.setWordWrap(True)
        info_lay.addWidget(self.summary_label)
        self.body_list = QListWidget(self.info_box)
        self.body_list.setMaximumHeight(150)
        self.body_list.setMouseTracking(True)
        self.body_list.currentItemChanged.connect(self._highlight_selected_body)
        self.body_list.itemClicked.connect(self._highlight_selected_body)
        self.body_list.itemEntered.connect(self._highlight_selected_body)
        info_lay.addWidget(self.body_list)
        col.addWidget(self.info_box, 1)

        self.next_btn = QPushButton("下一步：2. 硬件与耗材 →", panel)
        self.next_btn.setObjectName("primaryButton")
        self.next_btn.setMinimumHeight(36)
        self.next_btn.setEnabled(False)
        self.next_btn.clicked.connect(on_next_step)
        col.addWidget(self.next_btn)
        return panel

    def set_language(self, language: str) -> None:
        self._language = "en" if str(language).lower().startswith("en") else "zh"
        is_en = self._language == "en"
        self.title_label.setText("1. Import 3D Model" if is_en else "1. 导入 3D 模型")
        self.imp_box.setTitle("Model Source" if is_en else "模型文件")
        self.import_btn.setText(
            "Import STEP Solid Model (.step / .stp)..." if is_en else "导入 STEP 实体模型 (.step / .stp)..."
        )
        self.mesh_btn.setText(
            "Quick-Slice Mesh (.stl / .obj / .3mf)..." if is_en else "一键切三角网格 (.stl / .obj / .3mf)..."
        )
        self.sample_hint.setText("Quick Samples:" if is_en else "快速测试示例:")
        for btn, zh, en in self._sample_buttons:
            btn.setText(en if is_en else zh)
        self.info_box.setTitle("Part Inspection" if is_en else "模型体检与打印实体")
        self.next_btn.setText("Next: 2. Hardware & Material →" if is_en else "下一步：2. 硬件与耗材 →")
        self.sync_model(self._last_model, self._last_rec, self._language)

    def sync_model(self, model: Any | None, rec: WorkbenchRecommendation | None, language: str = "zh") -> None:
        self._language = "en" if str(language).lower().startswith("en") else "zh"
        is_en = self._language == "en"
        self._last_model = model
        self._last_rec = rec
        self.body_list.clear()
        if model is None:
            self.summary_label.setText(
                "No model loaded yet. Click above to open a STEP file or sample."
                if is_en
                else "尚未导入模型。点击上方按钮打开 STEP 或示例模型。"
            )
            self.next_btn.setEnabled(False)
            return
        if hasattr(self.viewer, "load_model") and getattr(self.viewer, "model", None) is not model:
            self.viewer.load_model(model)
        bb = model.bounds
        sx = bb.maximum[0] - bb.minimum[0]
        sy = bb.maximum[1] - bb.minimum[1]
        sz = bb.maximum[2] - bb.minimum[2]
        rec_zh, rec_en = WORKBENCH_DISPLAY.get(rec.workbench_key if rec else "planar", ("平面工作台", "Planar"))
        self.summary_label.setText(
            (
                f"Size: {sx:.1f} × {sy:.1f} × {sz:.1f} mm | Bodies: {len(model.bodies)}\n"
                f"Recommended Strategy: {rec_en}"
            )
            if is_en
            else (
                f"尺寸：{sx:.1f} × {sy:.1f} × {sz:.1f} mm | 实体：{len(model.bodies)} 个\n"
                f"推荐切片方式：{rec_zh}"
            )
        )
        for b in model.bodies:
            item = QListWidgetItem(f"✓ {b.body_id}  ({b.name or 'Solid'})")
            item.setData(256, b.body_id)  # Qt.UserRole == 256
            self.body_list.addItem(item)
        self.next_btn.setEnabled(True)

    def _highlight_selected_body(self, item: QListWidgetItem | None, _prev: QListWidgetItem | None = None) -> None:
        if item is None or not hasattr(self.viewer, "set_selection"):
            return
        bid = item.data(256)
        if bid:
            self.viewer.set_selection(body_ids=[str(bid)], face_ids=[], edge_ids=[], vertex_ids=[])

    def _run_quick_mesh_slice(self) -> None:
        from .background_runner import run_in_background_thread

        is_en = self._language == "en"
        patterns = " ".join(f"*{s}" for s in SUPPORTED_MESH_SUFFIXES)
        mesh_path, _ = QFileDialog.getOpenFileName(
            self, "Open Mesh" if is_en else "打开网格", "", f"Mesh ({patterns})"
        )
        if not mesh_path:
            return
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export G-code" if is_en else "导出 G-code",
            str(Path(mesh_path).with_suffix(".gcode")),
            "G-code (*.gcode)",
        )
        if not out_path:
            return
        win = self.window() if hasattr(self, "window") else None
        hud = getattr(win, "slice_progress_hud", None) if win is not None else None
        if hud is not None:
            if hasattr(hud, "set_language"):
                hud.set_language("en" if is_en else "zh")
            hud.start_slicing("Quick Mesh Slicer" if is_en else "一键网格切片")
        try:
            res = run_in_background_thread(
                lambda: quick_slice_mesh(
                    mesh_path, output_path=out_path, options=QuickSliceOptions(adhesion_type="skirt")
                ),
                parent=self,
                hud=hud,
            )
            if hud is not None:
                hud.finish_export_success(
                    f"G-code exported: {Path(out_path).name}"
                    if is_en
                    else f"G-code 导出完成：{Path(out_path).name}",
                    str(out_path),
                )
            QMessageBox.information(
                self,
                "Slicing Complete" if is_en else "切片完成",
                (f"Exported: {out_path}\n{res.estimate.format_summary()}")
                if is_en
                else (f"已导出：{out_path}\n{res.estimate.format_summary()}"),
            )
        except Exception as exc:
            if hud is not None:
                hud.finish_error(str(exc))
            QMessageBox.warning(self, "Slicing Failed" if is_en else "切片失败", str(exc))


class Step2HardwarePage(QWidget):
    """Step 2: Clean single-page Machine + Nozzle + Material configurator.
    第 2 步：机床、喷嘴（含长度/包络）与耗材一页配齐，告别零散弹窗和树形套娃。
    """

    def __init__(self, parent: QWidget, *, host: Any, on_next_step: Callable[[], None]) -> None:
        super().__init__(parent)
        self._host = host
        self._language = "zh"
        self._on_next_step = on_next_step
        self._machines: list[Any] = []
        self._nozzles: list[Any] = []
        self._materials: list[Any] = []

        outer = QHBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(18)

        self.card = QGroupBox("2. 硬件与耗材参数", self)
        self.card.setMaximumWidth(540)
        form = QFormLayout(self.card)
        form.setSpacing(10)

        self.machine_combo = QComboBox(self.card)
        self.nozzle_combo = QComboBox(self.card)
        self.nozzle_len_spin = _dspin(4.0, 80.0, 0.5, 12.5)
        self.nozzle_len_spin.setSuffix(" mm")
        self.material_combo = QComboBox(self.card)
        self.status_label = QLabel("", self.card)
        self.status_label.setWordWrap(True)

        self._lbl_machine = QLabel("五轴机床:", self.card)
        self._lbl_nozzle = QLabel("喷嘴口径:", self.card)
        self._lbl_nozzle_len = QLabel("喷嘴伸出总长:", self.card)
        self._lbl_material = QLabel("打印耗材:", self.card)
        self._lbl_status = QLabel("硬件校验状态:", self.card)

        form.addRow(self._lbl_machine, self.machine_combo)
        form.addRow(self._lbl_nozzle, self.nozzle_combo)
        form.addRow(self._lbl_nozzle_len, self.nozzle_len_spin)
        form.addRow(self._lbl_material, self.material_combo)
        form.addRow(self._lbl_status, self.status_label)

        btn_row = QHBoxLayout()
        self.apply_next_btn = QPushButton("应用硬件并下一步：3. 坐标系装夹 →", self.card)
        self.apply_next_btn.setObjectName("primaryButton")
        self.apply_next_btn.setMinimumHeight(36)
        self.apply_next_btn.clicked.connect(self._apply_and_next)
        btn_row.addWidget(self.apply_next_btn)
        form.addRow(btn_row)

        outer.addWidget(self.card, 1)
        outer.addStretch(1)

    def set_language(self, language: str) -> None:
        self._language = "en" if str(language).lower().startswith("en") else "zh"
        is_en = self._language == "en"
        self.card.setTitle("2. Printer, Nozzle && Material" if is_en else "2. 硬件与耗材参数")
        self._lbl_machine.setText("5-Axis Machine:" if is_en else "五轴机床:")
        self._lbl_nozzle.setText("Nozzle Orifice:" if is_en else "喷嘴口径:")
        self._lbl_nozzle_len.setText("Nozzle Length:" if is_en else "喷嘴伸出总长:")
        self._lbl_material.setText("Filament:" if is_en else "打印耗材:")
        self._lbl_status.setText("Validation Status:" if is_en else "硬件校验状态:")
        self.apply_next_btn.setText(
            "Apply Hardware && Next: 3. Coordinates →" if is_en else "应用硬件并下一步：3. 坐标系装夹 →"
        )
        self.refresh_from_host()

    def refresh_from_host(self) -> None:
        is_en = self._language == "en"
        ctrl = self._host.tube_page.controller
        self._machines = list(ctrl.available_resource_profiles("machine"))
        self._nozzles = list(ctrl.available_resource_profiles("nozzle"))
        self._materials = list(ctrl.available_resource_profiles("material"))
        _fill_combo(self.machine_combo, self._machines, ctrl.setup.machine, self._language)
        _fill_combo(self.nozzle_combo, self._nozzles, ctrl.setup.nozzle, self._language)
        _fill_combo(self.material_combo, self._materials, ctrl.setup.material, self._language)
        if ctrl.setup.nozzle is not None:
            length = ctrl.setup.nozzle.payload.get("length_mm")
            if isinstance(length, int | float) and length > 0:
                self.nozzle_len_spin.setValue(float(length))
        _, hw_ok, _ = real_setup_flags(self._host)
        self.status_label.setText(
            (
                "✓ Machine, nozzle (with collision envelope), and material are ready"
                if hw_ok
                else "✕ Unconfirmed hardware settings; click below to apply"
            )
            if is_en
            else (
                "✓ 机床、喷嘴（含防碰撞包络）与耗材均已有效就绪"
                if hw_ok
                else "✕ 仍有未确认的硬件项，点击下方按钮即可自动补齐"
            )
        )

    def _apply_and_next(self) -> None:
        m_idx = max(0, self.machine_combo.currentIndex())
        n_idx = max(0, self.nozzle_combo.currentIndex())
        f_idx = max(0, self.material_combo.currentIndex())
        apply_hardware_choices(
            self._host,
            machine_profile=self._machines[m_idx] if self._machines else None,
            nozzle_profile=self._nozzles[n_idx] if self._nozzles else None,
            nozzle_length_mm=self.nozzle_len_spin.value(),
            material_profile=self._materials[f_idx] if self._materials else None,
        )
        self.refresh_from_host()
        self._on_next_step()


class Step3CoordinatesPage(QWidget):
    """Step 3: Clean Coordinate System & Rotary-Table Placement configurator.
    第 3 步：模型基准原点与转台装夹定位设置（支持一键底面居中或打开 3D 拾取高级视图）。
    """

    def __init__(
        self,
        parent: QWidget,
        *,
        host: Any,
        on_next_step: Callable[[], None],
        on_open_advanced_3d_cs: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self._host = host
        self._language = "zh"
        self._on_next_step = on_next_step

        outer = QHBoxLayout(self)
        outer.setContentsMargins(18, 14, 18, 14)
        outer.setSpacing(18)

        self.card = QGroupBox("3. 坐标系与转台装夹", self)
        self.card.setMaximumWidth(560)
        lay = QVBoxLayout(self.card)

        preset_row = QHBoxLayout()
        self.b_world = QPushButton("设为 CAD 原始原点 (0, 0, 0)（默认推荐）", self.card)
        self.b_world.setToolTip("保持 CAD 建模时的回转轴与底面基准，适合风扇、叶轮、弯管等已对中模型。")
        self.b_world.clicked.connect(lambda: self._set_origin((0.0, 0.0, 0.0)))
        self.b_center = QPushButton("移至包围盒底面中心", self.card)
        self.b_center.setToolTip("仅用于远离原点的对称块体；三叶扇/弯管等非对称件请勿使用，以免偏离回转中心。")
        self.b_center.clicked.connect(self._preset_bottom_center)
        preset_row.addWidget(self.b_world)
        preset_row.addWidget(self.b_center)
        lay.addLayout(preset_row)

        form = QFormLayout()
        self.ox, self.oy, self.oz = _dspin(-999, 999, 1.0, 0.0), _dspin(-999, 999, 1.0, 0.0), _dspin(-999, 999, 1.0, 0.0)
        self.dx, self.dy, self.dz = _dspin(-500, 500, 1.0, 0.0), _dspin(-500, 500, 1.0, 0.0), _dspin(-500, 500, 1.0, 0.0)
        self.rz = _dspin(-360, 360, 5.0, 0.0)
        self._lbl_origin = QLabel("模型基准原点 X/Y/Z (mm):", self.card)
        self._lbl_offset = QLabel("转台装夹偏置 ΔX/ΔY/ΔZ (mm):", self.card)
        self._lbl_rz = QLabel("转台绕 Z 旋转角 Rz (°):", self.card)
        self._lbl_status = QLabel("坐标校验状态:", self.card)
        form.addRow(self._lbl_origin, _triple_row(self.ox, self.oy, self.oz))
        form.addRow(self._lbl_offset, _triple_row(self.dx, self.dy, self.dz))
        form.addRow(self._lbl_rz, self.rz)
        self.status_label = QLabel("", self.card)
        form.addRow(self._lbl_status, self.status_label)
        lay.addLayout(form)

        self.adv_btn = QPushButton("高级：在 3D 视图中拾取面/边定义坐标轴与查看机床装夹...", self.card)
        self.adv_btn.clicked.connect(on_open_advanced_3d_cs)
        lay.addWidget(self.adv_btn)

        self.apply_next_btn = QPushButton("应用坐标并下一步：4. 切片与打印参数 →", self.card)
        self.apply_next_btn.setObjectName("primaryButton")
        self.apply_next_btn.setMinimumHeight(36)
        self.apply_next_btn.clicked.connect(self._apply_and_next)
        lay.addWidget(self.apply_next_btn)

        outer.addWidget(self.card, 1)
        outer.addStretch(1)

    def set_language(self, language: str) -> None:
        self._language = "en" if str(language).lower().startswith("en") else "zh"
        is_en = self._language == "en"
        self.card.setTitle("3. Coordinate System && Placement" if is_en else "3. 坐标系与转台装夹")
        self.b_world.setText(
            "Use CAD Origin (0, 0, 0) (Recommended)" if is_en else "设为 CAD 原始原点 (0, 0, 0)（默认推荐）"
        )
        self.b_world.setToolTip(
            "Keep the CAD rotary axis and base datum; ideal for centered fans, impellers, and tubes."
            if is_en
            else "保持 CAD 建模时的回转轴与底面基准，适合风扇、叶轮、弯管等已对中模型。"
        )
        self.b_center.setText("Move to BBox Bottom Center" if is_en else "移至包围盒底面中心")
        self.b_center.setToolTip(
            "Use only for off-origin symmetric blocks; avoid for asymmetric fans/tubes."
            if is_en
            else "仅用于远离原点的对称块体；三叶扇/弯管等非对称件请勿使用，以免偏离回转中心。"
        )
        self._lbl_origin.setText("Model Datum Origin X/Y/Z (mm):" if is_en else "模型基准原点 X/Y/Z (mm):")
        self._lbl_offset.setText("Table Placement Offset ΔX/ΔY/ΔZ (mm):" if is_en else "转台装夹偏置 ΔX/ΔY/ΔZ (mm):")
        self._lbl_rz.setText("Table Rotation Rz (°):" if is_en else "转台绕 Z 旋转角 Rz (°):")
        self._lbl_status.setText("Validation Status:" if is_en else "坐标校验状态:")
        self.adv_btn.setText(
            "Advanced: Pick Faces/Edges in 3D View && Inspect Machine Placement..."
            if is_en
            else "高级：在 3D 视图中拾取面/边定义坐标轴与查看机床装夹..."
        )
        self.apply_next_btn.setText(
            "Apply Coordinates && Next: 4. Slice && Parameters →" if is_en else "应用坐标并下一步：4. 切片与打印参数 →"
        )
        self.refresh_from_host()

    def refresh_from_host(self) -> None:
        is_en = self._language == "en"
        model = getattr(self._host, "model", None)
        ctrl = self._host.tube_page.controller
        mcs = ctrl.setup.model_coordinate_system
        if mcs is not None and mcs.origin_reference is not None:
            pt = mcs.origin_reference.point_in_source_mm
            self._set_origin((pt[0], pt[1], pt[2]))
        elif model is not None:
            self._set_origin((0.0, 0.0, 0.0))
        adj = ctrl.setup.placement_adjustment
        self.dx.setValue(adj.translation_mm[0])
        self.dy.setValue(adj.translation_mm[1])
        self.dz.setValue(adj.translation_mm[2])
        _, _, cs_ok = real_setup_flags(self._host)
        self.status_label.setText(
            (
                "✓ Model CS, Build CS, and rotary placement are valid"
                if cs_ok
                else "✕ Coordinate system not applied yet (import a model and click Apply below)"
            )
            if is_en
            else (
                "✓ 模型坐标系、构建坐标系与转台装夹全部有效"
                if cs_ok
                else "✕ 尚未应用坐标系（请先导入模型并点击下方应用）"
            )
        )

    def _preset_bottom_center(self) -> None:
        model = getattr(self._host, "model", None)
        if model is not None:
            self._set_origin(model_bottom_center(model))

    def _set_origin(self, pt: tuple[float, float, float]) -> None:
        self.ox.setValue(pt[0])
        self.oy.setValue(pt[1])
        self.oz.setValue(pt[2])

    def _apply_and_next(self) -> None:
        if getattr(self._host, "model", None) is None:
            is_en = self._language == "en"
            QMessageBox.information(
                self,
                "Import Model First" if is_en else "请先导入模型",
                "Please import a STEP model in Step 1 first." if is_en else "请先在第 1 步导入 STEP 模型。",
            )
            return
        apply_coordinate_values(
            self._host.tube_page.controller,
            origin_xyz=(self.ox.value(), self.oy.value(), self.oz.value()),
            offset_xyz=(self.dx.value(), self.dy.value(), self.dz.value()),
            rot_deg_xyz=(0.0, 0.0, self.rz.value()),
        )
        self._host.tube_page.refresh()
        sync_setup_to_all_workbenches(self._host)
        self.refresh_from_host()
        self._on_next_step()


class SlicingModeBar(QFrame):
    """Compact header bar shown only in Step 4 to switch slicing mode & open FDM craft settings.
    第 4 步专属顶栏：一键切换 5 种切片策略（标注推荐项）+ 打开详细 FDM 打印工艺参数。
    """

    def __init__(
        self,
        parent: QWidget,
        *,
        on_select_workbench: Callable[[str], None],
        on_open_process_dialog: Callable[[], None],
        on_slice_now: Callable[[], None] | None = None,
        on_export_gcode: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setStyleSheet("QFrame{background:#F6F7F8;border-bottom:1px solid #B8BDC4;}")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 4, 10, 4)
        row.setSpacing(6)
        self._mode_label = QLabel("切片策略:", self)
        row.addWidget(self._mode_label)
        self._buttons: dict[str, QPushButton] = {}
        for wb in WORKBENCHES:
            if wb.key == "research":
                continue
            btn = QPushButton(wb.title_zh, self)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _c=False, k=wb.key: on_select_workbench(k))
            self._buttons[wb.key] = btn
            row.addWidget(btn)
        row.addStretch(1)
        self.craft_btn = QPushButton("详细打印工艺参数 (风扇 / 裙边 / 抬刀 / 流量)...", self)
        self.craft_btn.clicked.connect(on_open_process_dialog)
        # 工艺参数已直接常驻左侧“② 打印工艺”选项卡，不再用顶部弹窗按钮遮挡 3D 视口。
        self.craft_btn.hide()
        row.addWidget(self.craft_btn)
        self.slice_btn = QPushButton("▶ 开始切片", self)
        self.slice_btn.setObjectName("primaryButton")
        self.slice_btn.setMinimumWidth(118)
        if on_slice_now is not None:
            self.slice_btn.clicked.connect(on_slice_now)
        row.addWidget(self.slice_btn)

        self.export_gcode_btn = QPushButton("↓ 导出 G-code...", self)
        self.export_gcode_btn.setObjectName("exportGcodeButton")
        self.export_gcode_btn.setMinimumWidth(134)
        self.export_gcode_btn.setEnabled(False)
        if on_export_gcode is not None:
            self.export_gcode_btn.clicked.connect(on_export_gcode)
        row.addWidget(self.export_gcode_btn)
        self._apply_export_button_style(False)

    def _apply_export_button_style(self, ready: bool) -> None:
        if ready:
            self.export_gcode_btn.setStyleSheet(
                "QPushButton#exportGcodeButton {"
                "  background-color: #0F8B6C;"
                "  color: #FFFFFF;"
                "  font-weight: 700;"
                "  border: 2px solid #0B6A52;"
                "  padding: 4px 12px;"
                "}"
                "QPushButton#exportGcodeButton:hover {"
                "  background-color: #13A37E;"
                "}"
                "QPushButton#exportGcodeButton:pressed {"
                "  background-color: #0B6A52;"
                "}"
            )
        else:
            self.export_gcode_btn.setStyleSheet(
                "QPushButton#exportGcodeButton {"
                "  background-color: #E5E7EB;"
                "  color: #8A929A;"
                "  font-weight: 600;"
                "  border: 1px solid #C5CBD3;"
                "  padding: 4px 12px;"
                "}"
            )

    def sync(
        self,
        active_key: str,
        rec_key: str | None,
        language: str = "zh",
        *,
        can_export: bool = False,
    ) -> None:
        is_en = language == "en"
        self._mode_label.setText("Strategy:" if is_en else "切片策略:")
        for wb in WORKBENCHES:
            btn = self._buttons.get(wb.key)
            if btn is None:
                continue
            star = " ★" if rec_key == wb.key else ""
            btn.setText(f"{wb.title_en if is_en else wb.title_zh}{star}")
            btn.setChecked(wb.key == active_key)
        self.craft_btn.setText(
            "FDM Craft Settings (Fan / Skirt / Z-hop / Flow)..."
            if is_en else "详细打印工艺参数 (风扇 / 裙边 / 抬刀 / 流量)..."
        )
        self.slice_btn.setText("▶ Slice Now" if is_en else "▶ 开始切片")
        self.export_gcode_btn.setText("↓ Export G-code..." if is_en else "↓ 导出 G-code...")
        self.export_gcode_btn.setEnabled(can_export)
        self.export_gcode_btn.setToolTip(
            (
                "Choose a folder (defaults to the model's folder) and export the sliced G-code"
                if can_export
                else "Run slicing first to enable G-code export"
            )
            if is_en
            else (
                "选择导出目录（默认打开模型文件所在目录）并导出切片生成的 G-code"
                if can_export
                else "请先点击【开始切片】，切片完成后按钮将亮起并可一键导出 G-code"
            )
        )
        self._apply_export_button_style(can_export)


class PrintCraftPanel(QWidget):
    """Docked Bambu-style 5-tab FDM craft panel (Quality / Strength / Speed / Support / Cooling).
    常驻左侧的仿拓竹 5 分类打印工艺面板（质量 / 强度 / 速度 / 支撑粘附 / 冷却其他）：
    - 支持用户保存/切换/删除自定义工艺预设；
    - 任意参数修改自动持久化，下次打开软件自动恢复上次配置；
    - 醒目的一键【↺ 重置默认】恢复系统标准参数，并在各工作台之间实时同步。
    """

    def __init__(
        self,
        parent: QWidget,
        current: ProcessGCodeSettings,
        language: str = "zh",
        *,
        on_changed: Callable[[ProcessGCodeSettings, dict[str, float]], None] | None = None,
    ) -> None:
        super().__init__(parent)
        from .craft_presets import (
            load_craft_state,
            register_craft_panel,
        )

        self._language = "en" if str(language).lower().startswith("en") else "zh"
        self._on_changed = on_changed
        self._syncing = False
        self.result_settings = current
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        self._preset_label = QLabel("Process Preset:" if self._language == "en" else "工艺预设:", self)
        preset_row.addWidget(self._preset_label)
        self.preset_combo = QComboBox(self)
        self.preset_combo.currentIndexChanged.connect(self._apply_preset)
        preset_row.addWidget(self.preset_combo, 1)
        self.modified_badge = QLabel("* 已修改" if self._language != "en" else "* Modified", self)
        self.modified_badge.setStyleSheet(
            "color:#B45309;font-weight:700;font-size:11px;background:#FEF3C7;"
            "border:1px solid #F59E0B;padding:1px 5px;"
        )
        self.modified_badge.setVisible(False)
        preset_row.addWidget(self.modified_badge, 0)
        root.addLayout(preset_row)

        action_row = QHBoxLayout()
        action_row.setSpacing(5)
        self.save_preset_btn = QPushButton(
            "💾 保存预设..." if self._language != "en" else "💾 Save Preset...", self
        )
        self.save_preset_btn.setStyleSheet(
            "QPushButton{background:#1C7383;color:#FFFFFF;font-weight:700;"
            "border:1px solid #145562;padding:3px 8px;}"
            "QPushButton:hover{background:#23889A;}"
        )
        self.save_preset_btn.clicked.connect(self._save_user_preset_dialog)

        self.delete_preset_btn = QPushButton(
            "🗑 删除" if self._language != "en" else "🗑 Delete", self
        )
        self.delete_preset_btn.setStyleSheet("padding:3px 7px;")
        self.delete_preset_btn.setEnabled(False)
        self.delete_preset_btn.clicked.connect(self._delete_current_user_preset)

        self.reset_btn = QPushButton(
            "↺ 重置默认" if self._language != "en" else "↺ Reset Default", self
        )
        self.reset_btn.setStyleSheet(
            "QPushButton{background:#FFF8EB;color:#9A3412;font-weight:700;"
            "border:1px solid #D97706;padding:3px 8px;}"
            "QPushButton:hover{background:#FEF3C7;}"
        )
        self.reset_btn.setToolTip(
            "将所有打印工艺参数一键恢复为系统默认（0.20 mm 标准 PLA）"
            if self._language != "en"
            else "Reset all craft parameters to system defaults (0.20 mm Standard PLA)"
        )
        self.reset_btn.clicked.connect(self._reset_default_preset)

        action_row.addWidget(self.save_preset_btn, 0)
        action_row.addWidget(self.delete_preset_btn, 0)
        action_row.addStretch(1)
        action_row.addWidget(self.reset_btn, 0)
        root.addLayout(action_row)

        # 2 排对称选项卡（上排 3 个 + 下排 2 个等宽铺满，彻底消除单行溢出滚动箭头）
        tab_defs: tuple[tuple[str, QWidget], ...] = (
            ("质量" if self._language != "en" else "Quality", self._build_quality_tab()),
            ("强度" if self._language != "en" else "Strength", self._build_strength_tab()),
            ("速度" if self._language != "en" else "Speed", self._build_speed_tab(current)),
            ("支撑与粘附" if self._language != "en" else "Support & Bed", self._build_support_tab()),
            ("冷却与其他" if self._language != "en" else "Cooling & Other", self._build_cooling_tab(current)),
        )
        self._tab_buttons: list[QPushButton] = []
        self.tabs = QStackedWidget(self)
        self.tabs.setStyleSheet(
            "QStackedWidget{background:#FFFFFF;border-top:1px solid #808080;"
            "border-left:1px solid #808080;border-right:1px solid #DFDFDF;border-bottom:1px solid #DFDFDF;}"
        )
        tab_grid = QVBoxLayout()
        tab_grid.setSpacing(3)
        row_top = QHBoxLayout()
        row_top.setSpacing(3)
        row_bot = QHBoxLayout()
        row_bot.setSpacing(3)
        for idx, (label, page_w) in enumerate(tab_defs):
            self.tabs.addWidget(page_w)
            btn = QPushButton(label, self)
            btn.setCheckable(True)
            btn.setMinimumHeight(28)
            btn.clicked.connect(lambda _c=False, i=idx: self._select_craft_tab(i))
            self._tab_buttons.append(btn)
            (row_top if idx < 3 else row_bot).addWidget(btn, 1)
        tab_grid.addLayout(row_top)
        tab_grid.addLayout(row_bot)
        root.addLayout(tab_grid)
        root.addWidget(self.tabs, 1)
        self._select_craft_tab(0)

        active_key, last_used, user_presets = load_craft_state()
        self._user_presets = dict(user_presets)
        self._syncing = True
        try:
            self._rebuild_preset_combo(active_key)
            self._apply_params_to_widgets(last_used)
            self.result_settings = self.current_settings()
            self._update_preset_indicators()
        finally:
            self._syncing = False

        self._connect_live_sync()
        register_craft_panel(self)
        self.set_language(self._language)

    def set_language(self, language: str) -> None:
        self._language = "en" if str(language).lower().startswith("en") else "zh"
        is_en = self._language == "en"
        self._preset_label.setText("Process Preset:" if is_en else "工艺预设:")
        self.modified_badge.setText("* Modified" if is_en else "* 已修改")
        self.save_preset_btn.setText("💾 Save Preset..." if is_en else "💾 保存预设...")
        self.delete_preset_btn.setText("🗑 Delete" if is_en else "🗑 删除")
        self.reset_btn.setText("↺ Reset Default" if is_en else "↺ 重置默认")
        self.reset_btn.setToolTip(
            "Reset all craft parameters to system defaults (0.20 mm Standard PLA)"
            if is_en
            else "将所有打印工艺参数一键恢复为系统默认（0.20 mm 标准 PLA）"
        )
        tab_labels = (
            ("Quality", "Strength", "Speed", "Support & Bed", "Cooling & Other")
            if is_en
            else ("质量", "强度", "速度", "支撑与粘附", "冷却与其他")
        )
        for btn, lbl in zip(self._tab_buttons, tab_labels):
            btn.setText(lbl)

        self._lbl_layer_h.setText("Layer Height (mm):" if is_en else "层高 (mm):")
        self._lbl_first_h.setText("First Layer Height (mm):" if is_en else "首层层高 (mm):")
        self._lbl_bead_w.setText("Line Width (mm):" if is_en else "挤出线宽 (mm):")
        self._lbl_seam.setText("Seam Position:" if is_en else "接缝位置:")
        self._lbl_wipe.setText("Wipe Distance (mm):" if is_en else "回抽擦嘴距离 (mm):")

        seam_labels = (
            ("Aligned", "Sharpest Corner", "Random")
            if is_en
            else ("对齐 / Aligned", "最尖角隐藏 / Sharpest", "随机分散 / Random")
        )
        for i, txt in enumerate(seam_labels):
            if i < self.seam_combo.count():
                self.seam_combo.setItemText(i, txt)

        self._lbl_wall_loops.setText("Wall Loops:" if is_en else "外墙圈数:")
        self._lbl_density.setText("Infill Density:" if is_en else "内部填充密度:")
        self.link_zigzag_chk.setText(
            "Continuous zigzag infill (reduce stringing)"
            if is_en
            else "稀疏填充连续蛇形折返（减少拉丝）"
        )

        self._lbl_print_speed.setText("Print Speed (mm/s):" if is_en else "打印速度 (mm/s):")
        self._lbl_travel_speed.setText("Travel Speed (mm/s):" if is_en else "空移速度 (mm/s):")
        self._lbl_first_speed.setText("First Layer Speed Factor:" if is_en else "首层速度倍率:")
        self._lbl_zhop.setText("Travel Z-hop (mm):" if is_en else "空移抬刀 Z-hop (mm):")

        adhesion_labels = (
            ("Skirt (prime nozzle)", "Brim (prevent warping)", "None")
            if is_en
            else ("Skirt 裙边（排料稳压）", "Brim 边缘（防翘边）", "None 无")
        )
        for i, txt in enumerate(adhesion_labels):
            if i < self.adhesion_combo.count():
                self.adhesion_combo.setItemText(i, txt)
        self._lbl_adhesion.setText("Bed Adhesion:" if is_en else "首层粘附:")
        self._lbl_adhesion_lines.setText("Skirt/Brim Loops:" if is_en else "裙边/边缘圈数:")
        self._lbl_skirt_dist.setText("Skirt Distance (mm):" if is_en else "裙边间距 (mm):")

        self._lbl_fan.setText("Cooling Fan Speed (%):" if is_en else "冷却风扇转速 (%):")
        self.fan_first_off.setText(
            "Disable fan on first layer for adhesion"
            if is_en
            else "首层关闭风扇增强粘附"
        )
        self._lbl_min_layer.setText("Min Layer Time Slowdown (s):" if is_en else "最小层时间降速 (s):")
        self._lbl_flow.setText("Flow Ratio:" if is_en else "流量倍率:")

        cur_key = str(self.preset_combo.currentData() or "standard")
        self._rebuild_preset_combo(cur_key)
        install_glossary_tooltips(self, self._language)

    def _select_craft_tab(self, index: int) -> None:
        self.tabs.setCurrentIndex(index)
        for i, btn in enumerate(self._tab_buttons):
            active = i == index
            btn.setChecked(active)
            btn.setStyleSheet(
                "background:#1C7383;color:#FFFFFF;font-weight:700;padding:4px 6px;"
                if active
                else "background:#F0F1F3;color:#111418;padding:4px 6px;"
            )

    def _build_quality_tab(self) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)
        self.layer_h_spin = _dspin(0.05, 0.80, 0.04, 0.20)
        self.first_h_spin = _dspin(0.08, 0.80, 0.04, 0.20)
        self.bead_w_spin = _dspin(0.20, 1.20, 0.02, 0.42)
        self.seam_combo = QComboBox(tab)
        for val, lbl in (("aligned", "对齐 / Aligned"), ("sharpest_corner", "最尖角隐藏 / Sharpest"), ("random", "随机分散 / Random")):
            self.seam_combo.addItem(lbl, val)
        self.wipe_spin = _dspin(0.0, 5.0, 0.2, 1.0)
        self._lbl_layer_h = QLabel("层高 (mm):", tab)
        self._lbl_first_h = QLabel("首层层高 (mm):", tab)
        self._lbl_bead_w = QLabel("挤出线宽 (mm):", tab)
        self._lbl_seam = QLabel("接缝位置:", tab)
        self._lbl_wipe = QLabel("回抽擦嘴距离 (mm):", tab)
        form.addRow(self._lbl_layer_h, self.layer_h_spin)
        form.addRow(self._lbl_first_h, self.first_h_spin)
        form.addRow(self._lbl_bead_w, self.bead_w_spin)
        form.addRow(self._lbl_seam, self.seam_combo)
        form.addRow(self._lbl_wipe, self.wipe_spin)
        return tab

    def _build_strength_tab(self) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)
        self.wall_loops_spin = QSpinBox(tab)
        self.wall_loops_spin.setRange(1, 10)
        self.wall_loops_spin.setValue(2)
        self.density_spin = QSpinBox(tab)
        self.density_spin.setRange(0, 100)
        self.density_spin.setValue(20)
        self.density_spin.setSuffix(" %")
        self.link_zigzag_chk = QCheckBox("稀疏填充连续蛇形折返（减少拉丝）", tab)
        self.link_zigzag_chk.setChecked(True)
        self._lbl_wall_loops = QLabel("外墙圈数:", tab)
        self._lbl_density = QLabel("内部填充密度:", tab)
        form.addRow(self._lbl_wall_loops, self.wall_loops_spin)
        form.addRow(self._lbl_density, self.density_spin)
        form.addRow("", self.link_zigzag_chk)
        return tab

    def _build_speed_tab(self, current: ProcessGCodeSettings) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)
        self.print_speed_spin = _dspin(10.0, 300.0, 10.0, 40.0, decimals=1)
        self.travel_speed_spin = _dspin(20.0, 500.0, 10.0, 100.0, decimals=1)
        self.first_speed_spin = _dspin(0.2, 1.5, 0.05, current.first_layer_speed_factor)
        self.zhop_spin = _dspin(0.0, 5.0, 0.2, 0.6)
        self._lbl_print_speed = QLabel("打印速度 (mm/s):", tab)
        self._lbl_travel_speed = QLabel("空移速度 (mm/s):", tab)
        self._lbl_first_speed = QLabel("首层速度倍率:", tab)
        self._lbl_zhop = QLabel("空移抬刀 Z-hop (mm):", tab)
        form.addRow(self._lbl_print_speed, self.print_speed_spin)
        form.addRow(self._lbl_travel_speed, self.travel_speed_spin)
        form.addRow(self._lbl_first_speed, self.first_speed_spin)
        form.addRow(self._lbl_zhop, self.zhop_spin)
        return tab

    def _build_support_tab(self) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)
        self.adhesion_combo = QComboBox(tab)
        for val, lbl in (("skirt", "Skirt 裙边（排料稳压）"), ("brim", "Brim 边缘（防翘边）"), ("none", "None 无")):
            self.adhesion_combo.addItem(lbl, val)
        self.adhesion_lines_spin = QSpinBox(tab)
        self.adhesion_lines_spin.setRange(0, 20)
        self.adhesion_lines_spin.setValue(2)
        self.skirt_dist_spin = _dspin(0.0, 20.0, 0.5, 3.0)
        self._lbl_adhesion = QLabel("首层粘附:", tab)
        self._lbl_adhesion_lines = QLabel("裙边/边缘圈数:", tab)
        self._lbl_skirt_dist = QLabel("裙边间距 (mm):", tab)
        form.addRow(self._lbl_adhesion, self.adhesion_combo)
        form.addRow(self._lbl_adhesion_lines, self.adhesion_lines_spin)
        form.addRow(self._lbl_skirt_dist, self.skirt_dist_spin)
        return tab

    def _build_cooling_tab(self, current: ProcessGCodeSettings) -> QWidget:
        tab = QWidget(self)
        form = QFormLayout(tab)
        self.fan_spin = _dspin(0.0, 100.0, 5.0, current.fan_speed_percent)
        self.fan_first_off = QCheckBox("首层关闭风扇增强粘附", tab)
        self.fan_first_off.setChecked(current.first_layer_fan_off)
        self.min_layer_spin = _dspin(0.0, 60.0, 1.0, current.min_layer_time_s)
        self.flow_spin = _dspin(0.5, 2.0, 0.02, current.flow_ratio)
        self._lbl_fan = QLabel("冷却风扇转速 (%):", tab)
        self._lbl_min_layer = QLabel("最小层时间降速 (s):", tab)
        self._lbl_flow = QLabel("流量倍率:", tab)
        form.addRow(self._lbl_fan, self.fan_spin)
        form.addRow("", self.fan_first_off)
        form.addRow(self._lbl_min_layer, self.min_layer_spin)
        form.addRow(self._lbl_flow, self.flow_spin)
        return tab

    def _connect_live_sync(self) -> None:
        for sp in (
            self.layer_h_spin,
            self.first_h_spin,
            self.bead_w_spin,
            self.wipe_spin,
            self.wall_loops_spin,
            self.density_spin,
            self.print_speed_spin,
            self.travel_speed_spin,
            self.first_speed_spin,
            self.zhop_spin,
            self.adhesion_lines_spin,
            self.skirt_dist_spin,
            self.fan_spin,
            self.min_layer_spin,
            self.flow_spin,
        ):
            sp.valueChanged.connect(self._emit_changed)
        self.link_zigzag_chk.toggled.connect(self._emit_changed)
        self.fan_first_off.toggled.connect(self._emit_changed)
        self.seam_combo.currentIndexChanged.connect(self._emit_changed)
        self.adhesion_combo.currentIndexChanged.connect(self._emit_changed)

    def current_params_dict(self) -> dict[str, Any]:
        return {
            "layer_height_mm": self.layer_h_spin.value(),
            "first_layer_height_mm": self.first_h_spin.value(),
            "bead_width_mm": self.bead_w_spin.value(),
            "seam_position": str(self.seam_combo.currentData() or "aligned"),
            "wipe_distance_mm": self.wipe_spin.value(),
            "wall_loops": self.wall_loops_spin.value(),
            "infill_density_percent": self.density_spin.value(),
            "link_zigzag": self.link_zigzag_chk.isChecked(),
            "print_speed_mm_s": self.print_speed_spin.value(),
            "travel_speed_mm_s": self.travel_speed_spin.value(),
            "first_layer_speed_factor": self.first_speed_spin.value(),
            "z_hop_mm": self.zhop_spin.value(),
            "adhesion_type": str(self.adhesion_combo.currentData() or "skirt"),
            "adhesion_lines": self.adhesion_lines_spin.value(),
            "skirt_distance_mm": self.skirt_dist_spin.value(),
            "fan_speed_percent": self.fan_spin.value(),
            "first_layer_fan_off": self.fan_first_off.isChecked(),
            "min_layer_time_s": self.min_layer_spin.value(),
            "flow_ratio": self.flow_spin.value(),
        }

    def _apply_params_to_widgets(self, params: dict[str, Any]) -> None:
        from .craft_presets import normalize_craft_params

        norm = normalize_craft_params(params)
        self.layer_h_spin.setValue(float(norm["layer_height_mm"]))
        self.first_h_spin.setValue(float(norm["first_layer_height_mm"]))
        self.bead_w_spin.setValue(float(norm["bead_width_mm"]))
        idx = self.seam_combo.findData(norm["seam_position"])
        if idx >= 0:
            self.seam_combo.setCurrentIndex(idx)
        self.wipe_spin.setValue(float(norm["wipe_distance_mm"]))
        self.wall_loops_spin.setValue(int(norm["wall_loops"]))
        self.density_spin.setValue(int(norm["infill_density_percent"]))
        self.link_zigzag_chk.setChecked(bool(norm["link_zigzag"]))
        self.print_speed_spin.setValue(float(norm["print_speed_mm_s"]))
        self.travel_speed_spin.setValue(float(norm["travel_speed_mm_s"]))
        self.first_speed_spin.setValue(float(norm["first_layer_speed_factor"]))
        self.zhop_spin.setValue(float(norm["z_hop_mm"]))
        aidx = self.adhesion_combo.findData(norm["adhesion_type"])
        if aidx >= 0:
            self.adhesion_combo.setCurrentIndex(aidx)
        self.adhesion_lines_spin.setValue(int(norm["adhesion_lines"]))
        self.skirt_dist_spin.setValue(float(norm["skirt_distance_mm"]))
        self.fan_spin.setValue(float(norm["fan_speed_percent"]))
        self.fan_first_off.setChecked(bool(norm["first_layer_fan_off"]))
        self.min_layer_spin.setValue(float(norm["min_layer_time_s"]))
        self.flow_spin.setValue(float(norm["flow_ratio"]))

    def _rebuild_preset_combo(self, selected_key: str) -> None:
        from .craft_presets import BUILTIN_PRESET_LABELS, USER_PRESET_PREFIX

        self.preset_combo.blockSignals(True)
        try:
            self.preset_combo.clear()
            for key in ("standard", "fine", "draft"):
                zh, en = BUILTIN_PRESET_LABELS[key]
                self.preset_combo.addItem(en if self._language == "en" else zh, key)
            for name in sorted(self._user_presets):
                self.preset_combo.addItem(f"★ {name}", f"{USER_PRESET_PREFIX}{name}")
            idx = self.preset_combo.findData(selected_key)
            self.preset_combo.setCurrentIndex(idx if idx >= 0 else 0)
        finally:
            self.preset_combo.blockSignals(False)

    def _update_preset_indicators(self) -> None:
        from .craft_presets import USER_PRESET_PREFIX, params_equal, preset_params_for_key

        key = str(self.preset_combo.currentData() or "standard")
        is_user = key.startswith(USER_PRESET_PREFIX)
        self.delete_preset_btn.setEnabled(is_user)
        base_params = preset_params_for_key(key, self._user_presets)
        modified = not params_equal(self.current_params_dict(), base_params)
        self.modified_badge.setVisible(modified)

    def sync_from_store(self, active_key: str, params: dict[str, Any]) -> None:
        """Receive live updates when another workbench's craft panel edits or saves presets."""
        from .craft_presets import load_craft_state

        if self._syncing:
            return
        self._syncing = True
        try:
            _, _, user_presets = load_craft_state()
            self._user_presets = dict(user_presets)
            self._rebuild_preset_combo(active_key)
            self._apply_params_to_widgets(params)
            self.result_settings = self.current_settings()
            self._update_preset_indicators()
        finally:
            self._syncing = False
        self._notify_workbench_callback()

    def current_settings(self) -> ProcessGCodeSettings:
        return ProcessGCodeSettings(
            flow_ratio=self.flow_spin.value(),
            first_layer_speed_factor=self.first_speed_spin.value(),
            min_layer_time_s=self.min_layer_spin.value(),
            fan_speed_percent=self.fan_spin.value(),
            first_layer_fan_off=self.fan_first_off.isChecked(),
        )

    def _notify_workbench_callback(self) -> None:
        if self._on_changed is not None:
            self._on_changed(
                self.result_settings,
                {
                    "layer_height_mm": self.layer_h_spin.value(),
                    "bead_width_mm": self.bead_w_spin.value(),
                    "feedrate_mm_min": self.print_speed_spin.value() * 60.0,
                    "travel_feedrate_mm_min": self.travel_speed_spin.value() * 60.0,
                },
            )

    def _emit_changed(self, *_args: Any) -> None:
        if self._syncing:
            return
        from .craft_presets import broadcast_craft_sync, save_last_craft_state

        self.result_settings = self.current_settings()
        params = self.current_params_dict()
        active_key = str(self.preset_combo.currentData() or "standard")
        save_last_craft_state(active_key, params)
        self._update_preset_indicators()
        self._notify_workbench_callback()
        broadcast_craft_sync(self, active_key, params)

    def save_current_as_preset(self, name: str) -> str:
        """Programmatically save current parameters under *name* and activate it."""
        from .craft_presets import broadcast_craft_sync, save_user_craft_preset

        params = self.current_params_dict()
        key = save_user_craft_preset(name, params)
        self._user_presets[str(name).strip()] = dict(params)
        self._syncing = True
        try:
            self._rebuild_preset_combo(key)
            self._update_preset_indicators()
        finally:
            self._syncing = False
        broadcast_craft_sync(self, key, params)
        return key

    def _save_user_preset_dialog(self) -> None:
        from PyQt5.QtWidgets import QInputDialog
        from .craft_presets import USER_PRESET_PREFIX

        cur_key = str(self.preset_combo.currentData() or "standard")
        default_name = (
            cur_key[len(USER_PRESET_PREFIX):]
            if cur_key.startswith(USER_PRESET_PREFIX)
            else (
                f"Custom_Preset_{len(self._user_presets) + 1}"
                if self._language == "en"
                else f"自定义工艺_{len(self._user_presets) + 1}"
            )
        )
        name, ok = QInputDialog.getText(
            self,
            "保存工艺预设" if self._language != "en" else "Save Process Preset",
            "预设名称（保存在本地，下次启动自动加载）："
            if self._language != "en"
            else "Preset name (saved locally for future sessions):",
            text=default_name,
        )
        if not ok or not str(name).strip():
            return
        self.save_current_as_preset(str(name).strip())

    def _delete_current_user_preset(self) -> None:
        from .craft_presets import (
            DEFAULT_CRAFT_PARAMS,
            USER_PRESET_PREFIX,
            broadcast_craft_sync,
            delete_user_craft_preset,
            save_last_craft_state,
        )

        cur_key = str(self.preset_combo.currentData() or "standard")
        if not cur_key.startswith(USER_PRESET_PREFIX):
            return
        name = cur_key[len(USER_PRESET_PREFIX):]
        delete_user_craft_preset(name)
        self._user_presets.pop(name, None)
        self._syncing = True
        try:
            self._rebuild_preset_combo("standard")
            self._apply_params_to_widgets(DEFAULT_CRAFT_PARAMS)
            self.result_settings = self.current_settings()
            self._update_preset_indicators()
        finally:
            self._syncing = False
        params = self.current_params_dict()
        save_last_craft_state("standard", params)
        self._notify_workbench_callback()
        broadcast_craft_sync(self, "standard", params)

    def _reset_default_preset(self) -> None:
        from .craft_presets import (
            DEFAULT_CRAFT_PARAMS,
            broadcast_craft_sync,
            save_last_craft_state,
        )

        self._syncing = True
        try:
            self._rebuild_preset_combo("standard")
            self._apply_params_to_widgets(DEFAULT_CRAFT_PARAMS)
            self.result_settings = self.current_settings()
            self._update_preset_indicators()
        finally:
            self._syncing = False
        params = self.current_params_dict()
        save_last_craft_state("standard", params)
        self._notify_workbench_callback()
        broadcast_craft_sync(self, "standard", params)

    def _apply_preset(self) -> None:
        if self._syncing:
            return
        from .craft_presets import (
            broadcast_craft_sync,
            preset_params_for_key,
            save_last_craft_state,
        )

        key = str(self.preset_combo.currentData() or "standard")
        params = preset_params_for_key(key, self._user_presets)
        self._syncing = True
        try:
            self._apply_params_to_widgets(params)
            self.result_settings = self.current_settings()
            self._update_preset_indicators()
        finally:
            self._syncing = False
        save_last_craft_state(key, params)
        self._notify_workbench_callback()
        broadcast_craft_sync(self, key, params)


class ProcessSettingsDialog(QDialog):
    """Modal wrapper around PrintCraftPanel kept for backward compatibility."""

    def __init__(self, parent: QWidget, current: ProcessGCodeSettings, language: str = "zh") -> None:
        super().__init__(parent)
        self.setWindowTitle("Print Craft Settings" if language == "en" else "打印工艺参数")
        self.setMinimumSize(480, 380)
        self.result_settings = current
        root = QVBoxLayout(self)
        self.panel = PrintCraftPanel(self, current, language)
        self.tabs = self.panel.tabs
        self.preset_combo = self.panel.preset_combo
        self.layer_h_spin = self.panel.layer_h_spin
        self.print_speed_spin = self.panel.print_speed_spin
        root.addWidget(self.panel, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        ok_btn = QPushButton("确定应用" if language != "en" else "Apply", self)
        ok_btn.setObjectName("primaryButton")
        ok_btn.clicked.connect(self._apply)
        cancel_btn = QPushButton("取消" if language != "en" else "Cancel", self)
        cancel_btn.clicked.connect(self.reject)
        row.addWidget(ok_btn)
        row.addWidget(cancel_btn)
        root.addLayout(row)

    def _apply(self) -> None:
        self.result_settings = self.panel.current_settings()
        self.accept()


def dock_craft_panel_into_workbench(page: Any, window: Any, *, default_craft_tab: bool = False) -> None:
    """Dock a Bambu-style 2-tab left sidebar (① 几何选区 | ② 打印工艺) into *page*.
    把左侧栏升级为“① 几何选区 | ② 打印工艺（质量/强度/速度/支撑/其他）”双选项卡常驻布局，
    不再用弹窗遮挡 3D 视口，且工艺改动实时同步到当前工作台参数。
    """
    editor_scroll = getattr(page, "editor_scroll", None)
    layout = page.layout()
    if editor_scroll is None or layout is None or hasattr(page, "left_sidebar_tabs"):
        return
    idx = layout.indexOf(editor_scroll)
    if idx < 0:
        return

    # 在几何选区顶部加入一句白话定位说明，帮新用户一眼明白这一页是干嘛的
    inner = editor_scroll.widget()
    hint: QLabel | None = None
    if inner is not None and inner.layout() is not None:
        hint = QLabel(
            "本页用于选定五轴打印的几何对象（如轮毂/叶片/边/面）；"
            "常规层高、线宽、速度、支撑与风扇请直接点上方【② 打印工艺】选项卡。",
            inner,
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(
            "background:#F4F6F8;border:1px solid #C6CCD4;color:#2A3138;"
            "padding:5px 7px;font-size:12px;"
        )
        inner.layout().insertWidget(0, hint)

    def _sync_to_page(settings: ProcessGCodeSettings, vals: dict[str, float]) -> None:
        window.process_gcode_settings = settings
        spins_map = getattr(page, "_spins", None) or getattr(page, "spins", None)
        if isinstance(spins_map, dict):
            for key, val in vals.items():
                sp = spins_map.get(key)
                if sp is not None and hasattr(sp, "setValue"):
                    sp.setValue(val)
        for attr, key in (
            ("layer_height_spin", "layer_height_mm"),
            ("bead_width_spin", "bead_width_mm"),
            ("feedrate_spin", "feedrate_mm_min"),
            ("travel_feedrate_spin", "travel_feedrate_mm_min"),
        ):
            spin = getattr(page, attr, None)
            if spin is not None and hasattr(spin, "setValue"):
                spin.setValue(vals[key])

    tabs = QTabWidget(page)
    tabs.setMinimumWidth(420)
    tabs.setMaximumWidth(500)
    layout.takeAt(idx)
    editor_scroll.setMinimumWidth(0)
    editor_scroll.setMaximumWidth(16777215)
    craft_panel = PrintCraftPanel(
        tabs,
        getattr(window, "process_gcode_settings", ProcessGCodeSettings()),
        getattr(window, "language", "zh"),
        on_changed=_sync_to_page,
    )
    tabs.addTab(editor_scroll, "① 几何选区")
    tabs.addTab(craft_panel, "② 打印工艺")
    tabs.setCurrentIndex(1 if default_craft_tab else 0)
    layout.insertWidget(idx, tabs, 0)
    page.left_sidebar_tabs = tabs
    page.craft_panel = craft_panel
    page._geometry_hint_label = hint
    retranslate_docked_sidebar(page, getattr(window, "language", "zh"))
    # Apply remembered last-used craft parameters into the docked workbench spins on startup.
    craft_panel._notify_workbench_callback()


def retranslate_docked_sidebar(page: Any, language: str) -> None:
    """Update docked ① Geometry / ② Print Process tabs, hint label, and craft panel language."""
    is_en = str(language).lower().startswith("en")
    tabs = getattr(page, "left_sidebar_tabs", None)
    if tabs is not None and tabs.count() >= 2:
        tabs.setTabText(0, "① Geometry" if is_en else "① 几何选区")
        tabs.setTabText(1, "② Print Process" if is_en else "② 打印工艺")
    hint = getattr(page, "_geometry_hint_label", None)
    if hint is not None:
        hint.setText(
            "Select the 5-axis geometry (hub/blades/edges/faces) on this tab; "
            "switch to [② Print Process] above for layer height, line width, speed, adhesion, and cooling."
            if is_en
            else "本页用于选定五轴打印的几何对象（如轮毂/叶片/边/面）；"
            "常规层高、线宽、速度、支撑与风扇请直接点上方【② 打印工艺】选项卡。"
        )
    craft = getattr(page, "craft_panel", None)
    if craft is not None and hasattr(craft, "set_language"):
        craft.set_language(language)


def _fill_combo(
    combo: QComboBox,
    profiles: list[Any],
    active_snapshot: Any | None,
    language: str = "zh",
) -> None:
    combo.clear()
    active_id = None if active_snapshot is None else str(getattr(active_snapshot, "resource_id", ""))
    selected = 0
    for idx, p in enumerate(profiles):
        pid = str(getattr(p, "profile_id", None) or getattr(p, "resource_id", ""))
        raw_name = str(getattr(p, "display_name", None) or getattr(p, "name", None) or pid)
        name = _split_bilingual_name(raw_name, language)
        combo.addItem(name, pid)
        if active_id and pid == active_id:
            selected = idx
    if profiles:
        combo.setCurrentIndex(selected)


def _triple_row(a: QDoubleSpinBox, b: QDoubleSpinBox, c: QDoubleSpinBox) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    for box in (a, b, c):
        lay.addWidget(box)
    return w


# Backward-compatible alias for external imports.
ModelImportLandingPage = Step1ModelPage

__all__ = [
    "ModelImportLandingPage",
    "PrintCraftPanel",
    "ProcessSettingsDialog",
    "SlicingModeBar",
    "Step1ModelPage",
    "Step2HardwarePage",
    "Step3CoordinatesPage",
    "dock_craft_panel_into_workbench",
    "retranslate_docked_sidebar",
]
