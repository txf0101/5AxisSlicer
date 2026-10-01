"""Curved cache work leaves Qt responsive and commits complete birth histories."""
from dataclasses import replace
import math
from threading import Event, get_ident

import pytest
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication
from vtkmodules.vtkRenderingCore import vtkRenderer

from test_simulation_curved_deposit import _sampler
from test_simulation_curved_ledger import _step
from test_simulation_video import _result
from five_axis_slicer.simulation.curved_command import CurvedCommand
from five_axis_slicer.simulation.material import MaterialLedger
from five_axis_slicer.simulation.replay_material import MaterialReplayView
from five_axis_slicer.simulation.replay_material_batch import MaterialMeshBatch
import five_axis_slicer.simulation.replay_command_preparation as preparation


def _view():
    start = dict(X=20, Y=0, Z=3.1, A=0, C=0)
    compact = replace(_step(), segment_index=0, curve_cells=(), curve_command=CurvedCommand(
        tuple(start.items()), tuple({**start, 'C': math.pi/2}.items()), 3, 0.005))
    result, _, _ = _result()
    profile = _sampler().machine
    result = replace(result, segments=(result.segments[0],), deposit_steps=(compact,))
    return MaterialReplayView(result, profile, vtkRenderer()), compact


def test_worker_keeps_qt_live_and_commits_exact_meshes_in_owner_thread(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QApplication.instance() or QApplication([])
    view, step = _view()
    started, release = Event(), Event()
    original = preparation._prepare
    owner = get_ident()
    mesh_threads = []
    add = MaterialMeshBatch.add

    def blocked(ledger, command):
        assert get_ident() != owner
        started.set()
        assert release.wait(5)
        return original(ledger, command)

    def attach(batch, bead, geometry=None):
        mesh_threads.append(get_ident())
        return add(batch, bead, geometry)

    monkeypatch.setattr(preparation, '_prepare', blocked)
    monkeypatch.setattr(MaterialMeshBatch, 'add', attach)
    try:
        assert not view.prepare_cache(1, budget_s=.015)
        assert started.wait(5)
        delivered = []
        QTimer.singleShot(0, lambda: delivered.append(True))
        app.processEvents()
        assert delivered == [True] and not release.is_set()
        assert view.built_steps == view.completed_steps == view.bead_count == 0
        view.update(0, {})
        release.set()
        view.command_preparation.future.result(timeout=5)
        assert not view.prepare_cache(1, budget_s=0)
        assert view.built_steps == view.bead_count == 0
        view.update(0, {})
        expected = MaterialLedger(machine=view.profile).apply(step)
        for _ in range(len(expected)):
            if view.prepare_cache(1, budget_s=0):
                break
        assert view.built_steps == 1 and view.bead_count == 0
        assert view.ledger.beads == expected
        assert set(mesh_threads) == {owner}
        view.update(1, {})
        batches = view.batches[step.link_id]
        assert view.bead_count == len(expected)
        assert sum(b.mesh.GetNumberOfCells() for b in batches) == sum(
            len(bead.collision_geometry().triangles) for bead in expected)
        assert sum(bead.material_mm3 for bead in expected) == pytest.approx(step.material_mm3)
    finally:
        release.set()
        view.command_preparation.close()


def test_close_discards_running_work_without_attaching_stale_geometry(monkeypatch):
    view, _ = _view()
    started, release = Event(), Event()
    original = preparation._prepare

    def blocked(ledger, command):
        started.set()
        assert release.wait(5)
        return original(ledger, command)

    monkeypatch.setattr(preparation, '_prepare', blocked)
    try:
        assert not view.prepare_cache(1, budget_s=.015)
        assert started.wait(5)
        future = view.command_preparation.future
        view.command_preparation.close()
        release.set()
        future.result(timeout=5)
        assert view.bead_ranges == {} and view.built_steps == view.bead_count == 0
        with pytest.raises(RuntimeError, match='closed'):
            view.prepare_cache(1, budget_s=.015)
    finally:
        release.set()
        view.command_preparation.close()


def test_worker_geometry_error_is_reported_without_committing_a_command(monkeypatch):
    view, _ = _view()

    def failed(_ledger, _step):
        raise ValueError('invalid prepared geometry')

    monkeypatch.setattr(preparation, '_prepare', failed)
    try:
        with pytest.raises(ValueError, match='invalid prepared geometry'):
            view.prepare_cache(1, budget_s=.015)
            view.command_preparation.future.result(timeout=5)
        with pytest.raises(ValueError, match='invalid prepared geometry'):
            view.prepare_cache(1, budget_s=.015)
        assert view.built_steps == view.bead_count == 0
    finally:
        view.command_preparation.close()
