"""CAD-grade mesh rig builders for Open5x Prusa-i3 AC and industrial BC-portal printers.

Every builder returns a dict mapping the seven standard kinematic slots
(``frame``, ``gantry``, ``z_stage``, ``a_cradle``, ``c_table``, ``head``, ``nozzle``)
to contiguous ``float32`` arrays of shape ``(N, 11)`` laid out as
``[x, y, z, nx, ny, nz, r, g, b, metallic, roughness]``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from .machine_cad_assemblies import (
    append_ac_trunnion_pedestals,
    build_5axis_nozzle,
    build_ac_u_cradle,
    build_bc_swivel_toolhead,
    build_direct_5axis_toolhead,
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
    append_sc_pillow_block,
    append_t8_leadscrew,
    append_timing_belt_loop,
    append_tri_gusset,
    append_tube_axis,
    extrude_polygon_2d,
    pack_parts,
)

if TYPE_CHECKING:
    from .opengl_machine_geometries import MachineLayout

_DEFAULT_MOUNT_Z = 54.0
_I3_PORTAL_Y0 = 30.0
_I3_PORTAL_Y1 = 38.0
_I3_Z_Y = 22.0
_I3_X_ROD_Y = 14.0
_BC_BRIDGE_Y = 30.0
_BC_X_RAIL_Y = 22.0


def _empty_mesh() -> np.ndarray:
    return np.empty((0, 11), dtype=np.float32)


def _i3_end_plates(
    fr: list[np.ndarray],
    lay: MachineLayout,
    rod_x: float,
    rod_z: float,
    rail_x: float,
) -> None:
    y_ext, bz = lay.half_y + 20.0, lay.base_z
    plate_w = (rail_x + 20.0) * 2.0
    for sy in (-y_ext - 4.0, y_ext + 4.0):
        append_chamfered_box(
            fr, (0.0, sy, bz + 9.0), (plate_w, 8.0, 26.0), MAT_ALU_BLACK, chamfer=2.0
        )
        for px in (-rod_x * 0.65, rod_x * 0.65):
            append_box_mat(
                fr, (px, sy + (4.1 if sy > 0 else -4.1), bz + 9.0), (24.0, 1.2, 10.0), MAT_ALU_DARK
            )
        for rx in (-rod_x, rod_x):
            append_chamfered_box(
                fr, (rx, sy - (7.0 if sy > 0 else -7.0), rod_z), (22.0, 12.0, 18.0), MAT_ALU_DARK
            )
    for rx in (-rod_x, rod_x):
        append_cylinder_axis(
            fr, (rx, -y_ext - 2.0, rod_z), (rx, y_ext + 2.0, rod_z), 5.0, 5.0, MAT_CHROME_ROD
        )


def _i3_base_and_rails(
    fr: list[np.ndarray],
    lay: MachineLayout,
    rod_x: float,
    rod_z: float,
    rail_x: float,
) -> None:
    y_ext, bz = lay.half_y + 20.0, lay.base_z
    for sgn in (-1.0, 1.0):
        sx = sgn * rail_x
        append_extrusion_2040(
            fr,
            (sx, -y_ext, bz + 6.0),
            (sx, y_ext, bz + 6.0),
            wide_dir=(1.0, 0.0, 0.0),
            mat=MAT_ALU_BLACK,
            slot_mat=MAT_POLYMER_DARK,
        )
        for fy in (-y_ext + 18.0, y_ext - 18.0):
            append_cylinder_axis(
                fr, (sx, fy, bz - 10.0), (sx, fy, bz - 4.0), 11.0, 10.0, MAT_POLYMER_DARK, sides=20
            )
            append_cylinder_axis(
                fr, (sx, fy, bz - 4.4), (sx, fy, bz - 3.6), 4.2, 4.2, MAT_CHROME_ROD, sides=12
            )
    _i3_end_plates(fr, lay, rod_x, rod_z, rail_x)


def _i3_y_drive(fr: list[np.ndarray], lay: MachineLayout, belt_z: float) -> None:
    y_ext, bz = lay.half_y + 20.0, lay.base_z
    p_front, p_rear = (0.0, -y_ext + 14.0, belt_z), (0.0, y_ext - 18.0, belt_z)
    # Rigid Y-motor faceplate bracket at X=-14..-10 (motor body extends X=-48..-14, zero overlap).
    append_chamfered_box(
        fr,
        (-12.0, y_ext - 18.0, 0.5 * (bz - 1.0 + belt_z + 22.0)),
        (4.0, 44.0, belt_z + 23.0 - bz),
        MAT_ALU_DARK,
        chamfer=0.8,
    )
    append_chamfered_box(
        fr, (-24.0, y_ext - 18.0, bz - 2.0), (36.0, 44.0, 4.0), MAT_ALU_DARK, chamfer=0.6
    )
    append_nema17_motor(
        fr,
        (-14.0, y_ext - 18.0, belt_z),
        (1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0),
        body_len=34.0,
        shaft_len=19.0,
        pulley_r=4.2,
    )
    append_gt2_pulley(fr, p_rear, (1.0, 0.0, 0.0), radius=4.2, width=8.0, mat=MAT_ALU_CNC)
    append_chamfered_box(
        fr, (0.0, -y_ext + 14.0, bz + 8.0), (24.0, 22.0, 16.0), MAT_ALU_DARK, chamfer=1.0
    )
    for sx in (-6.5, 6.5):
        append_chamfered_box(
            fr, (sx, -y_ext + 14.0, belt_z), (4.0, 14.0, 14.0), MAT_ALU_DARK, chamfer=0.6
        )
    append_gt2_pulley(fr, p_front, (1.0, 0.0, 0.0), radius=4.2, width=8.0, mat=MAT_ALU_CNC)
    append_cylinder_axis(
        fr, (-8.8, -y_ext + 14.0, belt_z), (8.8, -y_ext + 14.0, belt_z), 2.5, 2.5, MAT_CHROME_ROD
    )
    append_timing_belt_loop(fr, p_front, 4.2, p_rear, 4.2, (1.0, 0.0, 0.0), width=6.0)


def _i3_portal_pockets(
    fr: list[np.ndarray], outer_x: float, ix: float, bz: float, tz: float
) -> None:
    mid_u = 0.5 * (outer_x + ix)
    rib_w = max(8.0, outer_x - ix - 10.0)
    up_h = max(32.0, tz - bz - 68.0)
    up_zc = bz + 24.0 + up_h * 0.5
    for sy in (_I3_PORTAL_Y0 - 0.55, _I3_PORTAL_Y1 + 0.55):
        for sgn in (-1.0, 1.0):
            append_chamfered_box(
                fr,
                (sgn * mid_u, sy, up_zc),
                (rib_w + 4.0, 1.2, up_h + 4.0),
                MAT_ALU_DARK,
                chamfer=0.4,
            )
            append_box_mat(fr, (sgn * mid_u, sy, up_zc), (rib_w, 1.4, up_h), MAT_POLYMER_DARK)
        append_chamfered_box(
            fr, (0.0, sy, tz - 10.5), (ix * 1.56, 1.2, 11.0), MAT_ALU_DARK, chamfer=0.4
        )


def _i3_portal_arch(fr: list[np.ndarray], lay: MachineLayout, outer_x: float) -> None:
    bz, tz, ix, ch = lay.base_z + 12.0, lay.top_z + 18.0, lay.half_x - 4.0, 24.0
    o = [
        (-outer_x, bz),
        (outer_x, bz),
        (outer_x, tz - ch),
        (outer_x - ch, tz),
        (-outer_x + ch, tz),
        (-outer_x, tz - ch),
    ]
    n = [
        (-ix, bz),
        (ix, bz),
        (ix, tz - 32.0),
        (ix - 16.0, tz - 18.0),
        (-ix + 16.0, tz - 18.0),
        (-ix, tz - 32.0),
    ]
    polys = (
        np.array([o[5], n[5], n[0], o[0]], dtype=np.float64),
        np.array([o[1], n[1], n[2], o[2]], dtype=np.float64),
        np.array([o[5], o[4], o[3], o[2], n[2], n[3], n[4], n[5]], dtype=np.float64),
    )
    p0, p1, up = (0.0, _I3_PORTAL_Y0, 0.0), (0.0, _I3_PORTAL_Y1, 0.0), (0.0, 0.0, 1.0)
    for poly in polys:
        fr.append(extrude_polygon_2d(poly, p0, p1, up, MAT_ALU_BLACK))
    _i3_portal_pockets(fr, outer_x, ix, bz, tz)
    append_box_mat(
        fr, (0.0, _I3_PORTAL_Y0 - 1.35, tz - 10.5), (ix * 1.4, 1.0, 4.2), MAT_TEAL_ANODIZED
    )


def _i3_z_caps(
    fr: list[np.ndarray], lx: float, rx: float, bz: float, tz: float
) -> None:
    append_cylinder_axis(
        fr, (rx, _I3_Z_Y, bz + 16.0), (rx, _I3_Z_Y, tz - 10.0), 4.0, 4.0, MAT_CHROME_ROD
    )
    for z_cap in (bz + 20.0, tz - 10.0):
        append_chamfered_box(
            fr, (rx, _I3_Z_Y + 4.0, z_cap), (18.0, 18.0, 10.0), MAT_ALU_DARK, chamfer=0.8
        )
    append_chamfered_box(
        fr, (lx, _I3_Z_Y + 4.0, tz - 10.0), (18.0, 18.0, 10.0), MAT_ALU_DARK, chamfer=0.8
    )
    append_tube_axis(
        fr, (lx, _I3_Z_Y, tz - 15.0), (lx, _I3_Z_Y, tz - 5.0), 7.5, 4.0, MAT_CHROME_ROD, sides=20
    )


def _i3_z_column(
    fr: list[np.ndarray],
    lay: MachineLayout,
    sgn: float,
    z_lead_x: float,
    z_rod_x: float,
    rail_x: float,
) -> None:
    bz, tz = lay.base_z, lay.top_z
    lx, rx = sgn * z_lead_x, sgn * z_rod_x
    append_tri_gusset(
        fr,
        (sgn * rail_x, _I3_PORTAL_Y1, bz + 16.0),
        (0.0, 1.0, 0.0),
        78.0,
        (0.0, 0.0, 1.0),
        92.0,
        8.0,
        MAT_ALU_DARK,
    )
    append_chamfered_box(
        fr, (lx, _I3_Z_Y + 4.0, bz + 54.0), (44.0, 22.0, 4.0), MAT_ALU_DARK, chamfer=0.8
    )
    append_chamfered_box(
        fr,
        (lx, 0.5 * (_I3_Z_Y + _I3_PORTAL_Y0), bz + 54.0),
        (36.0, 12.0, 4.0),
        MAT_ALU_DARK,
        chamfer=0.6,
    )
    append_nema17_motor(
        fr,
        (lx, _I3_Z_Y, bz + 52.0),
        (0.0, 0.0, 1.0),
        (0.0, 1.0, 0.0),
        body_len=36.0,
        shaft_len=14.0,
        pulley_r=0.0,
    )
    append_plum_coupler(fr, (lx, _I3_Z_Y, bz + 69.5), (0.0, 0.0, 1.0))
    append_t8_leadscrew(fr, (lx, _I3_Z_Y, bz + 76.0), (lx, _I3_Z_Y, tz - 10.0))
    _i3_z_caps(fr, lx, rx, bz, tz)


def _i3_portal_and_z_axes(
    fr: list[np.ndarray],
    lay: MachineLayout,
    z_lead_x: float,
    z_rod_x: float,
    rail_x: float,
) -> None:
    _i3_portal_arch(fr, lay, outer_x=rail_x + 20.0)
    for sgn in (-1.0, 1.0):
        _i3_z_column(fr, lay, sgn, z_lead_x, z_rod_x, rail_x)


def _i3_z_stage(lay: MachineLayout, rod_x: float, rod_z: float, belt_z: float) -> np.ndarray:
    zs: list[np.ndarray] = []
    deck_w = (lay.arm_x + 22.0) * 2.0
    deck_d = max(62.0, lay.chuck_r * 0.90)
    append_chamfered_box(
        zs, (0.0, 0.0, lay.stage_top_z - 3.5), (deck_w, deck_d, 6.0), MAT_ALU_BLACK, chamfer=1.2
    )
    append_chamfered_box(
        zs, (0.0, 0.0, belt_z + 3.5), (16.0, 18.0, 12.0), MAT_TEAL_ANODIZED, chamfer=0.8
    )
    for sx in (-rod_x, rod_x):
        for sy in (-24.0, 24.0):
            append_sc_pillow_block(
                zs,
                (sx, sy, rod_z),
                (0.0, 1.0, 0.0),
                (0.0, 0.0, 1.0),
                width=30.0,
                length=24.0,
                height=17.0,
            )
    append_chamfered_box(
        zs, (0.0, 0.0, lay.stage_top_z + 1.0), (deck_w - 8.0, 34.0, 4.0), MAT_ALU_CNC, chamfer=0.8
    )
    append_ac_trunnion_pedestals(zs, lay)
    return pack_parts(zs)


def _i3_x_belt_drive(gan: list[np.ndarray], z_lead_x: float, mount_z: float) -> None:
    p_left = (-(z_lead_x + 4.0), _I3_X_ROD_Y, mount_z)
    p_right = (z_lead_x + 4.0, _I3_X_ROD_Y, mount_z)
    # Continuous left X-motor plate bridged into the left X-end housing (zero air gap).
    append_chamfered_box(
        gan, (p_left[0], 3.0, mount_z), (44.0, 6.0, 44.0), MAT_ALU_DARK, chamfer=1.0
    )
    for sz in (-16.0, 16.0):
        append_chamfered_box(
            gan, (p_left[0], 9.0, mount_z + sz), (32.0, 8.0, 10.0), MAT_ALU_DARK, chamfer=0.7
        )
    append_nema17_motor(
        gan,
        (p_left[0], 0.0, mount_z),
        (0.0, 1.0, 0.0),
        (0.0, 0.0, 1.0),
        body_len=30.0,
        shaft_len=18.0,
        pulley_r=6.5,
    )
    append_gt2_pulley(gan, p_left, (0.0, 1.0, 0.0), radius=6.5, width=8.5, mat=MAT_ALU_CNC)
    # Machined right-side X-idler clevis fork + axle pin straddling the pulley.
    for sy in (_I3_X_ROD_Y - 7.0, _I3_X_ROD_Y + 7.0):
        append_chamfered_box(
            gan, (p_right[0] - 2.0, sy, mount_z), (22.0, 4.0, 20.0), MAT_ALU_DARK, chamfer=0.6
        )
    append_gt2_pulley(gan, p_right, (0.0, 1.0, 0.0), radius=6.5, width=8.5, mat=MAT_ALU_CNC)
    append_cylinder_axis(
        gan,
        (p_right[0], _I3_X_ROD_Y - 9.5, mount_z),
        (p_right[0], _I3_X_ROD_Y + 9.5, mount_z),
        2.6,
        2.6,
        MAT_CHROME_ROD,
    )
    append_timing_belt_loop(gan, p_left, 6.5, p_right, 6.5, (0.0, 1.0, 0.0), width=6.0)


def _i3_x_gantry(lay: MachineLayout, z_lead_x: float, z_rod_x: float, mount_z: float) -> np.ndarray:
    gan: list[np.ndarray] = []
    span_x = z_lead_x + 10.0
    for dz in (-15.0, 15.0):
        append_cylinder_axis(
            gan,
            (-span_x, _I3_X_ROD_Y, mount_z + dz),
            (span_x, _I3_X_ROD_Y, mount_z + dz),
            4.0,
            4.0,
            MAT_CHROME_ROD,
        )
    for sgn in (-1.0, 1.0):
        mid_x = sgn * (0.5 * (z_lead_x + z_rod_x))
        append_chamfered_box(
            gan,
            (mid_x, 0.5 * (_I3_X_ROD_Y + _I3_Z_Y), mount_z),
            (38.0, 20.0, 44.0),
            MAT_ALU_DARK,
            chamfer=1.4,
        )
        append_tube_axis(
            gan,
            (sgn * z_rod_x, _I3_Z_Y, mount_z - 26.0),
            (sgn * z_rod_x, _I3_Z_Y, mount_z + 26.0),
            7.5,
            4.1,
            MAT_CHROME_ROD,
            sides=20,
        )
        append_cylinder_axis(
            gan,
            (sgn * z_lead_x, _I3_Z_Y, mount_z - 2.0),
            (sgn * z_lead_x, _I3_Z_Y, mount_z + 2.0),
            10.5,
            10.5,
            MAT_BRASS,
            sides=22,
        )
    _i3_x_belt_drive(gan, z_lead_x, mount_z)
    return pack_parts(gan)


def _i3_head(lay: MachineLayout, mount_z: float) -> np.ndarray:
    chunks = [build_direct_5axis_toolhead(lay.noz_top, mount_z=mount_z)]
    append_chamfered_box(
        chunks, (0.0, 11.0, mount_z), (34.0, 10.0, 44.0), MAT_ALU_BLACK, chamfer=1.0
    )
    for dz in (-15.0, 15.0):
        append_sc_pillow_block(
            chunks,
            (0.0, _I3_X_ROD_Y, mount_z + dz),
            (1.0, 0.0, 0.0),
            (0.0, -1.0, 0.0),
            width=17.0,
            length=30.0,
            height=15.0,
        )
    append_box_mat(chunks, (0.0, _I3_X_ROD_Y, mount_z), (16.0, 7.5, 16.0), MAT_TEAL_ANODIZED)
    return pack_parts(chunks)


def build_i3_ac_rig(
    lay: MachineLayout, nozzle_rz: tuple[tuple[float, float], ...]
) -> dict[str, np.ndarray]:
    """Build the FreddieHong19/Open5x Prusa-i3 5-axis printer rig (7 float32 (N, 11) slots)."""
    mount_z = float(getattr(lay, "mount_z", _DEFAULT_MOUNT_Z))
    rod_x = max(34.0, lay.chuck_r * 0.65)
    rod_z = lay.stage_top_z - 14.0
    belt_z = lay.base_z + 18.0
    z_rod_x = lay.half_x - 2.0
    z_lead_x = lay.half_x + 18.0
    rail_x = lay.half_x + 10.0
    fr: list[np.ndarray] = []
    _i3_base_and_rails(fr, lay, rod_x, rod_z, rail_x)
    _i3_y_drive(fr, lay, belt_z)
    _i3_portal_and_z_axes(fr, lay, z_lead_x, z_rod_x, rail_x)
    return {
        "frame": pack_parts(fr),
        "gantry": _i3_x_gantry(lay, z_lead_x, z_rod_x, mount_z),
        "z_stage": _i3_z_stage(lay, rod_x, rod_z, belt_z),
        "a_cradle": build_ac_u_cradle(lay),
        "c_table": build_rotary_chuck_table(lay),
        "head": _i3_head(lay, mount_z),
        "nozzle": build_5axis_nozzle(nozzle_rz),
    }


def _bc_c_gearbox(fr: list[np.ndarray], lay: MachineLayout, bz: float, r_tur: float) -> None:
    mx, mot_z = r_tur * 0.7, bz + 22.0
    append_chamfered_box(
        fr,
        (mx, lay.chuck_r * 0.58, bz + 15.0),
        (28.0, lay.chuck_r * 0.90, 30.0),
        MAT_ALU_DARK,
        chamfer=1.4,
    )
    append_chamfered_box(
        fr, (mx, lay.chuck_r + 12.0, bz + 21.0), (44.0, 6.0, 42.0), MAT_ALU_DARK, chamfer=1.0
    )
    append_cylinder_axis(
        fr,
        (mx, lay.chuck_r * 0.18, mot_z),
        (mx, lay.chuck_r + 12.0, mot_z),
        10.5,
        10.5,
        MAT_ALU_CNC,
        sides=24,
    )
    append_nema17_motor(
        fr,
        (mx, lay.chuck_r + 15.0, mot_z),
        (0.0, -1.0, 0.0),
        (0.0, 0.0, 1.0),
        body_len=34.0,
        shaft_len=12.0,
        pulley_r=0.0,
    )


def _bc_c_turret(fr: list[np.ndarray], lay: MachineLayout) -> None:
    bz, r_tur = lay.base_z, lay.chuck_r * 0.68
    append_revolved_profile(
        fr,
        (
            (r_tur * 1.06, bz - 0.5),
            (r_tur * 1.06, bz + 2.0),
            (r_tur, bz + 3.8),
            (r_tur * 0.92, lay.pivot_z - 18.2),
        ),
        MAT_ALU_DARK,
        sides=36,
    )
    append_revolved_profile(
        fr,
        ((r_tur * 1.02, bz + 1.4), (r_tur * 1.02, bz + 3.2)),
        MAT_TEAL_ANODIZED,
        sides=36,
    )
    _bc_c_gearbox(fr, lay, bz, r_tur)


def _bc_bed_and_turret(fr: list[np.ndarray], lay: MachineLayout) -> None:
    hx, hy, bz = lay.half_x, lay.half_y, lay.base_z
    bed_w, bed_d = (hx + 22.0) * 2.0, (hy + 22.0) * 2.0
    append_chamfered_box(fr, (0.0, 0.0, bz - 4.0), (bed_w, bed_d, 8.0), MAT_ALU_DARK, chamfer=2.2)
    # Recessed dark T-slot channels flush with the base deck (no bright zebra glare).
    for ty in np.linspace(-hy + 18.0, hy - 18.0, 5):
        append_box_mat(fr, (0.0, float(ty), bz + 0.02), (hx * 1.85, 8.0, 0.04), MAT_ALU_BLACK)
        append_box_mat(fr, (0.0, float(ty), bz + 0.05), (hx * 1.85, 3.6, 0.04), MAT_POLYMER_DARK)
    for sx, sy in ((x, y) for x in (-hx - 8.0, hx + 8.0) for y in (-hy - 8.0, hy + 8.0)):
        append_cylinder_axis(
            fr, (sx, sy, bz - 10.0), (sx, sy, bz - 8.0), 13.0, 12.0, MAT_POLYMER_DARK, sides=20
        )
        append_cylinder_axis(
            fr, (sx, sy, bz - 8.0), (sx, sy, bz - 6.0), 7.5, 7.5, MAT_CHROME_ROD, sides=16
        )
    _bc_c_turret(fr, lay)


def _bc_portal_columns(fr: list[np.ndarray], lay: MachineLayout) -> None:
    hx, hy, bz, tz = lay.half_x, lay.half_y, lay.base_z, lay.top_z
    for sx in (-hx, hx):
        for sy in (-hy, hy):
            # Exact flush butt-joint under the overhead 2040 Y-beams (Z ∈ [tz-20, tz]).
            append_extrusion_2040(fr, (sx, sy, bz), (sx, sy, tz - 20.0), wide_dir=(0.0, 1.0, 0.0))
            dy = -1.0 if sy > 0 else 1.0
            dx = -1.0 if sx > 0 else 1.0
            append_tri_gusset(
                fr,
                (sx, sy + dy * 20.0, bz),
                (0.0, dy, 0.0),
                36.0,
                (0.0, 0.0, 1.0),
                42.0,
                6.0,
                MAT_ALU_DARK,
            )
            append_corner_bracket_2020(
                fr, (sx + dx * 10.0, sy, bz), (dx, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0)
            )
            append_tri_gusset(
                fr,
                (sx, sy + dy * 20.0, tz - 20.0),
                (0.0, dy, 0.0),
                32.0,
                (0.0, 0.0, -1.0),
                34.0,
                6.0,
                MAT_ALU_DARK,
            )
            append_corner_bracket_2020(
                fr,
                (sx + dx * 10.0, sy, tz - 20.0),
                (dx, 0.0, 0.0),
                (0.0, 0.0, -1.0),
                (0.0, 1.0, 0.0),
            )


def _bc_y_end_hardware(
    fr: list[np.ndarray], sx: float, sgn: float, hy: float, tz: float
) -> None:
    for ey_sgn in (-1.0, 1.0):
        ey_p = ey_sgn * (hy + 12.0)
        append_chamfered_box(
            fr, (sx, ey_sgn * (hy + 21.8), tz - 10.0), (42.0, 3.6, 22.0), MAT_ALU_DARK, chamfer=0.7
        )
        append_chamfered_box(
            fr, (sx, ey_sgn * (hy - 6.0), tz + 4.0), (14.0, 6.0, 8.0), MAT_POLYMER_DARK, chamfer=0.6
        )
        append_chamfered_box(
            fr, (sx + sgn * 12.0, ey_p, tz + 4.0), (18.0, 18.0, 22.0), MAT_ALU_DARK, chamfer=0.8
        )
        append_cylinder_axis(
            fr,
            (sx + sgn * 10.0, ey_p, tz + 12.0),
            (sx + sgn * 22.5, ey_p, tz + 12.0),
            2.8,
            2.8,
            MAT_CHROME_ROD,
        )


def _bc_overhead_y_rails(fr: list[np.ndarray], lay: MachineLayout) -> None:
    hx, hy, tz = lay.half_x, lay.half_y, lay.top_z
    for sx in (-hx, hx):
        sgn = 1.0 if sx > 0 else -1.0
        sxb = sx + sgn * 16.0
        append_extrusion_2040(
            fr, (sx, -hy - 20.0, tz - 10.0), (sx, hy + 20.0, tz - 10.0), wide_dir=(1.0, 0.0, 0.0)
        )
        append_mgn12_rail(
            fr, (sx, -hy + 4.0, tz), (sx, hy - 4.0, tz), (0.0, 0.0, 1.0), mat=MAT_STAINLESS_RAIL
        )
        _bc_y_end_hardware(fr, sx, sgn, hy, tz)
        p_f, p_r = (sxb, -hy - 12.0, tz + 12.0), (sxb, hy + 12.0, tz + 12.0)
        append_gt2_pulley(fr, p_f, (1.0, 0.0, 0.0), radius=6.5, width=8.0, mat=MAT_ALU_CNC)
        append_gt2_pulley(fr, p_r, (1.0, 0.0, 0.0), radius=6.5, width=8.0, mat=MAT_ALU_CNC)
        append_timing_belt_loop(fr, p_f, 6.5, p_r, 6.5, (1.0, 0.0, 0.0), width=6.0)
        append_chamfered_box(
            fr, (sx, hy + 12.0, tz + 8.0), (14.0, 18.0, 16.0), MAT_ALU_CNC, chamfer=0.8
        )
    for sy in (-hy, hy):
        append_extrusion_2020(
            fr, (-hx + 20.0, sy, tz - 10.0), (hx - 20.0, sy, tz - 10.0), up_hint=(0.0, 0.0, 1.0)
        )
    append_cylinder_axis(
        fr,
        (-hx - 20.0, hy + 12.0, tz + 12.0),
        (hx + 20.0, hy + 12.0, tz + 12.0),
        3.2,
        3.2,
        MAT_CHROME_ROD,
    )
    append_chamfered_box(
        fr, (-hx - 21.0, hy + 12.0, tz + 8.0), (16.0, 28.0, 32.0), MAT_ALU_DARK, chamfer=1.0
    )
    append_nema17_motor(
        fr,
        (-hx - 29.0, hy + 12.0, tz + 12.0),
        (1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0),
        body_len=34.0,
        shaft_len=14.0,
        pulley_r=0.0,
    )


def _bc_gantry_bridge(lay: MachineLayout) -> np.ndarray:
    hx, tz = lay.half_x, lay.top_z
    gan: list[np.ndarray] = []
    for sx in (-hx, hx):
        for sy in (-18.0, 18.0):
            append_mgn12h_carriage(gan, (sx, sy, tz), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        append_chamfered_box(
            gan, (sx, 6.0, tz + 18.0), (26.0, 68.0, 22.0), MAT_ALU_DARK, chamfer=1.4
        )
    append_chamfered_box(
        gan,
        (0.0, _BC_BRIDGE_Y, tz + 16.0),
        ((hx + 10.0) * 2.0, 16.0, 32.0),
        MAT_ALU_DARK,
        chamfer=1.8,
    )
    append_box_mat(
        gan, (0.0, _BC_BRIDGE_Y + 8.3, tz + 16.0), (hx * 1.85, 1.0, 6.0), MAT_TEAL_ANODIZED
    )
    for zr in (tz + 7.0, tz + 25.0):
        append_mgn12_rail(
            gan, (-hx + 8.0, _BC_X_RAIL_Y, zr), (hx - 8.0, _BC_X_RAIL_Y, zr), (0.0, -1.0, 0.0)
        )
    screw_y = _BC_X_RAIL_Y - 5.0
    append_t8_leadscrew(gan, (-hx - 20.0, screw_y, tz + 16.0), (hx + 4.0, screw_y, tz + 16.0))
    # Rigid CNC motor stand-off bracket enclosing the plum coupler onto the left Y-bridge cheek.
    for dz in (-16.0, 16.0):
        append_chamfered_box(
            gan, (-hx - 23.5, screw_y, tz + 16.0 + dz), (22.0, 28.0, 4.0), MAT_ALU_DARK, chamfer=0.6
        )
    append_chamfered_box(
        gan, (-hx - 32.5, screw_y, tz + 16.0), (4.0, 42.0, 42.0), MAT_ALU_DARK, chamfer=0.8
    )
    append_plum_coupler(gan, (-hx - 20.5, screw_y, tz + 16.0), (1.0, 0.0, 0.0))
    append_nema17_motor(
        gan,
        (-hx - 34.0, screw_y, tz + 16.0),
        (1.0, 0.0, 0.0),
        (0.0, 0.0, 1.0),
        body_len=34.0,
        shaft_len=14.0,
        pulley_r=0.0,
    )
    return pack_parts(gan)


def _bc_z_saddle(zs: list[np.ndarray], dz_bridge: float, dz_top: float) -> None:
    dz_r0, dz_sc, dz_r1 = dz_bridge + 7.0, dz_bridge + 16.0, dz_bridge + 25.0
    plate_h = dz_top - 20.0
    append_chamfered_box(
        zs, (0.0, 12.0, 20.0 + plate_h * 0.5), (38.0, 6.0, plate_h), MAT_ALU_CNC, chamfer=1.2
    )
    append_chamfered_box(
        zs, (0.0, 14.0, dz_sc), (40.0, 6.0, 34.0), MAT_ALU_DARK, chamfer=1.0
    )
    # Two MGN12H X-carriages + flanged brass T8 nut visibly gripping X-rails & X-leadscrew.
    for dz_r in (dz_r0, dz_r1):
        append_mgn12h_carriage(zs, (0.0, _BC_X_RAIL_Y, dz_r), (1.0, 0.0, 0.0), (0.0, -1.0, 0.0))
    screw_y = _BC_X_RAIL_Y - 5.0
    append_cylinder_axis(
        zs, (-6.0, screw_y, dz_sc), (6.0, screw_y, dz_sc), 5.2, 5.2, MAT_BRASS, sides=20
    )
    append_cylinder_axis(
        zs, (-1.8, screw_y, dz_sc), (1.8, screw_y, dz_sc), 10.5, 10.5, MAT_BRASS, sides=24
    )
    append_mgn12_rail(zs, (0.0, 9.0, 24.0), (0.0, 9.0, dz_top - 4.0), (0.0, -1.0, 0.0))
    append_mgn12h_carriage(zs, (0.0, 9.0, 42.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0))
    append_t8_leadscrew(zs, (12.0, 4.0, 26.0), (12.0, 4.0, dz_top + 4.0), nut_pos=(12.0, 4.0, 42.0))
    append_chamfered_box(zs, (6.0, 9.0, dz_top + 3.0), (44.0, 26.0, 6.0), MAT_ALU_DARK, chamfer=1.0)
    append_plum_coupler(zs, (12.0, 4.0, dz_top + 14.0), (0.0, 0.0, 1.0))
    append_nema17_motor(
        zs,
        (12.0, 4.0, dz_top + 26.0),
        (0.0, 0.0, -1.0),
        (0.0, 1.0, 0.0),
        body_len=34.0,
        shaft_len=14.0,
        pulley_r=0.0,
    )


def _bc_fork_yoke(zs: list[np.ndarray]) -> None:
    # Compact B-axis harmonic-drive drum + proportional Ø36 mm pancake stepper actuator.
    append_cylinder_axis(
        zs, (0.0, 10.0, 20.0), (0.0, 26.0, 20.0), 12.5, 12.5, MAT_ALU_DARK, sides=28
    )
    append_cylinder_axis(
        zs, (0.0, 12.0, 20.0), (0.0, 15.0, 20.0), 13.2, 13.2, MAT_TEAL_ANODIZED, sides=28
    )
    append_pancake_stepper_36(zs, (0.0, 26.0, 20.0), (0.0, -1.0, 0.0), body_len=16.5)
    # Chamfered CNC clevis fork yoke gripping head's B-pivot bosses at (0, ±18, 0).
    append_chamfered_box(zs, (0.0, 0.0, 24.0), (24.0, 42.0, 9.0), MAT_ALU_CNC, chamfer=1.2)
    for sy in (-18.0, 18.0):
        sgn = 1.0 if sy > 0 else -1.0
        append_chamfered_box(zs, (0.0, sy, 8.0), (20.0, 7.0, 34.0), MAT_ALU_CNC, chamfer=1.2)
        append_cylinder_axis(
            zs, (0.0, sy + sgn * 3.0, 0.0), (0.0, sy + sgn * 5.8, 0.0), 8.2, 7.8, MAT_ALU_DARK
        )
        append_cylinder_axis(
            zs, (0.0, sy + sgn * 5.6, 0.0), (0.0, sy + sgn * 6.4, 0.0), 8.5, 8.5, MAT_TEAL_ANODIZED
        )
    append_cylinder_axis(
        zs, (0.0, -24.5, 0.0), (0.0, 24.5, 0.0), 5.5, 5.5, MAT_CHROME_ROD, sides=24
    )


def _bc_z_saddle_and_fork(lay: MachineLayout) -> np.ndarray:
    dz_bridge = lay.top_z - lay.z_nozzle - lay.pivot_arm
    dz_top = max(79.0, dz_bridge + 41.0)
    zs: list[np.ndarray] = []
    _bc_z_saddle(zs, dz_bridge, dz_top)
    _bc_fork_yoke(zs)
    return pack_parts(zs)


def build_head_table_bc_rig(
    lay: MachineLayout, nozzle_rz: tuple[tuple[float, float], ...]
) -> dict[str, np.ndarray]:
    """Build the industrial desktop 5-axis BC portal printer rig (7 float32 (N, 11) slots)."""
    fr: list[np.ndarray] = []
    _bc_bed_and_turret(fr, lay)
    _bc_portal_columns(fr, lay)
    _bc_overhead_y_rails(fr, lay)
    return {
        "frame": pack_parts(fr),
        "gantry": _bc_gantry_bridge(lay),
        "z_stage": _bc_z_saddle_and_fork(lay),
        "a_cradle": _empty_mesh(),
        "c_table": build_rotary_chuck_table(lay),
        "head": build_bc_swivel_toolhead(lay.noz_top, lay.pivot_arm),
        "nozzle": build_5axis_nozzle(nozzle_rz),
    }


__all__ = ["build_head_table_bc_rig", "build_i3_ac_rig"]
