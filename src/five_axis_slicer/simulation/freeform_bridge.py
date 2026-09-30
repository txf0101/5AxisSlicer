"""Build a complete nominal job from the checked Freeform NC motion stream."""
from __future__ import annotations

from dataclasses import replace
import hashlib
from pathlib import Path
from typing import cast

from ..kinematics.xyzac import MachineAxisTrajectory
from ..manufacturing.controller_profile import ControllerProfile
from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from ..manufacturing.resources import NozzleProfile
from ..manufacturing.toolpath import GeneratedToolpath
from ..postprocessing.gcode_contract import filament_area_mm2
from ..postprocessing.own_ac import readback_own_ac
from ..postprocessing.thermal_program import ThermalProgramParameters, unwrap_checked_thermal_program
from .contracts import SimulationSource, SourceLocation
from .curved_deposit import curved_deposit_cells
from .deposition_curve import DepositionCurveSampler
from .freeform_nc_moves import NCMove, spatial_moves
from .geometry import Point3
from .illustrative import IllustrativeDimensions, build_illustrative_job
from .job_io import SimulationJobInput
from .material import DepositStep
from .service import SimulationSegment
from .source import generated_source


def job_from_freeform_nc(path: GeneratedToolpath, trajectory: MachineAxisTrajectory,
                         machine: MachineProfile, nozzle: NozzleProfile,
                         controller: ControllerProfile, nc_text: str,
                         destination: str | Path, *,
                         T_workpiece_from_build: RigidTransform | None = None,
                         thermal: ThermalProgramParameters | None = None,
                         curved_material: bool = True) -> SimulationJobInput:
    """Check all point and service motion; material follows the emitted TCP.

    In this nominal deposition model, the bead center is half a layer below
    the nozzle tip, along its physical axis. CAD surface normals do not define
    layer thickness. Station extrusion and actuator macros remain unmodelled.
    """
    motion = nc_text if thermal is None else unwrap_checked_thermal_program(nc_text, thermal)
    check = readback_own_ac(motion, path, trajectory, machine, nozzle, controller,
                           T_workpiece_from_build=T_workpiece_from_build)
    if not check.passed:
        raise ValueError("Freeform NC readback failed: " + ", ".join(check.issues))
    moves = spatial_moves(nc_text, path, machine)
    if not moves or machine.tool_link_id is None or machine.workpiece_link_id is None:
        raise ValueError("Freeform simulation requires complete tool and workpiece links")
    source = _source(path, trajectory, controller, nc_text, moves, machine, curved_material)
    radius = next((s.diameter_mm / 2 for s in machine.build_surfaces
                   if s.shape == "circle" and s.diameter_mm is not None), 75.0)
    segments, deposits = _motion_and_material(moves, machine, trajectory.tool_length_mm, nozzle,
                                              curved_material=curved_material)
    return build_illustrative_job(destination, source, segments, profile=machine,
        deposit_steps=deposits, tool_length_mm=trajectory.tool_length_mm, nozzle_profile=nozzle,
        dimensions=IllustrativeDimensions(table_radius_mm=radius,
            base_width_mm=max(170.0, radius * 2 + 20), base_depth_mm=max(170.0, radius * 2 + 20)))


def _source(path: GeneratedToolpath, trajectory: MachineAxisTrajectory,
            controller: ControllerProfile, text: str, moves: tuple[NCMove, ...],
            machine: MachineProfile, curved_material: bool) -> SimulationSource:
    base = generated_source(path, trajectory, initial_positions=moves[0].positions)
    issues = [item for item in base.unresolved if item != "event_order_unknown"]
    issues.extend(("initial_axes_assumed_from_first_nc_move", "service_extrusion_not_in_part_history"))
    if not curved_material and _has_rotary_deposition(moves, machine):
        # FK endpoints do not describe the deposited curve during rotary motion.
        # Preserve this gap until that curve and its approximation bound exist.
        issues.append("rotary_deposition_centerline_chord_unqualified")
    if curved_material:
        issues.append("linear_extrusion_in_joint_parameter_assumed")
    issues.extend(controller.qualification_issues)
    return replace(base, kind="imported_nc", source_sha256=hashlib.sha256(text.encode()).hexdigest(),
        nc_sha256=hashlib.sha256(text.encode()).hexdigest(), time_grade="geometry_only",
        controller_id=controller.profile_id, controller_version=controller.controller_version,
        macro_version=controller.macro_version, unresolved=tuple(dict.fromkeys(issues)),
        initial_modal={"units": "mm", "distance_mode": "absolute", "feed_mode": "units_per_minute",
                       "extrusion_mode": "relative"},
        locations=tuple(SourceLocation(index,
            operation_id=None if move.point is None else move.point.operation_id,
            layer_id=None if move.point is None else move.point.layer_id,
            point_id=None if move.point is None else move.point.point_id,
            event_id=move.event_id, nc_line=move.nc_line) for index, move in enumerate(moves)))


