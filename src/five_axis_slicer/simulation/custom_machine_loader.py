"""Custom machine CAD loader supporting multi-body STEP assemblies and per-link STLs.

Returns packed float32 ``(N_verts, 9)`` arrays ``[pos3, norm3, rgb3]`` keyed by link slot:
``frame``, ``gantry``, ``a_cradle``, ``c_table``, ``head``, ``nozzle``.
"""

from __future__ import annotations

import struct
from collections.abc import Mapping
from pathlib import Path

import numpy as np

from ..manufacturing.machine_catalog import HardwareOutputConfig

MACHINE_LINK_SLOTS: tuple[str, ...] = ("frame", "gantry", "a_cradle", "c_table", "head", "nozzle")
LINK_LABELS_ZH: dict[str, str] = {
    "frame": "固定机架 (frame)",
    "gantry": "Y 龙门 / 移床滑台 (gantry)",
    "a_cradle": "A 轴摇篮 (a_cradle)",
    "c_table": "C 轴转台 (c_table)",
    "head": "打印头 / B 摆头 (head)",
    "nozzle": "喷嘴 (nozzle)",
}
LINK_LABELS_EN: dict[str, str] = {
    "frame": "Static Frame (frame)",
    "gantry": "Y Gantry / Bed Sled (gantry)",
    "a_cradle": "A-Axis Cradle (a_cradle)",
    "c_table": "C-Axis Table (c_table)",
    "head": "Printhead / B-Head (head)",
    "nozzle": "Nozzle (nozzle)",
}
LINK_COLORS: dict[str, tuple[float, float, float]] = {
    "frame": (0.36, 0.40, 0.45),
    "gantry": (0.72, 0.76, 0.80),
    "a_cradle": (0.56, 0.60, 0.66),
    "c_table": (0.21, 0.25, 0.30),
    "head": (0.11, 0.45, 0.51),
    "nozzle": (0.86, 0.67, 0.24),
}
_BINARY_TRI_DTYPE = np.dtype(
    [("normal", "<f4", (3,)), ("v0", "<f4", (3,)), ("v1", "<f4", (3,)), ("v2", "<f4", (3,)), ("attr", "<u2")]
)


def _pack_triangles(tris: np.ndarray, rgb: tuple[float, float, float]) -> np.ndarray:
    """Pack ``(M, 3, 3)`` triangle vertices into ``(3*M, 9)`` ``[pos3, norm3, rgb3]``."""
    m = int(tris.shape[0])
    if m == 0:
        return np.empty((0, 9), dtype=np.float32)
    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    norms = np.cross(e1, e2).astype(np.float32)
    lengths = np.linalg.norm(norms, axis=1, keepdims=True)
    safe_len = np.where(lengths > 1.0e-9, lengths, 1.0)
    unit_n = np.where(lengths > 1.0e-9, norms / safe_len, np.array([[0.0, 0.0, 1.0]], dtype=np.float32))
    out = np.empty((m * 3, 9), dtype=np.float32)
    out[:, 0:3] = tris.reshape((m * 3, 3))
    out[:, 3:6] = np.repeat(unit_n, 3, axis=0)
    out[:, 6:9] = np.asarray(rgb, dtype=np.float32)
    return np.ascontiguousarray(out, dtype=np.float32)


def _read_binary_stl(raw: bytes) -> np.ndarray:
    tri_count = struct.unpack_from("<I", raw, 80)[0]
    recs = np.frombuffer(raw, dtype=_BINARY_TRI_DTYPE, count=tri_count, offset=84)
    return np.stack((recs["v0"], recs["v1"], recs["v2"]), axis=1).astype(np.float32, copy=False)


def _read_ascii_stl(raw: bytes) -> np.ndarray:
    verts: list[tuple[float, float, float]] = []
    for line in raw.decode("utf-8", errors="ignore").splitlines():
        parts = line.strip().split()
        if len(parts) == 4 and parts[0].lower() == "vertex":
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
    tri_count = len(verts) // 3
    if tri_count == 0:
        return np.empty((0, 3, 3), dtype=np.float32)
    return np.asarray(verts[: tri_count * 3], dtype=np.float32).reshape((tri_count, 3, 3))


