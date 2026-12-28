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
    MAT_TEAL_ANODIZED,
    append_box_mat,
    append_chamfered_box,
    append_cylinder_axis,
    append_extrusion_2040,
    append_gt2_pulley,
    append_nema17_motor,
    append_plum_coupler,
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
    plate_bot = bz - 4.0
    plate_top = max(bz + 22.0, rod_z + 10.0)
    plate_h = plate_top - plate_bot
    plate_zc = 0.5 * (plate_bot + plate_top)
    for sy in (-y_ext - 4.0, y_ext + 4.0):
        append_chamfered_box(
            fr, (0.0, sy, plate_zc), (plate_w, 8.0, plate_h), MAT_ALU_BLACK, chamfer=2.0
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
    clamp_bot = belt_z - 3.0
    clamp_top = lay.stage_top_z - 3.5
    append_chamfered_box(
        zs,
        (0.0, 0.0, 0.5 * (clamp_bot + clamp_top)),
        (16.0, 18.0, max(12.0, clamp_top - clamp_bot)),
        MAT_TEAL_ANODIZED,
        chamfer=0.8,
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
        "x_carriage": _empty_mesh(),
        "z_stage": _i3_z_stage(lay, rod_x, rod_z, belt_z),
        "a_cradle": build_ac_u_cradle(lay),
        "c_table": build_rotary_chuck_table(lay),
        "head": _i3_head(lay, mount_z),
        "nozzle": build_5axis_nozzle(nozzle_rz),
    }


def build_head_table_bc_rig(
    lay: MachineLayout, nozzle_rz: tuple[tuple[float, float], ...]
) -> dict[str, np.ndarray]:
    """Delegate to the redesigned zero-clipping BC portal rig builder."""
    from .machine_rig_bc import build_head_table_bc_rig as _build_bc

    return _build_bc(lay, nozzle_rz)


__all__ = ["build_head_table_bc_rig", "build_i3_ac_rig"]
