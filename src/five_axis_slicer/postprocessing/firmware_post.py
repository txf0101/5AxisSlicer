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
    robot_joints_deg: tuple[float, ...] = ()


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


def _build_footer(config: HardwareOutputConfig, state: _ModalState | None = None) -> list[str]:
    key = config.firmware_key
    restore_g94 = ["G94"] if (state is not None and state.src_feed_mode == "G93") else []
    if key == "robot_6axis_am":
        return ["M400", "M107", "M104 S0", "M140 S0", *restore_g94, "M2"]
    if key == "klipper_5axis":
        return ["M400", "M107", "TURN_OFF_HEATERS", *restore_g94, "G91", "G1 Z10 F1200", "G90", "M84"]
    if key == "rrf_duet_5axis":
        return ["M400", "M106 P0 S0.00", "G10 P0 S0 R0", "M140 S0", *restore_g94, "G91", "G1 Z10 F1200", "G90", "M84", "M0"]
    if key == "marlin_5axis":
        return ["M400", "M107", "M104 S0", "M140 S0", *restore_g94, "G91", "G1 Z10 F1200", "G90", "M84"]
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
    if "A" in words:
        state.tilt = words["A"]
    elif "B" in words:
        state.tilt = words["B"]
    if "C" in words:
        state.platter = words["C"]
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

    from ..kinematics.robot_arm import (
        build_tool_frame, extract_robot_geometry, robot_arm_fk_matrices,
        robot_arm_fk_tcp, solve_robot_arm_pose, tool_rpy_deg,
    )
    import numpy as np

    geom = extract_robot_geometry(machine_profile)
    has_uvw = any(k in words for k in ("U", "V", "W"))
    if has_uvw or state.src_arch == "robotic_arm_6axis":
        prev_j4, prev_j5, prev_j6 = (
            state.robot_joints_deg if len(state.robot_joints_deg) == 3 else (0.0, 0.0, 0.0)
        )
        j4_d, j5_d, j6_d = words.get("A", prev_j4), words.get("B", prev_j5), words.get("C", prev_j6)
        state.robot_joints_deg = (j4_d, j5_d, j6_d)
        j_rad = {
            "J1": math.radians(state.u), "J2": math.radians(state.v), "J3": math.radians(state.w),
            "J4": math.radians(j4_d), "J5": math.radians(j5_d), "J6": math.radians(j6_d),
        }
        tip, _down = robot_arm_fk_tcp(j_rad, geom, state.src_tool_len_mm)
        r_tool = robot_arm_fk_matrices(j_rad, geom)["tool_flange"][:3, :3]
        rx_d, ry_d, rz_d = tool_rpy_deg(r_tool)
        j_deg = tuple(math.degrees(j_rad[f"J{i}"]) for i in range(1, 7))
    else:
        tip = (state.x, state.y, state.z)
        a_r, c_r = math.radians(state.tilt), math.radians(state.platter)
        # Convert AC canonical tilt/azimuth to downward vector in workpiece frame.
        down = np.array([math.sin(c_r) * math.sin(a_r), math.cos(c_r) * math.sin(a_r), -math.cos(a_r)], dtype=np.float64)
        r_tool = build_tool_frame(np.array(tip, dtype=np.float64), down, geom)
        rx_d, ry_d, rz_d = tool_rpy_deg(r_tool)
        j_rad, _, _ = solve_robot_arm_pose(tip, (float(down[0]), float(down[1]), float(down[2])), geom, tool_length_mm=state.src_tool_len_mm)
        j_deg = tuple(math.degrees(j_rad[f"J{i}"]) for i in range(1, 7))

    parts = [
        cmd,
        f"X{tip[0]:.4f}", f"Y{tip[1]:.4f}", f"Z{tip[2]:.4f}",
        f"A{rx_d:.3f}", f"B{ry_d:.3f}", f"C{rz_d:.3f}",
    ]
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
        out_parts.extend([
            f"X{state.x + arm * math.sin(b_rad):.4f}",
            f"Y{state.y:.4f}",
            f"Z{state.z + arm * (math.cos(b_rad) - 1.0):.4f}",
        ])
    else:
        for ax, val in (("X", state.x), ("Y", state.y), ("Z", state.z)):
            if ax in words:
                out_parts.append(f"{ax}{val:.4f}")


