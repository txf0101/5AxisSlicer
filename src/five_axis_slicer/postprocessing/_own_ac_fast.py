"""Pre-validated affine axis encoder and fast single-pass OwnAC G-code helpers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import math
from typing import Any

from ..manufacturing.machine import MachineProfile

CompiledAxisSpec = tuple[str, str, float, str, float, float]


def compile_axis_specs(machine: MachineProfile) -> tuple[CompiledAxisSpec, ...]:
    """Validate once and return sorted (word, jid, zero_offset, output_unit, scale, offset)."""
    specs: list[CompiledAxisSpec] = []
    for joint in machine.joints:
        axis = joint.post_axis_map
        if axis is None:
            raise ValueError(f"joint has no controller mapping: {joint.joint_id}")
        errors = axis.validation_errors(joint.joint_type)
        if errors:
            raise ValueError(", ".join(errors))
        specs.append(
            (
                axis.word,
                joint.joint_id,
                float(joint.zero_offset),
                axis.output_unit,
                float(axis.scale),
                float(axis.offset),
            )
        )
    specs.sort(key=lambda item: item[0])
    return tuple(specs)


def encode_compiled_value(
    raw: float, zero_offset: float, output_unit: str, scale: float, offset: float
) -> float:
    """Bit-identical replacement for PostAxisMap.encode(joint.effective_position(raw))."""
    val = float(raw) + zero_offset
    if not math.isfinite(val):
        raise ValueError("axis value must be finite")
    if output_unit == "inch":
        val /= 25.4
    elif output_unit == "deg":
        val = math.degrees(val)
    return val * scale + offset


def format_g1_move(
    point: Any,
    joint_positions: Mapping[str, float],
    specs: tuple[CompiledAxisSpec, ...],
    inv_area: float,
) -> str:
    """Format one G1 motion line with exact parity to postprocess_own_ac."""
    if len(specs) == 5 and all(spec[1] in joint_positions for spec in specs):
        w0, j0, z0, u0, s0, o0 = specs[0]
        w1, j1, z1, u1, s1, o1 = specs[1]
        w2, j2, z2, u2, s2, o2 = specs[2]
        w3, j3, z3, u3, s3, o3 = specs[3]
        w4, j4, z4, u4, s4, o4 = specs[4]
        v0 = encode_compiled_value(joint_positions[j0], z0, u0, s0, o0)
        v1 = encode_compiled_value(joint_positions[j1], z1, u1, s1, o1)
        v2 = encode_compiled_value(joint_positions[j2], z2, u2, s2, o2)
        v3 = encode_compiled_value(joint_positions[j3], z3, u3, s3, o3)
        v4 = encode_compiled_value(joint_positions[j4], z4, u4, s4, o4)
        feed = point.feedrate_mm_min or 1.0
        if point.point_type == "deposition":
            return (
                f"G1 {w0}{v0:.6f} {w1}{v1:.6f} {w2}{v2:.6f} {w3}{v3:.6f} {w4}{v4:.6f}"
                f" E{point.material_volume_mm3 * inv_area:.12f} F{feed:.6f}"
            )
        return f"G1 {w0}{v0:.6f} {w1}{v1:.6f} {w2}{v2:.6f} {w3}{v3:.6f} {w4}{v4:.6f} F{feed:.6f}"
    words = " ".join(
        f"{w}{encode_compiled_value(joint_positions[jid], zoff, unit, scale, off):.6f}"
        for w, jid, zoff, unit, scale, off in specs
        if jid in joint_positions
    )
    e_word = (
        f" E{point.material_volume_mm3 * inv_area:.12f}"
        if point.point_type == "deposition"
        else ""
    )
    return f"G1 {words}{e_word} F{(point.feedrate_mm_min or 1.0):.6f}"


def check_point_words(
    stripped: str,
    point: Any,
    joint_positions: Mapping[str, float],
    specs: tuple[CompiledAxisSpec, ...],
    inv_area: float,
    tolerance: float,
    parse_g1: Callable[[str], dict[str, float] | None],
) -> list[str]:
    """Verify one G1 line against expected point values; returns issue codes."""
    words = parse_g1(stripped)
    if words is None:
        return [f"{point.point_id}:invalid_motion"]
    out: list[str] = []
    for word, jid, zoff, unit, scale, off in specs:
        if jid not in joint_positions:
            continue
        expected_val = encode_compiled_value(joint_positions[jid], zoff, unit, scale, off)
        actual_val = words.get(word)
        if actual_val is None or abs(actual_val - expected_val) > tolerance:
            out.append(f"{point.point_id}:{word}")
    if point.point_type == "deposition":
        expected_e = point.material_volume_mm3 * inv_area
        actual_e = words.get("E")
        if actual_e is None or abs(actual_e - expected_e) > max(tolerance, abs(expected_e) * 1e-9):
            out.append(f"{point.point_id}:E")
    elif "E" in words:
        out.append(f"{point.point_id}:unexpected_e")
    expected_feed = point.feedrate_mm_min or 1.0
    actual_f = words.get("F")
    if actual_f is None or abs(actual_f - expected_feed) > tolerance:
        out.append(f"{point.point_id}:F")
    return out


__all__ = [
    "CompiledAxisSpec",
    "check_point_words",
    "compile_axis_specs",
    "encode_compiled_value",
    "format_g1_move",
]
