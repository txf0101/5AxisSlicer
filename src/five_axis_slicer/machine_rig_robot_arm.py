"""High-detail PBR 3D CAD rig builder for the 6-axis industrial AM robotic arm cell.

Uses the exact same link-slot dict consumed by ``MachineOverlayRenderer``:
- ``frame``       : Cell baseplate, robot plinth & column at ``(base_x, 0)``, heated PEI pedestal at ``(0, 0, 0)``
- ``c_table``     : ``j1_link`` — Waist rotary turret & shoulder clevis (revolute J1 around Z)
- ``gantry``      : ``j2_link`` — Sculpted upper arm casting (revolute J2 around Y, length L2)
- ``x_carriage``  : ``j3_link`` — Elbow clevis + J4 inline drive housing (revolute J3 around Y)
- ``z_stage``     : ``j4_link`` — Forearm roll tube + spherical wrist clevis (revolute J4 around X)
- ``a_cradle``    : ``j5_link`` — Hollow-wrist pitch block + ISO J6 collar (revolute J5 around Y)
- ``head``        : ``tool_flange`` — Compact AM direct-drive extruder strictly inside ``Z ∈ [+0.5, flange_len - 29]``
- ``nozzle``      : Hardened AM nozzle (local tip at ``(0, 0, 0)``, extending down ``-noz_top`` from flange)
"""

from __future__ import annotations

import math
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
    MAT_SILICONE_BLUE,
    MAT_STAINLESS_RAIL,
    MAT_TEAL_ANODIZED,
    append_box_mat,
    append_chamfered_box,
    append_cylinder_axis,
    append_revolved_profile,
    pack_parts,
    transform_part,
)

if TYPE_CHECKING:
    from .opengl_machine_geometries import MachineLayout

_MAT_ROBOT_WHITE = (0.90, 0.92, 0.94, 0.18, 0.34)
_MAT_ROBOT_ORANGE = (0.86, 0.39, 0.14, 0.22, 0.38)
_MAT_ROBOT_JOINT = (0.14, 0.16, 0.19, 0.55, 0.42)


def _append_bed_markings(parts: list[np.ndarray], bed_r: float) -> None:
    for frac in (0.35, 0.68, 0.92):
        ri = bed_r * frac
        ring_p: list[np.ndarray] = []
        append_revolved_profile(
            ring_p, ((ri + 0.6, 0.01), (ri + 0.6, 0.04), (ri - 0.6, 0.04), (ri - 0.6, 0.01)),
            MAT_ALU_DARK, sides=48,
        )
        parts.extend(ring_p)
    for deg in (0, 90, 180, 270):
        ang = math.radians(deg)
        ca, sa = math.cos(ang), math.sin(ang)
        append_box_mat(
            parts, (ca * bed_r * 0.55, sa * bed_r * 0.55, 0.02),
            (bed_r * 0.72 if abs(ca) > 0.5 else 1.4, 1.4 if abs(ca) > 0.5 else bed_r * 0.72, 0.03),
            MAT_ALU_BLACK,
        )


def _robot_pedestal_column(bx: float, bz: float, base_top: float) -> np.ndarray:
    """Build circular robot pedestal column centered strictly at ``(bx, 0)`` up to ``bz - 28``."""
    col: list[np.ndarray] = []
    z_plinth_top = base_top + 96.0
    z_col_top = bz - 28.0
    append_revolved_profile(
        col,
        (
            (0.0, z_plinth_top),
            (102.0, z_plinth_top),
            (96.0, z_plinth_top + 24.0),
            (84.0, z_col_top - 26.0),
            (80.0, z_col_top),
            (0.0, z_col_top),
        ),
        _MAT_ROBOT_JOINT,
        sides=36,
    )
    append_revolved_profile(
        col,
        ((83.0, z_col_top - 14.0), (83.0, z_col_top - 3.0)),
        MAT_TEAL_ANODIZED,
        sides=36,
    )
    return transform_part(pack_parts(col), offset=(bx, 0.0, 0.0))


