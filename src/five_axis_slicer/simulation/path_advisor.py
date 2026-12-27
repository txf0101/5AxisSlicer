"""Actionable root-cause diagnosis & adjustment prescriptions for Step 5 simulation."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from .quick_sim_engine import QuickSimReport, SimIssue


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
            f"① 第 2 步【喷嘴伸出总长】由 {nozzle_len:.1f} mm 增至 ≥ {rec_noz:.0f} mm（或改用细长五轴喷嘴）；"
            f"② 第 4 步【安全抬刀净空】调至 ≥ {rec_zhop:.0f} mm，优先开启【分层同步生长】。"
        ),
        param_fix_en=(
            f"1) Step 2 Nozzle Length: {nozzle_len:.1f} -> >= {rec_noz:.0f} mm (slender 5-axis nozzle); "
            f"2) Step 4 Safe Clearance/Z-hop >= {rec_zhop:.0f} mm and enable Layer Synchronous."
        ),
        placement_fix_zh="第 3 步检查零件是否居中于转台原点，若大倾角引发侧面干涉可尝试绕 X/Y 预偏置 5°–12°。",
        placement_fix_en="Step 3: Center part on rotary origin; optional 5°–12° Rx/Ry pre-tilt reduces overhang reach.",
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
        param_fix_zh=f"第 2 步适当增加【喷嘴伸出总长】（当前 {nozzle_len:.1f} mm → 建议 ≥ {nozzle_len + 4.0:.0f} mm），或在第 4 步限制最大倾角。",
        param_fix_en=f"Step 2: Increase Nozzle Length ({nozzle_len:.1f} -> >= {nozzle_len + 4.0:.0f} mm) or limit max tilt in Step 4.",
        placement_fix_zh=f"第 3 步将【装夹偏置 Z】抬高 +{raise_z} mm（实际打印须加装对应高度垫块/底座工装）。",
        placement_fix_en=f"Step 3: Raise Placement Z offset by +{raise_z} mm (use physical riser block/fixture).",
        model_fix_zh="可在 CAD 底部增加可剥离工艺支撑垫座，使低层悬垂离开卡盘平面。",
        model_fix_en="Add a sacrificial spacer base under the model in CAD to lift steep root features clear.",
        recommended_step=3,
    )


def _singularity_prescription(
    items: list[SimIssue],
    architecture: str,
    total_count: int,
) -> PathPrescription:
    span = _layer_span_text(items)
    is_robot = architecture == "robotic_arm_6axis"
    if is_robot:
        return PathPrescription(
            category="singularity",
            severity="warning",
            count=total_count,
            headline_zh=f"机械臂腕部奇异 J5≈0°（{total_count} 处，{span}）",
            headline_en=f"Robot Wrist Singularity J5≈0° ({total_count}, {span})",
            diagnosis_zh=f"{span} 附近 J4 与 J6 近似共线，引发腕部瞬时高速翻转。",
            diagnosis_en=f"J4 and J6 become nearly collinear near {span}, causing rapid wrist rotation.",
            param_fix_zh="第 4 步减小刀路角度变化步长，或在下方点击【⚡ 自动细分旋转跨步】平滑过渡。",
            param_fix_en="Step 4: Reduce angular step size or click Auto Subdivide Rotary Jumps below.",
            placement_fix_zh="第 3 步将工件绕 X/Y 预倾转 8°–15° 或绕 Z 旋转 20°，使工具轴避开 |J5| < 5° 奇异锥。",
            placement_fix_en="Step 3: Pre-tilt part 8°–15° in Rx/Ry or rotate Rz 20° to stay outside |J5| < 5°.",
            model_fix_zh="无需修改模型，仅调整装夹姿态即可消除。",
            model_fix_en="No CAD modification needed; re-orienting placement eliminates this.",
            recommended_step=3,
            auto_repair_kind="subdivide_rotary",
        )
    ax_lbl = "B" if architecture == "head_table_bc" else "A"
    return PathPrescription(
        category="singularity",
        severity="error" if any(it.severity == "error" for it in items) else "warning",
        count=total_count,
        headline_zh=f"奇异点 / 旋转姿态突变（{total_count} 处，{span}）",
        headline_en=f"Pole Singularity / Attitude Jump ({total_count}, {span})",
        diagnosis_zh=f"{span} 区间在 {ax_lbl}≈0° 极点附近或空移跨步处出现大角度 C 轴跳变。",
        diagnosis_en=f"Large C/rotary jump near {ax_lbl}≈0° pole or unsubdivided air move ({span}).",
        param_fix_zh="第 4 步开启【分层同步生长】（蛇形往复可消除整圈绕线），并增大法向平滑。",
        param_fix_en="Step 4: Enable Layer Synchronous (serpentine order avoids 360° windup) and smooth normals.",
        placement_fix_zh=f"第 3 步可将零件绕 X/Y 预偏置 6°–12°，避开 {ax_lbl}=0° 极点翻转区。",
        placement_fix_en=f"Step 3: Pre-tilt part 6°–12° in Rx/Ry to move tool normals off the {ax_lbl}=0° pole.",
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
            "第 2 步增大机械臂机型尺寸，或第 4 步减小最大倾斜角。",
            "Step 2: Select a larger reach robotic cell, or reduce max tilt angle in Step 4.",
            "第 3 步将零件平移至热床甜点区（距底座水平 280–580 mm，底面高 Z=0）。",
            "Step 3: Shift part to pedestal sweet spot (280–580 mm from robot base).",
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
            "若设备装有导电滑环，请在第 2 步【改参数...】勾选导电滑环（取消 C 限位）；否则点击下方自动退绕。",
            "If equipped with a slip-ring, enable unlimited C in Step 2; otherwise use auto C-unwind.",
            "第 3 步可绕 Z 旋转调整初始方位，使工作角度对称居中于 [-180°, +180°]。",
            "Step 3: Rotate Rz so the active C range sits symmetrically around 0°.",
            "无需修改模型，启用蛇形往复或自动退绕即可解决。",
            "No CAD change needed; serpentine ordering or safe C-unwind resolves this.", 2, "c_unwind",
        )
    return PathPrescription(
        "axis_limit", "error", total_count,
        f"摆角/行程限位超限（{total_count} 处，{span}）",
        f"Tilt / Travel Limit Exceeded ({total_count}, {span})",
        f"{span} 区间所需摆角或线性位置超过当前机床软限位。",
        f"Required tilt or linear travel exceeds soft limits across {span}.",
        "第 2 步确认机床行程与 A/B 极限角配置；或点击下方【保 TCP 钳位倾角】自动修正。",
        "Step 2: Verify travel and A/B soft limits; or use TCP-preserving tilt clamp.",
        "第 3 步调整装夹偏移，使零件居中于转台且远离极限边界。",
        "Step 3: Recenter part inside the build envelope.",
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


def _subdivide_segment_line(
    cmd: str,
    prev: dict[str, float],
    curr: dict[str, float],
    words_present: set[str],
    de: float,
    max_step_deg: float,
    comment: str,
) -> list[str]:
    da = abs(curr["A"] - prev["A"])
    db = abs(curr["B"] - prev["B"])
    dc = abs(curr["C"] - prev["C"])
    dmax = max(da, db, dc)
    if dmax <= max_step_deg:
        return []
    n_sub = max(2, math.ceil(dmax / max_step_deg))
    out: list[str] = []
    for k in range(1, n_sub + 1):
        f = k / n_sub
        parts = [cmd]
        for ax in ("X", "Y", "Z", "A", "B", "C"):
            if ax in words_present or ax in ("A", "B", "C") and abs(curr[ax] - prev[ax]) > 1e-6:
                val = prev[ax] + (curr[ax] - prev[ax]) * f
                parts.append(f"{ax}{val:.4f}")
        if "E" in words_present:
            parts.append(f"E{de / n_sub:.6f}")
        if "F" in words_present:
            parts.append(f"F{curr['F']:.1f}")
        line = " ".join(parts)
        if k == 1 and comment:
            line = f"{line} ;{comment}"
        out.append(line)
    return out


_WORD_RE = re.compile(r"([A-Z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")


def apply_rotary_jump_subdivision(
    gcode_text: str,
    *,
    max_rotary_step_deg: float = 10.0,
) -> tuple[str, int]:
    """Subdivide large rotary-axis G0/G1 steps into smooth <= *max_rotary_step_deg* micro-moves."""
    prev = {"X": 0.0, "Y": 0.0, "Z": 0.0, "A": 0.0, "B": 0.0, "C": 0.0, "F": 1800.0}
    seen_motion = False
    is_relative_e = True
    out: list[str] = [f"; ROTARY_REPAIR subdivide_rotary <= {max_rotary_step_deg:.1f} deg"]
    subdivided = 0
    for raw in gcode_text.splitlines():
        code, sep, comment = raw.partition(";")
        stripped = code.strip().upper()
        if stripped == "M82":
            is_relative_e = False
            out.append(raw)
            continue
        if stripped == "M83":
            is_relative_e = True
            out.append(raw)
            continue
        head = stripped.split()[0] if stripped else ""
        if head not in ("G0", "G1") or not is_relative_e:
            out.append(raw)
            continue
        words = {m.group(1): float(m.group(2)) for m in _WORD_RE.finditer(stripped[len(head) :])}
        curr = dict(prev)
        for ax in ("X", "Y", "Z", "A", "B", "C", "F"):
            if ax in words:
                curr[ax] = words[ax]
        de = float(words.get("E", 0.0))
        if seen_motion:
            segs = _subdivide_segment_line(
                head, prev, curr, set(words), de, max_rotary_step_deg, comment if sep else ""
            )
            if segs:
                out.extend(segs)
                subdivided += 1
                prev = curr
                continue
        out.append(raw)
        prev = curr
        seen_motion = True
    return "\n".join(out) + "\n", subdivided


__all__ = [
    "PathPrescription",
    "apply_rotary_jump_subdivision",
    "diagnose_path_prescriptions",
]
