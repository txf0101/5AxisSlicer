"""One Qt-free simulation domain service for UI, scripts and HTTP adapters."""

from __future__ import annotations

import hashlib
import json
import math
import threading
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Callable, Mapping

from ..manufacturing.machine import MachineProfile
from .contracts import SimulationEvent, SimulationReport, SimulationScene, SimulationSource
from .deposition_curve import CurveResolutionError
from .geometry import CollisionGeometry
from .kinematics import ScenePose, evaluate_scene_pose
from .material import DepositStep, DepositedBead, MaterialLedger, merge_events
from .motion import MotionValidator
from .motion_pose import MotionPoseCache
from .process_contact import allows_bottom_contact
from .material_sweep import collision_tools, rotary_sweep_bounds, transformed_geometry_bounds
from .nominal_material import NominalMaterialBackend
from .screen import ALLOWED, CERTIFIED, SimulationScreen
from .screen_beads import BeadTable
from .screen_candidates import fast_tool_bounds


@dataclass(frozen=True, slots=True)
class SimulationSegment:
    start_positions: Mapping[str, float]
    end_positions: Mapping[str, float]
    event_type: str = "travel"
    nc_line: int | None = None
    time_start_s: float | None = None
    time_end_s: float | None = None

    def __post_init__(self) -> None:
        if self.nc_line is not None and self.nc_line < 1:
            raise ValueError("NC line must be positive")
        if self.event_type not in {"travel", "extrude", "retract", "prime", "dwell", "tool_change"}:
            raise ValueError("unsupported process event")
        if any(not math.isfinite(v) for v in (*self.start_positions.values(),
                                               *self.end_positions.values())):
            raise ValueError("nonfinite joint command")
        if (self.time_start_s is None) != (self.time_end_s is None):
            raise ValueError("segment time requires both endpoints")
        if self.time_start_s is not None:
            assert self.time_end_s is not None
            if (not math.isfinite(self.time_start_s) or not math.isfinite(self.time_end_s)
                    or self.time_end_s < self.time_start_s):
                raise ValueError("invalid segment time")


@dataclass(frozen=True, slots=True)
class SimulationResult:
    report: SimulationReport
    material_count: int
    source: SimulationSource
    scene: SimulationScene
    segments: tuple[SimulationSegment, ...]
    deposit_steps: tuple[DepositStep | None, ...] = ()


@dataclass(slots=True)
class _RunState:
    validator: MotionValidator
    candidates: tuple[tuple[str, str], ...]
    pairs: tuple[tuple[str, str], ...]
    ignored: tuple[str, ...]
    unknown: list[str]
    raw: list[SimulationEvent]
    material: MaterialLedger
    material_stats: list[int]
    unresolved: int = 0
    checked: int = 0
    cancelled: bool = False
    event_boundaries: set[int] = field(default_factory=set)
    previous_event_type: str | None = None
    screen: SimulationScreen | None = None

    def note_event_boundary(self, index: int, event_type: str,
                            steps: tuple[DepositStep | None, ...]) -> None:
        if index:
            if event_type != self.previous_event_type:
                self.event_boundaries.add(index)
            if steps:
                previous, current = steps[index - 1:index + 1]
                if (previous is not None and current is not None
                        and previous.layer_id != current.layer_id):
                    self.event_boundaries.add(index)
        self.previous_event_type = event_type


