"""Industrial Win2000 x Cerulean startup splash card for 5AxisSclicer."""

from __future__ import annotations

import re
import time
from pathlib import Path

from PyQt5.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PyQt5.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen, QPixmap, QPolygonF
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .theme import LIGHT_THEME

_SPLASH_WIDTH = 560
_SPLASH_HEIGHT = 304
_HERO_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "splash_hero.png"

_STAGE_TEXTS: dict[str, dict[str, str]] = {
    "zh": {
        "subtitle": "五轴增材切片工作台",
        "init": "正在初始化运行环境...",
        "math": "正在加载数值计算引擎...",
        "render": "正在加载三维渲染引擎 (VTK / OpenGL)...",
        "cad_ocp": "正在加载 CAD 几何内核 (OCP)...",
        "cad_cq": "正在加载参数化建模内核 (CadQuery)...",
        "kinematics": "正在加载五轴运动学与仿真模块...",
        "workbench": "正在构建五轴切片工作台...",
        "viewport": "正在初始化三维视口...",
        "ready": "准备就绪",
    },
    "zh_TW": {
        "subtitle": "五軸增材切片工作台",
        "init": "正在初始化執行環境...",
        "math": "正在載入數值計算引擎...",
        "render": "正在載入三維渲染引擎 (VTK / OpenGL)...",
        "cad_ocp": "正在載入 CAD 幾何核心 (OCP)...",
        "cad_cq": "正在載入參數化建模核心 (CadQuery)...",
        "kinematics": "正在載入五軸運動學與模擬模組...",
        "workbench": "正在建構五軸切片工作台...",
        "viewport": "正在初始化三維視口...",
        "ready": "準備就緒",
    },
    "en": {
        "subtitle": "5-Axis Additive Workbench",
        "init": "Initializing runtime environment...",
        "math": "Loading numerical math engine...",
        "render": "Loading 3D render engine (VTK / OpenGL)...",
        "cad_ocp": "Loading CAD geometry kernel (OCP)...",
        "cad_cq": "Loading parametric CAD kernel (CadQuery)...",
        "kinematics": "Loading 5-axis kinematics & simulation...",
        "workbench": "Building 5-axis slicing workbench...",
        "viewport": "Initializing 3D viewports...",
        "ready": "Ready",
    },
}


def _short_version() -> str:
    """Return a clean major.minor display version without dev/git suffixes."""
    match = re.match(r"^(\d+\.\d+)", str(__version__).strip())
    return f"V{match.group(1)}" if match else "V3.0"


def splash_text(language: str, key: str) -> str:
    """Return localized splash card text for *language* and *key*."""
    table = _STAGE_TEXTS.get(language)
    if table is None:
        table = _STAGE_TEXTS["zh"] if language.startswith("zh") else _STAGE_TEXTS["en"]
    return table.get(key, _STAGE_TEXTS["en"].get(key, key))


