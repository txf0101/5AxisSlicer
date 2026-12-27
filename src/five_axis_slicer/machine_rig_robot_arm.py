"""High-detail PBR 3D CAD rig builder for the 6-axis industrial AM robotic arm cell.

Uses the exact same link-slot dict consumed by ``MachineOverlayRenderer``:
- ``frame``       : Cell baseplate, robot plinth/column at ``(base_x, 0)``, heated PEI pedestal at ``(0, 0, 0)``
- ``c_table``     : ``j1_link`` — Waist rotary turret (revolute J1 around Z)
- ``gantry``      : ``j2_link`` — Sculpted upper arm casting (revolute J2 around Y, length L2)
- ``x_carriage``  : ``j3_link`` — Elbow casting + J4 inline drive housing (revolute J3 around Y)
- ``z_stage``     : ``j4_link`` — Forearm roll tube + spherical wrist clevis (revolute J4 around X)
- ``a_cradle``    : ``j5_link`` — Hollow-wrist pitch block (revolute J5 around Y)
- ``head``        : ``tool_flange`` — ISO flange + high-flow AM extruder & dual cooling ducts
- ``nozzle``      : Hardened AM nozzle (local tip at (0, 0, 0), translated along flange -Z by tool length)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from .kinematics.robot_arm import RobotArmGeometry
from .machine_cad_assemblies import build_5axis_nozzle
from .machine_cad_primitives import (
    MAT_ALU_BLACK,
    MAT_ALU_CNC,
    MAT_ALU_DARK,
    MAT_BRASS,
    MAT_CHROME_ROD,
    MAT_PEI_GOLD,
    MAT_POLYMER_DARK,
    MAT_STAINLESS_RAIL,
    MAT_TEAL_ANODIZED,
    append_box_mat,
    append_chamfered_box,
    append_cylinder_axis,
    append_revolved_profile,
    pack_parts,
)

if TYPE_CHECKING:
    from .opengl_machine_geometries import MachineLayout

_MAT_ROBOT_WHITE = (0.90, 0.92, 0.94, 0.18, 0.34)
_MAT_ROBOT_ORANGE = (0.86, 0.39, 0.14, 0.22, 0.38)
_MAT_ROBOT_JOINT = (0.14, 0.16, 0.19, 0.55, 0.42)


def _robot_cell_base(
    geom: RobotArmGeometry, bed_r: float, lay: MachineLayout
) -> np.ndarray:
    """Static floor baseplate, robot mounting pedestal, and stationary heated AM build bed."""
    del lay
    parts: list[np.ndarray] = []
    bx, bz = geom.base_x_mm, geom.base_z_mm
    min_x = bx - 170.0
    max_x = max(bed_r + 80.0, 220.0)
    plate_w = max_x - min_x
    plate_d = max(bed_r * 2.5, 420.0)
    cx = 0.5 * (min_x + max_x)
    base_top = -120.0
    # Heavy welded steel cell baseplate & leveling pads.
    append_chamfered_box(parts, (cx, 0.0, base_top - 12.0), (plate_w, plate_d, 24.0), MAT_ALU_BLACK, chamfer=3.0)
    for sx in (min_x + 40.0, max_x - 40.0):
        for sy in (-plate_d * 0.42, plate_d * 0.42):
            append_cylinder_axis(parts, (sx, sy, base_top - 34.0), (sx, sy, base_top - 24.0), 22.0, 18.0, MAT_POLYMER_DARK, sides=16)
    # Robot pedestal riser bolted at (base_x, 0).
    append_chamfered_box(parts, (bx, 0.0, base_top + 48.0), (220.0, 220.0, 96.0), MAT_ALU_DARK, chamfer=4.0)
    append_revolved_profile(
        parts,
        ((105.0, base_top + 96.0), (96.0, base_top + 130.0), (88.0, bz - 58.0), (80.0, bz - 36.0)),
        _MAT_ROBOT_JOINT, sides=32,
    )
    append_revolved_profile(parts, ((82.0, bz - 40.0), (82.0, bz - 28.0)), MAT_TEAL_ANODIZED, sides=32)
    # Stationary heated circular PEI build pedestal with top surface at exact Z = 0.0!
    append_revolved_profile(
        parts,
        ((bed_r * 0.62, base_top), (bed_r * 0.62, -26.0), (bed_r * 0.96, -20.0), (bed_r * 1.02, -12.0)),
        MAT_ALU_DARK, sides=40,
    )
    append_revolved_profile(parts, ((bed_r, -12.0), (bed_r, -2.5)), MAT_ALU_CNC, sides=48)
    append_revolved_profile(parts, ((bed_r * 0.97, -2.5), (bed_r * 0.97, 0.0)), MAT_PEI_GOLD, sides=48)
    append_revolved_profile(parts, ((bed_r * 1.025, -8.5), (bed_r * 1.025, -5.0)), MAT_TEAL_ANODIZED, sides=48)
    # Cable conduit between robot plinth and heated bed pedestal.
    append_box_mat(parts, (0.5 * bx, 0.0, base_top + 10.0), (abs(bx) - 100.0, 42.0, 18.0), MAT_POLYMER_DARK)
    return pack_parts(parts)


def _robot_j1_turret(geom: RobotArmGeometry) -> np.ndarray:
    """J1 waist turret (local origin at base_x, 0, base_z; shoulder lug at (a1, 0, 0))."""
    parts: list[np.ndarray] = []
    a1 = geom.a1_mm
    append_cylinder_axis(parts, (0.0, 0.0, -28.0), (0.0, 0.0, 46.0), 74.0, 68.0, _MAT_ROBOT_WHITE, sides=32)
    append_cylinder_axis(parts, (0.0, 0.0, -28.0), (0.0, 0.0, -18.0), 78.0, 78.0, _MAT_ROBOT_JOINT, sides=32)
    # Forward shoulder fork cradling J2 axis at (a1, 0, 0).
    append_chamfered_box(parts, (a1 * 0.5, 0.0, 8.0), (a1 + 88.0, 108.0, 76.0), _MAT_ROBOT_WHITE, chamfer=8.0)
    append_cylinder_axis(parts, (a1, -78.0, 0.0), (a1, 78.0, 0.0), 46.0, 46.0, _MAT_ROBOT_JOINT, sides=28)
    append_cylinder_axis(parts, (a1, -86.0, 0.0), (a1, -72.0, 0.0), 34.0, 32.0, _MAT_ROBOT_ORANGE, sides=24)
    # Rear counterbalance J2 servo housing.
    append_cylinder_axis(parts, (-58.0, 0.0, 14.0), (-58.0, 56.0, 14.0), 30.0, 28.0, MAT_ALU_BLACK, sides=20)
    return pack_parts(parts)


def _robot_j2_upper_arm(geom: RobotArmGeometry) -> np.ndarray:
    """J2 sculpted upper arm spanning local (0, 0, 0) -> (0, 0, L2)."""
    parts: list[np.ndarray] = []
    l2 = geom.l2_mm
    append_cylinder_axis(parts, (0.0, -56.0, 0.0), (0.0, 56.0, 0.0), 44.0, 44.0, _MAT_ROBOT_JOINT, sides=28)
    append_chamfered_box(parts, (0.0, 0.0, l2 * 0.5), (72.0, 68.0, l2 - 12.0), _MAT_ROBOT_WHITE, chamfer=12.0)
    # Recessed side racing stripe & dress-pack cable rings.
    for sy in (-34.5, 34.5):
        append_box_mat(parts, (0.0, sy, l2 * 0.5), (16.0, 2.0, l2 * 0.72), _MAT_ROBOT_ORANGE)
    for zf in (0.28, 0.52, 0.76):
        append_cylinder_axis(parts, (-42.0, 0.0, l2 * zf), (-42.0, 0.0, l2 * zf + 14.0), 16.0, 16.0, MAT_POLYMER_DARK, sides=16)
    append_cylinder_axis(parts, (0.0, -52.0, l2), (0.0, 52.0, l2), 38.0, 38.0, _MAT_ROBOT_JOINT, sides=28)
    return pack_parts(parts)


def _robot_j3_elbow(geom: RobotArmGeometry) -> np.ndarray:
    """J3 elbow casting extending along +X toward d4 * 0.45."""
    parts: list[np.ndarray] = []
    seg = geom.d4_mm * 0.45
    append_chamfered_box(parts, (seg * 0.25, 0.0, 0.0), (seg + 92.0, 74.0, 78.0), _MAT_ROBOT_WHITE, chamfer=10.0)
    append_cylinder_axis(parts, (0.0, -48.0, 0.0), (0.0, 48.0, 0.0), 34.0, 34.0, _MAT_ROBOT_ORANGE, sides=24)
    # Rear inline J4 servo canister.
    append_cylinder_axis(parts, (-88.0, 0.0, 0.0), (-42.0, 0.0, 0.0), 26.0, 28.0, MAT_ALU_BLACK, sides=24)
    append_cylinder_axis(parts, (seg - 14.0, 0.0, 0.0), (seg + 6.0, 0.0, 0.0), 30.0, 28.0, _MAT_ROBOT_JOINT, sides=24)
    return pack_parts(parts)


def _robot_j4_forearm_roll(geom: RobotArmGeometry) -> np.ndarray:
    """J4 roll tube spanning local (-d4*0.55, 0, 0) -> spherical wrist center (0, 0, 0)."""
    parts: list[np.ndarray] = []
    x0 = -geom.d4_mm * 0.55
    append_cylinder_axis(parts, (x0, 0.0, 0.0), (-26.0, 0.0, 0.0), 26.0, 22.0, _MAT_ROBOT_WHITE, sides=28)
    append_cylinder_axis(parts, (x0 + 18.0, 0.0, 0.0), (x0 + 36.0, 0.0, 0.0), 27.5, 27.0, MAT_TEAL_ANODIZED, sides=28)
    # Wrist pitch clevis ears centered coaxially at (0, ±28, 0).
    for sy in (-26.0, 26.0):
        append_chamfered_box(parts, (-16.0, sy, 0.0), (48.0, 12.0, 38.0), _MAT_ROBOT_JOINT, chamfer=3.0)
    append_cylinder_axis(parts, (0.0, -35.0, 0.0), (0.0, 35.0, 0.0), 16.0, 16.0, MAT_CHROME_ROD, sides=24)
    return pack_parts(parts)


def _robot_j5_wrist_pitch(geom: RobotArmGeometry) -> np.ndarray:
    """J5 hollow-wrist pitch block from (0,0,0) down to flange (0,0,-flange_len)."""
    parts: list[np.ndarray] = []
    fl = geom.flange_len_mm
    append_cylinder_axis(parts, (0.0, -18.0, 0.0), (0.0, 18.0, 0.0), 21.0, 21.0, _MAT_ROBOT_WHITE, sides=24)
    append_cylinder_axis(parts, (0.0, 0.0, -fl + 4.0), (0.0, 0.0, 0.0), 20.0, 24.0, _MAT_ROBOT_JOINT, sides=28)
    append_cylinder_axis(parts, (0.0, 0.0, -fl), (0.0, 0.0, -fl + 6.0), 22.0, 22.0, MAT_STAINLESS_RAIL, sides=28)
    return pack_parts(parts)


def _robot_j6_extruder(noz_top: float) -> np.ndarray:
    """High-flow industrial AM pellet/filament extruder mounted on ISO tool flange."""
    parts: list[np.ndarray] = []
    # Origin is tool_flange (local Z = 0). Nozzle top sits at Z = -tool_length_mm.
    # For clean clearance across standard 10..20 mm nozzles, extruder base hovers above nozzle tip.
    base_z = max(2.0, noz_top)
    append_cylinder_axis(parts, (0.0, 0.0, 0.0), (0.0, 0.0, -10.0), 24.0, 20.0, MAT_ALU_DARK, sides=28)
    append_chamfered_box(parts, (0.0, 0.0, 20.0), (42.0, 40.0, 48.0), _MAT_ROBOT_JOINT, chamfer=3.5)
    append_box_mat(parts, (0.0, 21.0, 20.0), (30.0, 2.0, 32.0), MAT_TEAL_ANODIZED)
    # Servo feed motor barrel.
    append_cylinder_axis(parts, (20.0, 0.0, 28.0), (54.0, 0.0, 28.0), 16.0, 15.0, MAT_ALU_BLACK, sides=20)
    # Heatsink cooling fins & dual cooling ducts leading toward nozzle.
    for zf in range(0, 5):
        append_cylinder_axis(parts, (0.0, 0.0, -12.0 - zf * 3.0), (0.0, 0.0, -13.5 - zf * 3.0), 14.0, 14.0, MAT_BRASS, sides=24)
    for sy in (-16.0, 16.0):
        append_chamfered_box(parts, (0.0, sy, -base_z * 0.5), (14.0, 8.0, 18.0), _MAT_ROBOT_ORANGE, chamfer=1.5)
    return pack_parts(parts)


def build_robot_arm_rig(
    lay: MachineLayout,
    nozzle_rz: tuple[tuple[float, float], ...],
    geom: RobotArmGeometry | None = None,
) -> dict[str, np.ndarray]:
    """Build all 8 articulated PBR link arrays for the 6-axis AM robotic arm cell."""
    g = geom or RobotArmGeometry(-420.0, 0.0, 220.0, 60.0, 360.0, 340.0, 65.0)
    return {
        "frame": _robot_cell_base(g, lay.chuck_r, lay),
        "c_table": _robot_j1_turret(g),
        "gantry": _robot_j2_upper_arm(g),
        "x_carriage": _robot_j3_elbow(g),
        "z_stage": _robot_j4_forearm_roll(g),
        "a_cradle": _robot_j5_wrist_pitch(g),
        "head": _robot_j6_extruder(lay.noz_top),
        "nozzle": build_5axis_nozzle(nozzle_rz),
    }


__all__ = ["build_robot_arm_rig"]
