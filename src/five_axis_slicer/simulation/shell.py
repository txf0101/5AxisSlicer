"""Small application-shell attachment for the simulation page."""

from __future__ import annotations

from pathlib import Path
import tempfile
from typing import Any

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtWidgets import QAction

from ..tube_generation_context import tube_input_fingerprint
from .job_io import save_job
from .i18n import sim_text
from .page import SimulationPage
from .tube_bridge import job_from_tube_product


class _PrepareTubeJob(QThread):
    completed = pyqtSignal(object, object)

    def __init__(self, product: Any, profile: Any, nozzle_profile: Any, destination: Path,
                 parent: Any) -> None:
        super().__init__(parent)
        self.product = product
        self.profile = profile
        self.nozzle_profile = nozzle_profile
        self.destination = destination

    def run(self) -> None:
        try:
            job = job_from_tube_product(
                self.product, self.profile, self.destination,
                nozzle_profile=self.nozzle_profile,
            )
            save_job(self.destination, job)
            self.completed.emit(job, None)
        except Exception as exc:
            self.completed.emit(None, f"{type(exc).__name__}: {exc}")


def install_simulation_action(host: Any) -> None:
    host.simulation_page = None
    host.simulation_prepare_worker = None
    action = QAction(host)
    action.triggered.connect(lambda: _open_manual_page(host))
    host.open_simulation_action = action
    host.tools_menu.addAction(action)


def _open_manual_page(host: Any) -> None:
    page = open_simulation_page(host)
    page.return_workbench_button.show()


def open_simulation_page(host: Any) -> SimulationPage:
    from .. import workbench_navigation

    if host.simulation_page is None:
        host.simulation_page = SimulationPage(host, language=host.language)
        host.simulation_page.return_requested.connect(
            lambda: workbench_navigation.return_to_previous_page(host)
        )
        host.stack.addWidget(host.simulation_page)
    host.stack.setCurrentWidget(host.simulation_page)
    host.simulation_page.return_workbench_button.show()
    return host.simulation_page


def open_tube_simulation_page(host: Any, operation_id: str) -> None:
    controller = host.tube_page.controller
    operation = next((item for item in controller.operations
                      if item.operation_id == operation_id), None)
    state = controller.product_state(operation_id)
    product = controller.product_result(operation_id)
    if (operation is None or state is None or product is None
            or state.status not in {"ready", "warning"}
            or controller.has_drafts or not controller.setup_ready
            or state.input_semantic_sha256 != product.input_semantic_sha256
            or tube_input_fingerprint(controller, operation) != state.input_semantic_sha256):
        host.show_error(sim_text(host.language, "tube_result_required"))
        return
    worker = host.simulation_prepare_worker
    if worker is not None:
        try:
            if worker.isRunning():
                return
        except RuntimeError:
            pass
    page = open_simulation_page(host)
    page.return_workbench_button.show()
    page.summary.setText(sim_text(host.language, "preparing_tube"))
    output = (Path(tempfile.gettempdir()) / "5AxisSclicer" / "simulation_sessions"
              / state.input_semantic_sha256[:20] / "simulation_job.json")
    selected_nozzle = controller.setup.nozzle
    worker = _PrepareTubeJob(
        product, controller.machine_profile(),
        None if selected_nozzle is None else selected_nozzle.as_nozzle_profile(),
        output, host,
    )
    host.simulation_prepare_worker = worker

    def prepared(job: Any, error: Any) -> None:
        if error is not None:
            page.summary.setText(sim_text(host.language, "prepare_failed", error=error))
            return
        try:
            page.open_input(job, output)
            page.start_check()
        except Exception as exc:
            page.summary.setText(sim_text(
                host.language, "start_failed", error=f"{type(exc).__name__}: {exc}"
            ))

    worker.completed.connect(prepared)
    worker.finished.connect(lambda: setattr(host, "simulation_prepare_worker", None))
    worker.finished.connect(worker.deleteLater)
    worker.start()


def simulation_shutdown(host: Any, timeout_ms: int) -> bool:
    page = host.simulation_page
    worker = host.simulation_prepare_worker
    try:
        prepared = worker is None or worker.wait(timeout_ms)
    except RuntimeError:
        prepared = True
    return prepared and (page is None or page.shutdown(timeout_ms))
