"""Lit 3D 5-axis machine and conical nozzle overlay for OpenGLModelViewer.

Supports physically connected CoreXY-AC, i3-AC (moving Y bed), B-Tilting Head + C-Table,
and user-imported multi-body STEP / per-link STL assemblies with exact TCP alignment.
"""

from __future__ import annotations

import ctypes
import math
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import astuple, dataclass
from typing import Any

import numpy as np

from .machine_cad_assemblies import build_5axis_nozzle
from .opengl_machine_geometries import (
    MachineLayout,
    build_corexy_ac_parts,
    build_head_table_bc_parts,
    build_i3_ac_parts,
    build_robot_arm_rig,
    compute_machine_layout,
)

try:  # pragma: no cover - optional GL context
    from OpenGL import GL as gl
    from OpenGL.GL.shaders import compileProgram, compileShader

    _GL_OK = True
except Exception:  # pragma: no cover
    _GL_OK = False

_DEFAULT_NOZZLE_RZ: tuple[tuple[float, float], ...] = (
    (0.35, 0.0),
    (1.4, 2.2),
    (3.2, 5.8),
    (3.6, 8.2),
    (2.6, 8.6),
    (2.6, 13.0),
)
_STRIDE_BYTES = 11 * 4
_DEFAULT_METALLIC = 0.48
_DEFAULT_ROUGHNESS = 0.36
_CREASE_COS_THRESHOLD = 0.83
_RIG_CACHE_MAX = 12
_RIG_CACHE: OrderedDict[tuple[Any, ...], dict[str, tuple[np.ndarray, np.ndarray]]] = OrderedDict()
_DEFAULT_CAM_POS: tuple[float, float, float] = (260.0, -300.0, 240.0)
_ATTRIB_SPECS: tuple[tuple[str, int, int], ...] = (
    ("a_pos", 3, 0),
    ("a_norm", 3, 12),
    ("a_col", 3, 24),
    ("a_mat", 2, 36),
)
_UNIFORM_NAMES: tuple[str, ...] = (
    "u_mvp",
    "u_model",
    "u_cam_pos",
    "u_override_on",
    "u_override_rgb",
    "u_edge_pass",
    "u_depth_bias",
)


def _rot_axis(deg: float, i: int, j: int) -> np.ndarray:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    m = np.eye(4, dtype=np.float32)
    m[i, i], m[i, j], m[j, i], m[j, j] = c, -s, s, c
    return m


def _rot_x(deg: float) -> np.ndarray:
    return _rot_axis(deg, 1, 2)


def _rot_y(deg: float) -> np.ndarray:
    return _rot_axis(deg, 2, 0)


def _rot_z(deg: float) -> np.ndarray:
    return _rot_axis(deg, 0, 1)


def _translate(tx: float, ty: float, tz: float) -> np.ndarray:
    m = np.eye(4, dtype=np.float32)
    m[0, 3], m[1, 3], m[2, 3] = float(tx), float(ty), float(tz)
    return m


def _extract_nozzle_profile_rz(nozzle_profile: Any | None) -> tuple[tuple[float, float], ...]:
    pts = getattr(nozzle_profile, "outer_profile_rz_mm", None)
    if not pts or len(pts) < 2:
        return _DEFAULT_NOZZLE_RZ
    cleaned = tuple((max(0.0, float(r)), float(z)) for r, z in pts)
    z_min = min(z for _, z in cleaned)
    return tuple((r, z - z_min) for r, z in cleaned)


def _extract_machine_dims(
    machine_profile: Any | None,
) -> tuple[float | None, tuple[float, float, float] | None, bool]:
    """Extract (table_diameter_mm, (tx, ty, tz), has_slip_ring) from a MachineProfile."""
    if machine_profile is None:
        return None, None, False
    diameter: float | None = None
    for surf in getattr(machine_profile, "build_surfaces", ()) or ():
        val = getattr(surf, "diameter_mm", None)
        if val is not None and float(val) > 0.0:
            diameter = float(val)
            break
    jmap = getattr(machine_profile, "joint_map", None)
    jmap = jmap() if callable(jmap) else jmap
    if not isinstance(jmap, Mapping):
        return diameter, None, False
    c_joint = jmap.get("C")
    has_slip_ring = (
        c_joint is not None
        and getattr(c_joint, "soft_limit_min", None) is None
        and getattr(c_joint, "soft_limit_max", None) is None
    )
    travels: list[float] = []
    for axis in ("X", "Y", "Z"):
        joint = jmap.get(axis)
        if joint is None or getattr(joint, "soft_limit_max", None) is None:
            return diameter, None, has_slip_ring
        lo = getattr(joint, "soft_limit_min", None)
        span = float(joint.soft_limit_max) - (0.0 if lo is None else min(0.0, float(lo)))
        if span <= 0.0:
            return diameter, None, has_slip_ring
        travels.append(span)
    return diameter, (travels[0], travels[1], travels[2]), has_slip_ring


def _layout_cache_key(lay: MachineLayout) -> tuple[float, ...]:
    return tuple(round(float(v), 2) for v in astuple(lay))


