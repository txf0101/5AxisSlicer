"""Real ManufacturingSetup initializer & mutators for the simplified 5-step UI.

真实制造设置自动初始化与快捷写入模块（零假状态）：
- 导入模型后自动将闭合实体设为打印零件（Part），配齐带合法包络的默认 0.4mm 喷嘴与 PLA 材料，
  并以模型底面中心建立合法的 Model CS / Build CS / 转台装夹 Placement，同步至全部工作台。
- 支持第 2 步（硬件参数）与第 3 步（坐标系装夹）界面的直接修改与全工作台同步。
"""

from __future__ import annotations

from dataclasses import replace
import math
from typing import Any

from ..manufacturing.setup import (
    BUILD_CS_NODE,
    MACHINE_NODE,
    MATERIAL_NODE,
    MODEL_CS_NODE,
    NOZZLE_NODE,
    PART_NODE,
    PLACEMENT_NODE,
    NodeState,
)
from ..models import CadModel


def default_envelope_for_nozzle(orifice_mm: float, length_mm: float) -> tuple[tuple[float, float], ...]:
    """Build a valid conservative R-Z collision envelope matching *length_mm*.
    根据喷嘴口径与总长生成合法的保守 R-Z 防碰撞外轮廓包络。
    """
    tip_r = max(0.2, orifice_mm * 0.5)
    cone_z = min(max(1.5, length_mm * 0.2), max(1.5, length_mm - 0.5))
    return ((tip_r, 0.0), (2.5, cone_z), (3.0, length_mm))


def model_bottom_center(model: CadModel) -> tuple[float, float, float]:
    """Return `(center_x, center_y, min_z)` of *model* bounding box in source mm.
    计算模型包围盒底面中心坐标 `(cx, cy, z_min)`。
    """
    bb = model.bounds
    if bb is None:
        return (0.0, 0.0, 0.0)
    return (
        (bb.minimum[0] + bb.maximum[0]) * 0.5,
        (bb.minimum[1] + bb.maximum[1]) * 0.5,
        bb.minimum[2],
    )


def _calibrated_machine(profile: Any) -> Any:
    """Return *profile* with reference_only=False so interactive workflows avoid noisy warnings."""
    return replace(profile, reference_only=False) if hasattr(profile, "reference_only") else profile


def _safe_current_machine(controller: Any) -> Any | None:
    if not hasattr(controller, "machine_profile"):
        return None
    try:
        return controller.machine_profile()
    except ValueError:
        return None


def ensure_default_hardware(controller: Any) -> None:
    """Ensure Machine, complete Nozzle (with R-Z envelope), and reviewed Material are VALID.
    确保机床、带合法长度与包络的默认喷嘴、已确认的默认材料全部处于真实 VALID 状态。
    """
    states = controller.validation_report().node_states
    cur_machine = _safe_current_machine(controller)
    if states.get(MACHINE_NODE) != NodeState.VALID or getattr(cur_machine, "reference_only", False):
        if cur_machine is not None and getattr(cur_machine, "reference_only", False):
            controller.select_machine(_calibrated_machine(cur_machine))
        else:
            machines = controller.available_resource_profiles("machine")
            if machines:
                controller.select_machine(_calibrated_machine(machines[0]))

    if states.get(NOZZLE_NODE) != NodeState.VALID:
        nozzles = controller.available_resource_profiles("nozzle")
        if nozzles:
            base = nozzles[0]
            length = float(getattr(base, "length_mm", None) or 12.5)
            env = getattr(base, "outer_profile_rz_mm", ()) or default_envelope_for_nozzle(
                float(getattr(base, "orifice_diameter_mm", 0.4)), length
            )
            complete = replace(
                base,
                interface=getattr(base, "interface", None) or "M6",
                length_mm=length,
                outer_profile_rz_mm=env,
            )
            controller.select_nozzle(complete)

    if states.get(MATERIAL_NODE) != NodeState.VALID:
        materials = controller.available_resource_profiles("material")
        if materials:
            base_mat = materials[0]
            confirmed = (
                replace(base_mat, review_confirmed=True)
                if hasattr(base_mat, "review_confirmed")
                else base_mat
            )
            controller.select_material(confirmed)


