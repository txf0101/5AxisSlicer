"""Conditional end-face contact for nominal extrusion, never whole-tool exclusion."""

from __future__ import annotations

from typing import Mapping

from .contracts import SceneInstance
from .material import DepositedBead
from .motion import MotionValidator

_ROUND_OFF_MM = 1e-8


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
    if any(j.joint_type == "rotary" and start.get(j.joint_id, 0) != end.get(j.joint_id, 0)
           for j in profile.joints):
        return False
    bottom = (-geometry.dimensions_mm[1] / 2 if geometry.kind == "cylinder"
              else min(vertex[2] for vertex in geometry.vertices_mm))
    tcp = (tool.T_link_from_part.inverse() @ scene.T_tool_from_tcp).translation
    if max(abs(tcp[0]), abs(tcp[1]), abs(tcp[2] - bottom)) > _ROUND_OFF_MM:
        return False
    heights = []
    for q in (start, end):
        fk = validator.pose_cache.fk(q)
        world_from_tool = validator.pose_cache.transform(scene, tool, fk)
        tool_from_link = world_from_tool.inverse() @ fk[bead.link_id]
        if bead.sweep is not None:
            top = tool_from_link.translation[2] + bead.sweep.support_bound(
                tool_from_link.rotation[2], bead.u_start, bead.u_end) + bead.curve_error_mm
        else:
            local = tool_from_link @ bead.T_link_from_bead()
            half = tuple(value / 2 for value in bead.collision_geometry().dimensions_mm)
            top = local.translation[2] + sum(abs(local.matrix[2][i]) * half[i] for i in range(3))
        heights.append(top - bottom)
    # With all rotary axes fixed, support height is affine in the commanded
    # translations. Endpoint equality proves nominal tangency throughout the
    # interval: no bead point can enter the cylindrical side or upper body.
    # The caller retains the bead-proxy uncertainty as an explicit unknown.
    return _permitted_heights(heights, event_type)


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


def _permitted_heights(heights: list[float], event_type: str) -> bool:
    if event_type == "extrude":
        return all(abs(height) <= _ROUND_OFF_MM for height in heights)
    # A linear departure/approach can touch at one endpoint only. A coplanar
    # travel or an endpoint that enters the material is never exempted.
    return (max(heights) <= _ROUND_OFF_MM
            and any(abs(height) <= _ROUND_OFF_MM for height in heights)
            and min(heights) < -_ROUND_OFF_MM)