def _normalize_part_array(data: np.ndarray) -> np.ndarray:
    """Normalize vertex arrays to contiguous float32 (N, 11), padding legacy (N, 9) rows."""
    if data.ndim != 2 or data.shape[0] == 0:
        return np.empty((0, 11), dtype=np.float32)
    if data.shape[1] >= 11:
        return np.ascontiguousarray(data[:, :11], dtype=np.float32)
    if data.shape[1] == 9:
        out = np.empty((data.shape[0], 11), dtype=np.float32)
        out[:, :9], out[:, 9], out[:, 10] = data, _DEFAULT_METALLIC, _DEFAULT_ROUGHNESS
        return out
    raise ValueError(f"Expected vertex array with 9 or >=11 columns, got {data.shape[1]}")


def _unique_vertex_ids(pts: np.ndarray) -> tuple[int, np.ndarray]:
    """Quantize vertices on a 0.005 mm grid and return (unique_count, inverse_ids)."""
    q = np.rint(pts * 200.0).astype(np.int64)
    if int(q.min()) >= -(1 << 20) and int(q.max()) < (1 << 20):
        off = 1 << 20
        keys = ((q[:, 0] + off) << 42) | ((q[:, 1] + off) << 21) | (q[:, 2] + off)
        uniques, inv = np.unique(keys, return_inverse=True)
        return int(uniques.shape[0]), inv
    qc = np.ascontiguousarray(q)
    qv = qc.view(np.dtype((np.void, qc.dtype.itemsize * 3))).ravel()
    uniques, inv = np.unique(qv, return_inverse=True)
    return int(uniques.shape[0]), inv


def _edge_sort_order(
    emin: np.ndarray, emax: np.ndarray, num_verts: int
) -> tuple[np.ndarray, np.ndarray]:
    """Return (sort_order, same_as_prev) for undirected edge key pairs."""
    if num_verts < (1 << 31):
        keys = (emin.astype(np.int64) << 32) | emax.astype(np.int64)
        order = np.argsort(keys, kind="quicksort")
        sk = keys[order]
        same = np.empty(sk.shape[0], dtype=bool)
        same[0], same[1:] = False, sk[1:] == sk[:-1]
        return order, same
    order = np.lexsort((emax, emin))
    smin, smax = emin[order], emax[order]
    same = np.empty(order.shape[0], dtype=bool)
    same[0], same[1:] = False, (smin[1:] == smin[:-1]) & (smax[1:] == smax[:-1])
    return order, same


def _extract_crease_edges(tri_data: np.ndarray) -> np.ndarray:
    """Extract sharp mechanical crease edges (dihedral > 34 deg) and boundary edges."""
    tri_count = tri_data.shape[0] // 3 if tri_data.ndim == 2 else 0
    if tri_count == 0:
        return np.empty((0, 3), dtype=np.float32)
    tris = tri_data[: tri_count * 3, 0:3].reshape((tri_count, 3, 3))
    normals = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    lens = np.linalg.norm(normals, axis=1, keepdims=True)
    valid_n = lens[:, 0] > 1e-12
    normals = normals / np.where(lens > 1e-12, lens, 1.0)
    num_v, inv = _unique_vertex_ids(tris.reshape((tri_count * 3, 3)))
    v_ids = inv.reshape((tri_count, 3))
    va = np.concatenate((v_ids[:, 0], v_ids[:, 1], v_ids[:, 2]))
    vb = np.concatenate((v_ids[:, 1], v_ids[:, 2], v_ids[:, 0]))
    non_deg = va != vb
    if not np.any(non_deg):
        return np.empty((0, 3), dtype=np.float32)
    p0 = np.concatenate((tris[:, 0], tris[:, 1], tris[:, 2]), axis=0)[non_deg]
    p1 = np.concatenate((tris[:, 1], tris[:, 2], tris[:, 0]), axis=0)[non_deg]
    fi = np.tile(np.arange(tri_count, dtype=np.int32), 3)[non_deg]
    emin, emax = np.minimum(va[non_deg], vb[non_deg]), np.maximum(va[non_deg], vb[non_deg])
    order, same = _edge_sort_order(emin, emax, num_v)
    starts = np.flatnonzero(~same)
    counts = np.diff(np.append(starts, order.shape[0]))
    ps = starts[counts == 2]
    fi0, fi1 = fi[order[ps]], fi[order[ps + 1]]
    dots = np.einsum("ij,ij->i", normals[fi0], normals[fi1])
    sharp_idx = ps[(dots < _CREASE_COS_THRESHOLD) & valid_n[fi0] & valid_n[fi1]]
    bs = starts[counts == 1]
    bd = p1[order[bs]] - p0[order[bs]]
    bnd_idx = bs[np.einsum("ij,ij->i", bd, bd) > 1e-6]
    keep_ord = order[np.concatenate((sharp_idx, bnd_idx))]
    if keep_ord.shape[0] == 0:
        return np.empty((0, 3), dtype=np.float32)
    out = np.empty((keep_ord.shape[0] * 2, 3), dtype=np.float32)
    out[0::2], out[1::2] = p0[keep_ord], p1[keep_ord]
    return out


