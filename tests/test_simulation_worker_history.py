"""Exact worker history under increasing, reversed, cancelled and failed tasks."""
from dataclasses import replace
from queue import Queue
from threading import Event

import pytest

from five_axis_slicer.simulation import parallel_worker as worker
from five_axis_slicer.simulation.material import MaterialLedger
from five_axis_slicer.simulation.service import SimulationService
from test_simulation_parallel import _job


def _install(monkeypatch, job):
    service = SimulationService()
    monkeypatch.setattr(worker, '_job', job)
    monkeypatch.setattr(worker, '_service', service)
    monkeypatch.setattr(worker, '_history', None)
    monkeypatch.setattr(worker, '_cancel', Event())
    monkeypatch.setattr(worker, '_progress', Queue())
    return service


@pytest.mark.parametrize('order', [((0,2), (2,4), (4,6)), ((4,6), (0,2), (2,4)),
                                  ((1,4), (3,6), (0,6))])
def test_cached_chunks_equal_fresh_chunks_with_full_history(tmp_path, monkeypatch, order):
    _install(monkeypatch, _job(tmp_path))
    expected = []
    for number, (start, stop) in enumerate(order):
        worker._history = None
        expected.append(worker.check_chunk(number, start, stop, number % 2 * 0.2))
    worker._history = None
    actual = [worker.check_chunk(number, start, stop, number % 2 * 0.2)
              for number, (start, stop) in enumerate(order)]
    assert actual == expected


def test_worker_reuses_completed_commands_without_replaying_prefix(tmp_path, monkeypatch):
    _install(monkeypatch, _job(tmp_path))
    applied = []
    original = MaterialLedger.apply
    def observed(self, step, *args, **kwargs):
        applied.append(step.segment_index)
        return original(self, step, *args, **kwargs)
    monkeypatch.setattr(MaterialLedger, 'apply', observed)
    worker.check_chunk(0, 0, 2, 0)
    history = worker._history
    worker.check_chunk(1, 4, 6, 0)
    assert worker._history is history
    assert applied == [0, 1, 4, 5]
    assert len(history.checkpoints) == 7


def test_reversed_task_removes_future_beads_and_their_spatial_index(tmp_path, monkeypatch):
    job = _job(tmp_path)
    future = replace(job.deposit_steps[1], start_link_mm=(50,0,0), end_link_mm=(50,0,0))
    job = replace(job, deposit_steps=(job.deposit_steps[0], future, *job.deposit_steps[2:]))
    _install(monkeypatch, job)
    worker.check_chunk(1, 1, 2, 0)
    cached = worker.check_chunk(0, 0, 1, 0)
    assert all(event.second_instance_id != 'bead:1:0' for event in cached.raw)
    assert all(bead.born_segment_index == 0 for bead in worker._history.ledger.beads)
    worker._history = None
    assert cached == worker.check_chunk(0, 0, 1, 0)


def test_cancelled_partial_command_discards_frontier(tmp_path, monkeypatch):
    service = _install(monkeypatch, _job(tmp_path))
    original = service._check_segment
    def cancel_after_apply(state, *args, **kwargs):
        original(state, *args, **kwargs)
        state.cancelled = True
    monkeypatch.setattr(service, '_check_segment', cancel_after_apply)
    result = worker.check_chunk(0, 0, 2, 0)
    assert result.cancelled and result.completed == 0 and result.material_count == 1
    assert worker._history is None
    monkeypatch.setattr(service, '_check_segment', original)
    resumed = worker.check_chunk(0, 0, 2, 0)
    assert not resumed.cancelled and resumed.material_count == 2


def test_prefix_exception_discards_old_frontier(tmp_path, monkeypatch):
    _install(monkeypatch, _job(tmp_path))
    worker.check_chunk(0, 0, 1, 0)
    original = MaterialLedger.apply
    def fail(self, step, *args, **kwargs):
        raise ValueError('invalid frozen command')
    monkeypatch.setattr(MaterialLedger, 'apply', fail)
    with pytest.raises(ValueError, match='invalid frozen command'):
        worker.check_chunk(1, 2, 4, 0)
    assert worker._history is None
    monkeypatch.setattr(MaterialLedger, 'apply', original)
    assert worker.check_chunk(1, 2, 4, 0).material_count == 2


def test_cancellation_during_prefix_keeps_incomplete_result(tmp_path, monkeypatch):
    _install(monkeypatch, _job(tmp_path))
    worker._cancel.set()
    result = worker.check_chunk(1, 2, 4, 0)
    assert result.cancelled and result.completed == 0 and result.material_count == 0
    assert worker._history is None


def test_initializer_clears_history_for_another_frozen_job(tmp_path, monkeypatch):
    first = _job(tmp_path)
    _install(monkeypatch, first)
    worker.check_chunk(0, 0, 2, 0)
    assert worker._history is not None
    second = replace(first, deposit_steps=(None,) * len(first.segments))
    monkeypatch.setattr(worker, 'load_job', lambda path: second)
    queue = Queue()
    queue.cancel_join_thread = lambda: None
    worker.initialize('next-frozen-job.json', 1024, 1/1024, Event(), queue)
    assert worker._history is None
    assert worker.check_chunk(0, 0, 2, 0).material_count == 0


def test_curved_prefix_reuse_and_rewind_preserve_every_bead(tmp_path):
    import math
    from five_axis_slicer.manufacturing.coordinates import RigidTransform
    from five_axis_slicer.simulation.curved_command import CurvedCommand
    from five_axis_slicer.simulation.service import SimulationSegment
    from five_axis_slicer.simulation.worker_history import WorkerHistory
    from test_simulation_curved_ledger import _step
    from test_simulation_curved_deposit import _sampler

    base = _job(tmp_path)
    machine = _sampler().machine
    start = dict(X=20, Y=0, Z=3.1, A=0, C=0)
    end = {**start, 'C': math.pi/2}
    command = CurvedCommand(tuple(start.items()), tuple(end.items()), 3, 0.005)
    step = replace(_step(), segment_index=0, curve_cells=(), curve_command=command)
    scene = replace(base.scene, machine_profile_id=machine.profile_id,
        T_tool_from_tcp=RigidTransform.from_translation((0, 0, -3),
            source_frame='tcp', target_frame=machine.tool_link_id))
    job = replace(base, profile=machine, scene=scene,
        segments=(SimulationSegment(start, end, 'extrude'), SimulationSegment(end, end)),
        deposit_steps=(step, None))
    history = WorkerHistory(MaterialLedger(machine=machine))
    assert history.prepare(job, 1, lambda: False)
    beads = history.ledger.beads
    assert len(beads) > 1
    assert history.prepare(job, 2, lambda: False)
    assert history.ledger.beads == beads
    assert history.prepare(job, 0, lambda: False)
    assert history.ledger.beads == () and history.ledger.link_ids == frozenset()
    assert history.prepare(job, 1, lambda: False)
    assert history.ledger.beads == beads
    # Returning to the start must still validate the original motion/TCP.
    bad = replace(job, scene=replace(scene, T_tool_from_tcp=None, tcp_basis='default_unmeasured'))
    assert history.prepare(job, 0, lambda: False)
    with pytest.raises(ValueError, match='saved TCP offset'):
        history.prepare(bad, 1, lambda: False)
