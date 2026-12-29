"""PrusaSlicer / Bambu Studio style GPU role-bucketed G-code viewer renderer.

Architecture faithfully ports PrusaSlicer's GCodeViewer design:
- Single-pass C++17 + OpenMP packing into role-bucketed static VBO + IBO (with pure-NumPy fallback)
- 3D elliptical volumetric filament beads with smooth normals and 3-point studio lighting
- Zero-rebuild GPU toggles per extrusion role and special move (travel/retract/prime/wipe/seam)
- Zero-rebuild GPU shader color-scheme switching (Line Type / Speed / Layer Height / Line Width / Flow / Filament)
- Zero-rebuild GPU layer-range and step-progress clipping (no scattered-dot LOD during orbit/zoom)
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from typing import Any

import numpy as np

from ._native_accel import native_build_prusaslicer_buffers
from .manufacturing.fff_physics import (
    DEFAULT_FILAMENT_DIAMETER_MM,
    filament_area_mm2 as _filament_area_mm2,
)
from .opengl_machine import MachineOverlayRenderer
from .gcode_preview import (
    DEFAULT_BEAD_WIDTH,
    DEFAULT_LAYER_HEIGHT,
    MOVE_CODES,
    MOVE_OPTION_COLORS,
    ROLE_CODES,
    ROLE_COLORS,
    ROLE_NAMES,
    TIMELINE_FLAG_HAS_SPATIAL_LENGTH,
    GCodePreview,
    PreviewSettings,
)

try:  # pragma: no cover - optional GL context in headless environments
    from OpenGL.GL import (
        GL_ARRAY_BUFFER, GL_BACK, GL_CULL_FACE, GL_ELEMENT_ARRAY_BUFFER, GL_FLOAT,
        GL_FRAGMENT_SHADER, GL_LINES, GL_STATIC_DRAW, GL_TRIANGLES, GL_UNSIGNED_INT,
        GL_VERTEX_SHADER, glBindBuffer, glBufferData, glCullFace, glDeleteBuffers,
        glDisable, glDisableVertexAttribArray, glDrawArrays, glDrawElements, glEnable,
        glEnableVertexAttribArray, glGenBuffers, glGetAttribLocation, glGetUniformLocation,
        glLineWidth, glUniform1f, glUniform1i, glUniform2f, glUniform3f, glUniform3fv,
        glUniform4f, glUniformMatrix4fv, glUseProgram, glVertexAttribPointer,
    )
    from OpenGL.GL.shaders import compileProgram, compileShader

    _GL_OK = True
except Exception:  # pragma: no cover
    _GL_OK = False

COLOR_SCHEME_KEYS: tuple[str, ...] = ("role", "speed", "height", "width", "flow", "filament")
COLOR_SCHEME_IDS: dict[str, int] = {k: i for i, k in enumerate(COLOR_SCHEME_KEYS)}
SECTION_CUT_KEYS: tuple[str, ...] = ("z_plane", "x_plane", "y_plane", "cyl_r", "cyl_theta", "sphere_rho", "layer_seq")
SECTION_CUT_IDS: dict[str, int] = {
    "layer_seq": 0, "x_plane": 1, "y_plane": 2, "cyl_r": 3, "cyl_theta": 4, "sphere_rho": 5, "z_plane": 6,
}
_FAST_ORBIT_INDEX_THRESHOLD = 4_800_000  # ~1.6M tris: switch to shaded continuous lines while dragging
SPECIAL_KEYS: tuple[str, ...] = ("travel", "retract", "prime", "wipe", "seam")
SPECIAL_COLORS: dict[str, tuple[float, float, float, float]] = {
    "travel": (*MOVE_OPTION_COLORS["travel"], 0.65),
    "retract": (*MOVE_OPTION_COLORS["retract"], 0.92),
    "prime": (*MOVE_OPTION_COLORS["prime"], 0.92),
    "wipe": (*MOVE_OPTION_COLORS["wipe"], 0.92),
    "seam": (0.97, 0.98, 1.00, 0.95),
}
_FILAMENT_COLOR = (0.110, 0.451, 0.514)  # 5AxisSclicer cerulean teal #1C7383
_VERT_STRIDE_BYTES = 13 * 4
_SPECIAL_STRIDE_BYTES = 6 * 4


@dataclass(frozen=True, slots=True)
class RoleStatRow:
    role_key: str
    role_index: int
    count: int
    length_mm: float
    time_s: float
    filament_mm: float
    filament_g: float


@dataclass(frozen=True, slots=True)
class SpecialStatRow:
    key: str
    count: int
    time_s: float


@dataclass(frozen=True, slots=True)
class SlicingPathStats:
    role_rows: tuple[RoleStatRow, ...]
    special_rows: tuple[SpecialStatRow, ...]
    total_time_s: float
    total_filament_m: float
    total_filament_g: float
    extrude_count: int
    layer_min: int
    layer_max: int
    scalar_ranges: dict[str, tuple[float, float]]
    bounds_min: tuple[float, float, float] = (0.0, 0.0, 0.0)
    bounds_max: tuple[float, float, float] = (1.0, 1.0, 1.0)


def _extract_from_timeline_arrays(ta: Any) -> dict[str, np.ndarray]:
    n = ta.count
    return _pack_dict(
        np.ascontiguousarray(ta.starts, dtype=np.float32),
        np.ascontiguousarray(ta.ends, dtype=np.float32),
        np.ascontiguousarray(ta.layers, dtype=np.int32),
        np.arange(n, dtype=np.int32),
        np.ascontiguousarray(ta.move_codes, dtype=np.uint8),
        np.ascontiguousarray(ta.role_codes, dtype=np.uint8),
        np.ascontiguousarray(ta.feedrates, dtype=np.float32),
        np.ascontiguousarray(ta.delta_es, dtype=np.float32),
        np.ascontiguousarray(ta.widths, dtype=np.float32),
        np.ascontiguousarray(ta.heights, dtype=np.float32),
        _axes_from_rotary(ta.rotary_ends, n),
        np.ascontiguousarray(((ta.flags & TIMELINE_FLAG_HAS_SPATIAL_LENGTH) != 0).astype(np.uint8)),
    )


def _extract_sequence_scalars(source: Any, n: int) -> tuple[np.ndarray, ...]:
    return (
        np.fromiter((s.layer for s in source), dtype=np.int32, count=n),
        np.fromiter((s.step_index for s in source), dtype=np.int32, count=n),
        np.fromiter((MOVE_CODES.get(s.move_type, 4) for s in source), dtype=np.uint8, count=n),
        np.fromiter((ROLE_CODES.get(s.extrusion_role, 0) for s in source), dtype=np.uint8, count=n),
        np.fromiter((float("nan") if s.feedrate is None else s.feedrate for s in source), dtype=np.float32, count=n),
        np.fromiter((s.delta_e for s in source), dtype=np.float32, count=n),
        np.fromiter((DEFAULT_BEAD_WIDTH if s.width is None else s.width for s in source), dtype=np.float32, count=n),
        np.fromiter((DEFAULT_LAYER_HEIGHT if s.height is None else s.height for s in source), dtype=np.float32, count=n),
    )


def _extract_from_sequence(source: Any) -> dict[str, np.ndarray]:
    n = len(source)
    if n == 0:
        return _empty_extracted()
    layers, steps, moves, roles, feeds, delta_es, widths, heights = _extract_sequence_scalars(source, n)
    return _pack_dict(
        np.asarray([s.start for s in source], dtype=np.float32).reshape((n, 3)),
        np.asarray([s.end for s in source], dtype=np.float32).reshape((n, 3)),
        layers, steps, moves, roles, feeds, delta_es, widths, heights,
        np.tile(np.array([0.0, 0.0, 1.0], dtype=np.float32), (n, 1)),
        np.fromiter((1 if s.has_spatial_length else 0 for s in source), dtype=np.uint8, count=n),
    )


def _extract_preview_arrays(preview: GCodePreview) -> dict[str, np.ndarray]:
    """Extract contiguous float32/int32/uint8 arrays from a GCodePreview once."""
    ta = preview.timeline_arrays
    if ta is not None and ta.count > 0:
        return _extract_from_timeline_arrays(ta)
    return _extract_from_sequence(preview.timeline if preview.timeline else preview.segments)


def _axes_from_rotary(rotary_ends: np.ndarray, n: int) -> np.ndarray:
    """Compute approximate 5-axis build-up vector from A/C rotary columns when present."""
    axes = np.zeros((n, 3), dtype=np.float32)
    axes[:, 2] = 1.0
    if rotary_ends.ndim == 2 and rotary_ends.shape[0] == n and rotary_ends.shape[1] >= 3:
        a_deg = rotary_ends[:, 0]
        c_deg = rotary_ends[:, 2]
        valid = np.isfinite(a_deg) & np.isfinite(c_deg) & (np.abs(a_deg) > 1.0e-3)
        if bool(np.any(valid)):
            a_rad = np.deg2rad(a_deg[valid])
            c_rad = np.deg2rad(c_deg[valid])
            axes[valid, 0] = (np.sin(a_rad) * np.sin(c_rad)).astype(np.float32)
            axes[valid, 1] = (-np.sin(a_rad) * np.cos(c_rad)).astype(np.float32)
            axes[valid, 2] = np.cos(a_rad).astype(np.float32)
    return axes


def _pack_dict(
    starts: np.ndarray, ends: np.ndarray, layers: np.ndarray, steps: np.ndarray,
    moves: np.ndarray, roles: np.ndarray, feeds: np.ndarray, delta_es: np.ndarray,
    widths: np.ndarray, heights: np.ndarray, axes: np.ndarray, spatial: np.ndarray,
) -> dict[str, np.ndarray]:
    return {
        "starts": starts, "ends": ends, "layers": layers, "steps": steps,
        "moves": moves, "roles": roles, "feeds": feeds, "delta_es": delta_es,
        "widths": widths, "heights": heights, "axes": axes, "spatial": spatial,
    }


def _empty_extracted() -> dict[str, np.ndarray]:
    return _pack_dict(
        np.empty((0, 3), dtype=np.float32), np.empty((0, 3), dtype=np.float32),
        np.empty((0,), dtype=np.int32), np.empty((0,), dtype=np.int32),
        np.empty((0,), dtype=np.uint8), np.empty((0,), dtype=np.uint8),
        np.empty((0,), dtype=np.float32), np.empty((0,), dtype=np.float32),
        np.empty((0,), dtype=np.float32), np.empty((0,), dtype=np.float32),
        np.empty((0, 3), dtype=np.float32), np.empty((0,), dtype=np.uint8),
    )


def _resolve_material_props(
    material: Any | None, diam_mm: float | None, dens_g_cm3: float | None
) -> tuple[float, float]:
    def _pos(val: Any) -> float | None:
        return float(val) if not isinstance(val, bool) and isinstance(val, (int, float)) and np.isfinite(val) and val > 0.0 else None
    diam = _pos(diam_mm) or (_pos(getattr(material, "filament_diameter_mm", None)) if material is not None else None) or DEFAULT_FILAMENT_DIAMETER_MM
    dens = _pos(dens_g_cm3) or (_pos(getattr(material, "density_g_cm3", None)) if material is not None else None) or 1.24
    return diam, dens


def _fill_fallback_lines(
    arrs: dict[str, np.ndarray], ordered: np.ndarray, num_roles: int,
    *, filament_diameter_mm: float = DEFAULT_FILAMENT_DIAMETER_MM, filament_density_g_cm3: float = 1.24,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    m = int(ordered.size)
    line_verts = np.zeros((2 * m, 13), dtype=np.float32)
    line_ranges = np.zeros((num_roles, 2), dtype=np.int32)
    role_counts = np.zeros(num_roles, dtype=np.int64)
    role_len = np.zeros(num_roles, dtype=np.float64)
    role_time = np.zeros(num_roles, dtype=np.float64)
    role_fil_mm = np.zeros(num_roles, dtype=np.float64)
    role_fil_g = np.zeros(num_roles, dtype=np.float64)
    if m == 0:
        return line_verts, line_ranges, role_counts, role_len, role_time, role_fil_mm, role_fil_g
    s0, e0 = arrs["starts"][ordered], arrs["ends"][ordered]
    r0 = np.minimum(num_roles - 1, arrs["roles"][ordered])
    spd = np.where(np.isfinite(arrs["feeds"][ordered]) & (arrs["feeds"][ordered] > 1.0), arrs["feeds"][ordered] / 60.0, 30.0)
    w0 = np.where(np.isfinite(arrs["widths"][ordered]) & (arrs["widths"][ordered] > 0.02), arrs["widths"][ordered], 0.4)
    h0 = np.where(np.isfinite(arrs["heights"][ordered]) & (arrs["heights"][ordered] > 0.01), arrs["heights"][ordered], 0.2)
    seg_len = np.linalg.norm(e0 - s0, axis=1)
    dt = seg_len / np.maximum(0.5, spd)
    vol = w0 * h0 * seg_len
    flow = np.divide(vol, dt, out=np.zeros_like(vol), where=dt > 1e-7)
    for offset, pts in ((0, s0), (1, e0)):
        line_verts[offset::2, 0:3] = pts
        line_verts[offset::2, 5] = 1.0
        line_verts[offset::2, 6:13] = np.column_stack((r0, spd, w0, h0, flow, arrs["layers"][ordered], arrs["steps"][ordered]))
    cursor = 0
    fil_area = _filament_area_mm2(filament_diameter_mm)
    density_g_mm3 = filament_density_g_cm3 * 1.0e-3
    for r in range(num_roles):
        rmask = r0 == r
        cnt = int(np.sum(rmask))
        line_ranges[r] = (cursor * 2, cnt * 2)
        role_counts[r] = cnt
        role_len[r] = float(np.sum(seg_len[rmask]))
        role_time[r] = float(np.sum(dt[rmask]))
        fmm = float(np.sum(vol[rmask])) / fil_area
        role_fil_mm[r] = fmm
        role_fil_g[r] = fmm * fil_area * density_g_mm3
        cursor += cnt
    return line_verts, line_ranges, role_counts, role_len, role_time, role_fil_mm, role_fil_g


def _build_python_fallback(
    arrs: dict[str, np.ndarray], *, filament_diameter_mm: float = DEFAULT_FILAMENT_DIAMETER_MM, filament_density_g_cm3: float = 1.24
) -> dict[str, Any]:
    """Minimal pure-NumPy fallback when native extension is unavailable."""
    num_roles = len(ROLE_NAMES)
    idx = np.flatnonzero((arrs["moves"] == 5) & (arrs["spatial"] != 0))
    ordered = idx[np.argsort(arrs["roles"][idx], kind="stable")] if idx.size else np.empty(0, dtype=np.int64)
    lv, lr, rc, rl, rt, rfm, rfg = _fill_fallback_lines(
        arrs, ordered, num_roles, filament_diameter_mm=filament_diameter_mm, filament_density_g_cm3=filament_density_g_cm3
    )
    empty6 = np.empty((0, 6), dtype=np.float32)
    return {
        "solid_verts": np.empty((0, 13), dtype=np.float32),
        "solid_indices": np.empty((0,), dtype=np.uint32),
        "solid_role_ranges": np.zeros((num_roles, 2), dtype=np.int32),
        "orbit_solid_verts": np.empty((0, 13), dtype=np.float32),
        "orbit_solid_indices": np.empty((0,), dtype=np.uint32),
        "orbit_solid_role_ranges": np.zeros((num_roles, 2), dtype=np.int32),
        "line_verts": lv, "line_role_ranges": lr,
        "travel_verts": empty6, "retract_verts": empty6, "prime_verts": empty6,
        "wipe_verts": empty6, "seam_verts": empty6,
        "role_counts": rc, "role_length_mm": rl, "role_time_s": rt,
        "role_filament_mm": rfm, "role_filament_g": rfg,
        "special_counts": np.zeros(5, dtype=np.int64),
        "special_time_s": np.zeros(5, dtype=np.float64),
        "scalar_ranges": np.array([[0.0, 60.0], [0.1, 0.3], [0.2, 0.6], [0.0, 15.0]], dtype=np.float32),
        "sides": 0, "extrude_count": int(idx.size),
    }


def _stats_from_packed(packed: dict[str, Any], preview: GCodePreview) -> SlicingPathStats:
    rc = packed["role_counts"]
    rl = packed["role_length_mm"]
    rt = packed["role_time_s"]
    rfm = packed["role_filament_mm"]
    rfg = packed["role_filament_g"]
    role_rows = tuple(
        RoleStatRow(
            ROLE_NAMES[r], r, int(rc[r]), float(rl[r]), float(rt[r]), float(rfm[r]), float(rfg[r])
        )
        for r in range(len(ROLE_NAMES))
        if int(rc[r]) > 0
    )
    sc = packed["special_counts"]
    st = packed["special_time_s"]
    special_rows = tuple(
        SpecialStatRow(SPECIAL_KEYS[i], int(sc[i]), float(st[i]))
        for i in range(len(SPECIAL_KEYS))
    )
    total_time = float(np.sum(rt)) + float(np.sum(st))
    total_fil_m = float(np.sum(rfm)) * 1.0e-3
    total_fil_g = float(np.sum(rfg))
    sr = packed["scalar_ranges"]
    ranges = {
        "speed": (float(sr[0, 0]), float(sr[0, 1])),
        "height": (float(sr[1, 0]), float(sr[1, 1])),
        "width": (float(sr[2, 0]), float(sr[2, 1])),
        "flow": (float(sr[3, 0]), float(sr[3, 1])),
    }
    bounds = preview.bounds
    bmin = tuple(float(v) for v in bounds[0]) if bounds is not None else (0.0, 0.0, 0.0)
    bmax = tuple(float(v) for v in bounds[1]) if bounds is not None else (1.0, 1.0, 1.0)
    return SlicingPathStats(
        role_rows=role_rows,
        special_rows=special_rows,
        total_time_s=total_time,
        total_filament_m=total_fil_m,
        total_filament_g=total_fil_g,
        extrude_count=int(packed["extrude_count"]),
        layer_min=int(preview.layer_min),
        layer_max=int(preview.layer_max),
        scalar_ranges=ranges,
        bounds_min=(bmin[0], bmin[1], bmin[2]),
        bounds_max=(bmax[0], bmax[1], bmax[2]),
    )


class PrusaSlicerGpuRenderer:
    """Owns PrusaSlicer-style GPU VBOs/IBOs and lit shaders inside OpenGLModelViewer."""

    def __init__(self) -> None:
        self._bead_prog = 0
        self._special_prog = 0
        self._bead_locs: dict[str, int] = {}
        self._special_locs: dict[str, int] = {}
        self._solid_vbo = 0
        self._solid_ibo = 0
        self._orbit_solid_vbo = 0
        self._orbit_solid_ibo = 0
        self._line_vbo = 0
        self._filament_color_arr = np.asarray(_FILAMENT_COLOR, dtype=np.float32)
        self._special_vbos: dict[str, int] = {k: 0 for k in SPECIAL_KEYS}
        self._special_counts: dict[str, int] = {k: 0 for k in SPECIAL_KEYS}
        self._packed: dict[str, Any] | None = None
        self._dirty = False
        self._nbytes = 0
        self.stats: SlicingPathStats | None = None
        self.color_scheme: str = "role"
        self.section_cut_mode: str = "z_plane"
        self.section_cut_fraction: float = 1.0
        self.global_step_cap: int | None = None
        self.special_visible: dict[str, bool] = {"travel": False, "retract": False, "prime": False, "wipe": False, "seam": False}
        self.palette_array = np.asarray(
            [ROLE_COLORS[name] for name in ROLE_NAMES], dtype=np.float32
        )
        self.machine = MachineOverlayRenderer()

    def workpiece_matrix(self) -> np.ndarray:
        return self.machine.workpiece_matrix

    @property
    def has_data(self) -> bool:
        return self._packed is not None

    @property
    def has_solid_mesh(self) -> bool:
        return self._packed is not None and int(self._packed["solid_indices"].size) > 0

    @property
    def nbytes(self) -> int:
        return self._nbytes

    def clear(self) -> None:
        self._packed = None
        self.stats = None
        self._dirty = False
        self._nbytes = 0
        self.global_step_cap = None
        for k in SPECIAL_KEYS:
            self._special_counts[k] = 0

    @property
    def has_orbit_solid(self) -> bool:
        if self._packed is None:
            return False
        arr = self._packed.get("orbit_solid_indices")
        return arr is not None and int(arr.size) > 0

    def load_or_share(
        self, preview: GCodePreview, shared_prusa: PrusaSlicerGpuRenderer | None = None
    ) -> SlicingPathStats | None:
        return self.load_shared(shared_prusa) if shared_prusa is not None else self.load_preview(preview)

    def load_shared(self, source: PrusaSlicerGpuRenderer) -> SlicingPathStats | None:
        """Share already-packed read-only C++ buffers without repacking or duplicating RAM."""
        self._packed = source._packed
        self.stats = source.stats
        self._nbytes = source._nbytes
        self.global_step_cap = None
        self._dirty = self._packed is not None
        return self.stats

    def load_preview(
        self, preview: GCodePreview, *, material: Any | None = None,
        filament_diameter_mm: float | None = None, filament_density_g_cm3: float | None = None,
    ) -> SlicingPathStats:
        diam, dens = _resolve_material_props(material, filament_diameter_mm, filament_density_g_cm3)
        arrs = _extract_preview_arrays(preview)
        packed = native_build_prusaslicer_buffers(
            arrs["starts"], arrs["ends"], arrs["layers"], arrs["steps"],
            arrs["moves"], arrs["roles"], arrs["feeds"], arrs["delta_es"],
            arrs["widths"], arrs["heights"], arrs["axes"], arrs["spatial"],
            requested_sides=6,
        )
        if packed is None:
            packed = _build_python_fallback(arrs, filament_diameter_mm=diam, filament_density_g_cm3=dens)
        else:
            len_scale, mass_scale = (DEFAULT_FILAMENT_DIAMETER_MM / diam) ** 2, dens / 1.24
            if abs(len_scale - 1.0) > 1.0e-9:
                packed["role_filament_mm"] = np.asarray(packed["role_filament_mm"], dtype=np.float64) * len_scale
            if abs(mass_scale - 1.0) > 1.0e-9:
                packed["role_filament_g"] = np.asarray(packed["role_filament_g"], dtype=np.float64) * mass_scale
        self._packed = packed
        self.global_step_cap = None
        self._dirty = True
        orbit_v = packed.get("orbit_solid_verts")
        orbit_i = packed.get("orbit_solid_indices")
        extra_bytes = (
            (0 if orbit_v is None else int(orbit_v.nbytes))
            + (0 if orbit_i is None else int(orbit_i.nbytes))
        )
        self._nbytes = int(
            packed["solid_verts"].nbytes
            + packed["solid_indices"].nbytes
            + packed["line_verts"].nbytes
            + extra_bytes
            + sum(packed[f"{k}_verts"].nbytes for k in SPECIAL_KEYS)
        )
        self.stats = _stats_from_packed(packed, preview)
        return self.stats

    def init_gl(self) -> None:
        if not _GL_OK:
            return
        self._bead_prog = compileProgram(
            compileShader(_BEAD_VERT_SHADER, GL_VERTEX_SHADER),
            compileShader(_BEAD_FRAG_SHADER, GL_FRAGMENT_SHADER),
        )
        self._bead_locs = {
            name: glGetAttribLocation(self._bead_prog, name)
            for name in ("a_pos", "a_norm", "a_meta", "a_extra")
        }
        for uname in (
            "u_mvp", "u_depth_bias", "u_color_mode", "u_lit", "u_scalar_range",
            "u_layer_min", "u_layer_max", "u_step_max", "u_palette", "u_filament_color",
            "u_cut_mode", "u_cut_val", "u_cut_center",
        ):
            self._bead_locs[uname] = glGetUniformLocation(self._bead_prog, uname)

        self._special_prog = compileProgram(
            compileShader(_SPECIAL_VERT_SHADER, GL_VERTEX_SHADER),
            compileShader(_SPECIAL_FRAG_SHADER, GL_FRAGMENT_SHADER),
        )
        self._special_locs = {
            "a_pos": glGetAttribLocation(self._special_prog, "a_pos"),
            "a_info": glGetAttribLocation(self._special_prog, "a_info"),
            "u_mvp": glGetUniformLocation(self._special_prog, "u_mvp"),
            "u_depth_bias": glGetUniformLocation(self._special_prog, "u_depth_bias"),
            "u_layer_min": glGetUniformLocation(self._special_prog, "u_layer_min"),
            "u_layer_max": glGetUniformLocation(self._special_prog, "u_layer_max"),
            "u_step_max": glGetUniformLocation(self._special_prog, "u_step_max"),
            "u_color": glGetUniformLocation(self._special_prog, "u_color"),
            "u_cut_mode": glGetUniformLocation(self._special_prog, "u_cut_mode"),
            "u_cut_val": glGetUniformLocation(self._special_prog, "u_cut_val"),
            "u_cut_center": glGetUniformLocation(self._special_prog, "u_cut_center"),
        }
        if self._packed is not None:
            self._dirty = True
        self.machine.init_gl()

    def _upload_if_dirty(self) -> None:
        if not self._dirty or self._packed is None or not _GL_OK:
            return
        p = self._packed
        self._solid_vbo = self._upload_array(self._solid_vbo, GL_ARRAY_BUFFER, p["solid_verts"])
        self._solid_ibo = self._upload_array(self._solid_ibo, GL_ELEMENT_ARRAY_BUFFER, p["solid_indices"])
        ov = p.get("orbit_solid_verts")
        oi = p.get("orbit_solid_indices")
        if ov is not None and oi is not None and ov.size > 0 and oi.size > 0:
            self._orbit_solid_vbo = self._upload_array(self._orbit_solid_vbo, GL_ARRAY_BUFFER, ov)
            self._orbit_solid_ibo = self._upload_array(self._orbit_solid_ibo, GL_ELEMENT_ARRAY_BUFFER, oi)
        self._line_vbo = self._upload_array(self._line_vbo, GL_ARRAY_BUFFER, p["line_verts"])
        for k in SPECIAL_KEYS:
            arr = p[f"{k}_verts"]
            self._special_vbos[k] = self._upload_array(self._special_vbos[k], GL_ARRAY_BUFFER, arr)
            self._special_counts[k] = int(arr.shape[0])
        self._dirty = False

    @staticmethod
    def _upload_array(handle: int, target: int, arr: np.ndarray) -> int:
        if arr.size == 0:
            return handle
        if handle == 0:
            handle = int(glGenBuffers(1))
        glBindBuffer(target, handle)
        glBufferData(target, arr.nbytes, arr, GL_STATIC_DRAW)
        glBindBuffer(target, 0)
        return handle

    def _section_cut_uniforms(self) -> tuple[int, float, tuple[float, float, float]]:
        mode_id = SECTION_CUT_IDS.get(self.section_cut_mode, 0)
        frac = max(0.0, min(1.0, float(self.section_cut_fraction)))
        if mode_id == 0 or self.stats is None or frac >= 0.9999:
            return 0, 1.0e9, (0.0, 0.0, 0.0)
        bmin, bmax = self.stats.bounds_min, self.stats.bounds_max
        cx = 0.5 * (bmin[0] + bmax[0])
        cy = 0.5 * (bmin[1] + bmax[1])
        cz = 0.5 * (bmin[2] + bmax[2])
        if mode_id == 1:
            val = bmin[0] + frac * max(1e-3, bmax[0] - bmin[0])
        elif mode_id == 2:
            val = bmin[1] + frac * max(1e-3, bmax[1] - bmin[1])
        elif mode_id == 3:
            r_max = float(np.hypot(0.5 * (bmax[0] - bmin[0]), 0.5 * (bmax[1] - bmin[1]))) + 0.5
            val = frac * max(1e-3, r_max)
        elif mode_id == 4:
            val = frac * 360.0
        elif mode_id == 6:
            val = bmin[2] + frac * max(1e-3, bmax[2] - bmin[2])
        else:
            rho_max = float(np.linalg.norm(np.array(bmax) - np.array((cx, cy, cz)))) + 0.5
            val = frac * max(1e-3, rho_max)
        return mode_id, float(val), (cx, cy, cz)

    def draw(
        self,
        mvp_row_major: np.ndarray,
        settings: PreviewSettings,
        *,
        solid_mode: bool,
        current_global_step: int | None,
        line_scale: float,
        interactive_orbit: bool = False,
    ) -> int:
        """Render visible extrusion buckets and enabled special-move overlays."""
        if not _GL_OK or self._packed is None or self._bead_prog == 0:
            return 0
        self._upload_if_dirty()
        mvp = np.ascontiguousarray(mvp_row_major, dtype=np.float32)
        lmin = float(min(settings.layer_min, settings.layer_max))
        lmax = float(max(settings.layer_min, settings.layer_max))
        smax = (
            1.0e12
            if settings.show_upcoming or current_global_step is None
            else float(current_global_step)
        )
        fast_orbit_line = (
            interactive_orbit
            and not self.has_orbit_solid
            and int(self._packed["solid_indices"].size) > _FAST_ORBIT_INDEX_THRESHOLD
        )
        use_lod1 = solid_mode and interactive_orbit and self._orbit_solid_vbo != 0 and self.has_orbit_solid
        draws = 0
        if settings.show_extrusion:
            draws += self._draw_extrusion(
                mvp, settings, solid_mode and not fast_orbit_line, lmin, lmax, smax, line_scale,
                use_lod1=use_lod1,
            )
        draws += self._draw_specials(mvp, settings, lmin, lmax, smax, line_scale)
        glUseProgram(0)
        return draws

    def _bind_bead_program(
        self, mvp: np.ndarray, vbo: int, use_solid: bool, lmin: float, lmax: float, smax: float
    ) -> None:
        locs = self._bead_locs
        cut_mode, cut_val, cut_center = self._section_cut_uniforms()
        glUseProgram(self._bead_prog)
        glUniformMatrix4fv(locs["u_mvp"], 1, True, mvp)
        bead_bias = 0.0 if (use_solid or self.machine.enabled) else 0.00005
        glUniform1f(locs["u_depth_bias"], bead_bias)
        glUniform1i(locs["u_color_mode"], COLOR_SCHEME_IDS.get(self.color_scheme, 0))
        glUniform1i(locs["u_lit"], 1 if use_solid else 0)
        sr = self.stats.scalar_ranges.get(self.color_scheme, (0.0, 1.0)) if self.stats else (0.0, 1.0)
        glUniform2f(locs["u_scalar_range"], float(sr[0]), float(sr[1]))
        glUniform1f(locs["u_layer_min"], lmin)
        glUniform1f(locs["u_layer_max"], lmax)
        glUniform1f(locs["u_step_max"], smax)
        glUniform1i(locs["u_cut_mode"], cut_mode)
        glUniform1f(locs["u_cut_val"], cut_val)
        glUniform3f(locs["u_cut_center"], *cut_center)
        glUniform3fv(locs["u_palette"], len(ROLE_NAMES), self.palette_array)
        glUniform3fv(locs["u_filament_color"], 1, self._filament_color_arr)
        glBindBuffer(GL_ARRAY_BUFFER, vbo)
        for attr, comps, off in (("a_pos", 3, 0), ("a_norm", 3, 12), ("a_meta", 4, 24), ("a_extra", 3, 40)):
            loc = locs[attr]
            if loc >= 0:
                glEnableVertexAttribArray(loc)
                glVertexAttribPointer(loc, comps, GL_FLOAT, False, _VERT_STRIDE_BYTES, ctypes.c_void_p(off))

    def _unbind_attribs(self, locs: dict[str, int], names: tuple[str, ...]) -> None:
        for attr in names:
            loc = locs.get(attr, -1)
            if loc >= 0:
                glDisableVertexAttribArray(loc)

    def _shell_only_orbit(self, settings: PreviewSettings, lmax: float) -> bool:
        """During uncut rapid orbit, skip occluded internal infill when outer shell covers the part."""
        if self.stats is None or not settings.show_upcoming or lmax < self.stats.layer_max:
            return False
        if SECTION_CUT_IDS.get(self.section_cut_mode, 0) != 0 and self.section_cut_fraction < 0.9999:
            return False
        shell_keys = {"external_perimeter", "overhang_perimeter", "top_solid_infill"}
        shell_cnt = sum(r.count for r in self.stats.role_rows if r.role_key in shell_keys and r.role_key in settings.visible_roles)
        total = max(1, self.stats.extrude_count)
        return (shell_cnt / total) >= 0.40

    def _select_extrusion_buffers(self, solid_mode: bool, use_lod1: bool) -> tuple[bool, int, int, np.ndarray]:
        assert self._packed is not None
        target_vbo = self._orbit_solid_vbo if use_lod1 else self._solid_vbo
        use_solid = solid_mode and self.has_solid_mesh and target_vbo != 0
        if use_solid:
            return (
                True,
                target_vbo,
                self._orbit_solid_ibo if use_lod1 else self._solid_ibo,
                self._packed["orbit_solid_role_ranges" if use_lod1 else "solid_role_ranges"],
            )
        return False, self._line_vbo, 0, self._packed["line_role_ranges"]

    def _draw_role_buckets(
        self, ranges: np.ndarray, settings: PreviewSettings, *, use_solid: bool, skip_inner: bool
    ) -> int:
        draws = 0
        for r_idx, r_name in enumerate(ROLE_NAMES):
            cnt = int(ranges[r_idx, 1])
            if cnt <= 0 or r_name not in settings.visible_roles:
                continue
            if skip_inner and r_name in ("internal_infill", "gap_fill"):
                continue
            if use_solid:
                glDrawElements(GL_TRIANGLES, cnt, GL_UNSIGNED_INT, ctypes.c_void_p(int(ranges[r_idx, 0]) * 4))
            else:
                glDrawArrays(GL_LINES, int(ranges[r_idx, 0]), cnt)
            draws += 1
        return draws

    def _draw_extrusion(
        self, mvp: np.ndarray, settings: PreviewSettings, solid_mode: bool,
        lmin: float, lmax: float, smax: float, line_scale: float,
        *, use_lod1: bool = False,
    ) -> int:
        use_solid, vbo, ibo, ranges = self._select_extrusion_buffers(solid_mode, use_lod1)
        if vbo == 0:
            return 0
        self._bind_bead_program(mvp, vbo, use_solid, lmin, lmax, smax)
        skip_inner = use_lod1 and self._shell_only_orbit(settings, lmax)
        if use_solid:
            glEnable(GL_CULL_FACE)
            glCullFace(GL_BACK)
            glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, ibo)
        else:
            glLineWidth(max(1.0, 1.55 * line_scale))
        draws = self._draw_role_buckets(ranges, settings, use_solid=use_solid, skip_inner=skip_inner)
        if use_solid:
            glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, 0)
            glDisable(GL_CULL_FACE)
        self._unbind_attribs(self._bead_locs, ("a_pos", "a_norm", "a_meta", "a_extra"))
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        return draws

    def _draw_specials(
        self,
        mvp: np.ndarray,
        settings: PreviewSettings,
        lmin: float,
        lmax: float,
        smax: float,
        line_scale: float,
    ) -> int:
        if self._special_prog == 0:
            return 0
        locs = self._special_locs
        draws = 0
        active = [
            k for k in SPECIAL_KEYS
            if (settings.show_travel if k == "travel" else self.special_visible.get(k, False))
            and self._special_counts.get(k, 0) > 0
            and self._special_vbos.get(k, 0) != 0
        ]
        if not active:
            return 0
        cut_mode, cut_val, cut_center = self._section_cut_uniforms()
        glUseProgram(self._special_prog)
        glUniformMatrix4fv(locs["u_mvp"], 1, True, mvp)
        glUniform1f(locs["u_depth_bias"], 0.00002 if self.machine.enabled else 0.00008)
        glUniform1f(locs["u_layer_min"], lmin)
        glUniform1f(locs["u_layer_max"], lmax)
        glUniform1f(locs["u_step_max"], smax)
        glUniform1i(locs["u_cut_mode"], cut_mode)
        glUniform1f(locs["u_cut_val"], cut_val)
        glUniform3f(locs["u_cut_center"], *cut_center)
        for k in active:
            glUniform4f(locs["u_color"], *SPECIAL_COLORS[k])
            glLineWidth(max(1.0, (1.1 if k == "travel" else 2.2) * line_scale))
            glBindBuffer(GL_ARRAY_BUFFER, self._special_vbos[k])
            if locs["a_pos"] >= 0:
                glEnableVertexAttribArray(locs["a_pos"])
                glVertexAttribPointer(locs["a_pos"], 3, GL_FLOAT, False, _SPECIAL_STRIDE_BYTES, ctypes.c_void_p(0))
            if locs["a_info"] >= 0:
                glEnableVertexAttribArray(locs["a_info"])
                glVertexAttribPointer(locs["a_info"], 3, GL_FLOAT, False, _SPECIAL_STRIDE_BYTES, ctypes.c_void_p(12))
            glDrawArrays(GL_LINES, 0, self._special_counts[k])
            draws += 1
        self._unbind_attribs(locs, ("a_pos", "a_info"))
        glBindBuffer(GL_ARRAY_BUFFER, 0)
        return draws

    def release_gl(self) -> None:
        if not _GL_OK:
            return
        handles = [
            self._solid_vbo, self._solid_ibo,
            self._orbit_solid_vbo, self._orbit_solid_ibo,
            self._line_vbo, *self._special_vbos.values(),
        ]
        valid = [h for h in handles if h]
        if valid:
            glDeleteBuffers(len(valid), valid)
        self._solid_vbo = self._solid_ibo = self._orbit_solid_vbo = self._orbit_solid_ibo = self._line_vbo = 0
        for k in SPECIAL_KEYS:
            self._special_vbos[k] = 0
        self.machine.release_gl()


_BEAD_VERT_SHADER = """
#version 120
attribute vec3 a_pos;
attribute vec3 a_norm;
attribute vec4 a_meta;
attribute vec3 a_extra;

