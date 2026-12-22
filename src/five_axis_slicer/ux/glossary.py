"""Hover-tooltip glossary with animated GIF schematics for 5-axis additive manufacturing.

五轴增材制造术语悬浮词条解释模块（带动态 GIF 示意图）：
- 覆盖所有工作台（平面/曲线/自由曲面/回转/管状）及工艺参数弹窗的每一个参数项；
- 鼠标悬停在参数名或右侧输入框上时，自动弹出 Win2000 浅黄图文卡片（标题 + 大白话说明 + 动态 GIF 示意）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PyQt5.QtCore import QEvent, QObject, QPoint, Qt
from PyQt5.QtGui import QCursor, QMovie
from PyQt5.QtWidgets import (
    QApplication,
    QFormLayout,
    QFrame,
    QLabel,
    QVBoxLayout,
    QWidget,
)

_GIF_DIR = Path(__file__).resolve().parent / "glossary_gifs"


@dataclass(frozen=True)
class GlossaryEntry:
    """Single bilingual glossary term with an optional animated GIF illustration."""

    keywords: tuple[str, ...]
    title_zh: str
    desc_zh: str
    title_en: str
    desc_en: str
    gif_name: str | None = None


TERM_GLOSSARY: tuple[GlossaryEntry, ...] = (
    # --- 1. 通用切片几何与挤出核心 ---
    GlossaryEntry(
        ("道宽", "线宽", "挤出宽", "Bead width", "Line Width"),
        "道宽 / 挤出线宽 (mm)",
        "单道熔融塑料丝压扁后的宽度。通常设为喷嘴口径的 100%~115%（0.4 mm 喷嘴常用 0.40~0.45 mm），过宽易溢料，过窄易分层。",
        "Bead / Line Width (mm)",
        "Width of a single extruded track (typically 100–115% of nozzle diameter).",
        "bead_width.gif",
    ),
    GlossaryEntry(
        ("层高", "Layer height", "First Layer", "首层层高"),
        "层高 (mm)",
        "每层堆叠的垂直厚度。一般不超过喷嘴口径的 75%（0.4 mm 喷嘴常用 0.15~0.28 mm），越小表面越细腻但打印时间越长。",
        "Layer Height (mm)",
        "Thickness of each deposited layer; smaller gives finer detail but takes longer.",
        "layer_height.gif",
    ),
    GlossaryEntry(
        ("横向道间距", "填充间距", "径向道间距", "接触层间距", "支撑线间距", "spacing"),
        "道间距 / 填充间距 (mm)",
        "相邻两条打印路径中心线之间的距离。实心填充时通常等于道宽（如 0.40 mm）；稀疏填充或支撑时可适当加大。",
        "Track / Line Spacing (mm)",
        "Center-to-center distance between adjacent extruded tracks.",
        "bead_width.gif",
    ),
    GlossaryEntry(
        ("横向道数", "径向道数", "偏置圈数", "外墙圈数", "薄壁最大道数", "Wall Loops", "pass"),
        "道数 / 外墙圈数",
        "沿壁厚或轮廓方向并行打印的丝道数量。增加圈数可显著提高零件强度，但会增加耗时与耗材。",
        "Track / Wall Loop Count",
        "Number of parallel perimeter/lateral passes; more loops increase strength.",
        "bead_width.gif",
    ),
    GlossaryEntry(
        ("壁厚", "Wall thickness"),
        "目标壁厚 (mm)",
        "薄壁结构期望打印出来的总墙厚，软件会按道宽自动换算需要走几道。",
        "Target Wall Thickness (mm)",
        "Desired thin-wall thickness; automatically subdivided by bead width.",
        "bead_width.gif",
    ),
    GlossaryEntry(
        ("沉积进给", "打印速度", "进给 (mm/min)", "Deposition feed", "Print Speed"),
        "沉积进给 / 打印速度",
        "喷嘴一边挤出材料一边移动的速度。越慢层间熔合越牢、五轴转台越稳；注意单位区分 mm/min 与 mm/s（1200 mm/min = 20 mm/s）。",
        "Deposition Feedrate / Print Speed",
        "Nozzle travel speed while extruding (note: 1200 mm/min = 20 mm/s).",
        "feedrate_travel.gif",
    ),
    GlossaryEntry(
        ("空移进给", "空移速度", "Travel feed", "Travel Speed"),
        "空移进给 / 空移速度",
        "喷嘴停止挤出、在两个打印区域之间快速转移时的移动速度。适当加快可减少滴料拉丝。",
        "Travel Feedrate / Speed",
        "Non-extruding rapid transit speed between regions; faster reduces oozing.",
        "feedrate_travel.gif",
    ),
    GlossaryEntry(
        ("首层速度", "First-Layer Speed"),
        "首层速度倍率",
        "打印第 1 层时的速度缩放比例（如 0.50 = 降速一半），放慢首层可让模型牢牢粘在热床上。",
        "First-Layer Speed Factor",
        "Speed multiplier for layer 1 (e.g. 0.5x) to improve bed adhesion.",
        "adhesion_seam.gif",
    ),
    GlossaryEntry(
        ("回抽擦嘴", "Wipe"),
        "回抽擦嘴距离 (mm)",
        "收尾回抽后喷嘴沿已打印轮廓再空滑一小段距离，把嘴尖残留拉丝抹平，减少表面疙瘩。",
        "Wipe-on-Retract Distance (mm)",
        "Short nozzle wipe along the finished perimeter after retracting to hide seams.",
        "adhesion_seam.gif",
    ),
    GlossaryEntry(
        ("回抽", "Retract"),
        "回抽长度 (mm)",
        "喷嘴空移前将耗材往回拉的距离，用来给热端泄压防滴料拉丝（近程挤出机常用 0.6~1.5 mm）。",
        "Retraction Length (mm)",
        "Filament pulled back before travel moves to prevent stringing and oozing.",
        "retract_zhop.gif",
    ),
    GlossaryEntry(
        ("抬刀", "Z-hop", "安全净空", "安全连接间隙", "clearance"),
        "空移抬刀 / 安全间隙 (mm)",
        "喷嘴空移或跨叶片转移时沿安全方向抬起/外扩的距离，防止喷嘴撞击或刮伤已打印部分。",
        "Z-Hop / Safe Clearance (mm)",
        "Extra lift or radial clearance during rapid travels to avoid collisions.",
        "retract_zhop.gif",
    ),
    GlossaryEntry(
        ("层间停留", "dwell"),
        "层间停留时间 (s)",
        "每打完一层后喷嘴暂停的秒数，让薄壁或小面积热塑料有时间冷却固化再打下一层。",
        "Inter-Layer Dwell (s)",
        "Pause between layers so small regions cool before the next layer.",
        "layer_height.gif",
    ),
    GlossaryEntry(
        ("层数", "Layer count"),
        "堆叠层数",
        "沿生长方向总共要堆叠打印的层数，总高度 ≈ 层数 × 层高。",
        "Layer Count",
        "Total number of stacked layers along the build direction.",
        "layer_height.gif",
    ),
    # --- 2. 曲线 / 自由曲面 / 五轴姿态 ---
    GlossaryEntry(
        ("中心轮毂", "Hub"),
        "中心轮毂体",
        "风扇或叶轮中间的圆柱/轴芯部分。打印时会先打中心轮毂，再以轮毂为基底五轴倾斜生长外围叶片。",
        "Central Hub Body",
        "Central core printed first; outer blades then grow radially from it.",
        "hub_blades.gif",
    ),
    GlossaryEntry(
        ("周围叶片", "叶片体", "Blades"),
        "周围叶片体",
        "环绕在中心轮毂四周的多个叶片实体。勾选后软件会自动匹配每个叶片贴近轮毂的根面与外端面。",
        "Surrounding Blade Bodies",
        "Outer blades grown synchronously around the hub using 5-axis tilt.",
        "hub_blades.gif",
    ),
    GlossaryEntry(
        ("法向来源", "Normal source"),
        "法向来源（喷嘴倾斜依据）",
        "决定打印时喷嘴朝哪个方向倾斜（法向 = 垂直于打印表面的方向）。\n"
        "• 明确邻面：喷嘴自动垂直于参考面；\n"
        "• 指定法向：全程固定沿某个向量打印。",
        "Normal Source (Nozzle Tilt Basis)",
        "Determines how 5-axis nozzle orientation is computed along the path.",
        "normal_tilt.gif",
    ),
    GlossaryEntry(
        ("法向邻面", "Adjacent face"),
        "法向邻面 ID",
        "用来决定喷嘴姿态的参考表面 ID。将【选取类型】切到“面”后在右侧 3D 模型上点击对应面即可自动填入。",
        "Adjacent Reference Face ID",
        "Reference CAD face defining local surface normals for nozzle tilt.",
        "normal_tilt.gif",
    ),
    GlossaryEntry(
        ("指定法向", "Specified normal"),
        "指定法向 (X, Y, Z)",
        "手动指定喷嘴朝向向量（逗号分隔）。例如 0,0,1 表示垂直向上（传统三轴姿态）；1,0,0 表示朝 +X 侧向生长。",
        "Specified Normal Vector (X, Y, Z)",
        "Fixed nozzle orientation vector (e.g. 0,0,1 for standard vertical Z+).",
        "normal_tilt.gif",
    ),
    GlossaryEntry(
        ("有向边链", "Edge chain", "Directed edge"),
        "有向边链（打印骨架）",
        "首尾相连组成打印轨迹的模型边线 ID（逗号分隔）。把【选取类型】设为“边”后在 3D 视图中依次点选即可。",
        "Directed Edge Chain",
        "Ordered model edge IDs defining the curve deposition spine.",
        "arc_sampling.gif",
    ),
    GlossaryEntry(
        ("反向标志", "Reverse flag"),
        "反向标志 (0 / 1)",
        "控制每条边的走刀方向：0 = 保持默认方向，1 = 反向走刀（数量需与边链一一对应）。",
        "Reverse Flags (0 / 1)",
        "Per-edge direction flags (0 = default, 1 = reversed).",
        "arc_sampling.gif",
    ),
    GlossaryEntry(
        ("弧长采样步长", "采样步长", "Sampling step", "螺旋每圈采样数"),
        "弧长采样步长 (mm)",
        "沿曲线/曲面每隔多少毫米取一个插补点。越小路径越圆滑，但点数多、计算慢；常用 0.2~2.0 mm。",
        "Arc-Length Sampling Step (mm)",
        "Spacing between consecutive interpolated points along curved paths.",
        "arc_sampling.gif",
    ),
    GlossaryEntry(
        ("弦误差", "Chord error"),
        "弦误差 / 逼近公差 (mm)",
        "用折线段逼近真实圆弧或曲面时允许的最大几何偏差。越小越贴近 CAD 原曲面，常用 0.02~0.10 mm。",
        "Chord Error Tolerance (mm)",
        "Max geometric deviation between straight segments and the true CAD curve.",
        "arc_sampling.gif",
    ),
    GlossaryEntry(
        ("链连接容差", "Chain tolerance"),
        "链连接容差 (mm)",
        "判断相邻两条模型边是否“首尾相接”的允许微小缝隙（常用 0.01~0.05 mm）。",
        "Chain Connection Tolerance (mm)",
        "Maximum gap allowed when stitching adjacent edges into one continuous chain.",
        "arc_sampling.gif",
    ),
    GlossaryEntry(
        ("受限面组", "Bounded face"),
        "受限面组 ID",
        "限定刀路只在指定的 CAD 表面范围内生成，超出面边界的轨迹会被自动裁剪。",
        "Bounded Face IDs",
        "Restricts generated toolpaths to lie inside the chosen CAD faces.",
        "normal_tilt.gif",
    ),
    GlossaryEntry(
        ("曲面实体生长方式", "Surface-solid growth"),
        "曲面实体生长方式",
        "• 沿侧面厚度叠层：从实体一侧表面逐层叠到另一侧；\n"
        "• 从根边向外生长：像扇叶一样从轮毂根部同步向外长出。",
        "Surface-Solid Growth Strategy",
        "Choose between stacking across wall thickness or growing outward from hub roots.",
        "hub_blades.gif",
    ),
    # --- 3. 操作管理与 3D 视口 ---
    GlossaryEntry(
        ("Viewer 选取类型", "Pick kind", "选取类型"),
        "3D 视口选取类型",
        "控制你在右侧 3D 模型上用鼠标点击时，选中的是“边”、“面”、“实体”还是“顶点”。",
        "3D Viewer Pick Mode",
        "Sets whether clicking the 3D viewport picks edges, faces, bodies, or vertices.",
        "normal_tilt.gif",
    ),
    GlossaryEntry(
        ("新建操作类型", "operation type"),
        "新建操作类型",
        "选择本次切片采用的算法模式（例如：径向实体用于轮毂+叶片，曲面贴合用于覆层，薄壁用于空心壳体）。",
        "Operation Strategy Type",
        "Algorithm mode for this slicing operation (Radial Solid, Surface, Thin Wall, etc.).",
        "hub_blades.gif",
    ),
    GlossaryEntry(
        ("现有操作", "Existing operation"),
        "现有操作列表",
        "当前工作台已创建的切片任务。切换后下方参数区会同步显示该任务的参数，点击顶部【开始切片】即执行当前操作。",
        "Existing Operations",
        "Saved slicing operations in this workbench; selecting one loads its parameters.",
        "layer_height.gif",
    ),
    GlossaryEntry(
        ("实体", "Body"),
        "目标打印实体",
        "指定当前切片操作针对模型里的哪一个实体（Body）生成路径。",
        "Target Solid Body",
        "Selects which CAD solid body this operation slices.",
        "hub_blades.gif",
    ),
    # --- 4. 平面切片与支撑 ---
    GlossaryEntry(
        ("首层 Z", "末层 Z", "First Z", "Last Z"),
        "切片起止高度 Z (mm)",
        "限定平面切片的最低高度（首层 Z）和最高高度（末层 Z），留默认即切完整零件。",
        "Slicing Z Range (mm)",
        "Start and end Z heights for planar slicing.",
        "layer_height.gif",
    ),
    GlossaryEntry(
        ("内部填充密度", "Infill Density"),
        "内部填充密度 (%)",
        "零件内部网格的实心比例：15%~25% 适合普通结构件，100% 为完全实心。",
        "Internal Infill Density (%)",
        "Percentage of internal volume filled (15–25% typical, 100% solid).",
        "bead_width.gif",
    ),
    GlossaryEntry(
        ("支撑悬垂角", "Support angle"),
        "支撑悬垂角 (°)",
        "当模型表面相对水平面的倾斜角大于此阈值（常用 45°）时，自动在下方生成防塌陷支撑。",
        "Support Overhang Angle (°)",
        "Generates support beneath surfaces steeper than this threshold (typically 45°).",
        "overhang_support.gif",
    ),
    GlossaryEntry(
        ("支撑 XY 间隙", "支撑 Z 间隙", "支撑接触层数", "支撑图案", "Support"),
        "支撑间隙与接触层",
        "支撑结构与模型本体之间留出的微小剥离缝隙（XY/Z 间隙）和顶面接触层，间隙越大越好拆但悬垂面越粗糙。",
        "Support Gaps & Interface",
        "Clearance between support and part for clean breakaway removal.",
        "overhang_support.gif",
    ),
    # --- 5. 回转工作台 ---
    GlossaryEntry(
        ("螺距", "Pitch"),
        "回转螺距 (mm/rev)",
        "回转轴每旋转一整圈（360°），喷嘴沿轴向前进的距离，决定螺旋纹路的疏密。",
        "Helical Pitch (mm/rev)",
        "Axial advance per full 360° revolution during rotary spiral printing.",
        "rotary_spiral.gif",
    ),
    GlossaryEntry(
        ("回转轴", "轴原点", "轴单位方向", "零角方向", "正回转方向", "回转表面", "轮廓边"),
        "回转轴与参考几何",
        "定义回转件的中心旋转轴线、零度起始方向以及旋转正方向（右手螺旋法则）。",
        "Rotary Axis & Reference Geometry",
        "Defines the rotation centerline, zero-angle reference, and positive spin direction.",
        "rotary_spiral.gif",
    ),
    GlossaryEntry(
        ("轴向起点", "轴向终点", "起始半径", "终止半径", "轴向步距", "局部角区间", "区域展开方向", "起始角", "终止/展开角", "回转角速度", "角度采样步长", "路径回转方向", "不足一道宽策略"),
        "回转范围与步进参数",
        "控制回转打印的轴向起止范围、径向半径区间、角度展开范围以及每步旋转的角度分辨率。",
        "Rotary Range & Stepping",
        "Axial, radial, and angular bounds plus sampling resolution for rotary paths.",
        "rotary_spiral.gif",
    ),
    # --- 6. 工艺细节与硬件/坐标 ---
    GlossaryEntry(
        ("接缝位置", "Seam Position"),
        "Z 接缝位置",
        "每层外墙闭合起止点的排布策略：对齐（成一条直线方便打磨）、最锐角（藏在拐角最隐蔽）、随机（打散隐藏）。",
        "Z-Seam Placement",
        "Controls where layer start/stop points align (Aligned, Sharpest Corner, Random).",
        "adhesion_seam.gif",
    ),
    GlossaryEntry(
        ("首层粘附", "裙边", "Adhesion", "Skirt", "Brim"),
        "首层粘附 (Skirt / Brim)",
        "• Skirt（裙边）：在零件外围画几圈不接触模型的线，提前排料稳压；\n"
        "• Brim（边缘）：紧贴底层轮廓外扩几圈，增大附着面积防翘边。",
        "Bed Adhesion (Skirt / Brim)",
        "Skirt primes extrusion around the part; Brim adds attached rings against warping.",
        "adhesion_seam.gif",
    ),
    GlossaryEntry(
        ("冷却风扇", "Fan Speed"),
        "冷却风扇转速 (%)",
        "零件吹风冷却力度。PLA 通常开 80%~100%，首层关闭风扇有助于底层牢牢粘住热床。",
        "Part Cooling Fan Speed (%)",
        "Cooling fan duty cycle (PLA typically 80–100%, off on layer 1).",
        "layer_height.gif",
    ),
    GlossaryEntry(
        ("流量倍率", "Flow Ratio"),
        "流量倍率（挤出系数）",
        "整体挤出量缩放倍数（1.00 = 100%）。表面有细缝可微增至 1.02~1.05，过挤出起瘤可降至 0.95~0.98。",
        "Extrusion Flow Ratio",
        "Global extrusion multiplier (1.00 = 100%).",
        "bead_width.gif",
    ),
    GlossaryEntry(
        ("最小层时间", "Min Layer Time"),
        "最小层时间降速 (s)",
        "若某层打印时间短于该秒数，软件自动降速让热塑料充分冷却定型，防止小叶片/尖端过热塌陷。",
        "Minimum Layer Time (s)",
        "Slows down short layers automatically so plastic solidifies cleanly.",
        "layer_height.gif",
    ),
    GlossaryEntry(
        ("喷嘴伸出总长", "喷嘴口径", "Nozzle", "五轴机床", "打印耗材"),
        "硬件与喷嘴碰撞包络",
        "五轴倾斜打印时必须准确填写喷嘴伸出总长与口径，仿真器会据此实时检查喷嘴是否会碰撞叶片或转台。",
        "Hardware & Nozzle Envelope",
        "Nozzle diameter and length define the 5-axis collision envelope during tilted printing.",
        "normal_tilt.gif",
    ),
    GlossaryEntry(
        ("模型基准原点", "Model CS"),
        "模型基准原点 (Model CS)",
        "零件在 CAD 中的基准零点。风扇、叶轮、弯管等旋转件建议保持 (0,0,0) 与真实回转轴对齐。",
        "Model Coordinate Origin (Model CS)",
        "Reference CAD origin; keep (0,0,0) for parts modeled around the rotary axis.",
        "hub_blades.gif",
    ),
    GlossaryEntry(
        ("转台装夹偏置", "转台绕 Z 旋转角", "Placement"),
        "转台装夹偏置与旋转角",
        "零件实际装在五轴转台卡盘上的平移/角度偏差，用于让软件里的虚拟模型与真机装夹完全重合。",
        "Rotary-Table Placement Offset",
        "Physical XYZ/Rz offset of the workpiece mounted on the rotary table.",
        "rotary_spiral.gif",
    ),
)


class _GlossaryPopup(QFrame):
    """Lightweight Win2000 animated hover card (title + plain text + looping GIF).
    轻量级 Win2000 风格悬浮图文卡：标题 + 白话解释 + 动态 GIF 示意图，不抢焦点。
    """

    _instance: _GlossaryPopup | None = None

    @classmethod
    def shared(cls) -> _GlossaryPopup:
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setObjectName("glossaryPopup")
        self.setStyleSheet(
            "QFrame#glossaryPopup {"
            "  background-color: #FFFFFF;"
            "  border-top: 1px solid #FFFFFF;"
            "  border-left: 1px solid #FFFFFF;"
            "  border-right: 2px solid #40464E;"
            "  border-bottom: 2px solid #40464E;"
            "}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(9, 7, 9, 8)
        lay.setSpacing(5)

        self._title = QLabel(self)
        self._title.setStyleSheet(
            "color: #145562; font-weight: 700; font-size: 13px; background: transparent;"
        )
        self._title.setWordWrap(True)

        self._desc = QLabel(self)
        self._desc.setStyleSheet(
            "color: #111111; font-size: 12px; background: transparent;"
        )
        self._desc.setWordWrap(True)
        self._desc.setMaximumWidth(256)

        self._gif_label = QLabel(self)
        self._gif_label.setAlignment(Qt.AlignCenter)
        self._gif_label.setStyleSheet("background: #FFFFFF; border: 1px solid #808080;")
        self._gif_label.setVisible(False)
        self._movie: QMovie | None = None

        lay.addWidget(self._title)
        lay.addWidget(self._desc)
        lay.addWidget(self._gif_label)

    def show_entry(self, entry: GlossaryEntry, language: str, global_pos: QPoint) -> None:
        is_en = language == "en"
        self._title.setText(entry.title_en if is_en else entry.title_zh)
        self._desc.setText(entry.desc_en if is_en else entry.desc_zh)

        if self._movie is not None:
            self._movie.stop()
            self._movie = None
        gif_path = (_GIF_DIR / entry.gif_name) if entry.gif_name else None
        if gif_path is not None and gif_path.is_file():
            movie = QMovie(str(gif_path))
            if movie.isValid():
                self._movie = movie
                self._gif_label.setMovie(movie)
                self._gif_label.setVisible(True)
                movie.start()
            else:
                self._gif_label.setVisible(False)
        else:
            self._gif_label.setVisible(False)

        self.adjustSize()
        pos = QPoint(global_pos.x() + 16, global_pos.y() + 18)
        screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            if pos.x() + self.width() > geo.right():
                pos.setX(max(geo.left(), global_pos.x() - self.width() - 12))
            if pos.y() + self.height() > geo.bottom():
                pos.setY(max(geo.top(), global_pos.y() - self.height() - 12))
        self.move(pos)
        self.show()

    def hide_popup(self) -> None:
        if self._movie is not None:
            self._movie.stop()
        self.hide()


class _GlossaryHoverFilter(QObject):
    """Intercepts QEvent.ToolTip on glossary-bound widgets to show the animated GIF card."""

    def __init__(self, parent: QWidget, entry: GlossaryEntry, language: str) -> None:
        super().__init__(parent)
        self.entry = entry
        self.language = language

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.ToolTip:
            _GlossaryPopup.shared().show_entry(self.entry, self.language, QCursor.pos())
            return True
        if etype in (
            QEvent.Leave,
            QEvent.MouseButtonPress,
            QEvent.Wheel,
            QEvent.FocusOut,
            QEvent.Hide,
        ):
            _GlossaryPopup.shared().hide_popup()
        return super().eventFilter(obj, event)


def lookup_glossary_entry(text: str) -> GlossaryEntry | None:
    """Return the matching GlossaryEntry for *text*, or None."""
    cleaned = text.strip()
    if not cleaned:
        return None
    low = cleaned.lower()
    for entry in TERM_GLOSSARY:
        if any(kw.lower() in low for kw in entry.keywords):
            return entry
    return None


def lookup_glossary_tooltip(text: str, language: str = "zh") -> str | None:
    """Return a formatted plain-language tooltip if *text* matches any glossary term.
    若标签文本命中词典关键词，返回格式化的大白话悬浮解释；否则返回 None。
    """
    entry = lookup_glossary_entry(text)
    if entry is None:
        return None
    if language == "en":
        return f"[{entry.title_en}]\n{entry.desc_en}"
    return f"【{entry.title_zh}】\n{entry.desc_zh}"


def _bind_widget(widget: QWidget, entry: GlossaryEntry, tip: str, language: str) -> None:
    widget.setToolTip(tip)
    old_filter = getattr(widget, "_glossary_hover_filter", None)
    if isinstance(old_filter, _GlossaryHoverFilter):
        old_filter.entry = entry
        old_filter.language = language
        return
    flt = _GlossaryHoverFilter(widget, entry, language)
    widget.installEventFilter(flt)
    widget._glossary_hover_filter = flt  # type: ignore[attr-defined]


def install_glossary_tooltips(root: QWidget, language: str = "zh") -> int:
    """Attach animated hover-tooltip cards to every matching QLabel & paired form field.
    自动扫描 *root* 下所有标签及对应的表单输入框，挂载带动态 GIF 示意的词条解释。
    """
    applied = 0
    matched_labels: dict[int, tuple[GlossaryEntry, str]] = {}
    for label in root.findChildren(QLabel):
        entry = lookup_glossary_entry(label.text())
        if entry is None:
            continue
        tip = (
            f"[{entry.title_en}]\n{entry.desc_en}"
            if language == "en"
            else f"【{entry.title_zh}】\n{entry.desc_zh}"
        )
        _bind_widget(label, entry, tip, language)
        label.setCursor(Qt.WhatsThisCursor)
        matched_labels[id(label)] = (entry, tip)
        applied += 1

    # 同步为 QFormLayout 右侧输入框挂载同一图文悬浮卡
    for form in root.findChildren(QFormLayout):
        for row in range(form.rowCount()):
            lbl_item = form.itemAt(row, QFormLayout.LabelRole)
            fld_item = form.itemAt(row, QFormLayout.FieldRole)
            if lbl_item is None or fld_item is None:
                continue
            lbl_w = lbl_item.widget()
            fld_w = fld_item.widget()
            if isinstance(lbl_w, QLabel) and fld_w is not None and id(lbl_w) in matched_labels:
                entry, tip = matched_labels[id(lbl_w)]
                _bind_widget(fld_w, entry, tip, language)
    return applied


__all__ = [
    "GlossaryEntry",
    "TERM_GLOSSARY",
    "install_glossary_tooltips",
    "lookup_glossary_entry",
    "lookup_glossary_tooltip",
]