class SimulationService:
    def __init__(self, *, max_queries_per_pair: int = 20000,
                 minimum_u_span: float = 1 / 256,
                 fast_fcl: bool = False, screening: bool = True) -> None:
        self.max_queries_per_pair = max_queries_per_pair
        self.minimum_u_span = minimum_u_span
        # Vectorised lower-bound certificates; skipped pairs are exactly those
        # the interval validator would certify separated (see screen.py).
        self.screening = bool(screening)
        self._candidate_cache: tuple[SimulationScene, MotionPoseCache | None] | None = None
        self._bead_table = BeadTable()
        # 快速 FCL 预检档：跳过慢速 OCCT 名义实体布尔核验 / Fast FCL tier: skip slow OCCT solid booleans.
        self.fast_fcl = bool(fast_fcl)

    @classmethod
    def fast_screening(cls) -> SimulationService:
        """Create a fast FCL screening service for interactive checks.
        创建用于日常交互快速预检的 FCL 仿真服务实例。
        """
        return cls(max_queries_per_pair=256, minimum_u_span=1 / 32, fast_fcl=True)

    def run(
        self,
        scene: SimulationScene,
        profile: MachineProfile,
        geometries: Mapping[str, CollisionGeometry],
        source: SimulationSource,
        segments: tuple[SimulationSegment, ...],
        *,
        deposit_steps: tuple[DepositStep | None, ...] = (),
        input_issues: tuple[str, ...] = (),
        clearance_mm: float = 0.0,
        cancel: Callable[[], bool] | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> SimulationResult:
        if scene.machine_profile_id != profile.profile_id or not segments:
            raise ValueError("machine profile and nonempty segments are required")
        if deposit_steps and len(deposit_steps) != len(segments):
            raise ValueError("deposit step count differs from path")
        if not math.isfinite(clearance_mm) or clearance_mm < 0:
            raise ValueError("invalid clearance")
        state = self._prepare(scene, profile, geometries, source, input_issues)
        for index, segment in enumerate(segments):
            if progress is not None:
                progress(index, len(segments))
            if cancel is not None and cancel():
                state.cancelled = True
                break
            self._check_segment(state, scene, profile, geometries, segment, index,
                                deposit_steps, clearance_mm, cancel)
            if state.cancelled:
                break
            if progress is not None:
                progress(index + 1, len(segments))
        report = self._report(state, scene, source, segments, clearance_mm)
        return SimulationResult(report, len(state.material.beads), source, scene, segments,
                                deposit_steps)

    def _prepare(self, scene: SimulationScene, profile: MachineProfile,
                 geometries: Mapping[str, CollisionGeometry], source: SimulationSource,
                 input_issues: tuple[str, ...]) -> _RunState:
        validator = MotionValidator(scene, profile, geometries,
                                    minimum_u_span=self.minimum_u_span,
                                    max_queries=self.max_queries_per_pair)
        has_nozzle_occt = any(shape.nozzle_profile is not None for shape in geometries.values())
        if not self.fast_fcl and has_nozzle_occt:
            validator.backend.backend_id += "+" + NominalMaterialBackend.backend_id
        candidates, pairs, ignored = self._scene_pairs(scene, geometries)
        unknown = self._initial_unknown(scene, source, geometries, input_issues)
        if self.fast_fcl and has_nozzle_occt:
            unknown.append("fast_fcl_screening_mode")
        state = _RunState(validator, candidates, pairs, ignored, unknown, [],
                          MaterialLedger(machine=profile), [0, 0, 0, 0])
        if self.screening:
            try:
                state.screen = SimulationScreen(
                    scene, profile, geometries, validator,
                    minimum_u_span=self.minimum_u_span,
                    max_queries=self.max_queries_per_pair, fast_fcl=self.fast_fcl,
                    bead_table=self._bead_table)
            except (ValueError, KeyError, AssertionError):
                state.screen = None
        return state

    @staticmethod
    def _scene_pairs(scene: SimulationScene,
                     geometries: Mapping[str, CollisionGeometry]
                     ) -> tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str], ...],
                                tuple[str, ...]]:
        instances = scene.instances
        candidates = tuple((a.instance_id, b.instance_id)
                           for i, a in enumerate(instances)
                           for b in instances[i + 1:] if a.link_id != b.link_id)
        pairs = tuple((a.instance_id, b.instance_id) for i, a in enumerate(instances)
                      for b in instances[i + 1:] if a.link_id != b.link_id
                      if a.placement_status not in {"unassigned", "baked_source"}
                      and b.placement_status not in {"unassigned", "baked_source"}
                      and a.instance_id in geometries and b.instance_id in geometries)
        ignored = SimulationService._ignored_pairs(scene)
        return candidates, pairs, ignored

    @staticmethod
    def _ignored_pairs(scene: SimulationScene) -> tuple[str, ...]:
        return tuple(f"same_link:{a.instance_id}:{b.instance_id}"
                     for i, a in enumerate(scene.instances)
                     for b in scene.instances[i + 1:]
                     if a.link_id == b.link_id
                     and a.placement_status not in {"unassigned", "baked_source"}
                     and b.placement_status not in {"unassigned", "baked_source"})

    @staticmethod
    def _initial_unknown(scene: SimulationScene, source: SimulationSource,
                         geometries: Mapping[str, CollisionGeometry],
                         input_issues: tuple[str, ...]) -> list[str]:
        instances = scene.instances
        unknown = list(input_issues)
        unknown.extend(f"geometry_missing:{item.instance_id}" for item in instances
                       if item.instance_id not in geometries)
        unknown.extend(f"placement_unassigned:{item.instance_id}" for item in instances
                       if item.placement_status in {"unassigned", "baked_source"})
        if scene.setup_basis == "nominal_unverified":
            unknown.append("machine_registration_nominal_unverified")
        if scene.setup_basis == "visually_set":
            unknown.append("machine_registration_visually_set")
        if scene.tcp_basis == "default_unmeasured":
            unknown.append("tcp_default_unmeasured")
        if scene.tcp_basis == "visually_set":
            unknown.append("tcp_visually_set")
        if source.kind == "imported_nc" and source.unresolved:
            unknown.extend(f"nc:{item}" for item in source.unresolved)
        if source.kind == "generated_toolpath":
            unknown.extend(_generated_geometry_issues(source))
        unknown.extend(_nozzle_geometry_issues(geometries))
        return unknown

    def _check_segment(
        self, state: _RunState, scene: SimulationScene, profile: MachineProfile,
        geometries: Mapping[str, CollisionGeometry], segment: SimulationSegment,
        index: int, deposit_steps: tuple[DepositStep | None, ...], clearance_mm: float,
        cancel: Callable[[], bool] | None,
    ) -> None:
        state.note_event_boundary(index, segment.event_type, deposit_steps)
        certified = (state.screen.scene_pairs(state.pairs, segment.start_positions,
                                              segment.end_positions, clearance_mm)
                     if state.screen is not None else [False] * len(state.pairs))
        for (first, second), skip in zip(state.pairs, certified):
            if skip:
                state.checked += 1
                continue
            motion = state.validator.check_pair(first, second, segment.start_positions,
                                                segment.end_positions,
                                                clearance_mm=clearance_mm, cancel=cancel)
            state.checked += 1
            state.cancelled |= motion.cancelled
            for cell in motion.cells:
                if cell.classification == "indeterminate":
                    state.unresolved += 1
                elif cell.classification in {"collision", "clearance"}:
                    if _allowed_pair(scene, first, second, segment.event_type):
                        continue
                    state.raw.append(SimulationEvent(
                        f"raw:{index}:{first}:{second}:{len(state.raw)}", cell.classification,
                        first, second, index, cell.u_start, cell.u_end,
                        cell.distance_mm, segment.nc_line,
                        cell.contact_point_machine_mm,
                    ))
        if state.cancelled:
            return
        step = deposit_steps[index] if deposit_steps else None
        if step is None and segment.event_type == "extrude":
            state.unknown.append(f"deposition_missing:{index}")
        if step is None and state.material.beads:
            step = _nondeposit_step(scene, profile, segment, index,
                                    state.material.beads[0].link_id)
        if step is not None:
            self._apply_deposition(state, scene, profile, geometries, segment, step,
                                   index, cancel)

    def _apply_deposition(
        self, state: _RunState, scene: SimulationScene, profile: MachineProfile,
        geometries: Mapping[str, CollisionGeometry], segment: SimulationSegment,
        step: DepositStep, index: int, cancel: Callable[[], bool] | None,
    ) -> None:
        if step.segment_index != index or step.event_type != segment.event_type:
            raise ValueError("deposit step and motion segment disagree")
        if step.curve_command is not None:
            if scene.T_tool_from_tcp is None:
                raise ValueError("curved command requires a saved TCP offset")
            step.curve_command.validate_motion(segment.start_positions, segment.end_positions,
                                                scene.T_tool_from_tcp.translation)
        if step.link_id != profile.workpiece_link_id:
            state.unknown.append(f"deposition_link_unqualified:{index}")
        material_unresolved: list[str] = []
        # The callback sees only material already committed at this subinterval.
        try:
            state.material.apply(step, lambda existing, lo, hi: self._check_material(
                scene, profile, geometries, state.validator, segment, step, index,
                self._material_candidates(state.material, scene, profile, geometries,
                                          segment, step.link_id, lo, hi, existing,
                                          state.material_stats),
                lo, hi, state.raw, material_unresolved, state.material_stats, cancel,
                state.screen,
            ))
        except _Cancelled:
            state.cancelled = True
        except CurveResolutionError:
            state.unresolved += 1
            state.material_stats[1] += 1
            material_unresolved.append(f"curved_material_unresolved:{index}")
        state.unknown.extend(material_unresolved)

    def _report(self, state: _RunState, scene: SimulationScene, source: SimulationSource,
                segments: tuple[SimulationSegment, ...], clearance_mm: float
                ) -> SimulationReport:
        merged = merge_events(state.raw, gap_u=self.minimum_u_span + 1e-9,
                              split_before=state.event_boundaries)
        events = tuple(SimulationEvent(
            f"event:{number}", item.kind, item.first_instance_id,
            item.second_instance_id, item.start_segment, item.start_u, item.end_u,
            item.minimum_clearance_mm, segments[item.start_segment].nc_line,
            item.contact_point_machine_mm,
            end_segment_index=item.end_segment,
        ) for number, item in enumerate(merged))
        if state.cancelled:
            outcome, status = "incomplete", "cancelled"
        elif any(item.kind == "collision" for item in state.raw):
            outcome, status = "collision", "warning"
        elif any(item.kind == "clearance" for item in state.raw):
            outcome, status = "clearance_violation", "warning"
        elif (state.unknown or state.unresolved
              or state.checked != len(segments) * len(state.candidates) or not state.pairs):
            outcome, status = "indeterminate", "warning"
        else:
            outcome, status = "passed", "ready"
        return SimulationReport(
            status, outcome, scene.fingerprint, source.source_sha256,
            state.checked, state.unresolved, sum(item.kind == "collision" for item in events),
            state.ignored, tuple(dict.fromkeys(state.unknown)), state.pairs, events,
            state.validator.backend.backend_id, clearance_mm,
            state.checked / (len(segments) * len(state.candidates)) if state.candidates else 0.0,
            sum(item.kind == "clearance" for item in events),
            *state.material_stats,
        )

    def _material_candidates(
        self, material: MaterialLedger, scene: SimulationScene,
        profile: MachineProfile, geometries: Mapping[str, CollisionGeometry],
        segment: SimulationSegment, link_id: str, lo: float, hi: float,
        existing: Sequence[DepositedBead],
        stats: list[int],
    ) -> Sequence[DepositedBead]:
        tool_items = collision_tools(scene, geometries)
        if not tool_items or material.link_ids != {link_id}:
            return existing
        tool_count = sum(item.link_id != link_id for item in tool_items)
        positions = (_mix(segment.start_positions, segment.end_positions, lo),
                     _mix(segment.start_positions, segment.end_positions, hi))
        if any(joint.joint_type == "rotary" and
               positions[0].get(joint.joint_id, 0.0) != positions[1].get(joint.joint_id, 0.0)
               for joint in profile.joints):
            minimum_rotary, maximum_rotary = rotary_sweep_bounds(
                scene, profile, geometries, tool_items, *positions, link_id,
                material.maximum_collision_margin_mm,
            )
            candidates = material.query_aabb(link_id, minimum_rotary, maximum_rotary)
            stats[1] += (len(existing) - len(candidates)) * tool_count
            return candidates
        cache = self._candidate_pose_cache(scene, profile) if self.screening else None
        if cache is not None:
            # Same FK values and the same per-element arithmetic order as below.
            minimum, maximum = fast_tool_bounds(cache, scene, geometries,
                                                tool_items, positions, link_id)
        else:
            minimum, maximum = self._tool_bounds(scene, profile, geometries, tool_items,
                                                 positions, link_id)
        # With fixed rotary axes, prismatic FK translates every tool body
        # linearly in the workpiece frame. The union of endpoint AABBs therefore
        # contains its complete swept volume. Rotary motion uses displacement bounds.
        candidates = material.query_aabb(
            link_id,
            (minimum[0], minimum[1], minimum[2]),
            (maximum[0], maximum[1], maximum[2]),
        )
        stats[1] += (len(existing) - len(candidates)) * tool_count
        return candidates

    @staticmethod
    def _tool_bounds(scene: SimulationScene, profile: MachineProfile,
                     geometries: Mapping[str, CollisionGeometry], tool_items: list[Any],
                     positions: tuple[dict[str, float], dict[str, float]], link_id: str,
                     ) -> tuple[list[float], list[float]]:
        minimum = [float("inf")] * 3
        maximum = [float("-inf")] * 3
        for q in positions:
            pose = evaluate_scene_pose(scene, profile, q)
            link_from_world = profile.forward_kinematics(q)[link_id].inverse()
            for tool in tool_items:
                link_from_tool = link_from_world @ pose.instance_transforms[tool.instance_id]
                geometry = geometries[tool.instance_id]
                lower, upper = transformed_geometry_bounds(geometry, link_from_tool)
                pad = geometry.approximation_mm + 1e-6
                for axis in range(3):
                    minimum[axis] = min(minimum[axis], lower[axis] - pad)
                    maximum[axis] = max(maximum[axis], upper[axis] + pad)
        return minimum, maximum

    def _candidate_pose_cache(self, scene: SimulationScene,
                              profile: MachineProfile) -> MotionPoseCache | None:
        """FK cache for candidate bounds; None where evaluate_scene_pose could raise."""
        cached = self._candidate_cache
        if (cached is None or cached[0] is not scene
                or (cached[1] is not None and cached[1].profile is not profile)):
            links = {profile.root_link_id, *(joint.child_link_id for joint in profile.joints)}
            datum = scene.T_tool_from_tcp
            invalid = (any(item.link_id not in links for item in scene.instances)
                       or (profile.tool_link_id is not None and datum is not None
                           and datum.target_frame != profile.tool_link_id))
            cached = (scene, None if invalid else MotionPoseCache(profile))
            self._candidate_cache = cached
        return cached[1]

    def _check_material(
        self, scene: SimulationScene, profile: MachineProfile,
        geometries: Mapping[str, CollisionGeometry], validator: MotionValidator,
        segment: SimulationSegment, step: DepositStep, index: int,
        existing: Sequence[DepositedBead],
        lo: float, hi: float, raw: list[SimulationEvent],
        unresolved: list[str],
        stats: list[int],
        cancel: Callable[[], bool] | None,
        screen: SimulationScreen | None = None,
    ) -> None:
        q0 = _mix(segment.start_positions, segment.end_positions, lo)
        q1 = _mix(segment.start_positions, segment.end_positions, hi)
        codes = (screen.material_codes(existing, q0, q1, segment.event_type)
                 if screen is not None else {})
        tools = [tool for tool in scene.instances if tool.role == "tool"]
        for position, bead in enumerate(existing):
            if cancel is not None and cancel():
                raise _Cancelled()
            self._check_bead_tools(
                scene, profile, geometries, validator, tools, bead, position,
                codes, q0, q1, segment.event_type, index, lo, hi,
                raw, unresolved, stats, cancel,
            )

    def _check_bead_tools(
        self, scene: SimulationScene, profile: MachineProfile,
        geometries: Mapping[str, CollisionGeometry], validator: MotionValidator,
        tools: list[Any], bead: DepositedBead, position: int,
        codes: Mapping[tuple[int, str], int],
        q0: dict[str, float], q1: dict[str, float], event_type: str,
        index: int, lo: float, hi: float, raw: list[SimulationEvent],
        unresolved: list[str], stats: list[int], cancel: Callable[[], bool] | None,
    ) -> None:
        child: MotionValidator | None = None
        selected: list[str] = []
        for tool in tools:
            if tool.link_id == bead.link_id:
                continue
            code = codes.get((position, tool.instance_id))
            if code == CERTIFIED:
                stats[0] += 1
                selected.append(tool.instance_id)
                continue
            if code == ALLOWED:
                selected.append(tool.instance_id)
                _record_allowed_contact(bead, unresolved, stats)
                continue
            if child is None:
                child = _material_child_validator(self, scene, profile, geometries,
                                                  validator, bead, selected)
            selected.append(tool.instance_id)
            _select_material_backend(child, validator, geometries, tool.instance_id,
                                     bead, fast_fcl=self.fast_fcl)
            if allows_bottom_contact(child, tool, bead, q0, q1, event_type):
                _record_allowed_contact(bead, unresolved, stats)
                continue
            motion = child.check_pair(tool.instance_id, bead.bead_id, q0, q1, cancel=cancel)
            _record_material_cells(motion, index, tool.instance_id, bead.bead_id,
                                   lo, hi, raw, unresolved, stats)


