"""End-to-end tests for one-command mesh slicing CLI & helper (`quick_slice.py`).
一键闭环网格切片 CLI 与辅助接口端到端测试。
"""

from __future__ import annotations

import json
from pathlib import Path
import struct

from five_axis_slicer.postprocessing.process_gcode import ProcessGCodeSettings
from five_axis_slicer.quick_slice import QuickSliceOptions, main, quick_slice_mesh


def _write_binary_box_stl(path: Path, size: float = 16.0, height: float = 0.8) -> None:
    verts = [
        (0.0, 0.0, 0.0), (size, 0.0, 0.0), (size, size, 0.0), (0.0, size, 0.0),
        (0.0, 0.0, height), (size, 0.0, height), (size, size, height), (0.0, size, height),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2),
        (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4),
        (1, 2, 6), (1, 6, 5),
        (2, 3, 7), (2, 7, 6),
        (3, 0, 4), (3, 4, 7),
    ]
    buf = bytearray(80)
    buf += struct.pack("<I", len(faces))
    for a, b, c in faces:
        buf += struct.pack("<12fH", 0.0, 0.0, 0.0, *verts[a], *verts[b], *verts[c], 0)
    path.write_bytes(bytes(buf))


def test_quick_slice_mesh_api_end_to_end(tmp_path: Path) -> None:
    stl_path = tmp_path / "box.stl"
    out_gcode = tmp_path / "out" / "box.gcode"
    _write_binary_box_stl(stl_path, size=16.0, height=0.8)

    opts = QuickSliceOptions(
        layer_height_mm=0.2,
        line_spacing_mm=2.0,
        adhesion_type="skirt",
        adhesion_lines=2,
        z_hop_mm=0.8,
        seam_position="sharpest_corner",
        wipe_distance_mm=1.0,
        process=ProcessGCodeSettings(
            flow_ratio=1.0,
            first_layer_flow_ratio=1.05,
            first_layer_speed_factor=0.5,
            min_layer_time_s=6.0,
            fan_speed_percent=80.0,
            first_layer_fan_off=True,
            start_gcode_template="G28 ; home",
            end_gcode_template="G0 Z40 ; park",
        ),
    )
    res = quick_slice_mesh(stl_path, out_gcode, opts)

    assert res.mesh.triangle_count == 12
    assert res.layer_count == 4
    assert res.readback.passed
    assert res.readback.read_points == res.readback.expected_points > 0
    assert res.estimate.total_time_s > 0.0
    assert res.estimate.filament_length_mm > 0.0
    assert res.estimate.filament_mass_g > 0.0
    assert res.output_path == out_gcode
    assert out_gcode.is_file()
    gcode_text = out_gcode.read_text(encoding="utf-8")
    assert "G28 ; home" in gcode_text
    assert "M107 ; PROCESS_FAN" in gcode_text
    assert "M106 S204 ; PROCESS_FAN" in gcode_text
    assert "G0 Z40 ; park" in gcode_text


def test_quick_slice_cli_json_output(tmp_path: Path, capsys) -> None:
    stl_path = tmp_path / "cli_box.stl"
    out_gcode = tmp_path / "cli_box.gcode"
    _write_binary_box_stl(stl_path, size=12.0, height=0.6)

    rc = main([
        str(stl_path),
        "-o", str(out_gcode),
        "--layer-height", "0.2",
        "--line-spacing", "2.0",
        "--adhesion", "brim",
        "--adhesion-lines", "2",
        "--min-layer-time", "4.0",
        "--json",
    ])
    assert rc == 0
    assert out_gcode.is_file()
    payload = json.loads(capsys.readouterr().out)
    assert payload["readback_passed"] is True
    assert payload["triangles"] == 12
    assert payload["layers"] == 3
    assert payload["estimate"]["total_time_s"] > 0.0
    assert payload["estimate"]["filament_length_mm"] > 0.0
    assert Path(payload["output"]) == out_gcode
