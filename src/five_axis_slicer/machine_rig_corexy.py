"""Voron Trident inspired 5-axis CoreXY printer rig builder.

Generates detailed, watertight-connected ``float32 (N, 11)`` sub-assemblies for
the ``corexy_ac`` architecture: cube 2020 T-slot skeleton with lower electronics
skirt, rear CoreXY A/B belt drive, 3-point Voron Trident Z-lift system, carbon
X-gantry with front MGN12 rail, AC trunnion Z-stage, and direct 5-axis toolhead.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np

from .machine_cad_assemblies import (
    append_ac_trunnion_pedestals,
    build_5axis_nozzle,
    build_ac_u_cradle,
    build_direct_5axis_toolhead,
    build_rotary_chuck_table,
)
from .machine_cad_primitives import (
    MAT_ALU_BLACK,
    MAT_ALU_CNC,
    MAT_ALU_DARK,
    MAT_BRASS,
    MAT_CARBON_BEAM,
    MAT_CHROME_ROD,
    MAT_POLYMER_DARK,
    MAT_RUBBER_BELT,
    MAT_TEAL_ANODIZED,
    append_box_mat,
    append_chamfered_box,
    append_corner_bracket_2020,
    append_cylinder_axis,
    append_extrusion_2020,
    append_gt2_pulley,
    append_mgn12_rail,
    append_mgn12h_carriage,
    append_nema17_motor,
    append_plum_coupler,
    append_t8_leadscrew,
    append_timing_belt_loop,
    pack_parts,
)

if TYPE_CHECKING:
    from .opengl_machine_geometries import MachineLayout

_DEFAULT_MOUNT_Z = 54.0
_BEAM_Y = 40.5
_RAIL_Y = 30.5
_BELT_DZ = 7.5
_BELT_PITCH = 6.5
_XY_INSET = 32.0
_REAR_MOTOR_Y = 32.0
_FRONT_IDLER_Y = 22.0
_X_BELT_Y = 56.0
_PULLEY_R = 7.5
_Z_SCREW_INSET = 32.0
_Z_SCREW_OFF = 38.0


def _append_skirt_vents(out: list[np.ndarray], hx: float, hy: float, base_z: float) -> None:
    """Append Voron Trident lower electronics skirt panels, vents, and teal front strip."""
    sz_c, sk_h, sk_t = base_z + 10.0, 18.0, 3.0
    for sy in (-1.0, 1.0):
        py = sy * (hy + 11.5)
        span_x = hx * 2.0 + 18.0
        append_chamfered_box(
            out, (0.0, py, sz_c), (span_x, sk_t, sk_h), MAT_POLYMER_DARK, chamfer=0.7
        )
        n_vents = max(4, int(span_x // 34.0))
        for i in range(n_vents):
            vx = -span_x * 0.36 + i * (span_x * 0.72 / max(1, n_vents - 1))
            append_box_mat(out, (vx, py + sy * 1.35, sz_c), (14.0, 0.8, 7.6), MAT_ALU_BLACK)
            for dz in (-2.0, 0.0, 2.0):
                append_box_mat(out, (vx, py + sy * 1.65, sz_c + dz), (12.0, 0.5, 0.9), MAT_ALU_DARK)
    append_chamfered_box(
        out,
        (0.0, -hy - 13.3, base_z + 16.4),
        (hx * 1.86, 1.4, 2.4),
        MAT_TEAL_ANODIZED,
        chamfer=0.3,
    )
    for sx in (-1.0, 1.0):
        px = sx * (hx + 11.5)
        span_y = hy * 2.0 + 18.0
        append_chamfered_box(
            out, (px, 0.0, sz_c), (sk_t, span_y, sk_h), MAT_POLYMER_DARK, chamfer=0.7
        )
        n_vents = max(4, int(span_y // 34.0))
        for i in range(n_vents):
            vy = -span_y * 0.36 + i * (span_y * 0.72 / max(1, n_vents - 1))
            append_box_mat(out, (px + sx * 1.35, vy, sz_c), (0.8, 14.0, 7.6), MAT_ALU_BLACK)
            for dz in (-2.0, 0.0, 2.0):
                append_box_mat(out, (px + sx * 1.65, vy, sz_c + dz), (0.5, 12.0, 0.9), MAT_ALU_DARK)
        append_chamfered_box(
            out,
            (sx * (hx + 13.3), 0.0, base_z + 16.4),
            (1.4, hy * 1.24, 2.4),
            MAT_TEAL_ANODIZED,
            chamfer=0.3,
        )


def _append_corner_brackets(
    out: list[np.ndarray], hx: float, hy: float, bz: float, rail_z: float
) -> None:
    """Append 16 black cast 2020 L-gusset brackets at the 8 inner cube corners."""
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            append_corner_bracket_2020(
                out,
                (sx * (hx - 10.0), sy * hy, bz + 20.0),
                (-sx, 0.0, 0.0),
                (0.0, 0.0, 1.0),
                (0.0, -sy, 0.0),
            )
            append_corner_bracket_2020(
                out,
                (sx * hx, sy * (hy - 10.0), bz + 20.0),
                (0.0, -sy, 0.0),
                (0.0, 0.0, 1.0),
                (-sx, 0.0, 0.0),
            )
            append_corner_bracket_2020(
                out,
                (sx * (hx - 10.0), sy * hy, rail_z - 24.0),
                (-sx, 0.0, 0.0),
                (0.0, 0.0, -1.0),
                (0.0, -sy, 0.0),
            )
            append_corner_bracket_2020(
                out,
                (sx * hx, sy * (hy - 10.0), rail_z - 24.0),
                (0.0, -sy, 0.0),
                (0.0, 0.0, -1.0),
                (-sx, 0.0, 0.0),
            )


def _append_cube_skeleton(out: list[np.ndarray], lay: MachineLayout, rail_z: float) -> None:
    """Append the anodized deck, rubber feet, 2020 cube frame, end caps, and corner brackets."""
    hx, hy, bz = lay.half_x, lay.half_y, lay.base_z
    post_top = rail_z - 4.0
    append_chamfered_box(
        out,
        (0.0, 0.0, bz - 3.0),
        (hx * 2.0 + 24.0, hy * 2.0 + 24.0, 6.0),
        MAT_ALU_BLACK,
        chamfer=1.5,
    )
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            fx, fy = sx * (hx - 2.0), sy * (hy - 2.0)
            append_cylinder_axis(
                out, (fx, fy, bz - 10.0), (fx, fy, bz - 6.0), 13.0, 11.0, MAT_RUBBER_BELT, sides=24
            )
            append_extrusion_2020(out, (sx * hx, sy * hy, bz), (sx * hx, sy * hy, post_top))
            append_chamfered_box(
                out,
                (sx * hx, sy * hy, post_top + 1.5),
                (20.0, 20.0, 3.0),
                MAT_ALU_BLACK,
                chamfer=0.6,
            )
    for sy in (-1.0, 1.0):
        append_extrusion_2020(
            out, (-hx + 10.0, sy * hy, bz + 10.0), (hx - 10.0, sy * hy, bz + 10.0)
        )
        append_extrusion_2020(
            out, (-hx + 10.0, sy * hy, rail_z - 14.0), (hx - 10.0, sy * hy, rail_z - 14.0)
        )
    for sx in (-1.0, 1.0):
        append_extrusion_2020(
            out, (sx * hx, -hy + 10.0, bz + 10.0), (sx * hx, hy - 10.0, bz + 10.0)
        )
        append_extrusion_2020(
            out, (sx * hx, -hy + 10.0, rail_z - 14.0), (sx * hx, hy - 10.0, rail_z - 14.0)
        )
    _append_corner_brackets(out, hx, hy, bz, rail_z)


def _append_xy_motor_mount(
    out: list[np.ndarray], sx: float, hx: float, hy: float, rail_z: float, belt_z: float
) -> None:
    """Append one rear CNC CoreXY A/B motor mount plate and short-shaft vertical NEMA 17."""
    mx, my = sx * (hx - _XY_INSET), hy - _REAR_MOTOR_Y
    mount_top_z = rail_z + (2.0 if sx < 0.0 else 3.5)
    target_z = belt_z if sx < 0.0 else belt_z + _BELT_PITCH
    shaft_len = target_z - mount_top_z + 5.0
    plate_cx, plate_cy = sx * (hx - 32.0), hy - 32.0
    append_chamfered_box(
        out, (plate_cx, plate_cy, mount_top_z - 2.0), (45.0, 45.0, 4.0), MAT_ALU_DARK, chamfer=0.8
    )
    append_chamfered_box(
        out,
        (sx * (hx - 13.0), plate_cy, rail_z - 4.0),
        (6.0, 44.0, 14.0),
        MAT_ALU_DARK,
        chamfer=0.6,
    )
    append_chamfered_box(
        out, (plate_cx, hy - 13.0, rail_z - 4.0), (44.0, 6.0, 14.0), MAT_ALU_DARK, chamfer=0.6
    )
    append_chamfered_box(
        out,
        (plate_cx, hy - 14.0, mount_top_z + 1.1),
        (36.0, 4.0, 2.2),
        MAT_TEAL_ANODIZED,
        chamfer=0.3,
    )
    append_nema17_motor(
        out,
        (mx, my, mount_top_z),
        (0.0, 0.0, 1.0),
        (0.0, 1.0, 0.0),
        body_len=34.0,
        shaft_len=shaft_len,
        pulley_r=_PULLEY_R,
    )
    coax_z = belt_z + _BELT_PITCH if sx < 0.0 else belt_z
    append_gt2_pulley(out, (mx, my, coax_z), (0.0, 0.0, 1.0), radius=_PULLEY_R, width=5.6)


def _append_front_idler(
    out: list[np.ndarray], sx: float, hx: float, hy: float, rail_z: float, belt_z: float
) -> None:
    """Append one front CoreXY double-clevis CNC idler bracket with stacked GT2 pulleys."""
    ix, iy = sx * (hx - _XY_INSET), -hy + _FRONT_IDLER_Y
    z_a, z_b = belt_z, belt_z + _BELT_PITCH
    append_chamfered_box(
        out,
        (sx * (hx - 23.0), -hy + 17.0, rail_z - 6.0),
        (28.0, 22.0, 12.0),
        MAT_ALU_DARK,
        chamfer=0.8,
    )
    # Upper CNC clevis keeper bridge and rear vertical tie pillar double-supporting the pin.
    append_chamfered_box(
        out,
        (sx * (hx - 23.0), -hy + 17.0, z_b + 5.2),
        (28.0, 22.0, 4.0),
        MAT_ALU_DARK,
        chamfer=0.7,
    )
    append_chamfered_box(
        out,
        (sx * (hx - 13.0), -hy + 12.5, 0.5 * (rail_z - 6.0 + z_b + 5.2)),
        (8.0, 11.0, z_b - rail_z + 11.2),
        MAT_ALU_DARK,
        chamfer=0.6,
    )
    append_chamfered_box(
        out,
        (sx * (hx - 23.0), -hy + 14.0, z_b + 8.3),
        (24.0, 4.0, 2.2),
        MAT_TEAL_ANODIZED,
        chamfer=0.3,
    )
    append_cylinder_axis(
        out, (ix, iy, rail_z - 10.0), (ix, iy, z_b + 7.2), 2.5, 2.5, MAT_CHROME_ROD, sides=16
    )
    for pz in (z_a, z_b):
        append_gt2_pulley(out, (ix, iy, pz), (0.0, 0.0, 1.0), radius=_PULLEY_R, width=5.6)


def _append_corexy_drive(out: list[np.ndarray], lay: MachineLayout, rail_z: float) -> None:
    """Append top Y-axis MGN12 rails, rear A/B motors, front idlers, and dual-plane belts."""
    hx, hy, z_a = lay.half_x, lay.half_y, rail_z + _BELT_DZ
    z_b = z_a + _BELT_PITCH
    for sx in (-1.0, 1.0):
        append_mgn12_rail(
            out,
            (sx * hx, -hy + 10.0, rail_z - 4.0),
            (sx * hx, hy - 10.0, rail_z - 4.0),
            (0.0, 0.0, 1.0),
        )
        _append_xy_motor_mount(out, sx, hx, hy, rail_z, z_a)
        _append_front_idler(out, sx, hx, hy, rail_z, z_a)
        bx = sx * (hx - _XY_INSET)
        for pz in (z_a, z_b):
            append_timing_belt_loop(
                out,
                (bx, -hy + _FRONT_IDLER_Y, pz),
                _PULLEY_R,
                (bx, hy - _REAR_MOTOR_Y, pz),
                _PULLEY_R,
                (0.0, 0.0, 1.0),
                width=5.2,
            )
    for pz in (z_a, z_b):
        append_timing_belt_loop(
            out,
            (-hx + _XY_INSET, hy - _REAR_MOTOR_Y, pz),
            _PULLEY_R,
            (hx - _XY_INSET, hy - _REAR_MOTOR_Y, pz),
            _PULLEY_R,
            (0.0, 0.0, 1.0),
            width=4.8,
        )


def _append_z_leadscrew_unit(
    out: list[np.ndarray],
    screw_xy: tuple[float, float],
    plate_center: tuple[float, float],
    plate_size: tuple[float, float],
    base_z: float,
    rail_z: float,
) -> None:
    """Append a bottom-mounted NEMA 17 Z stepper, plum coupler, T8 screw, and top bearing."""
    lx, ly = screw_xy
    px, py = plate_center
    pw, pd = plate_size
    append_chamfered_box(out, (px, py, base_z + 27.5), (pw, pd, 3.6), MAT_ALU_DARK, chamfer=0.6)
    if pw > pd:
        sgn_x = 1.0 if px > lx else -1.0
        append_chamfered_box(
            out, (lx + sgn_x * 23.5, ly, base_z + 23.25), (4.0, pd, 7.5), MAT_ALU_DARK, chamfer=0.5
        )
    else:
        sgn_y = 1.0 if py > ly else -1.0
        append_chamfered_box(
            out, (lx, ly + sgn_y * 23.5, base_z + 23.25), (pw, 4.0, 7.5), MAT_ALU_DARK, chamfer=0.5
        )
    append_nema17_motor(
        out,
        (lx, ly, base_z + 26.5),
        (0.0, 0.0, 1.0),
        (0.0, 1.0, 0.0),
        body_len=26.0,
        shaft_len=14.0,
        pulley_r=0.0,
    )
    append_plum_coupler(out, (lx, ly, base_z + 40.5), (0.0, 0.0, 1.0))
    append_t8_leadscrew(out, (lx, ly, base_z + 43.0), (lx, ly, rail_z - 22.0))
    append_chamfered_box(out, (px, py, rail_z - 21.5), (pw, pd, 5.0), MAT_ALU_DARK, chamfer=0.7)
    append_cylinder_axis(
        out, (lx, ly, rail_z - 24.5), (lx, ly, rail_z - 18.5), 8.2, 8.2, MAT_CHROME_ROD, sides=20
    )


def _append_z_lift_system(out: list[np.ndarray], lay: MachineLayout, rail_z: float) -> None:
    """Append the 3-point Voron Trident Z columns, MGN12 rails, and T8 leadscrew units."""
    hx, hy, bz = lay.half_x, lay.half_y, lay.base_z
    z0, z1 = bz + 18.0, rail_z - 22.0
    for sx in (-1.0, 1.0):
        append_extrusion_2020(out, (sx * hx, 0.0, bz + 20.0), (sx * hx, 0.0, rail_z - 24.0))
        append_mgn12_rail(
            out, (sx * (hx - 10.0), 0.0, z0), (sx * (hx - 10.0), 0.0, z1), (-sx, 0.0, 0.0)
        )
        _append_z_leadscrew_unit(
            out,
            (sx * (hx - _Z_SCREW_INSET), _Z_SCREW_OFF),
            (sx * (hx - 26.0), _Z_SCREW_OFF),
            (34.0, 26.0),
            bz,
            rail_z,
        )
    append_extrusion_2020(out, (0.0, hy, bz + 20.0), (0.0, hy, rail_z - 24.0))
    append_mgn12_rail(out, (0.0, hy - 10.0, z0), (0.0, hy - 10.0, z1), (0.0, -1.0, 0.0))
    _append_z_leadscrew_unit(
        out,
        (_Z_SCREW_OFF, hy - _Z_SCREW_INSET),
        (_Z_SCREW_OFF, hy - 26.0),
        (26.0, 34.0),
        bz,
        rail_z,
    )


def _build_frame(lay: MachineLayout, rail_z: float) -> np.ndarray:
    fr: list[np.ndarray] = []
    _append_cube_skeleton(fr, lay, rail_z)
    _append_skirt_vents(fr, lay.half_x, lay.half_y, lay.base_z)
    _append_corexy_drive(fr, lay, rail_z)
    _append_z_lift_system(fr, lay, rail_z)
    return pack_parts(fr)


def _append_xy_joint(
    out: list[np.ndarray], sx: float, hx: float, rail_z: float, belt_z: float
) -> None:
    """Append one side Voron CNC XY-joint aligned with its MGN12H carriage and twin idlers."""
    z_a, z_b = belt_z, belt_z + _BELT_PITCH
    append_mgn12h_carriage(out, (sx * hx, _BEAM_Y, rail_z - 4.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    append_chamfered_box(
        out, (sx * (hx - 5.0), _BEAM_Y, rail_z + 10.5), (26.0, 48.0, 6.0), MAT_ALU_DARK, chamfer=0.8
    )
    append_chamfered_box(
        out, (sx * (hx - 13.0), _BEAM_Y, rail_z), (12.0, 28.0, 24.0), MAT_ALU_DARK, chamfer=0.9
    )
    append_chamfered_box(
        out,
        (sx * (hx - 13.0), _BEAM_Y - 14.8, rail_z + 4.0),
        (10.0, 2.4, 10.0),
        MAT_TEAL_ANODIZED,
        chamfer=0.4,
    )
    append_chamfered_box(
        out,
        (sx * (hx - 22.0), 0.5 * (_BEAM_Y + _X_BELT_Y), rail_z + 4.0),
        (24.0, 22.0, 8.0),
        MAT_ALU_DARK,
        chamfer=0.6,
    )
    px = sx * (hx - 29.0)
    append_cylinder_axis(
        out,
        (px, _X_BELT_Y, rail_z + 1.0),
        (px, _X_BELT_Y, z_b + 5.2),
        2.4,
        2.4,
        MAT_CHROME_ROD,
        sides=14,
    )
    for pz in (z_a, z_b):
        append_gt2_pulley(out, (px, _X_BELT_Y, pz), (0.0, 0.0, 1.0), radius=5.5, width=5.6)


def _build_gantry(lay: MachineLayout, rail_z: float) -> np.ndarray:
    hx, z_a = lay.half_x, rail_z + _BELT_DZ
    z_b = z_a + _BELT_PITCH
    gan: list[np.ndarray] = []
    append_extrusion_2020(
        gan, (-hx + 12.0, _BEAM_Y, rail_z), (hx - 12.0, _BEAM_Y, rail_z), mat=MAT_CARBON_BEAM
    )
    append_mgn12_rail(
        gan, (-hx + 12.0, _RAIL_Y, rail_z), (hx - 12.0, _RAIL_Y, rail_z), (0.0, -1.0, 0.0)
    )
    for sx in (-1.0, 1.0):
        _append_xy_joint(gan, sx, hx, rail_z, z_a)
    for pz in (z_a, z_b):
        append_timing_belt_loop(
            gan,
            (-hx + 29.0, _X_BELT_Y, pz),
            5.5,
            (hx - 29.0, _X_BELT_Y, pz),
            5.5,
            (0.0, 0.0, 1.0),
            width=5.0,
        )
    return pack_parts(gan)


def _append_t8_flange_nut(out: list[np.ndarray], cx: float, cy: float, z_mid: float) -> None:
    """Append a flanged brass T8 leadscrew nut with four M3 socket cap bolts."""
    append_cylinder_axis(
        out, (cx, cy, z_mid - 5.0), (cx, cy, z_mid + 6.5), 5.2, 5.2, MAT_BRASS, sides=20
    )
    append_cylinder_axis(
        out, (cx, cy, z_mid - 1.8), (cx, cy, z_mid + 1.8), 11.0, 11.0, MAT_BRASS, sides=24
    )
    for k in range(4):
        ang = k * (math.pi * 0.5) + math.pi * 0.25
        bx, by = cx + 8.0 * math.cos(ang), cy + 8.0 * math.sin(ang)
        append_cylinder_axis(
            out, (bx, by, z_mid + 1.8), (bx, by, z_mid + 3.4), 2.0, 2.0, MAT_CHROME_ROD, sides=10
        )


def _build_z_stage(lay: MachineLayout) -> np.ndarray:
    hx, hy, st = lay.half_x, lay.half_y, lay.stage_top_z
    bz = st - 10.0
    zs: list[np.ndarray] = []
    append_extrusion_2020(zs, (-hx + 22.5, 0.0, bz), (hx - 22.5, 0.0, bz))
    append_extrusion_2020(zs, (0.0, -24.0, bz), (0.0, hy - 22.5, bz))
    for sx in (-1.0, 1.0):
        append_mgn12h_carriage(zs, (sx * (hx - 10.0), 0.0, bz), (0.0, 0.0, 1.0), (-sx, 0.0, 0.0))
        lx = sx * (hx - _Z_SCREW_INSET)
        append_chamfered_box(zs, (lx, 20.5, bz + 3.2), (16.0, 57.0, 6.0), MAT_ALU_DARK, chamfer=0.8)
        _append_t8_flange_nut(zs, lx, _Z_SCREW_OFF, bz + 8.0)
    append_mgn12h_carriage(zs, (0.0, hy - 10.0, bz), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0))
    ly = hy - _Z_SCREW_INSET
    append_chamfered_box(zs, (20.5, ly, bz + 3.2), (57.0, 16.0, 6.0), MAT_ALU_DARK, chamfer=0.8)
    _append_t8_flange_nut(zs, _Z_SCREW_OFF, ly, bz + 8.0)
    pw, pd = (lay.arm_x + 24.0) * 2.0, max(58.0, lay.chuck_r * 0.92)
    append_chamfered_box(zs, (0.0, 0.0, st - 1.5), (pw, pd, 3.0), MAT_ALU_CNC, chamfer=1.0)
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            for fx in (0.28, 0.44):
                bx, by = sx * pw * fx, sy * (pd * 0.5 - 6.0)
                append_cylinder_axis(
                    zs, (bx, by, st - 0.1), (bx, by, st + 1.6), 2.4, 2.2, MAT_CHROME_ROD, sides=12
                )
    append_ac_trunnion_pedestals(zs, lay)
    return pack_parts(zs)


def _build_head(lay: MachineLayout, mount_z: float) -> np.ndarray:
    hd: list[np.ndarray] = [build_direct_5axis_toolhead(lay.noz_top, mount_z=mount_z)]
    # Toolhead rear plate ends at Y=18.0; MGN12H face at _RAIL_Y-12.5=18.0 mates flush.
    append_mgn12h_carriage(hd, (0.0, _RAIL_Y, mount_z), (1.0, 0.0, 0.0), (0.0, -1.0, 0.0))
    # CNC rear belt-clamp arm bridging over carbon X-beam to the dual CoreXY belt planes.
    append_chamfered_box(
        hd, (0.0, 41.5, mount_z + 13.0), (16.0, 32.0, 4.0), MAT_ALU_DARK, chamfer=0.6
    )
    append_chamfered_box(
        hd,
        (0.0, _X_BELT_Y, mount_z + _BELT_DZ + 3.2),
        (16.0, 6.0, 13.0),
        MAT_TEAL_ANODIZED,
        chamfer=0.5,
    )
    return pack_parts(hd)


def build_corexy_ac_rig(
    lay: MachineLayout, nozzle_rz: tuple[tuple[float, float], ...]
) -> dict[str, np.ndarray]:
    """Build all 7 ``float32 (N, 11)`` kinematic meshes for the Voron Trident CoreXY-AC rig."""
    mount_z = float(getattr(lay, "mount_z", _DEFAULT_MOUNT_Z))
    rail_z = lay.z_nozzle + mount_z
    return {
        "frame": _build_frame(lay, rail_z),
        "gantry": _build_gantry(lay, rail_z),
        "x_carriage": np.empty((0, 11), dtype=np.float32),
        "z_stage": _build_z_stage(lay),
        "a_cradle": build_ac_u_cradle(lay),
        "c_table": build_rotary_chuck_table(lay),
        "head": _build_head(lay, mount_z),
        "nozzle": build_5axis_nozzle(nozzle_rz),
    }


__all__ = ["build_corexy_ac_rig"]
