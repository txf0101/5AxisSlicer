"""Universal fast pre-slice self-check for all models and all 5 workbenches.

全模型通用的切片前快速自检（<50 ms，拦截所有可预知问题，不等算完才报错）：
1. 模型与实体完整性检查；
2. 硬件（机床/喷嘴/耗材）与工艺参数物理合理性检查（层高/线宽与喷嘴口径比例）；
3. 坐标系就绪与机床行程包络检查；
4. 当前工作台必选几何（实体/轮毂叶片/边链/回转轴）检查。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .setup_initializer import real_setup_flags


@dataclass(frozen=True)
class PreflightResult:
    """Result of the fast pre-slice self-check."""

    ok: bool
    summary: str
    detail: str = ""


def run_pre_slice_preflight(window: Any, wb_key: str) -> PreflightResult:
    """Run universal fast sanity checks before starting heavy slicing.
    在启动耗时切片前执行通用自检，发现问题立刻给出原因与修复建议。
    """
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

    # 检查工艺参数物理合理性（层高不超过喷嘴口径 85%，线宽在 0.4x~2.5x 口径内）
    tube_ctrl = getattr(getattr(window, "tube_page", None), "controller", None)
    nozzle = tube_ctrl.nozzle_profile() if tube_ctrl is not None and hasattr(tube_ctrl, "nozzle_profile") else None
    orifice = float(getattr(nozzle, "orifice_diameter_mm", 0.4) or 0.4)
    page = getattr(window, f"{wb_key}_page", None)
    craft = getattr(page, "craft_panel", None)
    if craft is not None:
        lh = float(craft.layer_h_spin.value())
        bw = float(craft.bead_w_spin.value())
        if lh > orifice * 0.85:
            return PreflightResult(
                False,
                (
                    f"Layer height ({lh:.2f} mm) exceeds limit for {orifice:.2f} mm nozzle"
                    if is_en
                    else f"层高 ({lh:.2f} mm) 超过 {orifice:.2f} mm 喷嘴上限"
                ),
                (
                    f"Set layer height below {orifice * 0.75:.2f} mm (recommended 0.20 mm) in [② Print Process → Quality]."
                    if is_en
                    else f"请在左侧【② 打印工艺 → 质量】将层高调至 {orifice * 0.75:.2f} mm 以下（推荐 0.20 mm）。"
                ),
            )
        if bw < orifice * 0.4 or bw > orifice * 2.5:
            return PreflightResult(
                False,
                (
                    f"Line width ({bw:.2f} mm) does not match {orifice:.2f} mm nozzle"
                    if is_en
                    else f"挤出线宽 ({bw:.2f} mm) 与 {orifice:.2f} mm 喷嘴不匹配"
                ),
                (
                    f"Set line width within {orifice:.2f}–{orifice * 1.2:.2f} mm in [② Print Process → Quality]."
                    if is_en
                    else f"请在左侧【② 打印工艺 → 质量】将线宽设为 {orifice:.2f} ~ {orifice * 1.2:.2f} mm。"
                ),
            )

    # 检查模型尺寸是否超出五轴机床最大行程（防止第三方单位错误如米当毫米导入）
    bb = getattr(model, "bounds", None)
    if bb is not None:
        sx = bb.maximum[0] - bb.minimum[0]
        sy = bb.maximum[1] - bb.minimum[1]
        sz = bb.maximum[2] - bb.minimum[2]
        if max(sx, sy, sz) < 0.5:
            return PreflightResult(
                False,
                (
                    f"Model size too small ({sx:.2f}×{sy:.2f}×{sz:.2f} mm); check CAD units"
                    if is_en
                    else f"模型尺寸过小 ({sx:.2f}×{sy:.2f}×{sz:.2f} mm)，疑似单位导入错误"
                ),
                "Verify that the CAD model was exported in millimeters (mm)."
                if is_en
                else "请检查 CAD 导出单位是否为毫米 (mm)。",
            )
        if max(sx, sy, sz) > 600.0:
            return PreflightResult(
                False,
                (
                    f"Model size too large ({sx:.1f}×{sy:.1f}×{sz:.1f} mm), exceeding desktop 5-axis travel"
                    if is_en
                    else f"模型尺寸过大 ({sx:.1f}×{sy:.1f}×{sz:.1f} mm)，超出常规五轴桌面行程"
                ),
                "Scale the model or verify CAD export units before slicing."
                if is_en
                else "请先缩放模型或核对 CAD 单位后再切片。",
            )

    geom_err = _check_workbench_geometry(wb_key, model, page, is_en)
    if geom_err is not None:
        return geom_err
    return PreflightResult(True, "Preflight passed" if is_en else "自检通过")


def _check_workbench_geometry(
    wb_key: str,
    model: Any,
    page: Any,
    is_en: bool,
) -> PreflightResult | None:
    if page is None:
        return None
    if wb_key == "curve":
        return _check_curve_geometry(page, is_en)
    if wb_key == "freeform":
        return _check_freeform_geometry(model, page, is_en)
    return None


def _check_curve_geometry(page: Any, is_en: bool) -> PreflightResult | None:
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


def _check_freeform_geometry(model: Any, page: Any, is_en: bool) -> PreflightResult | None:
    op_type = str(page.operation_type_combo.currentData() or "") if hasattr(page, "operation_type_combo") else ""
    if op_type != "radial_solid_fill":
        return None
    if len(getattr(model, "bodies", ())) < 2:
        return PreflightResult(
            False,
            "Hub + Blades requires a multi-body model (>= 2 bodies)"
            if is_en
            else "轮毂+叶片模式需要多实体模型（至少 2 个实体）",
            "Load a multi-body hub+blades model or switch to another Freeform strategy / workbench."
            if is_en
            else "请导入含轮毂与叶片的多实体模型，或切换至其他自由曲面策略/工作台。",
        )
    picker = getattr(page, "hub_blades_picker", None)
    has_json = bool(
        (hasattr(page, "solid_geometry_edit") and page.solid_geometry_edit.text().strip())
        or (picker is not None and str(getattr(picker, "latest_json", "")))
    )
    if has_json:
        return None
    return PreflightResult(
        False,
        "Hub and blades not selected" if is_en else "尚未选定中心轮毂与周围叶片",
        "Click [⚡ Auto-Detect Hub & Blades] or select hub and blade bodies manually."
        if is_en
        else "请先点击左侧【⚡ 自动识别轮毂与叶片】或手动指定轮毂体与叶片体。",
    )


__all__ = ["PreflightResult", "run_pre_slice_preflight"]