class _BrandEmblem(QWidget):
    """Crisp geometric 5-axis cube emblem in Win2000 monochrome + cerulean."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(42, 42)

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        cx, cy = 21.0, 21.0
        r = 16.0
        dx = r * 0.866
        dy = r * 0.5
        top = QPointF(cx, cy - r)
        right_top = QPointF(cx + dx, cy - dy)
        right_bot = QPointF(cx + dx, cy + dy)
        bot = QPointF(cx, cy + r)
        left_bot = QPointF(cx - dx, cy + dy)
        left_top = QPointF(cx - dx, cy - dy)
        center = QPointF(cx, cy)

        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#F2F3F5"))
        painter.drawPolygon(QPolygonF([top, right_top, center, left_top]))
        painter.setBrush(QColor("#D8DDE3"))
        painter.drawPolygon(QPolygonF([left_top, center, bot, left_bot]))
        painter.setBrush(QColor(LIGHT_THEME.primary))
        painter.drawPolygon(QPolygonF([center, right_top, right_bot, bot]))

        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor("#111418"), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        painter.drawPolygon(QPolygonF([top, right_top, right_bot, bot, left_bot, left_top]))
        painter.setPen(QPen(QColor("#111418"), 1.2))
        painter.drawLine(left_top, center)
        painter.drawLine(right_top, center)
        painter.drawLine(center, bot)

        painter.setPen(QPen(QColor("#FFFFFF"), 1.3))
        painter.drawLine(QPointF(cx + 3.2, cy + 1.0), QPointF(cx + 10.6, cy - 3.2))
        painter.drawLine(QPointF(cx + 3.2, cy + 5.2), QPointF(cx + 10.6, cy + 1.0))
        painter.drawLine(QPointF(cx + 3.2, cy + 9.4), QPointF(cx + 10.6, cy + 5.2))


class _HeroCanvas(QWidget):
    """White CAD grid canvas displaying branding on left and 3D impeller on right."""

    def __init__(self, language: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._language = language
        self._hero_pixmap = self._load_hero_pixmap()
        self._build_left_brand()

    def _load_hero_pixmap(self) -> QPixmap:
        if not _HERO_IMAGE_PATH.is_file():
            return QPixmap()
        return QPixmap(str(_HERO_IMAGE_PATH))

    def _build_left_brand(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(24, 14, 18, 14)
        layout.setSpacing(12)

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(12)
        left.addStretch(1)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(0, 0, 0, 0)
        brand_row.setSpacing(12)
        brand_row.addWidget(_BrandEmblem(self), 0, Qt.AlignVCenter)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 0, 0, 0)
        title_col.setSpacing(2)

        title_label = QLabel("5AxisSclicer", self)
        title_label.setStyleSheet(
            "color: #111418; font-size: 22px; font-weight: 700; letter-spacing: 0.2px;"
        )
        subtitle_label = QLabel(splash_text(self._language, "subtitle"), self)
        subtitle_label.setStyleSheet("color: #4E555E; font-size: 13px; font-weight: 500;")
        title_col.addWidget(title_label)
        title_col.addWidget(subtitle_label)
        brand_row.addLayout(title_col)
        brand_row.addStretch(1)
        left.addLayout(brand_row)

        badge_row = QHBoxLayout()
        badge_row.setContentsMargins(0, 0, 0, 0)
        badge_row.setSpacing(0)
        badge = QLabel(f"{_short_version()}  ·  XYZAC 5-Axis", self)
        badge.setStyleSheet(
            "background-color: #F4F5F7;"
            "color: #145562;"
            "font-family: 'Consolas', 'Courier New', monospace;"
            "font-size: 11px;"
            "font-weight: 700;"
            "padding: 4px 10px;"
            "border-top: 1px solid #FFFFFF;"
            "border-left: 1px solid #FFFFFF;"
            "border-right: 1px solid #8C929A;"
            "border-bottom: 1px solid #8C929A;"
        )
        badge_row.addWidget(badge, 0, Qt.AlignLeft)
        badge_row.addStretch(1)
        left.addLayout(badge_row)
        left.addStretch(1)

        layout.addLayout(left, 1)
        spacer = QWidget(self)
        spacer.setFixedWidth(244)
        spacer.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        layout.addWidget(spacer, 0)

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))
        self._draw_cad_grid(painter)
        self._draw_hero_artwork(painter)

    def _draw_cad_grid(self, painter: QPainter) -> None:
        step = 20
        width, height = self.width(), self.height()
        painter.setPen(QPen(QColor("#F1F3F6"), 1))
        for x in range(step, width, step):
            painter.drawLine(x, 0, x, height)
        for y in range(step, height, step):
            painter.drawLine(0, y, width, y)
        painter.setPen(QPen(QColor("#E3E7EC"), 1))
        for x in range(step * 4, width, step * 4):
            for y in range(step * 4, height, step * 4):
                painter.drawLine(x - 3, y, x + 3, y)
                painter.drawLine(x, y - 3, x, y + 3)

    def _draw_hero_artwork(self, painter: QPainter) -> None:
        if self._hero_pixmap.isNull():
            self._draw_fallback_geometry(painter)
            return
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        box = QRect(self.width() - 252, 8, 236, self.height() - 16)
        dpr = max(1.0, float(self.devicePixelRatioF()))
        scaled = self._hero_pixmap.scaled(
            int(box.width() * dpr),
            int(box.height() * dpr),
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(dpr)
        draw_w = int(round(scaled.width() / dpr))
        draw_h = int(round(scaled.height() / dpr))
        x = box.x() + (box.width() - draw_w) // 2
        y = box.y() + (box.height() - draw_h) // 2
        painter.drawPixmap(x, y, scaled)

    def _draw_fallback_geometry(self, painter: QPainter) -> None:
        painter.setRenderHint(QPainter.Antialiasing, True)
        center = QPointF(self.width() - 125.0, self.height() * 0.52)
        for radius, color in ((62.0, "#B8C0C8"), (46.0, "#1C7383"), (24.0, "#4E555E")):
            painter.setPen(QPen(QColor(color), 1.6))
            painter.drawEllipse(QRectF(center.x() - radius, center.y() - radius * 0.65, radius * 2, radius * 1.3))


class _BevelProgressBar(QWidget):
    """Crisp Win2000 sunken-bevel progress bar with cerulean fill."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value = 0
        self.setFixedHeight(12)

    def value(self) -> int:
        return self._value

    def set_value(self, percent: int) -> None:
        clamped = max(0, min(100, int(percent)))
        if clamped != self._value:
            self._value = clamped
            self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        w, h = self.width(), self.height()
        painter.fillRect(0, 0, w, h, QColor("#FFFFFF"))
        painter.setPen(QPen(QColor("#7C828A"), 1))
        painter.drawLine(0, 0, w - 1, 0)
        painter.drawLine(0, 0, 0, h - 1)
        painter.setPen(QPen(QColor("#E2E5E9"), 1))
        painter.drawLine(0, h - 1, w - 1, h - 1)
        painter.drawLine(w - 1, 0, w - 1, h - 1)

        inner_w = max(0, w - 4)
        fill_w = int(round(inner_w * (self._value / 100.0)))
        if fill_w > 0:
            painter.fillRect(2, 2, fill_w, h - 4, QColor(LIGHT_THEME.primary))
            painter.fillRect(2, 2, fill_w, 2, QColor("#3699AA"))


