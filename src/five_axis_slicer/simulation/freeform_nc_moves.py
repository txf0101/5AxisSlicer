"""Spatial commands of an already verified absolute Own AC program."""
from __future__ import annotations

from dataclasses import dataclass
import re

from ..manufacturing.machine import MachineProfile
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathPoint


@dataclass(frozen=True, slots=True)
class NCMove:
    positions: dict[str, float]
    nc_line: int
    point: ToolpathPoint | None
    event_id: str | None
    extrusion_mm: float


def spatial_moves(text: str, path: GeneratedToolpath, machine: MachineProfile,
                  *, marker_tag: str = "PAC") -> tuple[NCMove, ...]:
    """Retain every explicit spatial G1, including unmarked service routes.

    The caller must first validate the entire program with readback_own_ac.
    This function is a decoder for that restricted dialect, not a general parser.
    """
    points = {point.point_id: point for point in path.points}
    result: list[NCMove] = []
    pending: ToolpathPoint | None = None
    event_id: str | None = None
    point_prefix, event_prefix = f"; {marker_tag} POINT ", f"; {marker_tag} EVENT "
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith(point_prefix):
            pending = points[line[len(point_prefix):].split()[1]]
            event_id = None
        elif line.startswith(event_prefix):
            event_id = line[len(event_prefix):].split()[0]
        code = line.partition(";")[0].strip().split()
        if not code or code[0] != "G1":
            continue
        words = _words(code[1:])
        if not any(key in words for key in ("X", "Y", "Z", "A", "C")):
            continue
        positions = _decode(words, machine)
        result.append(NCMove(positions, number, pending, event_id, words.get("E", 0.0)))
        pending = None
    if [move.point.point_id for move in result if move.point is not None] != [
            point.point_id for point in path.points]:
        raise ValueError("NC point motion coverage differs from the generated path")
    return tuple(result)


def _words(tokens: list[str]) -> dict[str, float]:
    result: dict[str, float] = {}
    for token in tokens:
        match = re.fullmatch(r"([A-Z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))", token)
        if match is None or match[1] in result:
            raise ValueError("invalid or duplicate NC word")
        result[match[1]] = float(match[2])
    return result


def _decode(words: dict[str, float], machine: MachineProfile) -> dict[str, float]:
    positions: dict[str, float] = {}
    for joint in machine.joints:
        mapping = joint.post_axis_map
        if mapping is None or mapping.word not in words:
            raise ValueError("Own AC spatial move requires every mapped machine axis")
        positions[joint.joint_id] = (
            mapping.decode(words[mapping.word], joint.joint_type) - joint.zero_offset)
    return positions
