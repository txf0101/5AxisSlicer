"""Offscreen VTK frames from the same saved scene and replay coordinates."""

from __future__ import annotations

from pathlib import Path
from dataclasses import replace
from typing import Any, Mapping

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from .geometry import CollisionGeometry
from .kinematics import evaluate_scene_pose
from .material import DepositStep, DepositedBead, MaterialLedger
from .service import ReplayCursor, SimulationResult


class SceneFrameRenderer:
    def __init__(self, result: SimulationResult, profile: MachineProfile,
                 geometries: Mapping[str, CollisionGeometry],
                 width: int, height: int) -> None:
        import vtkmodules.vtkRenderingOpenGL2  # noqa: F401
        from vtkmodules.vtkRenderingCore import vtkRenderWindow, vtkRenderer, vtkTextActor

        self.result = result
        self.profile = profile
        self.cursor = ReplayCursor(result, profile)
        self.window = vtkRenderWindow()
        self.window.SetOffScreenRendering(1)
        self.window.SetSize(width, height)
        self.window.SetMultiSamples(0)
        self.renderer = vtkRenderer()
        self.renderer.SetBackground(0.07, 0.10, 0.16)
        self.window.AddRenderer(self.renderer)
        self.actors: dict[str, Any] = {}
        self.material_assemblies: dict[str, Any] = {}
        self._ledger = MaterialLedger()
        self._completed_steps = 0
        self._partial_actors: list[tuple[Any, Any]] = []
        self._build_actors(geometries)
        self._build_material()
        self.label = vtkTextActor()
        self.label.GetTextProperty().SetFontSize(12)
        self.label.GetTextProperty().SetColor(1.0, 1.0, 1.0)
        self.label.SetPosition(18, 18)
        self.renderer.AddActor2D(self.label)
        self.render_position(0.0, 0.0)
        self._fix_camera(geometries)
        self.window.Render()

    def _fix_camera(self, geometries: Mapping[str, CollisionGeometry]) -> None:
        bounds = self._motion_bounds(geometries)
        center = tuple((bounds[i] + bounds[i + 1]) / 2 for i in (0, 2, 4))
        span = max(bounds[1] - bounds[0], bounds[3] - bounds[2],
                   bounds[5] - bounds[4], 1.0)
        camera = self.renderer.GetActiveCamera()
        camera.SetFocalPoint(*center)
        camera.SetPosition(center[0] + span, center[1] - 1.5 * span,
                           center[2] + 0.9 * span)
        camera.SetViewUp(0, 0, 1)
        self.renderer.ResetCamera(bounds)

    def _motion_bounds(self, geometries: Mapping[str, CollisionGeometry]
                       ) -> tuple[float, float, float, float, float, float]:
        limits = [[float("inf"), float("-inf")] for _ in range(3)]
        segments = self.result.segments
        stride = max(1, len(segments) // 256)
        indices = set(range(0, len(segments), stride)) | {len(segments) - 1}
        for index in sorted(indices):
            for positions in (segments[index].start_positions, segments[index].end_positions):
                pose = evaluate_scene_pose(self.result.scene, self.profile, positions)
                for name, transform in pose.instance_transforms.items():
                    geometry = geometries.get(name)
                    if geometry is None:
                        continue
                    for axis in range(3):
                        limits[axis][0] = min(limits[axis][0],
                                              transform.translation[axis] - geometry.radius_bound_mm)
                        limits[axis][1] = max(limits[axis][1],
                                              transform.translation[axis] + geometry.radius_bound_mm)
        if any(low == float("inf") for low, _ in limits):
            return (-1, 1, -1, 1, -1, 1)
        return tuple(value for low, high in limits for value in (low, high))  # type: ignore[return-value]

    def _build_actors(self, geometries: Mapping[str, CollisionGeometry]) -> None:
        from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper

        for instance in self.result.scene.instances:
            geometry = geometries.get(instance.instance_id)
            if geometry is None:
                continue
            source = _vtk_geometry(geometry)
            mapper = vtkPolyDataMapper()
            if geometry.kind == "mesh":
                mapper.SetInputData(source)
            else:
                mapper.SetInputConnection(source.GetOutputPort())
            actor = vtkActor()
            actor.SetMapper(mapper)
            if geometry.kind == "cylinder":
                actor.RotateX(90)
            actor.GetProperty().SetColor(
                *((0.96, 0.47, 0.20) if instance.role == "tool" else
                  (0.38, 0.73, 0.95) if instance.role == "workpiece" else
                  (0.66, 0.72, 0.79))
            )
            self.renderer.AddActor(actor)
            self.actors[instance.instance_id] = actor

    def _build_material(self) -> None:
        from vtkmodules.vtkRenderingCore import vtkAssembly

        for step in self.result.deposit_steps:
            if step is None or step.link_id in self.material_assemblies:
                continue
            assembly = vtkAssembly()
            self.material_assemblies[step.link_id] = assembly
            self.renderer.AddActor(assembly)

    def render_position(self, position: float, source_time_s: float) -> None:
        pose = self.cursor.seek(position)
        for instance_id, actor in self.actors.items():
            actor.SetUserMatrix(_vtk_matrix(pose.instance_transforms[instance_id]))
        self._update_material(position, pose.joint_positions)
        self.label.SetInput(
            f"t={source_time_s:.3f}s  segment={position:.3f}\n"
            f"{self.result.report.outcome} | {self.result.scene.setup_basis}"
        )
        self.window.Render()

    def _update_material(self, position: float, positions: Mapping[str, float]) -> None:
        for assembly, actor in self._partial_actors:
            assembly.RemovePart(actor)
        self._partial_actors.clear()
        completed = min(int(position), len(self.result.segments))
        if completed < self._completed_steps:
            self._ledger = MaterialLedger()
            self._completed_steps = 0
            for assembly in self.material_assemblies.values():
                assembly.GetParts().RemoveAllItems()
        for index in range(self._completed_steps, completed):
            step = self._step(index)
            if step is not None:
                self._add_beads(self._ledger.apply(step))
        self._completed_steps = completed
        if completed < len(self.result.segments) and position > completed:
            step = self._step(completed)
            if step is not None and step.event_type == "extrude":
                fraction = position - completed
                end = tuple(step.start_link_mm[axis] + fraction * (
                    step.end_link_mm[axis] - step.start_link_mm[axis]
                ) for axis in range(3))
                partial = replace(step, end_link_mm=(end[0], end[1], end[2]),
                                  material_mm3=step.material_mm3 * fraction)
                temporary = MaterialLedger()
                self._partial_actors = self._add_beads(temporary.apply(partial))
        transforms = self.profile.forward_kinematics(positions)
        for link, assembly in self.material_assemblies.items():
            assembly.SetUserMatrix(_vtk_matrix(transforms[link]))

    def _step(self, index: int) -> DepositStep | None:
        return self.result.deposit_steps[index] if index < len(self.result.deposit_steps) else None

    def _add_beads(self, beads: tuple[DepositedBead, ...]) -> list[tuple[Any, Any]]:
        from vtkmodules.vtkFiltersSources import vtkCubeSource
        from vtkmodules.vtkRenderingCore import vtkActor, vtkPolyDataMapper

        added: list[tuple[Any, Any]] = []
        for bead in beads:
            length = max(1e-6, sum((a - b) ** 2 for a, b in zip(
                bead.start_link_mm, bead.end_link_mm, strict=True
            )) ** 0.5)
            cube = vtkCubeSource()
            cube.SetXLength(length)
            cube.SetYLength(bead.width_mm)
            cube.SetZLength(bead.height_mm)
            mapper = vtkPolyDataMapper()
            mapper.SetInputConnection(cube.GetOutputPort())
            actor = vtkActor()
            actor.SetMapper(mapper)
            actor.SetUserMatrix(_vtk_matrix(bead.T_link_from_bead()))
            actor.GetProperty().SetColor(0.95, 0.82, 0.22)
            assembly = self.material_assemblies[bead.link_id]
            assembly.AddPart(actor)
            added.append((assembly, actor))
        return added

    def write_png(self, path: Path) -> None:
        from vtkmodules.vtkIOImage import vtkPNGWriter
        from vtkmodules.vtkRenderingCore import vtkWindowToImageFilter

        capture = vtkWindowToImageFilter()
        capture.SetInput(self.window)
        capture.ReadFrontBufferOff()
        capture.Update()
        writer = vtkPNGWriter()
        writer.SetFileName(str(path))
        writer.SetInputConnection(capture.GetOutputPort())
        writer.Write()
        if not path.is_file() or path.stat().st_size == 0:
            raise OSError(f"VTK frame was not written: {path}")


def _vtk_geometry(geometry: CollisionGeometry) -> Any:
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkCellArray, vtkPolyData
    from vtkmodules.vtkFiltersSources import vtkCubeSource, vtkCylinderSource, vtkSphereSource

    source: Any
    if geometry.kind == "sphere":
        source = vtkSphereSource()
        source.SetRadius(geometry.dimensions_mm[0])
        source.SetThetaResolution(24)
        source.SetPhiResolution(18)
        return source
    if geometry.kind == "box":
        source = vtkCubeSource()
        source.SetXLength(geometry.dimensions_mm[0])
        source.SetYLength(geometry.dimensions_mm[1])
        source.SetZLength(geometry.dimensions_mm[2])
        return source
    if geometry.kind == "cylinder":
        source = vtkCylinderSource()
        source.SetRadius(geometry.dimensions_mm[0])
        source.SetHeight(geometry.dimensions_mm[1])
        source.SetResolution(32)
        return source
    points = vtkPoints()
    for vertex in geometry.vertices_mm:
        points.InsertNextPoint(*vertex)
    faces = vtkCellArray()
    for triangle in geometry.triangles:
        faces.InsertNextCell(3)
        for vertex_id in triangle:
            faces.InsertCellPoint(vertex_id)
    mesh = vtkPolyData()
    mesh.SetPoints(points)
    mesh.SetPolys(faces)
    return mesh


def _vtk_matrix(transform: RigidTransform) -> Any:
    from vtkmodules.vtkCommonMath import vtkMatrix4x4

    matrix = vtkMatrix4x4()
    for row in range(4):
        for column in range(4):
            matrix.SetElement(row, column, transform.matrix[row][column])
    return matrix
