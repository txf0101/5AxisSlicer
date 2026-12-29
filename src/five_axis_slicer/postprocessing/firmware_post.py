"""Layer-2/3 multi-firmware G-code post-processor (Klipper, Duet/RRF, Marlin, Own-AC).

Transforms canonical machine-agnostic/Own-AC G-code into firmware-ready output without
re-running geometry slicing:
- Firmware-specific start/end headers & footers
- Pressure Advance / Linear Advance (SET_PRESSURE_ADVANCE / M572 / M900)
- Fan PWM vs fractional syntax (M106 S0..255 vs RRF M106 P0 S0.00..1.00)
- Extrusion mode conversion (M83 relative <-> M82 absolute)
- Rotary axis word & direction mapping (A/C, U/V, B/C, I/J)
- Head-Table B-axis pivot-arm XYZ compensation
- 5-axis coordinated feedrate normalization
"""

from __future__ import annotations

import io
import math
from pathlib import Path
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..manufacturing.machine_catalog import (
    FIRMWARE_SPECS,
    HardwareOutputConfig,
    infer_machine_architecture,
)

_WORD_RE = re.compile(r"([A-Z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
_PREAMBLE_SKIP = frozenset({"G21", "G90", "M82", "M83", "G94", "G92 E0"})
_PREAMBLE_HEAT_CODES = frozenset({"M140", "M104", "M190", "M109"})
_FOOTER_SKIP = frozenset({"G90", "M82", "M83", "G94", "M400", "M2"})


@dataclass(slots=True)
class _ModalState:
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    tilt: float = 0.0
    platter: float = 0.0
    u: float = 0.0
    v: float = 0.0
    w: float = 0.0
    src_e_mode: str = "relative"
    src_feed_mode: str = "G94"
    src_e_abs: float = 0.0
    out_e_abs: float = 0.0
    seen_motion: bool = False
    src_arch: str = ""
    src_tool_len_mm: float = 12.5
    src_pivot_arm_mm: float = 42.0
    has_explicit_arch: bool = False
    has_src_tool_len: bool = False
    robot_joints_deg: tuple[float, ...] = ()
    max_z: float = 0.0
    max_r_xy: float = 0.0
    last_robot_tip: tuple[float, float, float] | None = None
    out_x: float = 0.0
    out_y: float = 0.0
    out_z: float = 0.0
    out_tilt: float = 0.0
    out_platter: float = 0.0
    prev_wp: tuple[float, float, float] | None = None
    has_uvw_seen: bool = False


def _machine_velocity_accel(machine_profile: Any | None) -> tuple[float, float]:
    vel = 150.0
    acc = 2000.0
    joints = getattr(machine_profile, "joints", ()) or ()
    xy_vels = [float(j.max_velocity) for j in joints if getattr(j, "joint_id", "") in ("X", "Y") and getattr(j, "max_velocity", None)]
    xy_accs = [float(j.max_acceleration) for j in joints if getattr(j, "joint_id", "") in ("X", "Y") and getattr(j, "max_acceleration", None)]
    if xy_vels:
        vel = min(xy_vels)
    if xy_accs:
        acc = min(xy_accs)
    return vel, acc


def _resolve_rotary_words(config: HardwareOutputConfig, arch: str) -> tuple[str, str]:
    if arch == "head_table_bc" and config.rotary_word_1 == "A":
        return "B", config.rotary_word_2
    return config.rotary_word_1, config.rotary_word_2


def _rotary_limits_comment(
    machine_profile: Any | None, w1: str, w2: str
) -> str:
    from ..manufacturing.preset_catalog import machine_c_limits_deg, machine_summary_tuple

    if machine_profile is None:
        return f"; ROTARY_LIMITS {w1}[-95,95] {w2}[-360,360] (cable_limited)"
    _arch, _tx, _ty, _tz, _d, t_lo, t_hi, _v = machine_summary_tuple(machine_profile)
    c_lo, c_hi = machine_c_limits_deg(machine_profile)
    if c_lo is None and c_hi is None:
        return f"; ROTARY_LIMITS {w1}[{t_lo:.0f},{t_hi:.0f}] {w2}[unlimited] (slip_ring)"
    lo_s = -360.0 if c_lo is None else c_lo
    hi_s = 360.0 if c_hi is None else c_hi
    return f"; ROTARY_LIMITS {w1}[{t_lo:.0f},{t_hi:.0f}] {w2}[{lo_s:.0f},{hi_s:.0f}] (cable_limited)"


def _build_header(
    machine_profile: Any | None,
    config: HardwareOutputConfig,
    arch: str,
    tool_length_mm: float = 12.5,
) -> list[str]:
    spec = FIRMWARE_SPECS.get(config.firmware_key, FIRMWARE_SPECS["klipper_5axis"])
    ext_cmd = "M82 ; absolute extrusion" if config.extrusion_mode == "absolute" else "M83 ; relative extrusion"
    vel, acc = _machine_velocity_accel(machine_profile)
    w1, w2 = _resolve_rotary_words(config, arch)
    header = [
        f"; FIRMWARE_DIALECT {spec.key}",
        f"; MACHINE_ARCHITECTURE {arch}",
        f"; ROTARY_AXES {w1}({config.rotary_sign_1:+.0f}), {w2}({config.rotary_sign_2:+.0f})",
        f"; TOOL_LENGTH_MM {tool_length_mm:.4f}",
        f"; PIVOT_ARM_MM {config.head_pivot_arm_mm:.4f}",
        _rotary_limits_comment(machine_profile, w1, w2),
        "G21 ; millimetres",
        "G90 ; absolute positioning",
        ext_cmd,
        "G92 E0 ; reset extruder",
    ]
    noz = int(round(config.nozzle_temp_c))
    bed = int(round(config.bed_temp_c))
    if spec.key == "robot_6axis_am" or arch == "robotic_arm_6axis":
        header.extend([
            "; $BASE = {X 0.0, Y 0.0, Z 0.0, A 0.0, B 0.0, C 0.0} ; stationary heated pedestal",
            f"; $TOOL = {{X 0.0, Y 0.0, Z {tool_length_mm:.3f}, A 0.0, B 0.0, C 0.0}} ; AM extruder TCP",
            f"M140 S{bed}", f"M104 S{noz}", f"M190 S{bed}", f"M109 S{noz}",
        ])
    elif spec.key == "klipper_5axis":
        header.append(f"SET_VELOCITY_LIMIT VELOCITY={vel:.0f} ACCEL={acc:.0f}")
        if config.pressure_advance > 0.0:
            header.append(f"SET_PRESSURE_ADVANCE ADVANCE={config.pressure_advance:.4f}")
        header.extend([f"M140 S{bed}", f"M104 S{noz}", "G28", f"M190 S{bed}", f"M109 S{noz}"])
    elif spec.key == "rrf_duet_5axis":
        header.append("M564 S1 H1 ; enforce axis limits & homing")
        if config.pressure_advance > 0.0:
            header.append(f"M572 D0 S{config.pressure_advance:.4f} ; RepRapFirmware PA")
        header.extend([f"M140 S{bed}", f"G10 P0 S{noz} R0", "G28", f"M190 S{bed}", "M116 ; wait temps"])
    elif spec.key == "marlin_5axis":
        if config.pressure_advance > 0.0:
            header.append(f"M900 K{config.pressure_advance:.4f} ; Marlin Linear Advance")
        header.extend([f"M140 S{bed}", f"M104 S{noz}", "G28", f"M190 S{bed}", f"M109 S{noz}"])
    return header


def _machine_z_max_mm(machine_profile: Any | None) -> float:
    for j in getattr(machine_profile, "joints", ()) or ():
        if getattr(j, "joint_id", "") == "Z":
            hi = getattr(j, "soft_limit_max", None)
            if isinstance(hi, int | float) and hi > 0.0:
                return float(hi)
    return 250.0


def _retract_line(state: _ModalState, config: HardwareOutputConfig) -> str:
    retract = 1.5
    if config.extrusion_mode == "absolute":
        state.out_e_abs = max(0.0, state.out_e_abs - retract)
        return f"G1 E{state.out_e_abs:.6f} F1800.0 ; end-of-print retract"
    return f"G1 E-{retract:.6f} F1800.0 ; end-of-print retract"


def _robot_pose_line(
    tip: tuple[float, float, float],
    comment: str,
    state: _ModalState,
    machine_profile: Any | None,
) -> str:
    base = f"G0 X{tip[0]:.4f} Y{tip[1]:.4f} Z{tip[2]:.4f} A0.000 B0.000 C0.000 F1800.0"
    try:
        from ..kinematics.robot_arm import extract_robot_geometry, solve_robot_arm_pose

        geom = extract_robot_geometry(machine_profile)
        j_rad, _, _ = solve_robot_arm_pose(
            tip, (0.0, 0.0, -1.0), geom, tool_length_mm=state.src_tool_len_mm
        )
        j_note = " ".join(f"J{i}={math.degrees(j_rad[f'J{i}']):.2f}" for i in range(1, 7))
        return f"{base} ; JOINTS_DEG {j_note} | {comment}"
    except Exception:
        return f"{base} ; {comment}"


def _build_robot_safe_park(
    state: _ModalState,
    config: HardwareOutputConfig,
    machine_profile: Any | None,
) -> list[str]:
    last_tip = state.last_robot_tip or (state.x, state.y, state.z)
    sep_z = min(280.0, max(last_tip[2] + 45.0, state.max_z + 45.0))
    park_z = min(280.0, max(sep_z, 120.0))
    return [
        "G90",
        _retract_line(state, config),
        _robot_pose_line((last_tip[0], last_tip[1], sep_z), "safe separation above part", state, machine_profile),
        _robot_pose_line((0.0, 0.0, park_z), "home robot arm above pedestal", state, machine_profile),
    ]


def _build_5axis_safe_park(
    state: _ModalState,
    config: HardwareOutputConfig,
    arch: str,
    machine_profile: Any | None,
) -> list[str]:
    z_max = _machine_z_max_mm(machine_profile)
    safe_z = min(
        z_max - 2.0,
        max(state.z + 35.0, state.max_z + 35.0, state.max_r_xy + state.src_tool_len_mm + 25.0),
    )
    safe_z = max(safe_z, state.z)
    w1, w2 = _resolve_rotary_words(config, arch)
    return [
        "G90",
        _retract_line(state, config),
        f"G0 Z{safe_z:.4f} F1800.0 ; safe vertical separation above part",
        f"G0 {w1}0.0000 {w2}0.0000 F1800.0 ; home rotary axes at safe clearance",
        "G0 X0.0000 Y0.0000 F3600.0 ; park nozzle at XY home",
    ]


def _build_footer(
    config: HardwareOutputConfig,
    state: _ModalState | None = None,
    *,
    arch: str = "corexy_ac",
    machine_profile: Any | None = None,
) -> list[str]:
    key = config.firmware_key
    needs_restore = (
        state is not None
        and state.src_feed_mode == "G93"
        and key == "own_ac_reference"
    )
    restore_g94 = ["G94"] if needs_restore else []
    if key == "robot_6axis_am" or arch == "robotic_arm_6axis":
        park = _build_robot_safe_park(state, config, machine_profile) if state is not None else []
        return [*restore_g94, *park, "M400", "M107", "M104 S0", "M140 S0", "M2"]
    if key == "klipper_5axis":
        park = _build_5axis_safe_park(state, config, arch, machine_profile) if state is not None else ["G91", "G1 Z10 F1200", "G90"]
        return [*restore_g94, *park, "M400", "M107", "TURN_OFF_HEATERS", "M84"]
    if key == "rrf_duet_5axis":
        park = _build_5axis_safe_park(state, config, arch, machine_profile) if state is not None else ["G91", "G1 Z10 F1200", "G90"]
        return [*restore_g94, *park, "M400", "M106 P0 S0.00", "G10 P0 S0 R0", "M140 S0", "M84", "M0"]
    if key == "marlin_5axis":
        park = _build_5axis_safe_park(state, config, arch, machine_profile) if state is not None else ["G91", "G1 Z10 F1200", "G90"]
        return [*restore_g94, *park, "M400", "M107", "M104 S0", "M140 S0", "M84"]
    return ["G90", "M83", "G94", "M400", "M2"]


def _format_fan_line(code: str, firmware_key: str) -> str:
    if code.startswith("M107"):
        return "M106 P0 S0.00" if firmware_key == "rrf_duet_5axis" else "M107"
    match = re.search(r"S([+-]?(?:\d+(?:\.\d*)?|\.\d+))", code)
    raw_s = 255.0 if match is None else float(match.group(1))
    if firmware_key == "rrf_duet_5axis":
        frac = raw_s if raw_s <= 1.0 else raw_s / 255.0
        return f"M106 P0 S{max(0.0, min(1.0, frac)):.2f}"
    pwm = round(raw_s * 255.0) if (0.0 < raw_s <= 1.0) else round(raw_s)
    return f"M106 S{max(0, min(255, pwm))}"


def _convert_e_value(raw_e: float, state: _ModalState, target_mode: str) -> float:
    if state.src_e_mode == "relative":
        de = raw_e
        state.src_e_abs += de
    else:
        de = raw_e - state.src_e_abs
        state.src_e_abs = raw_e
    if target_mode == "absolute":
        state.out_e_abs += de
        return state.out_e_abs
    return de


def _update_modal_from_words(words: dict[str, float], state: _ModalState) -> None:
    for key, attr in (("X", "x"), ("Y", "y"), ("Z", "z"), ("U", "u"), ("V", "v"), ("W", "w")):
        if key in words:
            setattr(state, attr, words[key])
    if any(k in words for k in ("U", "V", "W")):
        state.has_uvw_seen = True
    if "A" in words:
        state.tilt = words["A"]
    elif "B" in words:
        state.tilt = words["B"]
    if "C" in words:
        state.platter = words["C"]
    state.max_z = max(state.max_z, state.z)
    state.max_r_xy = max(state.max_r_xy, math.hypot(state.x, state.y))
    state.seen_motion = True


def _format_pure_ef_line(
    cmd: str,
    words: dict[str, float],
    comment: str,
    state: _ModalState,
    config: HardwareOutputConfig,
) -> str:
    parts = [cmd]
    if "E" in words:
        parts.append(f"E{_convert_e_value(words['E'], state, config.extrusion_mode):.6f}")
    if "F" in words:
        parts.append(f"F{words['F']:.1f}")
    line = " ".join(parts)
    return f"{line} ; {comment.strip()}" if comment.strip() else line


def _resolve_robot_tcp_rpy(
    words: dict[str, float],
    state: _ModalState,
    machine_profile: Any | None,
) -> tuple[tuple[float, float, float], float, float, float, tuple[float, ...]]:
    from ..kinematics.robot_arm import (
        build_tool_frame, extract_robot_geometry, robot_arm_fk_matrices,
        robot_arm_fk_tcp, solve_robot_arm_pose, tool_rpy_deg,
    )
    from .arch_transpiler import reconstruct_workpiece_pose
    import numpy as np

    geom = extract_robot_geometry(machine_profile)
    has_uvw = any(k in words for k in ("U", "V", "W"))
    prev_j = state.robot_joints_deg if len(state.robot_joints_deg) == 3 else (0.0, 0.0, 0.0)
    if has_uvw or (state.src_arch == "robotic_arm_6axis" and state.has_uvw_seen):
        j4_d, j5_d, j6_d = words.get("A", prev_j[0]), words.get("B", prev_j[1]), words.get("C", prev_j[2])
        state.robot_joints_deg = (j4_d, j5_d, j6_d)
        j_rad = {
            "J1": math.radians(state.u), "J2": math.radians(state.v), "J3": math.radians(state.w),
            "J4": math.radians(j4_d), "J5": math.radians(j5_d), "J6": math.radians(j6_d),
        }
        tip, _down = robot_arm_fk_tcp(j_rad, geom, state.src_tool_len_mm)
        rx_d, ry_d, rz_d = tool_rpy_deg(robot_arm_fk_matrices(j_rad, geom)["tool_flange"][:3, :3])
        return tip, rx_d, ry_d, rz_d, tuple(math.degrees(j_rad[f"J{i}"]) for i in range(1, 7))
    if state.src_arch == "robotic_arm_6axis":
        rx_d, ry_d, rz_d = words.get("A", prev_j[0]), words.get("B", prev_j[1]), words.get("C", prev_j[2])
        state.robot_joints_deg = (rx_d, ry_d, rz_d)
        tip = (state.x, state.y, state.z)
        _, up_wp = reconstruct_workpiece_pose(
            "robotic_arm_6axis", state.x, state.y, state.z, 0.0, 0.0,
            state.src_tool_len_mm, state.src_pivot_arm_mm,
            robot_j456_deg=(rx_d, ry_d, rz_d), machine_profile=machine_profile,
        )
        j_rad, _, _ = solve_robot_arm_pose(tip, (-up_wp[0], -up_wp[1], -up_wp[2]), geom, tool_length_mm=state.src_tool_len_mm)
        return tip, rx_d, ry_d, rz_d, tuple(math.degrees(j_rad[f"J{i}"]) for i in range(1, 7))
    eff_tool = state.src_tool_len_mm if (state.has_explicit_arch or state.has_src_tool_len) else 0.0
    tip, up_wp = reconstruct_workpiece_pose(
        state.src_arch, state.x, state.y, state.z, state.tilt, state.platter,
        eff_tool, state.src_pivot_arm_mm, machine_profile=machine_profile,
    )
    # Canonical AC downward vector is (-sin(A)*sin(C), -sin(A)*cos(C), -cos(A)).
    down = np.array([-up_wp[0], -up_wp[1], -up_wp[2]], dtype=np.float64)
    rx_d, ry_d, rz_d = tool_rpy_deg(build_tool_frame(np.array(tip, dtype=np.float64), down, geom))
    j_rad, _, _ = solve_robot_arm_pose(
        tip, (float(down[0]), float(down[1]), float(down[2])), geom, tool_length_mm=eff_tool
    )
    return tip, rx_d, ry_d, rz_d, tuple(math.degrees(j_rad[f"J{i}"]) for i in range(1, 7))


def _format_robot_motion_line(
    cmd: str,
    words: dict[str, float],
    comment: str,
    state: _ModalState,
    config: HardwareOutputConfig,
    machine_profile: Any | None,
) -> str:
    """Emit industrial 6-axis Robot AM Cartesian TCP + RPY (A/B/C deg) + joint comment."""
    if not any(k in words for k in ("X", "Y", "Z", "U", "V", "W", "A", "B", "C")):
        return _format_pure_ef_line(cmd, words, comment, state, config)
    tip, rx_d, ry_d, rz_d, j_deg = _resolve_robot_tcp_rpy(words, state, machine_profile)
    parts = [
        cmd, f"X{tip[0]:.4f}", f"Y{tip[1]:.4f}", f"Z{tip[2]:.4f}",
        f"A{rx_d:.3f}", f"B{ry_d:.3f}", f"C{rz_d:.3f}",
    ]
    state.last_robot_tip, state.max_z = tip, max(state.max_z, tip[2])
    state.max_r_xy = max(state.max_r_xy, math.hypot(tip[0], tip[1]))
    if "E" in words:
        parts.append(f"E{_convert_e_value(words['E'], state, config.extrusion_mode):.6f}")
    if "F" in words:
        parts.append(f"F{words['F']:.1f}")
    j_note = "JOINTS_DEG " + " ".join(f"J{i}={v:.2f}" for i, v in enumerate(j_deg, start=1))
    full_comment = f"{j_note} | {comment.strip()}" if comment.strip() else j_note
    return f"{' '.join(parts)} ; {full_comment}"


def _append_xyz_words(
    out_parts: list[str],
    words: dict[str, float],
    state: _ModalState,
    config: HardwareOutputConfig,
    arch: str,
) -> None:
    has_xyz = any(k in words for k in ("X", "Y", "Z"))
    has_tilt = "A" in words or "B" in words
    if arch == "head_table_bc" and state.src_arch != "head_table_bc" and (has_xyz or has_tilt):
        b_rad = math.radians(state.tilt)
        arm = float(config.head_pivot_arm_mm)
        state.out_x = state.x + arm * math.sin(b_rad)
        state.out_y = state.y
        state.out_z = state.z + arm * (math.cos(b_rad) - 1.0)
        out_parts.extend([f"X{state.out_x:.4f}", f"Y{state.out_y:.4f}", f"Z{state.out_z:.4f}"])
    else:
        for ax, val in (("X", state.x), ("Y", state.y), ("Z", state.z)):
            if ax in words:
                out_parts.append(f"{ax}{val:.4f}")
        state.out_x, state.out_y, state.out_z = state.x, state.y, state.z


def _format_cross_arch_motion_line(
    cmd: str,
    words: dict[str, float],
    comment: str,
    state: _ModalState,
    config: HardwareOutputConfig,
    arch: str,
    machine_profile: Any | None,
) -> str:
    from .arch_transpiler import reconstruct_workpiece_pose, transpile_pose_between_archs

    prev_out = (state.out_x, state.out_y, state.out_z, state.out_tilt, state.out_platter)
    prev_wp = state.prev_wp
    has_uvw = any(k in words for k in ("U", "V", "W"))
    if state.src_arch == "robotic_arm_6axis" and not has_uvw and not state.has_uvw_seen:
        prev_j = state.robot_joints_deg if len(state.robot_joints_deg) == 3 else (0.0, 0.0, 0.0)
        state.robot_joints_deg = (words.get("A", prev_j[0]), words.get("B", prev_j[1]), words.get("C", prev_j[2]))
    j456 = state.robot_joints_deg if len(state.robot_joints_deg) == 3 else (0.0, 0.0, 0.0)
    eff_len = state.src_tool_len_mm if (state.has_explicit_arch or state.has_src_tool_len) else 0.0
    p_wp, _up_wp = reconstruct_workpiece_pose(
        state.src_arch, state.x, state.y, state.z, state.tilt, state.platter,
        eff_len, state.src_pivot_arm_mm, has_uvw=has_uvw or state.has_uvw_seen,
        uvw_deg=(state.u, state.v, state.w), robot_j456_deg=j456, machine_profile=machine_profile,
    )
    tx, ty, tz, tt, tp = transpile_pose_between_archs(
        state.src_arch, arch, state.x, state.y, state.z, state.tilt, state.platter,
        eff_len, state.src_pivot_arm_mm, float(config.head_pivot_arm_mm),
        (state.out_tilt, state.out_platter), has_uvw=has_uvw or state.has_uvw_seen,
        uvw_deg=(state.u, state.v, state.w), robot_j456_deg=j456, machine_profile=machine_profile,
    )
    state.out_x, state.out_y, state.out_z, state.out_tilt, state.out_platter = tx, ty, tz, tt, tp
    state.prev_wp = p_wp
    w1, w2 = _resolve_rotary_words(config, arch)
    out_parts = [cmd, f"X{tx:.4f}", f"Y{ty:.4f}", f"Z{tz:.4f}"]
    if arch != "cartesian":
        out_parts.extend([f"{w1}{tt * config.rotary_sign_1:.4f}", f"{w2}{tp * config.rotary_sign_2:.4f}"])
    if "E" in words:
        out_parts.append(f"E{_convert_e_value(words['E'], state, config.extrusion_mode):.6f}")
    if "F" in words:
        f_out = _normalize_feed(
            words["F"], state, prev_out[0], prev_out[1], prev_out[2], prev_out[3], prev_out[4],
            config, machine_profile=machine_profile, prev_wp=prev_wp, curr_wp=p_wp,
        )
        out_parts.append(f"F{f_out:.1f}")
    line = " ".join(out_parts)
    return f"{line} ;{comment}" if comment else line


def _transform_motion_line(
    cmd: str,
    words: dict[str, float],
    comment: str,
    state: _ModalState,
    config: HardwareOutputConfig,
    arch: str,
    machine_profile: Any | None = None,
) -> str:
    from .arch_transpiler import is_cross_arch

    prev_x, prev_y, prev_z = state.x, state.y, state.z
    prev_t, prev_p = state.tilt, state.platter
    prev_wp = state.prev_wp
    _update_modal_from_words(words, state)
    if arch == "robotic_arm_6axis" or config.firmware_key == "robot_6axis_am":
        return _format_robot_motion_line(cmd, words, comment, state, config, machine_profile)
    if is_cross_arch(state.src_arch, arch, state.has_explicit_arch):
        return _format_cross_arch_motion_line(cmd, words, comment, state, config, arch, machine_profile)
    out_parts = [cmd]
    _append_xyz_words(out_parts, words, state, config, arch)
    w1, w2 = _resolve_rotary_words(config, arch)
    if "A" in words or "B" in words:
        out_parts.append(f"{w1}{state.tilt * config.rotary_sign_1:.4f}")
    if "C" in words:
        out_parts.append(f"{w2}{state.platter * config.rotary_sign_2:.4f}")
    state.out_tilt, state.out_platter = state.tilt, state.platter
    if "E" in words:
        out_parts.append(f"E{_convert_e_value(words['E'], state, config.extrusion_mode):.6f}")
    if "F" in words:
        f_out = _normalize_feed(
            words["F"], state, prev_x, prev_y, prev_z, prev_t, prev_p, config,
            machine_profile=machine_profile, prev_wp=prev_wp, curr_wp=None,
        )
        out_parts.append(f"F{f_out:.1f}")
    line = " ".join(out_parts)
    return f"{line} ;{comment}" if comment else line


def _rotary_vel_limits_deg_s(machine_profile: Any | None) -> tuple[float, float, float]:
    lin_v, t_v, c_v = 180.0, 90.0, 120.0
    for j in getattr(machine_profile, "joints", ()) or ():
        mv = getattr(j, "max_velocity", None)
        if not isinstance(mv, int | float) or mv <= 1.0e-6:
            continue
        jid = getattr(j, "joint_id", "")
        if jid in ("X", "Y", "Z"):
            lin_v = min(lin_v, float(mv))
        elif jid in ("A", "B"):
            t_v = math.degrees(float(mv))
        elif jid == "C":
            c_v = math.degrees(float(mv))
    return lin_v, t_v, c_v


def _normalize_feed(
    feed: float,
    state: _ModalState,
    prev_x: float,
    prev_y: float,
    prev_z: float,
    prev_t: float,
    prev_p: float,
    config: HardwareOutputConfig,
    *,
    machine_profile: Any | None = None,
    prev_wp: tuple[float, float, float] | None = None,
    curr_wp: tuple[float, float, float] | None = None,
) -> float:
    if feed <= 0.0:
        return feed
    dx, dy, dz = state.out_x - prev_x, state.out_y - prev_y, state.out_z - prev_z
    dt_deg, dp_deg = state.tilt - prev_t, state.platter - prev_p
    ds_fw = math.sqrt(dx * dx + dy * dy + dz * dz + dt_deg * dt_deg + dp_deg * dp_deg)
    # Convert incoming G93 inverse-time feedrate (min^-1 -> dt = 60/F) to G94 mm/min.
    if state.src_feed_mode == "G93" and config.firmware_key != "own_ac_reference":
        dt_g93 = 60.0 / feed
        if ds_fw <= 1.0e-9 or dt_g93 <= 1.0e-9:
            return feed
        return min(99999.0, max(1.0, 60.0 * ds_fw / dt_g93))
    if not config.normalize_5axis_feedrate or state.src_feed_mode == "G93":
        return feed
    if abs(dt_deg) < 1.0e-6 and abs(dp_deg) < 1.0e-6:
        return feed
    if prev_wp is not None and curr_wp is not None:
        ds_tcp = math.dist(prev_wp, curr_wp)
    else:
        ds_tcp = math.sqrt(dx * dx + dy * dy + dz * dz)
    v_surf = max(1.0e-3, feed / 60.0)
    lin_v, t_v, c_v = _rotary_vel_limits_deg_s(machine_profile)
    ds_lin = math.sqrt(dx * dx + dy * dy + dz * dz)
    dt_target = max(
        ds_tcp / v_surf,
        ds_lin / max(1.0e-3, lin_v),
        abs(dt_deg) / max(1.0e-3, t_v),
        abs(dp_deg) / max(1.0e-3, c_v),
    )
    if dt_target <= 1.0e-9 or ds_fw <= 1.0e-9:
        return feed
    return min(99999.0, max(1.0, 60.0 * ds_fw / dt_target))


def _is_canonical_identity(config: HardwareOutputConfig, arch: str) -> bool:
    return (
        config.firmware_key == "own_ac_reference"
        and arch not in ("head_table_bc", "robotic_arm_6axis")
        and config.rotary_word_1 == "A"
        and config.rotary_word_2 == "C"
        and config.rotary_sign_1 == 1.0
        and config.rotary_sign_2 == 1.0
        and config.extrusion_mode == "relative"
    )


def _handle_feed_mode(
    head: str, raw: str, state: _ModalState, firmware_key: str = "klipper_5axis"
) -> tuple[bool, str | None]:
    if head == "G93":
        state.src_feed_mode = "G93"
        # Convert G93 inverse-time to G94 for Klipper/RRF/Marlin/Robot firmwares.
        return True, (raw if firmware_key == "own_ac_reference" else None)
    if head == "G94":
        was_g93 = state.src_feed_mode == "G93"
        state.src_feed_mode = "G94"
        return True, (raw if (was_g93 and firmware_key == "own_ac_reference") else None)
    return False, None


def _should_skip_line(head: str, stripped: str, state: _ModalState, config: HardwareOutputConfig) -> bool:
    if not state.seen_motion and config.firmware_key != "own_ac_reference" and head in _PREAMBLE_HEAT_CODES:
        return True
    if (not state.seen_motion and stripped in _PREAMBLE_SKIP) or stripped in _FOOTER_SKIP:
        if stripped in ("M82", "M83"):
            state.src_e_mode = "absolute" if stripped == "M82" else "relative"
        return True
    return False


def _parse_motion_words(body: str) -> dict[str, float]:
    """Fast space-delimited G-code word parser with regex fallback."""
    words: dict[str, float] = {}
    for tok in body.split():
        if len(tok) < 2:
            return {m.group(1): float(m.group(2)) for m in _WORD_RE.finditer(body)}
        try:
            words[tok[0]] = float(tok[1:])
        except ValueError:
            return {m.group(1): float(m.group(2)) for m in _WORD_RE.finditer(body)}
    return words


def _can_emit_verbatim_motion(
    raw: str,
    code: str,
    words: dict[str, float],
    state: _ModalState,
    config: HardwareOutputConfig,
    arch: str,
    prev_t: float,
    prev_p: float,
) -> bool:
    from .arch_transpiler import is_cross_arch

    if is_cross_arch(state.src_arch, arch, state.has_explicit_arch):
        return False
    identity = (
        arch not in ("head_table_bc", "robotic_arm_6axis")
        and config.firmware_key != "robot_6axis_am"
        and (config.extrusion_mode, state.src_e_mode) == ("relative", "relative")
        and (config.rotary_word_1, config.rotary_word_2, config.rotary_sign_1, config.rotary_sign_2)
        == ("A", "C", 1.0, 1.0)
    )
    if not (state.seen_motion and identity) or "B" in words or code != code.upper() or not raw.startswith("G"):
        return False
    if state.src_feed_mode == "G93":
        return False
    if not config.normalize_5axis_feedrate or "F" not in words:
        return True
    return abs(state.tilt - prev_t) < 1e-6 and abs(state.platter - prev_p) < 1e-6


def _transpile_line(
    raw: str,
    state: _ModalState,
    config: HardwareOutputConfig,
    arch: str,
    machine_profile: Any | None = None,
) -> str | None:
    if not raw or raw[0] == ";":
        return raw
    code, sep, comment = raw.partition(";")
    stripped = code.strip().upper()
    if not stripped:
        return raw
    head = stripped.split()[0]
    handled, emitted = _handle_feed_mode(head, raw, state, config.firmware_key)
    if handled:
        return emitted
    if _should_skip_line(head, stripped, state, config):
        return None
    if stripped == "G92 E0":
        state.src_e_abs = state.out_e_abs = 0.0
        return "G92 E0"
    if stripped.startswith(("M106", "M107")):
        return _format_fan_line(stripped, config.firmware_key)
    if head in ("G0", "G1"):
        prev_t, prev_p = state.tilt, state.platter
        words = _parse_motion_words(stripped[len(head) :])
        if _can_emit_verbatim_motion(raw, code, words, state, config, arch, prev_t, prev_p):
            _update_modal_from_words(words, state)
            return raw
        return _transform_motion_line(
            head, words, comment if sep else "", state, config, arch, machine_profile
        )
    return raw


def _sniff_source_metadata(gcode_text: str) -> tuple[str, float]:
    """Extract source ``MACHINE_ARCHITECTURE`` and ``TOOL_LENGTH_MM`` from header comments."""
    from .arch_transpiler import sniff_source_metadata

    meta = sniff_source_metadata(gcode_text)
    return meta.src_arch, meta.tool_length_mm


def _init_modal_state(gcode_text: str, config: HardwareOutputConfig) -> _ModalState:
    from .arch_transpiler import sniff_source_metadata

    meta = sniff_source_metadata(gcode_text)
    return _ModalState(
        src_arch=meta.src_arch,
        src_tool_len_mm=meta.tool_length_mm,
        src_pivot_arm_mm=(
            meta.pivot_arm_mm if meta.pivot_arm_mm is not None else float(config.head_pivot_arm_mm)
        ),
        has_explicit_arch=meta.has_explicit_arch,
        has_src_tool_len=meta.has_tool_length,
    )


def _check_export_cancel(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        from .indexed_tube import GenerationCancelled

        raise GenerationCancelled("Export cancelled")


def transpile_gcode_for_hardware(
    gcode_text: str,
    machine_profile: Any | None,
    config: HardwareOutputConfig,
) -> str:
    """Convert canonical G-code into firmware- and machine-specific G-code in one pass."""
    arch = infer_machine_architecture(machine_profile, config)
    if _is_canonical_identity(config, arch):
        return gcode_text

    state = _init_modal_state(gcode_text, config)
    out: list[str] = _build_header(machine_profile, config, arch, tool_length_mm=state.src_tool_len_mm)
    append = out.append
    for raw_line in io.StringIO(gcode_text):
        emitted = _transpile_line(raw_line.rstrip("\r\n"), state, config, arch, machine_profile)
        if emitted is not None:
            append(emitted)
    out.extend(_build_footer(config, state, arch=arch, machine_profile=machine_profile))
    return "\n".join(out) + "\n"


def write_transpiled_gcode_streaming(
    path: Path,
    gcode_text: str,
    machine_profile: Any | None,
    config: HardwareOutputConfig,
    *,
    cancelled: Callable[[], bool] | None = None,
    progress_callback: Callable[[int, str, str], None] | None = None,
    stage_title: str = "⚙ [1/5] Writing ready-to-print G-code file...",
    base_pct: int = 2,
    span_pct: int = 14,
) -> None:
    """Stream-transpile G-code straight to disk in O(1) RAM with cancel & progress."""
    from .artifact_io import write_gcode_streaming

    arch = infer_machine_architecture(machine_profile, config)
    if _is_canonical_identity(config, arch) or gcode_text[:128].lstrip().startswith("; FIRMWARE_DIALECT "):
        write_gcode_streaming(
            path, gcode_text, cancelled=cancelled, progress_callback=progress_callback,
            stage_title=stage_title, base_pct=base_pct, span_pct=span_pct,
        )
        return
    state = _init_modal_state(gcode_text, config)
    total_chars = max(1, len(gcode_text))
    total_mb = total_chars / (1024.0 * 1024.0)
    if progress_callback is not None:
        progress_callback(base_pct, stage_title, f"Writing {path.name} (~{total_mb:.1f} MB)...")
    buf: list[str] = _build_header(machine_profile, config, arch, tool_length_mm=state.src_tool_len_mm)
    consumed = 0
    with path.open("w", encoding="utf-8", newline="\n", buffering=1024 * 1024) as stream:
        for idx, raw_line in enumerate(io.StringIO(gcode_text), start=1):
            consumed += len(raw_line)
            emitted = _transpile_line(raw_line.rstrip("\r\n"), state, config, arch, machine_profile)
            if emitted is not None:
                buf.append(emitted)
            if len(buf) >= 4000:
                stream.write("\n".join(buf) + "\n")
                buf.clear()
            if idx % 25_000 == 0:
                _check_export_cancel(cancelled)
                if progress_callback is not None:
                    frac = min(1.0, consumed / total_chars)
                    pct = base_pct + int(span_pct * frac)
                    progress_callback(pct, stage_title, f"Writing {path.name}: {frac * total_mb:.1f} / {total_mb:.1f} MB...")
        buf.extend(_build_footer(config, state, arch=arch, machine_profile=machine_profile))
        if buf:
            stream.write("\n".join(buf) + "\n")
    if progress_callback is not None:
        progress_callback(base_pct + span_pct, stage_title, f"{path.name} written ({total_mb:.1f} MB)")


def build_sample_gcode_preview(
    machine_profile: Any | None,
    config: HardwareOutputConfig,
) -> str:
    """Return a concise live preview showing how Machine + Firmware shape exported G-code."""
    sample = "\n".join(
        [
            "G21",
            "G90",
            "M83",
            "G94",
            "G92 E0",
            "G0 X0.000 Y0.000 Z28.000 A0.000 C0.000 F3600",
            "M106 S255",
            "G1 X12.000 Y4.000 Z20.000 A15.000 C20.000 E0.420000 F1800",
            "G1 X16.000 Y6.000 Z20.000 A15.000 C30.000 E0.210000 F1800",
            "M400",
            "M2",
        ]
    )
    return transpile_gcode_for_hardware(sample, machine_profile, config).strip()


__all__ = [
    "build_sample_gcode_preview",
    "transpile_gcode_for_hardware",
    "write_transpiled_gcode_streaming",
]
