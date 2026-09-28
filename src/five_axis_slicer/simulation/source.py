"""Conservative qualification of source order, modal state and trajectory time."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Mapping

from ..kinematics.xyzac import MachineAxisTrajectory
from ..manufacturing.toolpath import GeneratedToolpath
from .contracts import SimulationSource, SourceLocation

_REQUIRED_MODAL = frozenset({"distance_mode", "feed_mode", "units", "extrusion_mode"})


def generated_source(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    *,
    initial_positions: Mapping[str, float],
) -> SimulationSource:
    """Estimated XYZ time remains nominal only for unchanged rotary axes.

    The current XYZAC solver estimates duration from XYZ distance. Rotary-only
    segments, dwell events and any rotary movement lack qualified seconds.
    Geometric order and accumulated joint positions remain usable.
    """

    if trajectory.source_toolpath_id != toolpath.toolpath_id:
        raise ValueError("trajectory belongs to another toolpath")
    unresolved = _generated_time_gaps(toolpath, trajectory, initial_positions)
    payload = json.dumps(toolpath.to_json(), sort_keys=True, ensure_ascii=False).encode("utf-8")
    axis_payload = json.dumps(trajectory.to_json(), sort_keys=True, ensure_ascii=False).encode(
        "utf-8"
    )
    grade = "geometry_only" if unresolved else "nominal"
    return SimulationSource(
        kind="generated_toolpath",
        source_sha256=hashlib.sha256(payload).hexdigest(),
        time_grade=grade,
        initial_positions=initial_positions,
        unresolved=unresolved,
        trajectory_sha256=hashlib.sha256(axis_payload).hexdigest(),
        locations=tuple(
            SourceLocation(
                segment_index=index,
                operation_id=point.operation_id,
                layer_id=point.layer_id,
                point_id=point.point_id,
            )
            for index, point in enumerate(toolpath.points)
        ),
    )


def _generated_time_gaps(
    toolpath: GeneratedToolpath,
    trajectory: MachineAxisTrajectory,
    initial_positions: Mapping[str, float],
) -> tuple[str, ...]:
    unresolved: list[str] = []
    if not initial_positions:
        unresolved.append("initial_axes_unknown")
    for left, right in zip(trajectory.samples, trajectory.samples[1:]):
        linear_delta = [
            right.joint_positions.get(axis, 0.0) - left.joint_positions.get(axis, 0.0)
            for axis in ("X", "Y", "Z")
        ]
        if all(math.isclose(value, 0.0, abs_tol=1e-12) for value in linear_delta):
            unresolved.append("zero_xyz_time_unqualified")
        for axis in ("A", "B", "C"):
            if not math.isclose(
                left.joint_positions.get(axis, 0.0),
                right.joint_positions.get(axis, 0.0),
                abs_tol=1e-12,
            ):
                unresolved.append("rotary_time_unqualified")
                break
    if any(item.event_type == "dwell" for item in toolpath.events):
        unresolved.append("dwell_time_unqualified")
    if toolpath.events:
        unresolved.append("event_order_unknown")
    if any(item.duration_s for item in toolpath.events if item.event_type != "dwell"):
        unresolved.append("event_time_unqualified")
    if trajectory.has_errors:
        unresolved.append("trajectory_has_errors")
    return tuple(dict.fromkeys(unresolved))


def imported_nc_source(
    source_sha256: str,
    *,
    initial_positions: Mapping[str, float],
    initial_modal: Mapping[str, str],
    controller_id: str | None,
    macro_version: str | None,
    unknown_macros: bool = False,
) -> SimulationSource:
    """Record NC prerequisites without claiming controller timing from parsing alone."""

    missing = sorted(_REQUIRED_MODAL - initial_modal.keys())
    unresolved = [f"modal_missing:{key}" for key in missing]
    if not initial_positions:
        unresolved.append("initial_axes_unknown")
    if initial_modal.get("feed_mode") not in {"G93", "G94"}:
        unresolved.append("feed_mode_unknown")
    if unknown_macros or not macro_version:
        unresolved.append("macro_semantics_unknown")
    if not controller_id:
        unresolved.append("controller_unknown")
    return SimulationSource(
        kind="imported_nc",
        source_sha256=source_sha256,
        time_grade="geometry_only",
        initial_positions=initial_positions,
        initial_modal=initial_modal,
        controller_id=controller_id,
        macro_version=macro_version,
        unresolved=tuple(unresolved),
        nc_sha256=source_sha256,
    )
