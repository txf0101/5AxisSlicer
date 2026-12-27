"""One-command closed-loop mesh slicing CLI & helper (STL/OBJ/3MF -> OwnAC G-code).

一键闭环网格切片命令行与调用入口（无侵入、零 UI 依赖）：
网格导入 -> 平面切片 -> 可选裙边/边缘 -> 连续折返/抬刀/接缝/擦嘴 Zigzag 刀路
-> 工艺参数（流量/首层/最小层时间/风扇/起止模板）-> XYZAC 逆解
-> OwnAC G-code 后处理 + 无损解包严格回读校验 + 耗时耗材估算。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any

from .algorithms.planar.adhesion import (
    ADHESION_TYPES, AdhesionParameters, generate_adhesion_toolpath, prepend_adhesion_to_toolpath,
)
from .algorithms.planar.offset import PlanarOffsetError, inset_region
from .algorithms.planar.region import PlanarSliceLayer
from .algorithms.planar.seam_wipe import SEAM_POSITIONS
from .algorithms.planar.zigzag import ZigzagParameters, generate_zigzag_toolpath
from .kinematics.xyzac import MachineAxisTrajectory, solve_xyzac_trajectory
from .manufacturing.controller_profile import OWN_AC_OFFLINE_CONTROLLER
from .manufacturing.own_printer import own_ac_profile
from .manufacturing.resources import NozzleProfile
from .manufacturing.toolpath import GeneratedToolpath
from .mesh_loader import TriangleMesh, load_mesh, slice_mesh_planar
from .postprocessing.own_ac import OwnACReadbackReport, postprocess_own_ac, readback_own_ac
from .postprocessing.process_gcode import (
    PrintEstimate, ProcessGCodeSettings, apply_process_settings,
    estimate_print_metrics, unwrap_checked_process_gcode, wrap_process_gcode,
)


@dataclass(frozen=True, slots=True)
class QuickSliceOptions:
    """Parameters for one-shot planar mesh slicing. / 一键平面网格切片参数。"""

    layer_height_mm: float = 0.2
    line_spacing_mm: float = 0.8
    bead_width_mm: float = 0.4
    deposition_feedrate_mm_min: float = 1800.0
    travel_feedrate_mm_min: float = 3600.0
    adhesion_type: str = "skirt"
    adhesion_lines: int = 2
    skirt_distance_mm: float = 3.0
    link_adjacent_hatches: bool = True
    z_hop_mm: float = 0.6
    seam_position: str = "aligned"
    wipe_distance_mm: float = 0.8
    process: ProcessGCodeSettings = field(default_factory=ProcessGCodeSettings)
    nozzle_diameter_mm: float = 0.4
    filament_diameter_mm: float = 1.75
    tool_length_mm: float = 18.0
    template_vars: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class QuickSliceResult:
    """Closed-loop slicing artifacts and verification summary. / 闭环切片产物与校验汇总。"""

    mesh: TriangleMesh
    layer_count: int
    toolpath: GeneratedToolpath
    trajectory: MachineAxisTrajectory
    gcode: str
    readback: OwnACReadbackReport
    estimate: PrintEstimate
    output_path: Path | None = None


def _build_toolpath(
    op_id: str, layers: tuple[PlanarSliceLayer, ...], opts: QuickSliceOptions
) -> GeneratedToolpath:
    """Build Zigzag toolpath with optional first-layer Skirt/Brim. / 生成 Zigzag 与可选首层粘附刀路。"""
    tp = generate_zigzag_toolpath(
        op_id, layers,
        ZigzagParameters(
            line_spacing_mm=opts.line_spacing_mm, bead_width_mm=opts.bead_width_mm,
            layer_height_mm=opts.layer_height_mm,
            deposition_feedrate_mm_min=opts.deposition_feedrate_mm_min,
            travel_feedrate_mm_min=opts.travel_feedrate_mm_min,
            link_adjacent_hatches=opts.link_adjacent_hatches, z_hop_mm=opts.z_hop_mm,
            seam_position=opts.seam_position, wipe_distance_mm=opts.wipe_distance_mm,
        ),
    )
    if opts.adhesion_type != "none" and opts.adhesion_lines > 0:
        adh = generate_adhesion_toolpath(
            op_id, layers[0],
            AdhesionParameters(
                adhesion_type=opts.adhesion_type, line_count=opts.adhesion_lines,
                skirt_distance_mm=opts.skirt_distance_mm, bead_width_mm=opts.bead_width_mm,
                layer_height_mm=opts.layer_height_mm,
            ),
        )
        tp = prepend_adhesion_to_toolpath(adh, tp)
    return tp


def _drop_sub_bead_slivers(
    layers: tuple[PlanarSliceLayer, ...], bead_width_mm: float
) -> tuple[PlanarSliceLayer, ...]:
    """Filter out mesh triangle-tip sliver contours narrower than one extruded bead."""
    kept_layers: list[PlanarSliceLayer] = []
    half_w = bead_width_mm * 0.5
    for layer in layers:
        viable = []
        for reg in layer.regions:
            try:
                if inset_region(reg, half_w):
                    viable.append(reg)
            except PlanarOffsetError:
                continue
        if viable:
            kept_layers.append(PlanarSliceLayer(layer.layer_id, layer.z_mm, tuple(viable)))
    return tuple(kept_layers) if kept_layers else layers


def quick_slice_mesh(
    mesh_path: str | Path,
    output_path: str | Path | None = None,
    options: QuickSliceOptions | None = None,
) -> QuickSliceResult:
    """Run the complete closed-loop mesh slicing pipeline. / 执行完整闭环网格切片管线。"""
    opts = options or QuickSliceOptions()
    mesh = load_mesh(mesh_path)
    layers = slice_mesh_planar(mesh, layer_height_mm=opts.layer_height_mm)
    if not layers:
        raise ValueError(f"no sliceable layers found in mesh: {mesh.name}")

    tp = _build_toolpath(
        f"quick-{mesh.name}", _drop_sub_bead_slivers(layers, opts.bead_width_mm), opts
    )
    tp_proc = apply_process_settings(tp, opts.process)
    machine = own_ac_profile()
    nozzle = NozzleProfile(
        "quick-slice-nozzle",
        f"{opts.nozzle_diameter_mm:g}mm Nozzle",
        opts.nozzle_diameter_mm,
        opts.filament_diameter_mm,
        length_mm=opts.tool_length_mm,
    )
    traj = solve_xyzac_trajectory(tp_proc, machine, tool_length_mm=opts.tool_length_mm)
    motion = postprocess_own_ac(tp_proc, traj, machine, nozzle, OWN_AC_OFFLINE_CONTROLLER)
    final_gcode = wrap_process_gcode(motion, tp_proc, opts.process, template_vars=opts.template_vars)
    # 严格无损解包并回读校验 / Strict lossless unwrap and OwnAC readback verification.
    recovered = unwrap_checked_process_gcode(final_gcode)
    readback = readback_own_ac(recovered, tp_proc, traj, machine, nozzle, OWN_AC_OFFLINE_CONTROLLER)
    est = estimate_print_metrics(
        tp_proc, nozzle, trajectory=traj, filament_density_g_cm3=opts.process.filament_density_g_cm3
    )
    saved: Path | None = None
    if output_path is not None:
        saved = Path(output_path)
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.write_text(final_gcode, encoding="utf-8")
    return QuickSliceResult(mesh, len(layers), tp_proc, traj, final_gcode, readback, est, saved)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="five-axis-quick-slice",
        description="One-command STL/OBJ/3MF -> OwnAC G-code slicer with strict readback.",
    )
    p.add_argument("mesh", help="Input .stl / .obj / .3mf file path")
    p.add_argument("-o", "--output", default=None, help="Output .gcode file path")
    for flag, default in (
        ("--layer-height", 0.2), ("--line-spacing", 0.8), ("--bead-width", 0.4),
        ("--feedrate", 1800.0), ("--travel-feedrate", 3600.0), ("--skirt-distance", 3.0),
        ("--z-hop", 0.6), ("--wipe", 0.8), ("--flow", 1.0), ("--first-layer-flow", 1.0),
        ("--first-layer-speed", 0.6), ("--min-layer-time", 5.0), ("--fan", 100.0),
    ):
        p.add_argument(flag, type=float, default=default)
    p.add_argument("--adhesion", choices=ADHESION_TYPES, default="skirt")
    p.add_argument("--adhesion-lines", type=int, default=2)
    p.add_argument("--seam", choices=SEAM_POSITIONS, default="aligned")
    p.add_argument("--no-link-hatches", action="store_true")
    p.add_argument("--first-layer-fan-on", action="store_true")
    p.add_argument("--start-gcode", default="")
    p.add_argument("--end-gcode", default="")
    p.add_argument("--json", action="store_true", help="Print JSON summary")
    return p


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. / 命令行入口，回读通过返回 0，否则返回 1。"""
    a = _build_parser().parse_args(argv)
    proc = ProcessGCodeSettings(
        flow_ratio=a.flow, first_layer_flow_ratio=a.first_layer_flow,
        first_layer_speed_factor=a.first_layer_speed, min_layer_time_s=a.min_layer_time,
        fan_speed_percent=a.fan, first_layer_fan_off=not a.first_layer_fan_on,
        start_gcode_template=a.start_gcode, end_gcode_template=a.end_gcode,
    )
    opts = QuickSliceOptions(
        layer_height_mm=a.layer_height, line_spacing_mm=a.line_spacing, bead_width_mm=a.bead_width,
        deposition_feedrate_mm_min=a.feedrate, travel_feedrate_mm_min=a.travel_feedrate,
        adhesion_type=a.adhesion, adhesion_lines=a.adhesion_lines,
        skirt_distance_mm=a.skirt_distance, link_adjacent_hatches=not a.no_link_hatches,
        z_hop_mm=a.z_hop, seam_position=a.seam, wipe_distance_mm=a.wipe, process=proc,
    )
    out = Path(a.output) if a.output else Path(a.mesh).with_suffix(".gcode")
    res = quick_slice_mesh(a.mesh, out, opts)
    payload = {
        "mesh": res.mesh.name, "triangles": res.mesh.triangle_count, "layers": res.layer_count,
        "points": len(res.toolpath.points), "readback_passed": res.readback.passed,
        "estimate": res.estimate.to_json(), "output": str(res.output_path),
    }
    line = f"{res.estimate.format_summary()} | readback={res.readback.passed} | {res.output_path}"
    print(json.dumps(payload, indent=2) if a.json else line)
    return 0 if res.readback.passed else 1


__all__ = ["QuickSliceOptions", "QuickSliceResult", "main", "quick_slice_mesh"]

if __name__ == "__main__":
    raise SystemExit(main())