def _has_rotary_deposition(moves: tuple[NCMove, ...], machine: MachineProfile) -> bool:
    rotary = tuple(j.joint_id for j in machine.joints if j.joint_type == "rotary")
    return any(move.point is not None and move.point.point_type == "deposition"
               and move.extrusion_mm > 0
               and any(before.positions[axis] != move.positions[axis] for axis in rotary)
               for before, move in zip(moves, moves[1:]))


def _motion_and_material(moves: tuple[NCMove, ...], machine: MachineProfile,
                         length: float, nozzle: NozzleProfile, *, curved_material: bool = True
                         ) -> tuple[tuple[SimulationSegment, ...], tuple[DepositStep | None, ...]]:
    previous = moves[0].positions
    prior_point = moves[0].point
    segments, deposits = [], []
    area = filament_area_mm2(nozzle)
    sampler = DepositionCurveSampler(machine, length) if curved_material else None
    for index, move in enumerate(moves):
        point = move.point
        extrusion = point is not None and point.point_type == "deposition"
        segments.append(SimulationSegment(previous, move.positions,
            "extrude" if extrusion else "travel", nc_line=move.nc_line))
        step = None
        if extrusion:
            assert point is not None
            if point.layer_height_mm is None or point.bead_width_mm is None or move.extrusion_mm < 0:
                raise ValueError("Freeform deposition requires dimensions and nonnegative material")
            h0 = (prior_point.layer_height_mm if prior_point is not None else None) or point.layer_height_mm
            w0 = (prior_point.bead_width_mm if prior_point is not None else None) or point.bead_width_mm
            a, n0 = _deposit_endpoint(previous, machine, length, h0)
            b, n1 = _deposit_endpoint(move.positions, machine, length, point.layer_height_mm)
            assert machine.workpiece_link_id is not None
            step = DepositStep(index, a, b, machine.workpiece_link_id, point.layer_id, "extrude",
                move.extrusion_mm * area, point.bead_width_mm, point.layer_height_mm, n1,
                w0, h0, n0, "rounded_ruled_v3")
            if sampler is not None and step.material_mm3 > 0:
                cells = curved_deposit_cells(sampler, previous, move.positions,
                    (w0, point.bead_width_mm), (h0, point.layer_height_mm), step.material_mm3)
                step = replace(step, geometry_version="rounded_curve_v4", curve_cells=cells)
        deposits.append(step)
        previous, prior_point = move.positions, point
    return tuple(segments), tuple(deposits)


def _deposit_endpoint(positions: dict[str, float], machine: MachineProfile,
                      length: float, height: float
                      ) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    assert machine.tool_link_id is not None and machine.workpiece_link_id is not None
    fk = machine.forward_kinematics(positions)
    tool = fk[machine.tool_link_id]
    link_from_world = fk[machine.workpiece_link_id].inverse()
    tcp = tool @ RigidTransform.from_translation((0, 0, -length),
        source_frame="tcp", target_frame=machine.tool_link_id)
    inward = cast(Point3, tuple(-tool.rotation[i][2] for i in range(3)))
    center = cast(Point3, tuple(tcp.translation[i] + inward[i] * height / 2 for i in range(3)))
    normal = link_from_world.transform_vector(tuple(-v for v in inward))
    return link_from_world.transform_point(center), normal