def _record_allowed_contact(bead: DepositedBead, unresolved: list[str],
                            stats: list[int]) -> None:
    stats[0] += 1
    stats[3] += 1
    if bead.sweep is None and "allowed_contact_uses_bead_proxy" not in unresolved:
        unresolved.append("allowed_contact_uses_bead_proxy")


def _record_material_cells(motion: Any, index: int, tool_id: str, bead_id: str,
                           lo: float, hi: float, raw: list[SimulationEvent],
                           unresolved: list[str], stats: list[int]) -> None:
    stats[0] += 1
    for cell in motion.cells:
        if cell.classification == "indeterminate":
            stats[2] += 1
            unresolved.append(f"material:{index}:{tool_id}:{bead_id}")
        elif cell.classification == "collision":
            raw.append(SimulationEvent(
                f"raw:{index}:{tool_id}:{bead_id}:{len(raw)}",
                "collision", tool_id, bead_id, index,
                lo + (hi - lo) * cell.u_start,
                lo + (hi - lo) * cell.u_end,
                contact_point_machine_mm=cell.contact_point_machine_mm,
            ))


def _material_child_validator(service: SimulationService, scene: SimulationScene,
                              profile: MachineProfile,
                              geometries: Mapping[str, CollisionGeometry],
                              validator: MotionValidator, bead: DepositedBead,
                              selected: list[str]) -> MotionValidator:
    # The public full-motion validator only accepts saved scene instances.
    # A bead is a temporary workpiece-linked instance in the same FK chain.
    from .contracts import SceneInstance
    instance = SceneInstance(
        bead.bead_id, bead.bead_id, "workpiece", bead.link_id,
        scene.instances[0].visual_asset_id, scene.instances[0].visual_asset_id,
        bead.bead_id, bead.T_link_from_bead(), "calibrated",
    )
    temporary = replace(scene, instances=scene.instances + (instance,))
    bead_geometry = bead.collision_geometry()
    child = MotionValidator(temporary, profile,
                            {**geometries, bead.bead_id: bead_geometry},
                            backend=validator.backend,
                            pose_cache=validator.pose_cache,
                            minimum_u_span=max(service.minimum_u_span, 1 / 64),
                            max_queries=service.max_queries_per_pair)
    # Earlier tools of this bead select backends on the shared child; their
    # sticky minimum span must also apply to later tools, as in the serial loop.
    for tool_id in selected:
        _select_material_backend(child, validator, geometries, tool_id, bead,
                                 fast_fcl=service.fast_fcl)
    return child


