"""Win2000-styled collapsible section for hiding advanced/developer fields by default.

Win2000 立体风格可折叠面板：默认收起原始 JSON 与低频高级按钮，降低主界面视觉噪音。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QFrame, QLayout, QPushButton, QVBoxLayout, QWidget


class CollapsibleSection(QFrame):
    """Compact toggleable container that keeps child widgets alive for tests & controllers.
    默认折叠的高级选项容器；子控件保持完整实例化，不破坏任何控制器读写与自动化测试。
    """

    def __init__(
        self,
        title_zh: str,
        title_en: str,
        parent: QWidget | None = None,
        *,
        expanded: bool = False,
    ) -> None:
        super().__init__(parent)
        self._title_zh = title_zh
        self._title_en = title_en
        self._language = "zh"
        self._expanded = expanded

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 2)
        root.setSpacing(4)

        self.toggle_button = QPushButton(self)
        self.toggle_button.setCheckable(True)
        self.toggle_button.setChecked(expanded)
        self.toggle_button.setCursor(Qt.PointingHandCursor)
        self.toggle_button.setStyleSheet("text-align:left;font-weight:700;padding:4px 8px;")
        self.toggle_button.toggled.connect(self._on_toggled)
        root.addWidget(self.toggle_button)

        self.content = QWidget(self)
        self.content.setVisible(expanded)
        self._content_layout = QVBoxLayout(self.content)
        self._content_layout.setContentsMargins(4, 4, 4, 4)
        self._content_layout.setSpacing(4)
        root.addWidget(self.content)
        self._refresh_title()

    def add_layout(self, layout: QLayout) -> None:
        self._content_layout.addLayout(layout)

    def add_widget(self, widget: QWidget) -> None:
        self._content_layout.addWidget(widget)

    def set_language(self, language: str) -> None:
        from ..i18n_catalog import is_zh_locale

        self._language = "zh" if is_zh_locale(language) else "en"
        self._refresh_title()

    def _on_toggled(self, checked: bool) -> None:
        self._expanded = checked
        self.content.setVisible(checked)
        self._refresh_title()

    def _refresh_title(self) -> None:
        arrow = "▾" if self._expanded else "▸"
        title = self._title_en if self._language == "en" else self._title_zh
        self.toggle_button.setText(f"{arrow}  {title}")


__all__ = ["CollapsibleSection"]