class StartupSplashCard(QWidget):
    """Minimalist industrial startup splash card matching 5AxisSclicer's Win2000 theme."""

    def __init__(self, language: str = "zh", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._language = language
        self._start_time = time.perf_counter()
        self._cancelled = False
        self._drag_offset: QPoint | None = None
        self._progress = 0

        self.setWindowTitle("5AxisSclicer Launcher")
        self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setFixedSize(_SPLASH_WIDTH, _SPLASH_HEIGHT)
        self.setStyleSheet(f"QWidget {{ font-family: {LIGHT_THEME.ui_font_family}; }}")

        self._build_layout()
        self._center_on_screen()

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(100)
        self._elapsed_timer.timeout.connect(self._refresh_metrics)
        self._elapsed_timer.start()

        self.set_stage(4, splash_text(self._language, "init"))

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    @property
    def progress_value(self) -> int:
        return self._progress

    @property
    def stage_text(self) -> str:
        return self.stage_label.text()

    def _build_layout(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(0)

        accent = QFrame(self)
        accent.setFixedHeight(3)
        accent.setStyleSheet(f"background-color: {LIGHT_THEME.primary}; border: 0;")
        root.addWidget(accent)

        root.addWidget(self._build_header_bar())
        root.addWidget(_HeroCanvas(self._language, self), 1)
        root.addWidget(self._build_footer_bar())

    def _build_header_bar(self) -> QFrame:
        bar = QFrame(self)
        bar.setObjectName("splashHeader")
        bar.setFixedHeight(30)
        bar.setStyleSheet(
            "QFrame#splashHeader { background-color: #F4F5F7; border-bottom: 1px solid #C6CBD2; }"
        )
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(12, 0, 6, 0)
        layout.setSpacing(4)

        caption = QLabel(f"5AxisSclicer Workbench · {_short_version()}", bar)
        caption.setStyleSheet("background: transparent; color: #4E555E; font-size: 11px;")
        layout.addWidget(caption)
        layout.addStretch(1)

        btn_style = (
            "QPushButton {"
            "  background-color: transparent;"
            "  border: 1px solid transparent;"
            "  color: #3A4048;"
            "  font-size: 13px;"
            "  font-weight: 600;"
            "  padding: 0px;"
            "}"
            "QPushButton:hover {"
            "  background-color: #E8F3F5;"
            "  border: 1px solid #1C7383;"
            "  color: #145562;"
            "}"
        )
        self.minimize_button = QPushButton("—", bar)
        self.minimize_button.setFixedSize(26, 20)
        self.minimize_button.setStyleSheet(btn_style)
        self.minimize_button.setCursor(Qt.PointingHandCursor)
        self.minimize_button.clicked.connect(self.showMinimized)

        self.close_button = QPushButton("×", bar)
        self.close_button.setFixedSize(26, 20)
        self.close_button.setStyleSheet(
            btn_style
            + "QPushButton:hover { background-color: #FDECE9; border: 1px solid #C84B31; color: #C84B31; }"
        )
        self.close_button.setCursor(Qt.PointingHandCursor)
        self.close_button.clicked.connect(self.cancel_startup)

        layout.addWidget(self.minimize_button)
        layout.addWidget(self.close_button)
        return bar

    def _build_footer_bar(self) -> QFrame:
        footer = QFrame(self)
        footer.setObjectName("splashFooter")
        footer.setFixedHeight(64)
        footer.setStyleSheet(
            "QFrame#splashFooter { background-color: #F2F3F5; border-top: 1px solid #B0B5BC; }"
        )
        layout = QVBoxLayout(footer)
        layout.setContentsMargins(16, 10, 16, 12)
        layout.setSpacing(8)

        info_row = QHBoxLayout()
        info_row.setContentsMargins(0, 0, 0, 0)
        info_row.setSpacing(8)

        dot = QFrame(footer)
        dot.setFixedSize(7, 7)
        dot.setStyleSheet(f"background-color: {LIGHT_THEME.primary}; border: 0;")

        self.stage_label = QLabel("", footer)
        self.stage_label.setStyleSheet(
            "background: transparent; color: #111418; font-size: 12px; font-weight: 700;"
        )

        self.metrics_label = QLabel("0%  ·  00.0 s", footer)
        self.metrics_label.setStyleSheet(
            "background: transparent; color: #4E555E;"
            "font-family: 'Consolas', 'Courier New', monospace;"
            "font-size: 11px; font-weight: 600;"
        )

        info_row.addWidget(dot, 0, Qt.AlignVCenter)
        info_row.addWidget(self.stage_label, 1)
        info_row.addWidget(self.metrics_label, 0)
        layout.addLayout(info_row)

        self.progress_bar = _BevelProgressBar(footer)
        layout.addWidget(self.progress_bar)
        return footer

    def _center_on_screen(self) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = geo.x() + (geo.width() - self.width()) // 2
        y = geo.y() + (geo.height() - self.height()) // 2
        self.move(x, y)

    def _refresh_metrics(self) -> None:
        elapsed = max(0.0, time.perf_counter() - self._start_time)
        self.metrics_label.setText(f"{self._progress}%  ·  {elapsed:04.1f} s")

    def set_stage(self, percent: int, message: str) -> None:
        """Update progress bar, stage message, and elapsed timer immediately."""
        self._progress = max(0, min(100, int(percent)))
        self.progress_bar.set_value(self._progress)
        self.stage_label.setText(message)
        self._refresh_metrics()
        self.repaint()

    def cancel_startup(self) -> None:
        """Mark startup cancelled by user and close the splash card."""
        self._cancelled = True
        self._elapsed_timer.stop()
        self.close()

    def finish(self) -> None:
        """Stop timers and dismiss the splash card cleanly."""
        self._elapsed_timer.stop()
        self.close()

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        w, h = self.width(), self.height()
        painter.fillRect(self.rect(), QColor("#F2F3F5"))
        # Outer dark frame + inner Win2000 3D bevel highlight/shadow.
        painter.setPen(QPen(QColor("#4A5058"), 1))
        painter.drawRect(0, 0, w - 1, h - 1)
        painter.setPen(QPen(QColor("#FFFFFF"), 1))
        painter.drawLine(1, 1, w - 2, 1)
        painter.drawLine(1, 1, 1, h - 2)
        painter.setPen(QPen(QColor("#7C828A"), 1))
        painter.drawLine(1, h - 2, w - 2, h - 2)
        painter.drawLine(w - 2, 1, w - 2, h - 2)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if self._drag_offset is not None and bool(event.buttons() & Qt.LeftButton):
            self.move(event.globalPos() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        self._drag_offset = None
        event.accept()


__all__ = ["StartupSplashCard", "splash_text"]
