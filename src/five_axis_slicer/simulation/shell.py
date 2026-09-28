"""Small application-shell attachment for the simulation page."""

from __future__ import annotations

from typing import Any

from PyQt5.QtWidgets import QAction

from .page import SimulationPage


def install_simulation_action(host: Any) -> None:
    host.simulation_page = None
    action = QAction(host)
    action.triggered.connect(lambda: open_simulation_page(host))
    host.open_simulation_action = action
    host.tools_menu.addAction(action)


def open_simulation_page(host: Any) -> SimulationPage:
    if host.simulation_page is None:
        host.simulation_page = SimulationPage(host, language=host.language)
        host.stack.addWidget(host.simulation_page)
    host.stack.setCurrentWidget(host.simulation_page)
    return host.simulation_page


def simulation_shutdown(host: Any, timeout_ms: int) -> bool:
    page = host.simulation_page
    return page is None or page.shutdown(timeout_ms)
