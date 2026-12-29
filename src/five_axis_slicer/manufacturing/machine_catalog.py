"""Built-in 5-axis machine architectures and multi-firmware dialect catalog.

Decouples the three layers of 5-axis additive manufacturing:
1. Geometry toolpath (workpiece frame, machine- & firmware-agnostic)
2. Machine architecture & kinematics (CoreXY-AC, i3-AC, Head-Table BC)
3. Firmware / controller dialect (Klipper, RepRapFirmware/Duet, Marlin, Own-AC)
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, replace
from typing import Any

from .hardware_prefs import load_hardware_output_dict, save_hardware_output_dict
from .machine import BuildSurface, JointSpec, MachineProfile, MountDatum, PostAxisMap

ARCHITECTURE_KINDS: tuple[str, ...] = (
    "corexy_ac",
    "i3_ac",
    "head_table_bc",
    "robotic_arm_6axis",
    "cartesian",
)
FIRMWARE_DIALECT_KEYS: tuple[str, ...] = (
    "klipper_5axis",
    "rrf_duet_5axis",
    "marlin_5axis",
    "robot_6axis_am",
    "own_ac_reference",
)
_SETTINGS_ORG = "5AxisSclicer"
_SETTINGS_APP = "5AxisSclicer V2.0"
_SETTINGS_KEY = "hardware_output_config_json"


@dataclass(frozen=True, slots=True)
class FirmwareDialectSpec:
    key: str
    title_zh: str
    title_en: str
    summary_zh: str
    summary_en: str
    default_rotary_words: tuple[str, str]
    default_extrusion_mode: str
    fan_scale: float
    pa_command: str
    default_pa_value: float


FIRMWARE_SPECS: dict[str, FirmwareDialectSpec] = {
    "klipper_5axis": FirmwareDialectSpec(
        key="klipper_5axis",
        title_zh="Klipper 五轴固件",
        title_en="Klipper 5-Axis",
        summary_zh="SET_VELOCITY_LIMIT / SET_PRESSURE_ADVANCE / M106 S0–255 / TURN_OFF_HEATERS",
        summary_en="SET_VELOCITY_LIMIT / SET_PRESSURE_ADVANCE / M106 S0–255 / TURN_OFF_HEATERS",
        default_rotary_words=("A", "C"),
        default_extrusion_mode="relative",
        fan_scale=255.0,
        pa_command="SET_PRESSURE_ADVANCE",
        default_pa_value=0.04,
    ),
    "rrf_duet_5axis": FirmwareDialectSpec(
        key="rrf_duet_5axis",
        title_zh="RepRapFirmware (Duet) 五轴",
        title_en="RepRapFirmware (Duet) 5-Axis",
        summary_zh="M564 / M572 压力提前 / M106 P0 S0–1 / G10 P0 控温 / 支持 U,V 或 A,C 轴",
        summary_en="M564 / M572 PA / M106 P0 S0–1 / G10 P0 heater / U,V or A,C axes",
        default_rotary_words=("A", "C"),
        default_extrusion_mode="relative",
        fan_scale=1.0,
        pa_command="M572",
        default_pa_value=0.04,
    ),
    "marlin_5axis": FirmwareDialectSpec(
        key="marlin_5axis",
        title_zh="Marlin 2.1+ 五轴固件",
        title_en="Marlin 2.1+ 5-Axis",
        summary_zh="M900 线性提前 / 默认 M82 绝对挤出 / M106 S0–255 / M104+M140 控温",
        summary_en="M900 Linear Advance / M82 absolute E / M106 S0–255 / M104+M140",
        default_rotary_words=("A", "C"),
        default_extrusion_mode="absolute",
        fan_scale=255.0,
        pa_command="M900",
        default_pa_value=0.06,
    ),
    "robot_6axis_am": FirmwareDialectSpec(
        key="robot_6axis_am",
        title_zh="LinuxCNC / ROS2 六轴机械臂",
        title_en="LinuxCNC / ROS2 6-Axis Arm",
        summary_zh="$BASE/$TOOL 坐标系 / TCP+RPY (X Y Z A B C) + 关节角注释 (; JOINTS_DEG)",
        summary_en="$BASE/$TOOL frames / TCP+RPY (X Y Z A B C) + joint telemetry (; JOINTS_DEG)",
        default_rotary_words=("A", "C"),
        default_extrusion_mode="relative",
        fan_scale=255.0,
        pa_command="",
        default_pa_value=0.0,
    ),
    "own_ac_reference": FirmwareDialectSpec(
        key="own_ac_reference",
        title_zh="LinuxCNC / ISO 6983 标准五轴 (RS-274)",
        title_en="LinuxCNC / ISO 6983 5-Axis (RS-274)",
        summary_zh="严格保留 G21/G90/M83/G94/M2 原始核验输出，供论文与回读对比",
        summary_en="Unmodified canonical G21/G90/M83/G94/M2 output for strict readback",
        default_rotary_words=("A", "C"),
        default_extrusion_mode="relative",
        fan_scale=255.0,
        pa_command="",
        default_pa_value=0.0,
    ),
}

ARCHITECTURE_LABELS_ZH: dict[str, str] = {
    "corexy_ac": "CoreXY + AC 双转台（箱体框架）",
    "i3_ac": "i3 龙门 + AC 双转台（Y 移床）",
    "head_table_bc": "B 摆头 + C 转台（喷头倾转）",
    "robotic_arm_6axis": "六轴增材制造机械臂（6R + 固定热床台）",
    "cartesian": "三轴笛卡尔基准",
}
ARCHITECTURE_LABELS_EN: dict[str, str] = {
    "corexy_ac": "CoreXY + AC Dual-Rotary Table",
    "i3_ac": "i3 Gantry + AC Table (Moving Y Bed)",
    "head_table_bc": "B-Tilting Head + C Rotary Table",
    "robotic_arm_6axis": "6-Axis AM Robotic Arm (6R + Fixed Pedestal)",
    "cartesian": "3-Axis Cartesian Reference",
}
ROTARY_PAIR_PRESETS: tuple[tuple[str, str], ...] = (
    ("A", "C"),
    ("U", "V"),
    ("B", "C"),
    ("I", "J"),
)


@dataclass(frozen=True, slots=True)
class HardwareOutputConfig:
    """User-selected firmware dialect, axis mapping, kinematics & optional custom CAD."""

    firmware_key: str = "klipper_5axis"
    architecture_override: str = "auto"
    rotary_word_1: str = "A"
    rotary_word_2: str = "C"
    rotary_sign_1: float = 1.0
    rotary_sign_2: float = 1.0
    extrusion_mode: str = "relative"
    pressure_advance: float = 0.04
    head_pivot_arm_mm: float = 42.0
    normalize_5axis_feedrate: bool = True
    nozzle_temp_c: float = 210.0
    bed_temp_c: float = 60.0
    custom_step_path: str = ""
    custom_step_link_map: tuple[tuple[str, str], ...] = ()
    custom_stl_links: tuple[tuple[str, str], ...] = ()

    @property
    def custom_link_count(self) -> int:
        return len(self.custom_step_link_map) + len(self.custom_stl_links)

    @property
    def has_custom_cad(self) -> bool:
        return bool(
            (self.custom_step_path and self.custom_step_link_map) or self.custom_stl_links
        )

    def with_firmware(self, firmware_key: str) -> HardwareOutputConfig:
        spec = FIRMWARE_SPECS.get(firmware_key, FIRMWARE_SPECS["klipper_5axis"])
        return replace(
            self,
            firmware_key=spec.key,
            extrusion_mode=spec.default_extrusion_mode,
            pressure_advance=spec.default_pa_value,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "firmware_key": self.firmware_key,
            "architecture_override": self.architecture_override,
            "rotary_word_1": self.rotary_word_1,
            "rotary_word_2": self.rotary_word_2,
            "rotary_sign_1": self.rotary_sign_1,
            "rotary_sign_2": self.rotary_sign_2,
            "extrusion_mode": self.extrusion_mode,
            "pressure_advance": self.pressure_advance,
            "head_pivot_arm_mm": self.head_pivot_arm_mm,
            "normalize_5axis_feedrate": self.normalize_5axis_feedrate,
            "nozzle_temp_c": self.nozzle_temp_c,
            "bed_temp_c": self.bed_temp_c,
            "custom_step_path": self.custom_step_path,
            "custom_step_link_map": [list(pair) for pair in self.custom_step_link_map],
            "custom_stl_links": [list(pair) for pair in self.custom_stl_links],
        }

    @classmethod
    def from_json(cls, payload: dict[str, Any]) -> HardwareOutputConfig:
        fw = str(payload.get("firmware_key", "klipper_5axis"))
        if fw not in FIRMWARE_SPECS:
            fw = "klipper_5axis"
        arch = str(payload.get("architecture_override", "auto"))
        if arch not in ("auto", *ARCHITECTURE_KINDS):
            arch = "auto"
        ext = str(payload.get("extrusion_mode", "relative"))
        if ext not in ("relative", "absolute"):
            ext = "relative"
        step_map = tuple(
            (str(p[0]), str(p[1]))
            for p in payload.get("custom_step_link_map", ())
            if isinstance(p, (list, tuple)) and len(p) == 2
        )
        stl_map = tuple(
            (str(p[0]), str(p[1]))
            for p in payload.get("custom_stl_links", ())
            if isinstance(p, (list, tuple)) and len(p) == 2
        )
        return cls(
            firmware_key=fw,
            architecture_override=arch,
            rotary_word_1=str(payload.get("rotary_word_1", "A")).upper()[:1] or "A",
            rotary_word_2=str(payload.get("rotary_word_2", "C")).upper()[:1] or "C",
            rotary_sign_1=-1.0 if float(payload.get("rotary_sign_1", 1.0)) < 0 else 1.0,
            rotary_sign_2=-1.0 if float(payload.get("rotary_sign_2", 1.0)) < 0 else 1.0,
            extrusion_mode=ext,
            pressure_advance=max(0.0, min(2.0, float(payload.get("pressure_advance", 0.04)))),
            head_pivot_arm_mm=max(5.0, min(200.0, float(payload.get("head_pivot_arm_mm", 42.0)))),
            normalize_5axis_feedrate=bool(payload.get("normalize_5axis_feedrate", True)),
            nozzle_temp_c=max(0.0, min(380.0, float(payload.get("nozzle_temp_c", 210.0)))),
            bed_temp_c=max(0.0, min(150.0, float(payload.get("bed_temp_c", 60.0)))),
            custom_step_path=str(payload.get("custom_step_path", "")),
            custom_step_link_map=step_map,
            custom_stl_links=stl_map,
        )


def load_hardware_output_config() -> HardwareOutputConfig:
    """Load persisted hardware/firmware config from JSON store, falling back to QSettings."""
    stored = load_hardware_output_dict()
    if stored:
        return HardwareOutputConfig.from_json(stored)
    if os.environ.get("FIVE_AXIS_HARDWARE_STORE", "").strip():
        return HardwareOutputConfig()
    try:
        from PyQt5.QtCore import QSettings

        raw = QSettings(_SETTINGS_ORG, _SETTINGS_APP).value(_SETTINGS_KEY, "")
        if isinstance(raw, str) and raw.strip():
            data = json.loads(raw)
            if isinstance(data, dict):
                return HardwareOutputConfig.from_json(data)
    except Exception:
        pass
    return HardwareOutputConfig()


def save_hardware_output_config(config: HardwareOutputConfig) -> None:
    """Persist hardware/firmware config to JSON store (and mirror to QSettings when unisolated)."""
    payload = config.to_json()
    save_hardware_output_dict(payload)
    if os.environ.get("FIVE_AXIS_HARDWARE_STORE", "").strip():
        return
    try:
        from PyQt5.QtCore import QSettings

        settings = QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        settings.setValue(_SETTINGS_KEY, json.dumps(payload, ensure_ascii=False))
        settings.sync()
    except Exception:
        pass


def _lin_joint(
    jid: str,
    parent: str,
    child: str,
    axis: tuple[float, float, float],
    *,
    motion_side: str = "tool",
    lo: float = 0.0,
    hi: float = 300.0,
    vel: float = 180.0,
    acc: float = 3000.0,
) -> JointSpec:
    return JointSpec(
        joint_id=jid,
        name=f"{jid} linear axis",
        parent_link_id=parent,
        child_link_id=child,
        joint_type="linear",
        motion_side=motion_side,
        axis_direction=axis,
        soft_limit_min=lo,
        soft_limit_max=hi,
        max_velocity=vel,
        max_acceleration=acc,
        post_axis_map=PostAxisMap(jid, "mm"),
    )


def _rot_joint(
    jid: str,
    parent: str,
    child: str,
    axis: tuple[float, float, float],
    *,
    motion_side: str,
    lo_deg: float,
    hi_deg: float,
    vel_deg: float = 90.0,
    acc_deg: float = 180.0,
    rotation_center_mm: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> JointSpec:
    return JointSpec(
        joint_id=jid,
        name=f"{jid} rotary axis",
        parent_link_id=parent,
        child_link_id=child,
        joint_type="rotary",
        motion_side=motion_side,
        axis_direction=axis,
        rotation_center_mm=rotation_center_mm,
        soft_limit_min=math.radians(lo_deg),
        soft_limit_max=math.radians(hi_deg),
        max_velocity=math.radians(vel_deg),
        max_acceleration=math.radians(acc_deg),
        post_axis_map=PostAxisMap(jid, "deg"),
    )


def corexy_ac_profile() -> MachineProfile:
    """Built-in CoreXY + AC dual-rotary trunnion table machine template."""
    plate = BuildSurface("corexy_ac_plate", "CoreXY AC rotary table", "circle", diameter_mm=220.0, thickness_mm=8.0)
    return MachineProfile(
        profile_id="builtin.machine.corexy_ac.v1",
        name="CoreXY + AC 双转台 / CoreXY AC Trunnion",
        version=1,
        root_link_id="machine",
        tool_link_id="tool",
        workpiece_link_id="c_table",
        reference_only=False,
        manufacturer="5AxisSclicer",
        model="CoreXY-AC 5-Axis FDM",
        source_uri="builtin://machine/corexy-ac/v1",
        joints=(
            _lin_joint("X", "machine", "x_carriage", (1.0, 0.0, 0.0), lo=-150.0, hi=150.0, vel=180.0, acc=3000.0),
            _lin_joint("Y", "x_carriage", "y_carriage", (0.0, 1.0, 0.0), lo=-150.0, hi=150.0, vel=180.0, acc=3000.0),
            _lin_joint("Z", "y_carriage", "tool", (0.0, 0.0, 1.0), lo=-40.0, hi=300.0, vel=20.0, acc=500.0),
            _rot_joint("A", "machine", "a_cradle", (1.0, 0.0, 0.0), motion_side="workpiece", lo_deg=-105.0, hi_deg=105.0),
            _rot_joint("C", "a_cradle", "c_table", (0.0, 0.0, 1.0), motion_side="workpiece", lo_deg=-360.0, hi_deg=360.0, vel_deg=120.0),
        ),
        mount_datums=(MountDatum("build_plate_mount", "Rotary table center", "c_table", build_surface_id=plate.surface_id),),
        build_surfaces=(plate,),
    ).validate()


def i3_ac_profile() -> MachineProfile:
    """Built-in i3 gantry + moving-Y AC dual-rotary table machine template."""
    plate = BuildSurface("i3_ac_plate", "i3 AC rotary table", "circle", diameter_mm=200.0, thickness_mm=8.0)
    return MachineProfile(
        profile_id="builtin.machine.i3_ac.v1",
        name="i3 龙门 + AC 双转台 / i3 Gantry AC Trunnion",
        version=1,
        root_link_id="machine",
        tool_link_id="tool",
        workpiece_link_id="c_table",
        reference_only=False,
        manufacturer="5AxisSclicer",
        model="i3-AC 5-Axis FDM",
        source_uri="builtin://machine/i3-ac/v1",
        joints=(
            _lin_joint("X", "machine", "x_carriage", (1.0, 0.0, 0.0), lo=-125.0, hi=125.0, vel=120.0, acc=1800.0),
            _lin_joint("Z", "x_carriage", "tool", (0.0, 0.0, 1.0), lo=-40.0, hi=250.0, vel=15.0, acc=300.0),
            _lin_joint("Y", "machine", "y_bed", (0.0, 1.0, 0.0), motion_side="workpiece", lo=-125.0, hi=125.0, vel=100.0, acc=1200.0),
            _rot_joint("A", "y_bed", "a_cradle", (1.0, 0.0, 0.0), motion_side="workpiece", lo_deg=-95.0, hi_deg=95.0, vel_deg=60.0),
            _rot_joint("C", "a_cradle", "c_table", (0.0, 0.0, 1.0), motion_side="workpiece", lo_deg=-360.0, hi_deg=360.0, vel_deg=100.0),
        ),
        mount_datums=(MountDatum("build_plate_mount", "Rotary table center", "c_table", build_surface_id=plate.surface_id),),
        build_surfaces=(plate,),
    ).validate()


def head_table_bc_profile(pivot_arm_mm: float = 42.0) -> MachineProfile:
    """Built-in B-tilting printhead + C rotary platter machine template.

    Convention: Joint ``B`` rotates ``tool`` around parent ``z_head`` Y-axis
    at ``rotation_center_mm = (0.0, 0.0, pivot_arm_mm)``. With nozzle tip at
    local ``(0, 0, -L)`` in ``tool`` frame, forward kinematics yields
    ``tip_mach = (X - (P + L)*sin(B), Y, Z + P*(1 - cos(B)) - L*cos(B))``.
    """
    arm = float(pivot_arm_mm)
    plate = BuildSurface("head_table_bc_plate", "BC rotary platter", "circle", diameter_mm=220.0, thickness_mm=8.0)
    return MachineProfile(
        profile_id="builtin.machine.head_table_bc.v1",
        name="B 摆头 + C 转台 / B-Tilting Head + C-Table",
        version=1,
        root_link_id="machine",
        tool_link_id="tool",
        workpiece_link_id="c_table",
        reference_only=False,
        manufacturer="5AxisSclicer",
        model="BC Head-Table 5-Axis FDM",
        source_uri="builtin://machine/head-table-bc/v1",
        joints=(
            _lin_joint("X", "machine", "x_carriage", (1.0, 0.0, 0.0), lo=-150.0, hi=150.0, vel=150.0, acc=2500.0),
            _lin_joint("Y", "x_carriage", "y_carriage", (0.0, 1.0, 0.0), lo=-150.0, hi=150.0, vel=150.0, acc=2500.0),
            _lin_joint("Z", "y_carriage", "z_head", (0.0, 0.0, 1.0), lo=-40.0, hi=280.0, vel=20.0, acc=400.0),
            _rot_joint(
                "B", "z_head", "tool", (0.0, 1.0, 0.0),
                motion_side="tool", lo_deg=-95.0, hi_deg=95.0, vel_deg=60.0,
                rotation_center_mm=(0.0, 0.0, arm),
            ),
            _rot_joint("C", "machine", "c_table", (0.0, 0.0, 1.0), motion_side="workpiece", lo_deg=-360.0, hi_deg=360.0, vel_deg=120.0),
        ),
        mount_datums=(MountDatum("build_plate_mount", "Rotary platter center", "c_table", build_surface_id=plate.surface_id),),
        build_surfaces=(plate,),
    ).validate()


def _trans_4(tx: float, ty: float, tz: float, src: str, dst: str) -> Any:
    from .coordinates import RigidTransform

    mat = (
        (1.0, 0.0, 0.0, float(tx)),
        (0.0, 1.0, 0.0, float(ty)),
        (0.0, 0.0, 1.0, float(tz)),
        (0.0, 0.0, 0.0, 1.0),
    )
    return RigidTransform(mat, source_frame=src, target_frame=dst)


def _robot_joint(
    jid: str,
    word: str,
    parent: str,
    child: str,
    axis: tuple[float, float, float],
    t_zero: tuple[float, float, float],
    lo_deg: float,
    hi_deg: float,
    vel_deg: float,
    acc_deg: float,
) -> JointSpec:
    return JointSpec(
        joint_id=jid,
        name=f"{jid} robot revolute axis",
        parent_link_id=parent,
        child_link_id=child,
        joint_type="rotary",
        motion_side="tool",
        axis_direction=axis,
        rotation_center_mm=t_zero,
        soft_limit_min=math.radians(lo_deg),
        soft_limit_max=math.radians(hi_deg),
        max_velocity=math.radians(vel_deg),
        max_acceleration=math.radians(acc_deg),
        T_parent_from_child_zero=_trans_4(t_zero[0], t_zero[1], t_zero[2], child, parent),
        post_axis_map=PostAxisMap(word, "deg"),
    )


def robotic_arm_6axis_profile(
    *,
    profile_id: str = "builtin.machine.robotic_arm_6axis.v1",
    name: str = "六轴增材制造机械臂 / 6-Axis AM Robotic Arm",
    bed_diameter_mm: float = 320.0,
    base_x_mm: float = -420.0,
    base_z_mm: float = 220.0,
    a1_mm: float = 60.0,
    l2_mm: float = 360.0,
    d4_mm: float = 340.0,
    flange_len_mm: float = 65.0,
) -> MachineProfile:
    """Built-in 6R spherical-wrist industrial AM robotic arm + fixed heated pedestal."""
    plate = BuildSurface(
        "robotic_arm_pedestal_plate",
        "Stationary heated AM pedestal",
        "circle",
        diameter_mm=float(bed_diameter_mm),
        thickness_mm=12.0,
    )
    return MachineProfile(
        profile_id=profile_id,
        name=name,
        version=1,
        root_link_id="machine",
        tool_link_id="tool_flange",
        workpiece_link_id="machine",
        reference_only=False,
        manufacturer="5AxisSclicer",
        model="AM-6R-700 Robotic Cell",
        source_uri="builtin://machine/robotic-arm-6axis/v1",
        joints=(
            _robot_joint("J1", "U", "machine", "j1_link", (0.0, 0.0, 1.0), (base_x_mm, 0.0, base_z_mm), -180.0, 180.0, 120.0, 240.0),
            _robot_joint("J2", "V", "j1_link", "j2_link", (0.0, 1.0, 0.0), (a1_mm, 0.0, 0.0), -110.0, 130.0, 100.0, 200.0),
            _robot_joint("J3", "W", "j2_link", "j3_link", (0.0, 1.0, 0.0), (0.0, 0.0, l2_mm), -150.0, 150.0, 120.0, 240.0),
            _robot_joint("J4", "A", "j3_link", "j4_link", (1.0, 0.0, 0.0), (d4_mm, 0.0, 0.0), -200.0, 200.0, 180.0, 360.0),
            _robot_joint("J5", "B", "j4_link", "j5_link", (0.0, 1.0, 0.0), (0.0, 0.0, 0.0), -135.0, 135.0, 180.0, 360.0),
            _robot_joint("J6", "C", "j5_link", "tool_flange", (0.0, 0.0, 1.0), (0.0, 0.0, -flange_len_mm), -360.0, 360.0, 220.0, 440.0),
        ),
        mount_datums=(
            MountDatum(
                "build_plate_mount",
                "Pedestal center",
                "machine",
                build_surface_id=plate.surface_id,
            ),
        ),
        build_surfaces=(plate,),
    ).validate()


def _infer_from_joints(joints: Any) -> str:
    rotaries = [j for j in joints if getattr(j, "joint_type", "") == "rotary"]
    if not rotaries:
        return "cartesian"
    if len(rotaries) >= 6:
        return "robotic_arm_6axis"
    if any(getattr(j, "motion_side", "") == "tool" for j in rotaries):
        return "head_table_bc"
    if any(getattr(j, "joint_id", "") == "Y" and getattr(j, "motion_side", "") == "workpiece" for j in joints):
        return "i3_ac"
    return "corexy_ac"


def infer_machine_architecture(
    machine_profile: Any | None,
    config: HardwareOutputConfig | None = None,
) -> str:
    """Resolve active 3D & kinematics architecture from override, profile id, or joints."""
    if config is not None and config.architecture_override in ARCHITECTURE_KINDS:
        return config.architecture_override
    if machine_profile is None:
        return "corexy_ac"
    pid = str(getattr(machine_profile, "profile_id", "") or "").lower()
    if "robot" in pid or "6axis" in pid or "6r" in pid:
        return "robotic_arm_6axis"
    if "head_table" in pid or "bc" in pid:
        return "head_table_bc"
    if "i3" in pid:
        return "i3_ac"
    return _infer_from_joints(getattr(machine_profile, "joints", ()) or ())


def resolve_builtin_machine_profile(
    profile_id: str | None = None,
    architecture: str | None = None,
) -> MachineProfile | None:
    """Resolve a built-in MachineProfile from explicit profile ID or architecture key."""
    from collections.abc import Callable
    from .own_printer import OWN_AC_ID, own_ac_profile

    mid = str(profile_id or "").strip()
    if mid == OWN_AC_ID:
        return own_ac_profile()
    arch = str(architecture or "").strip().lower()
    factories: dict[str, Callable[[], MachineProfile]] = {
        "corexy_ac": corexy_ac_profile,
        "i3_ac": i3_ac_profile,
        "head_table_bc": head_table_bc_profile,
        "robotic_arm_6axis": robotic_arm_6axis_profile,
    }
    factory = factories.get(arch)
    return factory() if factory is not None else None


__all__ = [
    "ARCHITECTURE_KINDS",
    "ARCHITECTURE_LABELS_EN",
    "ARCHITECTURE_LABELS_ZH",
    "FIRMWARE_DIALECT_KEYS",
    "FIRMWARE_SPECS",
    "FirmwareDialectSpec",
    "HardwareOutputConfig",
    "ROTARY_PAIR_PRESETS",
    "corexy_ac_profile",
    "head_table_bc_profile",
    "i3_ac_profile",
    "infer_machine_architecture",
    "load_hardware_output_config",
    "resolve_builtin_machine_profile",
    "robotic_arm_6axis_profile",
    "save_hardware_output_config",
]