def _select_material_backend(child: MotionValidator, parent: MotionValidator,
                             geometries: Mapping[str, CollisionGeometry],
                             tool_id: str, bead: DepositedBead,
                             *, fast_fcl: bool = False) -> None:
    shape = geometries.get(tool_id)
    child.backend = parent.backend
    child.interval_uncertainty = None
    child.stop_at_first_collision = fast_fcl
    if fast_fcl:
        return
    if shape is not None and shape.nozzle_profile is not None and bead.sweep is not None:
        child.backend = NominalMaterialBackend(parent.backend, tool_id, shape.nozzle_profile, bead)
        from .nominal_interval import NominalMaterialInterval
        child.interval_uncertainty = NominalMaterialInterval(
            child.scene, child.profile, child.geometries, child.backend)
        child.stop_at_first_collision = True
        child.minimum_u_span = min(child.minimum_u_span, 1 / 4096)


class _Cancelled(Exception):
    pass


def _generated_geometry_issues(source: SimulationSource) -> tuple[str, ...]:
    geometric = {"intervening_material_not_checked", "initial_axes_assumed_from_first_sample",
                 "nozzle_orifice_solid_proxy", "nozzle_profile_unmeasured",
                 "selected_nozzle_envelope_missing"}
    return tuple(item for item in source.unresolved
                 if item.startswith("path_sampled:") or item in geometric)


