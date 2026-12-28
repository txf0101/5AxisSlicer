"""High-detail 5-axis toolhead, rotary chuck, U-cradle, and Open5x trunnion assemblies.

Builds contiguous ``float32`` vertex arrays of shape ``(N, 11)`` via
``machine_cad_primitives`` with outward CCW normals and PBR material channels.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np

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
    MAT_STATOR_BLACK,
    MAT_TEAL_ANODIZED,
    Vec3,
    append_axial_fan,
    append_box_mat,
    append_chamfered_box,
    append_cylinder_axis,
    append_gt2_pulley,
    append_hex_nut_z,
    append_nema17_motor,
    append_pancake_stepper_36,
    append_revolved_profile,
    append_timing_belt_loop,
    append_tri_gusset,
    append_tube_axis,
    extrude_polygon_2d,
    pack_parts,
    transform_part,
)

if TYPE_CHECKING:
    from .opengl_machine_geometries import MachineLayout


def _ring_bolts_z(
    out: list[np.ndarray],
    count: int,
    radius: float,
    z0: float,
    z1: float,
    bolt_r: float,
    *,
    phase: float = 0.0,
) -> None:
    for i in range(count):
        ang = phase + i * (2.0 * math.pi / count)
        cx, cy = radius * math.cos(ang), radius * math.sin(ang)
        append_cylinder_axis(
            out, (cx, cy, z0), (cx, cy, z1), bolt_r, bolt_r * 0.92, MAT_CHROME_ROD, sides=10
        )


def _append_heater_hardware(
    out: list[np.ndarray], z_base: float, height: float, width: float, depth: float, y_offset: float
) -> None:
    hx, zc_cart = width * 0.5, z_base + height * 0.42
    append_cylinder_axis(
        out,
        (hx - 0.5, y_offset + 1.8, zc_cart),
        (hx + 4.8, y_offset + 1.8, zc_cart),
        2.9,
        2.9,
        MAT_STAINLESS_RAIL,
        sides=16,
    )
    append_cylinder_axis(
        out,
        (hx + 4.5, y_offset + 1.8, zc_cart),
        (hx + 8.5, y_offset + 1.8, zc_cart - 0.6),
        1.2,
        1.1,
        MAT_POLYMER_DARK,
        sides=10,
    )
    append_hex_nut_z(
        out, hx - 2.6, y_offset - depth * 0.5 - 1.1, zc_cart - 1.6, zc_cart + 1.6, 3.6, MAT_BRASS
    )
    append_cylinder_axis(
        out,
        (0.0, 0.0, z_base + height - 0.6),
        (0.0, 0.0, z_base + height + 3.2),
        2.25,
        2.25,
        MAT_STAINLESS_RAIL,
        sides=20,
    )


def _append_heater_block(
    out: list[np.ndarray],
    z_base: float,
    height: float,
    width: float,
    depth: float,
    *,
    y_offset: float = -1.5,
) -> None:
    zc = z_base + height * 0.5
    append_chamfered_box(
        out, (0.0, y_offset, zc), (width - 0.8, depth - 0.8, height), MAT_ALU_CNC, chamfer=0.8
    )
    append_chamfered_box(
        out,
        (0.0, y_offset, zc - 0.15),
        (width + 1.2, depth + 1.2, height - 1.2),
        MAT_SILICONE_BLUE,
        chamfer=1.1,
    )
    _append_heater_hardware(out, z_base, height, width, depth, y_offset)


def _append_finned_heatsink(
    out: list[np.ndarray],
    z0: float,
    z1: float,
    *,
    n_fins: int,
    r_outer_bot: float,
    r_outer_top: float,
    r_core: float,
    fin_t: float = 1.1,
) -> None:
    span = max(8.0, z1 - z0)
    gap = (span - n_fins * fin_t) / max(1, n_fins - 1)
    if gap < 0.5:
        fin_t = span / max(1.0, 2.0 * n_fins - 1.0)
        gap = fin_t
    pts: list[tuple[float, float]] = [(0.0, z0), (r_core, z0)]
    for i in range(n_fins):
        t = 0.0 if n_fins <= 1 else i / (n_fins - 1)
        rf = r_outer_bot + (r_outer_top - r_outer_bot) * t
        za = z0 + i * (fin_t + gap)
        zb = za + fin_t
        pts.extend([(rf, za), (rf, zb)])
        if i < n_fins - 1:
            pts.extend([(r_core, zb), (r_core, zb + gap)])
    pts.extend([(r_core, z1), (0.0, z1)])
    append_revolved_profile(out, tuple(pts), MAT_ALU_CNC, sides=36)
    append_cylinder_axis(
        out, (0.0, 0.0, z1 - 0.1), (0.0, 0.0, z1 + 2.8), 7.8, 7.8, MAT_TEAL_ANODIZED, sides=28
    )
    append_cylinder_axis(
        out, (0.0, 0.0, z1 + 2.7), (0.0, 0.0, z1 + 4.4), 4.6, 4.3, MAT_POLYMER_DARK, sides=20
    )


def _append_fan_grille(
    out: list[np.ndarray], z_center: float, size: float, depth: float, y_fan: float
) -> None:
    yf = y_fan - depth * 0.48
    append_cylinder_axis(
        out,
        (0.0, yf - 0.5, z_center),
        (0.0, yf + 0.3, z_center),
        size * 0.16,
        size * 0.15,
        MAT_ALU_DARK,
        sides=18,
    )
    for deg in (45.0, 135.0, 225.0, 315.0):
        ang = math.radians(deg)
        ca, sa = math.cos(ang), math.sin(ang)
        r0, r1 = size * 0.14, size * 0.46
        append_cylinder_axis(
            out,
            (r0 * ca, yf - 0.25, z_center + r0 * sa),
            (r1 * ca, yf - 0.25, z_center + r1 * sa),
            0.55,
            0.55,
            MAT_POLYMER_DARK,
            sides=8,
        )


def _append_front_hotend_fan(
    out: list[np.ndarray], z_center: float, *, size: float, depth: float, y_fan: float
) -> None:
    hs, y_back = size * 0.5, -10.5
    y_mid = 0.5 * (y_fan + depth * 0.45 + y_back)
    shroud_d = max(4.0, y_back - (y_fan + depth * 0.42))
    for sx in (-hs + 1.6, hs - 1.6):
        append_chamfered_box(
            out,
            (sx, y_mid, z_center),
            (3.2, shroud_d + 2.2, size - 2.0),
            MAT_POLYMER_DARK,
            chamfer=0.7,
        )
    for sz in (-hs + 1.6, hs - 1.6):
        append_chamfered_box(
            out,
            (0.0, y_mid, z_center + sz),
            (size - 1.0, shroud_d + 1.8, 3.0),
            MAT_POLYMER_DARK,
            chamfer=0.7,
        )
    append_axial_fan(
        out,
        (0.0, y_fan, z_center),
        (0.0, 1.0, 0.0),
        (0.0, 0.0, 1.0),
        size=size,
        depth=depth,
        blades=7,
    )
    _append_fan_grille(out, z_center, size, depth, y_fan)


def _append_orbiter_extruder(out: list[np.ndarray], z_base: float) -> None:
    zc = z_base + 12.5
    append_chamfered_box(out, (0.0, 0.5, zc), (26.0, 21.0, 24.0), MAT_POLYMER_DARK, chamfer=1.6)
    append_chamfered_box(out, (0.0, -9.8, zc + 1.0), (20.0, 3.2, 16.0), MAT_ALU_DARK, chamfer=0.6)
    motor_tmp: list[np.ndarray] = []
    append_pancake_stepper_36(motor_tmp, (0.0, 0.0, 0.0), (1.0, 0.0, 0.0), body_len=17.5)
    rot_x90 = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]], dtype=np.float32)
    out.append(transform_part(pack_parts(motor_tmp), rot_x90, (-13.0, -6.0, zc + 2.0)))
    # Pivoted teal tension lever arm + spring-loaded knurled brass thumbscrew on +X.
    append_chamfered_box(
        out, (13.8, -1.5, zc + 2.0), (5.2, 9.2, 14.5), MAT_TEAL_ANODIZED, chamfer=0.8
    )
    append_chamfered_box(
        out, (14.4, -5.2, zc + 8.8), (4.4, 7.6, 5.2), MAT_TEAL_ANODIZED, chamfer=0.7
    )
    append_cylinder_axis(
        out, (12.8, -1.5, zc - 2.6), (16.8, -1.5, zc - 2.6), 2.1, 2.1, MAT_CHROME_ROD, sides=12
    )
    append_cylinder_axis(
        out, (15.8, -1.5, zc + 4.8), (19.6, -1.5, zc + 4.8), 2.2, 2.2, MAT_CHROME_ROD, sides=12
    )
    append_cylinder_axis(
        out, (19.0, -1.5, zc + 4.8), (22.6, -1.5, zc + 4.8), 3.6, 3.4, MAT_BRASS, sides=18
    )
    append_cylinder_axis(
        out, (0.0, 0.0, z_base + 24.2), (0.0, 0.0, z_base + 28.2), 5.2, 4.4, MAT_POLYMER_DARK
    )
    append_cylinder_axis(
        out, (0.0, 0.0, z_base + 28.0), (0.0, 0.0, z_base + 30.2), 3.2, 3.0, MAT_BRASS, sides=16
    )


def _append_swept_duct_arm(
    out: list[np.ndarray], sgn: float, noz_top: float, z_duct: float
) -> None:
    append_cylinder_axis(
        out,
        (sgn * 16.2, 5.5, noz_top + 17.0),
        (sgn * 15.0, -1.5, z_duct + 4.5),
        3.8,
        3.0,
        MAT_POLYMER_DARK,
        sides=16,
    )
    append_cylinder_axis(
        out,
        (sgn * 15.0, -1.5, z_duct + 4.5),
        (sgn * 9.8, -0.5, z_duct),
        2.9,
        1.8,
        MAT_POLYMER_DARK,
        sides=14,
    )
    append_cylinder_axis(
        out,
        (sgn * 9.8, -0.5, z_duct),
        (sgn * 8.8, -0.3, z_duct - 0.5),
        1.7,
        1.5,
        MAT_TEAL_ANODIZED,
        sides=12,
    )


def _append_part_cooling_ducts(out: list[np.ndarray], noz_top: float) -> None:
    # Side-mounted 4010 radial blower bolted to rear carrier plate (Y=12..18) with scroll outlet.
    bx, by, bz = 21.5, 1.5, noz_top + 27.5
    append_cylinder_axis(
        out, (bx - 5.0, by, bz), (bx + 5.0, by, bz), 15.5, 15.5, MAT_POLYMER_DARK, sides=28
    )
    append_cylinder_axis(
        out, (bx + 4.8, by, bz), (bx + 5.8, by, bz), 10.2, 10.2, MAT_STATOR_BLACK, sides=24
    )
    append_cylinder_axis(
        out, (bx + 5.2, by, bz), (bx + 6.2, by, bz), 4.4, 4.4, MAT_ALU_DARK, sides=18
    )
    # Rigid rear mounting tab bolted directly onto rear carrier plate (X<=15, Y=12..18).
    append_chamfered_box(
        out, (16.8, 15.0, bz + 1.0), (11.2, 6.2, 18.0), MAT_ALU_DARK, chamfer=0.8
    )
    for sz in (-5.5, 5.5):
        append_cylinder_axis(
            out,
            (12.8, 18.0, bz + 1.0 + sz),
            (12.8, 19.3, bz + 1.0 + sz),
            1.9,
            1.8,
            MAT_CHROME_ROD,
            sides=10,
        )
    # Tangential scroll volute feeding smoothly into the rear dual-duct plenum.
    append_chamfered_box(
        out, (bx, by + 3.2, bz - 11.2), (10.0, 14.5, 11.0), MAT_POLYMER_DARK, chamfer=1.0
    )
    append_chamfered_box(
        out, (17.5, 8.8, noz_top + 17.5), (10.2, 8.4, 8.0), MAT_POLYMER_DARK, chamfer=0.9
    )
    z_duct = noz_top + 5.5
    append_chamfered_box(
        out, (0.0, 9.5, noz_top + 17.5), (34.0, 7.0, 7.5), MAT_POLYMER_DARK, chamfer=0.9
    )
    for sgn in (-1.0, 1.0):
        _append_swept_duct_arm(out, sgn, noz_top, z_duct)


def _append_rear_mount_plate(
    out: list[np.ndarray], mount_z: float, z_lo: float, z_hi: float
) -> None:
    plate_h = max(28.0, z_hi - z_lo)
    zc = 0.5 * (z_lo + z_hi)
    append_chamfered_box(out, (0.0, 15.0, zc), (30.0, 6.0, plate_h), MAT_ALU_DARK, chamfer=1.0)
    append_chamfered_box(
        out, (0.0, 11.2, mount_z), (24.0, 5.0, 26.0), MAT_TEAL_ANODIZED, chamfer=0.8
    )
    for sx in (-10.0, 10.0):
        for sz in (-10.0, 10.0):
            append_cylinder_axis(
                out,
                (sx, 17.8, mount_z + sz),
                (sx, 19.3, mount_z + sz),
                2.2,
                2.0,
                MAT_CHROME_ROD,
                sides=12,
            )


def _append_chuck_clips(out: list[np.ndarray], r: float, z0: float) -> None:
    # Front 0-degree index tab on +X perimeter and 3 low-profile bed clips (<= pivot_z - 0.05).
    append_chamfered_box(
        out, (r * 0.88, 0.0, z0 + 0.03), (r * 0.24, 3.2, 0.04), MAT_TEAL_ANODIZED, chamfer=0.01
    )
    append_chamfered_box(
        out, (r + 1.4, 0.0, z0 - 1.6), (3.6, 8.0, 3.2), MAT_TEAL_ANODIZED, chamfer=0.5
    )
    clip_degs = (45.0, 135.0, 225.0, 315.0) if r >= 95.0 else (60.0, 180.0, 300.0)
    for deg in clip_degs:
        ang = math.radians(deg)
        ca, sa = math.cos(ang), math.sin(ang)
        append_cylinder_axis(
            out,
            (r * 0.94 * ca, r * 0.94 * sa, z0 - 3.6),
            (r * 0.94 * ca, r * 0.94 * sa, z0 + 0.09),
            3.6,
            3.2,
            MAT_STAINLESS_RAIL,
            sides=14,
        )
        append_cylinder_axis(
            out,
            ((r + 0.4) * ca, (r + 0.4) * sa, z0 - 5.2),
            ((r + 0.4) * ca, (r + 0.4) * sa, z0 + 0.08),
            2.2,
            2.2,
            MAT_CHROME_ROD,
            sides=10,
        )


def _append_chuck_markings(out: list[np.ndarray], r: float, z0: float) -> None:
    if r >= 65.0:
        ring_radii = [float(rad) for rad in range(25, max(26, int(r - 8.0) + 1), 25)]
    else:
        ring_radii = [r * frac for frac in (0.38, 0.68, 0.92)]
    for ri in ring_radii:
        append_tube_axis(
            out,
            (0.0, 0.0, z0 + 0.01),
            (0.0, 0.0, z0 + 0.05),
            ri + 0.45,
            max(0.2, ri - 0.45),
            MAT_ALU_CNC,
            sides=56,
        )
    for i in range(12):
        ang = i * (math.pi / 6.0)
        ca, sa = math.cos(ang), math.sin(ang)
        tlen, hw = r * (0.18 if i % 3 == 0 else 0.11), 0.7 if i % 3 == 0 else 0.45
        r0, r1 = r * 0.95 - tlen, r * 0.95
        poly = np.array(
            [
                (r0 * ca + hw * sa, r0 * sa - hw * ca),
                (r1 * ca + hw * sa, r1 * sa - hw * ca),
                (r1 * ca - hw * sa, r1 * sa + hw * ca),
                (r0 * ca - hw * sa, r0 * sa + hw * ca),
            ]
        )
        out.append(
            extrude_polygon_2d(
                poly, (0.0, 0.0, z0 + 0.01), (0.0, 0.0, z0 + 0.05), (0, 1, 0), MAT_ALU_BLACK
            )
        )
    _append_chuck_clips(out, r, z0)


def _append_cradle_drive(out: list[np.ndarray], lay: MachineLayout, z0: float) -> None:
    r_turret = min(19.0, max(14.5, lay.chuck_r * 0.42))
    append_cylinder_axis(
        out,
        (0.0, 0.0, z0 - 27.5),
        (0.0, 0.0, z0 - 14.5),
        r_turret,
        r_turret,
        MAT_ALU_DARK,
        sides=36,
    )
    append_cylinder_axis(
        out,
        (0.0, 0.0, z0 - 18.2),
        (0.0, 0.0, z0 - 14.0),
        r_turret + 1.2,
        r_turret + 1.2,
        MAT_TEAL_ANODIZED,
        sides=36,
    )
    _ring_bolts_z(out, 8, r_turret - 2.6, z0 - 14.2, z0 - 12.9, 1.5, phase=math.pi / 8.0)

    # Compact underslung C-axis belt drive strictly inside swing_r and Z >= pivot_z - 40.0.
    z_belt = z0 - 31.8
    motor_x = max(25.0, min(lay.arm_x - 24.5, lay.chuck_r * 0.62))
    append_cylinder_axis(
        out, (0.0, 0.0, z0 - 35.5), (0.0, 0.0, z0 - 24.0), 4.0, 4.0, MAT_CHROME_ROD, sides=18
    )
    append_gt2_pulley(
        out, (0.0, 0.0, z_belt), (0.0, 0.0, 1.0), radius=15.0, width=6.5, mat=MAT_ALU_CNC
    )
    append_pancake_stepper_36(out, (motor_x, 0.0, z0 - 26.0), (0.0, 0.0, -1.0), body_len=15.0)
    append_gt2_pulley(
        out, (motor_x, 0.0, z_belt), (0.0, 0.0, 1.0), radius=6.0, width=6.5, mat=MAT_ALU_DARK
    )
    append_timing_belt_loop(
        out, (0.0, 0.0, z_belt), 15.0, (motor_x, 0.0, z_belt), 6.0, (0.0, 0.0, 1.0), width=5.5
    )


def _append_cradle_arms(out: list[np.ndarray], lay: MachineLayout, z0: float) -> None:
    z_bot = z0 - 27.0
    z_top = lay.pivot_z + 14.0
    arm_h = z_top - z_bot
    zc = 0.5 * (z_bot + z_top)
    for sgn in (-1.0, 1.0):
        ax = sgn * lay.arm_x
        append_chamfered_box(out, (ax, 0.0, zc), (10.0, 26.0, arm_h), MAT_ALU_CNC, chamfer=1.6)
        append_chamfered_box(
            out,
            (ax + sgn * 4.4, 0.0, zc - 4.0),
            (1.8, 14.0, arm_h - 18.0),
            MAT_ALU_DARK,
            chamfer=0.5,
        )
        for dy, dz in ((-7.5, -12.0), (7.5, -12.0), (-7.5, 11.0), (7.5, 11.0)):
            p0 = (ax + sgn * 4.8, dy, zc + dz)
            p1 = (ax + sgn * 6.0, dy, zc + dz)
            append_cylinder_axis(out, p0, p1, 2.0, 1.8, MAT_CHROME_ROD, sides=10)
        # Heavy Ø16 mm hardened chrome A-trunnion axle meeting bearings, pulley & slip-ring.
        append_cylinder_axis(
            out,
            (sgn * (lay.arm_x - 2.0), 0.0, lay.pivot_z),
            (sgn * (lay.arm_x + 25.0), 0.0, lay.pivot_z),
            8.0,
            8.0,
            MAT_CHROME_ROD,
            sides=28,
        )
        append_cylinder_axis(
            out,
            (sgn * (lay.arm_x + 4.8), 0.0, lay.pivot_z),
            (sgn * (lay.arm_x + 6.4), 0.0, lay.pivot_z),
            11.5,
            11.0,
            MAT_TEAL_ANODIZED,
            sides=24,
        )


def _append_pillow_cap(out: list[np.ndarray], sx: float, pivot_z: float) -> None:
    append_chamfered_box(out, (sx, 0.0, pivot_z), (12.0, 32.0, 24.0), MAT_ALU_BLACK, chamfer=1.4)
    append_tube_axis(
        out, (sx - 6.3, 0.0, pivot_z), (sx + 6.3, 0.0, pivot_z), 10.5, 8.1, MAT_CHROME_ROD, sides=28
    )
    for dy, dz in ((-12.0, -8.5), (12.0, -8.5), (-12.0, 8.5), (12.0, 8.5)):
        z_cap = pivot_z + (12.0 if dz > 0 else -12.0)
        z_top = pivot_z + (13.6 if dz > 0 else -13.6)
        append_cylinder_axis(
            out, (sx, dy, z_cap), (sx, dy, z_top), 2.1, 1.9, MAT_CHROME_ROD, sides=10
        )


def _append_pedestal_tower(
    out: list[np.ndarray], sx: float, sgn: float, lay: MachineLayout
) -> None:
    st_z0, st_z1 = lay.stage_top_z, lay.pivot_z + 16.0
    st_h, st_zc = st_z1 - st_z0, 0.5 * (st_z0 + st_z1)
    # Tower spans [±(arm_x+6), ±(arm_x+18)] so outboard left pulley clears outer face cleanly.
    append_chamfered_box(out, (sx, 0.0, st_zc), (12.0, 28.0, st_h), MAT_ALU_CNC, chamfer=1.4)
    n_bays = 2 if st_h > 135.0 else 1
    pocket_span = max(16.0, st_h - 32.0)
    bay_gap = 6.0
    bay_h = (pocket_span - bay_gap * (n_bays - 1)) / n_bays
    p_bot = st_zc - 8.0 - 0.5 * pocket_span
    for bi in range(n_bays):
        by_z = p_bot + (bi + 0.5) * bay_h + bi * bay_gap
        append_chamfered_box(
            out,
            (sx - sgn * 5.2, 0.0, by_z),
            (1.8, 16.0, bay_h),
            MAT_ALU_DARK,
            chamfer=0.5,
        )
    append_chamfered_box(out, (sx, 0.0, st_z0 + 4.5), (12.0, 56.0, 9.0), MAT_ALU_DARK, chamfer=1.1)
    for dy in (-22.0, 22.0):
        for dx in (-3.2, 3.2):
            append_cylinder_axis(
                out,
                (sx + dx, dy, st_z0 + 8.8),
                (sx + dx, dy, st_z0 + 11.0),
                2.5,
                2.3,
                MAT_CHROME_ROD,
                sides=12,
            )
    for gy in (-1.0, 1.0):
        if sgn < 0.0 and gy > 0.0:
            continue
        append_tri_gusset(
            out,
            (sx, gy * 13.5, st_z0 + 8.5),
            (0.0, gy, 0.0),
            14.0,
            (0.0, 0.0, 1.0),
            min(42.0, st_h * 0.48),
            5.0,
            MAT_ALU_DARK,
        )
    _append_pillow_cap(out, sx, lay.pivot_z)


def _append_a_motor_ear(
    out: list[np.ndarray], lay: MachineLayout, mot_y: float, mot_z: float
) -> None:
    ear_x, tie_y0, tie_y1 = -lay.arm_x - 18.0, 12.0, mot_y - 21.3
    tie_h = max(12.0, mot_z + 21.0 - lay.stage_top_z - 9.0)
    tie_zc = 0.5 * (lay.stage_top_z + 9.0 + mot_z + 21.0)
    tie_mid, tie_d = 0.5 * (tie_y0 + tie_y1), max(4.0, tie_y1 - tie_y0)
    append_chamfered_box(
        out, (-lay.arm_x - 12.0, tie_mid, tie_zc), (12.0, tie_d, tie_h), MAT_ALU_DARK, chamfer=0.9
    )
    ris_mid, ris_d = 0.5 * (tie_y0 + mot_y + 21.0), mot_y + 21.0 - tie_y0
    append_chamfered_box(
        out,
        (-lay.arm_x - 12.0, ris_mid, lay.stage_top_z + 3.0),
        (12.0, ris_d, 12.0),
        MAT_ALU_DARK,
        chamfer=0.8,
    )
    append_tri_gusset(
        out,
        (-lay.arm_x - 12.0, tie_y1, lay.stage_top_z + 9.0),
        (0.0, -1.0, 0.0),
        max(10.0, tie_y1 - tie_y0),
        (0.0, 0.0, 1.0),
        max(14.0, mot_z - lay.stage_top_z - 9.0),
        6.0,
        MAT_ALU_DARK,
    )
    ear_mid, ear_d = 0.5 * (tie_y0 + mot_y + 22.0), mot_y + 22.0 - tie_y0
    append_chamfered_box(
        out, (ear_x - 0.8, ear_mid, mot_z), (1.6, ear_d, 44.0), MAT_ALU_DARK, chamfer=0.4
    )


def _append_a_axis_belt_drive(out: list[np.ndarray], lay: MachineLayout) -> None:
    px, ear_x = -lay.arm_x - 24.0, -lay.arm_x - 18.0
    mot_y = max(46.0, min(56.0, lay.chuck_r * 0.34 + 24.0))
    mot_z = lay.stage_top_z + 32.0
    _append_a_motor_ear(out, lay, mot_y, mot_z)
    append_gt2_pulley(
        out, (px, 0.0, lay.pivot_z), (-1.0, 0.0, 0.0), radius=23.0, width=8.5, mat=MAT_TEAL_ANODIZED
    )
    for i in range(6):
        ang = i * (math.pi / 3.0)
        py, pz = 14.5 * math.cos(ang), lay.pivot_z + 14.5 * math.sin(ang)
        append_cylinder_axis(
            out, (px - 4.4, py, pz), (px + 4.4, py, pz), 3.6, 3.6, MAT_ALU_BLACK, sides=16
        )
        b_ang = ang + math.pi / 6.0
        by, bz = 9.5 * math.cos(b_ang), lay.pivot_z + 9.5 * math.sin(b_ang)
        append_cylinder_axis(
            out, (px - 4.2, by, bz), (px - 5.4, by, bz), 1.6, 1.5, MAT_CHROME_ROD, sides=10
        )
    append_nema17_motor(
        out,
        (ear_x, mot_y, mot_z),
        (-1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0),
        body_len=24.0,
        shaft_len=11.0,
        pulley_r=7.5,
    )
    append_timing_belt_loop(
        out, (px, mot_y, mot_z), 7.5, (px, 0.0, lay.pivot_z), 23.0, (-1.0, 0.0, 0.0), width=6.0
    )


def _append_slip_ring_capsule(out: list[np.ndarray], lay: MachineLayout) -> None:
    cx = lay.arm_x + 24.0
    # 12-wire rotary slip-ring capsule Ø26x22 mm with teal end-cap & radial M12 gland.
    append_cylinder_axis(
        out,
        (cx - 11.0, 0.0, lay.pivot_z),
        (cx + 8.0, 0.0, lay.pivot_z),
        13.0,
        13.0,
        MAT_ALU_BLACK,
        sides=32,
    )
    append_cylinder_axis(
        out,
        (cx + 8.0, 0.0, lay.pivot_z),
        (cx + 11.0, 0.0, lay.pivot_z),
        13.0,
        12.1,
        MAT_TEAL_ANODIZED,
        sides=32,
    )
    append_cylinder_axis(
        out,
        (cx + 10.8, 0.0, lay.pivot_z),
        (cx + 12.2, 0.0, lay.pivot_z),
        5.0,
        4.6,
        MAT_ALU_DARK,
        sides=18,
    )
    # Radial M12 cable gland and strain-relief stub directed downward-rear to stay inside half_x.
    g_p0: Vec3 = (cx + 2.0, 8.5, lay.pivot_z - 9.0)
    g_p1: Vec3 = (cx + 2.0, 13.0, lay.pivot_z - 15.0)
    append_cylinder_axis(out, g_p0, g_p1, 3.8, 3.4, MAT_ALU_DARK, sides=16)
    append_cylinder_axis(
        out, g_p1, (cx + 2.0, 16.0, lay.pivot_z - 22.0), 2.3, 2.1, MAT_POLYMER_DARK, sides=12
    )


def build_5axis_nozzle(nozzle_rz: tuple[tuple[float, float], ...]) -> np.ndarray:
    """Build a precision revolved brass nozzle with hex wrench nut and stainless neck collar."""
    if len(nozzle_rz) < 2:
        return pack_parts([])
    out: list[np.ndarray] = []
    noz_top = max(float(z) for _, z in nozzle_rz)
    upper_r = max((float(r) for r, z in nozzle_rz if z >= noz_top * 0.5), default=3.0)
    append_revolved_profile(out, nozzle_rz, MAT_BRASS, sides=48)
    z1 = max(0.8, noz_top - 1.2)
    z0 = max(noz_top * 0.28, z1 - 4.2)
    if z1 <= z0 + 0.8:
        z0 = max(0.0, z1 - 0.8)
    flat_to_flat = min(7.0, 2.05 * upper_r)
    append_hex_nut_z(out, 0.0, 0.0, z0, z1, flat_to_flat, MAT_BRASS, chamfer_top=True)
    collar_r = max(1.8, min(3.1, upper_r * 0.92))
    append_cylinder_axis(
        out,
        (0.0, 0.0, max(0.0, noz_top - 0.35)),
        (0.0, 0.0, noz_top + 1.0),
        collar_r,
        collar_r * 0.86,
        MAT_STAINLESS_RAIL,
        sides=28,
    )
    return pack_parts(out)


def build_direct_5axis_toolhead(noz_top: float, *, mount_z: float = 54.0) -> np.ndarray:
    """Build a direct-drive 5-axis toolhead (E3D V6 9-fin heatsink, 3010 fan, Orbiter v2, ducts)."""
    out: list[np.ndarray] = []
    _append_heater_block(out, noz_top, 11.5, 20.0, 16.0, y_offset=-1.5)
    hs0, hs1 = noz_top + 13.5, noz_top + 38.5
    _append_finned_heatsink(
        out, hs0, hs1, n_fins=9, r_outer_bot=11.15, r_outer_top=11.15, r_core=5.0, fin_t=1.1
    )
    _append_front_hotend_fan(out, 0.5 * (hs0 + hs1), size=28.0, depth=8.5, y_fan=-18.5)
    ext_z = noz_top + 39.0
    _append_orbiter_extruder(out, ext_z)
    _append_part_cooling_ducts(out, noz_top)
    z_lo = min(noz_top + 20.0, mount_z - 13.0)
    z_hi = max(mount_z + 13.0, noz_top + 66.0)
    _append_rear_mount_plate(out, mount_z, z_lo, z_hi)
    return pack_parts(out)


def _append_bc_cooling_manifold(
    out: list[np.ndarray], hs0: float, block_bot: float, noz_top: float
) -> None:
    z_man, z_duct = hs0 + 8.0, noz_top + 5.2
    append_chamfered_box(out, (0.0, 13.0, z_man), (29.0, 7.6, 13.5), MAT_POLYMER_DARK, chamfer=0.9)
    sp_h = max(8.0, block_bot + 4.0 - z_man - 4.0)
    sp_zc = 0.5 * (z_man + 4.0 + block_bot + 4.0)
    append_chamfered_box(out, (0.0, 10.2, sp_zc), (18.0, 6.4, sp_h), MAT_ALU_DARK, chamfer=0.8)
    p_m0, p_m1 = (0.0, 16.6, z_man + 0.5), (0.0, 22.8, z_man + 0.5)
    append_cylinder_axis(out, p_m0, p_m1, 9.2, 9.2, MAT_POLYMER_DARK, sides=22)
    p_m2 = (0.0, 23.4, z_man + 0.5)
    append_cylinder_axis(out, (0.0, 22.6, z_man + 0.5), p_m2, 5.6, 5.6, MAT_STATOR_BLACK, sides=18)
    for sgn in (-1.0, 1.0):
        append_cylinder_axis(
            out,
            (sgn * 12.6, 11.2, hs0 + 4.5),
            (sgn * 12.0, -0.5, z_duct + 3.5),
            2.6,
            2.0,
            MAT_POLYMER_DARK,
            sides=14,
        )
        append_cylinder_axis(
            out,
            (sgn * 12.0, -0.5, z_duct + 3.5),
            (sgn * 8.2, -0.2, z_duct),
            1.9,
            1.3,
            MAT_TEAL_ANODIZED,
            sides=12,
        )


def _append_bc_swivel_yoke(
    out: list[np.ndarray], hs0: float, hs1: float, noz_top: float, pivot_arm: float
) -> None:
    block_bot = min(hs1 + 2.0, pivot_arm - 10.0)
    block_top = pivot_arm + 11.0
    _append_bc_cooling_manifold(out, hs0, block_bot, noz_top)
    append_chamfered_box(
        out,
        (0.0, 0.0, 0.5 * (block_bot + block_top)),
        (22.0, 22.0, max(18.0, block_top - block_bot)),
        MAT_ALU_CNC,
        chamfer=1.5,
    )
    append_cylinder_axis(
        out, (0.0, -24.5, pivot_arm), (0.0, 24.5, pivot_arm), 6.2, 6.2, MAT_CHROME_ROD, sides=24
    )
    for sgn in (-1.0, 1.0):
        append_cylinder_axis(
            out,
            (0.0, sgn * 10.8, pivot_arm),
            (0.0, sgn * 23.5, pivot_arm),
            7.8,
            7.4,
            MAT_TEAL_ANODIZED,
            sides=24,
        )


def build_bc_swivel_toolhead(noz_top: float, pivot_arm: float) -> np.ndarray:
    """Build a slim conical B-axis swivel toolhead pivoting at local ``(0, 0, pivot_arm)``."""
    out: list[np.ndarray] = []
    _append_heater_block(out, noz_top, 10.5, 16.0, 13.0, y_offset=-1.0)
    hs0 = noz_top + 12.0
    hs1 = min(pivot_arm - 10.0, max(hs0 + 10.0, min(pivot_arm - 12.0, noz_top + 32.0)))
    _append_finned_heatsink(
        out, hs0, hs1, n_fins=8, r_outer_bot=8.5, r_outer_top=10.5, r_core=4.6, fin_t=1.0
    )
    _append_front_hotend_fan(out, 0.5 * (hs0 + hs1), size=24.0, depth=7.5, y_fan=-15.5)
    _append_bc_swivel_yoke(out, hs0, hs1, noz_top, pivot_arm)
    return pack_parts(out)


def build_rotary_chuck_table(lay: MachineLayout) -> np.ndarray:
    """Build C-axis rotary chuck with gold PEI build plate strictly at ``pivot_z - 0.15``."""
    out: list[np.ndarray] = []
    z0 = lay.pivot_z - 0.15
    r = lay.chuck_r
    hub_r = max(13.5, r * 0.42)
    append_revolved_profile(
        out,
        (
            (hub_r * 1.18, z0 - 18.0),
            (hub_r * 1.18, z0 - 15.0),
            (hub_r, z0 - 13.8),
            (hub_r, z0 - 7.5),
            (0.0, z0 - 7.5),
        ),
        MAT_ALU_DARK,
        sides=36,
    )
    _ring_bolts_z(out, 6, hub_r * 0.88, z0 - 15.2, z0 - 13.6, 1.9, phase=0.0)
    append_revolved_profile(
        out,
        ((0.0, z0 - 7.5), (r * 0.94, z0 - 7.5), (r, z0 - 5.6), (r, z0 - 2.0), (0.0, z0 - 2.0)),
        MAT_ALU_BLACK,
        sides=60,
    )
    append_revolved_profile(
        out,
        ((0.0, z0 - 2.0), (r * 0.992, z0 - 2.0), (r * 0.992, z0 - 0.3), (r * 0.985, z0), (0.0, z0)),
        MAT_PEI_GOLD,
        sides=60,
    )
    _append_chuck_markings(out, r, z0)
    return pack_parts(out)


def build_ac_u_cradle(lay: MachineLayout) -> np.ndarray:
    """Build the pocket-milled A-axis U-cradle with underslung C-axis pancake stepper & GT2 belt."""
    out: list[np.ndarray] = []
    z0 = lay.pivot_z - 0.15
    bridge_w = lay.arm_x * 2.0 + 10.0
    append_chamfered_box(
        out, (0.0, 0.0, z0 - 22.0), (bridge_w, 26.0, 10.0), MAT_ALU_CNC, chamfer=1.4
    )
    n_bays = max(1, min(6, int(lay.arm_x // 45.0)))
    x_in, x_out = 22.0, max(34.0, lay.arm_x - 10.0)
    span = x_out - x_in
    gap = 5.0
    bay_w = max(8.0, (span - gap * (n_bays - 1)) / n_bays)
    for sy in (-12.8, 12.8):
        for sgn in (-1.0, 1.0):
            for bi in range(n_bays):
                cx = sgn * (x_in + (bi + 0.5) * bay_w + bi * gap)
                append_box_mat(out, (cx, sy, z0 - 22.0), (bay_w, 1.4, 5.2), MAT_ALU_DARK)
    _append_cradle_drive(out, lay, z0)
    _append_cradle_arms(out, lay, z0)
    return pack_parts(out)


def _append_cable_service_loop(out: list[np.ndarray], lay: MachineLayout) -> None:
    """Append dark strain-relief bushing and braided heated-bed service loop (no slip ring)."""
    cx = min(lay.half_x - 16.0, lay.arm_x + 20.5)
    z_top = lay.pivot_z
    z_clamp = max(lay.stage_top_z + 6.0, min(z_top - 12.0, lay.stage_top_z + 14.0))
    # Anodized cable gland cap + rubber strain-relief boot on the +X trunnion shaft face.
    append_cylinder_axis(
        out, (cx - 7.5, 0.0, z_top), (cx + 1.5, 0.0, z_top), 9.0, 8.6, MAT_ALU_BLACK, sides=20
    )
    append_cylinder_axis(
        out, (cx + 1.5, 0.0, z_top), (cx + 4.5, 0.0, z_top), 5.0, 3.8, MAT_POLYMER_DARK, sides=16
    )
    # Curved braided service loop arching rearward-downward inside X <= half_x - 8, Z >= stage_top_z.
    x_outer = min(lay.half_x - 8.5, cx + 6.5)
    pts: list[Vec3] = []
    n_seg = 10
    for i in range(n_seg + 1):
        t = i / n_seg
        px = cx + 4.0 + (x_outer - (cx + 4.0)) * math.sin(math.pi * t)
        py = 26.0 * math.sin(math.pi * 0.65 * t)
        pz = max(lay.stage_top_z + 5.0, z_top - (z_top - z_clamp) * (t**1.15))
        pts.append((px, py, pz))
    for i in range(n_seg):
        append_cylinder_axis(out, pts[i], pts[i + 1], 2.5, 2.5, MAT_STATOR_BLACK, sides=10)
    # Frame P-clip clamp anchoring the heated-bed harness above the stage deck.
    ex, ey, ez = pts[-1]
    append_chamfered_box(out, (ex, ey, ez - 1.5), (9.0, 7.0, 5.5), MAT_ALU_DARK, chamfer=0.6)


def append_ac_trunnion_pedestals(out: list[np.ndarray], lay: MachineLayout) -> None:
    """Append left/right flanged A-trunnion stanchions, 3:1 belt drive, and slip-ring or cable loop."""
    for sgn in (-1.0, 1.0):
        _append_pedestal_tower(out, sgn * (lay.arm_x + 12.0), sgn, lay)
    _append_a_axis_belt_drive(out, lay)
    if getattr(lay, "has_slip_ring", False):
        _append_slip_ring_capsule(out, lay)
    else:
        _append_cable_service_loop(out, lay)


__all__ = [
    "append_ac_trunnion_pedestals",
    "build_5axis_nozzle",
    "build_ac_u_cradle",
    "build_bc_swivel_toolhead",
    "build_direct_5axis_toolhead",
    "build_rotary_chuck_table",
]
