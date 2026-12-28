"""Parametric 3D geometry facade for high-detail connected 5-axis desktop FDM printers.

Delegates the three physical machine architectures to vectorized CAD assembly builders:
- ``corexy_ac``: Voron Trident / Fractal 5 Pro 2020 T-slot enclosure & AC trunnion
- ``i3_ac``: Open5x / Prusa i3 portal, Y-moving AC trunnion sled & Z-moving X gantry
- ``head_table_bc``: Industrial 2040 portal, C rotary platter & B-tilting swivel head

Each builder returns a dict mapping the seven link slots
(``frame``, ``gantry``, ``z_stage``, ``a_cradle``, ``c_table``, ``head``, ``nozzle``)
to contiguous float32 ``(N, 11)`` PBR arrays ``[pos3, norm3, rgb3, metallic, roughness]``.
Legacy helpers ``append_box`` and ``append_revolved`` remain available with ``(N, 9)``
output for backward compatibility.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .machine_cad_primitives import append_revolved_profile
from .machine_rig_corexy import build_corexy_ac_rig
from .machine_rig_i3_bc import build_head_table_bc_rig, build_i3_ac_rig
from .machine_rig_robot_arm import build_robot_arm_rig

_CARRIAGE_Z = 54.0


@dataclass(frozen=True, slots=True)
class MachineLayout:
    chuck_r: float
    pivot_z: float
    arm_x: float
    swing_r: float
    stanchion_h: float
    stage_top_z: float
    base_z: float
    z_nozzle: float
    top_z: float
    half_x: float
    half_y: float
    noz_top: float
    head_h: float
    pivot_arm: float
    mount_z: float = 54.0
    travel_x: float = 300.0
    travel_y: float = 300.0
    travel_z: float = 280.0
    has_slip_ring: bool = False


def _compute_envelope(
    architecture: str,
    chuck_r: float,
    arm_x: float,
    pivot_z: float,
    part_h: float,
    stage_top_z: float,
    travel_xyz_mm: tuple[float, float, float] | None,
) -> tuple[float, float, float, float, float, float, float, float]:
    if travel_xyz_mm is not None:
        tx, ty, tz = (
            max(40.0, float(travel_xyz_mm[0])),
            max(40.0, float(travel_xyz_mm[1])),
            max(40.0, float(travel_xyz_mm[2])),
        )
        clear_h = max(float(part_h), chuck_r * 1.12, 0.48 * tz, 48.0)
        z_drop = max(18.0, min(260.0, 0.20 * tz))
        hx, hy = (
            max(100.0, arm_x + 70.0, 0.5 * tx + 36.0),
            max(100.0, chuck_r + 68.0, 0.5 * ty + 38.0),
        )
        i3_drop = max(50.0, z_drop)
    else:
        tx, ty, tz, z_drop, i3_drop = 300.0, 300.0, 280.0, 18.0, 50.0
        clear_h = max(float(part_h), chuck_r * 1.15, 62.0)
        hx, hy = max(112.0, arm_x + 70.0), max(112.0, chuck_r + 68.0)
    if architecture == "head_table_bc":
        base_z = pivot_z - 62.0
    else:
        base_z = stage_top_z - (i3_drop if architecture == "i3_ac" else z_drop)
    return tx, ty, tz, clear_h, hx, hy, base_z, pivot_z + clear_h + 16.0


def compute_machine_layout(
    table_r: float,
    pivot_z: float,
    part_h: float,
    nozzle_rz: tuple[tuple[float, float], ...],
    *,
    architecture: str = "corexy_ac",
    pivot_arm_mm: float = 42.0,
    table_diameter_mm: float | None = None,
    travel_xyz_mm: tuple[float, float, float] | None = None,
    has_slip_ring: bool = False,
) -> MachineLayout:
    noz_top = max((float(z) for _, z in nozzle_rz), default=12.5)
    mount_z, head_h = (
        max(54.0, noz_top + 41.5),
        max(max(54.0, noz_top + 41.5) + 24.0, noz_top + 66.0),
    )
    chuck_r = (
        max(20.0, min(500.0, 0.5 * float(table_diameter_mm)))
        if table_diameter_mm is not None
        else max(36.0, min(80.0, float(table_r)))
    )
    arm_x, swing_r = chuck_r + 16.0, math.hypot(chuck_r + 4.0, 28.0) + 6.0
    stanchion_h = swing_r + 22.0
    stage_top_z, pivot_arm = pivot_z - stanchion_h, max(noz_top + 22.0, float(pivot_arm_mm))
    tx, ty, tz, _, hx, hy, base_z, z_nozzle = _compute_envelope(
        architecture, chuck_r, arm_x, pivot_z, part_h, stage_top_z, travel_xyz_mm
    )
    if architecture == "head_table_bc":
        top_z = z_nozzle + pivot_arm + 38.0
    else:
        top_z = z_nozzle + (head_h if architecture == "i3_ac" else mount_z) + 18.0
    return MachineLayout(
        chuck_r,
        pivot_z,
        arm_x,
        swing_r,
        stanchion_h,
        stage_top_z,
        base_z,
        z_nozzle,
        top_z,
        hx,
        hy,
        noz_top,
        head_h,
        pivot_arm,
        mount_z,
        tx,
        ty,
        tz,
        bool(has_slip_ring),
    )


def append_box(
    out: list[np.ndarray],
    center: tuple[float, float, float],
    size: tuple[float, float, float],
    rgb: tuple[float, float, float],
) -> None:
    """Append a flat-shaded ``(36, 9)`` box for legacy callers."""
    cx, cy, cz = center
    hx, hy, hz = size[0] * 0.5, size[1] * 0.5, size[2] * 0.5
    p = [
        (cx + sx, cy + sy, cz + sz)
        for sz in (-hz, hz)
        for sy, sx in ((-hy, -hx), (-hy, hx), (hy, hx), (hy, -hx))
    ]
    faces = (
        ((0, 3, 2, 1), (0.0, 0.0, -1.0)),
        ((4, 5, 6, 7), (0.0, 0.0, 1.0)),
        ((0, 1, 5, 4), (0.0, -1.0, 0.0)),
        ((2, 3, 7, 6), (0.0, 1.0, 0.0)),
        ((0, 4, 7, 3), (-1.0, 0.0, 0.0)),
        ((1, 2, 6, 5), (1.0, 0.0, 0.0)),
    )
    rows = np.empty((36, 9), dtype=np.float32)
    for fi, (q, norm) in enumerate(faces):
        base = fi * 6
        for ti, vi in enumerate((q[0], q[1], q[2], q[0], q[2], q[3])):
            rows[base + ti, 0:3], rows[base + ti, 3:6], rows[base + ti, 6:9] = p[vi], norm, rgb
    out.append(rows)


def append_revolved(
    out: list[np.ndarray],
    profile_rz: tuple[tuple[float, float], ...],
    rgb: tuple[float, float, float],
    *,
    sides: int = 28,
    z_shift: float = 0.0,
) -> None:
    """Append a revolved ``(M, 9)`` solid for legacy callers."""
    tmp: list[np.ndarray] = []
    append_revolved_profile(
        tmp, profile_rz, (rgb[0], rgb[1], rgb[2], 0.0, 0.0), sides=sides, z_shift=z_shift
    )
    if tmp:
        out.append(np.ascontiguousarray(tmp[0][:, :9], dtype=np.float32))


def build_corexy_ac_parts(
    table_r: float,
    pivot_z: float,
    span: float,
    top_z: float,
    nozzle_rz: tuple[tuple[float, float], ...],
    *,
    part_h: float = 65.0,
    layout: MachineLayout | None = None,
) -> dict[str, np.ndarray]:
    """Voron Trident / Fractal 5 Pro 2020 T-slot enclosure with AC trunnion bed."""
    del span, top_z
    lay = layout or compute_machine_layout(
        table_r, pivot_z, part_h, nozzle_rz, architecture="corexy_ac"
    )
    return build_corexy_ac_rig(lay, nozzle_rz)


def build_i3_ac_parts(
    table_r: float,
    pivot_z: float,
    span: float,
    top_z: float,
    nozzle_rz: tuple[tuple[float, float], ...],
    *,
    part_h: float = 65.0,
    layout: MachineLayout | None = None,
) -> dict[str, np.ndarray]:
    """Open5x / Prusa i3 portal with Y-moving AC trunnion sled & Z-moving X gantry."""
    del span, top_z
    lay = layout or compute_machine_layout(
        table_r, pivot_z, part_h, nozzle_rz, architecture="i3_ac"
    )
    return build_i3_ac_rig(lay, nozzle_rz)


def build_head_table_bc_parts(
    table_r: float,
    pivot_z: float,
    span: float,
    top_z: float,
    nozzle_rz: tuple[tuple[float, float], ...],
    pivot_arm_mm: float = 42.0,
    *,
    part_h: float = 65.0,
    layout: MachineLayout | None = None,
) -> dict[str, np.ndarray]:
    """Industrial 2040 portal + C rotary platter + Z-slide clevis + B-tilting head."""
    del span, top_z
    lay = layout or compute_machine_layout(
        table_r, pivot_z, part_h, nozzle_rz, architecture="head_table_bc", pivot_arm_mm=pivot_arm_mm
    )
    return build_head_table_bc_rig(lay, nozzle_rz)


__all__ = [
    "MachineLayout",
    "append_box",
    "append_revolved",
    "build_corexy_ac_parts",
    "build_head_table_bc_parts",
    "build_i3_ac_parts",
    "build_robot_arm_rig",
    "compute_machine_layout",
]