@dataclass(slots=True)
class _MeshPart:
    data: np.ndarray
    edge_data: np.ndarray
    vbo: int = 0
    dirty: bool = True
    edge_vbo: int = 0
    edge_dirty: bool = True

    @property
    def count(self) -> int:
        return int(self.data.shape[0])

    @property
    def edge_count(self) -> int:
        return int(self.edge_data.shape[0])


def _build_or_fetch_rig(
    arch: str,
    table_r: float,
    pivot_z: float,
    part_h: float,
    pivot_arm: float,
    rz: tuple[tuple[float, float], ...],
    layout: MachineLayout,
    cache_key: tuple[Any, ...],
    robot_geom: Any = None,
) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    cached = _RIG_CACHE.get(cache_key)
    if cached is not None:
        _RIG_CACHE.move_to_end(cache_key)
        return cached
    if arch == "robotic_arm_6axis":
        raw = build_robot_arm_rig(layout, rz, geom=robot_geom)
    elif arch == "head_table_bc":
        raw = build_head_table_bc_parts(
            table_r, pivot_z, 0.0, 0.0, rz, pivot_arm, part_h=part_h, layout=layout
        )
    elif arch == "i3_ac":
        raw = build_i3_ac_parts(table_r, pivot_z, 0.0, 0.0, rz, part_h=part_h, layout=layout)
    else:
        raw = build_corexy_ac_parts(table_r, pivot_z, 0.0, 0.0, rz, part_h=part_h, layout=layout)
    cached = {}
    for slot, data in raw.items():
        norm = _normalize_part_array(data)
        edges = _extract_crease_edges(norm)
        norm.setflags(write=False)
        edges.setflags(write=False)
        cached[slot] = (norm, edges)
    _RIG_CACHE[cache_key] = cached
    while len(_RIG_CACHE) > _RIG_CACHE_MAX:
        _RIG_CACHE.popitem(last=False)
    return cached


