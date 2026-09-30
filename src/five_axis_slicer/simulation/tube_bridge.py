"""Carry a current Tube product into an explicitly nominal collision scene."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Mapping

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.machine import MachineProfile
from ..manufacturing.resources import NozzleProfile
from ..manufacturing.toolpath import ToolpathPoint
from ..manufacturing.toolpath import GeneratedToolpath
from ..kinematics.xyzac import MachineAxisTrajectory
from .contracts import SimulationSource
from ..postprocessing.tube_product import TubeProductResult
from .illustrative import IllustrativeDimensions, build_illustrative_job
from .job_io import SimulationJobInput
from .material import DepositStep
from .service import SimulationSegment
from .source import generated_source


def job_from_tube_product(
    product: TubeProductResult, profile: MachineProfile, destination: str | Path,
    *, max_segments: int | None = None, nozzle_profile: NozzleProfile | None = None,
) -> SimulationJobInput:
    """Use every generated point and its actual axis solution, without claiming calibration."""
    path, trajectory = product.toolpath, product.trajectory
    if not path.points or len(path.points) != len(trajectory.samples):
        raise ValueError("Tube product has no aligned path and axis trajectory")
    if trajectory.machine_profile_id != profile.profile_id:
        raise ValueError("Tube product uses a different machine profile")
    if trajectory.source_toolpath_id != path.toolpath_id:
        raise ValueError("Tube trajectory belongs to another toolpath")
    if product.generation_context is None:
        raise ValueError("Tube product has no saved build placement")
    transform = RigidTransform.from_json(
        product.generation_context["T_workpiece_from_build"]
    )
    if (transform.source_frame != "build"
            or transform.target_frame != profile.workpiece_link_id):
        raise ValueError("Tube product build placement does not match the machine")
    if path.coordinate_frame != "workpiece_build":
        raise ValueError("Tube product path is not in workpiece build coordinates")
    initial = dict(trajectory.samples[0].joint_positions)
    source = generated_source(path, trajectory, initial_positions=initial)
    segments, deposits = _motion_and_deposits(path, trajectory, transform, profile)
    issues = _nozzle_issues(nozzle_profile)
    source = replace(
        source, time_grade="geometry_only",
        unresolved=tuple(dict.fromkeys((*source.unresolved, *issues))),
    )
    if max_segments is not None and len(segments) > max_segments:
        source, segments, deposits, sampling_issues = _sample_input(
            source, segments, deposits, max_segments)
        issues.extend(sampling_issues)
    radius = next((surface.diameter_mm / 2 for surface in profile.build_surfaces
                   if surface.shape == "circle" and surface.diameter_mm is not None), 75.0)
    dimensions = IllustrativeDimensions(
        table_radius_mm=radius, base_width_mm=max(170.0, radius * 2 + 20),
        base_depth_mm=max(170.0, radius * 2 + 20),
    )
    job = build_illustrative_job(
        destination, source, tuple(segments), profile=profile,
        deposit_steps=tuple(deposits), dimensions=dimensions,
        tool_length_mm=trajectory.tool_length_mm, nozzle_profile=nozzle_profile,
    )
    return replace(job, asset_issues=tuple(issues))


def _motion_and_deposits(path: GeneratedToolpath, trajectory: MachineAxisTrajectory,
                         transform: RigidTransform, profile: MachineProfile
                         ) -> tuple[list[SimulationSegment], list[DepositStep | None]]:
    segments: list[SimulationSegment] = []
    deposits: list[DepositStep | None] = []
    previous: Mapping[str, float] = trajectory.samples[0].joint_positions
    previous_time = trajectory.samples[0].time_s
    for index, (point, sample) in enumerate(zip(path.points, trajectory.samples, strict=True)):
        if sample.source_point_id != point.point_id:
            raise ValueError(f"Tube axis sample differs from point {index}")
        event_type = "extrude" if point.point_type == "deposition" else "travel"
        segments.append(SimulationSegment(
            previous, sample.joint_positions, event_type,
            time_start_s=previous_time, time_end_s=sample.time_s,
        ))
        if event_type == "extrude":
            prior = path.points[index - 1] if index else point
            deposits.append(_deposit_step(index, prior, point, transform, profile))
        else:
            deposits.append(None)
        previous = sample.joint_positions
        previous_time = sample.time_s
    return segments, deposits


def _deposit_step(index: int, prior: ToolpathPoint, point: ToolpathPoint,
                  transform: RigidTransform, profile: MachineProfile) -> DepositStep:
    if point.bead_width_mm is None or point.layer_height_mm is None:
        raise ValueError(f"Tube deposition dimensions are missing at {index}")
    assert profile.workpiece_link_id is not None
    return DepositStep(
        index, transform.transform_point(prior.position),
        transform.transform_point(point.position), profile.workpiece_link_id,
        point.layer_id, "extrude", point.material_volume_mm3,
        point.bead_width_mm, point.layer_height_mm,
        normal_link=_deposition_normal(point, transform),
        start_width_mm=prior.bead_width_mm or point.bead_width_mm,
        start_height_mm=prior.layer_height_mm or point.layer_height_mm,
        start_normal_link=_deposition_normal(prior, transform),
        geometry_version="rounded_ruled_v2",
    )


def _nozzle_issues(nozzle_profile: NozzleProfile | None) -> list[str]:
    issues = ["initial_axes_assumed_from_first_sample"]
    if nozzle_profile is not None:
        if nozzle_profile.outer_profile_rz_mm:
            issues.append("nozzle_orifice_solid_proxy")
            if nozzle_profile.source is None:
                issues.append("nozzle_profile_unmeasured")
        else:
            issues.append("selected_nozzle_envelope_missing")
    return issues


def _sample_input(source: SimulationSource, segments: list[SimulationSegment],
                  deposits: list[DepositStep | None], budget: int
                  ) -> tuple[SimulationSource, list[SimulationSegment],
                             list[DepositStep | None], tuple[str, ...]]:
    selected = _quick_scan_indices(len(segments), budget)
    issues = (f"path_sampled:{len(selected)}/{len(segments)}", "intervening_material_not_checked")
    sampled_deposits = []
    for sample_index, index in enumerate(selected):
        step = deposits[index]
        sampled_deposits.append(None if step is None else replace(step, segment_index=sample_index))
    source = replace(
        source, locations=tuple(replace(source.locations[index], segment_index=sample_index)
                                for sample_index, index in enumerate(selected)),
        unresolved=tuple(dict.fromkeys((*source.unresolved, *issues))),
    )
    return source, [segments[index] for index in selected], sampled_deposits, issues


def _quick_scan_indices(total: int, budget: int) -> tuple[int, ...]:
    if budget < 16:
        raise ValueError("quick scan needs at least 16 segments")
    windows = min(8, budget // 2)
    width = budget // windows
    starts = (round(i * (total - width) / (windows - 1)) for i in range(windows))
    return tuple(index for start in starts for index in range(start, start + width))


def _deposition_normal(point: ToolpathPoint, transform: RigidTransform) -> tuple[float, float, float]:
    # surface_normal is the CAD wall normal, not the layer thickness direction.
    # Tube's TCP half-height offset follows the nozzle axis.
    return transform.transform_vector(tuple(-v for v in point.nozzle_axis))
