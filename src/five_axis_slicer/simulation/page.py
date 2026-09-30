"""Desktop replay and inspection page for the shared simulation service."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import time
import os
from typing import Any, Mapping

from PyQt5.QtCore import QThread, QTimer, pyqtSignal
from PyQt5.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel,
    QListWidget, QPushButton, QSlider,
    QVBoxLayout, QWidget,
)
from PyQt5.QtCore import Qt

from ..manufacturing.coordinates import RigidTransform
from .job_io import SimulationJobInput, load_job, save_job
from .i18n import sim_text
from .kinematics import evaluate_scene_pose
from .persistence import load_result, save_result
from .page_i18n import retranslate_page
from .page_controls import build_binding
from .page_layout import build_inputs, build_page_layout
from .repair_page import SimulationRepairPanel
from .replay_render import _vtk_actor, _vtk_matrix
from .replay_material import MaterialReplayView
from .service import ReplayCursor, SimulationJobOwner, SimulationResult
from .video_page import SimulationVideoPanel


def _thread_running(worker: QThread | None) -> bool:
    if worker is None:
        return False
    try:
        return worker.isRunning()
    except RuntimeError:  # Qt may already have deleted a finished QThread wrapper.
        return False


class _RunThread(QThread):
    completed = pyqtSignal(object, object)
    progress = pyqtSignal(int, int)

    def __init__(self, owner: SimulationJobOwner, job: SimulationJobInput,
                 clearance_mm: float, parent: QWidget, working_directory: str | None = None) -> None:
        super().__init__(parent)
        self.owner = owner
        self.job = job
        self.clearance_mm = clearance_mm
        self.working_directory = working_directory

    def run(self) -> None:
        try:
            result = self.owner.run(
                self.job.scene, self.job.profile, self.job.geometries,
                self.job.source, self.job.segments,
                deposit_steps=self.job.deposit_steps,
                input_issues=self.job.asset_issues,
                clearance_mm=self.clearance_mm,
                progress=self.progress.emit,
                workers=min(4, os.cpu_count() or 1) if len(self.job.segments) >= 2000 else 1,
                working_directory=self.working_directory,
                checkpoint_directory=(None if self.working_directory is None else
                    str(Path(self.working_directory) / 'simulation_checkpoints')),
            )
            self.completed.emit(result, None)
        except Exception as exc:
            self.completed.emit(None, f"{type(exc).__name__}: {exc}")


class SimulationPage(QWidget):
    return_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None, *, enable_vtk: bool = True,
                 language: str = "zh") -> None:
        super().__init__(parent)
        self.owner = SimulationJobOwner()
        self.job: SimulationJobInput | None = None
        self.result: SimulationResult | None = None
        self.cursor: ReplayCursor | None = None
        self._worker: _RunThread | None = None
        self.repairs = SimulationRepairPanel(self)
        self.video = SimulationVideoPanel(self)
        self._actors: dict[str, Any] = {}
        self._renderer: Any = None
        self._vtk_view: Any = None
        self._material_view: MaterialReplayView | None = None
        self._jog_positions: dict[str, float] = {}
        self._edited = False
        self.language = language
        self._build_ui(enable_vtk)
        self.play_timer = QTimer(self)
        self.play_timer.setInterval(50)
        self.play_timer.timeout.connect(self._advance)
        self.set_language(language)

    def _build_ui(self, enable_vtk: bool) -> None:
        build_page_layout(self, enable_vtk)

    def _toggle_advanced(self, visible: bool) -> None:
        self.advanced_tabs.setVisible(visible)

    def set_language(self, language: str) -> None:
        retranslate_page(self, language)

    def _build_inputs(self, layout: QVBoxLayout) -> None:
        build_inputs(self, layout)

    def _build_binding(self, layout: QVBoxLayout) -> None:
        build_binding(self, layout)

    def _build_replay(self, layout: QVBoxLayout, enable_vtk: bool) -> None:
        if enable_vtk:
            try:
                import vtkmodules.vtkInteractionStyle  # noqa: F401
                import vtkmodules.vtkRenderingOpenGL2  # noqa: F401
                from vtkmodules.qt.QVTKRenderWindowInteractor import QVTKRenderWindowInteractor
                from vtkmodules.vtkRenderingCore import vtkRenderer

                self._vtk_view = QVTKRenderWindowInteractor(self)
                self._renderer = vtkRenderer()
                self._renderer.SetBackground(0.09, 0.12, 0.17)
                self._vtk_view.GetRenderWindow().AddRenderer(self._renderer)
                self._vtk_view.Initialize()
                self._vtk_view.setMinimumHeight(260)
                layout.addWidget(self._vtk_view, 3)
            except ImportError:
                layout.addWidget(QLabel("VTK 预览不可用；报告仍可查看", self))
        self.position_label = QLabel("路径 0", self)
        self.position_label.setWordWrap(True)
        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setRange(0, 0)
        self.slider.valueChanged.connect(self._seek_slider)
        playback = QHBoxLayout()
        self.play_button = QPushButton("播放", self)
        self.play_button.clicked.connect(self._toggle_play)
        self.back_button = QPushButton("上一步", self)
        self.back_button.clicked.connect(lambda: self._step(-1))
        self.next_button = QPushButton("下一步", self)
        self.next_button.clicked.connect(lambda: self._step(1))
        playback.addWidget(self.back_button)
        playback.addWidget(self.play_button)
        playback.addWidget(self.next_button)
        playback.addWidget(self.position_label)
        layout.addWidget(self.slider)
        layout.addLayout(playback)
        self.events = QListWidget(self)
        self.events.setMaximumHeight(110)
        self.events.itemClicked.connect(self._focus_event)
        layout.addWidget(self.events, 1)

    def _choose_job(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, sim_text(self.language, "choose_job"), "", "JSON (*.json)"
        )
        if path:
            self.open_job(path)

    def open_job(self, path: str) -> dict[str, object]:
        if _thread_running(self._worker) or self.repairs.running or self.video.running:
            raise RuntimeError("simulation is still running")
        return self.open_input(load_job(path), path)

    def open_input(self, job: SimulationJobInput, path: str | Path) -> dict[str, object]:
        if _thread_running(self._worker) or self.repairs.running or self.video.running:
            raise RuntimeError("simulation is still running")
        self.job = job
        self.job_path.setText(str(Path(path).resolve()))
        self.result = None
        self.play_timer.stop()
        self.video.set_result()
        self.repairs.clear()
        self.cursor = None
        self.slider.setRange(0, 0)
        self.position_label.setText(sim_text(self.language, "position"))
        self.play_button.setText(sim_text(self.language, "play"))
        self._edited = False
        self.events.clear()
        self.instance_selector.blockSignals(True)
        self.instance_selector.clear()
        self.instance_selector.addItems(item.instance_id for item in self.job.scene.instances)
        self.instance_selector.blockSignals(False)
        self.link_selector.clear()
        self.link_selector.addItems((self.job.profile.root_link_id,
                                     *(joint.child_link_id for joint in self.job.profile.joints)))
        self._show_binding()
        self.joint_selector.clear()
        self.joint_selector.addItems(joint.joint_id for joint in self.job.profile.joints)
        self._jog_positions = dict(self.job.scene.reference_positions)
        self._build_actors()
        self._update_actors(evaluate_scene_pose(
            self.job.scene, self.job.profile, self._jog_positions
        ).instance_transforms)
        self.summary.setText(
            sim_text(self.language, "loaded", instances=len(self.job.scene.instances),
                     segments=len(self.job.segments), issues=len(self.job.asset_issues))
        )
        self._show_scope()
        return self.state_json()

    def _show_scope(self) -> None:
        scope = next(
            (item for item in self.job.source.unresolved if item.startswith("path_sampled:")),
            None,
        ) if self.job is not None else None
        if scope is None:
            self.scope_label.hide()
            return
        try:
            checked, total = (int(value) for value in scope.partition(":")[2].split("/"))
            fraction = checked / total
        except (ValueError, ZeroDivisionError):
            self.scope_label.hide()
            return
        self.scope_label.setText(sim_text(
            self.language, "sampled_scope", checked=checked, total=total,
            fraction=fraction,
        ))
        self.scope_label.show()

    def _jog(self) -> None:
        if self.job is None:
            return
        joint = self.joint_selector.currentText()
        if not joint:
            return
        self._jog_positions[joint] = self._jog_positions.get(joint, 0.0) + self.jog_delta.value()
        pose = evaluate_scene_pose(self.job.scene, self.job.profile, self._jog_positions)
        self._update_actors(pose.instance_transforms, pose.joint_positions)
        self.summary.setText(
            f"试动 {joint} = {self._jog_positions[joint]:.3f}；参考资格 {self.job.scene.setup_basis}"
        )

    def _show_binding(self) -> None:
        if self.job is None:
            return
        instance_id = self.instance_selector.currentText()
        item = next((value for value in self.job.scene.instances
                     if value.instance_id == instance_id), None)
        if item is None:
            return
        self.link_selector.setCurrentText(item.link_id)
        self.role_selector.setCurrentText(item.role)
        for control, value in zip(self.offsets, item.T_link_from_part.translation, strict=True):
            control.setValue(value)

    def _apply_binding(self) -> None:
        if self.job is None:
            return
        instance_id = self.instance_selector.currentText()
        updated = []
        for item in self.job.scene.instances:
            if item.instance_id != instance_id:
                updated.append(item)
                continue
            transform = RigidTransform.from_rotation_translation(
                item.T_link_from_part.rotation,
                tuple(control.value() for control in self.offsets),
                source_frame=item.instance_id, target_frame=self.link_selector.currentText(),
            )
            updated.append(replace(item, link_id=self.link_selector.currentText(),
                                   role=self.role_selector.currentText(),
                                   T_link_from_part=transform,
                                   placement_status="bound_visual"))
        self.job = replace(self.job, scene=replace(self.job.scene, instances=tuple(updated)))
        self._edited = True
        self._mark_stale()
        self._build_actors()
        self._update_actors(evaluate_scene_pose(
            self.job.scene, self.job.profile, self._jog_positions
        ).instance_transforms)

    def _save_job_as(self) -> None:
        if self.job is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "另存仿真作业", "simulation_job.json",
                                              "JSON (*.json)")
        if path:
            save_job(path, self.job)
            self.job_path.setText(str(Path(path).resolve()))

    def start_check(self) -> dict[str, object]:
        if self.job is None:
            raise ValueError("load a simulation job first")
        if _thread_running(self._worker) or self.repairs.running or self.video.running:
            raise RuntimeError("simulation is already running")
        self.summary.setText(sim_text(self.language, "checking"))
        self.run_button.setEnabled(False)
        self.bind_button.setEnabled(False)
        worker = _RunThread(self.owner, self.job, self.clearance.value(), self,
                            str(Path(self.job_path.text()).parent))
        self._worker = worker
        worker.completed.connect(self._on_completed)
        worker.progress.connect(self._on_progress)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(lambda: setattr(self, "_worker", None))
        worker.start()
        return self.state_json()

    def _on_progress(self, checked: int, total: int) -> None:
        self.summary.setText(sim_text(self.language, "checking_progress",
                                      checked=checked, total=total))

    def cancel_check(self) -> dict[str, object]:
        self.owner.cancel()
        return self.state_json()

    def shutdown(self, timeout_ms: int = 100) -> bool:
        self.play_timer.stop()
        self.owner.cancel()
        video_stopped = self.video.shutdown(timeout_ms)
        return (video_stopped and (self._worker is None or self._worker.wait(timeout_ms))
                and self.repairs.shutdown(timeout_ms)
                )

    def start_proposal(self, kind: str, segment_index: int,
                       dependencies: dict[str, tuple[str, ...]] | None = None,
                       posture_tolerance_deg: float | None = None) -> dict[str, object]:
        return self.repairs.start_proposal(kind, segment_index, dependencies,
                                           posture_tolerance_deg)

    def start_accept_candidate(self, index: int, toolpath_path: str,
                               trajectory_path: str, nozzle_path: str,
                               output: str, retract_length_mm: float | None = None
                               ) -> dict[str, object]:
        return self.repairs.start_accept_candidate(index, toolpath_path,
                                                   trajectory_path, nozzle_path,
                                                   output, retract_length_mm)

    def _on_completed(self, result: object, error: object) -> None:
        self.run_button.setEnabled(True)
        self.bind_button.setEnabled(True)
        if error is not None:
            self.summary.setText(str(error))
            return
        assert isinstance(result, SimulationResult)
        if result.report.job_status == "cancelled":
            self.summary.setText(sim_text(self.language, "cancelled"))
            return
        assert self.job is not None
        save_error = None
        try:
            save_result(Path(self.job_path.text()).parent / "simulation_results",
                        result, self.job.profile, self.job.geometries)
        except (OSError, ValueError) as exc:
            save_error = str(exc)
        self.result = result
        self.video.set_result()
        self._edited = self.job.scene.fingerprint != result.scene.fingerprint
        self.cursor = ReplayCursor(result, self.job.profile)
        self._show_report()
        self._build_actors()
        self.slider.setRange(0, len(result.segments) * 1000)
        self.slider.setValue(0)
        if save_error is not None:
            self.summary.setText(self.summary.text()
                                 + sim_text(self.language, "save_failed", error=save_error))

    def _show_report(self) -> None:
        assert self.result is not None
        report = self.result.report
        self.summary.setText(sim_text(
            self.language, "report",
            job=sim_text(self.language, f"job_{report.job_status}"),
            outcome=sim_text(self.language, f"outcome_{report.outcome}"),
            collisions=report.collision_events, clearance=report.clearance_events,
            unknown=report.unresolved_intervals + report.material_unresolved_intervals, issues=len(report.unknown_items),
            coverage=report.coverage_fraction or 0, allowed=report.material_allowed_contact_intervals,
            setup=sim_text(self.language, f"setup_{self.result.scene.setup_basis}"),
            tcp=sim_text(self.language, f"tcp_{self.result.scene.tcp_basis}"),
        ))
        if self._edited or report.tolerance_mm != self.clearance.value():
            self.summary.setText(self.summary.text() + "；" + sim_text(self.language, "stale"))
        self.events.clear()
        for event in report.events:
            self.events.addItem(sim_text(
                self.language, "event", kind=event.kind, first=event.first_instance_id,
                second=event.second_instance_id, segment=event.segment_index,
                line=event.nc_line or "?",
            ))

    def _choose_result(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, sim_text(self.language, "reopen_result_dir")
        )
        if path:
            self.open_result(path)

    def open_result(self, path: str) -> dict[str, object]:
        if self.video.running:
            raise RuntimeError("video export is still running")
        result, profile, geometries = load_result(path)
        self.job_path.setText(str(Path(path).resolve()))
        self.result = result
        self.video.set_result()
        self._edited = False
        self.cursor = ReplayCursor(result, profile)
        self.job = SimulationJobInput(result.scene, profile, result.source, result.segments,
                                      geometries, result.deposit_steps, ())
        self.instance_selector.blockSignals(True)
        self.instance_selector.clear()
        self.instance_selector.addItems(item.instance_id for item in result.scene.instances)
        self.instance_selector.blockSignals(False)
        self.link_selector.clear()
        self.link_selector.addItems((profile.root_link_id,
                                     *(joint.child_link_id for joint in profile.joints)))
        self.joint_selector.clear()
        self.joint_selector.addItems(joint.joint_id for joint in profile.joints)
        self._jog_positions = dict(result.scene.reference_positions)
        self._show_binding()
        self._show_report()
        self._show_scope()
        self._build_actors()
        self.slider.setRange(0, len(result.segments) * 1000)
        self.slider.setValue(0)
        return self.state_json()

    def _mark_stale(self) -> None:
        if self.result is not None:
            self.summary.setText(sim_text(self.language, "stale"))

    def _seek_slider(self, value: int) -> None:
        if self.cursor is None:
            return
        pose = self.cursor.seek(value / 1000)
        index = min(int(self.cursor.position), len(self.cursor.result.segments) - 1)
        line = self.cursor.result.segments[index].nc_line
        axes = " ".join(f"{key}={position:.3f}" for key, position
                        in sorted(pose.joint_positions.items()))
        self._update_actors(pose.instance_transforms, pose.joint_positions)
        material_count = (self._material_view.bead_count if self._material_view is not None
                          else len(self.cursor.material_at_position()))
        self.position_label.setText(sim_text(
            self.language, "replay", index=index, line=line or "?",
            material=material_count, axes=axes,
        ))
        focused = self.cursor.focused_events()
        if focused:
            self.events.setCurrentRow(self.cursor.result.report.events.index(focused[0]))

    def _step(self, delta: int) -> None:
        if self.cursor is not None:
            self.slider.setValue(int(min(max(self.cursor.position + delta, 0),
                                         len(self.cursor.result.segments)) * 1000))

    def _toggle_play(self) -> None:
        if self.play_timer.isActive():
            self.play_timer.stop()
            self.play_button.setText(sim_text(self.language, "play"))
        elif self.cursor is not None:
            try:
                selected = self.video.selected_range()
            except ValueError as exc:
                self.video.status.setText(str(exc))
                return
            assert self.video.timeline is not None
            now = self.video.timeline.time_at(self.cursor.position)
            if not selected.start_s <= now < selected.end_s:
                now = selected.start_s
                self.slider.setValue(round(self.video.timeline.position_at(now) * 1000))
            self._play_origin_source_s = now
            self._play_origin_monotonic = time.monotonic()
            self.play_timer.start()
            self.play_button.setText(sim_text(self.language, "pause"))

    def _advance(self) -> None:
        if self.video.timeline is None:
            self._toggle_play()
            return
        try:
            selected = self.video.selected_range()
        except ValueError as exc:
            self.video.status.setText(str(exc))
            self._toggle_play()
            return
        seconds = min(selected.end_s, self._play_origin_source_s
                      + (time.monotonic() - self._play_origin_monotonic)
                      * self.video.selected_speed())
        self.slider.setValue(round(self.video.timeline.position_at(seconds) * 1000))
        if seconds >= selected.end_s:
            self._toggle_play()

    def _focus_event(self, item: object) -> None:
        if self.result is None:
            return
        index = self.events.row(item)
        event = self.result.report.events[index]
        self.slider.setValue(round((event.segment_index + event.u_start) * 1000))
        self.instance_selector.setCurrentText(event.first_instance_id)
        if self._vtk_view is not None and self.job is not None:
            if self._material_view is not None:
                self._material_view.highlight(event.second_instance_id)
            for instance in self.job.scene.instances:
                actor = self._actors.get(instance.instance_id)
                if actor is None:
                    continue
                selected = instance.instance_id in {
                    event.first_instance_id, event.second_instance_id
                }
                actor.GetProperty().SetColor(
                    *((1.0, 0.25, 0.18) if selected else
                      (0.95, 0.45, 0.28) if instance.role == "tool" else
                      (0.45, 0.72, 0.9))
                )
            self._vtk_view.GetRenderWindow().Render()

    def _build_actors(self) -> None:
        if self._renderer is None or self.job is None:
            return
        self._renderer.RemoveAllViewProps()
        self._actors.clear()
        self._material_view = None
        for instance in self.job.scene.instances:
            geometry = self.job.geometries.get(instance.instance_id)
            if geometry is None:
                continue
            actor = _vtk_actor(geometry)
            actor.GetProperty().SetColor(*(0.95, 0.45, 0.28) if instance.role == "tool"
                                           else (0.45, 0.72, 0.9))
            self._renderer.AddActor(actor)
            self._actors[instance.instance_id] = actor
        if self.result is not None:
            self._material_view = MaterialReplayView(self.result, self.job.profile, self._renderer)
        self._update_actors(self._actor_transforms())
        self._renderer.ResetCamera()
        camera = self._renderer.GetActiveCamera()
        focal = camera.GetFocalPoint()
        distance = camera.GetDistance()
        camera.SetPosition(
            focal[0] + distance, focal[1] - distance, focal[2] + distance
        )
        camera.SetViewUp(0, 0, 1)
        self._renderer.ResetCamera()
        self._vtk_view.GetRenderWindow().Render()

    def _actor_transforms(self) -> Mapping[str, RigidTransform]:
        if self.cursor is not None:
            return self.cursor.seek(self.cursor.position).instance_transforms
        assert self.job is not None
        return evaluate_scene_pose(self.job.scene, self.job.profile,
                                   self._jog_positions).instance_transforms

    def _update_actors(self, transforms: Mapping[str, RigidTransform],
                       positions: Mapping[str, float] | None = None) -> None:
        if self._vtk_view is None:
            return
        for name, actor in self._actors.items():
            actor.SetUserMatrix(_vtk_matrix(transforms[name]))
        if self._material_view is not None and self.cursor is not None:
            self._material_view.update(self.cursor.position, positions if positions is not None
                                      else self.cursor.seek(self.cursor.position).joint_positions)
        self._vtk_view.GetRenderWindow().Render()

    def state_json(self) -> dict[str, object]:
        return {
            "job_path": self.job_path.text(),
            "loaded": self.job is not None,
            "running": _thread_running(self._worker),
            "outcome": self.result.report.outcome if self.result is not None else None,
            "events": self.result.report.collision_events if self.result is not None else 0,
            "position": self.cursor.position if self.cursor is not None else 0,
            "stale": self.result is not None and (
                self._edited or self.result.report.tolerance_mm != self.clearance.value()
            ),
            "video": self.video.state_json(),
        }