def _robot_cell_base(
    geom: RobotArmGeometry, bed_r: float, lay: MachineLayout
) -> np.ndarray:
    """Static floor baseplate, robot plinth & column at ``(base_x, 0)``, heated bed at ``(0, 0, 0)``."""
    del lay
    parts: list[np.ndarray] = []
    bx, bz = geom.base_x_mm, geom.base_z_mm
    min_x, max_x = bx - 175.0, max(bed_r + 80.0, 220.0)
    plate_w, plate_d = max_x - min_x, max(bed_r * 2.5, 420.0)
    cx, base_top = 0.5 * (min_x + max_x), -120.0
    # Heavy welded steel cell baseplate & leveling pads.
    append_chamfered_box(parts, (cx, 0.0, base_top - 12.0), (plate_w, plate_d, 24.0), MAT_ALU_BLACK, chamfer=3.0)
    for sx in (min_x + 40.0, max_x - 40.0):
        for sy in (-plate_d * 0.42, plate_d * 0.42):
            append_cylinder_axis(parts, (sx, sy, base_top - 34.0), (sx, sy, base_top - 24.0), 22.0, 18.0, MAT_POLYMER_DARK, sides=16)
    # Bolted steel robot plinth, gussets, junction box & column translated strictly to (bx, 0)!
    append_chamfered_box(parts, (bx, 0.0, base_top + 48.0), (220.0, 220.0, 96.0), MAT_ALU_DARK, chamfer=4.0)
    for dx in (-92.0, 92.0):
        for dy in (-92.0, 92.0):
            append_cylinder_axis(parts, (bx + dx, dy, base_top + 95.0), (bx + dx, dy, base_top + 104.0), 9.0, 9.0, MAT_CHROME_ROD, sides=12)
    append_chamfered_box(parts, (bx - 116.0, 0.0, base_top + 54.0), (36.0, 118.0, 82.0), MAT_ALU_BLACK, chamfer=2.5)
    parts.append(_robot_pedestal_column(bx, bz, base_top))
    # Stationary heated circular PEI build pedestal — strictly Z <= 0.0!
    append_revolved_profile(
        parts,
        ((bed_r * 0.62, base_top), (bed_r * 0.62, -26.0), (bed_r * 0.96, -20.0), (bed_r * 1.02, -12.0)),
        MAT_ALU_DARK, sides=40,
    )
    append_revolved_profile(parts, ((bed_r, -12.0), (bed_r, -2.5)), MAT_ALU_CNC, sides=48)
    append_revolved_profile(parts, ((bed_r * 0.97, -2.5), (bed_r * 0.97, 0.0)), MAT_PEI_GOLD, sides=48)
    append_revolved_profile(parts, ((bed_r * 1.025, -8.5), (bed_r * 1.025, -5.0)), MAT_TEAL_ANODIZED, sides=48)
    _append_bed_markings(parts, bed_r)
    # Cable conduit between robot plinth and heated bed pedestal.
    conduit_x0, conduit_x1 = bx + 108.0, -bed_r * 0.60
    if conduit_x1 > conduit_x0:
        append_box_mat(parts, (0.5 * (conduit_x0 + conduit_x1), 0.0, base_top + 9.0), (conduit_x1 - conduit_x0, 40.0, 18.0), MAT_POLYMER_DARK)
    return pack_parts(parts)


def _robot_j1_turret(geom: RobotArmGeometry) -> np.ndarray:
    """J1 waist turret with symmetric shoulder clevis (inner clear gap Y ∈ [-37, +37])."""
    parts: list[np.ndarray] = []
    a1 = geom.a1_mm
    append_cylinder_axis(parts, (0.0, 0.0, -28.0), (0.0, 0.0, -4.0), 76.0, 70.0, _MAT_ROBOT_WHITE, sides=32)
    append_cylinder_axis(parts, (0.0, 0.0, -28.0), (0.0, 0.0, -20.0), 78.0, 78.0, _MAT_ROBOT_JOINT, sides=32)
    # Rear counterbalance housing strictly behind X <= +18 (clear of J2 upper-arm hub).
    append_chamfered_box(parts, (-26.0, 0.0, 12.0), (84.0, 96.0, 44.0), _MAT_ROBOT_WHITE, chamfer=6.0)
    append_cylinder_axis(parts, (-58.0, -48.0, 12.0), (-58.0, 48.0, 12.0), 22.0, 22.0, MAT_ALU_BLACK, sides=20)
    # Symmetric shoulder clevis cheeks cradling J2 hub (±33 mm) cleanly at Y ∈ [±37, ±60].
    for sy in (-48.5, 48.5):
        append_chamfered_box(parts, (a1 * 0.52, sy, 2.0), (a1 + 56.0, 23.0, 56.0), _MAT_ROBOT_WHITE, chamfer=5.0)
    append_cylinder_axis(parts, (a1, -62.0, 0.0), (a1, 62.0, 0.0), 24.0, 24.0, _MAT_ROBOT_JOINT, sides=28)
    # Outboard J2 servo drive & orange end-cap on -Y side.
    append_cylinder_axis(parts, (a1, -60.0, 0.0), (a1, -92.0, 0.0), 34.0, 32.0, _MAT_ROBOT_JOINT, sides=24)
    append_cylinder_axis(parts, (a1, -92.0, 0.0), (a1, -100.0, 0.0), 30.0, 27.0, _MAT_ROBOT_ORANGE, sides=24)
    return pack_parts(parts)