class MachineOverlayRenderer:
    """Animates CoreXY-AC, i3-AC, Head-Table BC, or custom STEP/STL 5-axis machines."""

    def __init__(self) -> None:
        self.enabled: bool = False
        self.architecture: str = "corexy_ac"
        self._pivot_arm_mm: float = 42.0
        self._custom_meshes: dict[str, np.ndarray] = {}
        self._prog = 0
        self._locs: dict[str, int] = {}
        self._parts: dict[str, _MeshPart] = {}
        self._table_radius, self._pivot_z, self._part_h = 46.0, 0.0, 65.0
        self._table_diameter_mm: float | None = None
        self._travel_xyz_mm: tuple[float, float, float] | None = None
        self._has_slip_ring: bool = False
        self._last_rig_key: tuple[Any, ...] | None = None
        self._last_rz_key: tuple[tuple[float, float], ...] | None = None
        self._layout: MachineLayout = compute_machine_layout(
            self._table_radius, self._pivot_z, self._part_h, _DEFAULT_NOZZLE_RZ
        )
        self._tcp_part = np.zeros(3, dtype=np.float64)
        self._a_deg = self._c_deg = 0.0
        self._b_deg: float | None = None
        self._alert = False
        self._workpiece_xf = np.eye(4, dtype=np.float32)
        self._cradle_xf = np.eye(4, dtype=np.float32)
        self._z_stage_xf = np.eye(4, dtype=np.float32)
        self._x_carriage_xf = np.eye(4, dtype=np.float32)
        self._head_xf = np.eye(4, dtype=np.float32)
        self._nozzle_xf = np.eye(4, dtype=np.float32)
        self._gantry_xf = np.eye(4, dtype=np.float32)
        self._robot_geom: Any = None
        self._prev_robot_joints: dict[str, float] | None = None
        self._machine_profile: Any | None = None
        self._alert_rgb = np.array([0.85, 0.18, 0.13], dtype=np.float32)
        self._rebuild_geometry(None)

    @property
    def layout(self) -> MachineLayout:
        return self._layout

    @property
    def workpiece_matrix(self) -> np.ndarray:
        if not self.enabled or self.architecture == "robotic_arm_6axis":
            return np.eye(4, dtype=np.float32)
        return self._workpiece_xf

    @property
    def tcp_machine(self) -> tuple[float, float, float]:
        xf = self._nozzle_xf if self.architecture == "robotic_arm_6axis" else self._head_xf
        return (float(xf[0, 3]), float(xf[1, 3]), float(xf[2, 3]))

    def _robot_scene_box(self) -> tuple[float, float, float, float, float, float]:
        from .kinematics.robot_arm import extract_robot_geometry

        geom = self._robot_geom or extract_robot_geometry(self._machine_profile)
        reach = abs(geom.a1_mm) + geom.l2_mm + geom.d4_mm + geom.flange_len_mm + self._layout.noz_top
        bx, by, bz = float(geom.base_x_mm), float(geom.base_y_mm), float(geom.base_z_mm)
        bed_r = float(self._layout.chuck_r)
        min_x = min(bx - 175.0, -bed_r - 60.0)
        max_x = max(bed_r + 80.0, 220.0, bx + reach * 0.85)
        half_y = max(bed_r * 1.25, 210.0, abs(by) + 180.0)
        min_z = -154.0
        max_z = max(bz + geom.l2_mm + 0.35 * geom.d4_mm, self._part_h + 120.0)
        return min_x, max_x, by - half_y, by + half_y, min_z, max_z

    def scene_focus_center(self) -> tuple[float, float, float]:
        if self.architecture == "robotic_arm_6axis":
            x0, x1, y0, y1, z0, z1 = self._robot_scene_box()
            return (0.5 * (x0 + x1), 0.5 * (y0 + y1), 0.5 * (z0 + z1))
        lay = self._layout
        return (0.0, 0.0, 0.5 * (lay.stage_top_z + lay.top_z))

    def bounding_radius(self) -> float:
        """Return scene radius covering the machine enclosure so near/far planes never clip it."""
        if not self.enabled:
            return 0.0
        if self.architecture == "robotic_arm_6axis":
            x0, x1, y0, y1, z0, z1 = self._robot_scene_box()
            return float(0.5 * math.sqrt((x1 - x0) ** 2 + (y1 - y0) ** 2 + (z1 - z0) ** 2) + 40.0)
        lay = self._layout
        hz = 0.5 * (lay.top_z - lay.base_z)
        return float(math.sqrt(lay.half_x**2 + lay.half_y**2 + hz**2) + 20.0)

    def link_transform(self, slot: str) -> np.ndarray:
        noz_xf = self._nozzle_xf if self.architecture == "robotic_arm_6axis" else self._head_xf
        mapping = {
            "frame": np.eye(4, dtype=np.float32),
            "gantry": self._gantry_xf,
            "x_carriage": self._x_carriage_xf,
            "z_stage": self._z_stage_xf,
            "a_cradle": self._cradle_xf,
            "c_table": self._workpiece_xf,
            "head": self._head_xf,
            "nozzle": noz_xf,
        }
        return mapping.get(slot, np.eye(4, dtype=np.float32))

    def part_world_bounds(self, slot: str) -> tuple[np.ndarray, np.ndarray] | None:
        part = self._parts.get(slot)
        if part is None or part.count == 0:
            return None
        xf = self.link_transform(slot)
        pts = part.data[:, 0:3] @ xf[:3, :3].T + xf[:3, 3]
        return np.min(pts, axis=0), np.max(pts, axis=0)

    def configure_for_bounds(
        self,
        bounds: tuple[tuple[float, float, float], tuple[float, float, float]] | None,
        nozzle_profile: Any | None = None,
        *,
        architecture: str | None = None,
        pivot_arm_mm: float | None = None,
        custom_meshes: dict[str, np.ndarray] | None = None,
        machine_profile: Any | None = None,
        table_diameter_mm: float | None = None,
        travel_xyz_mm: tuple[float, float, float] | None = None,
    ) -> None:
        if architecture is not None:
            if architecture != self.architecture:
                self._prev_robot_joints = None
            self.architecture = architecture
        if pivot_arm_mm is not None:
            self._pivot_arm_mm = max(12.0, float(pivot_arm_mm))
        if custom_meshes is not None:
            self._custom_meshes = dict(custom_meshes)
            self._last_rig_key = None
        if machine_profile is not None:
            self._machine_profile = machine_profile
            pd, pt, sr = _extract_machine_dims(machine_profile)
            self._table_diameter_mm = pd if table_diameter_mm is None else table_diameter_mm
            self._travel_xyz_mm = pt if travel_xyz_mm is None else travel_xyz_mm
            self._has_slip_ring = sr
            if self.architecture == "robotic_arm_6axis":
                from .kinematics.robot_arm import extract_robot_geometry

                new_geom = extract_robot_geometry(machine_profile)
                if new_geom != self._robot_geom:
                    self._prev_robot_joints = None
                self._robot_geom = new_geom
        else:
            self._table_diameter_mm = (
                self._table_diameter_mm if table_diameter_mm is None else table_diameter_mm
            )
            self._travel_xyz_mm = self._travel_xyz_mm if travel_xyz_mm is None else travel_xyz_mm
        if bounds is not None:
            low, high = bounds
            span_xy = 0.5 * max(high[0] - low[0], high[1] - low[1])
            r_xy = max(abs(low[0]), abs(high[0]), abs(low[1]), abs(high[1]), span_xy, 28.0)
            r_bounds = max(36.0, min(80.0, r_xy * 0.72))
            if self._table_diameter_mm is not None and self._table_diameter_mm > 0.0:
                self._table_radius = max(r_bounds, 0.5 * self._table_diameter_mm)
            else:
                self._table_radius = r_bounds
            # Keep physical machine pivot Z independent of negative toolpath bounds.
            self._pivot_z = 0.0
            self._part_h = max(36.0, float(high[2]) - min(0.0, float(low[2])))
        self._rebuild_geometry(nozzle_profile)
        self.set_pose(tuple(self._tcp_part), self._a_deg, self._c_deg, alert=self._alert)

    def set_pose(
        self,
        tcp_part: tuple[float, float, float],
        a_deg: float,
        c_deg: float,
        *,
        b_deg: float | None = None,
        alert: bool = False,
    ) -> None:
        self._tcp_part = np.asarray(tcp_part, dtype=np.float64).reshape((3,))
        self._a_deg, self._c_deg, self._alert = float(a_deg), float(c_deg), bool(alert)
        self._b_deg = None if b_deg is None else float(b_deg)
        t_to, t_from = _translate(0.0, 0.0, self._pivot_z), _translate(0.0, 0.0, -self._pivot_z)
        p_hom = np.array([*self._tcp_part, 1.0], dtype=np.float32)
        if self.architecture == "robotic_arm_6axis":
            self._set_pose_robotic_arm()
        elif self.architecture == "head_table_bc":
            self._set_pose_head_table_bc(t_to, t_from, p_hom)
        elif self.architecture == "i3_ac":
            self._set_pose_i3_ac(t_to, t_from, p_hom)
        else:
            self._set_pose_corexy_ac(t_to, t_from, p_hom)

    def _set_pose_robotic_arm(self) -> None:
        from .kinematics.robot_arm import (
            extract_robot_geometry,
            robot_arm_fk_matrices,
            rpy_deg_to_up_axis,
            solve_robot_arm_pose,
        )

        if self._robot_geom is None:
            self._robot_geom = extract_robot_geometry(None)
        geom = self._robot_geom
        if self._b_deg is not None:
            up = rpy_deg_to_up_axis(self._a_deg, self._b_deg, self._c_deg)
            down = (float(-up[0]), float(-up[1]), float(-up[2]))
        else:
            tilt_r = math.radians(self._a_deg)
            az_r = math.radians(self._c_deg)
            # Align (tilt, azim) sliders to canonical AC downward axis:
            # down_wp = (-sin(A)*sin(C), -sin(A)*cos(C), -cos(A)).
            down = (
                -math.sin(tilt_r) * math.sin(az_r),
                -math.sin(tilt_r) * math.cos(az_r),
                -math.cos(tilt_r),
            )
        tip = (float(self._tcp_part[0]), float(self._tcp_part[1]), float(self._tcp_part[2]))
        eff_noz = float(self._layout.noz_top)
        joints, _sing, _oor = solve_robot_arm_pose(
            tip, down, geom, tool_length_mm=eff_noz, previous=self._prev_robot_joints
        )
        self._prev_robot_joints = dict(joints)
        fk = robot_arm_fk_matrices(joints, geom)
        self._workpiece_xf = fk["j1_link"].astype(np.float32)
        self._gantry_xf = fk["j2_link"].astype(np.float32)
        self._x_carriage_xf = fk["j3_link"].astype(np.float32)
        self._z_stage_xf = fk["j4_link"].astype(np.float32)
        self._cradle_xf = fk["j5_link"].astype(np.float32)
        self._head_xf = fk["tool_flange"].astype(np.float32)
        self._nozzle_xf = self._head_xf @ _translate(0.0, 0.0, -eff_noz)

    def _custom_z_is_workpiece(self) -> bool:
        jm = getattr(self._machine_profile, "joint_map", None)
        jm = jm() if callable(jm) else jm
        if isinstance(jm, Mapping) and "Z" in jm:
            return str(getattr(jm["Z"], "motion_side", "tool")).lower() == "workpiece"
        return False

    def _set_pose_corexy_ac(self, t_to: np.ndarray, t_from: np.ndarray, p_hom: np.ndarray) -> None:
        self._x_carriage_xf = np.eye(4, dtype=np.float32)
        rot_a = t_to @ _rot_x(self._a_deg) @ t_from
        rot_ac = t_to @ _rot_x(self._a_deg) @ _rot_z(self._c_deg) @ t_from
        p_rot = rot_ac @ p_hom
        if self._custom_meshes and not self._custom_z_is_workpiece():
            self._z_stage_xf = np.eye(4, dtype=np.float32)
            self._cradle_xf, self._workpiece_xf = rot_a, rot_ac
            self._head_xf = _translate(float(p_rot[0]), float(p_rot[1]), float(p_rot[2]))
            self._gantry_xf = _translate(
                0.0, float(p_rot[1]), float(p_rot[2]) - self._layout.z_nozzle
            )
            return
        lay = self._layout
        skirt_clearance = 20.0
        dz_min = (lay.base_z + skirt_clearance) - lay.stage_top_z
        dz_max = lay.z_nozzle - lay.stage_top_z
        dz = float(lay.z_nozzle) - float(p_rot[2])
        dz_clamped = max(dz_min, min(dz_max, dz))
        t_bed = _translate(0.0, 0.0, dz_clamped)
        self._z_stage_xf, self._cradle_xf, self._workpiece_xf = t_bed, t_bed @ rot_a, t_bed @ rot_ac
        head_z = float(p_rot[2]) + dz_clamped
        self._head_xf = _translate(float(p_rot[0]), float(p_rot[1]), head_z)
        self._gantry_xf = _translate(0.0, float(p_rot[1]), head_z - float(lay.z_nozzle))

    def _set_pose_i3_ac(self, t_to: np.ndarray, t_from: np.ndarray, p_hom: np.ndarray) -> None:
        self._x_carriage_xf = np.eye(4, dtype=np.float32)
        rot_a = t_to @ _rot_x(self._a_deg) @ t_from
        rot_ac = t_to @ _rot_x(self._a_deg) @ _rot_z(self._c_deg) @ t_from
        p_rot = rot_ac @ p_hom
        y_bed = _translate(0.0, -float(p_rot[1]), 0.0)
        self._z_stage_xf, self._cradle_xf, self._workpiece_xf = y_bed, y_bed @ rot_a, y_bed @ rot_ac
        self._head_xf = _translate(float(p_rot[0]), 0.0, float(p_rot[2]))
        self._gantry_xf = _translate(0.0, 0.0, float(p_rot[2]))

    def _set_pose_head_table_bc(
        self, t_to: np.ndarray, t_from: np.ndarray, p_hom: np.ndarray
    ) -> None:
        self._cradle_xf = np.eye(4, dtype=np.float32)
        # Smooth continuous C rotation (removed broken -90° jump at B=0°!).
        self._workpiece_xf = t_to @ _rot_z(self._c_deg) @ t_from
        p_rot = self._workpiece_xf @ p_hom
        rb = _rot_y(self._a_deg)
        pin = p_rot[:3] + (rb @ np.array([0.0, 0.0, self._layout.pivot_arm, 0.0], np.float32))[:3]
        self._head_xf = _translate(float(p_rot[0]), float(p_rot[1]), float(p_rot[2])) @ rb
        self._z_stage_xf = _translate(float(pin[0]), float(pin[1]), float(pin[2]))
        self._x_carriage_xf = _translate(float(pin[0]), float(pin[1]), 0.0)
        self._gantry_xf = _translate(0.0, float(pin[1]), 0.0)

    def _rebuild_geometry(self, nozzle_profile: Any | None) -> None:
        rz = _extract_nozzle_profile_rz(nozzle_profile)
        self._layout = compute_machine_layout(
            self._table_radius,
            self._pivot_z,
            self._part_h,
            rz,
            architecture=self.architecture,
            pivot_arm_mm=self._pivot_arm_mm,
            table_diameter_mm=self._table_diameter_mm,
            travel_xyz_mm=self._travel_xyz_mm,
            has_slip_ring=self._has_slip_ring,
        )
        geom_key = astuple(self._robot_geom) if self._robot_geom is not None else ()
        rig_key = (self.architecture, _layout_cache_key(self._layout), geom_key)
        rz_key = tuple((round(r, 3), round(z, 3)) for r, z in rz)
        can_swap = self._last_rig_key == rig_key and "nozzle" not in self._custom_meshes
        if can_swap and "nozzle" in self._parts:
            if self._last_rz_key != rz_key:
                self._set_part("nozzle", build_5axis_nozzle(rz))
                self._last_rz_key = rz_key
            return
        cached = _build_or_fetch_rig(
            self.architecture,
            self._table_radius,
            self._pivot_z,
            self._part_h,
            self._pivot_arm_mm,
            rz,
            self._layout,
            (*rig_key, rz_key),
            robot_geom=self._robot_geom,
        )
        empty_v = np.empty((0, 11), dtype=np.float32)
        empty_e = np.empty((0, 3), dtype=np.float32)
        for slot in tuple(self._parts.keys()):
            if slot not in cached:
                self._set_part_cached(slot, empty_v, empty_e)
        for slot, (norm, edges) in cached.items():
            self._set_part_cached(slot, norm, edges)
        if self._custom_meshes:
            self._set_part("z_stage", np.empty((0, 11), dtype=np.float32))
            for slot, data in self._custom_meshes.items():
                if data.size > 0:
                    self._set_part(slot, data)
        self._last_rig_key, self._last_rz_key = rig_key, rz_key

    def _set_part_cached(self, key: str, norm: np.ndarray, edge_data: np.ndarray) -> None:
        old = self._parts.get(key)
        self._parts[key] = _MeshPart(
            norm,
            edge_data,
            0 if old is None else old.vbo,
            True,
            0 if old is None else old.edge_vbo,
            True,
        )

    def _set_part(self, key: str, data: np.ndarray) -> None:
        norm = _normalize_part_array(data)
        self._set_part_cached(key, norm, _extract_crease_edges(norm))

    def init_gl(self) -> None:
        if not _GL_OK:
            return
        vs = compileShader(_MACH_VERT, gl.GL_VERTEX_SHADER)
        fs = compileShader(_MACH_FRAG, gl.GL_FRAGMENT_SHADER)
        self._prog = compileProgram(vs, fs)
        for name, _, _ in _ATTRIB_SPECS:
            self._locs[name] = gl.glGetAttribLocation(self._prog, name)
        for uname in _UNIFORM_NAMES:
            self._locs[uname] = gl.glGetUniformLocation(self._prog, uname)
        for part in self._parts.values():
            part.dirty = part.edge_dirty = True

    def _upload_mvp(self, scene_mvp: np.ndarray, model_mat: np.ndarray) -> None:
        mvp = np.ascontiguousarray(scene_mvp @ model_mat, dtype=np.float32)
        mdl = np.ascontiguousarray(model_mat, dtype=np.float32)
        gl.glUniformMatrix4fv(self._locs["u_mvp"], 1, True, mvp)
        gl.glUniformMatrix4fv(self._locs["u_model"], 1, True, mdl)

    def draw(
        self,
        scene_mvp: np.ndarray,
        cam_pos: tuple[float, float, float] | None = None,
        interactive_orbit: bool = False,
    ) -> int:
        if not self.enabled or not _GL_OK or self._prog == 0:
            return 0
        cam = np.asarray(_DEFAULT_CAM_POS if cam_pos is None else cam_pos, dtype=np.float32)
        noz_xf = self._nozzle_xf if self.architecture == "robotic_arm_6axis" else self._head_xf
        items = (
            ("frame", np.eye(4, dtype=np.float32), False),
            ("gantry", self._gantry_xf, False),
            ("x_carriage", self._x_carriage_xf, False),
            ("z_stage", self._z_stage_xf, False),
            ("a_cradle", self._cradle_xf, False),
            ("c_table", self._workpiece_xf, False),
            ("head", self._head_xf, False),
            ("nozzle", noz_xf, self._alert),
        )
        active = [(p, m, h) for k, m, h in items if (p := self._parts.get(k)) and p.count > 0]
        gl.glEnable(gl.GL_DEPTH_TEST)
        gl.glDepthFunc(gl.GL_LEQUAL)
        gl.glUseProgram(self._prog)
        gl.glUniform3fv(self._locs["u_cam_pos"], 1, cam)
        gl.glUniform3fv(self._locs["u_override_rgb"], 1, self._alert_rgb)
        gl.glUniform1i(self._locs["u_edge_pass"], 0)
        gl.glUniform1f(self._locs["u_depth_bias"], 0.0)
        gl.glEnable(gl.GL_POLYGON_OFFSET_FILL)
        gl.glPolygonOffset(1.0, 1.0)
        try:
            for part, model_mat, highlight in active:
                self._draw_part(part, scene_mvp, model_mat, highlight)
        finally:
            gl.glDisable(gl.GL_POLYGON_OFFSET_FILL)
        if not interactive_orbit:
            self._draw_edge_pass(active, scene_mvp)
        for attr, _, _ in _ATTRIB_SPECS:
            if (loc := self._locs.get(attr, -1)) >= 0:
                gl.glDisableVertexAttribArray(loc)
        gl.glBindBuffer(gl.GL_ARRAY_BUFFER, 0)
        gl.glUseProgram(0)
        return len(active)

    def _draw_part(
        self, part: _MeshPart, scene_mvp: np.ndarray, model_mat: np.ndarray, highlight: bool
    ) -> None:
        if part.vbo == 0:
            part.vbo, part.dirty = int(gl.glGenBuffers(1)), True
        gl.glBindBuffer(gl.GL_ARRAY_BUFFER, part.vbo)
        if part.dirty:
            gl.glBufferData(gl.GL_ARRAY_BUFFER, part.data.nbytes, part.data, gl.GL_STATIC_DRAW)
            part.dirty = False
        self._upload_mvp(scene_mvp, model_mat)
        gl.glUniform1i(self._locs["u_override_on"], 1 if highlight else 0)
        for attr, size, off in _ATTRIB_SPECS:
            if (loc := self._locs[attr]) >= 0:
                gl.glEnableVertexAttribArray(loc)
                gl.glVertexAttribPointer(
                    loc, size, gl.GL_FLOAT, False, _STRIDE_BYTES, ctypes.c_void_p(off)
                )
        gl.glDrawArrays(gl.GL_TRIANGLES, 0, part.count)

    def _draw_edge_pass(
        self, active: list[tuple[_MeshPart, np.ndarray, bool]], scene_mvp: np.ndarray
    ) -> None:
        pos_loc = self._locs.get("a_pos", -1)
        if pos_loc < 0 or not any(p.edge_count > 0 for p, _, _ in active):
            return
        for attr in ("a_norm", "a_col", "a_mat"):
            if (loc := self._locs.get(attr, -1)) >= 0:
                gl.glDisableVertexAttribArray(loc)
        was_blend = bool(gl.glIsEnabled(gl.GL_BLEND))
        gl.glUniform1i(self._locs["u_edge_pass"], 1)
        gl.glUniform1f(self._locs["u_depth_bias"], 0.0)
        gl.glUniform1i(self._locs["u_override_on"], 0)
        gl.glEnable(gl.GL_BLEND)
        gl.glBlendFuncSeparate(gl.GL_SRC_ALPHA, gl.GL_ONE_MINUS_SRC_ALPHA, gl.GL_ONE, gl.GL_ONE)
        gl.glLineWidth(1.0)
        gl.glDepthMask(False)
        gl.glEnableVertexAttribArray(pos_loc)
        try:
            for part, model_mat, _ in active:
                if part.edge_count == 0:
                    continue
                if part.edge_vbo == 0:
                    part.edge_vbo, part.edge_dirty = int(gl.glGenBuffers(1)), True
                gl.glBindBuffer(gl.GL_ARRAY_BUFFER, part.edge_vbo)
                if part.edge_dirty:
                    gl.glBufferData(
                        gl.GL_ARRAY_BUFFER, part.edge_data.nbytes, part.edge_data, gl.GL_STATIC_DRAW
                    )
                    part.edge_dirty = False
                self._upload_mvp(scene_mvp, model_mat)
                gl.glVertexAttribPointer(pos_loc, 3, gl.GL_FLOAT, False, 12, ctypes.c_void_p(0))
                gl.glDrawArrays(gl.GL_LINES, 0, part.edge_count)
        finally:
            gl.glDepthMask(True)
            gl.glBlendFunc(gl.GL_SRC_ALPHA, gl.GL_ONE_MINUS_SRC_ALPHA)
            if not was_blend:
                gl.glDisable(gl.GL_BLEND)

    def release_gl(self) -> None:
        if not _GL_OK:
            return
        valid = [buf for p in self._parts.values() for buf in (p.vbo, p.edge_vbo) if buf]
        if valid:
            gl.glDeleteBuffers(len(valid), valid)
        for p in self._parts.values():
            p.vbo = p.edge_vbo = 0


