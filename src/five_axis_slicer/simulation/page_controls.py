"""Compact scene binding controls shared by the desktop simulation page."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PyQt5.QtWidgets import QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

if TYPE_CHECKING:
    from .page import SimulationPage


def build_binding(page: SimulationPage, layout: QVBoxLayout) -> None:
    binding = QHBoxLayout()
    page.instance_selector = QComboBox(page)
    page.instance_selector.currentIndexChanged.connect(page._show_binding)
    page.link_selector = QComboBox(page)
    page.role_selector = QComboBox(page)
    page.role_selector.addItems(("machine", "tool", "workpiece", "stock", "fixture"))
    page.offsets = tuple(QDoubleSpinBox(page) for _ in range(3))
    for control in page.offsets:
        control.setRange(-100000, 100000)
        control.setDecimals(3)
        control.setSuffix(" mm")
    page.bind_button = QPushButton("应用目视绑定", page)
    page.bind_button.clicked.connect(page._apply_binding)
    page.save_button = QPushButton("另存作业", page)
    page.save_button.clicked.connect(page._save_job_as)
    for widget in (page.instance_selector, page.link_selector, page.role_selector,
                   *page.offsets):
        binding.addWidget(widget)
    layout.addLayout(binding)
    actions = QHBoxLayout()
    actions.addWidget(page.bind_button)
    actions.addWidget(page.save_button)
    layout.addLayout(actions)
    page.summary = QLabel("尚未载入仿真作业", page)
    page.summary.setWordWrap(True)
    layout.addWidget(page.summary)
