"""Spawn checks must match serial history, boundaries, clearance and cancellation."""
from dataclasses import replace
import hashlib
import gzip
import json

import pytest

from five_axis_slicer.simulation.job_io import SimulationJobInput
from five_axis_slicer.simulation.material import DepositStep
from five_axis_slicer.simulation.parallel import run_job
from five_axis_slicer.simulation.service import SimulationJobOwner, SimulationSegment
from test_simulation_service import _input


def _job(tmp_path):
    scene, profile, geometry, source, _ = _input()
    asset = tmp_path / 'analytic.stl'
    asset.write_bytes(b'analytic')
    scene = replace(scene, assets=(replace(scene.assets[0], path=str(asset),
        sha256=hashlib.sha256(b'analytic').hexdigest()),))
    segments = tuple(SimulationSegment({'X':x}, {'X':x}, event, nc_line=i+1)
        for i, (x,event) in enumerate(((50,'extrude'), (50,'extrude'),
            (0,'travel'), (0,'travel'), (0,'extrude'), (0,'extrude'))))
    steps = (
        DepositStep(0, (0,0,0), (0,0,0), 'c_table', 'L0', 'extrude', 1, 1, 0.4),
        DepositStep(1, (100,0,0), (100,0,0), 'c_table', 'L0', 'extrude', 1, 1, 0.4),
        None, None,
        DepositStep(4, (0,0,0), (0,0,0), 'c_table', 'L1', 'extrude', 0, 1, 0.4),
        DepositStep(5, (0,0,0), (0,0,0), 'c_table', 'L2', 'extrude', 0, 1, 0.4),
    )
    return SimulationJobInput(scene, profile, source, segments, geometry, steps, ())


@pytest.mark.parametrize('chunks,clearance', [(2,0), (3,0.2)])
def test_spawn_report_equals_serial_with_history_and_cross_chunk_events(tmp_path, chunks, clearance):
    job = _job(tmp_path)
    direct = run_job(job, clearance_mm=clearance)
    progress = []
    parallel = run_job(job, workers=2, chunks=chunks, clearance_mm=clearance,
        working_directory=tmp_path, progress=lambda done,total: progress.append((done,total)))
    assert parallel.report.to_json() == direct.report.to_json()
    assert parallel.material_count == direct.material_count == 2
    assert any(e.segment_index == 2 and e.second_instance_id == 'bead:0:0'
               for e in parallel.report.events)
    assert any(e.segment_index == 2 and e.end_segment_index == 3
               for e in parallel.report.events)
    assert progress[-1] == (6,6)
    assert [x[0] for x in progress] == sorted(x[0] for x in progress)
    assert not list(tmp_path.glob('.simulation_check_*'))


def test_spawn_owner_cancel_retains_previous_result(tmp_path):
    job = _job(tmp_path)
    owner = SimulationJobOwner()
    previous = owner.run(job.scene, job.profile, job.geometries, job.source, job.segments,
                         deposit_steps=job.deposit_steps)
    cancelled = owner.run(job.scene, job.profile, job.geometries, job.source, job.segments,
        deposit_steps=job.deposit_steps, workers=2, working_directory=str(tmp_path),
        progress=lambda done,total: owner.cancel())
    assert cancelled.report.outcome == 'incomplete'
    assert cancelled.report.job_status == 'cancelled'
    assert owner.current is previous
    assert not list(tmp_path.glob('.simulation_check_*'))


def test_completed_checkpoint_resume_integrity_and_changed_budget(tmp_path, monkeypatch):
    import five_axis_slicer.simulation.parallel as execution
    from five_axis_slicer.simulation.checkpoints import ChunkStore
    from five_axis_slicer.simulation.service import SimulationService

    job = _job(tmp_path)
    checkpoints = tmp_path / 'checkpoints'
    first = run_job(job, workers=2, chunks=2, working_directory=tmp_path,
                    checkpoint_directory=checkpoints)
    store = ChunkStore(checkpoints, job, SimulationService(), [0,3,6], 0)
    assert len(list(store.root.glob('chunk_*.json.gz'))) == 2
    assert store.load(0).completed == 3
    changed = ChunkStore(checkpoints, job, SimulationService(minimum_u_span=1/128), [0,3,6], 0)
    assert changed.fingerprint != store.fingerprint

    def unavailable(*args):
        raise AssertionError('completed chunks must not be recomputed')

    monkeypatch.setattr(execution, 'check_chunk', unavailable)
    progress = []
    resumed = run_job(job, workers=2, chunks=2, working_directory=tmp_path,
        checkpoint_directory=checkpoints, progress=lambda done,total: progress.append((done,total)))
    assert resumed.report == first.report
    assert progress == [(6,6)]
    chunk_path = store.root / 'chunk_0000.json.gz'
    wrapper = json.loads(gzip.decompress(chunk_path.read_bytes()))
    wrapper['payload']['checked'] = 0
    chunk_path.write_bytes(gzip.compress(json.dumps(wrapper).encode()))
    with pytest.raises(ValueError, match='content fingerprint'):
        store.load(0)


