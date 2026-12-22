"""Merge independently generated operations with explicit safe transitions."""

from __future__ import annotations

from dataclasses import replace
import math

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathEvent, ToolpathPoint


def _is_identity_transform(transform: RigidTransform) -> bool:
    m = transform.matrix
    return (
        abs(m[0][0] - 1.0) <= 1.0e-12
        and abs(m[1][1] - 1.0) <= 1.0e-12
        and abs(m[2][2] - 1.0) <= 1.0e-12
        and abs(m[0][1]) <= 1.0e-12
        and abs(m[0][2]) <= 1.0e-12
        and abs(m[0][3]) <= 1.0e-12
        and abs(m[1][0]) <= 1.0e-12
        and abs(m[1][2]) <= 1.0e-12
        and abs(m[1][3]) <= 1.0e-12
        and abs(m[2][0]) <= 1.0e-12
        and abs(m[2][1]) <= 1.0e-12
        and abs(m[2][3]) <= 1.0e-12
    )


def transform_toolpath(
    toolpath: GeneratedToolpath,
    transform: RigidTransform,
    *,
    coordinate_frame: str = "workpiece_build",
) -> GeneratedToolpath:
    """Map a complete toolpath between rigid coordinate frames.

    Positions include translation. Tangents, nozzle axes and surface normals
    use only the rotation. Event sequence indices remain unchanged.
    """

    if not isinstance(toolpath, GeneratedToolpath):
        raise TypeError("toolpath must be a GeneratedToolpath")
    if not isinstance(transform, RigidTransform):
        raise TypeError("transform must be a RigidTransform")
    frame = str(coordinate_frame).strip()
    if _is_identity_transform(transform):
        if toolpath.coordinate_frame == frame:
            return toolpath
        return replace(toolpath, coordinate_frame=frame)
    m = transform.matrix
    r00, r01, r02, t0 = m[0]
    r10, r11, r12, t1 = m[1]
    r20, r21, r22, t2 = m[2]
    transformed_points = []
    for point in toolpath.points:
        px, py, pz = point.position
        tx, ty, tz = point.tangent
        nx, ny, nz = point.nozzle_axis
        sn = point.surface_normal
        transformed_points.append(
            point.with_transformed_geometry(
                position=(
                    r00 * px + r01 * py + r02 * pz + t0,
                    r10 * px + r11 * py + r12 * pz + t1,
                    r20 * px + r21 * py + r22 * pz + t2,
                ),
                tangent=(
                    r00 * tx + r01 * ty + r02 * tz,
                    r10 * tx + r11 * ty + r12 * tz,
                    r20 * tx + r21 * ty + r22 * tz,
                ),
                nozzle_axis=(
                    r00 * nx + r01 * ny + r02 * nz,
                    r10 * nx + r11 * ny + r12 * nz,
                    r20 * nx + r21 * ny + r22 * nz,
                ),
                surface_normal=(
                    None
                    if sn is None
                    else (
                        r00 * sn[0] + r01 * sn[1] + r02 * sn[2],
                        r10 * sn[0] + r11 * sn[1] + r12 * sn[2],
                        r20 * sn[0] + r21 * sn[1] + r22 * sn[2],
                    )
                ),
            )
        )
    return replace(
        toolpath,
        coordinate_frame=frame,
        points=tuple(transformed_points),
    )


def merge_toolpath_sequence(
    operation_id: str,
    toolpaths: tuple[GeneratedToolpath, ...],
    *,
    safe_clearance_mm: float,
    travel_feedrate_mm_min: float,
    retract_length_mm: float,
) -> GeneratedToolpath:
    """Merge operations without inventing deposition across operation boundaries."""

    operation_id = str(operation_id).strip()
    if not operation_id:
        raise ValueError("operation_id must not be empty")
    if not toolpaths or any(not path.points for path in toolpaths):
        raise ValueError("toolpaths must be non-empty and contain points")
    if len({path.operation_id for path in toolpaths}) != len(toolpaths):
        raise ValueError("source operation identifiers must be unique")
    frames = {path.coordinate_frame for path in toolpaths}
    if len(frames) != 1:
        raise ValueError("source toolpaths must use one coordinate frame")
    for name, value in (
        ("safe_clearance_mm", safe_clearance_mm),
        ("travel_feedrate_mm_min", travel_feedrate_mm_min),
        ("retract_length_mm", retract_length_mm),
    ):
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")

    points: list[ToolpathPoint] = []
    events: list[ToolpathEvent] = []
    for operation_index, source in enumerate(toolpaths, 1):
        if points:
            _append_transition(
                operation_id,
                operation_index,
                points,
                events,
                source.points[0],
                safe_clearance_mm,
                travel_feedrate_mm_min,
                retract_length_mm,
            )
        start = len(points)
        prefix = f"op{operation_index:02d}"
        points.extend(
            point.with_rebound_ids(
                point_id=f"{prefix}-{point.point_id}",
                operation_id=operation_id,
                stage_id=f"{prefix}-{point.stage_id}",
            )
            for point in source.points
        )
        for event in source.events:
            context = dict(event.context)
            context["sequence_index"] = start + int(context.get("sequence_index", 0))
            events.append(
                replace(
                    event,
                    event_id=f"{prefix}-{event.event_id}",
                    operation_id=operation_id,
                    stage_id=f"{prefix}-{event.stage_id}",
                    context=context,
                )
            )
    return GeneratedToolpath(
        f"{operation_id}-sequence-v1",
        operation_id,
        coordinate_frame=toolpaths[0].coordinate_frame,
        points=tuple(points),
        events=tuple(events),
    )


def _append_transition(
    operation_id,
    operation_index,
    points,
    events,
    target,
    clearance,
    travel_feed,
    retract_length,
):
    start = len(points)
    previous = points[-1]
    for label, point in (("depart", previous), ("travel", target)):
        position = tuple(
            coordinate - axis * clearance
            for coordinate, axis in zip(point.position, point.nozzle_axis, strict=True)
        )
        points.append(
            replace(
                point,
                point_id=f"transition-{operation_index:02d}-{label}",
                operation_id=operation_id,
                stage_id="operation-transition",
                position=position,
                point_type=label,
                extrusion_role="none",
                bead_width_mm=None,
                layer_height_mm=None,
                material_volume_mm3=0.0,
                feedrate_mm_min=travel_feed,
                material_id=None,
                channel_id=None,
                issue_ids=(),
            )
        )
    for event_index, (kind, sequence_index) in enumerate(
        (
            ("retract", start),
            ("safe_depart", start + 1),
            ("operation_change", start + 1),
            ("safe_approach", start + 2),
        ),
        1,
    ):
        context = {"sequence_index": sequence_index}
        if kind == "retract":
            context["extrusion_length_mm"] = -retract_length
        events.append(
            ToolpathEvent(
                f"transition-{operation_index:02d}-{event_index:02d}-{kind}",
                kind,
                operation_id,
                "operation-transition",
                target.layer_id,
                target.region_id,
                context=context,
            )
        )


__all__ = ["merge_toolpath_sequence", "transform_toolpath"]