def _robot_j2_upper_arm(geom: RobotArmGeometry) -> np.ndarray:
    """J2 sculpted upper arm spanning (0, 0, 0) → (0, 0, L2), hub Y ∈ [-33, +33]."""
    parts: list[np.ndarray] = []
    l2 = geom.l2_mm
    append_cylinder_axis(parts, (0.0, -33.0, 0.0), (0.0, 33.0, 0.0), 34.0, 34.0, _MAT_ROBOT_JOINT, sides=28)
    append_chamfered_box(parts, (0.0, 0.0, l2 * 0.30), (62.0, 52.0, l2 * 0.52), _MAT_ROBOT_WHITE, chamfer=9.0)
    append_chamfered_box(parts, (0.0, 0.0, l2 * 0.72), (50.0, 44.0, l2 * 0.48), _MAT_ROBOT_WHITE, chamfer=8.0)
    for sy in (-26.5, 26.5):
        append_box_mat(parts, (0.0, sy, l2 * 0.32), (14.0, 1.8, l2 * 0.42), _MAT_ROBOT_ORANGE)
    for sy in (-22.5, 22.5):
        append_box_mat(parts, (0.0, sy, l2 * 0.72), (11.0, 1.6, l2 * 0.36), MAT_TEAL_ANODIZED)
    for zf in (0.28, 0.52, 0.76):
        append_cylinder_axis(parts, (-34.0, 0.0, l2 * zf), (-34.0, 0.0, l2 * zf + 12.0), 13.0, 13.0, MAT_POLYMER_DARK, sides=16)
    append_cylinder_axis(parts, (0.0, -30.0, l2), (0.0, 30.0, l2), 30.0, 30.0, _MAT_ROBOT_JOINT, sides=28)
    return pack_parts(parts)


def _robot_j3_elbow(geom: RobotArmGeometry) -> np.ndarray:
    """J3 elbow clevis (inner gap Y ∈ [-33, +33]) extending flush to J4 at X = d4 * 0.42."""
    parts: list[np.ndarray] = []
    seg = geom.d4_mm * 0.42
    for sy in (-40.5, 40.5):
        append_chamfered_box(parts, (2.0, sy, 0.0), (80.0, 15.0, 62.0), _MAT_ROBOT_WHITE, chamfer=4.0)
    # Solid front & rear bridge yokes joining both clevis cheeks with forward housing & J4 motor.
    append_chamfered_box(parts, (37.5, 0.0, 0.0), (12.0, 96.0, 60.0), _MAT_ROBOT_WHITE, chamfer=4.0)
    append_chamfered_box(parts, (-36.0, 0.0, 0.0), (10.0, 96.0, 58.0), _MAT_ROBOT_WHITE, chamfer=4.0)
    append_cylinder_axis(parts, (0.0, -50.0, 0.0), (0.0, 50.0, 0.0), 22.0, 22.0, _MAT_ROBOT_JOINT, sides=24)
    append_cylinder_axis(parts, (0.0, 48.0, 0.0), (0.0, 66.0, 0.0), 28.0, 25.0, _MAT_ROBOT_ORANGE, sides=24)
    # Forward housing bridging X = 32 to J4 mating ring at X = seg.
    append_chamfered_box(parts, (0.5 * (32.0 + seg), 0.0, 0.0), (max(24.0, seg - 26.0), 58.0, 58.0), _MAT_ROBOT_WHITE, chamfer=8.0)
    append_cylinder_axis(parts, (seg - 12.0, 0.0, 0.0), (seg, 0.0, 0.0), 28.0, 26.5, _MAT_ROBOT_JOINT, sides=24)
    # Rear inline J4 servo canister.
    append_cylinder_axis(parts, (-88.0, 0.0, 0.0), (-32.0, 0.0, 0.0), 24.0, 26.0, MAT_ALU_BLACK, sides=24)
    return pack_parts(parts)


def _robot_j4_forearm_roll(geom: RobotArmGeometry) -> np.ndarray:
    """J4 roll tube spanning (-d4 * 0.58, 0, 0) → spherical wrist center (0, 0, 0)."""
    parts: list[np.ndarray] = []
    x0 = -geom.d4_mm * 0.58
    append_cylinder_axis(parts, (x0, 0.0, 0.0), (x0 + 12.0, 0.0, 0.0), 26.0, 26.0, MAT_TEAL_ANODIZED, sides=28)
    append_cylinder_axis(parts, (x0 + 12.0, 0.0, 0.0), (-32.0, 0.0, 0.0), 24.0, 19.0, _MAT_ROBOT_WHITE, sides=28)
    # Wrist pitch clevis ears (inner clear gap Y ∈ [-19, +19]).
    for sy in (-23.5, 23.5):
        append_chamfered_box(parts, (-12.0, sy, 0.0), (48.0, 9.0, 34.0), _MAT_ROBOT_JOINT, chamfer=2.5)
    append_cylinder_axis(parts, (0.0, -31.0, 0.0), (0.0, 31.0, 0.0), 11.0, 11.0, MAT_CHROME_ROD, sides=24)
    return pack_parts(parts)


