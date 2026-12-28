"""Engineering plausibility checks for user-defined 5-axis machine & nozzle dimensions."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class PlausibilityIssue:
    """Single engineering warning raised when custom hardware dimensions look impractical."""

    code: str
    message_zh: str
    message_en: str


def _check_table_and_travels(
    issues: list[PlausibilityIssue],
    architecture: str,
    tx: float,
    ty: float,
    tz: float,
    diam: float,
) -> None:
    xy_min = min(tx, ty)
    ratio = 1.15 if architecture in ("head_table_bc", "robotic_arm_6axis") else 0.90
    if diam > xy_min * ratio:
        issues.append(
            PlausibilityIssue(
                "table_exceeds_xy",
                f"转台直径 Ø{diam:.0f} mm 相对 XY 行程 ({tx:.0f}×{ty:.0f} mm) 过大，喷头覆盖或摇篮摆动易干涉。",
                f"Rotary table Ø{diam:.0f} mm crowds/exceeds XY travel ({tx:.0f}×{ty:.0f} mm).",
            )
        )
    max_d = 1200.0 if architecture == "robotic_arm_6axis" else (450.0 if architecture == "head_table_bc" else 320.0)
    if diam > max_d or diam < 70.0:
        issues.append(
            PlausibilityIssue(
                "table_extreme_size",
                f"转台直径 Ø{diam:.0f} mm 超出常规范围（70–{max_d:.0f} mm），转动惯量或装夹空间异常。",
                f"Table diameter Ø{diam:.0f} mm is outside typical 70–{max_d:.0f} mm range.",
            )
        )
    max_xy = 1400.0 if architecture == "robotic_arm_6axis" else 600.0
    max_y = 420.0 if architecture == "i3_ac" else max_xy
    if tx > max_xy or ty > max_y or tz > max_xy:
        issues.append(
            PlausibilityIssue(
                "travel_extreme_large",
                f"行程 ({tx:.0f}×{ty:.0f}×{tz:.0f} mm) 过大，2020/2040 型材挠度、T8 丝杠鞭振或移床惯量风险较高。",
                f"Travel ({tx:.0f}×{ty:.0f}×{tz:.0f} mm) is very large for 2020/2040 extrusions and T8 screws.",
            )
        )
    if tx < 100.0 or ty < 100.0 or tz < 80.0:
        issues.append(
            PlausibilityIssue(
                "travel_extreme_small",
                f"行程 ({tx:.0f}×{ty:.0f}×{tz:.0f} mm) 过小，难以容纳五轴打印头与转台摆动包络。",
                f"Travel ({tx:.0f}×{ty:.0f}×{tz:.0f} mm) is tight for a 5-axis toolhead and chuck.",
            )
        )


def _check_ratio_limits_speed(
    issues: list[PlausibilityIssue],
    architecture: str,
    tx: float,
    ty: float,
    tz: float,
    tilt_min_deg: float,
    tilt_max_deg: float,
    max_speed_mm_s: float,
    pivot_arm_mm: float | None,
    *,
    skip_tilt_check: bool = False,
) -> None:
    if max(tx, ty, tz) / max(1.0, min(tx, ty, tz)) > 3.5:
        issues.append(
            PlausibilityIssue(
                "extreme_aspect_ratio",
                f"机架长宽比异常（{tx:.0f}×{ty:.0f}×{tz:.0f} mm，最大/最小行程比超过 3.5）。",
                f"Extreme gantry aspect ratio ({tx:.0f}×{ty:.0f}×{tz:.0f} mm, ratio > 3.5).",
            )
        )
    tilt_lim = (
        140.0
        if architecture == "robotic_arm_6axis"
        else (105.0 if architecture == "head_table_bc" else 115.0)
    )
    if not skip_tilt_check and (tilt_min_deg < -tilt_lim or tilt_max_deg > tilt_lim):
        issues.append(
            PlausibilityIssue(
                "tilt_limit_extreme",
                f"倾斜限位 [{tilt_min_deg:.0f}°, {tilt_max_deg:.0f}°] 超过 ±{tilt_lim:.0f}°，易与转台或底座干涉。",
                f"Tilt limits [{tilt_min_deg:.0f}°, {tilt_max_deg:.0f}°] exceed ±{tilt_lim:.0f}°.",
            )
        )
    if max_speed_mm_s > 350.0 or max_speed_mm_s < 15.0:
        issues.append(
            PlausibilityIssue(
                "speed_extreme",
                f"最大速度 {max_speed_mm_s:.0f} mm/s 超出常规五轴范围（15–350 mm/s）。",
                f"Max speed {max_speed_mm_s:.0f} mm/s is outside typical 15–350 mm/s range.",
            )
        )
    if architecture == "head_table_bc" and pivot_arm_mm is not None:
        if pivot_arm_mm > 115.0 or pivot_arm_mm < 22.0:
            issues.append(
                PlausibilityIssue(
                    "pivot_arm_extreme",
                    f"摆头枢轴臂长 {pivot_arm_mm:.1f} mm 超出常规范围（22–115 mm）。",
                    f"Pivot arm {pivot_arm_mm:.1f} mm is outside typical 22–115 mm range.",
                )
            )


def _check_c_rotary_limits(
    issues: list[PlausibilityIssue],
    tilt_min_deg: float,
    tilt_max_deg: float,
    c_min_deg: float | None,
    c_max_deg: float | None,
    c_unlimited: bool,
    *,
    skip_tilt_check: bool = False,
) -> None:
    if not skip_tilt_check and tilt_max_deg <= tilt_min_deg:
        issues.append(
            PlausibilityIssue(
                "tilt_range_invalid",
                f"倾斜限位 [{tilt_min_deg:.0f}°, {tilt_max_deg:.0f}°] 上限必须大于下限。",
                f"Tilt limit max ({tilt_max_deg:.0f}°) must exceed min ({tilt_min_deg:.0f}°).",
            )
        )
    if c_unlimited or c_min_deg is None or c_max_deg is None:
        return
    span = float(c_max_deg) - float(c_min_deg)
    if c_max_deg <= c_min_deg or span < 90.0:
        issues.append(
            PlausibilityIssue(
                "c_range_too_narrow",
                f"C 轴转台行程 [{c_min_deg:.0f}°, {c_max_deg:.0f}°] 过窄（< 90°），无法覆盖常规回转加工角度。",
                f"C-axis range [{c_min_deg:.0f}°, {c_max_deg:.0f}°] is too narrow (< 90°).",
            )
        )
    elif span > 1080.0:
        issues.append(
            PlausibilityIssue(
                "c_cable_twist_extreme",
                f"未配导电滑环时 C 轴总行程 [{c_min_deg:.0f}°, {c_max_deg:.0f}°] 超过 3 圈 (1080°)，热床与电机导线极易缠绕拉断。",
                f"Without a slip ring, C-axis span [{c_min_deg:.0f}°, {c_max_deg:.0f}°] exceeds 3 turns (1080°); heated-bed cables risk twisting/snapping.",
            )
        )


def check_machine_plausibility(
    *,
    architecture: str,
    travel_x_mm: float,
    travel_y_mm: float,
    travel_z_mm: float,
    table_diameter_mm: float,
    tilt_min_deg: float = -90.0,
    tilt_max_deg: float = 90.0,
    c_min_deg: float | None = None,
    c_max_deg: float | None = None,
    c_unlimited: bool = False,
    max_speed_mm_s: float = 180.0,
    pivot_arm_mm: float | None = None,
    skip_tilt_check: bool = False,
) -> tuple[PlausibilityIssue, ...]:
    """Validate 5-axis machine dimensions against practical desktop hardware bounds."""
    issues: list[PlausibilityIssue] = []
    tx, ty, tz = float(travel_x_mm), float(travel_y_mm), float(travel_z_mm)
    diam = float(table_diameter_mm)
    _check_table_and_travels(issues, architecture, tx, ty, tz, diam)
    _check_ratio_limits_speed(
        issues,
        architecture,
        tx,
        ty,
        tz,
        float(tilt_min_deg),
        float(tilt_max_deg),
        float(max_speed_mm_s),
        None if pivot_arm_mm is None else float(pivot_arm_mm),
        skip_tilt_check=skip_tilt_check,
    )
    _check_c_rotary_limits(
        issues,
        float(tilt_min_deg),
        float(tilt_max_deg),
        None if c_min_deg is None else float(c_min_deg),
        None if c_max_deg is None else float(c_max_deg),
        bool(c_unlimited),
        skip_tilt_check=skip_tilt_check,
    )
    return tuple(issues)


def check_nozzle_plausibility(
    *,
    orifice_mm: float,
    length_mm: float,
    tip_radius_mm: float | None = None,
    upper_radius_mm: float = 3.0,
) -> tuple[PlausibilityIssue, ...]:
    """Validate nozzle geometry for thermal viability, stiffness, and 5-axis clearance."""
    issues: list[PlausibilityIssue] = []
    orifice, length = float(orifice_mm), float(length_mm)
    if length > 50.0:
        issues.append(
            PlausibilityIssue(
                "nozzle_too_long",
                f"喷嘴总长 {length:.1f} mm 过长，尖端温降与侧向弯曲风险较高。",
                f"Nozzle length {length:.1f} mm is very long (thermal drop and bending risk).",
            )
        )
    elif length < 7.5:
        issues.append(
            PlausibilityIssue(
                "nozzle_too_short",
                f"喷嘴总长 {length:.1f} mm 过短，五轴倾转时加热块与硅胶套易碰擦工件。",
                f"Nozzle length {length:.1f} mm leaves minimal tilt clearance below heater block.",
            )
        )
    if orifice > 1.4 or orifice < 0.15:
        issues.append(
            PlausibilityIssue(
                "nozzle_orifice_extreme",
                f"喷孔口径 {orifice:.2f} mm 超出常见范围（0.15–1.40 mm）。",
                f"Nozzle orifice {orifice:.2f} mm is outside typical 0.15–1.40 mm range.",
            )
        )
    if (tip_radius_mm is not None and float(tip_radius_mm) < orifice * 0.5 + 0.05) or float(
        upper_radius_mm
    ) > 8.0:
        issues.append(
            PlausibilityIssue(
                "nozzle_wall_thin_or_bulky",
                "喷嘴壁厚过薄或上部外径过大，可能导致加工强度不足或倾转干涉。",
                "Nozzle wall is unusually thin or upper body radius (> 8 mm) is oversized.",
            )
        )
    return tuple(issues)


def format_plausibility_prompt(issues: tuple[PlausibilityIssue, ...], language: str) -> str:
    """Format a localized confirmation message leading with the impractical-size question."""
    from ..i18n_catalog import normalize_language_code, translate_en_text

    code = normalize_language_code(language)
    is_en = code != "zh"
    header = (
        "Are you sure you want to use these dimensions? A machine of this size may be impractical."
        if is_en
        else "确认使用该尺寸吗？该尺寸下的设备或许不切实际。"
    )
    shown = issues[:4]
    bullets = "\n".join(f"• {item.message_en if is_en else item.message_zh}" for item in shown)
    if len(issues) > 4:
        more = (
            f"\n• ...and {len(issues) - 4} more warning(s)."
            if is_en
            else f"\n• ……另有 {len(issues) - 4} 项提醒。"
        )
        bullets += more
    msg = f"{header}\n\n{bullets}"
    return translate_en_text(msg, code) if code not in {"zh", "en"} else msg


__all__ = [
    "PlausibilityIssue",
    "check_machine_plausibility",
    "check_nozzle_plausibility",
    "format_plausibility_prompt",
]