def load_stl_triangles(path: str | Path, rgb: tuple[float, float, float] = (0.65, 0.69, 0.74)) -> np.ndarray:
    """Load a binary or ASCII STL into a packed float32 ``(N_verts, 9)`` VBO array."""
    raw = Path(path).read_bytes()
    if len(raw) >= 84:
        tri_count = struct.unpack_from("<I", raw, 80)[0]
        if 84 + tri_count * 50 == len(raw):
            return _pack_triangles(_read_binary_stl(raw), rgb)
    return _pack_triangles(_read_ascii_stl(raw), rgb)


def inspect_step_bodies(path: str | Path) -> list[tuple[str, str, int]]:
    """Inspect body IDs, names, and approximate triangle counts in a multi-body STEP file."""
    from ..geometry_vtk import shape_to_polydata
    from ..step_loader import load_step

    model = load_step(Path(path))
    rows: list[tuple[str, str, int]] = []
    for body in model.bodies:
        shape = model.shapes.get(body.body_id)
        tri_count = int(shape_to_polydata(shape).GetNumberOfPolys()) if shape is not None else 0
        rows.append((body.body_id, body.name or body.body_id, tri_count))
    return rows


def _polydata_to_triangles(polydata: object) -> np.ndarray:
    from ..opengl_scene import polydata_triangles

    pts = polydata_triangles(polydata)
    if not pts:
        return np.empty((0, 3, 3), dtype=np.float32)
    arr = np.asarray(pts, dtype=np.float32).reshape((-1, 3))
    tri_count = int(arr.shape[0]) // 3
    return arr[: tri_count * 3].reshape((tri_count, 3, 3))


def load_step_link_meshes(
    path: str | Path,
    body_to_link: Mapping[str, str],
) -> dict[str, np.ndarray]:
    """Tessellate mapped bodies from a multi-body STEP assembly into per-link VBO arrays."""
    from ..geometry_vtk import shape_to_polydata
    from ..step_loader import load_step

    if not body_to_link:
        return {}
    model = load_step(Path(path))
    buckets: dict[str, list[np.ndarray]] = {}
    for body_id, slot in body_to_link.items():
        if slot not in MACHINE_LINK_SLOTS:
            continue
        shape = model.shapes.get(body_id)
        if shape is None:
            continue
        tris = _polydata_to_triangles(shape_to_polydata(shape))
        if tris.shape[0] > 0:
            buckets.setdefault(slot, []).append(_pack_triangles(tris, LINK_COLORS[slot]))
    return {slot: np.ascontiguousarray(np.vstack(chunks), dtype=np.float32) for slot, chunks in buckets.items()}


def load_custom_machine_meshes(config: HardwareOutputConfig) -> tuple[dict[str, np.ndarray], list[str]]:
    """Load custom STEP and/or per-link STL meshes defined by *config*."""
    meshes: dict[str, np.ndarray] = {}
    warnings: list[str] = []
    if config.custom_step_path and config.custom_step_link_map:
        step_p = Path(config.custom_step_path)
        if step_p.exists():
            try:
                meshes.update(load_step_link_meshes(step_p, dict(config.custom_step_link_map)))
            except Exception as exc:
                warnings.append(f"STEP load failed: {exc}")
        else:
            warnings.append(f"Missing STEP file: {step_p.name}")
    for slot, stl_str in config.custom_stl_links:
        if slot not in MACHINE_LINK_SLOTS or not stl_str:
            continue
        stl_p = Path(stl_str)
        if stl_p.exists():
            try:
                meshes[slot] = load_stl_triangles(stl_p, LINK_COLORS[slot])
            except Exception as exc:
                warnings.append(f"STL [{slot}] load failed: {exc}")
        else:
            warnings.append(f"Missing STL [{slot}]: {stl_p.name}")
    total_tris = sum(int(arr.shape[0]) // 3 for arr in meshes.values())
    if total_tris > 100_000:
        warnings.append(f"Custom machine mesh has {total_tris:,} triangles (>100k); simplify CAD for faster rendering.")
    return meshes, warnings


__all__ = [
    "LINK_COLORS",
    "LINK_LABELS_EN",
    "LINK_LABELS_ZH",
    "MACHINE_LINK_SLOTS",
    "inspect_step_bodies",
    "load_custom_machine_meshes",
    "load_step_link_meshes",
    "load_stl_triangles",
]
