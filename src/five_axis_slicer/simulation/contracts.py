"""Versioned, UI-independent inputs and result semantics for machine simulation.

Positions are millimetres, angles radians, and transforms use column vectors.
An absent qualification is represented explicitly; it is never inferred from
an estimated trajectory timestamp or a zero collision count.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..manufacturing.coordinates import Matrix4, RigidTransform

_ROLES = frozenset({"machine", "tool", "workpiece", "stock", "fixture"})
_SOURCE_KINDS = frozenset({"generated_toolpath", "imported_nc"})
_TIME_GRADES = frozenset({"geometry_only", "nominal", "controller_verified"})
_OUTCOMES = frozenset({"passed", "collision", "clearance_violation",
                       "incomplete", "indeterminate"})
_JOBS = frozenset({"ready", "warning", "error", "stale", "cancelled"})
_EVENT_KINDS = frozenset(
    {"collision", "clearance", "axis_limit", "singularity", "dynamic_limit", "input_missing"}
)


def _digest(value: Mapping[str, Any]) -> str:
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _sha256(value: str, field_name: str) -> None:
    if len(value) != 64 or any(char not in "0123456789abcdef" for char in value.lower()):
        raise ValueError(f"{field_name} must be a SHA-256 hex digest")


@dataclass(frozen=True, slots=True)
class SceneAsset:
    asset_id: str
    path: str
    sha256: str
    format: str
    unit: str
    purpose: str
    approximation_mm: float | None = None
    source_unit: str = "mm"
    source_scale_to_mm: float = 1.0

    def __post_init__(self) -> None:
        if not self.asset_id or not self.path:
            raise ValueError("asset id and path are required")
        _sha256(self.sha256, "asset sha256")
        if self.format not in {"step", "stl"} or self.unit != "mm":
            raise ValueError("asset format must be STEP/STL and normalized unit mm")
        if self.purpose not in {"visual", "collision"}:
            raise ValueError("asset purpose must be visual or collision")
        if self.source_unit not in {"mm", "inch"} or self.source_scale_to_mm != (
            1.0 if self.source_unit == "mm" else 25.4
        ):
            raise ValueError("source unit and mm conversion disagree")
        if self.approximation_mm is not None and (
            not math.isfinite(self.approximation_mm) or self.approximation_mm < 0
        ):
            raise ValueError("approximation_mm must be finite and non-negative")

    def to_json(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SceneAsset:
        return cls(**data)


@dataclass(frozen=True, slots=True)
class SceneInstance:
    instance_id: str
    name: str
    role: str
    link_id: str
    visual_asset_id: str
    collision_asset_id: str | None
    source_selector: str
    T_link_from_part: RigidTransform
    placement_status: str = "unassigned"
    cad_occurrence_matrix: Matrix4 | None = None

    def __post_init__(self) -> None:
        if not all((self.instance_id, self.name, self.link_id, self.visual_asset_id)):
            raise ValueError("instance id, name, link and visual asset are required")
        if self.role not in _ROLES:
            raise ValueError(f"unsupported role: {self.role}")
        if self.placement_status not in {
            "calibrated", "bound_nominal", "bound_visual", "baked_source", "unassigned"
        }:
            raise ValueError("invalid placement status")
        if self.T_link_from_part.source_frame != self.instance_id:
            raise ValueError("instance transform source must match instance id")
        if self.T_link_from_part.target_frame != self.link_id:
            raise ValueError("instance transform target must match link id")
        if self.cad_occurrence_matrix is not None:
            RigidTransform(self.cad_occurrence_matrix)

    def to_json(self) -> dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "name": self.name,
            "role": self.role,
            "link_id": self.link_id,
            "visual_asset_id": self.visual_asset_id,
            "collision_asset_id": self.collision_asset_id,
            "source_selector": self.source_selector,
            "T_link_from_part": self.T_link_from_part.to_json(),
            "placement_status": self.placement_status,
            "cad_occurrence_matrix": (
                None
                if self.cad_occurrence_matrix is None
                else [list(row) for row in self.cad_occurrence_matrix]
            ),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SceneInstance:
        return cls(
            **{
                key: data[key]
                for key in (
                    "instance_id",
                    "name",
                    "role",
                    "link_id",
                    "visual_asset_id",
                    "collision_asset_id",
                    "source_selector",
                    "placement_status",
                )
            },
            T_link_from_part=RigidTransform.from_json(dict(data["T_link_from_part"])),
            cad_occurrence_matrix=(
                None
                if data.get("cad_occurrence_matrix") is None
                else RigidTransform(data["cad_occurrence_matrix"]).matrix
            ),
        )


@dataclass(frozen=True, slots=True)
class ContactRule:
    first_instance_id: str
    second_instance_id: str
    minimum_clearance_mm: float
    allowed: bool = False
    reason: str = ""
    event_type: str | None = None
    local_region_id: str | None = None

    def __post_init__(self) -> None:
        if not self.first_instance_id or not self.second_instance_id:
            raise ValueError("contact pair must have two instance ids")
        if self.first_instance_id == self.second_instance_id:
            raise ValueError("contact pair cannot contain the same instance twice")
        if not math.isfinite(self.minimum_clearance_mm) or self.minimum_clearance_mm < 0:
            raise ValueError("minimum clearance must be finite and non-negative")
        if self.allowed and not all((self.reason, self.event_type, self.local_region_id)):
            raise ValueError("allowed contact requires reason, event and local region")

    def to_json(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ContactRule:
        return cls(**data)


@dataclass(frozen=True, slots=True)
class SimulationScene:
    scene_id: str
    machine_profile_id: str
    assets: tuple[SceneAsset, ...]
    instances: tuple[SceneInstance, ...]
    contact_rules: tuple[ContactRule, ...] = ()
    T_tool_from_tcp: RigidTransform | None = None
    tcp_basis: str = "default_unmeasured"
    reference_positions: Mapping[str, float] = field(default_factory=dict)
    T_machine_from_source: RigidTransform | None = None
    setup_basis: str = "unbound"
    schema_version: int = 1

    def __post_init__(self) -> None:
        if self.schema_version != 1 or not self.scene_id or not self.machine_profile_id:
            raise ValueError("unsupported or incomplete simulation scene")
        _validate_scene_references(self)
        if self.tcp_basis not in {"default_unmeasured", "visually_set", "measured"}:
            raise ValueError("unsupported TCP basis")
        if self.T_tool_from_tcp is None and self.tcp_basis != "default_unmeasured":
            raise ValueError("explicit TCP basis requires a transform")
        if self.T_tool_from_tcp is not None and self.T_tool_from_tcp.source_frame != "tcp":
            raise ValueError("TCP transform source frame must be tcp")
        _validate_scene_setup(self)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "scene_id": self.scene_id,
            "machine_profile_id": self.machine_profile_id,
            "assets": [item.to_json() for item in self.assets],
            "instances": [item.to_json() for item in self.instances],
            "contact_rules": [item.to_json() for item in self.contact_rules],
            "T_tool_from_tcp": (
                self.T_tool_from_tcp.to_json() if self.T_tool_from_tcp is not None else None
            ),
            "tcp_basis": self.tcp_basis,
            "reference_positions": dict(self.reference_positions),
            "T_machine_from_source": (
                self.T_machine_from_source.to_json()
                if self.T_machine_from_source is not None else None
            ),
            "setup_basis": self.setup_basis,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SimulationScene:
        return cls(
            scene_id=str(data["scene_id"]),
            machine_profile_id=str(data["machine_profile_id"]),
            assets=tuple(SceneAsset.from_json(item) for item in data["assets"]),
            instances=tuple(SceneInstance.from_json(item) for item in data["instances"]),
            contact_rules=tuple(
                ContactRule.from_json(item) for item in data.get("contact_rules", ())
            ),
            T_tool_from_tcp=(
                None
                if data.get("T_tool_from_tcp") is None
                else RigidTransform.from_json(dict(data["T_tool_from_tcp"]))
            ),
            tcp_basis=str(data.get("tcp_basis", "default_unmeasured")),
            reference_positions=dict(data.get("reference_positions", {})),
            T_machine_from_source=(
                None if data.get("T_machine_from_source") is None
                else RigidTransform.from_json(dict(data["T_machine_from_source"]))
            ),
            setup_basis=str(data.get("setup_basis", "unbound")),
            schema_version=int(data["schema_version"]),
        )

    @property
    def fingerprint(self) -> str:
        return _digest(self.to_json())


def _validate_scene_setup(scene: SimulationScene) -> None:
    if scene.setup_basis not in {"unbound", "nominal_unverified", "visually_set", "measured"}:
        raise ValueError("unsupported scene setup basis")
    if any(not math.isfinite(value) for value in scene.reference_positions.values()):
        raise ValueError("reference positions must be finite")
    if scene.setup_basis == "unbound" and (scene.reference_positions or scene.T_machine_from_source):
        raise ValueError("unbound scene cannot declare a reference registration")
    if scene.setup_basis != "unbound" and scene.T_machine_from_source is None:
        raise ValueError("bound scene requires source registration")
    if scene.T_machine_from_source is not None and (
        scene.T_machine_from_source.source_frame != "assembly_source"
        or scene.T_machine_from_source.target_frame != "machine"
    ):
        raise ValueError("source registration must be assembly_source -> machine")


def _validate_scene_references(scene: SimulationScene) -> None:
    assets = {item.asset_id for item in scene.assets}
    instances = {item.instance_id for item in scene.instances}
    if len(assets) != len(scene.assets) or len(instances) != len(scene.instances):
        raise ValueError("duplicate asset or instance id")
    for item in scene.instances:
        if item.visual_asset_id not in assets or (
            item.collision_asset_id is not None and item.collision_asset_id not in assets
        ):
            raise ValueError(f"instance references missing asset: {item.instance_id}")
    for rule in scene.contact_rules:
        if (rule.first_instance_id not in instances | {"deposited_material"}
                or rule.second_instance_id not in instances | {"deposited_material"}):
            raise ValueError("contact rule references missing instance")


@dataclass(frozen=True, slots=True)
class SourceLocation:
    segment_index: int
    operation_id: str | None = None
    layer_id: str | None = None
    point_id: str | None = None
    event_id: str | None = None
    nc_line: int | None = None

    def __post_init__(self) -> None:
        if self.segment_index < 0 or (self.nc_line is not None and self.nc_line < 1):
            raise ValueError("source location segment/NC line is out of range")

    def to_json(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.__dataclass_fields__}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SourceLocation:
        return cls(**data)


@dataclass(frozen=True, slots=True)
class SimulationSource:
    kind: str
    source_sha256: str
    time_grade: str
    initial_positions: Mapping[str, float] = field(default_factory=dict)
    initial_modal: Mapping[str, str] = field(default_factory=dict)
    controller_id: str | None = None
    macro_version: str | None = None
    unresolved: tuple[str, ...] = ()
    trajectory_sha256: str | None = None
    nc_sha256: str | None = None
    controller_version: str | None = None
    locations: tuple[SourceLocation, ...] = ()

    def __post_init__(self) -> None:
        if self.kind not in _SOURCE_KINDS or self.time_grade not in _TIME_GRADES:
            raise ValueError("unsupported simulation source or time grade")
        _sha256(self.source_sha256, "source sha256")
        for name in ("trajectory_sha256", "nc_sha256"):
            value = getattr(self, name)
            if value is not None:
                _sha256(value, name)
        if any(not math.isfinite(value) for value in self.initial_positions.values()):
            raise ValueError("initial positions must be finite")
        if self.kind == "imported_nc" and not self.initial_modal:
            raise ValueError("imported NC requires explicit initial modal state")
        if self.time_grade == "controller_verified" and (
            not self.controller_id or self.unresolved or not self.macro_version
        ):
            raise ValueError("controller time requires known controller, macros and semantics")

    def to_json(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "source_sha256": self.source_sha256,
            "time_grade": self.time_grade,
            "initial_positions": dict(self.initial_positions),
            "initial_modal": dict(self.initial_modal),
            "controller_id": self.controller_id,
            "macro_version": self.macro_version,
            "unresolved": list(self.unresolved),
            "trajectory_sha256": self.trajectory_sha256,
            "nc_sha256": self.nc_sha256,
            "controller_version": self.controller_version,
            "locations": [item.to_json() for item in self.locations],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SimulationSource:
        return cls(
            kind=str(data["kind"]),
            source_sha256=str(data["source_sha256"]),
            time_grade=str(data["time_grade"]),
            initial_positions=dict(data["initial_positions"]),
            initial_modal=dict(data["initial_modal"]),
            controller_id=data.get("controller_id"),
            macro_version=data.get("macro_version"),
            unresolved=tuple(data.get("unresolved", ())),
            trajectory_sha256=data.get("trajectory_sha256"),
            nc_sha256=data.get("nc_sha256"),
            controller_version=data.get("controller_version"),
            locations=tuple(SourceLocation.from_json(item) for item in data.get("locations", ())),
        )


@dataclass(frozen=True, slots=True)
class SimulationReport:
    job_status: str
    outcome: str
    scene_sha256: str
    source_sha256: str
    checked_intervals: int
    unresolved_intervals: int
    collision_events: int
    ignored_pairs: tuple[str, ...] = ()
    unknown_items: tuple[str, ...] = ()
    checked_pairs: tuple[tuple[str, str], ...] = ()
    events: tuple[SimulationEvent, ...] = ()
    backend_id: str = ""
    tolerance_mm: float | None = None
    coverage_fraction: float | None = None
    clearance_events: int = 0
    material_pairs_checked: int = 0
    material_pairs_pruned: int = 0
    material_unresolved_intervals: int = 0
    material_allowed_contact_intervals: int = 0

    def __post_init__(self) -> None:
        if self.job_status not in _JOBS or self.outcome not in _OUTCOMES:
            raise ValueError("invalid simulation report status")
        _sha256(self.scene_sha256, "scene sha256")
        _sha256(self.source_sha256, "source sha256")
        _validate_report_coverage(self)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "job_status": self.job_status,
            "outcome": self.outcome,
            "scene_sha256": self.scene_sha256,
            "source_sha256": self.source_sha256,
            "checked_intervals": self.checked_intervals,
            "unresolved_intervals": self.unresolved_intervals,
            "collision_events": self.collision_events,
            "ignored_pairs": list(self.ignored_pairs),
            "unknown_items": list(self.unknown_items),
            "checked_pairs": [list(pair) for pair in self.checked_pairs],
            "events": [event.to_json() for event in self.events],
            "backend_id": self.backend_id,
            "tolerance_mm": self.tolerance_mm,
            "coverage_fraction": self.coverage_fraction,
            "clearance_events": self.clearance_events,
            "material_pairs_checked": self.material_pairs_checked,
            "material_pairs_pruned": self.material_pairs_pruned,
            "material_unresolved_intervals": self.material_unresolved_intervals,
            "material_allowed_contact_intervals": self.material_allowed_contact_intervals,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SimulationReport:
        if data.get("schema_version") != 1:
            raise ValueError("unsupported simulation report schema")
        return cls(
            job_status=str(data["job_status"]),
            outcome=str(data["outcome"]),
            scene_sha256=str(data["scene_sha256"]),
            source_sha256=str(data["source_sha256"]),
            checked_intervals=int(data["checked_intervals"]),
            unresolved_intervals=int(data["unresolved_intervals"]),
            collision_events=int(data["collision_events"]),
            ignored_pairs=tuple(data.get("ignored_pairs", ())),
            unknown_items=tuple(data.get("unknown_items", ())),
            checked_pairs=tuple(tuple(pair) for pair in data.get("checked_pairs", ())),
            events=tuple(SimulationEvent.from_json(event) for event in data.get("events", ())),
            backend_id=str(data.get("backend_id", "")),
            tolerance_mm=data.get("tolerance_mm"),
            coverage_fraction=data.get("coverage_fraction"),
            clearance_events=int(data.get("clearance_events", 0)),
            material_pairs_checked=int(data.get("material_pairs_checked", 0)),
            material_pairs_pruned=int(data.get("material_pairs_pruned", 0)),
            material_unresolved_intervals=int(data.get("material_unresolved_intervals", 0)),
            material_allowed_contact_intervals=int(data.get("material_allowed_contact_intervals", 0)),
        )


def _validate_report_coverage(report: SimulationReport) -> None:
    if min(report.checked_intervals, report.unresolved_intervals,
           report.collision_events, report.clearance_events,
           report.material_pairs_checked, report.material_pairs_pruned,
           report.material_unresolved_intervals, report.material_allowed_contact_intervals) < 0:
        raise ValueError("report counts cannot be negative")
    if report.tolerance_mm is not None and (
        not math.isfinite(report.tolerance_mm) or report.tolerance_mm < 0
    ):
        raise ValueError("tolerance must be finite and non-negative")
    if report.coverage_fraction is not None and not 0 <= report.coverage_fraction <= 1:
        raise ValueError("coverage fraction must be within [0, 1]")
    if (
        report.events
        and sum(event.kind == "collision" for event in report.events) != report.collision_events
    ):
        raise ValueError("collision event count disagrees with event list")
    if report.events and sum(event.kind == "clearance" for event in report.events) != report.clearance_events:
        raise ValueError("clearance event count disagrees with event list")
    if report.outcome == "passed" and _passed_report_is_incomplete(report):
        raise ValueError("incomplete or colliding check cannot pass")


def _passed_report_is_incomplete(report: SimulationReport) -> bool:
    return bool(
        not report.checked_intervals
        or not report.checked_pairs
        or report.collision_events
        or report.clearance_events
        or any(event.kind == "clearance" for event in report.events)
        or report.unresolved_intervals
        or report.material_unresolved_intervals
        or report.unknown_items
        or report.coverage_fraction != 1.0
        or not report.backend_id
    )


@dataclass(frozen=True, slots=True)
class SimulationEvent:
    event_id: str
    kind: str
    first_instance_id: str
    second_instance_id: str | None
    segment_index: int
    u_start: float
    u_end: float
    minimum_clearance_mm: float | None = None
    nc_line: int | None = None
    contact_point_machine_mm: tuple[float, float, float] | None = None
    end_segment_index: int | None = None

    def __post_init__(self) -> None:
        if not self.event_id or not self.first_instance_id or self.kind not in _EVENT_KINDS:
            raise ValueError("incomplete or invalid simulation event")
        _validate_event_interval(self)
        if self.nc_line is not None and self.nc_line < 1:
            raise ValueError("NC line must be one-based")
        if self.minimum_clearance_mm is not None and not math.isfinite(self.minimum_clearance_mm):
            raise ValueError("event clearance must be finite")
        if self.contact_point_machine_mm is not None and (
            len(self.contact_point_machine_mm) != 3
            or any(not math.isfinite(value) for value in self.contact_point_machine_mm)
        ):
            raise ValueError("contact point must be three finite machine coordinates")
        if self.contact_point_machine_mm is not None:
            object.__setattr__(self, "contact_point_machine_mm", tuple(self.contact_point_machine_mm))

    def to_json(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "kind": self.kind,
            "first_instance_id": self.first_instance_id,
            "second_instance_id": self.second_instance_id,
            "segment_index": self.segment_index,
            "u_start": self.u_start,
            "u_end": self.u_end,
            "minimum_clearance_mm": self.minimum_clearance_mm,
            "nc_line": self.nc_line,
            "contact_point_machine_mm": (
                None
                if self.contact_point_machine_mm is None
                else list(self.contact_point_machine_mm)
            ),
            "end_segment_index": self.end_segment_index,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SimulationEvent:
        return cls(**data)


def _validate_event_interval(event: SimulationEvent) -> None:
    last = event.segment_index if event.end_segment_index is None else event.end_segment_index
    if event.segment_index < 0 or last < event.segment_index:
        raise ValueError("invalid event path interval")
    if not (0 <= event.u_start <= 1 and 0 <= event.u_end <= 1):
        raise ValueError("invalid event path interval")
    if last == event.segment_index and event.u_start > event.u_end:
        raise ValueError("invalid event path interval")