def _transform_motion_line(
    cmd: str,
    words: dict[str, float],
    comment: str,
    state: _ModalState,
    config: HardwareOutputConfig,
    arch: str,
    machine_profile: Any | None = None,
) -> str:
    prev_x, prev_y, prev_z = state.x, state.y, state.z
    prev_t, prev_p = state.tilt, state.platter
    _update_modal_from_words(words, state)
    if arch == "robotic_arm_6axis" or config.firmware_key == "robot_6axis_am":
        return _format_robot_motion_line(cmd, words, comment, state, config, machine_profile)
    out_parts = [cmd]
    _append_xyz_words(out_parts, words, state, config, arch)
    w1, w2 = _resolve_rotary_words(config, arch)
    if "A" in words or "B" in words:
        out_parts.append(f"{w1}{state.tilt * config.rotary_sign_1:.4f}")
    if "C" in words:
        out_parts.append(f"{w2}{state.platter * config.rotary_sign_2:.4f}")
    if "E" in words:
        out_parts.append(f"E{_convert_e_value(words['E'], state, config.extrusion_mode):.6f}")
    if "F" in words:
        f_out = _normalize_feed(words["F"], state, prev_x, prev_y, prev_z, prev_t, prev_p, config)
        out_parts.append(f"F{f_out:.1f}")
    line = " ".join(out_parts)
    return f"{line} ;{comment}" if comment else line


def _normalize_feed(
    feed: float,
    state: _ModalState,
    prev_x: float,
    prev_y: float,
    prev_z: float,
    prev_t: float,
    prev_p: float,
    config: HardwareOutputConfig,
) -> float:
    if not config.normalize_5axis_feedrate or feed <= 0.0 or state.src_feed_mode == "G93":
        return feed
    dx, dy, dz = state.x - prev_x, state.y - prev_y, state.z - prev_z
    dt, dp = state.tilt - prev_t, state.platter - prev_p
    if abs(dt) < 1e-6 and abs(dp) < 1e-6:
        return feed
    ds_lin = math.sqrt(dx * dx + dy * dy + dz * dz)
    if ds_lin < 1e-3:
        return feed
    ds_fw = math.sqrt(dx * dx + dy * dy + dz * dz + dt * dt + dp * dp)
    scale = max(0.5, min(4.0, ds_fw / ds_lin))
    return feed * scale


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


def _handle_feed_mode(head: str, raw: str, state: _ModalState) -> tuple[bool, str | None]:
    if head == "G93":
        state.src_feed_mode = "G93"
        return True, raw
    if head == "G94":
        was_g93 = state.src_feed_mode == "G93"
        state.src_feed_mode = "G94"
        return True, (raw if was_g93 else None)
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
    handled, emitted = _handle_feed_mode(head, raw, state)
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
    src_arch = ""
    tool_len = 12.5
    for line in gcode_text[:8192].splitlines()[:40]:
        s = line.strip()
        if not s.startswith(";"):
            continue
        body = s[1:].strip()
        if body.startswith("MACHINE_ARCHITECTURE "):
            src_arch = body.split(None, 1)[1].strip().lower()
        elif body.startswith("CONTROLLER_PROFILE "):
            low = body.lower()
            if "robot-6axis" in low or "robotic_arm" in low:
                src_arch = "robotic_arm_6axis"
            elif "head-table-bc" in low or "head_table_bc" in low:
                src_arch = "head_table_bc"
        elif body.startswith("TOOL_LENGTH_MM "):
            try:
                tool_len = float(body.split(None, 1)[1].strip())
            except ValueError:
                pass
    return src_arch, tool_len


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

    src_arch, src_tool_len = _sniff_source_metadata(gcode_text)
    state = _ModalState(src_arch=src_arch, src_tool_len_mm=src_tool_len)
    out: list[str] = _build_header(machine_profile, config, arch, tool_length_mm=src_tool_len)
    append = out.append
    for raw_line in io.StringIO(gcode_text):
        emitted = _transpile_line(raw_line.rstrip("\r\n"), state, config, arch, machine_profile)
        if emitted is not None:
            append(emitted)
    out.extend(_build_footer(config, state))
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
    src_arch, src_tool_len = _sniff_source_metadata(gcode_text)
    state = _ModalState(src_arch=src_arch, src_tool_len_mm=src_tool_len)
    total_chars = max(1, len(gcode_text))
    total_mb = total_chars / (1024.0 * 1024.0)
    if progress_callback is not None:
        progress_callback(base_pct, stage_title, f"Writing {path.name} (~{total_mb:.1f} MB)...")
    buf: list[str] = _build_header(machine_profile, config, arch, tool_length_mm=src_tool_len)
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
        buf.extend(_build_footer(config, state))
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
            "G0 X0.000 Y0.000 Z5.000 A0.000 C0.000 F3600",
            "M106 S255",
            "G1 X12.000 Y4.000 Z1.200 A25.000 C45.000 E0.420000 F1800",
            "G1 X18.000 Y4.000 Z1.200 A25.000 C55.000 E0.210000 F1800",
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
