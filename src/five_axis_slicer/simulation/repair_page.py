"""Small desktop control for illustrative setup and bounded repair proposals."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import TYPE_CHECKING

from PyQt5.QtCore import QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QHBoxLayout, QPushButton, QVBoxLayout, QWidget,
)

from ..kinematics.xyzac import MachineAxisTrajectory
from ..manufacturing.resources import NozzleProfile
from ..manufacturing.toolpath import GeneratedToolpath
from .acceptance import AcceptedRepair, accept_repair
from .corrections import (
    ProposalSearch, RepairProposal, air_travel_candidates,
    operation_order_candidates, placement_candidates, posture_candidates,
)
from .illustrative import IllustrativeDimensions, create_illustrative_job
from .i18n import sim_text
from .job_io import SimulationJobInput

if TYPE_CHECKING:
    from .page import SimulationPage


def thread_running(worker: QThread | None) -> bool:
    if worker is None:
        return False
    try:
        return worker.isRunning()
    except RuntimeError:
        return False


class _ProposalThread(QThread):
    completed = pyqtSignal(object, object)

    def __init__(self, job: SimulationJobInput, kind: str, segment_index: int,
                 clearance_mm: float, dependencies: dict[str, tuple[str, ...]],
                 posture_tolerance_deg: float, parent: QWidget) -> None:
        super().__init__(parent)
        self.job = job
        self.kind = kind
        self.segment_index = segment_index
        self.clearance_mm = clearance_mm
        self.dependencies = dependencies
        self.posture_tolerance_deg = posture_tolerance_deg

    def run(self) -> None:
        try:
            search = self._search()
            self.completed.emit(search, None)
        except Exception as exc:
            self.completed.emit(None, f"{type(exc).__name__}: {exc}")

    def _search(self) -> ProposalSearch:
        if self.kind == "air":
            return air_travel_candidates(self.job, self.segment_index,
                                         clearance_mm=self.clearance_mm)
        if self.kind == "posture":
            tolerance = math.radians(self.posture_tolerance_deg)
            return posture_candidates(self.job, angular_tolerance_rad=tolerance,
                                      offsets_rad=(-tolerance, 0.0, tolerance),
                                      clearance_mm=self.clearance_mm)
        if self.kind == "placement":
            return placement_candidates(
                self.job, shifts_mm=((5, 0, 0), (-5, 0, 0),
                                     (0, 5, 0), (0, -5, 0)),
                clearance_mm=self.clearance_mm,
            )
        return operation_order_candidates(self.job, dependencies=self.dependencies,
                                          clearance_mm=self.clearance_mm)


class _AcceptThread(QThread):
    completed = pyqtSignal(object, object)

    def __init__(self, proposal: RepairProposal, original: SimulationJobInput,
                 toolpath: GeneratedToolpath, trajectory: MachineAxisTrajectory,
                 nozzle: NozzleProfile, output: Path, retract_length_mm: float | None,
                 parent: QWidget) -> None:
        super().__init__(parent)
        self.proposal = proposal
        self.original = original
        self.toolpath = toolpath
        self.trajectory = trajectory
        self.nozzle = nozzle
        self.output = output
        self.retract_length_mm = retract_length_mm

    def run(self) -> None:
        try:
            accepted = accept_repair(self.proposal, self.original, self.toolpath,
                                     self.trajectory, self.nozzle, self.output,
                                     retract_length_mm=self.retract_length_mm)
            self.completed.emit(accepted, None)
        except Exception as exc:
            self.completed.emit(None, f"{type(exc).__name__}: {exc}")


class SimulationRepairPanel(QWidget):
    def __init__(self, host: SimulationPage) -> None:
        super().__init__(host)
        self.host = host
        self._proposal_worker: _ProposalThread | None = None
        self._accept_worker: _AcceptThread | None = None
        self.proposals: tuple[RepairProposal, ...] = ()
        self.language = "zh"
        self._build_ui()

    def set_language(self, language: str) -> None:
        self.language = language
        for index, key in enumerate(("air", "posture", "placement", "order")):
            self.repair_kind.setItemText(index, sim_text(language, key))
        self.illustrative_button.setText(sim_text(language, "quick"))
        self.posture_tolerance.setSuffix(sim_text(language, "posture_limit"))
        self.posture_tolerance.setToolTip(sim_text(language, "posture_tip"))
        self.retract_length.setSuffix(sim_text(language, "retract"))
        self.retract_length.setToolTip(sim_text(language, "retract_tip"))
        self.propose_button.setText(sim_text(language, "propose"))
        self.accept_button.setText(sim_text(language, "accept"))

    @property
    def running(self) -> bool:
        return thread_running(self._proposal_worker) or thread_running(self._accept_worker)

    def clear(self) -> None:
        self.proposals = ()
        self.candidate_selector.clear()

    def shutdown(self, timeout_ms: int) -> bool:
        return all(worker is None or worker.wait(timeout_ms)
                   for worker in (self._proposal_worker, self._accept_worker))

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        self.illustrative_button = QPushButton("创建示意机床", self)
        self.illustrative_button.clicked.connect(self._quick_create)
        self.repair_kind = QComboBox(self)
        for title, kind in (("空移", "air"), ("沉积姿态", "posture"),
                            ("装夹位置", "placement"), ("工序顺序", "order")):
            self.repair_kind.addItem(title, kind)
        self.posture_tolerance = QDoubleSpinBox(self)
        self.posture_tolerance.setRange(0, 45)
        self.posture_tolerance.setDecimals(2)
        self.posture_tolerance.setSuffix("° 姿态上限")
        self.posture_tolerance.setToolTip("填写已核对的工艺姿态公差；0°仅搜索等效 IK 分支")
        self.retract_length = QDoubleSpinBox(self)
        self.retract_length.setRange(0, 20)
        self.retract_length.setDecimals(2)
        self.retract_length.setSuffix(" mm 回抽")
        self.retract_length.setToolTip("接受空移候选时填写已核对的回抽和等量补料长度")
        self.propose_button = QPushButton("试算修正", self)
        self.propose_button.clicked.connect(self._propose_dialog)
        self.candidate_selector = QComboBox(self)
        self.candidate_selector.currentIndexChanged.connect(self._compare_candidate)
        self.accept_button = QPushButton("接受并重算", self)
        self.accept_button.clicked.connect(self._accept_dialog)
        for item in (self.illustrative_button, self.repair_kind,
                     self.posture_tolerance, self.retract_length, self.propose_button):
            row.addWidget(item)
        layout.addLayout(row)
        candidates = QHBoxLayout()
        candidates.addWidget(self.candidate_selector)
        candidates.addWidget(self.accept_button)
        layout.addLayout(candidates)

    def _quick_create(self) -> None:
        if self.host.job is None:
            self.host.summary.setText(sim_text(self.language, "need_job"))
            return
        dimensions = self._dimension_dialog()
        if dimensions is None:
            return
        model, _ = QFileDialog.getOpenFileName(
            self, sim_text(self.language, "illustrative_model"), "", "STL (*.stl)"
        )
        path, _ = QFileDialog.getSaveFileName(
            self, sim_text(self.language, "illustrative_save"), "illustrative_job.json", "JSON (*.json)"
        )
        if not path:
            return
        try:
            create_illustrative_job(path, self.host.job.source, self.host.job.segments,
                                    dimensions=dimensions, workpiece_stl=model or None,
                                    profile=self.host.job.profile,
                                    deposit_steps=self.host.job.deposit_steps)
            self.host.open_job(path)
            self.host.summary.setText(self.host.summary.text()
                                      + sim_text(self.language, "illustrative_note"))
        except (OSError, ValueError) as exc:
            self.host.summary.setText(sim_text(self.language, "illustrative_failed", error=exc))

    def _dimension_dialog(self) -> IllustrativeDimensions | None:
        dialog = QDialog(self)
        dialog.setWindowTitle(sim_text(self.language, "illustrative_title"))
        layout = QVBoxLayout(dialog)
        form = QFormLayout()
        controls: dict[str, QDoubleSpinBox] = {}
        defaults = IllustrativeDimensions()
        for key, label_key in (("nozzle_radius_mm", "nozzle_radius"),
                               ("nozzle_height_mm", "nozzle_height"),
                               ("carriage_width_mm", "carriage_width"),
                               ("table_radius_mm", "table_radius"),
                               ("base_width_mm", "base_width")):
            control = QDoubleSpinBox(dialog)
            control.setRange(0.01, 10000)
            control.setDecimals(2)
            control.setValue(getattr(defaults, key))
            form.addRow(sim_text(self.language, label_key), control)
            controls[key] = control
        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, dialog)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec_() != QDialog.Accepted:
            return None
        return IllustrativeDimensions(**{
            key: control.value() for key, control in controls.items()
        }, carriage_depth_mm=controls["carriage_width_mm"].value(),
            base_depth_mm=controls["base_width_mm"].value())

    def _propose_dialog(self) -> None:
        kind = str(self.repair_kind.currentData())
        dependencies: dict[str, tuple[str, ...]] = {}
        if kind == "order":
            path, _ = QFileDialog.getOpenFileName(
                self, sim_text(self.language, "dependencies_file"), "", "JSON (*.json)"
            )
            if not path:
                return
            try:
                payload = json.loads(Path(path).read_text(encoding="utf-8"))
                dependencies = {key: tuple(value) for key, value in payload.items()}
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                self.host.summary.setText(sim_text(self.language, "dependencies_failed", error=exc))
                return
        try:
            self.start_proposal(kind, self.host.slider.value() // 1000, dependencies)
        except (RuntimeError, ValueError) as exc:
            self.host.summary.setText(sim_text(self.language, "proposal_failed", error=exc))

    def start_proposal(self, kind: str, segment_index: int,
                       dependencies: dict[str, tuple[str, ...]] | None = None,
                       posture_tolerance_deg: float | None = None) -> dict[str, object]:
        job = self.host.job
        if job is None:
            raise ValueError("load a simulation job first")
        if kind not in {"air", "posture", "placement", "order"}:
            raise ValueError("unsupported repair kind")
        tolerance = (self.posture_tolerance.value() if posture_tolerance_deg is None
                     else float(posture_tolerance_deg))
        if kind == "posture" and (not math.isfinite(tolerance) or not 0 <= tolerance <= 45):
            raise ValueError("posture tolerance must be 0–45 degrees")
        if self.running or thread_running(self.host._worker) or self.host.video.running:
            raise RuntimeError("simulation is still running")
        self.clear()
        segment = min(max(segment_index, 0), len(job.segments) - 1)
        worker = _ProposalThread(job, kind, segment, self.host.clearance.value(),
                                 dependencies or {}, tolerance, self)
        self._proposal_worker = worker
        worker.completed.connect(self._on_proposals)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(lambda: setattr(self, "_proposal_worker", None))
        self.propose_button.setEnabled(False)
        self.host.summary.setText(sim_text(self.language, "proposal_running"))
        worker.start()
        return self.host.state_json()

    def _on_proposals(self, search: object, error: object) -> None:
        self.propose_button.setEnabled(True)
        if error is not None:
            self.host.summary.setText(sim_text(self.language, "proposal_failed", error=error))
            return
        assert isinstance(search, ProposalSearch)
        self.proposals = search.candidates
        for proposal in self.proposals:
            self.candidate_selector.addItem(
                f"{proposal.proposal_id}: {proposal.result.report.outcome}"
            )
        if not self.proposals:
            self.host.summary.setText(sim_text(
                self.language, "no_candidate", reasons="; ".join(search.reasons[:3])
            ))
        else:
            self._compare_candidate(0)

    def _compare_candidate(self, index: int) -> None:
        if not (0 <= index < len(self.proposals)):
            return
        proposal = self.proposals[index]
        old = self.host.result.report.outcome if self.host.result is not None else "未检查"
        report = proposal.result.report
        self.host.summary.setText(sim_text(
            self.language, "candidate_compare", old=old, new=report.outcome,
            coverage=report.coverage_fraction, explanation=proposal.explanation,
            change=proposal.process_change,
        ))

    def _accept_dialog(self) -> None:
        index = self.candidate_selector.currentIndex()
        paths: list[str] = []
        for key in ("toolpath_file", "trajectory_file", "nozzle_file"):
            path, _ = QFileDialog.getOpenFileName(
                self, sim_text(self.language, key), "", "JSON (*.json)"
            )
            if not path:
                return
            paths.append(path)
        output = QFileDialog.getExistingDirectory(self, sim_text(self.language, "repair_dir"))
        if not output:
            return
        try:
            self.start_accept_candidate(index, paths[0], paths[1], paths[2], output)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            self.host.summary.setText(sim_text(self.language, "accept_failed", error=exc))

    def start_accept_candidate(self, index: int, toolpath_path: str,
                               trajectory_path: str, nozzle_path: str,
                               output: str, retract_length_mm: float | None = None
                               ) -> dict[str, object]:
        job = self.host.job
        if job is None or not (0 <= index < len(self.proposals)):
            raise ValueError("select a repair proposal first")
        if self.running or thread_running(self.host._worker) or self.host.video.running:
            raise RuntimeError("simulation is still running")
        toolpath = GeneratedToolpath.from_json(json.loads(Path(toolpath_path).read_text(
            encoding="utf-8")))
        trajectory = MachineAxisTrajectory.from_json(json.loads(Path(trajectory_path).read_text(
            encoding="utf-8")))
        nozzle = NozzleProfile.from_json(json.loads(Path(nozzle_path).read_text(
            encoding="utf-8")))
        amount = (self.retract_length.value() if retract_length_mm is None
                  else float(retract_length_mm))
        worker = _AcceptThread(self.proposals[index], job, toolpath, trajectory, nozzle,
                               Path(output), amount if amount > 0 else None, self)
        self._accept_worker = worker
        worker.completed.connect(self._on_accepted)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(lambda: setattr(self, "_accept_worker", None))
        self.accept_button.setEnabled(False)
        self.host.summary.setText(sim_text(self.language, "accept_running"))
        worker.start()
        return self.host.state_json()

    def _on_accepted(self, accepted: object, error: object) -> None:
        self.accept_button.setEnabled(True)
        if error is not None:
            self.host.summary.setText(sim_text(self.language, "accept_preserved", error=error))
            return
        assert isinstance(accepted, AcceptedRepair)
        self.host.summary.setText(sim_text(
            self.language, "accept_done", path=accepted.directory,
            nc=accepted.nc_consistency.status,
            outcome=accepted.simulation.report.outcome,
        ))
