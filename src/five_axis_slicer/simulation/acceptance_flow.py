"""Manufacturing rebuild and publication after a bounded motion correction."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from collections.abc import Mapping
from typing import Callable

from ..kinematics.xyzac import (
    MachineAxisTrajectory, retime_xyzac_trajectory, solve_xyzac_trajectory,
)
from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.resources import NozzleProfile
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathEvent, ToolpathPoint
from ..postprocessing.indexed_tube import postprocess_indexed_gcode
from .contracts import SourceLocation
from .corrections import RepairProposal
from .job_io import SimulationJobInput, save_job
from .nc_consistency import NCConsistency, check_generated_nc
from .persistence import save_result
from .service import SimulationResult, SimulationSegment, SimulationService
from .source import generated_source


@dataclass(frozen=True, slots=True)
class AcceptedRepair:
    directory: Path
    toolpath: GeneratedToolpath
    trajectory: MachineAxisTrajectory
    nc_text: str
    simulation: SimulationResult
    nc_consistency: NCConsistency


def accept_repair(
    proposal: RepairProposal,
    original_job: SimulationJobInput,
    original_toolpath: GeneratedToolpath,
    original_trajectory: MachineAxisTrajectory,
    nozzle: NozzleProfile,
    output_directory: str | Path,
    *,
    T_workpiece_from_build: RigidTransform | None = None,
    retract_length_mm: float | None = None,
    nc_transform: Callable[[str], str] | None = None,
    service: SimulationService | None = None,
) -> AcceptedRepair:
    """Publish only after IK, dynamics, material, NC and full motion checks agree."""

    _check_original(proposal, original_job, original_toolpath, original_trajectory,
                    T_workpiece_from_build)
    _check_candidate(proposal, T_workpiece_from_build)
    path = _rebuild_path(proposal, original_toolpath, T_workpiece_from_build,
                         retract_length_mm, original_trajectory.tool_length_mm)
    trajectory = _rebuild_axes(proposal, original_trajectory, path,
                               T_workpiece_from_build)
    job, result = _recheck_motion(proposal, original_job, path, trajectory, service)
    nc, consistency = _recheck_nc(path, trajectory, job, result, nozzle, nc_transform)
    revision = _publish_repair(output_directory, proposal, original_job, job,
                               path, trajectory, nc, consistency, result,
                               retract_length_mm)
    return AcceptedRepair(revision, path, trajectory, nc, result, consistency)


def _check_candidate(proposal: RepairProposal,
                     build_transform: RigidTransform | None) -> None:
    if not proposal.geometrically_clear:
        raise ValueError("candidate has unresolved geometry or collision")
    if len(proposal.origin_segment_indices) != len(proposal.job.segments):
        raise ValueError("candidate lacks complete point provenance")
    if build_transform is not None and (
        build_transform.source_frame != "build"
        or build_transform.target_frame != proposal.job.profile.workpiece_link_id
    ):
        raise ValueError("build transform frames do not match workpiece link")


def _rebuild_path(proposal: RepairProposal, original: GeneratedToolpath,
                  build_transform: RigidTransform | None,
                  retract_length_mm: float | None,
                  tool_length_mm: float) -> GeneratedToolpath:
    origin = proposal.origin_segment_indices
    points = tuple(_point_for_segment(proposal, original, index, old_index,
                                      build_transform, tool_length_mm)
                   for index, old_index in enumerate(origin))
    events = _remap_events(original.events, origin, len(original.points))
    events = _retraction_events(proposal, points, events, retract_length_mm)
    events = tuple(sorted(events, key=lambda event: (
        int(event.context.get("sequence_index", len(points))),
        event.event_type == "finish",
    )))
    return replace(original,
                   toolpath_id=f"{original.toolpath_id}-repair-{proposal.proposal_id}",
                   points=points, events=events)


def _retraction_events(proposal: RepairProposal, points: tuple[ToolpathPoint, ...],
                       events: tuple[ToolpathEvent, ...],
                       amount: float | None) -> tuple[ToolpathEvent, ...]:
    origin = proposal.origin_segment_indices
    if proposal.kind != "air_travel" or None not in origin:
        return events
    first = origin.index(None)
    target = next(i for i in range(first, len(origin)) if origin[i] is not None)
    retract = any(event.event_type == "retract"
                  and int(event.context.get("sequence_index", -1)) <= first
                  for event in events)
    prime = any(event.event_type == "prime"
                and int(event.context.get("sequence_index", -1)) >= target + 1
                for event in events)
    if retract != prime:
        raise ValueError("air route has an unmatched retract or prime event")
    if retract:
        return events
    if amount is None or not math.isfinite(amount) or amount <= 0:
        raise ValueError("air route requires an explicit retract/prime length")
    template = points[target]
    return events + (
        ToolpathEvent(
            f"repair_retract_{proposal.proposal_id}", "retract",
            template.operation_id, template.stage_id,
            context={"sequence_index": first, "extrusion_length_mm": -amount},
        ),
        ToolpathEvent(
            f"repair_prime_{proposal.proposal_id}", "prime",
            template.operation_id, template.stage_id,
            context={"sequence_index": target + 1, "extrusion_length_mm": amount},
        ),
    )


def _rebuild_axes(proposal: RepairProposal, original: MachineAxisTrajectory,
                  path: GeneratedToolpath,
                  build_transform: RigidTransform | None) -> MachineAxisTrajectory:
    desired = tuple(item.end_positions for item in proposal.job.segments)
    trajectory = solve_xyzac_trajectory(
        path, proposal.job.profile, tool_length_mm=original.tool_length_mm,
        T_workpiece_from_build=build_transform,
        preferred_joint_positions=desired,
    )
    trajectory = retime_xyzac_trajectory(trajectory, proposal.job.profile)
    if trajectory.has_errors:
        raise ValueError("regenerated IK trajectory violates motion limits")
    for index, (axes, sample) in enumerate(zip(desired, trajectory.samples, strict=True)):
        if any(abs(float(axes.get(axis, 0.0)) - sample.joint_positions.get(axis, 0.0))
               > 1e-4 for axis in proposal.job.profile.joint_map):
            raise ValueError(f"regenerated IK differs from candidate at point {index}")
    return trajectory


def _recheck_motion(proposal: RepairProposal, original: SimulationJobInput,
                    path: GeneratedToolpath, trajectory: MachineAxisTrajectory,
                    service: SimulationService | None
                    ) -> tuple[SimulationJobInput, SimulationResult]:
    source = generated_source(path, trajectory,
                              initial_positions=original.source.initial_positions)
    if len(original.source.locations) == len(original.segments):
        source = replace(source, locations=tuple(
            _revised_location(original, proposal.origin_segment_indices, i, point.point_id)
            for i, point in enumerate(path.points)
        ))
    segments = _segments_from_trajectory(path, trajectory, source.initial_positions)
    if len(proposal.job.deposit_steps) != len(segments):
        raise ValueError("candidate material ledger is not aligned to regenerated path")
    job = replace(proposal.job, source=source, segments=segments)
    result = (service or SimulationService()).run(
        job.scene, job.profile, job.geometries, source, job.segments,
        deposit_steps=job.deposit_steps, input_issues=job.asset_issues,
        clearance_mm=proposal.result.report.tolerance_mm or 0.0,
    )
    if result.report.outcome not in {"passed", "indeterminate"}:
        raise ValueError(f"regenerated path fails motion check: {result.report.outcome}")
    if result.report.unresolved_intervals or result.report.coverage_fraction != 1.0:
        raise ValueError("regenerated motion coverage is incomplete")
    return job, result


def _segments_from_trajectory(path: GeneratedToolpath,
                              trajectory: MachineAxisTrajectory,
                              initial: Mapping[str, float]
                              ) -> tuple[SimulationSegment, ...]:
    previous = dict(initial)
    segments: list[SimulationSegment] = []
    for point, sample in zip(path.points, trajectory.samples, strict=True):
        segments.append(SimulationSegment(
            previous, sample.joint_positions,
            "extrude" if point.point_type == "deposition" else "travel",
        ))
        previous = dict(sample.joint_positions)
    return tuple(segments)


def _recheck_nc(path: GeneratedToolpath, trajectory: MachineAxisTrajectory,
                job: SimulationJobInput, result: SimulationResult,
                nozzle: NozzleProfile, transform: Callable[[str], str] | None
                ) -> tuple[str, NCConsistency]:
    nc = postprocess_indexed_gcode(path, trajectory, job.profile, nozzle,
                                    marker_tag="SIM14B")
    if transform is not None:
        nc = transform(nc)
    consistency = check_generated_nc(
        nc, path, trajectory, job.profile, nozzle, result, marker_tag="SIM14B"
    )
    if consistency.status == "rejected" or not consistency.stream_matched:
        raise ValueError("independent NC readback rejected regenerated program: "
                         + ", ".join(consistency.issues))
    return nc, consistency


def _publish_repair(output_directory: str | Path, proposal: RepairProposal,
                    original: SimulationJobInput, job: SimulationJobInput,
                    path: GeneratedToolpath, trajectory: MachineAxisTrajectory,
                    nc: str, consistency: NCConsistency, result: SimulationResult,
                    retract_length_mm: float | None) -> Path:
    output = Path(output_directory)
    output.mkdir(parents=True, exist_ok=True)
    revision_id = hashlib.sha256((proposal.proposal_id + job.source.source_sha256
                                  + consistency.nc_sha256).encode()).hexdigest()[:20]
    revision = output / f"repair_{revision_id}"
    if revision.exists():
        raise FileExistsError(f"repair revision already exists: {revision}")
    temporary = Path(tempfile.mkdtemp(prefix=".repair_", dir=output))
    try:
        _write_repair_artifacts(temporary, proposal, original, job, path, trajectory,
                                nc, consistency, result, retract_length_mm)
        os.replace(temporary, revision)
        save_result(output, result, job.profile, job.geometries)
    except Exception:
        if temporary.exists():
            for file in temporary.iterdir():
                file.unlink()
            temporary.rmdir()
        raise
    return revision


def _write_repair_artifacts(directory: Path, proposal: RepairProposal,
                            original: SimulationJobInput, job: SimulationJobInput,
                            path: GeneratedToolpath, trajectory: MachineAxisTrajectory,
                            nc: str, consistency: NCConsistency, result: SimulationResult,
                            retract_length_mm: float | None) -> None:
    for name, payload in (("toolpath.json", path.to_json()),
                          ("trajectory.json", trajectory.to_json())):
        (directory / name).write_text(json.dumps(payload, ensure_ascii=False, indent=2)
                                      + "\n", encoding="utf-8")
    (directory / "program.gcode").write_text(nc, encoding="utf-8")
    save_job(directory / "simulation_job.json", job)
    manifest = {
        "schema_version": 1, "proposal": proposal.summary(),
        "prior_report_status": "stale",
        "prior_scene_sha256": original.scene.fingerprint,
        "prior_source_sha256": original.source.source_sha256,
        "new_source_sha256": job.source.source_sha256,
        "trajectory_sha256": job.source.trajectory_sha256,
        "nc_sha256": consistency.nc_sha256,
        "nc_status": consistency.status,
        "retract_length_mm": retract_length_mm,
        "geometry_outcome": result.report.outcome,
        "machine_qualification": "illustrative_or_nominal" if result.report.outcome
                                 == "indeterminate" else "offline_scene_only",
        "offline_check_passed": consistency.status == "offline_consistent"
                                and result.report.outcome == "passed",
        "release_passed": False,
        "files_sha256": {file.name: hashlib.sha256(file.read_bytes()).hexdigest()
                         for file in directory.iterdir() if file.is_file()},
    }
    (directory / "repair_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _check_original(proposal: RepairProposal, job: SimulationJobInput,
                    toolpath: GeneratedToolpath,
                    trajectory: MachineAxisTrajectory,
                    build_transform: RigidTransform | None) -> None:
    if job.source.kind != "generated_toolpath":
        raise ValueError("repair acceptance requires a generated source path")
    if (proposal.original_scene_sha256 != job.scene.fingerprint
            or proposal.original_source_sha256 != job.source.source_sha256):
        raise ValueError("source job changed after proposal generation")
    if len(toolpath.points) != len(job.segments) or len(trajectory.samples) != len(job.segments):
        raise ValueError("source manufacturing path and simulation path differ")
    if trajectory.source_toolpath_id != toolpath.toolpath_id:
        raise ValueError("source trajectory belongs to a different toolpath")
    expected = generated_source(toolpath, trajectory,
                                initial_positions=job.source.initial_positions)
    if (expected.source_sha256 != job.source.source_sha256
            or expected.trajectory_sha256 != job.source.trajectory_sha256):
        raise ValueError("source Toolpath or trajectory hash changed")
    for index, (segment, point, sample) in enumerate(
        zip(job.segments, toolpath.points, trajectory.samples, strict=True)
    ):
        _check_original_segment(job, trajectory, index, segment, point, sample,
                                build_transform)


def _check_original_segment(job, trajectory, index, segment, point, sample,
                            build_transform) -> None:
    if sample.source_point_id != point.point_id or any(
        abs(segment.end_positions.get(axis, 0.0)
            - sample.joint_positions.get(axis, 0.0)) > 1e-4
        for axis in job.profile.joint_map
    ):
        raise ValueError(f"source segment/axis mismatch at {index}")
    expected_position, expected_axis = _tool_tip_in_workpiece(
        job.profile, sample.joint_positions, trajectory.tool_length_mm
    )
    point_position = (build_transform.transform_point(point.position)
                      if build_transform is not None else point.position)
    point_axis = (build_transform.transform_vector(point.nozzle_axis)
                  if build_transform is not None else point.nozzle_axis)
    if (math.dist(point_position, expected_position) > 1e-4
            or math.dist(point_axis, expected_axis) > 1e-4):
        raise ValueError(f"source Toolpath/TCP mismatch at {index}")


def _point_for_segment(proposal: RepairProposal, path: GeneratedToolpath,
                       index: int, original_index: int | None,
                       build_transform: RigidTransform | None,
                       tool_length_mm: float) -> ToolpathPoint:
    origin = proposal.origin_segment_indices
    template_index = original_index
    if template_index is None:
        template_index = next((item for item in origin[index + 1:] if item is not None), None)
    if template_index is None:
        template_index = next((item for item in reversed(origin[:index]) if item is not None), None)
    if template_index is None:
        raise ValueError("inserted segment has no source point")
    template = path.points[template_index]
    q = proposal.job.segments[index].end_positions
    position, axis = _tool_tip_in_workpiece(proposal.job.profile, q, tool_length_mm)
    if build_transform is not None:
        from_build = build_transform.inverse()
        position = from_build.transform_point(position)
        axis = from_build.transform_vector(axis)
    if original_index is None:
        return replace(
            template, point_id=f"repair_{proposal.proposal_id}_{index}",
            position=position, nozzle_axis=axis, point_type="travel",
            extrusion_role="none", material_volume_mm3=0.0,
            material_id=None, channel_id=None, surface_normal=None,
        )
    return replace(template, position=position, nozzle_axis=axis)


def _tool_tip_in_workpiece(profile, positions: Mapping[str, float],
                           tool_length_mm: float):
    assert profile.tool_link_id is not None and profile.workpiece_link_id is not None
    transforms = profile.forward_kinematics(positions)
    mount = transforms[profile.tool_link_id].translation
    tip = (mount[0], mount[1], mount[2] - tool_length_mm)
    from_workpiece = transforms[profile.workpiece_link_id].inverse()
    return (from_workpiece.transform_point(tip),
            from_workpiece.transform_vector((0.0, 0.0, -1.0)))


def _remap_events(events: tuple[ToolpathEvent, ...],
                  origin: tuple[int | None, ...], old_length: int) -> tuple[ToolpathEvent, ...]:
    first_index = {old: new for new, old in enumerate(origin) if old is not None}
    result: list[ToolpathEvent] = []
    for event in events:
        old = int(event.context.get("sequence_index", 0))
        new: int | None
        if event.event_type == "finish":
            new = len(origin)
        elif old == 0:
            new = first_index.get(0)
        elif 0 < old <= old_length:
            previous = first_index.get(old - 1)
            new = None if previous is None else previous + 1
        else:
            new = None
        if new is None:
            raise ValueError(f"source event point omitted: {event.event_id}")
        result.append(replace(event, context=dict(event.context) | {"sequence_index": new}))
    return tuple(result)


def _revised_location(job: SimulationJobInput, origin: tuple[int | None, ...],
                      index: int, point_id: str) -> SourceLocation:
    old = origin[index]
    if old is None:
        old = next((value for value in origin[index + 1:] if value is not None), None)
    if old is None:
        old = next((value for value in reversed(origin[:index]) if value is not None), None)
    if old is None:
        return SourceLocation(index, point_id=point_id)
    location = job.source.locations[old]
    return replace(location, segment_index=index, point_id=point_id, nc_line=None)
