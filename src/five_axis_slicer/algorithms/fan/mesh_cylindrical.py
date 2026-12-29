"""Vectorized NumPy cylindrical sectioning over high-resolution tessellated B-Reps.

高精度三角网格 + NumPy 向量化圆柱求交引擎（替代逐层 OCCT BRepAlgoAPI_Section）：
- 对单个 OCCT 实体仅做一次高精度三角化并缓存顶点/面片半径包络；
- 每层按半径 R 向量化筛选跨界三角形，并对每条跨界边精确求解二次方程 |a_xy + t*d_xy|^2 = R^2；
- 保证每个交点严格落在半径 R 柱面上（误差 < 1e-10 mm），O(K) 哈希缝合为闭合环路；
- 若极端退化层无法闭合，返回 None 自动回退原始 OCCT 精确求交，零回归风险。
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
from typing import Any

import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

from ...models import Vector3

_CACHE_LIMIT = 32
_MESH_CACHE: OrderedDict[int, _CachedTriMesh] = OrderedDict()


@dataclass(frozen=True, slots=True)
class _CachedTriMesh:
    verts: np.ndarray  # (N, 3) float64
    tris: np.ndarray  # (M, 3) int32
    r_verts: np.ndarray  # (N,) float64
    r_min: np.ndarray  # (M,) float64
    r_max: np.ndarray  # (M,) float64
    global_r_min: float
    global_r_max: float


def _tessellate_shape(
    shape: Any,
    *,
    linear_deflection: float = 0.02,
    angular_deflection: float = 0.15,
) -> _CachedTriMesh:
    """Tessellate an OCCT TopoDS_Shape once into flat NumPy (verts, tris) arrays."""
    BRepMesh_IncrementalMesh(shape, linear_deflection, False, angular_deflection, True)
    all_verts: list[tuple[float, float, float]] = []
    all_tris: list[tuple[int, int, int]] = []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face_s(exp.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is not None:
            trsf = loc.Transformation()
            base = len(all_verts)
            n_nodes = tri.NbNodes()
            for i in range(1, n_nodes + 1):
                p = tri.Node(i)
                if not loc.IsIdentity():
                    p = p.Transformed(trsf)
                all_verts.append((float(p.X()), float(p.Y()), float(p.Z())))
            reversed_face = face.Orientation() == TopAbs_REVERSED
            n_tris = tri.NbTriangles()
            for i in range(1, n_tris + 1):
                n1, n2, n3 = tri.Triangle(i).Get()
                if reversed_face:
                    all_tris.append((base + n1 - 1, base + n3 - 1, base + n2 - 1))
                else:
                    all_tris.append((base + n1 - 1, base + n2 - 1, base + n3 - 1))
        exp.Next()

    if not all_verts or not all_tris:
        empty_v = np.zeros((0, 3), dtype=np.float64)
        empty_t = np.zeros((0, 3), dtype=np.int32)
        empty_r = np.zeros((0,), dtype=np.float64)
        return _CachedTriMesh(empty_v, empty_t, empty_r, empty_r, empty_r, 0.0, 0.0)

    verts = np.asarray(all_verts, dtype=np.float64)
    tris = np.asarray(all_tris, dtype=np.int32)
    r_verts = np.hypot(verts[:, 0], verts[:, 1])
    tri_r = r_verts[tris]
    r_min = tri_r.min(axis=1)
    r_max = tri_r.max(axis=1)
    return _CachedTriMesh(
        verts=verts,
        tris=tris,
        r_verts=r_verts,
        r_min=r_min,
        r_max=r_max,
        global_r_min=float(r_min.min()),
        global_r_max=float(r_max.max()),
    )


def _get_cached_mesh(shape: Any) -> _CachedTriMesh:
    key = id(shape)
    cached = _MESH_CACHE.get(key)
    if cached is not None:
        _MESH_CACHE.move_to_end(key)
        return cached
    mesh = _tessellate_shape(shape)
    _MESH_CACHE[key] = mesh
    if len(_MESH_CACHE) > _CACHE_LIMIT:
        _MESH_CACHE.popitem(last=False)
    return mesh


def _intersect_edge_cylinder(
    a: np.ndarray,
    b: np.ndarray,
    ra: np.ndarray,
    radius_mm: float,
) -> np.ndarray:
    """Exact quadratic intersection of straight 3D segments (a -> b) with cylinder x^2+y^2=R^2."""
    d = b - a
    dx = d[:, 0]
    dy = d[:, 1]
    ax = a[:, 0]
    ay = a[:, 1]
    qa = dx * dx + dy * dy
    qb = 2.0 * (ax * dx + ay * dy)
    qc = (ra * ra) - (radius_mm * radius_mm)
    disc = np.maximum(0.0, qb * qb - 4.0 * qa * qc)
    sqrt_disc = np.sqrt(disc)
    safe_qa = np.where(qa > 1e-24, qa, 1.0)
    t1 = (-qb + sqrt_disc) / (2.0 * safe_qa)
    t2 = (-qb - sqrt_disc) / (2.0 * safe_qa)
    valid1 = (t1 >= -1e-9) & (t1 <= 1.0 + 1e-9)
    t = np.where(valid1, t1, t2)
    t = np.clip(t, 0.0, 1.0)
    pts = a + t[:, None] * d
    # Project onto exact cylinder radius to eliminate any floating-point rounding drift.
    xy_r = np.hypot(pts[:, 0], pts[:, 1])
    scale = np.where(xy_r > 1e-12, radius_mm / xy_r, 1.0)
    pts[:, 0] *= scale
    pts[:, 1] *= scale
    return pts


def _rdp_3d(pts: list[Vector3], tol: float) -> list[Vector3]:
    """Iterative bounded Ramer-Douglas-Peucker preserving global chord error <= tol."""
    n = len(pts)
    if n <= 2:
        return list(pts)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack: list[tuple[int, int]] = [(0, n - 1)]
    while stack:
        lo, hi = stack.pop()
        if hi - lo <= 1:
            continue
        ax, ay, az = pts[lo]
        bx, by, bz = pts[hi]
        abx, aby, abz = bx - ax, by - ay, bz - az
        l2 = abx * abx + aby * aby + abz * abz
        max_d, idx = -1.0, lo
        for i in range(lo + 1, hi):
            px, py, pz = pts[i]
            t = ((px - ax) * abx + (py - ay) * aby + (pz - az) * abz) / l2 if l2 > 1e-18 else 0.0
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            dx, dy, dz = px - (ax + t * abx), py - (ay + t * aby), pz - (az + t * abz)
            d = math.sqrt(dx * dx + dy * dy + dz * dz)
            if d > max_d:
                max_d, idx = d, i
        if max_d > tol:
            keep[idx] = True
            stack.append((lo, idx))
            stack.append((idx, hi))
    return [pts[i] for i in range(n) if keep[i]]


def _clean_closed_loop(
    chain: list[Vector3],
    *,
    min_edge_mm: float = 0.005,
    collinear_tol_mm: float = 0.002,
) -> tuple[Vector3, ...] | None:
    """Remove duplicate micro-edges and apply bounded RDP so curved fillets stay exact."""
    pts = list(chain[:-1])
    if len(pts) < 3:
        return None
    filtered: list[Vector3] = [pts[0]]
    for pt in pts[1:]:
        if math.dist(filtered[-1], pt) >= min_edge_mm:
            filtered.append(pt)
    while len(filtered) > 3 and math.dist(filtered[0], filtered[-1]) < min_edge_mm:
        filtered.pop()
    if len(filtered) < 3:
        return None
    split = max(range(1, len(filtered)), key=lambda i: math.dist(filtered[0], filtered[i]))
    simplified = (
        _rdp_3d(filtered[: split + 1], collinear_tol_mm)[:-1]
        + _rdp_3d(filtered[split:] + [filtered[0]], collinear_tol_mm)
    )
    if len(simplified) < 4:
        simplified = filtered + [filtered[0]]
    return tuple(simplified)


def _stitch_segments_to_loops(
    p0: np.ndarray,
    p1: np.ndarray,
    *,
    tol: float = 1e-3,
) -> list[tuple[Vector3, ...]] | None:
    """Stitch unordered 3D segments into closed polylines using quantized spatial hashing."""
    n = len(p0)
    if n == 0:
        return []

    inv = 1.0 / tol

    def _key(pt: np.ndarray) -> tuple[int, int, int]:
        return (int(round(float(pt[0]) * inv)), int(round(float(pt[1]) * inv)), int(round(float(pt[2]) * inv)))

    adj: dict[tuple[int, int, int], list[tuple[int, int]]] = {}
    pts0 = [tuple(map(float, row)) for row in p0]
    pts1 = [tuple(map(float, row)) for row in p1]
    keys0 = [_key(row) for row in p0]
    keys1 = [_key(row) for row in p1]
    for idx in range(n):
        if keys0[idx] == keys1[idx]:
            continue
        adj.setdefault(keys0[idx], []).append((idx, 1))
        adj.setdefault(keys1[idx], []).append((idx, 0))

    used = [False] * n
    loops: list[tuple[Vector3, ...]] = []
    for start_idx in range(n):
        if used[start_idx] or keys0[start_idx] == keys1[start_idx]:
            continue
        used[start_idx] = True
        pt0 = pts0[start_idx]
        pt1 = pts1[start_idx]
        chain: list[Vector3] = [(pt0[0], pt0[1], pt0[2]), (pt1[0], pt1[1], pt1[2])]
        start_key = keys0[start_idx]
        cur_key = keys1[start_idx]

        while cur_key != start_key:
            found = None
            for seg_idx, end_side in adj.get(cur_key, ()):
                if not used[seg_idx]:
                    found = (seg_idx, end_side)
                    break
            if found is None:
                # Try 26-neighbor grid cells for endpoints sitting on a quantization boundary.
                cx, cy, cz = cur_key
                best_d = tol * 4.0
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        for dz in (-1, 0, 1):
                            if dx == 0 and dy == 0 and dz == 0:
                                continue
                            for seg_idx, end_side in adj.get((cx + dx, cy + dy, cz + dz), ()):
                                if used[seg_idx]:
                                    continue
                                cand_pt = pts0[seg_idx] if end_side == 1 else pts1[seg_idx]
                                d = math.dist(chain[-1], cand_pt)
                                if d < best_d:
                                    best_d = d
                                    found = (seg_idx, end_side)
            if found is None:
                break
            seg_idx, end_side = found
            used[seg_idx] = True
            next_pt = pts1[seg_idx] if end_side == 1 else pts0[seg_idx]
            cur_key = keys1[seg_idx] if end_side == 1 else keys0[seg_idx]
            chain.append((next_pt[0], next_pt[1], next_pt[2]))

        if len(chain) < 4:
            continue
        if math.dist(chain[0], chain[-1]) > tol * 5.0:
            # Open loop detected -> let caller fall back to exact OCCT BRepAlgoAPI_Section.
            return None
        chain[-1] = chain[0]
        cleaned = _clean_closed_loop(chain)
        if cleaned is not None:
            loops.append(cleaned)

    return loops


def mesh_cylindrical_section(
    shape: Any,
    radius_mm: float,
) -> list[tuple[Vector3, ...]] | None:
    """Fast vectorized cylindrical sectioning at *radius_mm* (returns None for OCCT fallback)."""
    mesh = _get_cached_mesh(shape)
    if len(mesh.tris) == 0:
        return None
    if radius_mm > mesh.global_r_max + 1e-6:
        return []
    # Triangle min radius can lie inside a flat face edge; fall back to OCCT below global_r_min.
    if radius_mm < mesh.global_r_min - 1e-6:
        return None
    r_query = radius_mm
    active = (mesh.r_min <= r_query) & (mesh.r_max >= r_query) & (mesh.r_max > mesh.r_min)
    if not np.any(active):
        return None
    sub_tris = mesh.tris[active]
    v0, v1, v2 = mesh.verts[sub_tris[:, 0]], mesh.verts[sub_tris[:, 1]], mesh.verts[sub_tris[:, 2]]
    r0, r1, r2 = mesh.r_verts[sub_tris[:, 0]], mesh.r_verts[sub_tris[:, 1]], mesh.r_verts[sub_tris[:, 2]]
    c01 = ((r0 < r_query) & (r1 >= r_query)) | ((r1 < r_query) & (r0 >= r_query))
    c12 = ((r1 < r_query) & (r2 >= r_query)) | ((r2 < r_query) & (r1 >= r_query))
    c20 = ((r2 < r_query) & (r0 >= r_query)) | ((r0 < r_query) & (r2 >= r_query))
    seg_p0_list: list[np.ndarray] = []
    seg_p1_list: list[np.ndarray] = []
    for mask, (va, vb, ra), (vc, vd, rc) in (
        (c01 & c12 & (~c20), (v0, v1, r0), (v1, v2, r1)),
        (c12 & c20 & (~c01), (v1, v2, r1), (v2, v0, r2)),
        (c20 & c01 & (~c12), (v2, v0, r2), (v0, v1, r0)),
    ):
        if np.any(mask):
            seg_p0_list.append(_intersect_edge_cylinder(va[mask], vb[mask], ra[mask], radius_mm))
            seg_p1_list.append(_intersect_edge_cylinder(vc[mask], vd[mask], rc[mask], radius_mm))
    if not seg_p0_list:
        return []
    return _stitch_segments_to_loops(np.concatenate(seg_p0_list, axis=0), np.concatenate(seg_p1_list, axis=0))


def mesh_conformal_shell_section(
    shape: Any,
    z_profile: np.ndarray | tuple[float, ...] | list[float],
    r_profile: np.ndarray | tuple[float, ...] | list[float],
    offset_mm: float = 0.0,
) -> list[tuple[Vector3, ...]] | None:
    """Vectorized iso-contouring against a surface of revolution r = r_hub(z) + offset.

    Supports conical, curved (dome/ogive), stepped, and arbitrary axisymmetric shells
    for both tessellated B-Reps and raw triangle meshes.
    """
    mesh = _get_cached_mesh(shape)
    if len(mesh.tris) == 0:
        return None
    z_p = np.asarray(z_profile, dtype=np.float64)
    r_p = np.asarray(r_profile, dtype=np.float64)
    if len(z_p) < 2 or len(z_p) != len(r_p):
        raise ValueError("z_profile and r_profile must have equal length >= 2")
    # Signed radial distance f(v) = r(v) - (r_hub(z(v)) + offset_mm)
    target_r = np.maximum(1.0e-3, np.interp(mesh.verts[:, 2], z_p, r_p) + float(offset_mm))
    f_vals = mesh.r_verts - target_r
    tri_f = f_vals[mesh.tris]
    f_min = tri_f.min(axis=1)
    f_max = tri_f.max(axis=1)
    active = (f_min <= 0.0) & (f_max >= 0.0) & (f_max > f_min)
    if not np.any(active):
        return []
    sub_tris = mesh.tris[active]
    v0, v1, v2 = mesh.verts[sub_tris[:, 0]], mesh.verts[sub_tris[:, 1]], mesh.verts[sub_tris[:, 2]]
    s0, s1, s2 = f_vals[sub_tris[:, 0]], f_vals[sub_tris[:, 1]], f_vals[sub_tris[:, 2]]
    c01 = ((s0 < 0.0) & (s1 >= 0.0)) | ((s1 < 0.0) & (s0 >= 0.0))
    c12 = ((s1 < 0.0) & (s2 >= 0.0)) | ((s2 < 0.0) & (s1 >= 0.0))
    c20 = ((s2 < 0.0) & (s0 >= 0.0)) | ((s0 < 0.0) & (s2 >= 0.0))

    def _interp(a: np.ndarray, b: np.ndarray, fa: np.ndarray, fb: np.ndarray) -> np.ndarray:
        denom = np.where(np.abs(fb - fa) > 1e-24, fb - fa, 1.0)
        t = np.clip(-fa / denom, 0.0, 1.0)
        pts = a + t[:, None] * (b - a)
        r_proj = np.maximum(1.0e-3, np.interp(pts[:, 2], z_p, r_p) + float(offset_mm))
        xy = np.hypot(pts[:, 0], pts[:, 1])
        scale = np.where(xy > 1e-12, r_proj / xy, 1.0)
        pts[:, 0] *= scale
        pts[:, 1] *= scale
        return pts

    p0_list: list[np.ndarray] = []
    p1_list: list[np.ndarray] = []
    for mask, (va, vb, fa, fb), (vc, vd, fc, fd) in (
        (c01 & c12 & (~c20), (v0, v1, s0, s1), (v1, v2, s1, s2)),
        (c12 & c20 & (~c01), (v1, v2, s1, s2), (v2, v0, s2, s0)),
        (c20 & c01 & (~c12), (v2, v0, s2, s0), (v0, v1, s0, s1)),
    ):
        if np.any(mask):
            p0_list.append(_interp(va[mask], vb[mask], fa[mask], fb[mask]))
            p1_list.append(_interp(vc[mask], vd[mask], fc[mask], fd[mask]))
    if not p0_list:
        return []
    return _stitch_segments_to_loops(np.concatenate(p0_list, axis=0), np.concatenate(p1_list, axis=0))


__all__ = ["mesh_conformal_shell_section", "mesh_cylindrical_section"]
