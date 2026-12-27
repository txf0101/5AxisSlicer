"""Game-style slicing progress bar & live status HUD docked below the 3D preview.

游戏加载风格切片进度条与实时状态播报栏（固定在 3D 预览下方）：
- 点击“开始切片”后立即弹出，分阶段播报当前后台正在执行的工作（几何校核 / 路径生成 / G-code 回读校验 / 完成或受阻原因）；
- 内置实时计时器与进度条，运行中支持一键取消，完成后一键跳转【5. 仿真与导出】。
"""

from __future__ import annotations

import time
from typing import Callable

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class SliceProgressHUD(QFrame):
    """Compact Win2000 × Cerulean loading HUD showing live slicing stage, progress, and elapsed time."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        on_cancel: Callable[[], None] | None = None,
        on_go_export: Callable[[], None] | None = None,
        on_export_gcode: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("sliceProgressHud")
        self.setStyleSheet(
            "QFrame#sliceProgressHud {"
            "  background-color: #F6F7F8;"
            "  border-top: 2px solid #B0B5BC;"
            "  border-bottom: 1px solid #D0D4DA;"
            "}"
        )
        self._start_t = 0.0
        self._running = False
        self._stage_tick = 0
        self._has_real_progress = False
        self._soft_cap = 90
        self._spinner_chars = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
        self._default_on_cancel = on_cancel
        self._cancel_override: Callable[[], None] | None = None
        self._language = "zh"
        self._state = "idle"  # idle | slicing | exporting | done | error

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 7, 12, 7)
        root.setSpacing(5)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.stage_label = QLabel("就绪：点击右上角【▶ 开始切片】生成五轴打印路径。", self)
        self.stage_label.setStyleSheet("font-weight:700;color:#111418;font-size:13px;")
        self.stage_label.setWordWrap(True)

        self.elapsed_label = QLabel("", self)
        self.elapsed_label.setStyleSheet("color:#4E555E;font-family:Consolas,monospace;font-size:12px;")

        self.cancel_btn = QPushButton("取消切片", self)
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._handle_cancel_clicked)

        self.export_btn = QPushButton("前往：5. 仿真与导出 →", self)
        self.export_btn.setObjectName("primaryButton")
        self.export_btn.setVisible(False)
        if on_go_export is not None:
            self.export_btn.clicked.connect(on_go_export)

        top.addWidget(self.stage_label, 1)
        top.addWidget(self.elapsed_label, 0)
        top.addWidget(self.cancel_btn, 0)
        top.addWidget(self.export_btn, 0)
        root.addLayout(top)

        bot = QHBoxLayout()
        bot.setSpacing(10)
        self.progress = QProgressBar(self)
        self.progress.setFixedHeight(16)
        self.progress.setTextVisible(False)
        self.progress.setStyleSheet(
            "QProgressBar {"
            "  background-color: #FFFFFF;"
            "  border-top: 2px solid #7C828A;"
            "  border-left: 2px solid #7C828A;"
            "  border-right: 2px solid #E5E7EB;"
            "  border-bottom: 2px solid #E5E7EB;"
            "  border-radius: 0px;"
            "}"
            "QProgressBar::chunk {"
            "  background-color: #1C7383;"
            "}"
        )
        self.percent_label = QLabel("0%", self)
        self.percent_label.setFixedWidth(40)
        self.percent_label.setStyleSheet(
            "color:#145562;font-family:Consolas,monospace;font-size:12px;font-weight:700;"
        )
        self.detail_label = QLabel("", self)
        self.detail_label.setStyleSheet("color:#1F2328;font-size:12px;font-weight:400;")
        bot.addWidget(self.progress, 2)
        bot.addWidget(self.percent_label, 0)
        bot.addWidget(self.detail_label, 3)
        root.addLayout(bot)

        self._timer = QTimer(self)
        self._timer.setInterval(180)
        self._timer.timeout.connect(self._on_tick)
        self.setVisible(False)

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import base_ui_language

        self._language = base_ui_language(language)
        is_en = self._language == "en"
        self.export_btn.setText("Go to: 5. Simulation & Export →" if is_en else "前往：5. 仿真与导出 →")
        if self._state == "exporting":
            self.cancel_btn.setText("Cancel Export" if is_en else "取消导出")
        else:
            self.cancel_btn.setText("Cancel Slicing" if is_en else "取消切片")
        if self._state == "idle":
            self.stage_label.setText(
                "Ready: click [▶ Slice Now] at the top-right to generate 5-axis toolpaths."
                if is_en
                else "就绪：点击右上角【▶ 开始切片】生成五轴打印路径。"
            )

    def _is_en(self) -> bool:
        return self._language == "en"

    def _handle_cancel_clicked(self) -> None:
        handler = self._cancel_override if self._cancel_override is not None else self._default_on_cancel
        if handler is not None:
            handler()

    def start_slicing(self, workbench_name: str) -> None:
        is_en = self._is_en()
        self._state = "slicing"
        self._cancel_override = None
        self._start_t = time.perf_counter()
        self._running = True
        self._stage_tick = 0
        self._has_real_progress = False
        self._soft_cap = 35
        self.setVisible(True)
        self.cancel_btn.setText("Cancel Slicing" if is_en else "取消切片")
        self.cancel_btn.setVisible(True)
        self.export_btn.setVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(4)
        self.percent_label.setText("4%")
        self.stage_label.setStyleSheet("font-weight:700;color:#145562;font-size:13px;")
        self.stage_label.setText(
            f"⚙ [1/5] Starting [{workbench_name}] and validating geometry & process..."
            if is_en
            else f"⚙ [1/5] 正在启动【{workbench_name}】并校核几何选区与工艺参数..."
        )
        self.detail_label.setText(
            "Computing in background thread; UI stays responsive. Click Cancel anytime..."
            if is_en
            else "后台线程计算中，界面保持响应，可随时点击右侧取消..."
        )
        self.elapsed_label.setText("00:00.0")
        self._timer.start()
        QApplication.processEvents()

    def start_export(
        self,
        target_name: str,
        *,
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        is_en = self._is_en()
        self._state = "exporting"
        self._cancel_override = on_cancel
        self._start_t = time.perf_counter()
        self._running = True
        self._stage_tick = 0
        self._has_real_progress = True
        self._soft_cap = 95
        self.setVisible(True)
        self.cancel_btn.setText("Cancel Export" if is_en else "取消导出")
        self.cancel_btn.setVisible(on_cancel is not None)
        self.export_btn.setVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(2)
        self.percent_label.setText("2%")
        self.stage_label.setStyleSheet("font-weight:700;color:#0F6B54;font-size:13px;")
        self.stage_label.setText(
            f"⚙ [1/5] Exporting G-code & verification bundle ({target_name})..."
            if is_en
            else f"⚙ [1/5] 正在后台导出 G-code 与校验包 ({target_name})..."
        )
        self.detail_label.setText(
            "Streaming to disk with low memory usage; click Cancel anytime..."
            if is_en
            else "流式写入中，低内存占用、窗口保持响应，可随时点击右侧取消..."
        )
        self.elapsed_label.setText("00:00.0")
        self._timer.start()
        QApplication.processEvents()

    def finish_export_success(self, summary_text: str, detail_text: str = "") -> None:
        self._state = "done"
        self._cancel_override = None
        self._running = False
        self._timer.stop()
        self._update_elapsed()
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.percent_label.setText("100%")
        self.cancel_btn.setVisible(False)
        self.export_btn.setVisible(True)
        self.stage_label.setStyleSheet("font-weight:700;color:#14634C;font-size:13px;")
        self.stage_label.setText(f"✓ {summary_text}")
        self.detail_label.setText(detail_text or summary_text)
        QApplication.processEvents()

    def finish_export_error(self, reason_text: str, detail_text: str = "") -> None:
        is_en = self._is_en()
        self._state = "error"
        self._cancel_override = None
        self._running = False
        self._timer.stop()
        self._update_elapsed()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.percent_label.setText("0%")
        self.cancel_btn.setVisible(False)
        self.export_btn.setVisible(True)
        self.stage_label.setStyleSheet("font-weight:700;color:#C84B31;font-size:13px;")
        self.stage_label.setText(
            f"✕ G-code export incomplete: {reason_text}"
            if is_en
            else f"✕ G-code 导出未完成：{reason_text}"
        )
        self.detail_label.setText(
            detail_text
            or (
                "Check target folder permissions or disk space and try again."
                if is_en
                else "请检查目标目录权限或磁盘空间后重试。"
            )
        )
        QApplication.processEvents()

    def set_real_progress(self, percent: int, stage_text: str, detail_text: str = "") -> None:
        """Update HUD from real backend stage milestones (thread-safe via QueuedConnection)."""
        self._has_real_progress = True
        pct = max(0, min(99, int(percent)))
        # Allow gentle heartbeat drift within the current stage window, never jumping prematurely to 92%.
        self._soft_cap = min(98, max(pct + 8, self._soft_cap if pct < self._soft_cap else pct + 8))
        if not self.isVisible():
            self.setVisible(True)
        self.progress.setRange(0, 100)
        if pct >= self.progress.value() or pct <= 15:
            self.progress.setValue(pct)
            self.percent_label.setText(f"{pct}%")
        self.stage_label.setText(stage_text)
        if detail_text:
            self.detail_label.setText(detail_text)
        self._update_elapsed()

    def set_stage(self, percent: int, stage_text: str, detail_text: str = "") -> None:
        if not self.isVisible():
            self.setVisible(True)
        pct = max(0, min(100, percent))
        self.progress.setRange(0, 100)
        self.progress.setValue(pct)
        self.percent_label.setText(f"{pct}%")
        self.stage_label.setText(stage_text)
        if detail_text:
            self.detail_label.setText(detail_text)
        self._update_elapsed()
        QApplication.processEvents()

    def finish_success(self, summary_text: str, detail_text: str = "") -> None:
        is_en = self._is_en()
        self._state = "done"
        self._running = False
        self._timer.stop()
        self._update_elapsed()
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.percent_label.setText("100%")
        self.cancel_btn.setVisible(False)
        self.export_btn.setVisible(True)
        self.stage_label.setStyleSheet("font-weight:700;color:#14634C;font-size:13px;")
        self.stage_label.setText(f"✓ {summary_text}")
        self.detail_label.setText(
            detail_text
            or (
                "Toolpath loaded into 3D viewport. Go to [5. Simulation & Export] to check collisions or export G-code."
                if is_en
                else "路径已加载到 3D 视口，可进入【5. 仿真与导出】检查碰撞或导出 G-code。"
            )
        )
        QApplication.processEvents()

    def finish_error(self, reason_text: str, detail_text: str = "") -> None:
        is_en = self._is_en()
        self._state = "error"
        self._running = False
        self._timer.stop()
        self._update_elapsed()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.percent_label.setText("0%")
        self.cancel_btn.setVisible(False)
        self.export_btn.setVisible(False)
        self.stage_label.setStyleSheet("font-weight:700;color:#C84B31;font-size:13px;")
        self.stage_label.setText(
            f"✕ Slicing incomplete: {reason_text}" if is_en else f"✕ 切片未完成：{reason_text}"
        )
        self.detail_label.setText(
            detail_text
            or (
                "Check geometry selection or parameter hints on the left and retry."
                if is_en
                else "请检查左侧几何选区或参数提示后重试。"
            )
        )
        QApplication.processEvents()

    def _update_elapsed(self) -> None:
        if self._start_t <= 0.0:
            return
        dt = max(0.0, time.perf_counter() - self._start_t)
        mins = int(dt // 60)
        secs = dt - mins * 60
        self.elapsed_label.setText(f"{mins:02d}:{secs:04.1f}")

    def _on_tick(self) -> None:
        if not self._running:
            return
        self._update_elapsed()
        self._stage_tick += 1
        cur = self.progress.value()
        if self._has_real_progress:
            # 真实进度模式下，仅在当前阶段上限内极缓慢心跳微进（每 1.8 秒 +1%），绝不假冲 92%
            if self._stage_tick % 10 == 0 and cur < self._soft_cap:
                nxt = cur + 1
                self.progress.setValue(nxt)
                self.percent_label.setText(f"{nxt}%")
            return
        # 兼容暂未接入细粒度回调的工作台：按渐近缓步推进，不再 9 秒内硬顶到 92%
        if cur < 88 and self._stage_tick % (2 if cur < 40 else 6 if cur < 70 else 15) == 0:
            nxt = cur + 1
            self.progress.setValue(nxt)
            self.percent_label.setText(f"{nxt}%")
        is_en = self._is_en()
        if self._stage_tick == 15:
            self.stage_label.setText(
                "⚙ [2/4] Generating 5-axis deposition toolpaths and safe transitions..."
                if is_en
                else "⚙ [2/4] 正在生成五轴沉积刀路与安全过渡路径..."
            )
            self.detail_label.setText(
                "Computing surface normals, slicing layers, and infill tracks..."
                if is_en
                else "正在计算曲面法向、切片分层与填充轨迹（后台计算中）..."
            )
        elif self._stage_tick == 60:
            self.stage_label.setText(
                "⚙ [3/4] Solving 5-axis kinematics (XYZAC) and compiling G-code..."
                if is_en
                else "⚙ [3/4] 正在求解五轴运动学 (XYZAC) 并编译 G-code..."
            )
            self.detail_label.setText(
                "Running inverse kinematics smoothing and nozzle collision verification..."
                if is_en
                else "正在进行反向运动学平滑与喷嘴碰撞/回读校核..."
            )
        elif self._stage_tick == 140:
            self.stage_label.setText("⚙ [4/4] 正在整理校验报告与 3D 刀路预览...")
            self.detail_label.setText("复杂曲面点数较多，后台仍在持续计算，窗口保持响应...")


__all__ = ["SliceProgressHUD"]