uniform mat4 u_mvp;
uniform float u_depth_bias;
uniform int u_color_mode;
uniform vec2 u_scalar_range;
uniform vec3 u_palette[14];
uniform vec3 u_filament_color;
uniform float u_layer_min;
uniform float u_layer_max;
uniform float u_step_max;

varying vec3 v_norm;
varying vec3 v_base_color;
varying vec3 v_world;
varying float v_layer;

vec3 turbo_ramp(float t) {
    float x = clamp(t, 0.0, 1.0);
    if (x < 0.25) return mix(vec3(0.12, 0.28, 0.80), vec3(0.09, 0.66, 0.78), x * 4.0);
    if (x < 0.50) return mix(vec3(0.09, 0.66, 0.78), vec3(0.16, 0.78, 0.35), (x - 0.25) * 4.0);
    if (x < 0.75) return mix(vec3(0.16, 0.78, 0.35), vec3(0.96, 0.77, 0.13), (x - 0.50) * 4.0);
    return mix(vec3(0.96, 0.77, 0.13), vec3(0.90, 0.18, 0.14), (x - 0.75) * 4.0);
}

void main() {
    float layer = a_extra.y;
    float step_v = a_extra.z;
    if (layer < u_layer_min - 0.5 || layer > u_layer_max + 0.5 || step_v > u_step_max + 0.5) {
        gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
        v_norm = vec3(0.0, 0.0, 1.0);
        v_base_color = vec3(0.0);
        v_world = a_pos;
        v_layer = layer;
        return;
    }
    vec4 clip = u_mvp * vec4(a_pos, 1.0);
    clip.z -= u_depth_bias * clip.w;
    gl_Position = clip;
    v_norm = a_norm;
    v_world = a_pos;
    v_layer = layer;

    if (u_color_mode == 0) {
        int idx = int(clamp(a_meta.x + 0.5, 0.0, 13.0));
        v_base_color = u_palette[idx];
    } else if (u_color_mode == 5) {
        v_base_color = u_filament_color;
    } else {
        float val = a_meta.y;
        if (u_color_mode == 2) val = a_meta.w;
        else if (u_color_mode == 3) val = a_meta.z;
        else if (u_color_mode == 4) val = a_extra.x;
        float span = max(1e-5, u_scalar_range.y - u_scalar_range.x);
        v_base_color = turbo_ramp((val - u_scalar_range.x) / span);
    }
}
"""

_BEAD_FRAG_SHADER = """
#version 120
uniform int u_lit;
uniform int u_cut_mode;
uniform float u_cut_val;
uniform vec3 u_cut_center;

