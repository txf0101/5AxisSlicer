"""Universal fast pre-slice self-check for all models and all 5 workbenches.

全模型通用的切片前快速自检（<50 ms，拦截所有可预知问题，不等算完才报错）：
1. 模型与实体完整性检查；
2. 硬件（机床/喷嘴/耗材）与工艺参数物理合理性检查（层高/线宽与喷嘴口径比例）；
3. 坐标系就绪与真实机床包络（X/Y/Z 行程、热床下方穿透、转台径向越界）检查；
4. 全部 5 个工作台（Planar / Tube / Curve / Freeform / Rotary）必选几何绑定检查。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from ..manufacturing.preset_catalog import machine_summary_tuple
from .setup_initializer import real_setup_flags


@dataclass(frozen=True)
class PreflightResult:
    """Result of the fast pre-slice self-check."""

    ok: bool
    summary: str
    detail: str = ""


def _transform_corners_to_build_cs(model: Any, tube_ctrl: Any) -> list[tuple[float, float, float]]:
    bb = getattr(model, "bounds", None)
    if bb is None:
        return []
    lo, hi = bb.minimum, bb.maximum
    corners = [
        (float(x), float(y), float(z))
        for x in (lo[0], hi[0])
        for y in (lo[1], hi[1])
        for z in (lo[2], hi[2])
    ]
    tf = None
    setup = getattr(tube_ctrl, "setup", None)
    if setup is not None:
        bcs = getattr(setup, "build_coordinate_system", None)
        adj = getattr(setup, "placement_adjustment", None)
        if bcs is not None and getattr(bcs, "is_valid", False):
            tf = bcs.T_target_from_source
            if adj is not None:
                tf = adj.to_transform() @ tf
    if tf is None:
        return corners
    out: list[tuple[float, float, float]] = []
    for c in corners:
        p = tf.transform_point(c)
        out.append((float(p[0]), float(p[1]), float(p[2])))
    return out


def _resolve_active_machine(tube_ctrl: Any) -> Any | None:
    if tube_ctrl is None or not hasattr(tube_ctrl, "machine_profile"):
        return None
    try:
        return tube_ctrl.machine_profile()
    except ValueError:
        return None


def _check_travel_bounds(
    spans: tuple[float, float, float],
    max_r: float,
    machine: Any,
    is_en: bool,
) -> PreflightResult | None:
    sx, sy, sz = spans
    arch, tx, ty, tz, diam, _tlo, _thi, _vel = machine_summary_tuple(machine)
    reach_lim = max(tx, ty) if arch == "robotic_arm_6axis" else max(tx, diam) * 0.5
    over_xyz = sx > tx + 0.5 or sy > ty + 0.5 or sz > tz + 0.5
    over_r = max_r > reach_lim + 0.5 and max_r > diam * 0.5 + 0.5
    if not (over_xyz or over_r):
        return None
    return PreflightResult(
        False,
        f"Part envelope ({sx:.1f}×{sy:.1f}×{sz:.1f} mm, R={max_r:.1f} mm) exceeds machine travel ({tx:.0f}×{ty:.0f}×{tz:.0f} mm, Ø{diam:.0f} mm)"
        if is_en
        else f"零件包络（{sx:.1f}×{sy:.1f}×{sz:.1f} mm，R={max_r:.1f} mm）超出当前机型行程（{tx:.0f}×{ty:.0f}×{tz:.0f} mm，Ø{diam:.0f} mm）",
        "Select a larger machine in Step 2, adjust placement in Step 3, or scale the part."
        if is_en
        else "请在【2. 硬件与耗材】切换更大行程机型，或在【3. 坐标系装夹】居中/缩放模型。",
    )


def _check_machine_envelope(
    model: Any,
    tube_ctrl: Any,
    is_en: bool,
) -> PreflightResult | None:
    pts = _transform_corners_to_build_cs(model, tube_ctrl)
    if not pts:
        return None
    xs, ys, zs = [p[0] for p in pts], [p[1] for p in pts], [p[2] for p in pts]
    spans = (max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))
    if max(spans) < 0.5:
        return PreflightResult(
            False,
            f"Model size too small ({spans[0]:.2f}×{spans[1]:.2f}×{spans[2]:.2f} mm); check CAD units"
            if is_en
            else f"模型尺寸过小 ({spans[0]:.2f}×{spans[1]:.2f}×{spans[2]:.2f} mm)，疑似单位导入错误",
            "Verify that the CAD model was exported in millimeters (mm)."
            if is_en
            else "请检查 CAD 导出单位是否为毫米 (mm)。",
        )
    if min(zs) < -0.05:
        return PreflightResult(
            False,
            f"Part extends below build plate (Z min = {min(zs):.2f} mm)"
            if is_en
            else f"零件底面穿透热床下方（Z min = {min(zs):.2f} mm）",
            "Open [3. Coordinates] and click [Drop to Bed Z=0]."
            if is_en
            else "请在【3. 坐标系装夹】点击【贴平热床 Z=0】。",
        )
    machine = _resolve_active_machine(tube_ctrl)
    if machine is None:
        return None
    max_r = max(math.hypot(x, y) for x, y, _z in pts)
    return _check_travel_bounds(spans, max_r, machine, is_en)


def _check_craft_limits(window: Any, wb_key: str, tube_ctrl: Any, is_en: bool) -> PreflightResult | None:
    nozzle = tube_ctrl.nozzle_profile() if tube_ctrl is not None and hasattr(tube_ctrl, "nozzle_profile") else None
    orifice = float(getattr(nozzle, "orifice_diameter_mm", 0.4) or 0.4)
    page = getattr(window, f"{wb_key}_page", None)
    craft = getattr(page, "craft_panel", None)
    if craft is None:
        return None
    lh, bw = float(craft.layer_h_spin.value()), float(craft.bead_w_spin.value())
    if lh > orifice * 0.85:
        return PreflightResult(
            False,
            f"Layer height ({lh:.2f} mm) exceeds limit for {orifice:.2f} mm nozzle"
            if is_en
            else f"层高 ({lh:.2f} mm) 超过 {orifice:.2f} mm 喷嘴上限",
            f"Set layer height below {orifice * 0.75:.2f} mm in [② Print Process → Quality]."
            if is_en
            else f"请在左侧【② 打印工艺 → 质量】将层高调至 {orifice * 0.75:.2f} mm 以下。",
        )
    if bw < orifice * 0.4 or bw > orifice * 2.5:
        return PreflightResult(
            False,
            f"Line width ({bw:.2f} mm) does not match {orifice:.2f} mm nozzle"
            if is_en
            else f"挤出线宽 ({bw:.2f} mm) 与 {orifice:.2f} mm 喷嘴不匹配",
            f"Set line width within {orifice:.2f}–{orifice * 1.2:.2f} mm in [② Print Process → Quality]."
            if is_en
            else f"请在左侧【② 打印工艺 → 质量】将线宽设为 {orifice:.2f} ~ {orifice * 1.2:.2f} mm。",
        )
    return None


def run_pre_slice_preflight(window: Any, wb_key: str) -> PreflightResult:
    """Run universal fast sanity checks before starting heavy slicing."""
    from ..i18n_catalog import is_zh_locale

    is_en = not is_zh_locale(getattr(window, "language", "en"))
    model = getattr(window, "model", None)
    if model is None or not getattr(model, "bodies", ()):
        return PreflightResult(
            False,
            "No valid 3D model loaded" if is_en else "尚未导入有效的 3D 模型",
            "Go back to [1. Import Model] and load a STEP/STL model."
            if is_en
            else "请先回到【1. 导入模型】导入 STEP/STL 模型。",
        )
    part_ok, hw_ok, cs_ok = real_setup_flags(window)
    if not part_ok:
        return PreflightResult(
            False,
            "Part solid not confirmed" if is_en else "打印实体未确认",
            "Go back to [1. Import Model] and reload the model to confirm part bodies."
            if is_en
            else "请回到【1. 导入模型】重新载入模型以自动确认打印实体。",
        )
    if not hw_ok:
        return PreflightResult(
            False,
            "Hardware setup (Machine / Nozzle / Material) not ready"
            if is_en
            else "硬件参数（机床 / 喷嘴 / 耗材）未就绪",
            "Open [2. Hardware & Material], confirm machine, nozzle length and filament, then apply."
            if is_en
            else "请切到【2. 硬件与耗材】确认机型、喷嘴伸出长度与耗材后点应用。",
        )
    if not cs_ok:
        return PreflightResult(
            False,
            "Coordinate system or rotary placement not ready"
            if is_en
            else "坐标系或转台装夹未就绪",
            "Open [3. Coordinates] and click [Apply Coordinates]."
            if is_en
            else "请切到【3. 坐标系装夹】点【应用坐标系与装夹设置】。",
        )
    tube_ctrl = getattr(getattr(window, "tube_page", None), "controller", None)
    for err in (
        _check_craft_limits(window, wb_key, tube_ctrl, is_en),
        _check_machine_envelope(model, tube_ctrl, is_en),
        _check_workbench_geometry(wb_key, model, getattr(window, f"{wb_key}_page", None), is_en),
    ):
        if err is not None:
            return err
    return PreflightResult(True, "Preflight passed" if is_en else "自检通过")


def _check_workbench_geometry(wb_key: str, model: Any, page: Any, is_en: bool) -> PreflightResult | None:
    if page is None:
        return None
    checkers = {
        "planar": _check_planar_geometry,
        "tube": _check_tube_geometry,
        "curve": _check_curve_geometry,
        "freeform": _check_freeform_geometry,
        "rotary": _check_rotary_geometry,
    }
    fn = checkers.get(wb_key)
    return None if fn is None else fn(model, page, is_en)


def _check_planar_geometry(_model: Any, page: Any, is_en: bool) -> PreflightResult | None:
    if hasattr(page, "body_combo") and page.body_combo.count() > 0 and not page.body_combo.currentText().strip():
        return PreflightResult(
            False,
            "No target solid selected in Planar Workbench" if is_en else "平面工作台尚未选定切片实体",
            "Select a solid body in [① Geometry] or run Auto-Detect."
            if is_en
            else "请在左侧【① 几何选区】选择实体或点击自动识别。",
        )
    return None


def _check_tube_geometry(_model: Any, page: Any, is_en: bool) -> PreflightResult | None:
    picker = getattr(page, "tube_picker", None)
    if picker is not None and getattr(picker, "latest_detection", None) is not None:
        det = picker.latest_detection
        if getattr(det, "tube_body_id", None):
            # substrate_body_id is strictly OPTIONAL for single-body tubes.
            return None
    combos = getattr(page, "_operation_geometry_combos", None)
    if isinstance(combos, dict) and "tube_body_id" in combos:
        val = combos["tube_body_id"].currentData()
        if not val:
            return PreflightResult(
                False,
                "No tube body selected in Tube Workbench" if is_en else "管状工作台尚未选定弯管实体",
                "Select the hollow tube body (substrate is optional) or click Auto-Detect."
                if is_en
                else "请选定弯管主体（底座基体为可选项）或点击自动识别。",
            )
    return None


def _check_curve_geometry(_model: Any, page: Any, is_en: bool) -> PreflightResult | None:
    edges_txt = page.edge_ids_edit.text().strip() if hasattr(page, "edge_ids_edit") else ""
    if edges_txt:
        return None
    return PreflightResult(
        False,
        "No guiding edges selected in Curve Workbench" if is_en else "曲线工作台尚未选定打印边线",
        "Select model edges in [① Geometry] or run Auto-Detect before slicing."
        if is_en
        else "请在左侧【① 几何选区】点选 3D 模型的边线并填入“有向边链”后再切片。",
    )


def _has_solid_binding(page: Any) -> bool:
    if hasattr(page, "solid_geometry_edit") and page.solid_geometry_edit.text().strip():
        return True
    picker = getattr(page, "hub_blades_picker", None)
    return picker is not None and bool(str(getattr(picker, "latest_json", "")))


def _has_guide_binding(page: Any) -> bool:
    has_edges = hasattr(page, "edge_ids_edit") and bool(page.edge_ids_edit.text().strip())
    has_face = hasattr(page, "normal_face_edit") and bool(page.normal_face_edit.text().strip())
    return has_edges or has_face


def _check_freeform_geometry(_model: Any, page: Any, is_en: bool) -> PreflightResult | None:
    op_type = str(page.operation_type_combo.currentData() or "") if hasattr(page, "operation_type_combo") else ""
    if op_type in {"radial_solid_fill", "spherical_solid_fill", "surface_solid_fill"}:
        if _has_solid_binding(page):
            return None
        return PreflightResult(
            False,
            f"Solid geometry binding missing for [{op_type}]"
            if is_en
            else f"自由曲面实体模式 [{op_type}] 尚未绑定打印几何",
            "Run Auto-Detect or populate the solid geometry binding JSON before slicing."
            if is_en
            else "请点击自动识别或填写实体几何绑定 JSON 后再切片。",
        )
    if op_type in {"freeform_surface", "freeform_thin_wall"} and not _has_guide_binding(page):
        return PreflightResult(
            False,
            "No guide edge or reference face selected in Freeform Workbench"
            if is_en
            else "自由曲面工作台尚未选定引导边线或参考法向面",
            "Select a guiding edge chain or reference face in [① Geometry]."
            if is_en
            else "请在左侧【① 几何选区】选定引导边线或参考法向面。",
        )
    return None


def _check_rotary_geometry(_model: Any, page: Any, is_en: bool) -> PreflightResult | None:
    picker = getattr(page, "rotary_picker", None)
    if picker is not None and getattr(picker, "latest_detection", None) is not None:
        return None
    if hasattr(page, "axis_edge_edit") and page.axis_edge_edit.text().strip():
        return None
    if hasattr(page, "axis_direction_edit"):
        raw = page.axis_direction_edit.text().strip()
        try:
            parts = [float(p) for p in raw.split(",")]
            if len(parts) == 3 and math.sqrt(sum(v * v for v in parts)) > 1e-6:
                return None
        except ValueError:
            pass
        return PreflightResult(
            False,
            "Rotary axis is not defined or has zero length"
            if is_en
            else "回转工作台尚未定义有效的回转轴方向",
            "Pick an axis edge/cylinder or enter a non-zero axis vector in [① Geometry]."
            if is_en
            else "请在左侧【① 几何选区】点选回转轴边/圆柱面或输入非零轴向量。",
        )
    return None


__all__ = ["PreflightResult", "run_pre_slice_preflight"]