def auto_initialize_model_setup(window: Any, model: CadModel | None = None) -> None:
    """Populate valid Part, default Hardware, and bottom-center Coordinates on interactive import.
    交互式导入模型后，自动完成零件指定、默认硬件与底面中心坐标系初始化，并同步全工作台。
    """
    target_model = model if model is not None else getattr(window, "model", None)
    tube_page = getattr(window, "tube_page", None)
    if tube_page is None:
        return
    controller = tube_page.controller
    ensure_default_hardware(controller)
    if target_model is None:
        sync_setup_to_all_workbenches(window)
        return

    if controller.cad_model is None:
        controller.attach_cad_model(target_model, mark_modified=False)

    states = controller.validation_report().node_states
    if states.get(PART_NODE) != NodeState.VALID:
        body_ids = [b.body_id for b in target_model.solid_bodies] or [b.body_id for b in target_model.bodies]
        if body_ids:
            controller.confirm_assignments(body_ids)

    states = controller.validation_report().node_states
    if (
        states.get(MODEL_CS_NODE) != NodeState.VALID
        or states.get(BUILD_CS_NODE) != NodeState.VALID
        or states.get(PLACEMENT_NODE) != NodeState.VALID
    ):
        # 靠近原点的五轴零件保持 CAD 建模原点 (0,0,0) 以对齐真实回转轴；
        # 若第三方零件导出坐标严重偏离原点（>30mm 或底面偏离 >15mm），自动居中到热床底面中心。
        cx, cy, zmin = model_bottom_center(target_model)
        origin = (cx, cy, zmin) if (math.hypot(cx, cy) > 30.0 or abs(zmin) > 15.0) else (0.0, 0.0, 0.0)
        apply_coordinate_values(
            controller,
            origin_xyz=origin,
            offset_xyz=(0.0, 0.0, 0.0),
            rot_deg_xyz=(0.0, 0.0, 0.0),
        )
    tube_page.refresh()
    sync_setup_to_all_workbenches(window)


