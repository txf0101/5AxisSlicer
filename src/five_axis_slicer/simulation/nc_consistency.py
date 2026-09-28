"""SIM14A gate for the emitted, independently read back offline NC dialect."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

from ..kinematics.xyzac import MachineAxisTrajectory
from ..manufacturing.machine import MachineProfile
from ..manufacturing.resources import NozzleProfile
from ..manufacturing.toolpath import GeneratedToolpath
from ..postprocessing.gcode_readback import readback_absolute_xyzac
from .service import SimulationResult


@dataclass(frozen=True, slots=True)
class NCConsistency:
    status: str
    stream_matched: bool
    trajectory_matched: bool
    geometry_outcome: str
    time_grade: str
    nc_sha256: str
    issues: tuple[str, ...]

    def to_json(self) -> dict[str, object]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}


def check_generated_nc(
    nc_text: str,
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    profile: MachineProfile,
    nozzle: NozzleProfile,
    result: SimulationResult,
    *,
    axis_tolerance: float = 1e-8,
    nc_tolerance: float = 1e-4,
    marker_tag: str = "T08",
) -> NCConsistency:
    if axis_tolerance < 0 or not math.isfinite(axis_tolerance):
        raise ValueError("invalid axis tolerance")
    digest = hashlib.sha256(nc_text.encode("utf-8")).hexdigest()
    issues = list(_source_issues(result, toolpath, trajectory, profile))
    trajectory_issues = _compare_segments(result, toolpath, trajectory, axis_tolerance)
    issues.extend(trajectory_issues)
    stream_matched, stream_issues = _readback_issues(
        nc_text, toolpath, trajectory, profile, nozzle, nc_tolerance, marker_tag
    )
    issues.extend(stream_issues)
    if result.report.outcome != "passed":
        issues.append(f"geometry_{result.report.outcome}")
    if result.report.job_status != "ready":
        issues.append(f"job_{result.report.job_status}")
    status = _qualification_status(issues, stream_matched, trajectory_issues,
                                   result.report.outcome)
    return NCConsistency(
        status, stream_matched, not trajectory_issues, result.report.outcome,
        result.source.time_grade, digest, tuple(dict.fromkeys(issues)),
    )


def _source_issues(result: SimulationResult, toolpath: GeneratedToolpath,
                   trajectory: MachineAxisTrajectory,
                   profile: MachineProfile) -> tuple[str, ...]:
    issues: list[str] = []
    if result.source.kind != "generated_toolpath":
        issues.append("unsupported_source_kind")
    if result.scene.machine_profile_id != profile.profile_id:
        issues.append("machine_profile_mismatch")
    if result.report.scene_sha256 != result.scene.fingerprint:
        issues.append("stale_scene")
    if result.report.source_sha256 != result.source.source_sha256:
        issues.append("stale_source")
    path_hash = hashlib.sha256(json.dumps(
        toolpath.to_json(), sort_keys=True, ensure_ascii=False
    ).encode("utf-8")).hexdigest()
    axis_hash = hashlib.sha256(json.dumps(
        trajectory.to_json(), sort_keys=True, ensure_ascii=False
    ).encode("utf-8")).hexdigest()
    if path_hash != result.source.source_sha256:
        issues.append("toolpath_source_changed")
    if axis_hash != result.source.trajectory_sha256:
        issues.append("axis_trajectory_changed")
    return tuple(issues)


def _readback_issues(nc_text: str, toolpath: GeneratedToolpath,
                     trajectory: MachineAxisTrajectory, profile: MachineProfile,
                     nozzle: NozzleProfile, tolerance: float,
                     marker_tag: str) -> tuple[bool, tuple[str, ...]]:
    try:
        readback = readback_absolute_xyzac(
            nc_text, toolpath, trajectory, profile, nozzle,
            tolerance=tolerance, marker_tag=marker_tag,
        )
        issues = tuple(
            f"nc_{category}:{value}" for category, values in (
                ("coordinate", readback.coordinate_mismatches),
                ("feedrate", readback.feedrate_mismatches),
                ("extrusion", readback.extrusion_mismatches),
                ("order", readback.order_mismatches),
            ) for value in values
        )
        return readback.passed, issues
    except (ValueError, TypeError) as exc:
        return False, (f"nc_readback_error:{type(exc).__name__}",)


def _qualification_status(issues: list[str], stream_matched: bool,
                          trajectory_issues: tuple[str, ...],
                          geometry_outcome: str) -> str:
    if not issues:
        return "offline_consistent"
    if stream_matched and not trajectory_issues and geometry_outcome in {
        "incomplete", "indeterminate"
    }:
        return "unqualified"
    return "rejected"


def _compare_segments(
    result: SimulationResult,
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    tolerance: float,
) -> tuple[str, ...]:
    issues: list[str] = []
    if trajectory.source_toolpath_id != toolpath.toolpath_id:
        issues.append("trajectory_toolpath_id_mismatch")
    if len(result.segments) != len(trajectory.samples) or len(toolpath.points) != len(trajectory.samples):
        return ("segment_sample_count_mismatch",)
    previous = result.source.initial_positions
    for index, (segment, point, sample) in enumerate(
        zip(result.segments, toolpath.points, trajectory.samples, strict=True)
    ):
        if point.point_id != sample.source_point_id:
            issues.append(f"point_identity:{index}")
        if segment.event_type != ("extrude" if point.point_type == "deposition" else "travel"):
            issues.append(f"process_event:{index}")
        for name in set(previous) | set(sample.joint_positions):
            expected_start = float(previous.get(name, 0.0))
            expected_end = float(sample.joint_positions.get(name, 0.0))
            if abs(float(segment.start_positions.get(name, 0.0)) - expected_start) > tolerance:
                issues.append(f"segment_start:{index}:{name}")
            if abs(float(segment.end_positions.get(name, 0.0)) - expected_end) > tolerance:
                issues.append(f"segment_end:{index}:{name}")
        previous = sample.joint_positions
    return tuple(issues)
