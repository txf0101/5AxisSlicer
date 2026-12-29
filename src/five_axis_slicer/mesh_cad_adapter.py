"""Adapt STL / OBJ / 3MF triangle meshes into CadModel topology for Step 1-5 viewers.

Segments connected components into solid/sheet bodies, sharp normal-crease patches
(dihedral angle > 35 deg) into planar / cylindrical / conical / freeform faces, and
boundary crease loops into linear / circular / freeform edges backed by OCP shapes.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
from typing import Any

import numpy as np
from OCP.BRep import BRep_Builder
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex
from OCP.Geom import Geom_BSplineCurve
from OCP.gp import gp_Pnt
from OCP.Poly import Poly_Triangle, Poly_Triangulation
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.TopoDS import TopoDS_Compound, TopoDS_Edge, TopoDS_Face

from .mesh_loader import Triangle, TriangleMesh, load_mesh
from .models import (
    BodyInfo,
    BoundingBox,
    CadModel,
    CadUnitInfo,
    EdgeInfo,
    FaceInfo,
    Vector3,
    VertexInfo,
)

CancelCheck = Callable[[], bool]

_PALETTE: tuple[tuple[float, float, float], ...] = (
    (0.86, 0.86, 0.84),
    (0.72, 0.78, 0.84),
    (0.82, 0.76, 0.68),
    (0.64, 0.74, 0.70),
    (0.78, 0.72, 0.82),
    (0.84, 0.72, 0.72),
    (0.68, 0.72, 0.78),
    (0.78, 0.80, 0.68),
)
_SOURCE_MESH_REGISTRY: dict[tuple[str, str], TriangleMesh] = {}
_QUANT_SCALE = 1.0e5
_MIN_AREA = 1.0e-9


@dataclass(frozen=True, slots=True)
class DisplayMesh:
    """Compact triangle display buffer attached to segmented mesh face summaries."""

    vertices: tuple[Vector3, ...]
    triangles: tuple[tuple[int, int, int], ...]
    normals: tuple[Vector3, ...]


@dataclass(frozen=True, slots=True)
class FaceSummary:
    """Classified sharp-crease mesh patch with display geometry."""

    face_id: str
    body_id: str
    surface_type: str
    display_mesh: DisplayMesh
    area: float
    centroid: Vector3
    bounds: BoundingBox
    normal: Vector3 | None = None
    axis_origin: Vector3 | None = None
    axis_direction: Vector3 | None = None
    radius: float | None = None
    semi_angle_rad: float | None = None


@dataclass(frozen=True, slots=True)
class EdgeSummary:
    """Extracted feature crease loop/polyline between mesh patches."""

    edge_id: str
    body_id: str
    curve_type: str
    points: tuple[Vector3, ...]
    length: float
    face_ids: tuple[str, ...]
    vertex_ids: tuple[str, ...]
    center: Vector3 | None = None
    axis_direction: Vector3 | None = None
    radius: float | None = None


@dataclass(frozen=True, slots=True)
class SolidSummary:
    """Connected mesh component summary."""

    body_id: str
    kind: str
    bounds: BoundingBox
    volume: float | None
    surface_area: float
    centroid: Vector3
    triangle_count: int
    faces: tuple[FaceSummary, ...]
    edges: tuple[EdgeSummary, ...]


@dataclass(frozen=True, slots=True)
class _IndexedMesh:
    vertices: tuple[Vector3, ...]
    triangles: tuple[tuple[int, int, int], ...]
    normals: tuple[Vector3, ...]
    areas: tuple[float, ...]
    edge_tris: dict[tuple[int, int], tuple[int, ...]]


@dataclass(frozen=True, slots=True)
class _PatchFit:
    surface_type: str
    normal: Vector3 | None = None
    axis_origin: Vector3 | None = None
    axis_direction: Vector3 | None = None
    radius: float | None = None
    semi_angle_rad: float | None = None


def get_source_mesh(model: CadModel) -> TriangleMesh | None:
    """Return the raw TriangleMesh associated with a mesh-backed CadModel, if any."""
    key = (str(Path(model.source_path).resolve()), model.source_hash)
    return _SOURCE_MESH_REGISTRY.get(key)


def _register_source_mesh(source_path: Path, source_hash: str, mesh: TriangleMesh) -> None:
    if len(_SOURCE_MESH_REGISTRY) > 64:
        _SOURCE_MESH_REGISTRY.pop(next(iter(_SOURCE_MESH_REGISTRY)))
    _SOURCE_MESH_REGISTRY[(str(source_path.resolve()), source_hash)] = mesh


def load_mesh_as_cad_model(
    path: str | Path,
    *,
    cancel_check: CancelCheck | None = None,
    crease_angle_deg: float = 35.0,
) -> CadModel:
    """Load `.stl`, `.obj`, or `.3mf` into a viewer- and picker-compatible CadModel."""
    source_path = Path(path).expanduser().resolve()
    _raise_if_cancelled(cancel_check)
    stat = source_path.stat()
    digest = _file_sha256(source_path, cancel_check)
    raw_mesh = load_mesh(source_path)
    _raise_if_cancelled(cancel_check)
    indexed = _build_indexed_mesh(raw_mesh.triangles)
    if not indexed.triangles:
        raise ValueError(f"mesh contains no non-degenerate triangles: {source_path.name}")
    cos_thresh = math.cos(math.radians(crease_angle_deg))
    components = _connected_components(indexed)
    model = _assemble_cad_model(
        source_path,
        digest,
        int(stat.st_size),
        int(stat.st_mtime_ns),
        indexed,
        components,
        cos_thresh,
        cancel_check,
    )
    _register_source_mesh(source_path, digest, raw_mesh)
    return model


def _build_indexed_mesh(raw_tris: tuple[Triangle, ...]) -> _IndexedMesh:
    vert_map: dict[tuple[int, int, int], int] = {}
    vertices: list[Vector3] = []
    triangles: list[tuple[int, int, int]] = []
    normals: list[Vector3] = []
    areas: list[float] = []
    edge_tris_mut: dict[tuple[int, int], list[int]] = {}

    def _vid(p: Vector3) -> int:
        key = (round(p[0] * _QUANT_SCALE), round(p[1] * _QUANT_SCALE), round(p[2] * _QUANT_SCALE))
        found = vert_map.get(key)
        if found is not None:
            return found
        idx = len(vertices)
        vert_map[key] = idx
        vertices.append(p)
        return idx

    for a, b, c in raw_tris:
        ia, ib, ic = _vid(a), _vid(b), _vid(c)
        if ia == ib or ib == ic or ic == ia:
            continue
        normal, area = _triangle_normal_area(vertices[ia], vertices[ib], vertices[ic])
        if area <= _MIN_AREA:
            continue
        t_idx = len(triangles)
        triangles.append((ia, ib, ic))
        normals.append(normal)
        areas.append(area)
        for u, v in ((ia, ib), (ib, ic), (ic, ia)):
            ek = (u, v) if u < v else (v, u)
            edge_tris_mut.setdefault(ek, []).append(t_idx)

    edge_tris = {k: tuple(v) for k, v in edge_tris_mut.items()}
    return _IndexedMesh(tuple(vertices), tuple(triangles), tuple(normals), tuple(areas), edge_tris)


def _triangle_normal_area(a: Vector3, b: Vector3, c: Vector3) -> tuple[Vector3, float]:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    mag = math.sqrt(nx * nx + ny * ny + nz * nz)
    if mag <= 1.0e-18:
        return (0.0, 0.0, 1.0), 0.0
    return (nx / mag, ny / mag, nz / mag), 0.5 * mag


def _connected_components(mesh: _IndexedMesh) -> list[list[int]]:
    adj: list[list[int]] = [[] for _ in range(len(mesh.triangles))]
    for tris in mesh.edge_tris.values():
        if len(tris) < 2:
            continue
        for i in range(len(tris)):
            for j in range(i + 1, len(tris)):
                adj[tris[i]].append(tris[j])
                adj[tris[j]].append(tris[i])
    visited = [False] * len(mesh.triangles)
    components: list[list[int]] = []
    for seed in range(len(mesh.triangles)):
        if visited[seed]:
            continue
        comp: list[int] = []
        queue = deque([seed])
        visited[seed] = True
        while queue:
            cur = queue.popleft()
            comp.append(cur)
            for nxt in adj[cur]:
                if not visited[nxt]:
                    visited[nxt] = True
                    queue.append(nxt)
        components.append(comp)
    return components


def _segment_patches(
    mesh: _IndexedMesh,
    comp_tris: list[int],
    cos_thresh: float,
) -> list[list[int]]:
    tri_set = set(comp_tris)
    adj: dict[int, list[int]] = {t: [] for t in comp_tris}
    for tris in mesh.edge_tris.values():
        if len(tris) != 2:
            continue
        t0, t1 = tris
        if t0 not in tri_set or t1 not in tri_set:
            continue
        n0, n1 = mesh.normals[t0], mesh.normals[t1]
        if n0[0] * n1[0] + n0[1] * n1[1] + n0[2] * n1[2] >= cos_thresh:
            adj[t0].append(t1)
            adj[t1].append(t0)

    seen: set[int] = set()
    patches: list[list[int]] = []
    for seed in comp_tris:
        if seed in seen:
            continue
        patch: list[int] = []
        queue = deque([seed])
        seen.add(seed)
        while queue:
            cur = queue.popleft()
            patch.append(cur)
            for nxt in adj[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        patches.append(patch)
    return patches


def _assemble_cad_model(
    source_path: Path,
    source_hash: str,
    size_bytes: int,
    mtime_ns: int,
    mesh: _IndexedMesh,
    components: list[list[int]],
    cos_thresh: float,
    cancel_check: CancelCheck | None,
) -> CadModel:
    bodies: list[BodyInfo] = []
    faces: list[FaceInfo] = []
    edges: list[EdgeInfo] = []
    vertices: list[VertexInfo] = []
    shapes: dict[str, Any] = {}
    face_shapes: dict[str, Any] = {}
    edge_shapes: dict[str, Any] = {}
    vertex_shapes: dict[str, Any] = {}

    for b_idx, comp_tris in enumerate(components, start=1):
        _raise_if_cancelled(cancel_check)
        body_id = f"body_{b_idx:03d}"
        patches = _segment_patches(mesh, comp_tris, cos_thresh)
        b_faces, b_face_shapes, tri_to_face = _build_body_faces(mesh, body_id, patches)
        b_edges, b_edge_shapes, b_verts, b_vert_shapes = _build_body_creases(
            mesh, body_id, comp_tris, tri_to_face, b_faces
        )
        body_info, body_shape = _build_body_entry(
            b_idx, body_id, source_path.stem, mesh, comp_tris, b_faces, b_edges, b_verts, b_face_shapes
        )
        bodies.append(body_info)
        shapes[body_id] = body_shape
        faces.extend(b_faces)
        face_shapes.update(b_face_shapes)
        edges.extend(b_edges)
        edge_shapes.update(b_edge_shapes)
        vertices.extend(b_verts)
        vertex_shapes.update(b_vert_shapes)

    return CadModel(
        source_path=source_path,
        source_hash=source_hash,
        bodies=bodies,
        faces=faces,
        edges=edges,
        vertices=vertices,
        shapes=shapes,
        face_shapes=face_shapes,
        edge_shapes=edge_shapes,
        vertex_shapes=vertex_shapes,
        units=CadUnitInfo(source_length_unit="millimetre", conversion_source="mesh_import"),
        bounds=_points_bounds(mesh.vertices),
        source_size_bytes=size_bytes,
        source_mtime_ns=mtime_ns,
    )


def _build_body_entry(
    index: int,
    body_id: str,
    stem: str,
    mesh: _IndexedMesh,
    comp_tris: list[int],
    b_faces: list[FaceInfo],
    b_edges: list[EdgeInfo],
    b_verts: list[VertexInfo],
    b_face_shapes: dict[str, Any],
) -> tuple[BodyInfo, TopoDS_Compound]:
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for fshape in b_face_shapes.values():
        builder.Add(compound, fshape)
    vert_idxs = {vi for ti in comp_tris for vi in mesh.triangles[ti]}
    bounds = _points_bounds([mesh.vertices[vi] for vi in vert_idxs])
    area = sum(mesh.areas[ti] for ti in comp_tris)
    centroid = _area_centroid(mesh, comp_tris)
    is_closed = _is_closed_component(mesh, comp_tris)
    volume = _signed_volume(mesh, comp_tris) if is_closed else None
    kind = "solid" if is_closed else "sheet"
    sig = _hash_signature("body", body_id, kind, area, volume, len(b_faces), len(b_edges))
    info = BodyInfo(
        body_id=body_id,
        index=index,
        name=f"{stem} {index}" if index > 1 else stem,
        color=_PALETTE[(index - 1) % len(_PALETTE)],
        kind=kind,
        bounds=bounds,
        volume=volume,
        surface_area=area,
        centroid=centroid,
        edge_ids=[e.edge_id for e in b_edges],
        face_ids=[f.face_id for f in b_faces],
        vertex_ids=[v.vertex_id for v in b_verts],
        triangle_count=len(comp_tris),
        signature=sig,
    )
    return info, compound


def _build_body_faces(
    mesh: _IndexedMesh,
    body_id: str,
    patches: list[list[int]],
) -> tuple[list[FaceInfo], dict[str, TopoDS_Face], dict[int, str]]:
    faces: list[FaceInfo] = []
    face_shapes: dict[str, TopoDS_Face] = {}
    tri_to_face: dict[int, str] = {}
    for f_idx, patch in enumerate(patches, start=1):
        face_id = f"{body_id}_face_{f_idx:03d}"
        for ti in patch:
            tri_to_face[ti] = face_id
        area = sum(mesh.areas[ti] for ti in patch)
        centroid = _area_centroid(mesh, patch)
        vert_idxs = sorted({vi for ti in patch for vi in mesh.triangles[ti]})
        pts = [mesh.vertices[vi] for vi in vert_idxs]
        bounds = _points_bounds(pts)
        fit = _classify_patch(mesh, patch, pts, centroid, bounds)
        sig = _hash_signature("face", face_id, fit.surface_type, area, centroid)
        faces.append(
            FaceInfo(
                face_id=face_id,
                body_id=body_id,
                index=f_idx,
                surface_type=fit.surface_type,
                area=area,
                centroid=centroid,
                bounds=bounds,
                normal=fit.normal,
                axis_origin=fit.axis_origin,
                axis_direction=fit.axis_direction,
                radius=fit.radius,
                semi_angle_rad=fit.semi_angle_rad,
                signature=sig,
            )
        )
        face_shapes[face_id] = _make_patch_face_shape(mesh, patch)
    return faces, face_shapes, tri_to_face


def _classify_patch(
    mesh: _IndexedMesh,
    patch: list[int],
    pts: list[Vector3],
    centroid: Vector3,
    bounds: BoundingBox,
) -> _PatchFit:
    diag = max(bounds.diagonal, 1.0e-3)
    norms = np.asarray([mesh.normals[ti] for ti in patch], dtype=np.float64)
    weights = np.asarray([mesh.areas[ti] for ti in patch], dtype=np.float64)
    mean_n = (norms * weights[:, None]).sum(axis=0)
    mean_mag = float(np.linalg.norm(mean_n))
    if mean_mag > 1.0e-9:
        n_unit = mean_n / mean_mag
        dots = norms @ n_unit
        p_arr = np.asarray(pts, dtype=np.float64)
        c_arr = np.asarray(centroid, dtype=np.float64)
        plane_dist = float(np.max(np.abs((p_arr - c_arr) @ n_unit)))
        if float(np.min(dots)) >= 0.99 and plane_dist <= max(0.05, 0.01 * diag):
            n_vec = (float(n_unit[0]), float(n_unit[1]), float(n_unit[2]))
            return _PatchFit("plane", normal=n_vec, axis_origin=centroid)
    if len(patch) >= 4:
        rev_fit = _fit_revolution_patch(norms, pts, centroid)
        if rev_fit is not None:
            return rev_fit
    return _PatchFit("bspline")


def _fit_revolution_patch(
    norms: np.ndarray,
    pts: list[Vector3],
    centroid: Vector3,
) -> _PatchFit | None:
    """Classify cylindrical or conical revolution patches via normal PCA and circle fit."""
    cov = (norms.T @ norms) / max(len(norms), 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    if eigvals[2] <= 1.0e-9:
        return None
    axis = eigvecs[:, 0]
    axis_vec = (float(axis[0]), float(axis[1]), float(axis[2]))
    dots = np.abs(norms @ axis)
    mean_dot = float(np.mean(dots))
    std_dot = float(np.std(dots))
    if eigvals[0] / eigvals[2] < 0.05 and eigvals[1] / eigvals[2] > 0.15:
        center, radius = _fit_circle_in_plane(np.asarray(pts, dtype=np.float64), axis)
        if radius is not None:
            return _PatchFit(
                "cylinder",
                axis_origin=center,
                axis_direction=axis_vec,
                radius=radius,
            )
    if std_dot < 0.06 and 0.08 < mean_dot < 0.96:
        semi_angle = math.asin(min(1.0, mean_dot))
        return _PatchFit(
            "cone",
            axis_origin=centroid,
            axis_direction=axis_vec,
            semi_angle_rad=semi_angle,
        )
    return None


def _fit_circle_in_plane(
    pts: np.ndarray,
    axis: np.ndarray,
) -> tuple[Vector3, float | None]:
    if len(pts) < 4:
        return (0.0, 0.0, 0.0), None
    u_ref = np.array([1.0, 0.0, 0.0]) if abs(axis[0]) < 0.85 else np.array([0.0, 1.0, 0.0])
    u = np.cross(axis, u_ref)
    u /= np.linalg.norm(u)
    v = np.cross(axis, u)
    uv = np.column_stack((pts @ u, pts @ v))
    a_mat = np.column_stack((2.0 * uv[:, 0], 2.0 * uv[:, 1], np.ones(len(uv))))
    b_vec = uv[:, 0] ** 2 + uv[:, 1] ** 2
    try:
        sol, _, _, _ = np.linalg.lstsq(a_mat, b_vec, rcond=None)
    except np.linalg.LinAlgError:
        return (0.0, 0.0, 0.0), None
    cx, cy = float(sol[0]), float(sol[1])
    radii = np.hypot(uv[:, 0] - cx, uv[:, 1] - cy)
    r_mean = float(np.mean(radii))
    if not math.isfinite(r_mean) or r_mean <= 1.0e-3:
        return (0.0, 0.0, 0.0), None
    if float(np.std(radii)) / r_mean > 0.08:
        return (0.0, 0.0, 0.0), None
    w_mean = float(np.mean(pts @ axis))
    center = cx * u + cy * v + w_mean * axis
    return (float(center[0]), float(center[1]), float(center[2])), r_mean


def _make_patch_face_shape(mesh: _IndexedMesh, patch: list[int]) -> TopoDS_Face:
    local_map: dict[int, int] = {}
    local_pts: list[Vector3] = []
    local_tris: list[tuple[int, int, int]] = []
    for ti in patch:
        tri = mesh.triangles[ti]
        ids: list[int] = []
        for vi in tri:
            lid = local_map.get(vi)
            if lid is None:
                lid = len(local_pts) + 1
                local_map[vi] = lid
                local_pts.append(mesh.vertices[vi])
            ids.append(lid)
        local_tris.append((ids[0], ids[1], ids[2]))
    poly = Poly_Triangulation(len(local_pts), len(local_tris), False)
    for idx, pt in enumerate(local_pts, start=1):
        poly.SetNode(idx, gp_Pnt(*pt))
    for idx, (a, b, c) in enumerate(local_tris, start=1):
        poly.SetTriangle(idx, Poly_Triangle(a, b, c))
    face = TopoDS_Face()
    builder = BRep_Builder()
    builder.MakeFace(face)
    builder.UpdateFace(face, poly)
    return face


def _collect_crease_segments(
    mesh: _IndexedMesh,
    comp_tris: list[int],
    tri_to_face: dict[int, str],
) -> list[tuple[int, int, tuple[str, ...]]]:
    tri_set = set(comp_tris)
    segs: list[tuple[int, int, tuple[str, ...]]] = []
    for (u, v), tris in mesh.edge_tris.items():
        inc = [ti for ti in tris if ti in tri_set]
        if not inc:
            continue
        fids = tuple(sorted({tri_to_face[ti] for ti in inc}))
        if len(inc) == 1 or len(fids) > 1:
            segs.append((u, v, fids))
    return segs


def _chain_crease_polylines(
    segs: list[tuple[int, int, tuple[str, ...]]],
) -> list[tuple[list[int], tuple[str, ...]]]:
    by_faces: dict[tuple[str, ...], list[tuple[int, int]]] = {}
    for u, v, fids in segs:
        by_faces.setdefault(fids, []).append((u, v))
    polylines: list[tuple[list[int], tuple[str, ...]]] = []
    for fids, edges in sorted(by_faces.items()):
        polylines.extend((chain, fids) for chain in _trace_chains(edges))
    return polylines


def _trace_chains(edges: list[tuple[int, int]]) -> list[list[int]]:
    adj: dict[int, list[int]] = {}
    for idx, (u, v) in enumerate(edges):
        adj.setdefault(u, []).append(idx)
        adj.setdefault(v, []).append(idx)
    used = [False] * len(edges)
    chains: list[list[int]] = []
    # Start from non-degree-2 junctions first, then remaining closed loops.
    starts = [v for v, inc in adj.items() if len(inc) != 2] + list(adj.keys())
    for start in starts:
        for e_idx in adj[start]:
            if used[e_idx]:
                continue
            used[e_idx] = True
            u, v = edges[e_idx]
            cur = v if u == start else u
            chain = [start, cur]
            while len(adj[cur]) == 2:
                nxt_idx = next((i for i in adj[cur] if not used[i]), None)
                if nxt_idx is None:
                    break
                used[nxt_idx] = True
                eu, ev = edges[nxt_idx]
                cur = ev if eu == cur else eu
                chain.append(cur)
                if cur == start:
                    break
            chains.append(chain)
    return chains


def _build_body_creases(
    mesh: _IndexedMesh,
    body_id: str,
    comp_tris: list[int],
    tri_to_face: dict[int, str],
    b_faces: list[FaceInfo],
) -> tuple[list[EdgeInfo], dict[str, TopoDS_Edge], list[VertexInfo], dict[str, Any]]:
    face_map = {f.face_id: f for f in b_faces}
    polylines = _chain_crease_polylines(_collect_crease_segments(mesh, comp_tris, tri_to_face))
    vert_map: dict[int, VertexInfo] = {}
    vert_shapes: dict[str, Any] = {}
    edges: list[EdgeInfo] = []
    edge_shapes: dict[str, TopoDS_Edge] = {}

    def _get_vertex(vi: int) -> VertexInfo:
        existing = vert_map.get(vi)
        if existing is not None:
            return existing
        v_id = f"{body_id}_vertex_{len(vert_map) + 1:03d}"
        pt = mesh.vertices[vi]
        vinfo = VertexInfo(v_id, body_id, len(vert_map) + 1, pt, signature=f"v:{v_id}")
        vert_map[vi] = vinfo
        vert_shapes[v_id] = BRepBuilderAPI_MakeVertex(gp_Pnt(*pt)).Vertex()
        return vinfo

    for e_idx, (chain, fids) in enumerate(polylines, start=1):
        edge_id = f"{body_id}_edge_{e_idx:03d}"
        pts = [mesh.vertices[vi] for vi in chain]
        end_verts = [_get_vertex(chain[0])]
        if chain[-1] != chain[0]:
            end_verts.append(_get_vertex(chain[-1]))
        v_ids = [v.vertex_id for v in end_verts]
        for v in end_verts:
            v.edge_ids.append(edge_id)
        for fid in fids:
            if fid in face_map:
                face_map[fid].edge_ids.append(edge_id)
        edge_info = _classify_edge(edge_id, body_id, e_idx, pts, list(fids), v_ids)
        edges.append(edge_info)
        edge_shapes[edge_id] = _make_polyline_edge_shape(pts)

    return edges, edge_shapes, list(vert_map.values()), vert_shapes


def _classify_edge(
    edge_id: str,
    body_id: str,
    index: int,
    pts: list[Vector3],
    face_ids: list[str],
    vertex_ids: list[str],
) -> EdgeInfo:
    length = sum(math.dist(a, b) for a, b in zip(pts, pts[1:], strict=False))
    midpoint = _polyline_midpoint(pts, length)
    endpoints = (pts[0], pts[-1])
    if len(pts) == 2 or _is_linear(pts, length):
        dx = pts[-1][0] - pts[0][0]
        dy = pts[-1][1] - pts[0][1]
        dz = pts[-1][2] - pts[0][2]
        mag = math.sqrt(dx * dx + dy * dy + dz * dz)
        axis = (dx / mag, dy / mag, dz / mag) if mag > 1.0e-12 else None
        return EdgeInfo(
            edge_id=edge_id,
            body_id=body_id,
            index=index,
            point_count=len(pts),
            length_hint=length,
            exact_length=length,
            curve_type="line",
            vertex_ids=vertex_ids,
            face_ids=face_ids,
            endpoints=endpoints,
            arc_length_midpoint=midpoint,
            center=pts[0],
            axis_direction=axis,
            signature=f"e:{edge_id}:line",
        )
    return EdgeInfo(
        edge_id=edge_id,
        body_id=body_id,
        index=index,
        point_count=len(pts),
        length_hint=length,
        exact_length=length,
        curve_type="bspline",
        vertex_ids=vertex_ids,
        face_ids=face_ids,
        endpoints=endpoints,
        arc_length_midpoint=midpoint,
        signature=f"e:{edge_id}:bspline",
    )


def _is_linear(pts: list[Vector3], length: float) -> bool:
    if length <= 1.0e-9:
        return True
    p0, p1 = np.asarray(pts[0]), np.asarray(pts[-1])
    d = p1 - p0
    d_norm = float(np.linalg.norm(d))
    if d_norm <= 1.0e-9:
        return False
    u = d / d_norm
    tol = max(0.02, 0.005 * length)
    for pt in pts[1:-1]:
        vec = np.asarray(pt) - p0
        perp = vec - float(np.dot(vec, u)) * u
        if float(np.linalg.norm(perp)) > tol:
            return False
    return True


def _polyline_midpoint(pts: list[Vector3], total: float) -> Vector3:
    if len(pts) < 2 or total <= 1.0e-12:
        return pts[0]
    target = total * 0.5
    walked = 0.0
    for a, b in zip(pts, pts[1:], strict=False):
        seg = math.dist(a, b)
        if walked + seg >= target and seg > 0.0:
            t = (target - walked) / seg
            return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t)
        walked += seg
    return pts[-1]


def _make_polyline_edge_shape(pts: list[Vector3]) -> TopoDS_Edge:
    if len(pts) == 2:
        return BRepBuilderAPI_MakeEdge(gp_Pnt(*pts[0]), gp_Pnt(*pts[1])).Edge()
    n = len(pts)
    poles = TColgp_Array1OfPnt(1, n)
    knots = TColStd_Array1OfReal(1, n)
    mults = TColStd_Array1OfInteger(1, n)
    for i, pt in enumerate(pts, start=1):
        poles.SetValue(i, gp_Pnt(*pt))
        knots.SetValue(i, float(i - 1))
        mults.SetValue(i, 2 if i in (1, n) else 1)
    curve = Geom_BSplineCurve(poles, knots, mults, 1)
    return BRepBuilderAPI_MakeEdge(curve).Edge()


def _is_closed_component(mesh: _IndexedMesh, comp_tris: list[int]) -> bool:
    tri_set = set(comp_tris)
    for tris in mesh.edge_tris.values():
        inc = sum(1 for ti in tris if ti in tri_set)
        if inc not in (0, 2):
            return False
    return True


def _signed_volume(mesh: _IndexedMesh, comp_tris: list[int]) -> float:
    total = 0.0
    for ti in comp_tris:
        ia, ib, ic = mesh.triangles[ti]
        a, b, c = mesh.vertices[ia], mesh.vertices[ib], mesh.vertices[ic]
        total += (
            a[0] * (b[1] * c[2] - b[2] * c[1])
            - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0])
        )
    return abs(total) / 6.0


def _area_centroid(mesh: _IndexedMesh, tri_indices: list[int]) -> Vector3:
    w_sum = 0.0
    cx = cy = cz = 0.0
    for ti in tri_indices:
        ia, ib, ic = mesh.triangles[ti]
        a, b, c = mesh.vertices[ia], mesh.vertices[ib], mesh.vertices[ic]
        w = mesh.areas[ti]
        cx += w * (a[0] + b[0] + c[0]) / 3.0
        cy += w * (a[1] + b[1] + c[1]) / 3.0
        cz += w * (a[2] + b[2] + c[2]) / 3.0
        w_sum += w
    if w_sum <= 1.0e-18:
        return (0.0, 0.0, 0.0)
    return (cx / w_sum, cy / w_sum, cz / w_sum)


def _points_bounds(pts: list[Vector3] | tuple[Vector3, ...]) -> BoundingBox:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    zs = [p[2] for p in pts]
    return BoundingBox((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))


def _hash_signature(*parts: object) -> str:
    payload = "|".join(str(p) for p in parts).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _file_sha256(path: Path, cancel_check: CancelCheck | None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            _raise_if_cancelled(cancel_check)
            digest.update(chunk)
    return digest.hexdigest()


def _raise_if_cancelled(cancel_check: CancelCheck | None) -> None:
    if cancel_check is not None and cancel_check():
        from .step_loader import StepLoadCancelled

        raise StepLoadCancelled("Mesh loading cancelled")


__all__ = [
    "DisplayMesh",
    "EdgeSummary",
    "FaceSummary",
    "SolidSummary",
    "get_source_mesh",
    "load_mesh_as_cad_model",
]
