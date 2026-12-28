"""Zero-clipping industrial 2040 portal B-head + C-table 5-axis CAD rig builder.

Returns 8 PBR float32 ``(N, 11)`` link arrays:
- ``frame``: Cast T-slot baseplate, C-turret housing, 4 upright columns, overhead Y-beams & Y-rails
- ``gantry``: Y-carriages + raised CNC end-risers + X-bridge beam (strictly ABOVE Y-rails!)
- ``x_carriage``: X-carriages + fixed-Z CNC guide housing, fixed Z-carriages, Z-drive nut & rear-offset belt-driven Z-stepper
- ``z_stage``: Telescoping vertical Z-ram with twin MGN12 Z-rails, T8 Z-leadscrew + B-axis harmonic drive & clevis fork
- ``a_cradle``: empty (unused on BC architecture)
- ``c_table``: Rotary C-axis platter
- ``head``: B-axis swivel extruder (strictly inside ±18 mm fork gap)
- ``nozzle``: Revolved brass/steel 5-axis nozzle (tip at local origin)
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from .machine_cad_assemblies import (
    build_5axis_nozzle,
    build_bc_swivel_toolhead,
    build_rotary_chuck_table,
)
from .machine_cad_primitives import (
    MAT_ALU_BLACK,
    MAT_ALU_CNC,
    MAT_ALU_DARK,
    MAT_BRASS,
    MAT_CHROME_ROD,
    MAT_POLYMER_DARK,
    MAT_STAINLESS_RAIL,
    MAT_TEAL_ANODIZED,
    append_box_mat,
    append_chamfered_box,
    append_corner_bracket_2020,
    append_cylinder_axis,
    append_extrusion_2020,
    append_extrusion_2040,
    append_gt2_pulley,
    append_mgn12_rail,
    append_mgn12h_carriage,
    append_nema17_motor,
    append_pancake_stepper_36,
    append_plum_coupler,
    append_revolved_profile,
    append_t8_leadscrew,
    append_timing_belt_loop,
    append_tri_gusset,
    pack_parts,
)

if TYPE_CHECKING:
    from .opengl_machine_geometries import MachineLayout

_BC_BRIDGE_Y = 30.0
_BC_BRIDGE_Z_OFFSET = 36.0  # Bridge spans [tz + 20, tz + 52], +12 mm strictly above Y-rail top (tz + 8)
_BC_X_RAIL_Y = 22.0
_BC_Z_COL_Y = 6.0


def _empty_mesh() -> np.ndarray:
    return np.empty((0, 11), dtype=np.float32)


def _bc_c_gearbox(fr: list[np.ndarray], lay: MachineLayout, bz: float, r_tur: float) -> None:
    """Mount C-axis gearbox & NEMA17 strictly below c_table (Z <= pivot_z - 20) & inside rear frame."""
    mx, mot_z = 0.0, bz + 21.0
    y_flange = min(lay.chuck_r * 0.92, lay.half_y - 54.0)
    append_chamfered_box(
        fr, (mx, y_flange * 0.55, bz + 17.0), (28.0, max(24.0, y_flange * 0.85), 34.0), MAT_ALU_DARK, chamfer=1.4
    )
    append_chamfered_box(
        fr, (mx, y_flange, mot_z), (44.0, 6.0, 42.0), MAT_ALU_DARK, chamfer=1.0
    )
    append_cylinder_axis(
        fr, (mx, r_tur * 0.35, mot_z), (mx, y_flange, mot_z), 9.5, 9.5, MAT_ALU_CNC, sides=24
    )
    append_nema17_motor(
        fr, (mx, y_flange + 3.0, mot_z), (0.0, -1.0, 0.0), (0.0, 0.0, 1.0),
        body_len=34.0, shaft_len=12.0, pulley_r=0.0,
    )


def _bc_bed_and_turret(fr: list[np.ndarray], lay: MachineLayout) -> None:
    hx, hy, bz = lay.half_x, lay.half_y, lay.base_z
    bed_w, bed_d = (hx + 22.0) * 2.0, (hy + 22.0) * 2.0
    append_chamfered_box(fr, (0.0, 0.0, bz - 4.0), (bed_w, bed_d, 8.0), MAT_ALU_DARK, chamfer=2.2)
    for ty in np.linspace(-hy + 18.0, hy - 18.0, 5):
        append_box_mat(fr, (0.0, float(ty), bz + 0.02), (hx * 1.85, 8.0, 0.04), MAT_ALU_BLACK)
        append_box_mat(fr, (0.0, float(ty), bz + 0.05), (hx * 1.85, 3.6, 0.04), MAT_POLYMER_DARK)
    for sx, sy in ((x, y) for x in (-hx - 8.0, hx + 8.0) for y in (-hy - 8.0, hy + 8.0)):
        append_cylinder_axis(fr, (sx, sy, bz - 10.0), (sx, sy, bz - 8.0), 13.0, 12.0, MAT_POLYMER_DARK, sides=20)
        append_cylinder_axis(fr, (sx, sy, bz - 8.0), (sx, sy, bz - 6.0), 7.5, 7.5, MAT_CHROME_ROD, sides=16)
    r_tur = lay.chuck_r * 0.68
    append_revolved_profile(
        fr,
        ((r_tur * 1.06, bz - 0.5), (r_tur * 1.06, bz + 2.0), (r_tur, bz + 3.8), (r_tur * 0.92, lay.pivot_z - 18.2)),
        MAT_ALU_DARK, sides=36,
    )
    append_revolved_profile(
        fr, ((r_tur * 1.02, bz + 1.4), (r_tur * 1.02, bz + 3.2)), MAT_TEAL_ANODIZED, sides=36
    )
    _bc_c_gearbox(fr, lay, bz, r_tur)


def _bc_portal_columns(fr: list[np.ndarray], lay: MachineLayout) -> None:
    hx, hy, bz, tz = lay.half_x, lay.half_y, lay.base_z, lay.top_z
    for sx in (-hx, hx):
        for sy in (-hy, hy):
            append_extrusion_2040(fr, (sx, sy, bz), (sx, sy, tz - 20.0), wide_dir=(0.0, 1.0, 0.0))
            dy = -1.0 if sy > 0 else 1.0
            dx = -1.0 if sx > 0 else 1.0
            append_tri_gusset(fr, (sx, sy + dy * 20.0, bz), (0.0, dy, 0.0), 36.0, (0.0, 0.0, 1.0), 42.0, 6.0, MAT_ALU_DARK)
            append_corner_bracket_2020(fr, (sx + dx * 10.0, sy, bz), (dx, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0))
            append_tri_gusset(fr, (sx, sy + dy * 20.0, tz - 20.0), (0.0, dy, 0.0), 32.0, (0.0, 0.0, -1.0), 34.0, 6.0, MAT_ALU_DARK)
            append_corner_bracket_2020(fr, (sx + dx * 10.0, sy, tz - 20.0), (dx, 0.0, 0.0), (0.0, 0.0, -1.0), (0.0, 1.0, 0.0))


def _bc_overhead_y_rails(fr: list[np.ndarray], lay: MachineLayout) -> None:
    hx, hy, tz = lay.half_x, lay.half_y, lay.top_z
    for sx in (-hx, hx):
        sgn = 1.0 if sx > 0 else -1.0
        sxb = sx + sgn * 18.0  # Outboard Y-belt clear of Y-rails & riser blocks
        append_extrusion_2040(fr, (sx, -hy - 20.0, tz - 10.0), (sx, hy + 20.0, tz - 10.0), wide_dir=(1.0, 0.0, 0.0))
        append_mgn12_rail(fr, (sx, -hy + 4.0, tz), (sx, hy - 4.0, tz), (0.0, 0.0, 1.0), mat=MAT_STAINLESS_RAIL)
        for ey_sgn in (-1.0, 1.0):
            ey_p = ey_sgn * (hy + 12.0)
            append_chamfered_box(fr, (sx, ey_sgn * (hy + 21.8), tz - 10.0), (42.0, 3.6, 22.0), MAT_ALU_DARK, chamfer=0.7)
            append_chamfered_box(fr, (sx + sgn * 14.0, ey_p, tz + 2.0), (18.0, 18.0, 18.0), MAT_ALU_DARK, chamfer=0.8)
            append_cylinder_axis(fr, (sx + sgn * 10.0, ey_p, tz + 4.0), (sx + sgn * 24.5, ey_p, tz + 4.0), 2.8, 2.8, MAT_CHROME_ROD)
        p_f, p_r = (sxb, -hy - 12.0, tz + 4.0), (sxb, hy + 12.0, tz + 4.0)
        append_gt2_pulley(fr, p_f, (1.0, 0.0, 0.0), radius=6.0, width=7.0, mat=MAT_ALU_CNC)
        append_gt2_pulley(fr, p_r, (1.0, 0.0, 0.0), radius=6.0, width=7.0, mat=MAT_ALU_CNC)
        append_timing_belt_loop(fr, p_f, 6.0, p_r, 6.0, (1.0, 0.0, 0.0), width=5.5)
    for sy in (-hy, hy):
        append_extrusion_2020(fr, (-hx + 20.0, sy, tz - 10.0), (hx - 20.0, sy, tz - 10.0), up_hint=(0.0, 0.0, 1.0))
    append_cylinder_axis(fr, (-hx - 20.0, hy + 12.0, tz + 4.0), (hx + 20.0, hy + 12.0, tz + 4.0), 3.0, 3.0, MAT_CHROME_ROD)
    append_chamfered_box(fr, (-hx - 22.0, hy + 12.0, tz + 2.0), (16.0, 26.0, 28.0), MAT_ALU_DARK, chamfer=1.0)
    append_nema17_motor(
        fr, (-hx - 30.0, hy + 12.0, tz + 4.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0),
        body_len=34.0, shaft_len=14.0, pulley_r=0.0,
    )


def _bc_gantry_bridge(lay: MachineLayout) -> np.ndarray:
    """Raised Y-moving bridge: beam sits at Z ∈ [tz + 20, tz + 52], clear above Y-rails [tz, tz + 8]."""
    hx, tz = lay.half_x, lay.top_z
    bz_mid = tz + _BC_BRIDGE_Z_OFFSET
    gan: list[np.ndarray] = []
    for sx in (-hx, hx):
        sgn = 1.0 if sx > 0 else -1.0
        for sy in (-16.0, 16.0):
            append_mgn12h_carriage(gan, (sx, sy, tz + 2.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        # Outboard belt clamp bracket connecting riser to Y-belt at X = sx + sgn*18.
        append_chamfered_box(gan, (sx + sgn * 14.0, 0.0, tz + 14.5), (16.0, 22.0, 7.0), MAT_ALU_CNC, chamfer=0.6)
        # Tall CNC riser side-plates lifting the X-bridge cleanly ABOVE the Y-carriages (Z >= tz + 20).
        append_chamfered_box(gan, (sx, 10.0, tz + 15.5), (26.0, 62.0, 9.0), MAT_ALU_DARK, chamfer=1.0)
        append_chamfered_box(gan, (sx, 28.0, bz_mid), (24.0, 26.0, 34.0), MAT_ALU_DARK, chamfer=1.2)
    # Main X-bridge beam strictly in Z ∈ [tz + 20, tz + 52], Y ∈ [22, 38] -> +12 mm above Y-rails!
    append_chamfered_box(gan, (0.0, _BC_BRIDGE_Y, bz_mid), ((hx + 12.0) * 2.0, 16.0, 32.0), MAT_ALU_DARK, chamfer=1.6)
    append_box_mat(gan, (0.0, _BC_BRIDGE_Y + 8.3, bz_mid), (hx * 1.85, 1.0, 6.0), MAT_TEAL_ANODIZED)
    for zr in (bz_mid - 10.0, bz_mid + 10.0):
        append_mgn12_rail(gan, (-hx + 6.0, _BC_X_RAIL_Y, zr), (hx - 6.0, _BC_X_RAIL_Y, zr), (0.0, -1.0, 0.0))
    screw_y = _BC_X_RAIL_Y - 5.5
    append_t8_leadscrew(gan, (-hx - 20.0, screw_y, bz_mid), (hx + 4.0, screw_y, bz_mid))
    for dz in (-14.0, 14.0):
        append_chamfered_box(gan, (-hx - 22.0, screw_y, bz_mid + dz), (22.0, 26.0, 4.0), MAT_ALU_DARK, chamfer=0.6)
    append_chamfered_box(gan, (-hx - 32.0, screw_y, bz_mid), (4.0, 40.0, 40.0), MAT_ALU_DARK, chamfer=0.8)
    append_plum_coupler(gan, (-hx - 20.0, screw_y, bz_mid), (1.0, 0.0, 0.0))
    append_nema17_motor(
        gan, (-hx - 34.0, screw_y, bz_mid), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0),
        body_len=34.0, shaft_len=14.0, pulley_r=0.0,
    )
    return pack_parts(gan)


def _bc_x_carriage_z_column(lay: MachineLayout) -> np.ndarray:
    """X-axis saddle carrying a fixed-Z guide housing, fixed Z-carriages, nut & top belt-drive Z-stepper."""
    tz = lay.top_z
    bz_mid = tz + _BC_BRIDGE_Z_OFFSET
    xc: list[np.ndarray] = []
    # 4 MGN12H X-carriages riding front X-rails + brass leadscrew nut.
    for sx in (-12.0, 12.0):
        for zr in (bz_mid - 10.0, bz_mid + 10.0):
            append_mgn12h_carriage(xc, (sx, _BC_X_RAIL_Y, zr), (1.0, 0.0, 0.0), (0.0, -1.0, 0.0))
    screw_y = _BC_X_RAIL_Y - 5.5
    append_cylinder_axis(xc, (-6.0, screw_y, bz_mid), (6.0, screw_y, bz_mid), 5.0, 5.0, MAT_BRASS, sides=20)
    append_cylinder_axis(xc, (-1.8, screw_y, bz_mid), (1.8, screw_y, bz_mid), 10.2, 10.2, MAT_BRASS, sides=24)
    # Saddle backing plate bridging X-carriages cleanly into the fixed-Z guide housing.
    append_chamfered_box(xc, (0.0, 11.5, bz_mid), (48.0, 6.0, 38.0), MAT_ALU_DARK, chamfer=1.0)
    # Rigid fixed-Z CNC guide housing plate (Y ∈ [3.5, 9.5], Z ∈ [tz + 8, tz + 78]).
    append_chamfered_box(xc, (0.0, 6.5, tz + 43.0), (48.0, 6.0, 70.0), MAT_ALU_CNC, chamfer=1.2)
    append_box_mat(xc, (0.0, 9.6, tz + 43.0), (10.0, 0.8, 56.0), MAT_TEAL_ANODIZED)
    # 4 fixed MGN12H Z-carriages mounted flush on Y = +3.5 facing -Y (gripping telescoping ram rails).
    for sx in (-14.0, 14.0):
        for cz in (tz + 22.0, tz + 58.0):
            append_mgn12h_carriage(xc, (sx, -9.0, cz), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0))
    # Fixed flanged brass Z-drive nut & bracket into housing.
    append_chamfered_box(xc, (0.0, 1.0, tz + 40.0), (18.0, 6.0, 18.0), MAT_ALU_DARK, chamfer=0.6)
    append_cylinder_axis(xc, (0.0, -2.5, tz + 34.0), (0.0, -2.5, tz + 46.0), 5.0, 5.0, MAT_BRASS, sides=20)
    append_cylinder_axis(xc, (0.0, -2.5, tz + 38.5), (0.0, -2.5, tz + 41.5), 10.0, 10.0, MAT_BRASS, sides=24)
    # Top rear-offset Z-motor shelf (strictly behind Y = +3.5, clear of ram & X-bridge).
    append_chamfered_box(xc, (0.0, 24.75, tz + 77.0), (46.0, 42.5, 6.0), MAT_ALU_DARK, chamfer=1.0)
    append_chamfered_box(xc, (0.0, 1.5, tz + 76.0), (16.0, 4.0, 6.0), MAT_ALU_DARK, chamfer=0.5)
    append_nema17_motor(
        xc, (0.0, 26.0, tz + 80.0), (0.0, 0.0, -1.0), (0.0, 1.0, 0.0),
        body_len=34.0, shaft_len=14.0, pulley_r=0.0,
    )
    p_mot, p_nut = (0.0, 26.0, tz + 70.0), (0.0, -2.5, tz + 70.0)
    append_gt2_pulley(xc, p_mot, (0.0, 0.0, 1.0), radius=4.6, width=7.0, mat=MAT_ALU_CNC)
    append_gt2_pulley(xc, p_nut, (0.0, 0.0, 1.0), radius=4.6, width=7.0, mat=MAT_ALU_CNC)
    append_timing_belt_loop(xc, p_mot, 4.6, p_nut, 4.6, (0.0, 0.0, 1.0), width=5.5)
    return pack_parts(xc)


def _bc_z_ram_and_fork(lay: MachineLayout) -> np.ndarray:
    """Telescoping Z-ram (origin at B-pivot center!) with vertical rails, T8 screw & clevis fork."""
    zs: list[np.ndarray] = []
    # Extend upward past fixed Z-carriages (Z <= tz + 58) even when TCP Z = 0.
    ram_top = max(160.0, lay.top_z + 84.0 - 0.5 * lay.pivot_arm)
    append_chamfered_box(zs, (0.0, -12.0, 24.0 + (ram_top - 24.0) * 0.5), (40.0, 6.0, ram_top - 24.0), MAT_ALU_DARK, chamfer=1.0)
    for sx in (-14.0, 14.0):
        append_mgn12_rail(zs, (sx, -9.0, 28.0), (sx, -9.0, ram_top - 4.0), (0.0, 1.0, 0.0))
    append_t8_leadscrew(zs, (0.0, -2.5, 28.0), (0.0, -2.5, ram_top - 4.0))
    for cap_z in (28.0, ram_top - 3.0):
        append_chamfered_box(zs, (0.0, -7.0, cap_z), (40.0, 16.0, 6.0), MAT_ALU_DARK, chamfer=0.8)
    # Coaxial outboard B-axis harmonic-drive drum + Ø36 mm pancake stepper on +Y fork arm.
    append_cylinder_axis(zs, (0.0, 30.0, 0.0), (0.0, 42.0, 0.0), 12.5, 12.5, MAT_ALU_DARK, sides=28)
    append_cylinder_axis(zs, (0.0, 32.0, 0.0), (0.0, 35.0, 0.0), 13.2, 13.2, MAT_TEAL_ANODIZED, sides=28)
    append_pancake_stepper_36(zs, (0.0, 42.0, 0.0), (0.0, -1.0, 0.0), body_len=16.5)
    # Widened CNC clevis fork yoke (inner gap Y ∈ [-24, +24]) clearing head at all B ∈ [-60°, +60°].
    append_chamfered_box(zs, (0.0, 0.0, 24.0), (24.0, 60.0, 9.0), MAT_ALU_CNC, chamfer=1.2)
    for sy in (-27.0, 27.0):
        sgn = 1.0 if sy > 0 else -1.0
        append_chamfered_box(zs, (0.0, sy, 8.0), (20.0, 6.0, 34.0), MAT_ALU_CNC, chamfer=1.2)
        append_cylinder_axis(zs, (0.0, sy + sgn * 2.6, 0.0), (0.0, sy + sgn * 5.2, 0.0), 8.2, 7.8, MAT_ALU_DARK)
        append_cylinder_axis(zs, (0.0, sy + sgn * 5.0, 0.0), (0.0, sy + sgn * 5.8, 0.0), 8.5, 8.5, MAT_TEAL_ANODIZED)
    append_cylinder_axis(zs, (0.0, -33.5, 0.0), (0.0, 33.5, 0.0), 5.5, 5.5, MAT_CHROME_ROD, sides=24)
    return pack_parts(zs)


def build_head_table_bc_rig(
    lay: MachineLayout, nozzle_rz: tuple[tuple[float, float], ...]
) -> dict[str, np.ndarray]:
    """Build zero-clipping industrial BC portal printer rig (8 float32 (N, 11) slots)."""
    fr: list[np.ndarray] = []
    _bc_bed_and_turret(fr, lay)
    _bc_portal_columns(fr, lay)
    _bc_overhead_y_rails(fr, lay)
    return {
        "frame": pack_parts(fr),
        "gantry": _bc_gantry_bridge(lay),
        "x_carriage": _bc_x_carriage_z_column(lay),
        "z_stage": _bc_z_ram_and_fork(lay),
        "a_cradle": _empty_mesh(),
        "c_table": build_rotary_chuck_table(lay),
        "head": build_bc_swivel_toolhead(lay.noz_top, lay.pivot_arm),
        "nozzle": build_5axis_nozzle(nozzle_rz),
    }


__all__ = ["build_head_table_bc_rig"]
