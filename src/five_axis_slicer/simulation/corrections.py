"""Bounded, immutable SIM11-13 proposals checked against the whole scene."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from itertools import permutations
from typing import Mapping

from ..manufacturing.coordinates import RigidTransform
from .contracts import SceneInstance, SourceLocation
from .job_io import SimulationJobInput
from .kinematics import evaluate_scene_pose
from .material import DepositStep
from .service import SimulationResult, SimulationSegment, SimulationService

_AXES = ("X", "Y", "Z", "A", "C")


@dataclass(frozen=True, slots=True)
class RepairProposal:
    proposal_id: str
    kind: str
    original_scene_sha256: str
    original_source_sha256: str
    job: SimulationJobInput
    result: SimulationResult
    first_changed_segment: int
    explanation: str
    process_change: str
    origin_segment_indices: tuple[int | None, ...] = ()

    @property
    def geometrically_clear(self) -> bool:
        report = self.result.report
        return (report.collision_events == 0 and report.clearance_events == 0
                and report.unresolved_intervals == 0 and report.coverage_fraction == 1.0
                and set(report.unknown_items) <= {
                    "machine_registration_nominal_unverified",
                    "machine_registration_visually_set", "tcp_default_unmeasured",
                    "tcp_visually_set", "nozzle_tip", "nozzle_orifice_solid_proxy"}
                and report.outcome in {"passed", "indeterminate"})

    def summary(self) -> dict[str, object]:
        return {
            "proposal_id": self.proposal_id, "kind": self.kind,
            "original_scene_sha256": self.original_scene_sha256,
            "original_source_sha256": self.original_source_sha256,
            "candidate_scene_sha256": self.job.scene.fingerprint,
            "candidate_source_sha256": self.job.source.source_sha256,
            "first_changed_segment": self.first_changed_segment,
            "outcome": self.result.report.outcome,
            "clearance_mm": self.result.report.tolerance_mm,
            "geometrically_clear": self.geometrically_clear,
            "explanation": self.explanation, "process_change": self.process_change,
            "origin_segment_indices": list(self.origin_segment_indices),
        }


@dataclass(frozen=True, slots=True)
class ProposalSearch:
    candidates: tuple[RepairProposal, ...]
    attempted: int
    reasons: tuple[str, ...]
    comparison: Mapping[str, str] = field(default_factory=dict)


def air_travel_candidates(
    job: SimulationJobInput, segment_index: int, *, clearance_mm: float = 0.0,
    lifts_mm: tuple[float, ...] = (5.0, 15.0, 35.0),
    detours_mm: tuple[float, ...] = (0.0, -15.0, 15.0),
    service: SimulationService | None = None,
) -> ProposalSearch:
    """Try finite machine-Z and XY corridor routes; retain all original deposition."""

    segment = job.segments[segment_index]
    if segment.event_type != "travel":
        return ProposalSearch((), 0, ("selected segment is not an air travel",))
    _continuous(job.segments)
    service = service or SimulationService()
    proposals: list[RepairProposal] = []
    reasons: list[str] = []
    attempted = 0
    q0, q1 = dict(segment.start_positions), dict(segment.end_positions)
    for lift in lifts_mm:
        if not math.isfinite(lift) or lift <= 0:
            raise ValueError("lift must be positive finite millimetres")
        high = max(q0.get("Z", 0.0), q1.get("Z", 0.0)) + lift
        for detour in detours_mm:
            if not math.isfinite(detour):
                raise ValueError("detour must be finite millimetres")
            attempted += 1
            waypoints = [q0, q0 | {"Z": high}]
            if detour:
                waypoints.append(waypoints[-1] | {"Y": q0.get("Y", 0.0) + detour})
                waypoints.append(waypoints[-1] | {"X": q1.get("X", 0.0)})
                waypoints.append(waypoints[-1] | {"Y": q1.get("Y", 0.0)})
            else:
                waypoints.append(waypoints[-1] | {"X": q1.get("X", 0.0),
                                                  "Y": q1.get("Y", 0.0)})
            waypoints.append(q1)
            if not _within_limits(job, waypoints):
                reasons.append(f"lift={lift:g}, detour={detour:g}: axis limit")
                continue
            replacement = tuple(SimulationSegment(a, b, "travel")
                                for a, b in zip(waypoints, waypoints[1:]) if a != b)
            candidate = _splice(job, segment_index, replacement)
            result = _run(candidate, service, clearance_mm)
            proposal = RepairProposal(
                f"air-{segment_index}-{attempted}", "air_travel",
                job.scene.fingerprint, job.source.source_sha256,
                candidate, result, segment_index,
                f"Z lift {lift:g} mm, Y detour {detour:g} mm; all route edges checked",
                "original deposition and source process events retained",
                tuple(range(segment_index)) + (None,) * (len(replacement) - 1)
                + (segment_index,) + tuple(range(segment_index + 1, len(job.segments))),
            )
            if proposal.geometrically_clear:
                proposals.append(proposal)
            else:
                reasons.append(f"lift={lift:g}, detour={detour:g}: {result.report.outcome}")
    return ProposalSearch(tuple(proposals), attempted, tuple(reasons) or
                          ("no candidate satisfies whole-path checks",))


def posture_candidates(
    job: SimulationJobInput, *, angular_tolerance_rad: float,
    offsets_rad: tuple[float, ...] = (0.0,), clearance_mm: float = 0.0,
    service: SimulationService | None = None,
) -> ProposalSearch:
    """Graph over bounded rotary alternatives while holding each TCP in the workpiece frame."""

    if not math.isfinite(angular_tolerance_rad) or not 0 <= angular_tolerance_rad < math.pi:
        raise ValueError("invalid posture tolerance")
    _continuous(job.segments)
    service = service or SimulationService()
    layers = _posture_layers(job, angular_tolerance_rad, offsets_rad)
    if any(not layer for layer in layers):
        return ProposalSearch((), 0, ("no posture within declared angular/axis limits",))
    baseline = _run(job, service, clearance_mm).report.outcome
    greedy = _greedy_posture_outcome(job, service, layers, clearance_mm)
    states, attempted, failure = _posture_graph(job, service, layers, clearance_mm)
    if failure:
        return ProposalSearch((), attempted, (failure,),
                              {"original": baseline, "greedy": greedy, "graph": "no_path"})
    proposals, reasons = _posture_proposals(job, service, states,
                                            angular_tolerance_rad, clearance_mm)
    return ProposalSearch(tuple(proposals), attempted, tuple(reasons) or
                          ("graph candidates require process and dynamic recheck",),
                          {"original": baseline, "greedy": greedy,
                           "graph": "candidate" if proposals else "no_path"})


def _posture_layers(job: SimulationJobInput, tolerance: float,
                    offsets: tuple[float, ...]) -> list[list[dict[str, float]]]:
    original = [job.segments[0].start_positions,
                *(segment.end_positions for segment in job.segments)]
    layers: list[list[dict[str, float]]] = []
    for index, original_q in enumerate(original):
        if index == 0 or index == len(original) - 1:
            layers.append([dict(original_q)])
            continue
        alternatives: list[dict[str, float]] = []
        for da, dc in _posture_offsets(original_q, offsets):
            posture_q = _fixed_workpiece_tcp(job, original_q, da, dc)
            if posture_q is not None and _within_limits(job, (posture_q,)):
                if _orientation_difference(job, original_q, posture_q) <= (
                    tolerance + 1e-12
                ):
                    alternatives.append(posture_q)
        layers.append(list({tuple(sorted(q.items())): q for q in alternatives}.values()))
    return layers


def _greedy_posture_outcome(job: SimulationJobInput, service: SimulationService,
                            layers: list[list[dict[str, float]]],
                            clearance_mm: float) -> str:
    greedy_route = [layers[0][0]]
    for index in range(1, len(layers)):
        feasible = [q for q in layers[index] if _edge_clear(
            job, service, greedy_route[-1], q, job.segments[index - 1].event_type,
            clearance_mm,
        )]
        if not feasible:
            return "no_feasible_edge"
        greedy_route.append(min(feasible, key=lambda q: _joint_distance(
            job, greedy_route[-1], q
        )))
    segments = tuple(replace(item, start_positions=greedy_route[i],
                             end_positions=greedy_route[i + 1])
                     for i, item in enumerate(job.segments))
    return _run(_new_job(job, segments, job.deposit_steps), service,
                clearance_mm).report.outcome


def _posture_graph(job: SimulationJobInput, service: SimulationService,
                   layers: list[list[dict[str, float]]], clearance_mm: float
                   ) -> tuple[dict[int, tuple[float, tuple[dict[str, float], ...]]], int, str]:
    # Keep predecessor in the state. This makes acceleration, which depends on
    # adjacent edges, a terminal verification condition rather than a false DP claim.
    states: dict[int, tuple[float, tuple[dict[str, float], ...]]] = {0: (0.0, (layers[0][0],))}
    attempted = 0
    for layer_index in range(1, len(layers)):
        next_states: dict[int, tuple[float, tuple[dict[str, float], ...]]] = {}
        for candidate_index, q in enumerate(layers[layer_index]):
            for cost, route in states.values():
                attempted += 1
                if not _edge_clear(job, service, route[-1], q,
                                   job.segments[layer_index - 1].event_type,
                                   clearance_mm):
                    continue
                score = cost + _joint_distance(job, route[-1], q)
                if candidate_index not in next_states or score < next_states[candidate_index][0]:
                    next_states[candidate_index] = (score, route + (q,))
        states = next_states
        if not states:
            return {}, attempted, f"no feasible graph edge at point {layer_index}"
    return states, attempted, ""


def _posture_proposals(job: SimulationJobInput, service: SimulationService,
                       states: dict[int, tuple[float, tuple[dict[str, float], ...]]],
                       tolerance: float, clearance_mm: float
                       ) -> tuple[list[RepairProposal], list[str]]:
    proposals: list[RepairProposal] = []
    reasons: list[str] = []
    for rank, (_, route) in enumerate(sorted(states.values(), key=lambda item: item[0])):
        segments = tuple(replace(segment, start_positions=route[index],
                                 end_positions=route[index + 1],
                                 time_start_s=None, time_end_s=None)
                         for index, segment in enumerate(job.segments))
        candidate_job = _new_job(job, segments, job.deposit_steps)
        result = _run(candidate_job, service, clearance_mm)
        proposal = RepairProposal(
            f"posture-{rank}", "deposition_posture", job.scene.fingerprint,
            job.source.source_sha256, candidate_job, result, 0,
            f"bounded posture graph, max deviation {tolerance:g} rad",
            "TCP in the workpiece frame and deposited material volumes retained",
            tuple(range(len(job.segments))),
        )
        if proposal.geometrically_clear:
            proposals.append(proposal)
        else:
            reasons.append(f"graph route {rank}: {result.report.outcome}")
    return proposals, reasons


def _edge_clear(job: SimulationJobInput, service: SimulationService,
                start: Mapping[str, float], end: Mapping[str, float],
                event_type: str, clearance_mm: float) -> bool:
    # Same whole-scene MotionValidator backend; material is rebuilt on the
    # completed route because a prefix here may be reordered by the graph.
    edge = SimulationSegment(start, end, event_type)
    edge_job = _new_job(job, (edge,), ())
    report = _run(edge_job, service, clearance_mm).report
    return not report.events and report.unresolved_intervals == 0


def placement_candidates(
    job: SimulationJobInput, *, shifts_mm: tuple[tuple[float, float, float], ...],
    clearance_mm: float = 0.0, service: SimulationService | None = None,
) -> ProposalSearch:
    """Translate a fixture-mounted part and its material, then recompute machine XYZ."""

    _continuous(job.segments)
    service = service or SimulationService()
    proposals: list[RepairProposal] = []
    reasons: list[str] = []
    movable = tuple(item for item in job.scene.instances
                    if item.role in {"workpiece", "stock", "fixture"}
                    and item.link_id == job.profile.workpiece_link_id)
    if not movable:
        return ProposalSearch((), 0, ("no fixture-mounted workpiece to move",))
    for index, shift in enumerate(shifts_mm):
        candidate, reason = _placed_job(job, shift, movable)
        if candidate is None:
            reasons.append(f"shift {index}: {reason}")
            continue
        result = _run(candidate, service, clearance_mm)
        proposal = RepairProposal(
            f"placement-{index}", "placement", job.scene.fingerprint,
            job.source.source_sha256, candidate, result, 0,
            f"fixture shift {shift} mm; full material rebuilt from segment zero",
            "fixture, tool path and deposited material translated together",
            tuple(range(len(job.segments))),
        )
        if proposal.geometrically_clear:
            proposals.append(proposal)
        else:
            reasons.append(f"shift {index}: {result.report.outcome}")
    return ProposalSearch(tuple(proposals), len(shifts_mm), tuple(reasons) or
                          ("no placement candidate passed",))


def _placed_job(job: SimulationJobInput, shift: tuple[float, float, float],
                movable: tuple[SceneInstance, ...]
                ) -> tuple[SimulationJobInput | None, str]:
    if len(shift) != 3 or any(not math.isfinite(value) for value in shift):
        raise ValueError("placement shift must be three finite millimetre values")
    instances = _shift_instances(job, shift, movable)
    route = _shifted_route(job, shift)
    if route is None:
        return None, "unsupported kinematic topology"
    if not _within_limits(job, route):
        return None, "axis limit"
    segments = tuple(replace(segment, start_positions=route[i],
                             end_positions=route[i + 1],
                             time_start_s=None, time_end_s=None)
                     for i, segment in enumerate(job.segments))
    steps = tuple(None if step is None else _shift_step(step, shift)
                  for step in job.deposit_steps)
    if not _supported_prefix(list(steps), job):
        return None, "unsupported deposited prefix"
    return _new_job(replace(job, scene=replace(job.scene, instances=instances)),
                    segments, steps), ""


def _shift_instances(job: SimulationJobInput, shift: tuple[float, float, float],
                     movable: tuple[SceneInstance, ...]) -> tuple[SceneInstance, ...]:
    return tuple(
        replace(item, T_link_from_part=RigidTransform.from_translation(
            tuple(a + b for a, b in zip(item.T_link_from_part.translation, shift)),
            source_frame=item.instance_id, target_frame=item.link_id))
        if item in movable else item for item in job.scene.instances
    )


def _shifted_route(job: SimulationJobInput,
                   shift: tuple[float, float, float]) -> list[dict[str, float]] | None:
    points = [job.segments[0].start_positions,
              *(segment.end_positions for segment in job.segments)]
    shifted = [_fixed_workpiece_tcp(job, q, 0.0, 0.0, shift) for q in points]
    if any(q is None for q in shifted):
        return None
    return [q for q in shifted if q is not None]


def _shift_step(step: DepositStep,
                shift: tuple[float, float, float]) -> DepositStep:
    start = step.start_link_mm
    end = step.end_link_mm
    return replace(step,
                   start_link_mm=(start[0] + shift[0], start[1] + shift[1],
                                  start[2] + shift[2]),
                   end_link_mm=(end[0] + shift[0], end[1] + shift[1],
                                end[2] + shift[2]))


def operation_order_candidates(
    job: SimulationJobInput, *, dependencies: Mapping[str, tuple[str, ...]],
    clearance_mm: float = 0.0, service: SimulationService | None = None,
) -> ProposalSearch:
    """Enumerate a small dependency DAG; reject unsupported deposition prefixes."""

    _continuous(job.segments)
    groups, reason = _operation_groups(job)
    if reason:
        return ProposalSearch((), 0, (reason,))
    service = service or SimulationService()
    proposals: list[RepairProposal] = []
    reasons: list[str] = []
    attempted = 0
    for order in permutations(groups):
        if list(order) == list(groups):
            continue
        if any(required not in order[:order.index(op)]
               for op in order for required in dependencies.get(op, ())):
            continue
        attempted += 1
        candidate, origins, reason = _ordered_job(job, order, groups)
        if candidate is None:
            reasons.append(f"order {order}: {reason}")
            continue
        result = _run(candidate, service, clearance_mm)
        proposal = RepairProposal(
            f"order-{attempted}", "operation_order", job.scene.fingerprint,
            job.source.source_sha256, candidate, result, 0,
            f"dependency-safe order {order}; connecting travel inserted",
            "manufacturing order and material history changed; all segments rebuilt",
            origins,
        )
        if proposal.geometrically_clear:
            proposals.append(proposal)
        else:
            reasons.append(f"order {order}: {result.report.outcome}")
    return ProposalSearch(tuple(proposals), attempted, tuple(reasons) or
                          ("no alternate dependency-safe order",))


def _operation_groups(job: SimulationJobInput) -> tuple[dict[str, list[int]], str]:
    if len(job.source.locations) != len(job.segments):
        return {}, "operation locations are missing"
    operations = [location.operation_id for location in job.source.locations]
    if any(not operation for operation in operations):
        return {}, "every segment needs an operation id"
    groups: dict[str, list[int]] = {}
    for index, operation in enumerate(operations):
        assert operation is not None
        groups.setdefault(operation, []).append(index)
    if len(groups) > 6:
        return {}, "finite order search is limited to six operations"
    if any(indices != list(range(indices[0], indices[-1] + 1)) for indices in groups.values()):
        return {}, "operation blocks must be contiguous"
    return groups, ""


def _ordered_job(job: SimulationJobInput, order: tuple[str, ...],
                 groups: Mapping[str, list[int]]
                 ) -> tuple[SimulationJobInput | None, tuple[int | None, ...], str]:
    indices = [index for op in order for index in groups[op]]
    segments: list[SimulationSegment] = []
    steps: list[DepositStep | None] = []
    old_to_new: list[int] = []
    origins: list[int | None] = []
    previous = job.segments[0].start_positions
    for old_index in indices:
        segment = job.segments[old_index]
        if not _same_q(previous, segment.start_positions):
            segments.append(SimulationSegment(previous, segment.start_positions, "travel"))
            steps.append(None)
            origins.append(None)
        old_to_new.append(len(segments))
        segments.append(replace(segment, time_start_s=None, time_end_s=None))
        origins.append(old_index)
        step = job.deposit_steps[old_index] if job.deposit_steps else None
        steps.append(None if step is None else replace(step, segment_index=len(segments) - 1))
        previous = segment.end_positions
    if not _supported_prefix(steps, job):
        return None, tuple(origins), "unsupported deposited prefix"
    candidate = _new_job(job, tuple(segments), tuple(steps),
                         locations=tuple(job.source.locations[i] for i in indices),
                         old_to_new=tuple(old_to_new))
    return candidate, tuple(origins), ""


def _fixed_workpiece_tcp(
    job: SimulationJobInput, original: Mapping[str, float], da: float, dc: float,
    shift: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> dict[str, float] | None:
    profile = job.profile
    if (profile.tool_link_id is None or profile.workpiece_link_id is None
            or not set(_AXES) <= profile.joint_map.keys()):
        return None
    q = {name: float(original.get(name, 0.0)) for name in profile.joint_map}
    pose = evaluate_scene_pose(job.scene, profile, q)
    if pose.tcp_transform is None:
        return None
    original_fk = profile.forward_kinematics(q)
    in_part = original_fk[profile.workpiece_link_id].inverse().transform_point(
        pose.tcp_transform.translation)
    q["A"] += da
    q["C"] += dc
    zeroed = q | {"X": 0.0, "Y": 0.0, "Z": 0.0}
    try:
        fk = profile.forward_kinematics(zeroed)
        base_tcp = evaluate_scene_pose(job.scene, profile, zeroed).tcp_transform
    except ValueError:
        return None
    assert base_tcp is not None
    target = fk[profile.workpiece_link_id].transform_point(
        tuple(a + b for a, b in zip(in_part, shift)))
    q.update(zip(("X", "Y", "Z"), (a - b for a, b in zip(target, base_tcp.translation))))
    return q


def _posture_offsets(original: Mapping[str, float],
                     offsets: tuple[float, ...]) -> tuple[tuple[float, float], ...]:
    a = original.get("A", 0.0)
    combinations = [(da, dc) for da in offsets for dc in offsets]
    combinations.extend(((-2 * a, math.pi), (-2 * a, -math.pi),
                         (0.0, 2 * math.pi), (0.0, -2 * math.pi)))
    return tuple(dict.fromkeys(combinations))


def _orientation_difference(job: SimulationJobInput,
                            original: Mapping[str, float],
                            candidate: Mapping[str, float]) -> float:
    link = job.profile.workpiece_link_id
    assert link is not None
    a = job.profile.forward_kinematics(original)[link].inverse().transform_vector((0, 0, -1))
    b = job.profile.forward_kinematics(candidate)[link].inverse().transform_vector((0, 0, -1))
    return math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b)))))


def _splice(job: SimulationJobInput, index: int,
            replacement: tuple[SimulationSegment, ...]) -> SimulationJobInput:
    segments = job.segments[:index] + replacement + job.segments[index + 1:]
    original_steps = job.deposit_steps or (None,) * len(job.segments)
    steps = original_steps[:index] + (None,) * len(replacement) + original_steps[index + 1:]
    steps = tuple(None if step is None else replace(step, segment_index=i)
                  for i, step in enumerate(steps))
    return _new_job(job, segments, steps)


def _new_job(job: SimulationJobInput, segments: tuple[SimulationSegment, ...],
             steps: tuple[DepositStep | None, ...], *,
             locations: tuple[SourceLocation, ...] = (),
             old_to_new: tuple[int, ...] = ()) -> SimulationJobInput:
    payload = [{"start": dict(item.start_positions), "end": dict(item.end_positions),
                "event": item.event_type} for item in segments]
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    if locations and old_to_new:
        mapped = tuple(replace(item, segment_index=old_to_new[i])
                       for i, item in enumerate(locations))
    else:
        mapped = ()
    source = replace(job.source, source_sha256=digest, trajectory_sha256=None,
                     nc_sha256=None, time_grade="geometry_only",
                     unresolved=("candidate_not_postprocessed",), locations=mapped)
    return replace(job, source=source, segments=segments, deposit_steps=steps)


def _run(job: SimulationJobInput, service: SimulationService,
         clearance_mm: float) -> SimulationResult:
    return service.run(job.scene, job.profile, job.geometries, job.source,
                       job.segments, deposit_steps=job.deposit_steps,
                       input_issues=job.asset_issues, clearance_mm=clearance_mm)


def _within_limits(job: SimulationJobInput, route: Sequence[Mapping[str, float]]) -> bool:
    try:
        for q in route:
            for joint in job.profile.joints:
                joint.effective_position(float(q.get(joint.joint_id, 0.0)))
    except ValueError:
        return False
    return True


def _continuous(segments: tuple[SimulationSegment, ...]) -> None:
    if any(not _same_q(left.end_positions, right.start_positions)
           for left, right in zip(segments, segments[1:])):
        raise ValueError("source motion is discontinuous")


def _same_q(left: Mapping[str, float], right: Mapping[str, float]) -> bool:
    return all(abs(left.get(key, 0.0) - right.get(key, 0.0)) <= 1e-8
               for key in left.keys() | right.keys())


def _joint_distance(job: SimulationJobInput, left: Mapping[str, float],
                    right: Mapping[str, float]) -> float:
    # Rotary travel is weighted by a conservative 20 mm moving radius.
    return math.sqrt(sum(((right.get(joint.joint_id, 0.0)
                           - left.get(joint.joint_id, 0.0))
                          * (20.0 if joint.joint_type == "rotary" else 1.0)) ** 2
                         for joint in job.profile.joints))


def _supported_prefix(steps: list[DepositStep | None], job: SimulationJobInput) -> bool:
    if not job.profile.mount_datums:
        return False
    mount = job.profile.mount_datums[0]
    surface = job.profile.build_surface_map[mount.build_surface_id]
    assert mount.T_parent_from_mount is not None
    from_link = mount.T_parent_from_mount.inverse()
    prior: list[tuple[float, float, float]] = []
    for step in steps:
        if step is None or step.event_type != "extrude":
            continue
        start = from_link.transform_point(step.start_link_mm)
        end = from_link.transform_point(step.end_link_mm)
        if not all(_inside_surface(surface, point, step.width_mm / 2)
                   for point in (start, end)):
            return False
        z = start[2]
        if z < -step.height_mm or (z > 1.5 * step.height_mm and not any(
            math.dist(step.start_link_mm, point) <= max(step.width_mm,
                                                       step.height_mm) * 1.5
            for point in prior
        )):
            return False
        prior.append(step.end_link_mm)
    return True


def _inside_surface(surface, point: tuple[float, float, float], margin: float) -> bool:
    if surface.shape == "circle":
        assert surface.diameter_mm is not None
        return math.hypot(point[0], point[1]) + margin <= surface.diameter_mm / 2
    assert surface.width_mm is not None and surface.depth_mm is not None
    return (abs(point[0]) + margin <= surface.width_mm / 2
            and abs(point[1]) + margin <= surface.depth_mm / 2)