def _robot_j5_wrist_pitch(geom: RobotArmGeometry) -> np.ndarray:
    """J5 hollow-wrist pitch block descending strictly to Z = -30 (leaves [-fl, -30] for extruder)."""
    parts: list[np.ndarray] = []
    append_cylinder_axis(parts, (0.0, -16.0, 0.0), (0.0, 16.0, 0.0), 18.0, 18.0, _MAT_ROBOT_WHITE, sides=24)
    append_cylinder_axis(parts, (0.0, 0.0, -24.0), (0.0, 0.0, 0.0), 18.0, 20.0, _MAT_ROBOT_JOINT, sides=28)
    append_cylinder_axis(parts, (0.0, 0.0, -27.0), (0.0, 0.0, -24.0), 21.0, 21.0, MAT_TEAL_ANODIZED, sides=28)
    append_cylinder_axis(parts, (0.0, 0.0, -30.0), (0.0, 0.0, -27.0), 20.0, 20.0, MAT_STAINLESS_RAIL, sides=28)
    return pack_parts(parts)


def _robot_j6_extruder(noz_top: float, flange_len: float) -> np.ndarray:
    """Compact AM direct-drive extruder strictly inside ``Z ∈ [+0.5, flange_len - 29.0]``."""
    del noz_top
    parts: list[np.ndarray] = []
    z_top = max(32.0, flange_len - 29.0)
    # 1. Heater block & blue silicone sock (Z ∈ [0.5, 9.5]).
    append_chamfered_box(parts, (0.0, 0.0, 5.0), (15.0, 13.0, 9.0), MAT_SILICONE_BLUE, chamfer=1.0)
    append_cylinder_axis(parts, (7.0, 1.5, 4.5), (12.0, 1.5, 4.5), 2.4, 2.4, MAT_STAINLESS_RAIL, sides=14)
    # 2. 6-fin CNC heatsink & axial cooling fan on -Y (Z ∈ [9.5, 21.5]).
    append_cylinder_axis(parts, (0.0, 0.0, 9.5), (0.0, 0.0, 21.5), 5.0, 5.0, MAT_BRASS, sides=18)
    for fi in range(6):
        zf = 10.4 + fi * 1.9
        append_cylinder_axis(parts, (0.0, 0.0, zf), (0.0, 0.0, zf + 0.9), 10.5, 10.5, MAT_ALU_CNC, sides=24)
    append_chamfered_box(parts, (0.0, -13.5, 15.5), (20.0, 6.0, 12.0), MAT_POLYMER_DARK, chamfer=0.8)
    # 3. Direct-drive extruder body, pancake stepper & dual orange cooling ducts (Z >= 3.5).
    append_chamfered_box(parts, (0.0, 0.0, 27.25), (34.0, 28.0, 11.5), _MAT_ROBOT_JOINT, chamfer=1.8)
    append_box_mat(parts, (0.0, 14.2, 27.25), (24.0, 1.4, 7.0), MAT_TEAL_ANODIZED)
    # Compact side servo feed barrel strictly inside Z ∈ [18.0, 35.0] (never exceeds ISO flange).
    append_cylinder_axis(parts, (17.0, 0.0, 26.5), (32.0, 0.0, 26.5), 8.5, 8.5, MAT_ALU_BLACK, sides=20)
    append_cylinder_axis(parts, (32.0, 0.0, 26.5), (34.5, 0.0, 26.5), 7.8, 7.2, _MAT_ROBOT_ORANGE, sides=20)
    for sy in (-11.5, 11.5):
        append_cylinder_axis(parts, (0.0, sy, 23.0), (0.0, sy * 0.78, 3.5), 2.6, 1.8, _MAT_ROBOT_ORANGE, sides=12)
    # 4. ISO-9409-1-50 adapter collar mating flush with J5 output at Z_flange = flange_len - 30.
    append_cylinder_axis(parts, (0.0, 0.0, min(33.0, z_top - 3.0)), (0.0, 0.0, z_top), 20.5, 20.5, MAT_ALU_CNC, sides=28)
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
        "head": _robot_j6_extruder(lay.noz_top, g.flange_len_mm),
        "nozzle": build_5axis_nozzle(nozzle_rz),
    }


__all__ = ["build_robot_arm_rig"]
