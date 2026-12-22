"""Tests for STL / OBJ / 3MF mesh loading and closed-loop planar slicing + G-code readback.
STL / OBJ / 3MF 网格导入与端到端切片及 G-code 回读测试。
"""

from __future__ import annotations

from pathlib import Path
import struct
import zipfile

import pytest

from five_axis_slicer.algorithms.planar.adhesion import (
    AdhesionParameters,
    generate_adhesion_toolpath,
    prepend_adhesion_to_toolpath,
)
from five_axis_slicer.algorithms.planar.zigzag import ZigzagParameters, generate_zigzag_toolpath
from five_axis_slicer.kinematics.xyzac import solve_xyzac_trajectory
from five_axis_slicer.manufacturing.controller_profile import OWN_AC_OFFLINE_CONTROLLER
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.manufacturing.resources import NozzleProfile
from five_axis_slicer.mesh_loader import load_mesh, slice_mesh_planar
from five_axis_slicer.postprocessing.own_ac import postprocess_own_ac, readback_own_ac
from five_axis_slicer.postprocessing.process_gcode import (
    ProcessGCodeSettings,
    apply_process_settings,
    estimate_print_metrics,
    unwrap_checked_process_gcode,
    wrap_process_gcode,
)


def _cube_triangles(size: float = 10.0) -> list[tuple[tuple[float, float, float], ...]]:
    v = [
        (0.0, 0.0, 0.0), (size, 0.0, 0.0), (size, size, 0.0), (0.0, size, 0.0),
        (0.0, 0.0, size), (size, 0.0, size), (size, size, size), (0.0, size, size),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2),  # bottom
        (4, 5, 6), (4, 6, 7),  # top
        (0, 1, 5), (0, 5, 4),  # front
        (1, 2, 6), (1, 6, 5),  # right
        (2, 3, 7), (2, 7, 6),  # back
        (3, 0, 4), (3, 4, 7),  # left
    ]
    return [(v[a], v[b], v[c]) for a, b, c in faces]


def _write_binary_stl(path: Path, tris: list[tuple[tuple[float, float, float], ...]]) -> None:
    buf = bytearray(80)
    buf += struct.pack("<I", len(tris))
    for a, b, c in tris:
        buf += struct.pack("<12fH", 0.0, 0.0, 0.0, *a, *b, *c, 0)
    path.write_bytes(bytes(buf))


def _write_ascii_stl(path: Path, tris: list[tuple[tuple[float, float, float], ...]]) -> None:
    lines = ["solid cube"]
    for a, b, c in tris:
        lines.append("  facet normal 0 0 0")
        lines.append("    outer loop")
        for p in (a, b, c):
            lines.append(f"      vertex {p[0]} {p[1]} {p[2]}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append("endsolid cube")
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_obj(path: Path, size: float = 10.0) -> None:
    verts = [
        (0.0, 0.0, 0.0), (size, 0.0, 0.0), (size, size, 0.0), (0.0, size, 0.0),
        (0.0, 0.0, size), (size, 0.0, size), (size, size, size), (0.0, size, size),
    ]
    lines = [f"v {x} {y} {z}" for x, y, z in verts]
    lines += ["f 1 3 2", "f 1 4 3", "f 5 6 7 8"]
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_3mf(path: Path, size: float = 10.0) -> None:
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
  <resources><object id="1" type="model"><mesh>
    <vertices>
      <vertex x="0" y="0" z="0"/><vertex x="{size}" y="0" z="0"/>
      <vertex x="{size}" y="{size}" z="0"/><vertex x="0" y="{size}" z="{size}"/>
    </vertices>
    <triangles>
      <triangle v1="0" v2="1" v3="2"/><triangle v1="0" v2="2" v3="3"/>
    </triangles>
  </mesh></object></resources>
</model>"""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("3D/3dmodel.model", xml)


def test_load_stl_obj_3mf_and_end_to_end_gcode_readback(tmp_path: Path):
    tris = _cube_triangles(10.0)
    bin_stl = tmp_path / "cube_bin.stl"
    asc_stl = tmp_path / "cube_asc.stl"
    obj_file = tmp_path / "cube.obj"
    mf_file = tmp_path / "cube.3mf"
    _write_binary_stl(bin_stl, tris)
    _write_ascii_stl(asc_stl, tris)
    _write_obj(obj_file, 10.0)
    _write_3mf(mf_file, 10.0)

    m_bin = load_mesh(bin_stl)
    m_asc = load_mesh(asc_stl)
    m_obj = load_mesh(obj_file)
    m_3mf = load_mesh(mf_file)
    assert m_bin.triangle_count == 12
    assert m_asc.triangle_count == 12
    assert m_bin.size_mm == pytest.approx((10.0, 10.0, 10.0))
    assert m_obj.triangle_count == 4
    assert m_3mf.triangle_count == 2

    # Full closed-loop pipeline: binary STL -> planar slice -> Skirt -> Zigzag (seam + wipe + z-hop)
    # -> Process G-code (flow + min-layer-time + fan + templates) -> XYZAC IK -> OwnAC G-code -> Readback!
    layers = slice_mesh_planar(m_bin, layer_height_mm=2.0)
    assert len(layers) == 5
    adhesion = generate_adhesion_toolpath(
        "mesh-op", layers[0], AdhesionParameters(adhesion_type="skirt", line_count=2)
    )
    tp = generate_zigzag_toolpath(
        "mesh-op",
        layers,
        ZigzagParameters(
            line_spacing_mm=2.0,
            bead_width_mm=0.4,
            layer_height_mm=0.2,
            z_hop_mm=0.8,
            seam_position="sharpest_corner",
            wipe_distance_mm=1.0,
        ),
    )
    tp = prepend_adhesion_to_toolpath(adhesion, tp)
    proc = ProcessGCodeSettings(
        flow_ratio=1.0,
        first_layer_speed_factor=0.6,
        min_layer_time_s=5.0,
        fan_speed_percent=100.0,
        first_layer_fan_off=True,
    )
    tp = apply_process_settings(tp, proc)

    machine = own_ac_profile()
    nozzle = NozzleProfile("n0", "0.4mm", 0.4, 1.75, length_mm=18.0)
    traj = solve_xyzac_trajectory(tp, machine, tool_length_mm=18.0)
    est = estimate_print_metrics(tp, nozzle, trajectory=traj)
    assert est.total_time_s > 0.0
    assert est.filament_mass_g > 0.0

    motion_gcode = postprocess_own_ac(tp, traj, machine, nozzle, OWN_AC_OFFLINE_CONTROLLER)
    final_gcode = wrap_process_gcode(motion_gcode, tp, proc)
    recovered = unwrap_checked_process_gcode(final_gcode)
    assert recovered == motion_gcode
    readback = readback_own_ac(recovered, tp, traj, machine, nozzle, OWN_AC_OFFLINE_CONTROLLER)
    assert readback.passed
