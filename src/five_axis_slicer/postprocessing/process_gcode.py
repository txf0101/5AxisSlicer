"""Shared FDM process G-code controls and print-time/filament estimator.

共享 FDM 工艺 G-code 控制与打印耗时/耗材估算模块：
- 流量倍率（含首层流量）与首层降速 / Flow ratio (incl. first layer) & first-layer speed factor
- 最小层时间降温降速 / Minimum-layer-time slowdown for small layers & thin blades
- 散热风扇控制（M106/M107，首层关风扇）/ Cooling fan control (M106/M107, first-layer fan off)
- 自定义起始/结束 G-code 模板（支持无损解包回读校验）/ Custom start/end G-code templates with lossless unwrap
- 打印时间与耗材长度/重量估算 / Print time, filament length & mass estimation
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Any

from ..kinematics.xyzac import MachineAxisTrajectory
from ..manufacturing.fff_physics import (
    DEFAULT_FILAMENT_DIAMETER_MM,
    ColdGraftingInterfaceSpec,
    cap_feedrate_by_volumetric_flow,
    stadium_area_mm2,
)
from ..manufacturing.resources import MaterialProfile, NozzleProfile
from ..manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from .gcode_contract import filament_area_mm2_for_setup

_START_BEGIN = "; PROCESS_START_BEGIN"
_START_END = "; PROCESS_START_END"
_END_BEGIN = "; PROCESS_END_BEGIN"
_END_END = "; PROCESS_END_END"
_FAN_TAG = "; PROCESS_FAN"


@dataclass(frozen=True, slots=True)
class ProcessGCodeSettings:
    """FDM print-process parameters shared across all workbenches.
    全工作台通用的 FDM 打印工艺参数。
    """

    # 流量倍率（1.0 = 100%）/ Extrusion flow multiplier (1.0 = 100%).
    flow_ratio: float = 1.0
    # 首层流量倍率 / First-layer extrusion flow multiplier.
    first_layer_flow_ratio: float = 1.0
    # 首层打印速度倍率（如 0.5 表示 50%）/ First-layer feedrate multiplier (e.g. 0.5 = 50%).
    first_layer_speed_factor: float = 1.0
    # 最小层时间（秒，0 表示关闭）/ Minimum layer time in seconds (0 disables slowdown).
    min_layer_time_s: float = 0.0
    # 最小层时间降速时的最低进给速度（mm/min）/ Floor feedrate when slowing down short layers.
    min_feedrate_mm_min: float = 300.0
    # 冷却风扇转速百分比（0~100）/ Part cooling fan speed percentage (0-100).
    fan_speed_percent: float = 100.0
    # 首层关闭风扇以增强粘附 / Keep part cooling fan off on the first layer for bed adhesion.
    first_layer_fan_off: bool = True
    # 耗材密度（g/cm³，PLA 约 1.24）/ Filament density in g/cm^3 (PLA ~ 1.24).
    filament_density_g_cm3: float = 1.24
    # 最大体积流量上限（mm³/s，0 表示关闭）/ Max volumetric flow cap in mm^3/s (0 disables).
    max_volumetric_speed_mm3_s: float = 15.0
    # 耗材直径（mm）/ Filament diameter in mm.
    filament_diameter_mm: float = DEFAULT_FILAMENT_DIAMETER_MM
    # 冷态嫁接首层界面参数 / Optional cold-grafting interface layer overrides.
    grafting_interface: ColdGraftingInterfaceSpec | None = None
    # 自定义起始/结束 G-code 模板 / Optional custom start & end G-code templates.
    start_gcode_template: str = ""
    end_gcode_template: str = ""

    def __post_init__(self) -> None:
        positive = (
            "flow_ratio",
            "first_layer_flow_ratio",
            "first_layer_speed_factor",
            "min_feedrate_mm_min",
            "filament_density_g_cm3",
            "filament_diameter_mm",
        )
        for name in positive:
            val = getattr(self, name)
            if not math.isfinite(val) or val <= 0.0:
                raise ValueError(f"{name} must be finite and positive")
        for name in ("min_layer_time_s", "max_volumetric_speed_mm3_s"):
            val = getattr(self, name)
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"{name} must be finite and non-negative")
        if not math.isfinite(self.fan_speed_percent) or not (0.0 <= self.fan_speed_percent <= 100.0):
            raise ValueError("fan_speed_percent must be within [0, 100]")

    @property
    def fan_pwm(self) -> int:
        """Convert fan percentage [0, 100] to firmware PWM [0, 255]. / 风扇百分比转 PWM。"""
        return max(0, min(255, round(self.fan_speed_percent * 255.0 / 100.0)))


@dataclass(frozen=True, slots=True)
class PrintEstimate:
    """Estimated print time and filament usage. / 打印耗时与耗材消耗估算结果。"""

    total_time_s: float
    deposition_time_s: float
    travel_time_s: float
    deposition_length_mm: float
    travel_length_mm: float
    filament_volume_mm3: float
    filament_length_mm: float
    filament_mass_g: float
    layer_count: int
    retract_count: int

    def to_json(self) -> dict[str, Any]:
        return {
            "total_time_s": round(self.total_time_s, 3),
            "deposition_time_s": round(self.deposition_time_s, 3),
            "travel_time_s": round(self.travel_time_s, 3),
            "deposition_length_mm": round(self.deposition_length_mm, 3),
            "travel_length_mm": round(self.travel_length_mm, 3),
            "filament_volume_mm3": round(self.filament_volume_mm3, 3),
            "filament_length_mm": round(self.filament_length_mm, 3),
            "filament_mass_g": round(self.filament_mass_g, 3),
            "layer_count": self.layer_count,
            "retract_count": self.retract_count,
        }

    def format_summary(self) -> str:
        """Human-readable one-line summary. / 单行可读估算摘要。"""
        mins, secs = divmod(round(self.total_time_s), 60)
        hours, mins = divmod(mins, 60)
        time_str = f"{hours}h {mins:02d}m {secs:02d}s" if hours else f"{mins}m {secs:02d}s"
        return (
            f"Time {time_str} | Filament {self.filament_length_mm / 1000.0:.2f} m "
            f"({self.filament_mass_g:.1f} g) | Layers {self.layer_count}"
        )


def _interface_layer_ids(toolpath: GeneratedToolpath, layer_count: int) -> frozenset[str]:
    ids: list[str] = []
    seen: set[str] = set()
    for pt in toolpath.points:
        if pt.layer_id not in seen:
            seen.add(pt.layer_id)
            ids.append(pt.layer_id)
            if len(ids) >= layer_count:
                break
    return frozenset(ids)


def apply_process_settings(
    toolpath: GeneratedToolpath,
    settings: ProcessGCodeSettings,
) -> GeneratedToolpath:
    """Apply flow ratio, first-layer/grafting overrides, Q_max cap, and min-layer-time slowdown."""
    if not toolpath.points:
        return toolpath
    first_layer_id = toolpath.points[0].layer_id
    grafting = settings.grafting_interface
    graft_layers = (
        _interface_layer_ids(toolpath, grafting.interface_layers)
        if (grafting is not None and grafting.enabled)
        else frozenset()
    )
    # 第一步：首层/嫁接界面速度与流量倍率、体育场截面积及 Q_max 限速 / Pass 1.
    adjusted: list[ToolpathPoint] = []
    prev_point: ToolpathPoint | None = None
    for pt in toolpath.points:
        adjusted.append(
            _apply_point_overrides(
                pt,
                prev_point,
                settings,
                is_first_layer=(pt.layer_id == first_layer_id),
                is_graft_layer=(pt.layer_id in graft_layers),
            )
        )
        prev_point = pt
    # 第二步：最小层时间降速 / Pass 2: minimum layer time slowdown.
    if settings.min_layer_time_s > 0.0:
        adjusted = _apply_min_layer_time(adjusted, settings)
    return replace(toolpath, points=tuple(adjusted))


def _resolve_point_volume(
    point: ToolpathPoint,
    prev_point: ToolpathPoint | None,
    flow: float,
    *,
    force_stadium: bool,
) -> float:
    width = point.bead_width_mm
    height = point.layer_height_mm
    has_geom = width is not None and height is not None and prev_point is not None
    if has_geom and (force_stadium or point.material_volume_mm3 is None):
        assert width is not None and height is not None and prev_point is not None
        arc_len = math.dist(prev_point.position, point.position)
        return arc_len * stadium_area_mm2(width, height) * flow
    return (point.material_volume_mm3 or 0.0) * flow


def _resolve_point_feed(
    point: ToolpathPoint,
    settings: ProcessGCodeSettings,
    flow: float,
    speed: float,
) -> float | None:
    if point.feedrate_mm_min is None:
        return None
    new_feed = (
        max(settings.min_feedrate_mm_min, point.feedrate_mm_min * speed)
        if speed != 1.0
        else point.feedrate_mm_min
    )
    if (
        settings.max_volumetric_speed_mm3_s > 0.0
        and point.bead_width_mm is not None
        and point.layer_height_mm is not None
    ):
        new_feed = cap_feedrate_by_volumetric_flow(
            new_feed,
            point.bead_width_mm,
            point.layer_height_mm,
            settings.max_volumetric_speed_mm3_s,
            flow_ratio=flow,
        )
    return new_feed


def _apply_point_overrides(
    point: ToolpathPoint,
    prev_point: ToolpathPoint | None,
    settings: ProcessGCodeSettings,
    *,
    is_first_layer: bool,
    is_graft_layer: bool = False,
) -> ToolpathPoint:
    if point.point_type != "deposition":
        return point
    flow = settings.first_layer_flow_ratio if is_first_layer else settings.flow_ratio
    speed = settings.first_layer_speed_factor if is_first_layer else 1.0
    if is_graft_layer and settings.grafting_interface is not None:
        flow *= settings.grafting_interface.flow_ratio
        speed *= settings.grafting_interface.speed_factor
    new_vol = _resolve_point_volume(point, prev_point, flow, force_stadium=is_graft_layer)
    new_feed = _resolve_point_feed(point, settings, flow, speed)
    if new_vol == point.material_volume_mm3 and new_feed == point.feedrate_mm_min:
        return point
    return replace(point, material_volume_mm3=new_vol, feedrate_mm_min=new_feed)


def _apply_min_layer_time(
    points: list[ToolpathPoint],
    settings: ProcessGCodeSettings,
) -> list[ToolpathPoint]:
    """Slow down deposition moves in layers faster than *min_layer_time_s*.
    对预计耗时低于最小层时间的层按比例降低沉积进给速度。
    """
    layer_dep_s: dict[str, float] = {}
    layer_other_s: dict[str, float] = {}
    for prev, curr in zip(points, points[1:], strict=False):
        dt = _segment_duration_s(prev, curr)
        bucket = layer_dep_s if curr.point_type == "deposition" else layer_other_s
        bucket[curr.layer_id] = bucket.get(curr.layer_id, 0.0) + dt

    scale_by_layer: dict[str, float] = {}
    for layer_id, dep_s in layer_dep_s.items():
        if dep_s <= 1.0e-9:
            continue
        total_s = dep_s + layer_other_s.get(layer_id, 0.0)
        if total_s < settings.min_layer_time_s:
            needed_dep_s = max(dep_s, settings.min_layer_time_s - layer_other_s.get(layer_id, 0.0))
            scale_by_layer[layer_id] = dep_s / needed_dep_s

    if not scale_by_layer:
        return points
    out: list[ToolpathPoint] = []
    for pt in points:
        factor = scale_by_layer.get(pt.layer_id)
        if factor is not None and pt.point_type == "deposition" and pt.feedrate_mm_min is not None:
            slowed = max(settings.min_feedrate_mm_min, pt.feedrate_mm_min * factor)
            out.append(replace(pt, feedrate_mm_min=slowed))
        else:
            out.append(pt)
    return out


def _segment_duration_s(prev: ToolpathPoint, curr: ToolpathPoint) -> float:
    dist = math.dist(prev.position, curr.position)
    feed = curr.feedrate_mm_min or 600.0
    return (dist / feed) * 60.0 if feed > 0.0 else 0.0


def estimate_print_metrics(
    toolpath: GeneratedToolpath,
    nozzle: NozzleProfile,
    *,
    trajectory: MachineAxisTrajectory | None = None,
    filament_density_g_cm3: float = 1.24,
    material: MaterialProfile | None = None,
) -> PrintEstimate:
    """Estimate print duration, filament length, and filament mass.
    估算总打印时间、沉积/空移时间与路径长度、耗材长度与重量。
    """
    dep_s = 0.0
    travel_s = 0.0
    dep_len = 0.0
    travel_len = 0.0
    vol_mm3 = 0.0
    layers: set[str] = set()
    for idx, pt in enumerate(toolpath.points):
        layers.add(pt.layer_id)
        if pt.point_type == "deposition":
            vol_mm3 += pt.material_volume_mm3 or 0.0
        if idx == 0:
            continue
        prev = toolpath.points[idx - 1]
        seg_len = math.dist(prev.position, pt.position)
        if trajectory is not None and len(trajectory.samples) == len(toolpath.points):
            dt = max(0.0, trajectory.samples[idx].time_s - trajectory.samples[idx - 1].time_s)
        else:
            dt = _segment_duration_s(prev, pt)
        if pt.point_type == "deposition":
            dep_len += seg_len
            dep_s += dt
        else:
            travel_len += seg_len
            travel_s += dt
    area = filament_area_mm2_for_setup(nozzle, material)
    density = (
        float(material.density_g_cm3)
        if material is not None and getattr(material, "density_g_cm3", None)
        else filament_density_g_cm3
    )
    fil_len = vol_mm3 / area if area > 0.0 else 0.0
    fil_mass = vol_mm3 * density / 1000.0
    retracts = sum(1 for ev in toolpath.events if ev.event_type == "retract")
    return PrintEstimate(
        total_time_s=dep_s + travel_s,
        deposition_time_s=dep_s,
        travel_time_s=travel_s,
        deposition_length_mm=dep_len,
        travel_length_mm=travel_len,
        filament_volume_mm3=vol_mm3,
        filament_length_mm=fil_len,
        filament_mass_g=fil_mass,
        layer_count=len(layers),
        retract_count=retracts,
    )


def wrap_process_gcode(
    motion_gcode: str,
    toolpath: GeneratedToolpath,
    settings: ProcessGCodeSettings,
    *,
    template_vars: dict[str, Any] | None = None,
) -> str:
    """Inject cooling fan commands (M106/M107) and custom start/end templates losslessly.
    无损注入风扇指令（M106/M107）与自定义起止模板，并保留标记以便回读前还原。
    """
    lines = motion_gcode.splitlines()
    if not lines or lines[-1].partition(";")[0].strip() != "M2":
        raise ValueError("motion program must terminate with M2")
    body = _inject_fan_commands(lines[:-1], toolpath, settings)
    vars_map = {"fan_pwm": settings.fan_pwm, **(template_vars or {})}
    start_block = _render_template_block(
        settings.start_gcode_template, _START_BEGIN, _START_END, vars_map
    )
    end_block = _render_template_block(
        settings.end_gcode_template, _END_BEGIN, _END_END, vars_map
    )
    # 结束前若开启了风扇则关停 / Turn off cooling fan before program end.
    fan_off = [f"M107 {_FAN_TAG}"] if settings.fan_pwm > 0 else []
    return "\n".join([*start_block, *body, *fan_off, *end_block, lines[-1]]) + "\n"


def _fan_schedule(
    toolpath: GeneratedToolpath,
    settings: ProcessGCodeSettings,
) -> tuple[str, int | None, int]:
    """Return ``(initial_command, resume_move_index, resume_pwm)`` for layer-based cooling."""
    grafting = settings.grafting_interface
    resume_pwm = settings.fan_pwm
    if grafting is not None and grafting.enabled:
        protected = _interface_layer_ids(toolpath, grafting.interface_layers)
        init_cmd = "M107" if grafting.fan_pwm == 0 else f"M106 S{grafting.fan_pwm}"
        if resume_pwm == grafting.fan_pwm:
            return init_cmd, None, resume_pwm
        resume_idx = next(
            (i for i, pt in enumerate(toolpath.points) if pt.layer_id not in protected),
            None,
        )
        return init_cmd, resume_idx, resume_pwm
    first_layer = toolpath.points[0].layer_id
    init_cmd = "M107" if (settings.first_layer_fan_off or resume_pwm == 0) else f"M106 S{resume_pwm}"
    resume_idx = (
        next((i for i, pt in enumerate(toolpath.points) if pt.layer_id != first_layer), None)
        if (settings.first_layer_fan_off and resume_pwm > 0)
        else None
    )
    return init_cmd, resume_idx, resume_pwm


def _inject_fan_commands(
    body_lines: list[str],
    toolpath: GeneratedToolpath,
    settings: ProcessGCodeSettings,
) -> list[str]:
    """Insert initial fan state and resume fan command before the corresponding moves."""
    if not toolpath.points:
        return body_lines
    init_cmd, resume_idx, resume_pwm = _fan_schedule(toolpath, settings)
    out: list[str] = []
    move_idx = 0
    for line in body_lines:
        code = line.partition(";")[0].strip()
        if code.startswith(("G0 ", "G1 ", "G0\t", "G1\t")):
            if move_idx == 0:
                out.append(f"{init_cmd} {_FAN_TAG}")
            if resume_idx is not None and move_idx == resume_idx:
                cmd = "M107" if resume_pwm == 0 else f"M106 S{resume_pwm}"
                out.append(f"{cmd} {_FAN_TAG}")
            move_idx += 1
        out.append(line)
    return out


def _render_template_block(
    template: str,
    begin_marker: str,
    end_marker: str,
    variables: dict[str, Any],
) -> list[str]:
    text = template.strip()
    if not text:
        return []
    rendered = text.format_map(_SafeFormatDict(variables))
    return [begin_marker, *rendered.splitlines(), end_marker]


class _SafeFormatDict(dict):
    """Leave unknown template placeholders intact instead of crashing. / 未定义占位符原样保留。"""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def unwrap_checked_process_gcode(gcode: str) -> str:
    """Strip tagged process fan & template blocks to recover the exact checked motion G-code.
    剥离带标记的风扇与模板块，无损还原供严格运动回读校验的 G-code。
    """
    out: list[str] = []
    in_block: str | None = None
    for line in gcode.splitlines():
        stripped = line.strip()
        if stripped == _START_BEGIN:
            in_block = _START_END
            continue
        if stripped == _END_BEGIN:
            in_block = _END_END
            continue
        if in_block is not None:
            if stripped == in_block:
                in_block = None
            continue
        if _FAN_TAG in line:
            continue
        out.append(line)
    if in_block is not None:
        raise ValueError("unclosed process G-code template block")
    return "\n".join(out) + "\n"


__all__ = [
    "PrintEstimate",
    "ProcessGCodeSettings",
    "apply_process_settings",
    "estimate_print_metrics",
    "unwrap_checked_process_gcode",
    "wrap_process_gcode",
]
