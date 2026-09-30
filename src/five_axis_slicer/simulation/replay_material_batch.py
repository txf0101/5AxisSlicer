"""Bounded mesh batches retaining every deposited face and its bead identity."""
from __future__ import annotations

from typing import Any

from .material import DepositedBead


BASE_COLOR = (242, 209, 56)
SELECTED_COLOR = (255, 64, 46)


class MaterialMeshBatch:
    capacity = 512

    def __init__(self, assembly: Any) -> None:
        from vtkmodules.vtkCommonDataModel import vtkPolyData
        from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper

        self.inputs: list[Any] = []
        self.bead_count = 0
        self.cell_count = 0
        self.mesh = vtkPolyData()
        self.mapper = vtkPolyDataMapper()
        self.mapper.SetInputData(self.mesh)
        self.mapper.SetScalarModeToUseCellData()
        self.mapper.SetColorModeToDirectScalars()
        self.actor = vtkActor()
        self.actor.SetMapper(self.mapper)
        assembly.AddPart(self.actor)
        self.dirty = False
        self.selected_range: tuple[int, int] | None = None

    def add(self, bead: DepositedBead) -> tuple[int, int]:
        from vtkmodules.vtkCommonCore import vtkUnsignedCharArray

        shape = _bead_mesh(bead)
        count = shape.GetNumberOfCells()
        colors = vtkUnsignedCharArray()
        colors.SetName("material_rgb")
        colors.SetNumberOfComponents(3)
        colors.SetNumberOfTuples(count)
        for component, value in enumerate(BASE_COLOR):
            colors.FillComponent(component, value)
        shape.GetCellData().SetScalars(colors)
        interval = (self.cell_count, self.cell_count + count)
        self.inputs.append(shape)
        self.cell_count += count
        self.bead_count += 1
        self.dirty = True
        return interval

    def flush(self) -> None:
        if not self.dirty:
            return
        from vtkmodules.vtkFiltersCore import vtkAppendPolyData

        append = vtkAppendPolyData()
        append.SetOutputPointsPrecision(1)  # vtkAlgorithm.DOUBLE_PRECISION
        for shape in self.inputs:
            append.AddInputData(shape)
        append.Update()
        self.mesh.DeepCopy(append.GetOutput())
        self.selected_range = None
        self.dirty = False
        if self.bead_count == self.capacity:
            self.inputs.clear()

    def highlight(self, interval: tuple[int, int] | None) -> None:
        if interval == self.selected_range:
            return
        colors = self.mesh.GetCellData().GetScalars()
        if colors is None:
            return
        for bounds, color in ((self.selected_range, BASE_COLOR), (interval, SELECTED_COLOR)):
            if bounds is not None:
                for index in range(*bounds):
                    colors.SetTuple3(index, *color)
        self.selected_range = interval
        colors.Modified()


def _bead_mesh(bead: DepositedBead) -> Any:
    import numpy as np
    from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkPolyData
    from .replay_render import _vtk_geometry

    shape = _vtk_geometry(bead.collision_geometry())
    if hasattr(shape, "GetOutputPort"):
        shape.Update()
        shape = shape.GetOutput()
    transform = bead.T_link_from_bead()
    vertices = vtk_to_numpy(shape.GetPoints().GetData())
    # Use double precision before applying the local rigid transform.
    vertices = np.asarray(vertices, dtype=np.float64) @ np.asarray(transform.rotation).T
    vertices += np.asarray(transform.translation)
    points = vtkPoints()
    points.SetData(numpy_to_vtk(vertices, deep=True))
    transformed = vtkPolyData()
    transformed.ShallowCopy(shape)
    transformed.SetPoints(points)
    for source_attributes, target_attributes in (
            (shape.GetPointData(), transformed.GetPointData()),
            (shape.GetCellData(), transformed.GetCellData())):
        normals = source_attributes.GetNormals()
        if normals is not None:
            rotated = vtk_to_numpy(normals) @ np.asarray(transform.rotation).T
            target_attributes.SetNormals(numpy_to_vtk(rotated, deep=True))
    return transformed