varying vec3 v_norm;
varying vec3 v_base_color;
varying vec3 v_world;
varying float v_layer;

void main() {
    if (u_cut_mode == 1) {
        if (v_world.x > u_cut_val) discard;
    } else if (u_cut_mode == 2) {
        if (v_world.y > u_cut_val) discard;
    } else if (u_cut_mode == 3) {
        if (length(v_world.xy - u_cut_center.xy) > u_cut_val) discard;
    } else if (u_cut_mode == 4) {
        vec2 rel = v_world.xy - u_cut_center.xy;
        float ang = degrees(atan(rel.y, rel.x));
        if (ang < 0.0) ang += 360.0;
        if (ang > u_cut_val) discard;
    } else if (u_cut_mode == 5) {
        if (length(v_world - u_cut_center) > u_cut_val) discard;
    } else if (u_cut_mode == 6) {
        if (v_world.z > u_cut_val) discard;
    }

    vec3 n = normalize(v_norm);
    vec3 l1 = normalize(vec3(0.45, 0.35, 0.82));
    vec3 l2 = normalize(vec3(-0.62, -0.38, 0.55));
    float d1 = max(dot(n, l1), 0.0);
    float d2 = max(dot(n, l2), 0.0);
    float hemi = 0.5 + 0.5 * n.z;
    if (u_lit == 0) {
        float band = 0.93 + 0.11 * mod(floor(v_layer + 0.5), 2.0);
        float shade = (0.38 + 0.14 * hemi + 0.40 * d1 + 0.16 * d2) * band;
        vec3 soft_col = mix(vec3(0.92), v_base_color, 0.86);
        gl_FragColor = vec4(min(vec3(1.0), soft_col * shade), 1.0);
        return;
    }
    vec3 h1 = normalize(l1 + vec3(0.0, 0.0, 1.0));
    float spec = pow(max(dot(n, h1), 0.0), 22.0) * 0.18;
    float shade = 0.32 + 0.12 * hemi + 0.46 * d1 + 0.16 * d2;
    vec3 rgb = min(vec3(1.0), v_base_color * shade + vec3(spec));
    gl_FragColor = vec4(rgb, 1.0);
}
"""

_SPECIAL_VERT_SHADER = """
#version 120
attribute vec3 a_pos;
attribute vec3 a_info;

