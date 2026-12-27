"""Recognize explicit supported controller declarations in imported NC."""

import json
import math
from pathlib import Path
from typing import Any

def _bundled_controller_setup(source_path: Path) -> tuple[str | None, float]:
    """Recognize explicit machine/architecture declarations in imported NC headers."""

    from .manufacturing.own_printer import OWN_AC_ID
    from .manufacturing.preview_kinematics import OWN_AC_PREVIEW_SEMANTICS

    profile_id, machine_id, axis_map, tool_length, arch = _read_header(source_path)
    if arch in {"corexy_ac", "i3_ac", "head_table_bc", "robotic_arm_6axis"}:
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
        try:
            value = float(line[17:])
            if math.isfinite(value) and value >= 0.0:
                state["tool_length"] = value
        except ValueError:
            pass
    elif line.startswith(b"; MACHINE_ARCHITECTURE "):
        text = line[23:].decode("utf-8", errors="ignore").strip().lower()
        if text:
            state["arch"] = text
    return True


def _read_header(source_path: Path):
    state: dict[str, Any] = {
        "profile_id": None, "machine_id": None, "axis_map": None,
        "tool_length": None, "arch": None,
    }
    with source_path.open("rb") as stream:
        for line in stream.read(32768).splitlines():
            if not _apply_header_line(line, state):
                return None, None, None, None, None
    return (
        state["profile_id"], state["machine_id"], state["axis_map"],
        state["tool_length"], state["arch"],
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


