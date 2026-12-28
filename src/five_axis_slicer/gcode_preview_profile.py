"""Recognize explicit supported controller and hardware declarations in imported NC."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
from typing import Any

_ROTARY_AXES_RE = re.compile(r"([A-Z])\(([+-]?\d+(?:\.\d+)?)\)")


@dataclass(frozen=True, slots=True)
class GCodeHeaderMetadata:
    """Hardware, firmware, and kinematics declarations parsed from G-code header comments."""

    architecture: str | None = None
    firmware_dialect: str | None = None
    machine_profile_id: str | None = None
    tool_length_mm: float | None = None
    pivot_arm_mm: float | None = None
    rotary_word_1: str | None = None
    rotary_sign_1: float | None = None
    rotary_word_2: str | None = None
    rotary_sign_2: float | None = None


def _bundled_controller_setup(source_path: Path) -> tuple[str | None, float]:
    """Recognize explicit machine/architecture declarations in imported NC headers."""

    from .manufacturing.own_printer import OWN_AC_ID
    from .manufacturing.preview_kinematics import OWN_AC_PREVIEW_SEMANTICS
    from .manufacturing.preview_multi_arch import MULTI_ARCH_KEYS

    profile_id, machine_id, axis_map, tool_length, arch = _read_header(source_path)
    if arch in MULTI_ARCH_KEYS:
        eff_len = 12.5 if tool_length is None else tool_length
        return f"arch.{arch}.v1", eff_len
    if profile_id is None and machine_id == OWN_AC_ID:
        if axis_map != {axis: axis for axis in "XYZAC"}:
            return None, 0.0
        profile_id = machine_id
    if profile_id != OWN_AC_ID or machine_id not in {None, profile_id}:
        return None, 0.0
    if tool_length is None and source_path.name == "main.gcode":
        tool_length = _manifest_tool_length(source_path, OWN_AC_ID)
    if tool_length is None:
        return None, 0.0
    return OWN_AC_PREVIEW_SEMANTICS, tool_length


def _parse_json_field(raw: bytes, key: str | None = None) -> tuple[bool, Any]:
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return False, None
    if key is None:
        return True, data
    return True, (data.get(key) if isinstance(data, dict) else None)


def _parse_float_comment(raw: bytes) -> float | None:
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if (math.isfinite(value) and value >= 0.0) else None


def _apply_rotary_axes_line(text: str, state: dict[str, Any]) -> None:
    matches = _ROTARY_AXES_RE.findall(text.upper())
    if len(matches) >= 1:
        state["rotary_word_1"] = matches[0][0]
        state["rotary_sign_1"] = float(matches[0][1])
    if len(matches) >= 2:
        state["rotary_word_2"] = matches[1][0]
        state["rotary_sign_2"] = float(matches[1][1])


def _apply_header_line(line: bytes, state: dict[str, Any]) -> bool:
    for prefix, field, key in (
        (b"; CONTROLLER_PROFILE ", "profile_id", "machine_profile_id"),
        (b"; MACHINE_PROFILE ", "machine_id", "id"),
        (b"; CONTROLLER_AXIS_MAP ", "axis_map", None),
    ):
        if line.startswith(prefix):
            ok, val = _parse_json_field(line[len(prefix) :], key)
            if not ok:
                return False
            if val is not None or key is None:
                state[field] = val
            return True
    if line.startswith(b"; TOOL_LENGTH_MM "):
        val = _parse_float_comment(line[17:])
        if val is not None:
            state["tool_length"] = val
    elif line.startswith(b"; PIVOT_ARM_MM "):
        val = _parse_float_comment(line[15:])
        if val is not None:
            state["pivot_arm"] = val
    elif line.startswith(b"; MACHINE_ARCHITECTURE "):
        text = line[23:].decode("utf-8", errors="ignore").strip().lower()
        if text:
            state["arch"] = text
    elif line.startswith(b"; FIRMWARE_DIALECT "):
        text = line[19:].decode("utf-8", errors="ignore").strip().lower()
        if text:
            state["firmware_dialect"] = text
    elif line.startswith(b"; ROTARY_AXES "):
        _apply_rotary_axes_line(line[14:].decode("utf-8", errors="ignore"), state)
    return True


def _empty_header_state() -> dict[str, Any]:
    return {
        "profile_id": None,
        "machine_id": None,
        "axis_map": None,
        "tool_length": None,
        "pivot_arm": None,
        "arch": None,
        "firmware_dialect": None,
        "rotary_word_1": None,
        "rotary_sign_1": None,
        "rotary_word_2": None,
        "rotary_sign_2": None,
    }


def _read_header_state(source_path: Path) -> dict[str, Any]:
    state = _empty_header_state()
    with source_path.open("rb") as stream:
        for line in stream.read(32768).splitlines():
            if not _apply_header_line(line, state):
                return _empty_header_state()
    return state


def _read_header(source_path: Path):
    state = _read_header_state(source_path)
    return (
        state["profile_id"], state["machine_id"], state["axis_map"],
        state["tool_length"], state["arch"],
    )


def read_gcode_header_metadata(source_path: Path) -> GCodeHeaderMetadata:
    """Read structured machine, nozzle, rotary, and firmware declarations from G-code header."""
    try:
        state = _read_header_state(source_path)
    except OSError:
        return GCodeHeaderMetadata()
    mach_id = state["profile_id"] or state["machine_id"]
    return GCodeHeaderMetadata(
        architecture=state["arch"],
        firmware_dialect=state["firmware_dialect"],
        machine_profile_id=str(mach_id).strip() if mach_id else None,
        tool_length_mm=state["tool_length"],
        pivot_arm_mm=state["pivot_arm"],
        rotary_word_1=state["rotary_word_1"],
        rotary_sign_1=state["rotary_sign_1"],
        rotary_word_2=state["rotary_word_2"],
        rotary_sign_2=state["rotary_sign_2"],
    )


def _manifest_tool_length(source_path: Path, profile_id: str) -> float | None:
    tool_length = None
    # Older bundled exports keep this value in their adjacent manifest.
    try:
        manifest = json.loads(
            (source_path.parent / "manifest.json").read_text(encoding="utf-8")
        )
        trajectory = manifest.get("machine_trajectory_summary")
        if trajectory is None:
            trajectory = manifest["machine_trajectory"]
        sample_count = trajectory.get("sample_count")
        if sample_count is None:
            sample_count = len(trajectory["samples"])
        readback = manifest["readback"]
        if (
            manifest["manifest"]["machine_profile_id"] == profile_id
            and trajectory["machine_profile_id"] == profile_id
            and readback["passed"] is True
            and readback["expected_points"]
            == readback["read_points"]
            == sample_count
        ):
            value = float(trajectory["tool_length_mm"])
            if math.isfinite(value) and value >= 0.0:
                tool_length = value
    except (OSError, KeyError, TypeError, ValueError):
        pass
    return tool_length