def _nozzle_geometry_issues(geometries: Mapping[str, CollisionGeometry]) -> tuple[str, ...]:
    profiles = [shape.nozzle_profile for shape in geometries.values()
                if shape.nozzle_profile is not None]
    if not profiles:
        return ()
    issues = ["nozzle_orifice_solid_proxy"]
    if any(profile.source is None for profile in profiles):
        issues.append("nozzle_profile_unmeasured")
    return tuple(issues)


def _nondeposit_step(scene: SimulationScene, profile: MachineProfile,
                     segment: SimulationSegment, index: int, link_id: str) -> DepositStep:
    def tcp_in_link(positions: Mapping[str, float]) -> tuple[float, float, float]:
        pose = evaluate_scene_pose(scene, profile, positions)
        if pose.tcp_transform is None:
            raise ValueError("tool TCP is required for historical material check")
        world_from_link = profile.forward_kinematics(positions)[link_id]
        return world_from_link.inverse().transform_point(pose.tcp_transform.translation)

    return DepositStep(
        index, tcp_in_link(segment.start_positions), tcp_in_link(segment.end_positions),
        link_id, "no_deposit", segment.event_type, 0, 1, 0.4,
    )


def _mix(a: Mapping[str, float], b: Mapping[str, float], u: float) -> dict[str, float]:
    return {name: float(a.get(name, 0)) + u * (float(b.get(name, 0)) - float(a.get(name, 0)))
            for name in a.keys() | b.keys()}


