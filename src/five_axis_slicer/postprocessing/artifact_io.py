"""Streaming, O(1)-memory artifact writers for five-axis product export.

Replaces in-memory ``json.dumps(toolpath.to_json(), indent=2)`` calls that
previously allocated multiple gigabytes of RAM on million-point toolpaths, while
preserving the exact JSON / CSV schemas and reporting granular progress.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, Literal

from ..manufacturing.toolpath import (
    TOOLPATH_SCHEMA_VERSION,
    GeneratedToolpath,
    _PREVIEW_EXTRUSION_ROLES,
    _PREVIEW_MOVE_TYPES,
)

CancelCheck = Callable[[], bool]
ProgressCallback = Callable[[int, str, str], None]

_CHUNK_BYTES = 1024 * 1024  # 1 MiB file buffer
_REPORT_STEP = 25_000


def _emit(
    progress_callback: ProgressCallback | None,
    percent: int,
    stage: str,
    detail: str,
) -> None:
    if progress_callback is not None:
        progress_callback(int(percent), stage, detail)


def _check_cancel(cancelled: CancelCheck | None, message: str = "Export cancelled") -> None:
    if cancelled is not None and cancelled():
        from .indexed_tube import GenerationCancelled

        raise GenerationCancelled(message)


def write_gcode_streaming(
    path: Path,
    gcode: str,
    *,
    cancelled: CancelCheck | None = None,
    progress_callback: ProgressCallback | None = None,
    stage_title: str = "⚙ [1/5] Writing G-code file...",
    base_pct: int = 5,
    span_pct: int = 15,
) -> None:
    """Write G-code text in bounded chunks with progress and cancellation checks."""
    total_chars = len(gcode)
    total_mb = total_chars / (1024.0 * 1024.0)
    chunk_size = 4 * 1024 * 1024  # 4M chars (~4 MB)
    _emit(
        progress_callback,
        base_pct,
        stage_title,
        f"Writing {path.name} (~{total_mb:.1f} MB)...",
    )
    with path.open("w", encoding="utf-8", newline="\n", buffering=_CHUNK_BYTES) as stream:
        if total_chars <= chunk_size:
            _check_cancel(cancelled)
            stream.write(gcode)
        else:
            written = 0
            while written < total_chars:
                _check_cancel(cancelled)
                end = min(total_chars, written + chunk_size)
                stream.write(gcode[written:end])
                written = end
                pct = base_pct + int(span_pct * (written / max(1, total_chars)))
                _emit(
                    progress_callback,
                    pct,
                    stage_title,
                    f"Writing {path.name}: {written / (1024.0 * 1024.0):.1f} / {total_mb:.1f} MB...",
                )
    _emit(
        progress_callback,
        base_pct + span_pct,
        stage_title,
        f"{path.name} written ({total_mb:.1f} MB)",
    )


def write_toolpath_json_streaming(
    path: Path,
    toolpath: GeneratedToolpath,
    *,
    cancelled: CancelCheck | None = None,
    progress_callback: ProgressCallback | None = None,
    stage_title: str = "⚙ [2/5] Streaming toolpath data (toolpath.json)...",
    base_pct: int = 20,
    span_pct: int = 30,
) -> None:
    """Stream ``GeneratedToolpath.to_json()`` to disk in O(1) memory."""
    points = toolpath.points
    total_points = len(points)
    events = toolpath.events
    dumps = json.dumps
    str_cache: dict[str | None, str] = {None: "null"}

    def _jstr(val: str | None) -> str:
        cached = str_cache.get(val)
        if cached is None:
            cached = dumps(val, ensure_ascii=False)
            str_cache[val] = cached
        return cached

    def _jopt_float(val: float | None) -> str:
        return "null" if val is None else repr(val)

    _emit(
        progress_callback,
        base_pct,
        stage_title,
        f"Preparing to stream toolpath.json ({total_points:,} pts)...",
    )
    with path.open("w", encoding="utf-8", newline="\n", buffering=_CHUNK_BYTES) as stream:
        stream.write("{\n")
        stream.write(f'  "coordinate_frame": {dumps(toolpath.coordinate_frame, ensure_ascii=False)},\n')
        stream.write('  "events": [')
        if events:
            stream.write("\n")
            for idx, event in enumerate(events):
                if idx % _REPORT_STEP == 0:
                    _check_cancel(cancelled)
                suffix = ",\n" if idx + 1 < len(events) else "\n"
                stream.write("    " + dumps(event.to_json(), ensure_ascii=False, sort_keys=True) + suffix)
            stream.write("  ],\n")
        else:
            stream.write("],\n")
        stream.write(f'  "operation_id": {dumps(toolpath.operation_id, ensure_ascii=False)},\n')
        stream.write('  "points": [')
        if total_points:
            stream.write("\n")
            buf: list[str] = []
            for idx, pt in enumerate(points):
                suffix = ",\n" if idx + 1 < total_points else "\n"
                p0, p1, p2 = pt.position
                t0, t1, t2 = pt.tangent
                n0, n1, n2 = pt.nozzle_axis
                sn = pt.surface_normal
                sn_s = "null" if sn is None else f"[{sn[0]!r},{sn[1]!r},{sn[2]!r}]"
                issues_s = "[]" if not pt.issue_ids else dumps(list(pt.issue_ids), ensure_ascii=False, separators=(",", ":"))
                buf.append(
                    f'    {{"bead_width_mm":{_jopt_float(pt.bead_width_mm)},'
                    f'"channel_id":{_jstr(pt.channel_id)},'
                    f'"extrusion_role":{_jstr(pt.extrusion_role)},'
                    f'"feedrate_mm_min":{_jopt_float(pt.feedrate_mm_min)},'
                    f'"issue_ids":{issues_s},'
                    f'"layer_height_mm":{_jopt_float(pt.layer_height_mm)},'
                    f'"layer_id":{_jstr(pt.layer_id)},'
                    f'"material_id":{_jstr(pt.material_id)},'
                    f'"material_volume_mm3":{pt.material_volume_mm3!r},'
                    f'"nozzle_axis":[{n0!r},{n1!r},{n2!r}],'
                    f'"operation_id":{_jstr(pt.operation_id)},'
                    f'"point_id":{dumps(pt.point_id, ensure_ascii=False)},'
                    f'"point_type":{_jstr(pt.point_type)},'
                    f'"position":[{p0!r},{p1!r},{p2!r}],'
                    f'"region_id":{_jstr(pt.region_id)},'
                    f'"stage_id":{_jstr(pt.stage_id)},'
                    f'"surface_normal":{sn_s},'
                    f'"tangent":[{t0!r},{t1!r},{t2!r}]}}{suffix}'
                )
                if len(buf) >= 4000:
                    stream.write("".join(buf))
                    buf.clear()
                if (idx + 1) % _REPORT_STEP == 0:
                    _check_cancel(cancelled)
                    pct = base_pct + int(span_pct * ((idx + 1) / total_points))
                    _emit(
                        progress_callback,
                        pct,
                        stage_title,
                        f"Streaming toolpath.json: {idx + 1:,} / {total_points:,} pts...",
                    )
            if buf:
                stream.write("".join(buf))
                buf.clear()
            stream.write("  ],\n")
        else:
            stream.write("],\n")
        stream.write(f'  "schema_version": {TOOLPATH_SCHEMA_VERSION},\n')
        stream.write(f'  "toolpath_id": {dumps(toolpath.toolpath_id, ensure_ascii=False)},\n')
        stream.write(
            '  "units": {"angle": "rad", "feedrate": "mm_min", "length": "mm", "material_volume": "mm3"}\n'
        )
        stream.write("}\n")
    _emit(
        progress_callback,
        base_pct + span_pct,
        stage_title,
        f"toolpath.json written ({total_points:,} pts)",
    )


def write_preview_json_streaming(
    path: Path,
    toolpath: GeneratedToolpath,
    *,
    schema: Literal["full", "compact", "indexed"] = "compact",
    cancelled: CancelCheck | None = None,
    progress_callback: ProgressCallback | None = None,
    stage_title: str = "⚙ [3/5] Streaming preview data (preview.json)...",
    base_pct: int = 50,
    span_pct: int = 25,
) -> None:
    """Stream ``preview.json`` directly from ``toolpath.points`` in O(1) memory."""
    points = toolpath.points
    total_segs = max(0, len(points) - 1)
    coord_frame = toolpath.coordinate_frame
    dumps = json.dumps
    coord_s = dumps(coord_frame, ensure_ascii=False)
    move_s = {k: dumps(v, ensure_ascii=False) for k, v in _PREVIEW_MOVE_TYPES.items()}
    role_s = {k: dumps(v, ensure_ascii=False) for k, v in _PREVIEW_EXTRUSION_ROLES.items()}
    comment_cache: dict[tuple[str, str, str], str] = {}

    def _jopt_float(val: float | None) -> str:
        return "null" if val is None else repr(val)

    _emit(
        progress_callback,
        base_pct,
        stage_title,
        f"Preparing to stream preview.json ({total_segs:,} segs)...",
    )
    layer_numbers: dict[str, int] = {}
    with path.open("w", encoding="utf-8", newline="\n", buffering=_CHUNK_BYTES) as stream:
        stream.write("{\n")
        stream.write(f'  "coordinate_frame": {coord_s},\n')
        stream.write('  "segments": [')
        if total_segs > 0:
            stream.write("\n")
            buf: list[str] = []
            prev = points[0]
            for seg_idx in range(total_segs):
                curr = points[seg_idx + 1]
                layer = layer_numbers.get(curr.layer_id)
                if layer is None:
                    layer = len(layer_numbers)
                    layer_numbers[curr.layer_id] = layer
                s0, s1, s2 = prev.position
                e0, e1, e2 = curr.position
                mv = move_s[curr.point_type]
                suffix = ",\n" if seg_idx + 1 < total_segs else "\n"
                if schema == "indexed":
                    buf.append(
                        f'    {{"coordinate_transform":{coord_s},"delta_e":{curr.material_volume_mm3!r},'
                        f'"end":[{e0!r},{e1!r},{e2!r}],"feedrate":{_jopt_float(curr.feedrate_mm_min)},'
                        f'"layer":{layer},"move_type":{mv},"start":[{s0!r},{s1!r},{s2!r}]}}{suffix}'
                    )
                else:
                    ckey = (curr.stage_id, curr.region_id, curr.extrusion_role)
                    cmt = comment_cache.get(ckey)
                    if cmt is None:
                        cmt = dumps(
                            f"generated:{curr.stage_id}:{curr.region_id}:{curr.extrusion_role}",
                            ensure_ascii=False,
                        )
                        comment_cache[ckey] = cmt
                    rl = role_s[curr.extrusion_role]
                    if schema == "full":
                        buf.append(
                            f'    {{"comment":{cmt},"coordinate_transform":{coord_s},'
                            f'"delta_e":{curr.material_volume_mm3!r},"end":[{e0!r},{e1!r},{e2!r}],'
                            f'"extrusion_role":{rl},"feedrate":{_jopt_float(curr.feedrate_mm_min)},'
                            f'"height":{_jopt_float(curr.layer_height_mm)},"layer":{layer},'
                            f'"line_number":0,"machine_end":null,"machine_start":null,'
                            f'"move_type":{mv},"rotary_end":{{}},"rotary_start":{{}},'
                            f'"start":[{s0!r},{s1!r},{s2!r}],"step_index":{seg_idx},'
                            f'"width":{_jopt_float(curr.bead_width_mm)}}}{suffix}'
                        )
                    else:
                        buf.append(
                            f'    {{"comment":{cmt},"delta_e":{curr.material_volume_mm3!r},'
                            f'"end":[{e0!r},{e1!r},{e2!r}],"extrusion_role":{rl},'
                            f'"feedrate":{_jopt_float(curr.feedrate_mm_min)},'
                            f'"height":{_jopt_float(curr.layer_height_mm)},"move_type":{mv},'
                            f'"start":[{s0!r},{s1!r},{s2!r}],"width":{_jopt_float(curr.bead_width_mm)}}}{suffix}'
                        )
                prev = curr
                if len(buf) >= 4000:
                    stream.write("".join(buf))
                    buf.clear()
                if (seg_idx + 1) % _REPORT_STEP == 0:
                    _check_cancel(cancelled)
                    pct = base_pct + int(span_pct * ((seg_idx + 1) / total_segs))
                    _emit(
                        progress_callback,
                        pct,
                        stage_title,
                        f"Streaming preview.json: {seg_idx + 1:,} / {total_segs:,} segs...",
                    )
            if buf:
                stream.write("".join(buf))
                buf.clear()
            stream.write("  ]\n")
        else:
            stream.write("]\n")
        stream.write("}\n")
    _emit(
        progress_callback,
        base_pct + span_pct,
        stage_title,
        f"preview.json written ({total_segs:,} segs)",
    )


def write_csv_streaming(
    path: Path,
    header: Sequence[str],
    rows: Iterable[Sequence[Any]],
    total_rows: int,
    *,
    cancelled: CancelCheck | None = None,
    progress_callback: ProgressCallback | None = None,
    stage_title: str = "⚙ [4/5] Writing machine axis table (machine_axes.csv)...",
    base_pct: int = 76,
    span_pct: int = 18,
) -> None:
    """Stream CSV rows with a 1 MiB buffer and periodic progress updates."""
    _emit(
        progress_callback,
        base_pct,
        stage_title,
        f"Preparing to write machine_axes.csv ({total_rows:,} rows)...",
    )
    with path.open("w", encoding="utf-8", newline="", buffering=_CHUNK_BYTES) as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for idx, row in enumerate(rows):
            writer.writerow(row)
            if (idx + 1) % _REPORT_STEP == 0:
                _check_cancel(cancelled)
                pct = base_pct + int(span_pct * ((idx + 1) / max(1, total_rows)))
                _emit(
                    progress_callback,
                    pct,
                    stage_title,
                    f"Writing machine_axes.csv: {idx + 1:,} / {total_rows:,} rows...",
                )
    _emit(
        progress_callback,
        base_pct + span_pct,
        stage_title,
        f"machine_axes.csv written ({total_rows:,} rows)",
    )


__all__ = [
    "CancelCheck",
    "ProgressCallback",
    "write_csv_streaming",
    "write_gcode_streaming",
    "write_preview_json_streaming",
    "write_toolpath_json_streaming",
]
