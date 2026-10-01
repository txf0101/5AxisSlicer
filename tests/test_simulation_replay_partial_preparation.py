"""Fractional replay commits exact material only after owner-thread staging."""
from threading import Event, get_ident

import numpy as np
from vtkmodules.util.numpy_support import vtk_to_numpy

from test_simulation_replay_command_preparation import _view
from five_axis_slicer.simulation.material import MaterialLedger
import five_axis_slicer.simulation.replay_partial_preparation as preparation


def _mesh(actor):
    actor.GetMapper().Update()
    mesh = actor.GetMapper().GetInput()
    return (vtk_to_numpy(mesh.GetPoints().GetData()).copy(),
            vtk_to_numpy(mesh.GetPolys().GetConnectivityArray()).copy())


def test_partial_staging_is_exact_hidden_and_runs_vtk_on_owner(monkeypatch):
    view, step = _view()
    sync, _ = _view()
    owner = get_ident()
    threads = []
    original = preparation._actor

    def actor(*args):
        threads.append(get_ident())
        return original(*args)

    monkeypatch.setattr(preparation, '_actor', actor)
    try:
        assert view.needs_preparation(.5)
        assert not view.prepare_position(.5, budget_s=0)
        view.partial_preparation.future.result(timeout=10)
        expected = MaterialLedger(machine=view.profile).apply(step, up_to_u=.5)
        for _ in range(len(expected)+1):
            ready = view.prepare_position(.5, budget_s=0)
            assert view.bead_count == 0 and view.partial_actors == []
            assert view.assemblies[step.link_id].GetParts().GetNumberOfItems() == 0
            if ready:
                break
        assert ready and not view.needs_preparation(.5)
        assert [b for b, _ in view.partial_preparation.prepared] == list(expected)
        view.update(.5, {})
        sync.update(.5, {})
        assert view.bead_count == sync.bead_count == len(expected)
        assert set(threads) == {owner}
        for (_, left, _), (_, right, _) in zip(view.partial_actors, sync.partial_actors, strict=True):
            assert all(np.array_equal(a, b) for a, b in zip(_mesh(left), _mesh(right), strict=True))
        view.update(0, {})
        assert view.bead_count == 0
        view.update(.5, {})
        assert view.bead_count == len(expected)
        assert not view.prepare_position(.75, budget_s=0)
        old_actors = list(view.partial_actors)
        assert not view.needs_preparation(.5)
        view.update(.5, {})
        assert view.partial_actors == old_actors
    finally:
        view.close()
        sync.close()


def test_replacement_and_close_never_attach_running_old_partial(monkeypatch):
    view, _ = _view()
    started, release = Event(), Event()
    original = preparation._prepare

    def blocked(*args):
        started.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(preparation, '_prepare', blocked)
    try:
        assert not view.prepare_position(.25, budget_s=.015)
        assert started.wait(5)
        future = view.partial_preparation.future
        assert not view.prepare_position(.75, budget_s=.015)
        assert view.partial_preparation.future is future
        assert view.partial_actors == [] and view.bead_count == 0
        view.update(0, {})
        release.set()
        future.result(timeout=10)
        assert not view.prepare_position(.75, budget_s=0)
        new_future = view.partial_preparation.future
        assert new_future is not future
        view.close()
        if not new_future.cancelled():
            new_future.result(timeout=10)
        assert view.partial_actors == [] and view.partial_preparation.staged == []
    finally:
        release.set()
        view.close()
