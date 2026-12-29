"""Conditional end-face contact for nominal extrusion, never whole-tool exclusion."""

from __future__ import annotations

import math
from typing import Mapping

from .contracts import SceneInstance
from .material import DepositedBead
from .motion import MotionValidator

_ROUND_OFF_MM = 1e-8
_CONFORMAL_MAX_ANGLE_RAD = math.radians(35.0)
_CONFORMAL_MAX_ROTARY_SPAN_RAD = math.radians(60.0)


def allows_bottom_contact(validator: MotionValidator, tool: SceneInstance,
                          bead: DepositedBead, start: Mapping[str, float],
                          end: Mapping[str, float], event_type: str) -> bool:
    if validator._invalid_pose:
        return False
    try:
        return _allows_bottom_contact(validator, tool, bead, start, end, event_type)
    except (ValueError, RuntimeError, OverflowError, KeyError):
        # Let the ordinary validator retain the original indeterminate result.
        return False


def _allows_bottom_contact(validator: MotionValidator, tool: SceneInstance,
                           bead: DepositedBead, start: Mapping[str, float],
                           end: Mapping[str, float], event_type: str) -> bool:
    scene, profile = validator.scene, validator.profile
    geometry = validator.geometries.get(tool.instance_id)
    if not _supported_tip(validator, tool, event_type):
        return False
    assert geometry is not None and scene.T_tool_from_tcp is not None
    if not _has_bottom_rule(validator, tool.instance_id, event_type):
        return False
    has_rotary = _has_rotary_motion(profile, start, end)
    if has_rotary and not _conformal_rotary_eligible(bead, profile, start, end, event_type):
        return False
    bottom = (-geometry.dimensions_mm[1] / 2 if geometry.kind == "cylinder"
              else min(vertex[2] for vertex in geometry.vertices_mm))
    tcp = (tool.T_link_from_part.inverse() @ scene.T_tool_from_tcp).translation
    if max(abs(tcp[0]), abs(tcp[1]), abs(tcp[2] - bottom)) > _ROUND_OFF_MM:
        return False
    samples = _sample_poses(start, end) if has_rotary else (start, end)
    heights = [_tip_clearance_height(validator, tool, bead, q, bottom) for q in samples]
    if has_rotary and not _conformal_normals_aligned(validator, tool, bead, samples):
        return False
    # Fixed rotary axes give exact affine endpoint proof; conformal 5-axis
    # extrusion checks start/mid/end tangency and tool-normal alignment.
    return _permitted_heights(heights, event_type, conformal=has_rotary)


def _has_rotary_motion(profile, start: Mapping[str, float], end: Mapping[str, float]) -> bool:
    return any(j.joint_type == "rotary" and start.get(j.joint_id, 0) != end.get(j.joint_id, 0)
               for j in profile.joints)


def _conformal_rotary_eligible(bead: DepositedBead, profile,
                               start: Mapping[str, float], end: Mapping[str, float],
                               event_type: str) -> bool:
    if event_type != "extrude" or bead.normal_link is None:
        return False
    max_span = max(
        (abs(float(end.get(j.joint_id, 0.0)) - float(start.get(j.joint_id, 0.0)))
         for j in profile.joints if j.joint_type == "rotary"),
        default=0.0,
    )
    return max_span <= _CONFORMAL_MAX_ROTARY_SPAN_RAD


def _sample_poses(start: Mapping[str, float], end: Mapping[str, float]) -> tuple[Mapping[str, float], ...]:
    mid = {
        key: 0.5 * (float(start.get(key, 0.0)) + float(end.get(key, 0.0)))
        for key in start.keys() | end.keys()
    }
    return (start, mid, end)


def _tip_clearance_height(validator: MotionValidator, tool: SceneInstance,
                          bead: DepositedBead, q: Mapping[str, float], bottom: float) -> float:
    fk = validator.pose_cache.fk(q)
    world_from_tool = validator.pose_cache.transform(validator.scene, tool, fk)
    tool_from_link = world_from_tool.inverse() @ fk[bead.link_id]
    if bead.sweep is not None:
        top = tool_from_link.translation[2] + bead.sweep.support_bound(
            tool_from_link.rotation[2], bead.u_start, bead.u_end) + bead.curve_error_mm
    else:
        local = tool_from_link @ bead.T_link_from_bead()
        half = tuple(value / 2 for value in bead.collision_geometry().dimensions_mm)
        top = local.translation[2] + sum(abs(local.matrix[2][i]) * half[i] for i in range(3))
    return top - bottom


def _conformal_normals_aligned(validator: MotionValidator, tool: SceneInstance,
                               bead: DepositedBead,
                               samples: tuple[Mapping[str, float], ...]) -> bool:
    assert bead.normal_link is not None
    nx, ny, nz = bead.normal_link
    nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
    if nlen <= 1e-12:
        return False
    un = (nx / nlen, ny / nlen, nz / nlen)
    cos_min = math.cos(_CONFORMAL_MAX_ANGLE_RAD)
    for q in samples:
        fk = validator.pose_cache.fk(q)
        world_from_tool = validator.pose_cache.transform(validator.scene, tool, fk)
        link_from_tool = fk[bead.link_id].inverse() @ world_from_tool
        up = (link_from_tool.rotation[0][2], link_from_tool.rotation[1][2], link_from_tool.rotation[2][2])
        dot = up[0] * un[0] + up[1] * un[1] + up[2] * un[2]
        if dot < cos_min:
            return False
    return True


def _has_bottom_rule(validator: MotionValidator, tool_id: str, event_type: str) -> bool:
    return any(rule.allowed and rule.minimum_clearance_mm == 0
               and {rule.first_instance_id, rule.second_instance_id}
               == {tool_id, "deposited_material"}
               and rule.event_type == event_type
               and rule.local_region_id == f"{tool_id}:bottom_face"
               for rule in validator.scene.contact_rules)


def _supported_tip(validator: MotionValidator, tool: SceneInstance, event_type: str) -> bool:
    scene, profile = validator.scene, validator.profile
    geometry = validator.geometries.get(tool.instance_id)
    supported_shape = geometry is not None and (
        (geometry.kind == "cylinder" and geometry.approximation_mm == 0)
        or (geometry.kind == "mesh" and tool.source_selector.startswith("selected_nozzle:")))
    if (event_type not in {"extrude", "travel"} or not supported_shape
            or geometry is None or not geometry.watertight
            or tool.placement_status in {"unassigned", "baked_source"}
            or tool.link_id != profile.tool_link_id or scene.T_tool_from_tcp is None):
        return False
    return True


def _permitted_heights(heights: list[float], event_type: str, *, conformal: bool = False) -> bool:
    tol = 1e-4 if conformal else _ROUND_OFF_MM
    if event_type == "extrude":
        return all(abs(height) <= tol for height in heights)
    # A linear departure/approach can touch at one endpoint only. A coplanar
    # travel or an endpoint that enters the material is never exempted.
    return (max(heights) <= _ROUND_OFF_MM
            and any(abs(height) <= _ROUND_OFF_MM for height in heights)
            and min(heights) < -_ROUND_OFF_MM)
