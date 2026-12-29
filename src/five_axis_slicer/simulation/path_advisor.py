"""Actionable root-cause diagnosis & adjustment prescriptions for Step 5 simulation."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .quick_sim_engine import QuickSimCancelled, QuickSimReport, SimIssue


@dataclass(frozen=True, slots=True)
class PathPrescription:
    """One root-cause group with concrete parameter, placement, and CAD guidance."""

    category: str  # "ipw_collision" | "table_collision" | "singularity" | "axis_limit" | "robot_workspace"
    severity: str  # "error" | "warning"
    count: int
    headline_zh: str
    headline_en: str
    diagnosis_zh: str
    diagnosis_en: str
    param_fix_zh: str
    param_fix_en: str
    placement_fix_zh: str
    placement_fix_en: str
    model_fix_zh: str
    model_fix_en: str
    recommended_step: int  # 2, 3, or 4
    auto_repair_kind: str | None = None


def _layer_span_text(items: list[SimIssue]) -> str:
    layers = sorted({it.layer for it in items})
    if not layers:
        return "L0"
    if len(layers) == 1:
        return f"L{layers[0]}"
    return f"L{layers[0]}–L{layers[-1]}"


def _nozzle_length_mm(nozzle_profile: Any | None) -> float:
    return float(getattr(nozzle_profile, "length_mm", None) or 12.5)


def _ipw_prescription(
    items: list[SimIssue],
    nozzle_len: float,
    total_count: int,
) -> PathPrescription:
    span = _layer_span_text(items)
    max_tilt = max((abs(it.a_deg) for it in items), default=0.0)
    rec_noz = max(nozzle_len + 5.0, min(40.0, math.ceil(nozzle_len + 6.0)))
    rec_zhop = max(4.0, min(18.0, 5.0 + (2.0 if max_tilt > 25.0 else 0.0)))
    return PathPrescription(
        category="ipw_collision",
        severity="error",
        count=total_count,
        headline_zh=f"喷嘴/热端与已打印层干涉（{total_count} 处，{span}）",
        headline_en=f"Nozzle/Hotend Interferes with Printed Layers ({total_count}, {span})",
        diagnosis_zh=(
            f"{span} 区间最大倾角约 {max_tilt:.1f}°，喷嘴锥体或加热块扫过已沉积料条；"
            "常见于深凹腔、叶片根部密集区或空移抬刀不足。"
        ),
        diagnosis_en=(
            f"Max tilt ~{max_tilt:.1f}° across {span}; nozzle cone or heater block sweeps "
            "printed beads (tight cavity, blade root, or low Z-hop travel)."
        ),
        param_fix_zh=(
            f"① 需先在硬件上更换更长/更细长的实体喷嘴（不能仅改软件参数），更换后再到【2. 硬件与耗材 → 左侧「2. 硬件与耗材参数」→ 喷嘴伸出总长】"
            f"由 {nozzle_len:.1f} mm 同步改为 ≥ {rec_noz:.0f} mm（或点「喷嘴口径」旁【改参数...】按实测外锥尺寸更新）；"
            f"②【4. 切片与参数 → 左侧「② 打印工艺」→「速度」选项卡 → 空移抬刀 Z-hop (mm)】调至 ≥ {rec_zhop:.0f} mm"
            "（回转工作台另可在「① 几何选区」调大「安全连接间隙 (mm)」）。"
        ),
        param_fix_en=(
            f"1) Physically install a longer/slimmer nozzle on the hardware first (do not only edit software values), "
            f"then sync [2. Hardware & Material -> Left \"2. Printer, Nozzle & Material\" -> Nozzle Length] "
            f"from {nozzle_len:.1f} to >= {rec_noz:.0f} mm (or click Customize... next to Nozzle Orifice to enter the measured cone); "
            f"2) [4. Slice & Parameters -> Left \"② Print Process\" -> \"Speed\" tab -> Travel Z-hop (mm)]: "
            f"set >= {rec_zhop:.0f} mm (or raise Safe Transition Clearance in \"① Geometry\" on Rotary)."
        ),
        placement_fix_zh=(
            "【3. 坐标系装夹 → 「3. 坐标系与转台装夹」】：确认「转台装夹偏置 ΔX/ΔY/ΔZ (mm)」居中于转台原点；"
            "若需改变倾角避让，点下方【高级：在 3D 视图中拾取面/边定义坐标轴与查看机床装夹...】重选基准面。"
        ),
        placement_fix_en=(
            "[3. Coordinates -> \"3. Coordinate System & Placement\"]: verify Table Placement Offset ΔX/ΔY/ΔZ is centered; "
            "to tilt the part away from collisions, click Advanced: Pick Faces/Edges in 3D View... below."
        ),
        model_fix_zh="若凹槽或叶片间隙半角 < 喷嘴半锥角（约 32°），即使加长喷嘴仍会干涉，需在 CAD 中加大槽宽/叶距或倒圆角。",
        model_fix_en="If groove/blade channel half-angle < nozzle half-cone (~32°), widen spacing or add fillets in CAD.",
        recommended_step=2,
    )


def _table_prescription(
    items: list[SimIssue],
    nozzle_len: float,
    total_count: int,
) -> PathPrescription:
    span = _layer_span_text(items)
    pen = 2.0
    for it in items:
        m = re.search(r"(\d+\.\d+)\s*mm", it.detail_zh)
        if m:
            pen = max(pen, float(m.group(1)))
    raise_z = math.ceil(pen + 2.5)
    return PathPrescription(
        category="table_collision",
        severity="error",
        count=total_count,
        headline_zh=f"喷嘴/摆头碰撞转台卡盘（{total_count} 处，{span}）",
        headline_en=f"Nozzle-Chuck / Bed Collision ({total_count}, {span})",
        diagnosis_zh=f"最大低于转台面 {pen:.2f} mm（{span}），通常因零件装夹过低或底层大倾角导致喷嘴外缘触盘。",
        diagnosis_en=f"Max penetration {pen:.2f} mm below chuck plane ({span}); part sits too low for steep tilt.",
        param_fix_zh=(
            f"需先在硬件上更换更长的实体喷嘴（不能仅改软件参数），更换后再到【2. 硬件与耗材 → 左侧「2. 硬件与耗材参数」→ 喷嘴伸出总长】"
            f"由 {nozzle_len:.1f} mm 同步改为 ≥ {nozzle_len + 4.0:.0f} mm；或在「五轴机床」旁点【改参数...】核对「A/B 倾斜下限 / 上限」。"
        ),
        param_fix_en=(
            f"Physically swap to a longer nozzle on the hardware first (do not only edit software values), "
            f"then sync [2. Hardware & Material -> Left \"2. Printer, Nozzle & Material\" -> Nozzle Length] "
            f"from {nozzle_len:.1f} to >= {nozzle_len + 4.0:.0f} mm; or click Customize... next to 5-Axis Machine to review Tilt Min/Max (A/B)."
        ),
        placement_fix_zh=(
            f"【3. 坐标系装夹 → 「3. 坐标系与转台装夹」→ 转台装夹偏置 ΔX/ΔY/ΔZ (mm)】将 ΔZ 抬高 +{raise_z} mm"
            "（实际打印须在转台加装对应高度垫块/底座工装）。"
        ),
        placement_fix_en=(
            f"[3. Coordinates -> \"3. Coordinate System & Placement\" -> Table Placement Offset ΔX/ΔY/ΔZ (mm)]: "
            f"raise ΔZ by +{raise_z} mm (mount a physical riser block/fixture on the table)."
        ),
        model_fix_zh="可在 CAD 底部增加可剥离工艺支撑垫座，使低层悬垂离开卡盘平面。",
        model_fix_en="Add a sacrificial spacer base under the model in CAD to lift steep root features clear.",
        recommended_step=3,
    )


def _robot_singularity_prescription(span: str, total_count: int) -> PathPrescription:
    return PathPrescription(
        category="singularity",
        severity="warning",
        count=total_count,
        headline_zh=f"机械臂腕部奇异 J5≈0°（{total_count} 处，{span}）",
        headline_en=f"Robot Wrist Singularity J5≈0° ({total_count}, {span})",
        diagnosis_zh=f"{span} 附近 J4 与 J6 近似共线，引发腕部瞬时高速翻转。",
        diagnosis_en=f"J4 and J6 become nearly collinear near {span}, causing rapid wrist rotation.",
        param_fix_zh=(
            "①【4. 切片与参数 → 左侧「① 几何选区」】减小「弧长采样步长 (mm)」或「角度采样步长 (deg)」；"
            "② 或直接点本栏底部【一键细分旋转跨步】自动插值重验。"
        ),
        param_fix_en=(
            "1) [4. Slice & Parameters -> Left \"① Geometry\"]: reduce arc/angle sampling step; "
            "2) or click Auto Subdivide Rotary Jumps at the bottom of this column."
        ),
        placement_fix_zh=(
            "【3. 坐标系装夹 → 「3. 坐标系与转台装夹」】：调整「转台绕 Z 旋转角 Rz (°)」旋转约 20°，"
            "或点下方【高级：在 3D 视图中拾取面/边定义坐标轴...】微调工件姿态以避开 |J5| < 5° 奇异锥。"
        ),
        placement_fix_en=(
            "[3. Coordinates -> \"3. Coordinate System & Placement\"]: adjust Table Rotation Rz (°) by ~20°, "
            "or click Advanced: Pick Faces/Edges in 3D View... to tilt clear of |J5| < 5°."
        ),
        model_fix_zh="无需修改模型，仅调整装夹姿态即可消除。",
        model_fix_en="No CAD modification needed; re-orienting placement eliminates this.",
        recommended_step=3,
        auto_repair_kind="subdivide_rotary",
    )


def _singularity_prescription(
    items: list[SimIssue],
    architecture: str,
    total_count: int,
) -> PathPrescription:
    span = _layer_span_text(items)
    if architecture == "robotic_arm_6axis":
        return _robot_singularity_prescription(span, total_count)
    ax_lbl = "B" if architecture == "head_table_bc" else "A"
    return PathPrescription(
        category="singularity",
        severity="error" if any(it.severity == "error" for it in items) else "warning",
        count=total_count,
        headline_zh=f"奇异点 / 旋转姿态突变（{total_count} 处，{span}）",
        headline_en=f"Pole Singularity / Attitude Jump ({total_count}, {span})",
        diagnosis_zh=f"{span} 区间在 {ax_lbl}≈0° 极点附近或空移跨步处出现大角度 C 轴跳变。",
        diagnosis_en=f"Large C/rotary jump near {ax_lbl}≈0° pole or unsubdivided air move ({span}).",
        param_fix_zh=(
            "① 直接点本栏底部【一键细分旋转跨步】自动平滑大跨步并重验；"
            "② 或到【4. 切片与参数 → 左侧「① 几何选区」】缩小「弧长采样步长 (mm)」/「角度采样步长 (deg)」，"
            "并检查「② 打印工艺 → 速度 → 空移抬刀 Z-hop (mm)」。"
        ),
        param_fix_en=(
            "1) Click Auto Subdivide Rotary Jumps at the bottom of this column; "
            "2) or in [4. Slice & Parameters -> Left \"① Geometry\"] reduce arc/angle sampling step "
            "and check [② Print Process -> Speed -> Travel Z-hop (mm)]."
        ),
        placement_fix_zh=(
            "【3. 坐标系装夹 → 「3. 坐标系与转台装夹」】：点击【高级：在 3D 视图中拾取面/边定义坐标轴...】"
            f"将基准倾转 6°–12°（或调整「转台绕 Z 旋转角 Rz (°)」），避开 {ax_lbl}=0° 极点翻转区。"
        ),
        placement_fix_en=(
            "[3. Coordinates -> \"3. Coordinate System & Placement\"]: click Advanced: Pick Faces/Edges in 3D View... "
            f"to tilt the datum 6°–12° (or adjust Table Rotation Rz) off the {ax_lbl}=0° pole."
        ),
        model_fix_zh="若为对称叶片/回转件，尽量避免法向严格穿过回转中心轴线。",
        model_fix_en="Avoid blade/surface normals sweeping directly through the rotary pole axis.",
        recommended_step=4,
        auto_repair_kind="subdivide_rotary",
    )


def _limit_prescription(
    items: list[SimIssue],
    report: QuickSimReport,
    architecture: str,
    total_count: int,
) -> PathPrescription:
    span = _layer_span_text(items)
    if architecture == "robotic_arm_6axis":
        return PathPrescription(
            "robot_workspace", "error", total_count,
            f"机械臂臂展 / 关节超限（{total_count} 处，{span}）",
            f"Robot Reach / Joint Limit Exceeded ({total_count}, {span})",
            f"{span} 区间目标点超出机械臂有效球面工作包络或 J1–J6 软限位。",
            f"Target poses in {span} exceed robot reach sphere or J1–J6 soft limits.",
            "【2. 硬件与耗材 → 左侧「2. 硬件与耗材参数」→ 五轴机床】切换更大臂展机型，或点旁侧【改参数...】核对工作行程与倾角上下限。",
            "[2. Hardware & Material -> Left \"2. Printer, Nozzle & Material\" -> 5-Axis Machine]: choose a larger-reach robot or click Customize... to check travel/tilt limits.",
            "【3. 坐标系装夹 → 「3. 坐标系与转台装夹」】：点【设为 CAD 原始原点 (0, 0, 0)】并微调「转台装夹偏置 ΔX/ΔY/ΔZ (mm)」，使零件落在热床有效工作区（距机械臂底座 280–580 mm，底面贴 Z=0）。",
            "[3. Coordinates -> \"3. Coordinate System & Placement\"]: click Use CAD Origin (0, 0, 0) and adjust Table Placement Offset ΔX/ΔY/ΔZ into the pedestal sweet spot (280–580 mm from base, Z=0).",
            "若零件尺寸超过工作台直径，需在 CAD 中拆分打印或缩放。",
            "Split oversized parts into bonded sections or scale down in CAD.", 3,
        )
    if any("C" in it.title_en or "C 轴" in it.title_zh for it in items):
        c_rng = report.c_range
        return PathPrescription(
            "axis_limit", "error", total_count,
            f"C 轴行程 / 导线缠绕超限（{total_count} 处，C∈[{c_rng[0]:.0f}°, {c_rng[1]:.0f}°]）",
            f"C-Axis Cable-Twist Limit Exceeded ({total_count}, C∈[{c_rng[0]:.0f}°, {c_rng[1]:.0f}°])",
            "累计 C 角超出软限位，持续单向绕线可能导致热床电源线缠绕。",
            "Cumulative C rotation exceeds soft limit, risking bed-cable twisting.",
            "① 若设备装有滑环，到【2. 硬件与耗材 → 左侧「2. 硬件与耗材参数」→ 五轴机床旁「改参数...」→ C 轴导线/滑环】勾选「配备导电滑环（C 轴无限回转，无导线限位）」；② 无滑环时直接在【5. 仿真与导出 → 左侧栏底部「旋转超限自动修复」】点【↻ 自动平移初始 C 角（无接缝）】或【⚡ 自动插入安全抬刀退绕】。",
            "1) If equipped with a slip-ring, go to [2. Hardware & Material -> Left \"2. Printer, Nozzle & Material\" -> 5-Axis Machine -> Customize... -> C-Axis Cable] and check Slip-ring (unlimited continuous C); 2) otherwise use [5. Simulation & Export -> Left bottom \"Rotary Limit Recovery\" -> ↻ Shift Initial C Offset / ⚡ Insert Safe Lift & C-Unwind].",
            "【3. 坐标系装夹 → 「3. 坐标系与转台装夹」→ 转台绕 Z 旋转角 Rz (°)】：调整初始方位使工作 C 角对称居中于 [-180°, +180°]。",
            "[3. Coordinates -> \"3. Coordinate System & Placement\" -> Table Rotation Rz (°)]: rotate initial orientation so C stays centered in [-180°, +180°].",
            "无需修改模型，启用蛇形往复或自动退绕即可解决。",
            "No CAD change needed; serpentine ordering or safe C-unwind resolves this.", 2, "c_unwind",
        )
    return PathPrescription(
        "axis_limit", "error", total_count,
        f"摆角/行程限位超限（{total_count} 处，{span}）",
        f"Tilt / Travel Limit Exceeded ({total_count}, {span})",
        f"{span} 区间所需摆角或线性位置超过当前机床软限位。",
        f"Required tilt or linear travel exceeds soft limits across {span}.",
        "①【2. 硬件与耗材 → 左侧「2. 硬件与耗材参数」→ 五轴机床旁「改参数...」】核对「X/Y/Z 行程」与「A/B 倾斜下限 / 上限」；② 或直接在【5. 仿真与导出 → 左侧栏底部「旋转超限自动修复」】点【⚡ 保 TCP 钳位倾角并重验】。",
        "1) [2. Hardware & Material -> Left \"2. Printer, Nozzle & Material\" -> 5-Axis Machine -> Customize...]: verify Travel X/Y/Z and Tilt Min/Max (A/B); 2) or click ⚡ Clamp Tilt (Lock TCP) & Re-verify in [5. Simulation & Export -> Left bottom \"Rotary Limit Recovery\"].",
        "【3. 坐标系装夹 → 「3. 坐标系与转台装夹」】：点【设为 CAD 原始原点 (0, 0, 0)】或调整「转台装夹偏置 ΔX/ΔY/ΔZ (mm)」使零件居中于转台并远离行程边界。",
        "[3. Coordinates -> \"3. Coordinate System & Placement\"]: click Use CAD Origin (0, 0, 0) or adjust Table Placement Offset ΔX/ΔY/ΔZ to keep the part centered inside travel limits.",
        "若零件本身悬垂角超出物理摆头极限，需拆分打印或调整摆放方向。",
        "Re-orient or split overhang features exceeding physical tilt range.", 2, "tilt_clamp",
    )


def _split_collision_items(report: QuickSimReport) -> tuple[list[SimIssue], list[SimIssue]]:
    tbl = [i for i in report.issues if i.kind == "collision" and "Chuck" in i.title_en]
    ipw = [i for i in report.issues if i.kind == "collision" and "Chuck" not in i.title_en]
    return tbl, ipw


def diagnose_path_prescriptions(
    report: QuickSimReport | None,
    *,
    machine_profile: Any | None = None,
    nozzle_profile: Any | None = None,
    architecture: str = "corexy_ac",
) -> tuple[PathPrescription, ...]:
    """Cluster raw Step 5 issues into concise, actionable root-cause prescriptions."""
    del machine_profile
    if report is None or (report.collision_count + report.singularity_count + report.limit_count) == 0:
        return ()
    nozzle_len = _nozzle_length_mm(nozzle_profile)
    tbl_items, ipw_items = _split_collision_items(report)
    sing_items = [i for i in report.issues if i.kind == "singularity"]
    lim_items = [i for i in report.issues if i.kind == "limit"]
    out: list[PathPrescription] = []
    denom = max(1, len(tbl_items) + len(ipw_items))
    tbl_n = round(report.collision_count * len(tbl_items) / denom) if tbl_items else 0
    if tbl_items:
        out.append(_table_prescription(tbl_items, nozzle_len, max(len(tbl_items), tbl_n)))
    if ipw_items or (report.collision_count > 0 and not tbl_items):
        out.append(_ipw_prescription(ipw_items, nozzle_len, max(1, report.collision_count - tbl_n)))
    if report.limit_count > 0:
        out.append(_limit_prescription(lim_items, report, architecture, report.limit_count))
    if report.singularity_count > 0:
        out.append(_singularity_prescription(sing_items, architecture, report.singularity_count))
    return tuple(out)


def _slerp_unit_vec(
    u0: tuple[float, float, float],
    u1: tuple[float, float, float],
    t: float,
) -> tuple[float, float, float]:
    """Spherical linear interpolation between two unit tool axes."""
    dot = max(-1.0, min(1.0, u0[0] * u1[0] + u0[1] * u1[1] + u0[2] * u1[2]))
    theta = math.acos(dot)
    if theta < 1e-6:
        vx = u0[0] + (u1[0] - u0[0]) * t
        vy = u0[1] + (u1[1] - u0[1]) * t
        vz = u0[2] + (u1[2] - u0[2]) * t
    elif math.pi - theta < 1e-5:
        ref = (0.0, 1.0, 0.0) if abs(u0[0]) > 0.9 else (1.0, 0.0, 0.0)
        ox = u0[1] * ref[2] - u0[2] * ref[1]
        oy = u0[2] * ref[0] - u0[0] * ref[2]
        oz = u0[0] * ref[1] - u0[1] * ref[0]
        ol = math.sqrt(ox * ox + oy * oy + oz * oz)
        ox, oy, oz = ox / ol, oy / ol, oz / ol
        ang = theta * t
        ca, sa = math.cos(ang), math.sin(ang)
        vx, vy, vz = ca * u0[0] + sa * ox, ca * u0[1] + sa * oy, ca * u0[2] + sa * oz
    else:
        st = math.sin(theta)
        w0 = math.sin((1.0 - t) * theta) / st
        w1 = math.sin(t * theta) / st
        vx = w0 * u0[0] + w1 * u1[0]
        vy = w0 * u0[1] + w1 * u1[1]
        vz = w0 * u0[2] + w1 * u1[2]
    norm = math.sqrt(vx * vx + vy * vy + vz * vz)
    return (vx / norm, vy / norm, vz / norm) if norm > 1e-12 else u0


def _solve_substep_ik(
    p_wp: tuple[float, float, float],
    u_wp: tuple[float, float, float],
    c_lin_deg: float,
    arch: str,
    tool_len: float,
    pivot_arm: float,
    prev_rot_deg: tuple[float, float],
) -> tuple[float, float, float, float, float]:
    from ..postprocessing.arch_transpiler import solve_target_ac, solve_target_bc

    near_pole = math.hypot(u_wp[0], u_wp[1]) <= 1e-5
    if arch == "head_table_bc":
        x, y, z, tilt, c_out = solve_target_bc(p_wp, u_wp, tool_len, pivot_arm, prev_rot_deg)
        if near_pole:
            c_r = math.radians(c_lin_deg)
            cc, sc = math.cos(c_r), math.sin(c_r)
            return cc * p_wp[0] - sc * p_wp[1], sc * p_wp[0] + cc * p_wp[1], p_wp[2] + tool_len, 0.0, c_lin_deg
        return x, y, z, tilt, c_out
    moving_y = arch == "i3_ac"
    x, y, z, tilt, c_out = solve_target_ac(p_wp, u_wp, tool_len, moving_y, prev_rot_deg)
    if near_pole:
        c_r = math.radians(c_lin_deg)
        cc, sc = math.cos(c_r), math.sin(c_r)
        rx = cc * p_wp[0] - sc * p_wp[1]
        ry = sc * p_wp[0] + cc * p_wp[1]
        return rx, (-ry if moving_y else ry), p_wp[2] + tool_len, 0.0, c_lin_deg
    return x, y, z, tilt, c_out


def _subdivide_joint_linear(
    cmd: str,
    prev: dict[str, float],
    curr: dict[str, float],
    words_present: set[str],
    de: float,
    n_sub: int,
    comment: str,
) -> list[str]:
    out: list[str] = []
    f_tok = f" F{curr['F']:.1f}" if "F" in words_present or abs(curr["F"]) > 0.0 else ""
    for k in range(1, n_sub + 1):
        t = k / n_sub
        parts = [cmd]
        for ax in ("X", "Y", "Z", "A", "B", "C"):
            val = prev[ax] + (curr[ax] - prev[ax]) * t
            if ax in words_present or abs(val - prev[ax]) > 1e-9:
                parts.append(f"{ax}{val:.4f}")
        if "E" in words_present:
            parts.append(f"E{de / n_sub:.6f}")
        line = "".join([parts[0], " ", " ".join(parts[1:])]) + f_tok
        if k == 1 and comment:
            line += f" ;{comment}"
        out.append(line)
    return out


def _subdivide_segment_line(
    cmd: str,
    prev: dict[str, float],
    curr: dict[str, float],
    words_present: set[str],
    de: float,
    max_step_deg: float,
    comment: str,
    *,
    arch: str = "corexy_ac",
    tool_len: float = 0.0,
    pivot_arm: float = 42.0,
    machine_profile: Any | None = None,
    use_kinematics: bool = True,
) -> list[str]:
    from ..postprocessing.arch_transpiler import reconstruct_workpiece_pose

    dmax = max(abs(curr["A"] - prev["A"]), abs(curr["B"] - prev["B"]), abs(curr["C"] - prev["C"]))
    if dmax <= max_step_deg:
        return []
    n_sub = max(2, math.ceil(dmax / max_step_deg))
    if not use_kinematics:
        return _subdivide_joint_linear(cmd, prev, curr, words_present, de, n_sub, comment)
    tilt_word = "B" if arch == "head_table_bc" else "A"
    p0_wp, u0_wp = reconstruct_workpiece_pose(
        arch, prev["X"], prev["Y"], prev["Z"], prev[tilt_word], prev["C"], tool_len, pivot_arm, machine_profile=machine_profile
    )
    p1_wp, u1_wp = reconstruct_workpiece_pose(
        arch, curr["X"], curr["Y"], curr["Z"], curr[tilt_word], curr["C"], tool_len, pivot_arm, machine_profile=machine_profile
    )
    f_cmd = max(60.0, float(curr["F"]))
    prev_m, prev_p, prev_rot = (prev["X"], prev["Y"], prev["Z"]), p0_wp, (prev[tilt_word], prev["C"])
    out: list[str] = []
    for k in range(1, n_sub + 1):
        t = k / n_sub
        p_t = (p0_wp[0] + (p1_wp[0] - p0_wp[0]) * t, p0_wp[1] + (p1_wp[1] - p0_wp[1]) * t, p0_wp[2] + (p1_wp[2] - p0_wp[2]) * t)
        u_t = _slerp_unit_vec(u0_wp, u1_wp, t)
        mx, my, mz, tilt_t, c_t = _solve_substep_ik(
            p_t, u_t, prev["C"] + (curr["C"] - prev["C"]) * t, arch, tool_len, pivot_arm, prev_rot
        )
        ds_wp, ds_m = math.dist(p_t, prev_p), math.dist((mx, my, mz), prev_m)
        f_sub = max(60.0, min(f_cmd * 6.0, max(f_cmd * 0.1, f_cmd * (ds_m / ds_wp)))) if (ds_wp > 1e-6 and ds_m > 1e-6) else f_cmd
        e_tok = f" E{de / n_sub:.6f}" if "E" in words_present else ""
        c_tok = f" ;{comment}" if (k == 1 and comment) else ""
        out.append(f"{cmd} X{mx:.4f} Y{my:.4f} Z{mz:.4f} {tilt_word}{tilt_t:.4f} C{c_t:.4f}{e_tok} F{f_sub:.1f}{c_tok}")
        prev_m, prev_p, prev_rot = (mx, my, mz), p_t, (tilt_t, c_t)
    return out


_WORD_RE = re.compile(r"([A-Z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
_AX_INDEX: dict[str, int] = {
    "X": 0, "x": 0,
    "Y": 1, "y": 1,
    "Z": 2, "z": 2,
    "A": 3, "a": 3,
    "B": 4, "b": 4,
    "C": 5, "c": 5,
    "F": 6, "f": 6,
}
_AX_NAMES: tuple[str, ...] = ("X", "Y", "Z", "A", "B", "C", "F")


def _scan_motion_words(rest: str, state: list[float]) -> list[float]:
    """Update modal (X, Y, Z, A, B, C, F) in O(tokens), falling back to regex on packed tokens."""
    nxt = state.copy()
    for tok in rest.split():
        ax_i = _AX_INDEX.get(tok[0])
        if ax_i is None:
            continue
        try:
            nxt[ax_i] = float(tok[1:])
        except ValueError:
            nxt = state.copy()
            for m in _WORD_RE.finditer(rest.upper()):
                fi = _AX_INDEX.get(m.group(1))
                if fi is not None:
                    nxt[fi] = float(m.group(2))
            return nxt
    return nxt


def _maybe_subdivide_line(
    head: str,
    rest: str,
    comment: str,
    prev_state: list[float],
    max_step_deg: float,
    *,
    arch: str = "corexy_ac",
    tool_len: float = 0.0,
    pivot_arm: float = 42.0,
    machine_profile: Any | None = None,
    use_kinematics: bool = True,
) -> list[str]:
    words = {m.group(1): float(m.group(2)) for m in _WORD_RE.finditer(rest.upper())}
    prev = dict(zip(_AX_NAMES, prev_state))
    curr = dict(prev)
    for ax in _AX_NAMES:
        if ax in words:
            curr[ax] = words[ax]
    de = float(words.get("E", 0.0))
    return _subdivide_segment_line(
        head, prev, curr, set(words), de, max_step_deg, comment,
        arch=arch, tool_len=tool_len, pivot_arm=pivot_arm, machine_profile=machine_profile,
        use_kinematics=use_kinematics,
    )


def _parse_motion_head(raw: str, is_relative_e: bool) -> tuple[str | None, str, str, bool]:
    """Return (head, rest, comment, next_is_relative_e) for a relative-E G0/G1 line."""
    if not raw or raw[0] == ";":
        return None, "", "", is_relative_e
    code, sep, comment = raw.partition(";") if ";" in raw else (raw, "", "")
    if is_relative_e and code[:3].upper() in ("G0 ", "G1 "):
        return code[:2].upper(), code[3:], (comment if sep else ""), True
    stripped = code.strip().upper()
    if stripped in ("M82", "M83"):
        return None, "", "", stripped == "M83"
    head = stripped.split()[0] if stripped else ""
    if head not in ("G0", "G1") or not is_relative_e:
        return None, "", "", is_relative_e
    return head, stripped[len(head) :], (comment if sep else ""), is_relative_e


def _repair_tick(
    idx: int,
    total: int,
    progress: Callable[[int, str], None] | None,
    is_cancelled: Callable[[], bool] | None,
) -> None:
    if (idx & 0x3FFF) != 0:
        return
    if is_cancelled is not None and is_cancelled():
        raise QuickSimCancelled("Repair cancelled.")
    if progress is not None and total > 0:
        progress(15 + int(65 * idx / total), "repair_subdivide")


def apply_rotary_jump_subdivision(
    gcode_text: str,
    *,
    max_rotary_step_deg: float = 10.0,
    progress: Callable[[int, str], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    machine_profile: Any | None = None,
    architecture: str | None = None,
    pivot_arm_mm: float | None = None,
) -> tuple[str, int]:
    """Subdivide large rotary moves via workpiece SLERP + exact MachineProfile IK + CSS feed."""
    from ..postprocessing.arch_transpiler import sniff_source_metadata

    meta = sniff_source_metadata(gcode_text)
    use_kinematics = (
        machine_profile is not None or architecture is not None or meta.has_explicit_arch
    )
    arch = architecture or meta.src_arch or "corexy_ac"
    tool_len = meta.tool_length_mm if meta.has_tool_length else 0.0
    pivot_arm = pivot_arm_mm if pivot_arm_mm is not None else (meta.pivot_arm_mm or 42.0)
    lines = gcode_text.splitlines()
    total = len(lines)
    state = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1800.0]
    seen_motion = False
    is_relative_e = True
    out: list[str] = [f"; ROTARY_REPAIR subdivide_rotary <= {max_rotary_step_deg:.1f} deg"]
    subdivided = 0
    for idx, raw in enumerate(lines):
        _repair_tick(idx, total, progress, is_cancelled)
        head, rest, comment, is_relative_e = _parse_motion_head(raw, is_relative_e)
        if head is None:
            out.append(raw)
            continue
        nxt = _scan_motion_words(rest, state)
        dmax = max(abs(nxt[3] - state[3]), abs(nxt[4] - state[4]), abs(nxt[5] - state[5]))
        segs = (
            _maybe_subdivide_line(
                head, rest, comment, state, max_rotary_step_deg,
                arch=arch, tool_len=tool_len, pivot_arm=pivot_arm, machine_profile=machine_profile,
                use_kinematics=use_kinematics,
            )
            if seen_motion and dmax > max_rotary_step_deg
            else []
        )
        out.extend(segs if segs else (raw,))
        subdivided += 1 if segs else 0
        state, seen_motion = nxt, True
    return "\n".join(out) + "\n", subdivided


__all__ = [
    "PathPrescription",
    "apply_rotary_jump_subdivision",
    "diagnose_path_prescriptions",
]