def test_nested_contact_witness_never_shortens_event_interval():
    from five_axis_slicer.simulation.contracts import SimulationEvent
    from five_axis_slicer.simulation.material import merge_events

    events = (
        SimulationEvent('whole','collision','tool','bead',0,0,1,
                         contact_point_machine_mm=(1,2,3)),
        SimulationEvent('witness','collision','tool','bead',0,0.5,0.5),
        SimulationEvent('inner','collision','tool','bead',0,0.6,0.7),
    )
    merged = merge_events(events)
    assert len(merged) == 1
    assert (merged[0].start_u, merged[0].end_u) == (0,1)
    assert SimulationEvent.from_json(events[0].to_json()) == events[0]


def test_compact_curved_commands_preserve_spawn_prefix_history_and_collision(tmp_path):
    import math
    from test_simulation_curved_ledger import _step
    from test_simulation_curved_deposit import _sampler
    from five_axis_slicer.manufacturing.coordinates import RigidTransform
    from five_axis_slicer.simulation.curved_command import CurvedCommand
    base = _job(tmp_path)
    machine = _sampler().machine
    start = dict(X=20, Y=0, Z=3.1, A=0, C=0)
    end = {**start, 'C': math.pi/2}
    command = CurvedCommand(tuple(start.items()), tuple(end.items()), 3, 0.005)
    step = replace(_step(), segment_index=0, curve_cells=(), curve_command=command)
    scene = replace(base.scene, machine_profile_id=machine.profile_id,
        T_tool_from_tcp=RigidTransform.from_translation((0, 0, -3),
            source_frame='tcp', target_frame=machine.tool_link_id))
    # Print with the tool body above the bead, then lower it into the completed
    # curved bead in the second block. Omitting its prefix would miss this hit.
    probe = {**end, 'Z': 0.1}
    job = replace(base, profile=machine, scene=scene,
        segments=(SimulationSegment(start, end, 'extrude'), SimulationSegment(end, probe)),
        deposit_steps=(step, None))
    direct = run_job(job)
    spawned = run_job(job, workers=2, chunks=2, working_directory=tmp_path)
    assert spawned.report.to_json() == direct.report.to_json()
    assert spawned.material_count == direct.material_count > 1
    assert spawned.deposit_steps == direct.deposit_steps
    assert any(event.segment_index == 1 and event.second_instance_id.startswith('bead:0:')
               for event in spawned.report.events)


def test_nominal_curve_uncertainty_and_deep_hit_match_across_spawn_boundary(tmp_path):
    from five_axis_slicer.simulation.bead_geometry import BeadSweep
    from five_axis_slicer.simulation.curved_deposit import CurvedDepositCell
    from five_axis_slicer.simulation.nozzle_geometry import nozzle_collision_geometry
    from five_axis_slicer.simulation.persistence import save_result, load_result
    from test_simulation_nominal_material import _nozzle

    base = _job(tmp_path)
    sweep = BeadSweep.fitted_nominal((2, 0, 0), (4, 0, 0),
        (0.8, 0.8), (0.2, 0.2), ((0, 0, 1), (0, 0, 1)), 0.3)
    cell = CurvedDepositCell(0, 1, sweep, 0.02)
    step = DepositStep(0, sweep.start_mm, sweep.end_mm, 'c_table', 'L0', 'extrude',
        0.3, 0.8, 0.2, (0, 0, 1), geometry_version='rounded_curve_v4', curve_cells=(cell,))
    segments = (SimulationSegment({'X': 2, 'Z': 0.1}, {'X': 4, 'Z': 0.1}, 'extrude'),
        SimulationSegment({'X': 4, 'Z': 0.1}, {'X': 3, 'Z': 0.1}),
        SimulationSegment({'X': 3, 'Z': 0.1}, {'X': 3, 'Z': 0.02}))
    geometry = {**base.geometries, 'tool_body': nozzle_collision_geometry(_nozzle())}
    job = replace(base, segments=segments, geometries=geometry, deposit_steps=(step, None, None))
    direct = run_job(job)
    spawned = run_job(job, workers=2, chunks=2, working_directory=tmp_path)
    assert spawned.report == direct.report
    assert spawned.material_count == direct.material_count == 2
    assert spawned.report.material_unresolved_intervals > 0
    assert any(label.startswith('material:1:tool_body:bead:0:')
               for label in spawned.report.unknown_items)
    assert any(event.segment_index == 2 and event.second_instance_id.startswith('bead:0:')
               for event in spawned.report.events)
    save_result(tmp_path/'result', spawned, job.profile, geometry)
    reopened, _, _ = load_result(tmp_path/'result')
    assert reopened == spawned