uniform mat4 u_mvp;
uniform float u_depth_bias;
uniform float u_layer_min;
uniform float u_layer_max;
uniform float u_step_max;

varying vec3 v_world;

void main() {
    if (a_info.x < u_layer_min - 0.5 || a_info.x > u_layer_max + 0.5 || a_info.y > u_step_max + 0.5) {
        gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
        v_world = a_pos;
        return;
    }
    vec4 clip = u_mvp * vec4(a_pos, 1.0);
    clip.z -= u_depth_bias * clip.w;
    gl_Position = clip;
    v_world = a_pos;
}
"""

_SPECIAL_FRAG_SHADER = """
#version 120
uniform vec4 u_color;
uniform int u_cut_mode;
uniform float u_cut_val;
uniform vec3 u_cut_center;

varying vec3 v_world;

void main() {
    if (u_cut_mode == 1) {
        if (v_world.x > u_cut_val) discard;
    } else if (u_cut_mode == 2) {
        if (v_world.y > u_cut_val) discard;
    } else if (u_cut_mode == 3) {
        if (length(v_world.xy - u_cut_center.xy) > u_cut_val) discard;
    } else if (u_cut_mode == 4) {
        vec2 rel = v_world.xy - u_cut_center.xy;
        float ang = degrees(atan(rel.y, rel.x));
        if (ang < 0.0) ang += 360.0;
        if (ang > u_cut_val) discard;
    } else if (u_cut_mode == 5) {
        if (length(v_world - u_cut_center) > u_cut_val) discard;
    } else if (u_cut_mode == 6) {
        if (v_world.z > u_cut_val) discard;
    }
    gl_FragColor = u_color;
}
"""

def prusa_preview_endpoints(
    preview: GCodePreview | None,
) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    """Extract first/last path endpoints in O(1) without materializing segment lists."""
    if preview is None:
        return None
    ta = preview.timeline_arrays
    if ta is not None and ta.count > 0:
        s0, e1 = ta.starts[0], ta.ends[-1]
        return (float(s0[0]), float(s0[1]), float(s0[2])), (float(e1[0]), float(e1[1]), float(e1[2]))
    if preview.segments:
        return preview.segments[0].start, preview.segments[-1].end
    return None


def draw_viewer_path_layer(viewer: Any, scene_mvp: np.ndarray, line_scale: float) -> int:
    """Dispatch active toolpath rendering (PrusaSlicer GPU path or legacy line-range buffer)."""
    part_mvp = scene_mvp @ viewer._prusa.workpiece_matrix()
    eye = viewer._camera_vectors()[0]
    cam_eye = (float(eye[0]), float(eye[1]), float(eye[2]))
    use_prusa = (
        viewer._prusa.has_data
        and viewer.preview_settings.line_min is None
        and viewer.preview_settings.line_max is None
    )
    interactive_orbit = bool(getattr(viewer, "_interaction_preview", False))
    if use_prusa:
        raw_cap = viewer._prusa.global_step_cap
        step_cap = (
            None if viewer.preview_settings.show_upcoming
            else int(viewer.preview_settings.progress_index if raw_cap is None else raw_cap)
        )
        draws = viewer._prusa.draw(
            part_mvp,
            viewer.preview_settings,
            solid_mode=viewer.quality_mode != "paper",
            current_global_step=step_cap,
            line_scale=line_scale,
            interactive_orbit=interactive_orbit,
        )
        draws += viewer._prusa.machine.draw(scene_mvp, cam_eye, interactive_orbit)
        if _GL_OK and viewer._program:
            glUseProgram(viewer._program)
        viewer._set_shader_mvp(part_mvp)
        return draws
    draws = viewer._prusa.machine.draw(scene_mvp, cam_eye, interactive_orbit)
    glUseProgram(viewer._program)
    viewer._set_shader_mvp(part_mvp)
    mach_bias = 0.0 if viewer._prusa.machine.enabled else 0.00005
    if viewer.path_render_mode == "opengl_paper_full_timeline":
        return draws + int(viewer._draw_buffer("path_paper", line_width=0.70 * line_scale, depth_bias=mach_bias))
    if viewer.path_render_mode.startswith("opengl_solid"):
        return draws + int(viewer._draw_buffer("path_solid", line_width=1.0, depth_bias=0.0))
    return draws + int(viewer._draw_buffer("path_line", line_width=2.4 * line_scale, depth_bias=mach_bias))


__all__ = [
    "COLOR_SCHEME_IDS",
    "COLOR_SCHEME_KEYS",
    "PrusaSlicerGpuRenderer",
    "RoleStatRow",
    "SECTION_CUT_IDS",
    "SECTION_CUT_KEYS",
    "SPECIAL_COLORS",
    "SPECIAL_KEYS",
    "SlicingPathStats",
    "SpecialStatRow",
    "draw_viewer_path_layer",
    "prusa_preview_endpoints",
]