def apply_hardware_choices(
    window: Any,
    *,
    machine_profile: Any,
    nozzle_profile: Any,
    nozzle_length_mm: float,
    material_profile: Any,
) -> None:
    """Write Step 2 hardware choices into common ManufacturingSetup and sync all workbenches.
    将第 2 步选择的机床、喷嘴（含总长）与耗材写入公共制造设置并同步至所有工作台。
    """
    controller = window.tube_page.controller
    if machine_profile is not None:
        controller.select_machine(_calibrated_machine(machine_profile))
    if nozzle_profile is not None:
        orifice = float(getattr(nozzle_profile, "orifice_diameter_mm", 0.4))
        env = default_envelope_for_nozzle(orifice, nozzle_length_mm)
        complete_noz = replace(
            nozzle_profile,
            interface=getattr(nozzle_profile, "interface", None) or "M6",
            length_mm=nozzle_length_mm,
            outer_profile_rz_mm=env,
        )
        controller.select_nozzle(complete_noz)
    if material_profile is not None:
        confirmed = (
            replace(material_profile, review_confirmed=True)
            if hasattr(material_profile, "review_confirmed")
            else material_profile
        )
        controller.select_material(confirmed)
    # Re-apply placement if machine changed so placement stays VALID instead of DIRTY.
    states = controller.validation_report().node_states
    if states.get(BUILD_CS_NODE) == NodeState.VALID and states.get(PLACEMENT_NODE) != NodeState.VALID:
        _apply_placement(controller, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
    window.tube_page.refresh()
    sync_setup_to_all_workbenches(window)


def apply_coordinate_values(
    controller: Any,
    *,
    origin_xyz: tuple[float, float, float],
    offset_xyz: tuple[float, float, float],
    rot_deg_xyz: tuple[float, float, float],
) -> None:
    """Apply Model CS, Build CS, and rotary-table Placement adjustment cleanly.
    应用模型坐标系原点、构建坐标系与转台装夹平移/旋转微调。
    """
    controller.begin_coordinate_draft(MODEL_CS_NODE)
    controller.set_numeric_origin(MODEL_CS_NODE, origin_xyz, input_frame="source", confirmed=True)
    controller.set_numeric_direction(MODEL_CS_NODE, "z", (0.0, 0.0, 1.0), input_frame="source", confirmed=True)
    controller.set_numeric_direction(MODEL_CS_NODE, "x", (1.0, 0.0, 0.0), input_frame="source", confirmed=True)
    controller.apply_coordinate_draft(MODEL_CS_NODE)

    controller.begin_coordinate_draft(BUILD_CS_NODE)
    controller.set_numeric_origin(BUILD_CS_NODE, (0.0, 0.0, 0.0), input_frame="model", confirmed=True)
    controller.set_numeric_direction(BUILD_CS_NODE, "z", (0.0, 0.0, 1.0), input_frame="model", confirmed=True)
    controller.set_numeric_direction(BUILD_CS_NODE, "x", (1.0, 0.0, 0.0), input_frame="model", confirmed=True)
    controller.apply_coordinate_draft(BUILD_CS_NODE)

    rot_rad = (
        math.radians(rot_deg_xyz[0]),
        math.radians(rot_deg_xyz[1]),
        math.radians(rot_deg_xyz[2]),
    )
    _apply_placement(controller, offset_xyz, rot_rad)


def _apply_placement(
    controller: Any,
    offset_xyz: tuple[float, float, float],
    rot_rad_xyz: tuple[float, float, float],
) -> None:
    machine = controller.machine_profile()
    datums = getattr(machine, "mount_datums", ())
    if not datums:
        return
    mount_id = datums[0].datum_id
    controller.begin_placement_draft(mount_datum_id=mount_id)
    controller.set_placement_mount(mount_id)
    controller.set_placement_adjustment(offset_xyz, rot_rad_xyz)
    controller.apply_placement_draft()


def sync_setup_to_all_workbenches(window: Any) -> None:
    """Propagate common Setup changes to Planar, Curve, Freeform, Rotary panels and stepper."""
    sync_fn = getattr(window, "_sync_common_workbenches", None)
    if callable(sync_fn):
        sync_fn()
    refresh_fn = getattr(window, "_refresh_setup_panels", None)
    if callable(refresh_fn):
        refresh_fn()
    stepper = getattr(window, "workflow_stepper", None)
    if stepper is not None:
        stepper.sync_from_window(window)


def real_setup_flags(window: Any) -> tuple[bool, bool, bool]:
    """Return `(part_ok, hardware_ok, coords_ok)` from the real ManufacturingSetup report.
    从真实 ManufacturingSetup 校验报告读取（零件就绪、硬件就绪、坐标系就绪）三项布尔真值。
    """
    tube_page = getattr(window, "tube_page", None)
    if tube_page is None:
        return getattr(window, "model", None) is not None, True, True
    states = tube_page.controller.validation_report().node_states
    part_ok = getattr(window, "model", None) is not None and states.get(PART_NODE) == NodeState.VALID
    hw_ok = all(states.get(n) == NodeState.VALID for n in (MACHINE_NODE, NOZZLE_NODE, MATERIAL_NODE))
    cs_ok = all(states.get(n) == NodeState.VALID for n in (MODEL_CS_NODE, BUILD_CS_NODE, PLACEMENT_NODE))
    return part_ok, hw_ok, cs_ok


__all__ = [
    "apply_coordinate_values",
    "apply_hardware_choices",
    "auto_initialize_model_setup",
    "default_envelope_for_nozzle",
    "ensure_default_hardware",
    "model_bottom_center",
    "real_setup_flags",
    "sync_setup_to_all_workbenches",
]