def _allowed_pair(scene: SimulationScene, first: str, second: str, event_type: str) -> bool:
    return any(rule.allowed and {rule.first_instance_id, rule.second_instance_id}
               == {first, second} and rule.event_type == event_type
               and rule.local_region_id in {first, second}
               for rule in scene.contact_rules)


class ReplayCursor:
    def __init__(self, result: SimulationResult, profile: MachineProfile) -> None:
        self.result = result
        self.profile = profile
        self.position = 0.0
        self.playing = False

    def seek(self, position: float) -> ScenePose:
        if not math.isfinite(position) or not 0 <= position <= len(self.result.segments):
            raise ValueError("replay position out of range")
        self.position = position
        index = min(int(position), len(self.result.segments) - 1)
        u = position - index if position < len(self.result.segments) else 1.0
        segment = self.result.segments[index]
        return evaluate_scene_pose(self.result.scene, self.profile,
                                   _mix(segment.start_positions, segment.end_positions, u))

    def step(self, delta: int = 1) -> ScenePose:
        return self.seek(min(max(self.position + delta, 0), len(self.result.segments)))

    def pause(self) -> None:
        self.playing = False

    def play(self) -> None:
        self.playing = True

    def focused_events(self) -> tuple[SimulationEvent, ...]:
        return tuple(event for event in self.result.report.events
                     if event.segment_index + event.u_start <= self.position
                     <= (event.end_segment_index or event.segment_index) + event.u_end)

    def material_at_position(self) -> tuple:
        ledger = MaterialLedger(machine=self.profile)
        if not self.result.deposit_steps:
            return ()
        index = min(int(self.position), len(self.result.segments) - 1)
        for number, step in enumerate(self.result.deposit_steps):
            if step is None or number > index:
                continue
            if number == index:
                u = self.position - index if self.position < len(self.result.segments) else 1
                if u <= 0:
                    continue
                ledger.apply(step, up_to_u=u)
            else:
                ledger.apply(step)
        return ledger.beads


class SimulationJobOwner:
    """Atomic publication, cancellation and stale detection for background callers."""

    def __init__(self, service: SimulationService | None = None, *, fast_fcl: bool = True) -> None:
        self.service = service or SimulationService(fast_fcl=fast_fcl)
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self.current: SimulationResult | None = None
        self.current_input_key: str | None = None
        self._current_geometries: Mapping[str, CollisionGeometry] = {}
        self._current_deposits: tuple[DepositStep | None, ...] = ()
        self._current_clearance = 0.0

    def cancel(self) -> None:
        self._cancel.set()

    def run(self, scene: SimulationScene, profile: MachineProfile,
            geometries: Mapping[str, CollisionGeometry], source: SimulationSource,
            segments: tuple[SimulationSegment, ...], *,
            deposit_steps: tuple[DepositStep | None, ...] = (),
            input_issues: tuple[str, ...] = (),
            clearance_mm: float = 0.0,
            progress: Callable[[int, int], None] | None = None,
            workers: int | None = None, working_directory: str | None = None,
            checkpoint_directory: str | None = None,
            reserve_ui_core: bool = False) -> SimulationResult:
        from .job_io import SimulationJobInput
        from .parallel import run_job

        self._cancel = threading.Event()
        key = input_key(scene, profile, source, segments,
                        geometries=geometries, deposit_steps=deposit_steps,
                        clearance_mm=clearance_mm)
        job = SimulationJobInput(scene, profile, source, segments, dict(geometries),
                                 deposit_steps, input_issues)
        result = run_job(job, service=self.service, workers=workers,
                         working_directory=working_directory,
                         checkpoint_directory=checkpoint_directory,
                         cancel=self._cancel.is_set, clearance_mm=clearance_mm,
                         progress=progress, reserve_ui_core=reserve_ui_core)
        with self._lock:
            if result.report.job_status != "cancelled":
                self.current = result
                self.current_input_key = key
                self._current_geometries = geometries
                self._current_deposits = deposit_steps
                self._current_clearance = clearance_mm
        return result

    def state(self, scene: SimulationScene, profile: MachineProfile,
              source: SimulationSource, segments: tuple[SimulationSegment, ...], *,
              geometries: Mapping[str, CollisionGeometry] | None = None,
              deposit_steps: tuple[DepositStep | None, ...] | None = None,
              clearance_mm: float | None = None) -> str:
        with self._lock:
            if self.current is None:
                return "empty"
            return (self.current.report.job_status if self.current_input_key
                    == input_key(
                        scene, profile, source, segments,
                        geometries=self._current_geometries if geometries is None else geometries,
                        deposit_steps=self._current_deposits if deposit_steps is None else deposit_steps,
                        clearance_mm=self._current_clearance if clearance_mm is None else clearance_mm,
                    ) else "stale")


