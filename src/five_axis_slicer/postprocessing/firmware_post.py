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

import math
import re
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
    src_e_mode: str = "relative"
    src_feed_mode: str = "G94"
    src_e_abs: float = 0.0
    out_e_abs: float = 0.0
    seen_motion: bool = False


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
) -> list[str]:
    spec = FIRMWARE_SPECS.get(config.firmware_key, FIRMWARE_SPECS["klipper_5axis"])
    ext_cmd = "M82 ; absolute extrusion" if config.extrusion_mode == "absolute" else "M83 ; relative extrusion"
    vel, acc = _machine_velocity_accel(machine_profile)
    w1, w2 = _resolve_rotary_words(config, arch)
    header = [
        f"; FIRMWARE_DIALECT {spec.key}",
        f"; MACHINE_ARCHITECTURE {arch}",
        f"; ROTARY_AXES {w1}({config.rotary_sign_1:+.0f}), {w2}({config.rotary_sign_2:+.0f})",
        _rotary_limits_comment(machine_profile, w1, w2),
        "G21 ; millimetres",
        "G90 ; absolute positioning",
        ext_cmd,
        "G92 E0 ; reset extruder",
    ]
    noz = int(round(config.nozzle_temp_c))
    bed = int(round(config.bed_temp_c))
    if spec.key == "klipper_5axis":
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
    if "X" in words:
        state.x = words["X"]
    if "Y" in words:
        state.y = words["Y"]
    if "Z" in words:
        state.z = words["Z"]
    if "A" in words:
        state.tilt = words["A"]
    elif "B" in words:
        state.tilt = words["B"]
    if "C" in words:
        state.platter = words["C"]
    state.seen_motion = True


def _transform_motion_line(
    cmd: str,
    words: dict[str, float],
    comment: str,
    state: _ModalState,
    config: HardwareOutputConfig,
    arch: str,
) -> str:
    prev_x, prev_y, prev_z = state.x, state.y, state.z
    prev_t, prev_p = state.tilt, state.platter
    _update_modal_from_words(words, state)

    out_parts = [cmd]
    has_xyz = any(k in words for k in ("X", "Y", "Z"))
    has_tilt = "A" in words or "B" in words
    if arch == "head_table_bc" and (has_xyz or has_tilt):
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

    w1, w2 = _resolve_rotary_words(config, arch)
    if has_tilt:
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
        and arch != "head_table_bc"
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


def _transpile_line(
    raw: str,
    state: _ModalState,
    config: HardwareOutputConfig,
    arch: str,
) -> str | None:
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
        words = {m.group(1): float(m.group(2)) for m in _WORD_RE.finditer(stripped[len(head) :])}
        return _transform_motion_line(head, words, comment if sep else "", state, config, arch)
    return raw


def transpile_gcode_for_hardware(
    gcode_text: str,
    machine_profile: Any | None,
    config: HardwareOutputConfig,
) -> str:
    """Convert canonical G-code into firmware- and machine-specific G-code in one pass."""
    arch = infer_machine_architecture(machine_profile, config)
    if _is_canonical_identity(config, arch):
        return gcode_text

    state = _ModalState()
    out: list[str] = _build_header(machine_profile, config, arch)
    for raw in gcode_text.splitlines():
        emitted = _transpile_line(raw, state, config, arch)
        if emitted is not None:
            out.append(emitted)
    out.extend(_build_footer(config, state))
    return "\n".join(out) + "\n"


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


__all__ = ["build_sample_gcode_preview", "transpile_gcode_for_hardware"]