def test_cpu_scheduler_adapts_across_heterogeneous_cpus_and_ram(tmp_path, monkeypatch):
    from five_axis_slicer.simulation.cpu_scheduler import (
        CpuTopology,
        adaptive_chunk_boundaries,
        detect_cpu_topology,
        recommend_workers,
    )

    monkeypatch.delenv('FIVE_AXIS_SIM_WORKERS', raising=False)
    live = detect_cpu_topology()
    assert live.logical_cores >= live.physical_cores >= 1
    assert live.total_ram_bytes >= live.available_ram_bytes > 0

    # Small jobs stay in-process (1 worker) to avoid process spawn latency.
    hybrid_20t = CpuTopology(20, 14, 6, 8, True, 34_000_000_000, 16_000_000_000)
    assert recommend_workers(250, topology=hybrid_20t) == 1
    # 14C/20T hybrid (6P/12T + 8E): 14 + 6//2 = 17 workers CLI, 16 workers Desktop UI.
    assert recommend_workers(50_000, topology=hybrid_20t) == 17
    assert recommend_workers(50_000, reserve_ui_core=True, topology=hybrid_20t) == 16

    # 4C/8T laptop, 24C/32T desktop, and 64C/128T workstation (Win32 60-worker ceiling).
    laptop_8t = CpuTopology(8, 4, 4, 0, False, 16_000_000_000, 8_000_000_000)
    assert recommend_workers(50_000, reserve_ui_core=True, topology=laptop_8t) == 5
    desktop_32t = CpuTopology(32, 24, 8, 16, True, 64_000_000_000, 48_000_000_000)
    assert recommend_workers(90_000, topology=desktop_32t) == 28
    workstation_128t = CpuTopology(128, 64, 64, 0, False, 256_000_000_000, 192_000_000_000)
    assert recommend_workers(90_000, topology=workstation_128t) <= 60

    # Low-RAM machine on a huge 886k-segment impeller job caps workers safely before OOM.
    low_ram = CpuTopology(20, 14, 6, 8, True, 16_000_000_000, 3_200_000_000)
    assert 1 <= recommend_workers(886_000, topology=low_ram) <= 2

    # Tapered cost-weighted partitioning creates finer tail chunks than early chunks.
    base = _job(tmp_path)
    n = 2400
    segs = tuple(
        SimulationSegment({'X': float(i % 40), 'C': 0.01 * i if i >= 1600 else 0.0},
                          {'X': float((i + 1) % 40), 'C': 0.01 * (i + 1) if i >= 1600 else 0.0},
                          'extrude')
        for i in range(n)
    )
    deps = tuple(DepositStep(i, (0, 0, 0), (1, 0, 0), 'c_table', 'L0', 'extrude', 0.2, 0.5, 0.2)
                 for i in range(n))
    big_job = replace(base, segments=segs, deposit_steps=deps)
    bounds = adaptive_chunk_boundaries(big_job, 8, topology=hybrid_20t)
    assert bounds[0] == 0 and bounds[-1] == n
    assert all(a < b for a, b in zip(bounds[:-1], bounds[1:]))
    spans = [b - a for a, b in zip(bounds[:-1], bounds[1:])]
    assert sum(spans[:4]) > sum(spans[-4:]) * 2

