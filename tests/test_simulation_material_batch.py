"""Batch boundaries preserve material faces, highlighting and birth order."""
from dataclasses import replace

import numpy as np
import pytest

from test_simulation_video import _result
from five_axis_slicer.simulation.material import DepositStep, MaterialLedger
from five_axis_slicer.simulation.replay_material import MaterialReplayView
from five_axis_slicer.simulation.replay_material_batch import BASE_COLOR, SELECTED_COLOR


def test_batch_boundary_geometry_highlight_and_rewind(monkeypatch):
    from vtkmodules.util.numpy_support import vtk_to_numpy
    from vtkmodules.vtkRenderingCore import vtkRenderer

    result, profile, _ = _result()
    steps = tuple(DepositStep(i, (i, 0, 0), (i+0.5, 0, 0), profile.workpiece_link_id,
        "L0", "extrude", 0.05, 0.5, 0.3, normal_link=(0, 0, 1),
        geometry_version="rounded_ruled_v3") for i in range(513))
    segments = tuple(replace(result.segments[0], start_positions={"X": float(i)},
        end_positions={"X": i+0.5}, event_type="extrude") for i in range(513))
    result = replace(result, segments=segments, deposit_steps=steps)
    view = MaterialReplayView(result, profile, vtkRenderer())
    view.update(512, {})
    assert view.bead_count == 512
    assert len(view.batches[profile.workpiece_link_id]) == 1
    view.highlight("bead:511:0")
    view.update(513, {})
    batches = view.batches[profile.workpiece_link_id]
    assert [batch.bead_count for batch in batches] == [512, 1]
    first = batches[0]
    colors = vtk_to_numpy(first.mesh.GetCellData().GetScalars())
    _, (lo, hi) = view.bead_ranges["bead:511:0"]
    assert np.all(colors[:lo] == BASE_COLOR)
    assert np.all(colors[lo:hi] == SELECTED_COLOR)
    assert np.all(vtk_to_numpy(batches[1].mesh.GetCellData().GetScalars()) == BASE_COLOR)
    expected_vertices, expected_faces = [], 0
    ledger = MaterialLedger(machine=profile)
    for step in steps[:512]:
        for bead in ledger.apply(step):
            geometry = bead.collision_geometry()
            expected_vertices.extend(bead.T_link_from_bead().transform_point(v)
                                     for v in geometry.vertices_mm)
            expected_faces += len(geometry.triangles)
    assert first.mesh.GetNumberOfCells() == expected_faces
    assert vtk_to_numpy(first.mesh.GetPoints().GetData()) == pytest.approx(np.asarray(expected_vertices))
    monkeypatch.setattr(view.ledger, "apply", lambda _step: pytest.fail("cached history was rebuilt"))
    view.update(511.5, {})
    assert view.completed_steps == 511
    assert view.bead_count == 512
    assert not batches[1].attached
    assert batches[0].shown_count == 511
    assert len(view.partial_actors) == 1
    assert view.partial_actors[0][1].GetProperty().GetColor() == pytest.approx((1, 0.25, 0.18))
    prefix = batches[0].mapper.GetInput()
    first_bead_points = len(ledger.beads[0].collision_geometry().vertices_mm)
    assert vtk_to_numpy(prefix.GetPoints().GetData()) == pytest.approx(
        np.asarray(expected_vertices[:-first_bead_points]))
    assert np.all(vtk_to_numpy(prefix.GetCellData().GetScalars()) == BASE_COLOR)
    view.update(513, {})
    assert batches[1].attached
    assert view.bead_count == 513
    assert vtk_to_numpy(first.mesh.GetPoints().GetData()) == pytest.approx(np.asarray(expected_vertices))
    view.update(0, {})
    assert view.bead_count == 0
    assert view.ledger.checkpoint() == 513
    assert view.assemblies[profile.workpiece_link_id].GetParts().GetNumberOfItems() == 0


def test_box_mesh_normals_follow_bead_rotation():
    from vtkmodules.util.numpy_support import vtk_to_numpy
    from five_axis_slicer.simulation.replay_material_batch import _bead_mesh
    from five_axis_slicer.simulation.replay_render import _vtk_geometry

    _, profile, _ = _result()
    step = DepositStep(0, (0, 0, 0), (0, 0.5, 0), profile.workpiece_link_id,
                       "L0", "extrude", 0.05, 0.5, 0.3)
    bead = MaterialLedger(machine=profile).apply(step)[0]
    original = _vtk_geometry(bead.collision_geometry())
    original.Update()
    normals = vtk_to_numpy(original.GetOutput().GetPointData().GetNormals())
    actual = vtk_to_numpy(_bead_mesh(bead).GetPointData().GetNormals())
    assert actual == pytest.approx(normals @ np.asarray(bead.T_link_from_bead().rotation).T)


def test_preparation_yields_without_changing_visible_history(monkeypatch):
    from vtkmodules.vtkRenderingCore import vtkRenderer

    result, profile, _ = _result()
    steps = tuple(DepositStep(i, (i, 0, 0), (i+0.5, 0, 0), profile.workpiece_link_id,
        "L0", "extrude", .05, .5, .3) for i in range(3))
    result = replace(result, segments=(result.segments[0],)*3, deposit_steps=steps)
    view = MaterialReplayView(result, profile, vtkRenderer())
    assert not view.prepare_cache(3, budget_s=0)
    assert view.built_steps == 1
    assert view.completed_steps == view.bead_count == 0
    view.update(0, {})
    assert view.assemblies[profile.workpiece_link_id].GetParts().GetNumberOfItems() == 0
    assert view.prepare_cache(3)
    monkeypatch.setattr(view.ledger, "apply", lambda _step: pytest.fail("prepared history rebuilt"))
    view.update(3, {})
    assert view.bead_count == 3
