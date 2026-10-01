"""Bounded mesh batches retaining every deposited face and its bead identity."""
from __future__ import annotations

from bisect import bisect_left
from typing import Any

from .material import DepositedBead
from .geometry import CollisionGeometry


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
        self.birth_segments: list[int] = []
        self.limits: list[tuple[int, int]] = []
        self.mesh = vtkPolyData()
        self.mapper = vtkPolyDataMapper()
        self.mapper.SetInputData(self.mesh)
        self.mapper.SetScalarModeToUseCellData()
        self.mapper.SetColorModeToDirectScalars()
        self.actor = vtkActor()
        self.actor.SetMapper(self.mapper)
        assembly.AddPart(self.actor)
        self.attached = True
        self.shown_count = -1
        self.dirty = False
        self.selected_range: tuple[int, int] | None = None

    def add(self, bead: DepositedBead, geometry: CollisionGeometry | None = None) -> tuple[int, int]:
        from vtkmodules.vtkCommonCore import vtkUnsignedCharArray

        shape = _bead_mesh(bead, geometry)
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
        self.birth_segments.append(bead.born_segment_index)
        previous_points = self.limits[-1][1] if self.limits else 0
        self.limits.append((self.cell_count, previous_points + shape.GetNumberOfPoints()))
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
        self.shown_count = -1
        self.dirty = False
        if self.bead_count == self.capacity:
            self.inputs.clear()

    def highlight(self, interval: tuple[int, int] | None) -> None:
        if interval == self.selected_range:
            return
        active = self.mapper.GetInput()
        if interval is not None and interval[1] > active.GetNumberOfCells():
            interval = None
        colors = active.GetCellData().GetScalars()
        if colors is None:
            return
        for bounds, color in ((self.selected_range, BASE_COLOR), (interval, SELECTED_COLOR)):
            if bounds is not None:
                for index in range(*bounds):
                    colors.SetTuple3(index, *color)
        self.selected_range = interval
        colors.Modified()

    def show_prefix(self, completed_steps: int, assembly: Any) -> None:
        count = bisect_left(self.birth_segments, completed_steps)
        if count == self.shown_count:
            return
        self.highlight(None)
        if count == 0:
            if self.attached:
                assembly.RemovePart(self.actor)
            self.attached = False
            self.mapper.SetInputData(self.mesh)
        else:
            active = self.mesh if count == self.bead_count else _prefix_mesh(
                self.mesh, *self.limits[count-1])
            self.mapper.SetInputData(active)
            if not self.attached:
                assembly.AddPart(self.actor)
            self.attached = True
        self.selected_range = None
        self.shown_count = count


def _prefix_mesh(mesh: Any, cells: int, point_count: int) -> Any:
    from vtkmodules.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    import numpy as np

    prefix = vtkPolyData()
    points = vtkPoints()
    points.SetData(numpy_to_vtk(vtk_to_numpy(mesh.GetPoints().GetData())[:point_count], deep=True))
    prefix.SetPoints(points)
    polygons = mesh.GetPolys()
    offsets = np.asarray(vtk_to_numpy(polygons.GetOffsetsArray())[:cells+1], dtype=np.int64)
    connectivity = np.asarray(vtk_to_numpy(polygons.GetConnectivityArray())[:offsets[-1]], dtype=np.int64)
    faces = vtkCellArray()
    faces.SetData(numpy_to_vtkIdTypeArray(offsets, deep=True),
                  numpy_to_vtkIdTypeArray(connectivity, deep=True))
    prefix.SetPolys(faces)
    for original, target, count in (
            (mesh.GetPointData(), prefix.GetPointData(), point_count),
            (mesh.GetCellData(), prefix.GetCellData(), cells)):
        for getter, setter in ((original.GetScalars, target.SetScalars),
                               (original.GetNormals, target.SetNormals)):
            data = getter()
            if data is not None:
                copied = numpy_to_vtk(vtk_to_numpy(data)[:count], deep=True)
                copied.SetName(data.GetName())
                setter(copied)
    return prefix


def _bead_mesh(bead: DepositedBead, geometry: CollisionGeometry | None = None) -> Any:
    import numpy as np
    from vtkmodules.util.numpy_support import numpy_to_vtk, vtk_to_numpy
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkPolyData
    from .replay_render import _vtk_geometry

    shape = _vtk_geometry(bead.collision_geometry() if geometry is None else geometry)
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