def input_key(scene: SimulationScene, profile: MachineProfile, source: SimulationSource,
              segments: tuple[SimulationSegment, ...], *,
              geometries: Mapping[str, CollisionGeometry] | None = None,
              deposit_steps: tuple[DepositStep | None, ...] = (),
              clearance_mm: float = 0.0) -> str:
    shape_fingerprints = {}
    if geometries is not None:
        for name, geometry in sorted(geometries.items()):
            shape = {
                "kind": geometry.kind, "dimensions": geometry.dimensions_mm,
                "vertices": geometry.vertices_mm, "triangles": geometry.triangles,
                "approximation": geometry.approximation_mm,
                "watertight": geometry.watertight,
            }
            if geometry.nozzle_profile is not None:
                shape["nozzle_profile"] = geometry.nozzle_profile.to_json()
            shape_fingerprints[name] = hashlib.sha256(
                json.dumps(shape, separators=(",", ":")).encode()
            ).hexdigest()
    payload = {
        "scene": scene.fingerprint,
        "profile": profile.to_json(),
        "source": source.to_json(),
        "segments": [{"start": dict(item.start_positions), "end": dict(item.end_positions),
                      "event": item.event_type, "nc_line": item.nc_line,
                      "time_start_s": item.time_start_s, "time_end_s": item.time_end_s}
                     for item in segments],
        "geometries": shape_fingerprints,
        "deposit_steps": [
            _deposit_key(item)
            for item in deposit_steps
        ],
        "clearance_mm": clearance_mm,
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _deposit_key(item: DepositStep | None) -> dict[str, Any] | None:
    if item is None:
        return None
    payload = asdict(item)
    if item.normal_link is None:
        payload.pop("normal_link")
    if not item.curve_cells:
        payload.pop("curve_cells")
    if item.curve_command is None:
        payload.pop("curve_command")
    return payload


def _ta_to_segments_and_deposits(
    ta: Any,
    link_id: str,
    ext_code: int,
) -> tuple[tuple[SimulationSegment, ...], tuple[DepositStep | None, ...]]:
    segments: list[SimulationSegment] = []
    deposits: list[DepositStep | None] = []
    for i in range(int(ta.count)):
        rs, re_ = ta.rotary_starts[i], ta.rotary_ends[i]
        q0 = {"X": float(ta.starts[i, 0]), "Y": float(ta.starts[i, 1]), "Z": float(ta.starts[i, 2]),
              "A": math.radians(float(rs[0])) if rs.size >= 1 else 0.0,
              "C": math.radians(float(rs[2])) if rs.size >= 3 else 0.0}
        q1 = {"X": float(ta.ends[i, 0]), "Y": float(ta.ends[i, 1]), "Z": float(ta.ends[i, 2]),
              "A": math.radians(float(re_[0])) if re_.size >= 1 else 0.0,
              "C": math.radians(float(re_[2])) if re_.size >= 3 else 0.0}
        is_ext = int(ta.move_codes[i]) == ext_code
        segments.append(SimulationSegment(q0, q1, "extrude" if is_ext else "travel", nc_line=max(1, int(ta.line_numbers[i]))))
        if is_ext:
            w, h = max(0.05, float(ta.widths[i])), max(0.02, float(ta.heights[i]))
            p0, p1 = (q0["X"], q0["Y"], q0["Z"]), (q1["X"], q1["Y"], q1["Z"])
            deposits.append(DepositStep(i, p0, p1, link_id, f"L{int(ta.layers[i])}", "extrude", max(0.0, math.dist(p0, p1) * w * h), w, h))
        else:
            deposits.append(None)
    return tuple(segments), tuple(deposits)


def _preview_to_segments_and_deposits(
    preview: Any,
    profile: MachineProfile,
) -> tuple[tuple[SimulationSegment, ...], tuple[DepositStep | None, ...]]:
    from ..gcode_preview import MOVE_CODES

    link_id = profile.workpiece_link_id or profile.root_link_id
    ta = getattr(preview, "timeline_arrays", None)
    if ta is not None and ta.count > 0:
        return _ta_to_segments_and_deposits(ta, link_id, MOVE_CODES["extrude"])
    segments: list[SimulationSegment] = []
    deposits: list[DepositStep | None] = []
    seq = getattr(preview, "timeline", None) or getattr(preview, "segments", None) or ()
    for i, s in enumerate(seq):
        q0 = {"X": float(s.start[0]), "Y": float(s.start[1]), "Z": float(s.start[2]),
              "A": math.radians(float(s.rotary_start.get("A", 0.0))),
              "C": math.radians(float(s.rotary_start.get("C", 0.0)))}
        q1 = {"X": float(s.end[0]), "Y": float(s.end[1]), "Z": float(s.end[2]),
              "A": math.radians(float(s.rotary_end.get("A", 0.0))),
              "C": math.radians(float(s.rotary_end.get("C", 0.0)))}
        is_ext = getattr(s, "move_type", "travel") == "extrude"
        segments.append(SimulationSegment(q0, q1, "extrude" if is_ext else "travel", nc_line=max(1, int(getattr(s, "line_number", i + 1)))))
        if is_ext:
            w, h = max(0.05, float(getattr(s, "width", None) or 0.45)), max(0.02, float(getattr(s, "height", None) or 0.2))
            deposits.append(DepositStep(i, s.start, s.end, link_id, f"L{int(getattr(s, 'layer', 0))}", "extrude", max(0.0, math.dist(s.start, s.end) * w * h), w, h))
        else:
            deposits.append(None)
    return tuple(segments), tuple(deposits)


def _product_to_segments_and_deposits(
    toolpath: Any,
    trajectory: Any,
    profile: MachineProfile,
) -> tuple[tuple[SimulationSegment, ...], tuple[DepositStep | None, ...]]:
    link_id = profile.workpiece_link_id or profile.root_link_id
    pts = toolpath.points
    samples = trajectory.samples
    segments: list[SimulationSegment] = []
    deposits: list[DepositStep | None] = []
    prev_q = dict(samples[0].joint_positions)
    prev_t = float(samples[0].time_s)
    for i, (pt, smp) in enumerate(zip(pts, samples)):
        is_ext = pt.point_type == "deposition"
        segments.append(SimulationSegment(
            prev_q, dict(smp.joint_positions), "extrude" if is_ext else "travel",
            time_start_s=prev_t, time_end_s=float(smp.time_s),
        ))
        if is_ext:
            prior = pts[i - 1] if i else pt
            w = float(pt.bead_width_mm or 0.45)
            h = float(pt.layer_height_mm or 0.2)
            ax = pt.nozzle_axis
            deposits.append(DepositStep(
                i, prior.position, pt.position, link_id, str(pt.layer_id), "extrude",
                max(0.0, float(pt.material_volume_mm3 or 0.0)), w, h,
                normal_link=(-float(ax[0]), -float(ax[1]), -float(ax[2])),
            ))
        else:
            deposits.append(None)
        prev_q, prev_t = dict(smp.joint_positions), float(smp.time_s)
    return tuple(segments), tuple(deposits)


def _extract_job_payload(
    source_obj: Any,
    active_profile: MachineProfile,
    tool_length_mm: float,
) -> tuple[SimulationSource, tuple[SimulationSegment, ...], tuple[DepositStep | None, ...], float]:
    from .source import generated_source

    if hasattr(source_obj, "toolpath") and hasattr(source_obj, "trajectory"):
        tp, traj = source_obj.toolpath, source_obj.trajectory
        segments, deposits = _product_to_segments_and_deposits(tp, traj, active_profile)
        source = generated_source(tp, traj, initial_positions=dict(traj.samples[0].joint_positions))
        return source, segments, deposits, float(getattr(traj, "tool_length_mm", None) or tool_length_mm)
    segments, deposits = _preview_to_segments_and_deposits(source_obj, active_profile)
    if not segments:
        raise ValueError("preview contains no motion segments")
    raw_fp = str(getattr(source_obj, "source_fingerprint", None) or "")
    fp = raw_fp if len(raw_fp) == 64 else hashlib.sha256(str(source_obj).encode()).hexdigest()
    source = SimulationSource("generated_toolpath", fp, "geometry_only", initial_positions=dict(segments[0].start_positions))
    return source, segments, deposits, float(getattr(source_obj, "tool_length_mm", None) or tool_length_mm)


def job_from_preview_or_product(
    source_obj: Any,
    profile: MachineProfile | None = None,
    destination: str | Any = "simulation_job.json",
    *,
    nozzle_profile: Any | None = None,
    tool_length_mm: float = 0.0,
    max_segments: int | None = None,
) -> Any:
    """Build a ``SimulationJobInput`` for ANY workbench product or ``GCodePreview``.

    Supports Planar, Tube, Curve, Freeform, and Rotary workbenches uniformly.
    """
    from ..manufacturing.machine import GENERIC_XYZAC_REFERENCE
    from .illustrative import IllustrativeDimensions, build_illustrative_job

    active_profile = profile or GENERIC_XYZAC_REFERENCE
    if hasattr(source_obj, "toolpath") and hasattr(source_obj, "trajectory") and getattr(source_obj, "generation_context", None) is not None:
        from .tube_bridge import job_from_tube_product

        return job_from_tube_product(source_obj, active_profile, destination, max_segments=max_segments, nozzle_profile=nozzle_profile)
    source, segments, deposits, eff_len = _extract_job_payload(source_obj, active_profile, tool_length_mm)
    if max_segments is not None and len(segments) > max_segments:
        segments, deposits = segments[:max_segments], deposits[:max_segments]
    radius = next((s.diameter_mm / 2 for s in active_profile.build_surfaces if s.shape == "circle" and s.diameter_mm is not None), 75.0)
    dims = IllustrativeDimensions(table_radius_mm=radius, base_width_mm=max(170.0, radius * 2.0 + 20.0), base_depth_mm=max(170.0, radius * 2.0 + 20.0))
    return build_illustrative_job(
        destination, source, segments, profile=active_profile,
        deposit_steps=deposits, dimensions=dims,
        tool_length_mm=eff_len, nozzle_profile=nozzle_profile,
    )
