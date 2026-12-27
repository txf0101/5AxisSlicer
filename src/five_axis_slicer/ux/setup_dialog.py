"""Popup dialog for quick Machine / Nozzle / Material selection without leaving the workbench.

轻量级制造资源设置弹窗（Win2000 立体风格）：
点击侧边栏“机床 / 喷嘴 / 材料”时直接弹出模态设置窗口，不再切走整个工作台与 3D 视口。
"""

from __future__ import annotations

from typing import Any

from PyQt5.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..manufacturing.resources import ResourceSnapshot

POPUP_RESOURCE_NODES = frozenset({"machine", "nozzle", "material"})

_TITLES = {
    "machine": ("机床设置 / Machine Setup", "Machine Setup"),
    "nozzle": ("喷嘴设置 / Nozzle Setup", "Nozzle Setup"),
    "material": ("材料设置 / Material Setup", "Material Setup"),
}


class QuickResourceSetupDialog(QDialog):
    """Modal picker for machine, nozzle, or material profile. / 机床、喷嘴与材料快捷设置弹窗。"""

    def __init__(
        self,
        parent: QWidget,
        kind: str,
        profiles: list[Any],
        *,
        current_id: str | None = None,
        language: str = "zh",
    ) -> None:
        super().__init__(parent)
        from ..i18n_catalog import apply_i18n_to_window, base_ui_language, normalize_language_code
        self.kind, self._profiles = kind, list(profiles)
        self._locale = normalize_language_code(language)
        self._language = base_ui_language(self._locale)
        is_en = self._language == "en"
        self.selected_profile, self.open_advanced_requested = None, False

        zh, en = _TITLES.get(kind, (kind, kind))
        self.setWindowTitle(en if is_en else zh)
        self.setMinimumSize(460, 340)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        hint = QLabel(
            "Select a profile below and click Apply (the 3D workbench stays open)."
            if is_en
            else "在下方选择配置并点击“确定应用”，当前工作台与 3D 视图保持不动：",
            self,
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.list_widget = QListWidget(self)
        selected_row = 0
        for idx, profile in enumerate(self._profiles):
            pid = _profile_id(profile)
            label = _profile_label(profile)
            item = QListWidgetItem(label)
            item.setToolTip(f"{label}\nID: {pid}")
            self.list_widget.addItem(item)
            if current_id and pid == current_id:
                selected_row = idx
        if self._profiles:
            self.list_widget.setCurrentRow(selected_row)
        self.list_widget.currentRowChanged.connect(self._update_details)
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._accept_current())
        root.addWidget(self.list_widget, 2)

        self.details = QTextEdit(self)
        self.details.setReadOnly(True)
        self.details.setMaximumHeight(96)
        root.addWidget(self.details, 1)
        root.addLayout(self._build_button_row(self._language))
        self._update_details(self.list_widget.currentRow())
        if self._locale not in {"zh", "en"}:
            apply_i18n_to_window(self, self._locale)

    def _build_button_row(self, language: str) -> QHBoxLayout:
        buttons = QHBoxLayout()
        self.advanced_btn = QPushButton(
            "Full Setup Page..." if language == "en" else "完整高级设置...", self
        )
        self.advanced_btn.clicked.connect(self._request_advanced)
        buttons.addWidget(self.advanced_btn)
        buttons.addStretch(1)
        self.ok_btn = QPushButton("Apply" if language == "en" else "确定应用", self)
        self.ok_btn.setObjectName("primaryButton")
        self.ok_btn.clicked.connect(self._accept_current)
        self.cancel_btn = QPushButton("Cancel" if language == "en" else "取消", self)
        self.cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(self.ok_btn)
        buttons.addWidget(self.cancel_btn)
        return buttons

    def _update_details(self, row: int) -> None:
        if not (0 <= row < len(self._profiles)):
            self.details.setPlainText("")
            return
        self.details.setPlainText(_profile_summary(self.kind, self._profiles[row]))

    def _accept_current(self) -> None:
        row = self.list_widget.currentRow()
        if 0 <= row < len(self._profiles):
            self.selected_profile = self._profiles[row]
            self.accept()

    def _request_advanced(self) -> None:
        self.open_advanced_requested = True
        self.reject()


def open_resource_setup_dialog(host: Any, workbench_key: str, node: str) -> bool:
    """Open popup setup dialog for *node*; return True if handled (False to fall back to full page).
    弹出资源设置对话框；返回 True 表示已由弹窗处理完成，False 表示用户主动请求打开完整设置页。
    """
    if node not in POPUP_RESOURCE_NODES:
        return False
    profiles = list(host.tube_page.controller.available_resource_profiles(node))
    page = getattr(host, f"{workbench_key}_page")
    setup = page.controller.setup
    current_snap = getattr(setup, node, None)
    current_id = None if current_snap is None else str(getattr(current_snap, "resource_id", ""))
    dialog = QuickResourceSetupDialog(
        host, node, profiles, current_id=current_id, language=getattr(host, "language", "zh")
    )
    accepted = dialog.exec_() == QDialog.Accepted
    if dialog.open_advanced_requested:
        return False
    if accepted and dialog.selected_profile is not None:
        _apply_resource_profile(host, workbench_key, node, dialog.selected_profile)
    return True


def _apply_resource_profile(host: Any, workbench_key: str, node: str, profile: Any) -> None:
    page = getattr(host, f"{workbench_key}_page")
    setup = page.controller.setup
    snapshot = ResourceSnapshot.capture(node, profile)
    updated = getattr(setup, f"with_{node}")(snapshot)
    if setup.setup_id == host.tube_page.controller.setup.setup_id:
        host.tube_page.controller.replace_setup(updated, reason=f"{node}_popup_selected")
        host.tube_page.refresh()
        host._sync_common_workbenches()
    else:
        page.controller.mark_setup_changed(updated, reason=f"{node}_popup_selected")
        page.refresh(reload_controls=False)
    host._refresh_setup_panels()
    if hasattr(host, "workflow_stepper"):
        host.workflow_stepper.sync_from_window(host)


def _profile_id(profile: Any) -> str:
    return str(getattr(profile, "profile_id", None) or getattr(profile, "resource_id", ""))


def _profile_label(profile: Any) -> str:
    return str(getattr(profile, "display_name", None) or getattr(profile, "name", None) or _profile_id(profile))


def _profile_summary(kind: str, profile: Any) -> str:
    if kind == "nozzle":
        orifice = getattr(profile, "orifice_diameter_mm", None)
        fil = getattr(profile, "filament_diameter_mm", None)
        length = getattr(profile, "length_mm", None)
        len_str = f"{length} mm" if length is not None else "未标定 / Not set"
        return (
            f"喷嘴口径 / Orifice: {orifice} mm\n"
            f"耗材直径 / Filament: {fil} mm\n"
            f"喷嘴长度 / Length: {len_str}"
        )
    if kind == "material":
        nozzle_c = getattr(profile, "nozzle_temperature_c", None)
        bed_c = getattr(profile, "bed_temperature_c", None)
        n_str = f"{nozzle_c} °C" if nozzle_c is not None else "未设置 / Not set"
        b_str = f"{bed_c} °C" if bed_c is not None else "未设置 / Not set"
        return f"打印温度 / Nozzle: {n_str}\n热床温度 / Bed: {b_str}"
    axes = getattr(profile, "axes", ())
    return f"机型名称 / Machine: {_profile_label(profile)}\n运动轴数量 / Axes: {len(axes)}"


__all__ = ["POPUP_RESOURCE_NODES", "QuickResourceSetupDialog", "open_resource_setup_dialog"]