_MACH_VERT = """
#version 120
attribute vec3 a_pos, a_norm, a_col;
attribute vec2 a_mat;
uniform mat4 u_mvp, u_model;
uniform float u_depth_bias;
varying vec3 v_wpos, v_wnorm, v_col;
varying vec2 v_mat;
void main() {
    vec4 wpos = u_model * vec4(a_pos, 1.0);
    vec4 clip = u_mvp * vec4(a_pos, 1.0);
    clip.z -= u_depth_bias * clip.w;
    gl_Position = clip;
    v_wpos = wpos.xyz; v_wnorm = mat3(u_model) * a_norm; v_col = a_col; v_mat = a_mat;
}
"""

_MACH_FRAG = """
#version 120
uniform vec3 u_cam_pos, u_override_rgb;
uniform int u_override_on, u_edge_pass;
varying vec3 v_wpos, v_wnorm, v_col;
varying vec2 v_mat;
vec3 studio_light(vec3 N, vec3 V, vec3 L, vec3 lc, vec3 diff, vec3 f0, float sh, float sn) {
    float ndl = max(dot(N, L), 0.0);
    if (ndl <= 0.0) return vec3(0.0);
    vec3 hv = L + V; float hl = length(hv);
    vec3 H = hl > 1e-6 ? hv / hl : N;
    float ndh = max(dot(N, H), 0.0);
    float om = 1.0 - max(dot(H, V), 0.0); float om2 = om * om;
    vec3 fres = f0 + (vec3(1.0) - f0) * (om2 * om2 * om);
    return (diff + fres * (sn * (ndh > 0.0 ? pow(ndh, sh) : 0.0))) * lc * ndl;
}
void main() {
    if (u_edge_pass != 0) { gl_FragColor = vec4(0.04, 0.05, 0.07, 0.28); return; }
    float nl = length(v_wnorm); vec3 N = nl > 1e-6 ? v_wnorm / nl : vec3(0.0, 0.0, 1.0);
    vec3 vd = u_cam_pos - v_wpos; float vl = length(vd);
    vec3 V = vl > 1e-6 ? vd / vl : vec3(0.0, 0.0, 1.0);
    if (dot(N, V) < 0.0) N = -N;
    bool ov = (u_override_on != 0);
    vec3 base = ov ? u_override_rgb : v_col;
    float met = ov ? 0.25 : clamp(v_mat.x, 0.0, 1.0);
    float rgh = ov ? 0.35 : clamp(v_mat.y, 0.04, 1.0);
    vec3 amb = mix(vec3(0.42, 0.46, 0.52), vec3(0.96, 0.98, 1.0), 0.5 + 0.5 * N.z);
    vec3 col = amb * mix(base, base * 0.72 + vec3(0.08), met) * 0.40;
    vec3 diff = base * (1.0 - 0.62 * met);
    vec3 f0 = mix(vec3(0.045), base, met);
    float sh = mix(140.0, 10.0, rgh * rgh); float sn = (sh + 8.0) / 28.0;
    col += studio_light(N, V, normalize(vec3(0.48, -0.52, 0.71)), vec3(1.0, 0.99, 0.96) * 0.66, diff, f0, sh, sn);
    col += studio_light(N, V, normalize(vec3(-0.68, -0.28, 0.68)), vec3(0.88, 0.94, 1.0) * 0.42, diff, f0, sh, sn);
    col += studio_light(N, V, normalize(vec3(0.15, 0.82, 0.55)), vec3(0.95, 0.97, 1.0) * 0.30, diff, f0, sh, sn);
    gl_FragColor = vec4(min(vec3(1.0), col / (vec3(1.0) + 0.18 * col)), 1.0);
}
"""

__all__ = ["MachineOverlayRenderer"]
