"""STL / OBJ / 3MF triangle-mesh loader and planar mesh slicer.

轻量级三角网格导入与平面切片模块（零额外第三方依赖）：
- 支持二进制与 ASCII `.stl`、`.obj`、`.3mf`（含单位换算、组件层级与 3x4 变换矩阵）。
- 支持构建坐标系变换、层中截面/层顶 TCP 约定、偶奇孔洞层次树、稳定 region_id 与自适应缝合。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import struct
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from .algorithms.planar.region import PlanarRegion, PlanarSliceLayer

Vector2 = tuple[float, float]
Vector3 = tuple[float, float, float]
Triangle = tuple[Vector3, Vector3, Vector3]
Matrix4 = tuple[
    tuple[float, float, float, float],
    tuple[float, float, float, float],
    tuple[float, float, float, float],
    tuple[float, float, float, float],
]
SUPPORTED_MESH_SUFFIXES = (".stl", ".obj", ".3mf")
_EPS = 1.0e-7
_IDENTITY_4: Matrix4 = (
    (1.0, 0.0, 0.0, 0.0),
    (0.0, 1.0, 0.0, 0.0),
    (0.0, 0.0, 1.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
)
_3MF_UNIT_TO_MM: dict[str, float] = {
    "micron": 0.001,
    "micrometer": 0.001,
    "micrometre": 0.001,
    "millimeter": 1.0,
    "millimetre": 1.0,
    "centimeter": 10.0,
    "centimetre": 10.0,
    "inch": 25.4,
    "foot": 304.8,
    "meter": 1000.0,
    "metre": 1000.0,
}


@dataclass(frozen=True, slots=True)
class TriangleMesh:
    """Immutable triangle mesh in build coordinates (mm). / 构建坐标系下的三角网格。"""

    name: str
    triangles: tuple[Triangle, ...]
    bounds_min: Vector3
    bounds_max: Vector3

    @property
    def triangle_count(self) -> int:
        return len(self.triangles)

    @property
    def size_mm(self) -> Vector3:
        return (
            self.bounds_max[0] - self.bounds_min[0],
            self.bounds_max[1] - self.bounds_min[1],
            self.bounds_max[2] - self.bounds_min[2],
        )


@dataclass(frozen=True, slots=True)
class _MeshObject3MF:
    mesh_tris: tuple[Triangle, ...] = ()
    components: tuple[tuple[str, Matrix4], ...] = ()


@dataclass(frozen=True, slots=True)
class _LoopInfo:
    points: tuple[Vector3, ...]
    area2: float
    bbox: tuple[float, float, float, float]
    centroid: Vector2


@dataclass(frozen=True, slots=True)
class _TrackedRegion:
    region_id: str
    centroid: Vector2
    span: float


def load_mesh(path: str | Path) -> TriangleMesh:
    """Load a triangle mesh from `.stl`, `.obj`, or `.3mf`. / 加载 STL/OBJ/3MF 网格文件。"""
    file_path = Path(path)
    suffix = file_path.suffix.lower()
    if suffix not in SUPPORTED_MESH_SUFFIXES:
        raise ValueError(f"unsupported mesh format: {suffix} (expected {SUPPORTED_MESH_SUFFIXES})")
    if not file_path.is_file():
        raise FileNotFoundError(str(file_path))
    if suffix == ".stl":
        tris = _load_stl(file_path)
    elif suffix == ".obj":
        tris = _load_obj(file_path)
    else:
        tris = _load_3mf(file_path)
    if not tris:
        raise ValueError(f"mesh contains no triangles: {file_path.name}")
    bmin, bmax = _compute_bounds(tris)
    return TriangleMesh(file_path.stem, tuple(tris), bmin, bmax)


def _load_stl(path: Path) -> list[Triangle]:
    """Read binary or ASCII STL. / 读取二进制或文本格式 STL。"""
    data = path.read_bytes()
    if len(data) >= 84:
        tri_count = struct.unpack_from("<I", data, 80)[0]
        if 84 + tri_count * 50 == len(data):
            return _parse_binary_stl(data, tri_count)
    return _parse_ascii_stl(data)


def _parse_binary_stl(data: bytes, tri_count: int) -> list[Triangle]:
    tris: list[Triangle] = []
    offset = 84
    for _ in range(tri_count):
        vals = struct.unpack_from("<9f", data, offset + 12)
        tris.append(
            (
                (float(vals[0]), float(vals[1]), float(vals[2])),
                (float(vals[3]), float(vals[4]), float(vals[5])),
                (float(vals[6]), float(vals[7]), float(vals[8])),
            )
        )
        offset += 50
    return tris


def _parse_ascii_stl(data: bytes) -> list[Triangle]:
    verts: list[Vector3] = []
    tris: list[Triangle] = []
    for raw in data.decode("utf-8", errors="ignore").splitlines():
        parts = raw.strip().split()
        if len(parts) == 4 and parts[0].lower() == "vertex":
            verts.append((float(parts[1]), float(parts[2]), float(parts[3])))
            if len(verts) == 3:
                tris.append((verts[0], verts[1], verts[2]))
                verts.clear()
    return tris


def _load_obj(path: Path) -> list[Triangle]:
    """Read Wavefront OBJ vertices and triangulate polygon faces. / 读取 OBJ 并三角化多边形面。"""
    vertices: list[Vector3] = []
    tris: list[Triangle] = []
    for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if line.startswith("v "):
            parts = line.split()
            if len(parts) >= 4:
                vertices.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif line.startswith("f "):
            idxs = [
                (r - 1 if r > 0 else len(vertices) + r)
                for token in line.split()[1:]
                for r in (int(token.split("/")[0]),)
            ]
            for i in range(1, len(idxs) - 1):
                tris.append((vertices[idxs[0]], vertices[idxs[i]], vertices[idxs[i + 1]]))
    return tris


def _local_tag(element: ET.Element) -> str:
    tag = element.tag
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _load_3mf(path: Path) -> list[Triangle]:
    """Read 3MF archive honoring unit scale, build items, components, and transforms."""
    with zipfile.ZipFile(path, "r") as zf:
        model_names = [n for n in zf.namelist() if n.lower().endswith(".model")]
        if not model_names:
            raise ValueError("3MF archive contains no .model XML payload")
        # Prefer standard 3D/3dmodel.model when multiple .model payloads exist.
        primary = next(
            (n for n in model_names if n.lower().endswith("3dmodel.model")),
            model_names[0],
        )
        root = ET.fromstring(zf.read(primary))
    unit_name = (root.attrib.get("unit") or "millimeter").strip().lower()
    if unit_name not in _3MF_UNIT_TO_MM:
        raise ValueError(f"unsupported 3MF unit: {unit_name!r}")
    unit_scale = _3MF_UNIT_TO_MM[unit_name]
    objects, build_items = _parse_3mf_model(root)
    tris: list[Triangle] = []
    if build_items:
        for obj_id, item_mat in build_items:
            _emit_3mf_object(objects, obj_id, item_mat, tris, frozenset())
    else:
        for obj_id in objects:
            _emit_3mf_object(objects, obj_id, _IDENTITY_4, tris, frozenset())
    if unit_scale != 1.0:
        return [_scale_triangle(tri, unit_scale) for tri in tris]
    return tris


def _parse_3mf_model(
    root: ET.Element,
) -> tuple[dict[str, _MeshObject3MF], list[tuple[str, Matrix4]]]:
    objects: dict[str, _MeshObject3MF] = {}
    build_items: list[tuple[str, Matrix4]] = []
    for child in root:
        kind = _local_tag(child)
        if kind == "resources":
            for obj_el in child:
                if _local_tag(obj_el) != "object":
                    continue
                obj_id = obj_el.attrib.get("id", "")
                if obj_id:
                    objects[obj_id] = _parse_3mf_object(obj_el)
        elif kind == "build":
            for item_el in child:
                if _local_tag(item_el) != "item":
                    continue
                obj_id = item_el.attrib.get("objectid", "")
                if obj_id:
                    mat = _parse_3mf_transform(item_el.attrib.get("transform"))
                    build_items.append((obj_id, mat))
    return objects, build_items


def _parse_3mf_object(obj_el: ET.Element) -> _MeshObject3MF:
    mesh_tris: list[Triangle] = []
    components: list[tuple[str, Matrix4]] = []
    for child in obj_el:
        kind = _local_tag(child)
        if kind == "mesh":
            mesh_tris.extend(_parse_3mf_mesh(child))
        elif kind == "components":
            for comp_el in child:
                if _local_tag(comp_el) != "component":
                    continue
                comp_id = comp_el.attrib.get("objectid", "")
                if comp_id:
                    mat = _parse_3mf_transform(comp_el.attrib.get("transform"))
                    components.append((comp_id, mat))
    return _MeshObject3MF(tuple(mesh_tris), tuple(components))


def _parse_3mf_mesh(mesh_el: ET.Element) -> list[Triangle]:
    verts: list[Vector3] = []
    tris: list[Triangle] = []
    for child in mesh_el:
        kind = _local_tag(child)
        if kind == "vertices":
            for v in child:
                verts.append((float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])))
        elif kind == "triangles":
            for t in child:
                tris.append(
                    (
                        verts[int(t.attrib["v1"])],
                        verts[int(t.attrib["v2"])],
                        verts[int(t.attrib["v3"])],
                    )
                )
    return tris


def _parse_3mf_transform(raw: str | None) -> Matrix4:
    """Parse 3MF 12-float affine matrix in row-vector form: p' = [x y z 1] * M."""
    if not raw or not raw.strip():
        return _IDENTITY_4
    vals = [float(tok) for tok in raw.split()]
    if len(vals) != 12:
        raise ValueError(f"3MF transform must contain 12 numbers, got {len(vals)}")
    return (
        (vals[0], vals[1], vals[2], 0.0),
        (vals[3], vals[4], vals[5], 0.0),
        (vals[6], vals[7], vals[8], 0.0),
        (vals[9], vals[10], vals[11], 1.0),
    )


def _mul_row_matrix4(left: Matrix4, right: Matrix4) -> Matrix4:
    """Row-vector matrix composition: (p * left) * right = p * (left @ right)."""
    return tuple(  # type: ignore[return-value]
        tuple(sum(left[r][k] * right[k][c] for k in range(4)) for c in range(4))
        for r in range(4)
    )


def _det3_row(mat: Matrix4) -> float:
    return (
        mat[0][0] * (mat[1][1] * mat[2][2] - mat[1][2] * mat[2][1])
        - mat[0][1] * (mat[1][0] * mat[2][2] - mat[1][2] * mat[2][0])
        + mat[0][2] * (mat[1][0] * mat[2][1] - mat[1][1] * mat[2][0])
    )


def _apply_row_matrix(point: Vector3, mat: Matrix4) -> Vector3:
    x, y, z = point
    return (
        x * mat[0][0] + y * mat[1][0] + z * mat[2][0] + mat[3][0],
        x * mat[0][1] + y * mat[1][1] + z * mat[2][1] + mat[3][1],
        x * mat[0][2] + y * mat[1][2] + z * mat[2][2] + mat[3][2],
    )


def _emit_3mf_object(
    objects: dict[str, _MeshObject3MF],
    obj_id: str,
    world_mat: Matrix4,
    out_tris: list[Triangle],
    visited: frozenset[str],
) -> None:
    if obj_id in visited:
        raise ValueError(f"cyclic 3MF component reference involving object {obj_id!r}")
    obj = objects.get(obj_id)
    if obj is None:
        return
    next_visited = visited | {obj_id}
    if obj.mesh_tris:
        flip = _det3_row(world_mat) < 0.0
        for a, b, c in obj.mesh_tris:
            pa = _apply_row_matrix(a, world_mat)
            pb = _apply_row_matrix(b, world_mat)
            pc = _apply_row_matrix(c, world_mat)
            out_tris.append((pa, pc, pb) if flip else (pa, pb, pc))
    for comp_id, comp_mat in obj.components:
        _emit_3mf_object(
            objects,
            comp_id,
            _mul_row_matrix4(comp_mat, world_mat),
            out_tris,
            next_visited,
        )


def _scale_triangle(tri: Triangle, factor: float) -> Triangle:
    return tuple((p[0] * factor, p[1] * factor, p[2] * factor) for p in tri)  # type: ignore[return-value]


def _compute_bounds(tris: list[Triangle] | tuple[Triangle, ...]) -> tuple[Vector3, Vector3]:
    xs = [p[0] for tri in tris for p in tri]
    ys = [p[1] for tri in tris for p in tri]
    zs = [p[2] for tri in tris for p in tri]
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def _transform_triangles(triangles: tuple[Triangle, ...], transform: Any) -> tuple[Triangle, ...]:
    """Transform vertices into Build CS using a RigidTransform or 4x4 column-vector matrix."""
    if transform is None:
        return triangles
    if hasattr(transform, "transform_point") and callable(transform.transform_point):
        def _apply_rt(p: Vector3) -> Vector3:
            res = transform.transform_point(p)
            return (float(res[0]), float(res[1]), float(res[2]))

        return tuple((_apply_rt(t[0]), _apply_rt(t[1]), _apply_rt(t[2])) for t in triangles)
    mat = transform.tolist() if hasattr(transform, "tolist") else transform
    rows = tuple(tuple(float(c) for c in row) for row in mat)
    if len(rows) != 4 or any(len(row) != 4 for row in rows):
        raise ValueError("transform must be a RigidTransform or 4x4 matrix")

    def _xform(p: Vector3) -> Vector3:
        x, y, z = p
        return (
            rows[0][0] * x + rows[0][1] * y + rows[0][2] * z + rows[0][3],
            rows[1][0] * x + rows[1][1] * y + rows[1][2] * z + rows[1][3],
            rows[2][0] * x + rows[2][1] * y + rows[2][2] * z + rows[2][3],
        )

    return tuple((_xform(t[0]), _xform(t[1]), _xform(t[2])) for t in triangles)


def slice_mesh_planar(
    mesh: TriangleMesh,
    layer_height_mm: float,
    transform: Any = None,
    *,
    nozzle_diameter_mm: float = 0.4,
) -> tuple[PlanarSliceLayer, ...]:
    """Slice *mesh* in Build CS with horizontal planes into PlanarSliceLayer contours.

    Cross-sections are cut at mid-slab ``z_cut = z_min + (k + 0.5) * h`` while output
    layers report TCP top height ``z_mm = z_min + (k + 1.0) * h``.
    """
    if not math.isfinite(layer_height_mm) or layer_height_mm <= 0.0:
        raise ValueError("layer_height_mm must be finite and positive")
    if not math.isfinite(nozzle_diameter_mm) or nozzle_diameter_mm <= 0.0:
        raise ValueError("nozzle_diameter_mm must be finite and positive")
    tris = _transform_triangles(mesh.triangles, transform)
    bmin, bmax = _compute_bounds(tris)
    z_min, z_max = bmin[2], bmax[2]
    count = max(1, int(math.floor((z_max - z_min) / layer_height_mm)))
    gap_tol = max(0.05, 0.25 * nozzle_diameter_mm)

    layers: list[PlanarSliceLayer] = []
    prev_tracked: list[_TrackedRegion] = []
    next_id = 0
    for idx in range(count):
        z_cut = z_min + (idx + 0.5) * layer_height_mm
        z_tcp = z_min + (idx + 1.0) * layer_height_mm
        segments = _intersect_mesh_z(tris, z_cut)
        loops = _stitch_segments_2d(segments, z_tcp, gap_tol=gap_tol)
        regions, prev_tracked, next_id = _loops_to_regions(loops, prev_tracked, next_id)
        if regions:
            layers.append(PlanarSliceLayer(f"layer-{idx + 1:05d}", z_tcp, tuple(regions)))
    return tuple(layers)


def _intersect_mesh_z(
    triangles: tuple[Triangle, ...],
    z: float,
) -> list[tuple[Vector2, Vector2]]:
    """Collect horizontal intersection segments of all triangles at height *z*."""
    segs: list[tuple[Vector2, Vector2]] = []
    for tri in triangles:
        pts: list[Vector2] = []
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            za, zb = a[2] - z, b[2] - z
            if (za <= 0.0 < zb) or (zb <= 0.0 < za):
                t = -za / (zb - za)
                pts.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        if len(pts) == 2 and math.dist(pts[0], pts[1]) > _EPS:
            segs.append((pts[0], pts[1]))
    return segs


def _find_best_segment(
    remaining: list[tuple[Vector2, Vector2]],
    tail: Vector2,
    tight_tol: float,
    gap_tol: float,
) -> tuple[int, float, bool] | None:
    """Find best next segment index; prefer exact tight matches before adaptive gap repair."""
    best_tight: tuple[int, float, bool] | None = None
    best_loose: tuple[int, float, bool] | None = None
    for i, (s0, s1) in enumerate(remaining):
        d0 = math.dist(tail, s0)
        d1 = math.dist(tail, s1)
        dist, flip = (d0, False) if d0 <= d1 else (d1, True)
        if dist <= tight_tol and (best_tight is None or dist < best_tight[1]):
            best_tight = (i, dist, flip)
        elif dist <= gap_tol and (best_loose is None or dist < best_loose[1]):
            best_loose = (i, dist, flip)
    return best_tight if best_tight is not None else best_loose


def _stitch_segments_2d(
    segments: list[tuple[Vector2, Vector2]],
    z: float,
    *,
    gap_tol: float = 0.1,
) -> list[tuple[Vector3, ...]]:
    """Chain unordered 2D segments into closed loops with adaptive gap stitching."""
    tight_tol = 1.0e-4
    remaining = list(segments)
    loops: list[tuple[Vector3, ...]] = []
    while remaining:
        a, b = remaining.pop()
        chain = [a, b]
        _extend_chain(chain, remaining, tight_tol, gap_tol)
        if len(chain) >= 3 and math.dist(chain[0], chain[-1]) <= gap_tol:
            if chain[-1] != chain[0]:
                chain.append(chain[0])
            if len(chain) >= 4:
                loops.append(tuple((p[0], p[1], z) for p in chain))
    return loops


def _extend_chain(
    chain: list[Vector2],
    remaining: list[tuple[Vector2, Vector2]],
    tight_tol: float,
    gap_tol: float,
) -> None:
    while remaining:
        tail = chain[-1]
        close_dist = math.dist(tail, chain[0])
        if len(chain) >= 3 and close_dist <= tight_tol:
            chain[-1] = chain[0]
            return
        match = _find_best_segment(remaining, tail, tight_tol, gap_tol)
        if match is None:
            return
        idx, dist, flip = match
        if len(chain) >= 3 and close_dist <= gap_tol and close_dist <= dist:
            chain[-1] = chain[0]
            return
        s0, s1 = remaining.pop(idx)
        chain.append(s0 if flip else s1)


def _signed_area2(loop: tuple[Vector3, ...]) -> float:
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(loop, loop[1:], strict=False))


def _polygon_centroid(loop: tuple[Vector3, ...], area2: float) -> Vector2:
    if abs(area2) <= _EPS:
        pts = loop[:-1]
        return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    cx = sum(
        (a[0] + b[0]) * (a[0] * b[1] - b[0] * a[1]) for a, b in zip(loop, loop[1:], strict=False)
    )
    cy = sum(
        (a[1] + b[1]) * (a[0] * b[1] - b[0] * a[1]) for a, b in zip(loop, loop[1:], strict=False)
    )
    denom = 3.0 * area2
    return (cx / denom, cy / denom)


def _point_in_loop(point: Vector2, loop: tuple[Vector3, ...]) -> bool:
    """Ray-casting point-in-polygon test in XY plane."""
    px, py = point
    inside = False
    for a, b in zip(loop, loop[1:], strict=False):
        ay, by = a[1], b[1]
        if (ay > py) != (by > py):
            x_hit = a[0] + (py - ay) * (b[0] - a[0]) / (by - ay)
            if px < x_hit:
                inside = not inside
    return inside


def _build_loop_infos(loops: list[tuple[Vector3, ...]]) -> list[_LoopInfo]:
    infos: list[_LoopInfo] = []
    for loop in loops:
        area2 = _signed_area2(loop)
        if abs(area2) <= _EPS:
            continue
        xs = [p[0] for p in loop]
        ys = [p[1] for p in loop]
        bbox = (min(xs), min(ys), max(xs), max(ys))
        infos.append(_LoopInfo(loop, area2, bbox, _polygon_centroid(loop, area2)))
    return infos


def _containment_parents(infos: list[_LoopInfo]) -> tuple[list[int], list[int | None]]:
    """Compute nesting depth and immediate enclosing parent using even-odd containment."""
    n = len(infos)
    enclosers: list[list[int]] = [[] for _ in range(n)]
    for i in range(n):
        probe = (infos[i].points[0][0], infos[i].points[0][1])
        ai = abs(infos[i].area2)
        for j in range(n):
            if i == j or abs(infos[j].area2) <= ai + _EPS:
                continue
            bx0, by0, bx1, by1 = infos[j].bbox
            if not (bx0 - _EPS <= probe[0] <= bx1 + _EPS and by0 - _EPS <= probe[1] <= by1 + _EPS):
                continue
            if _point_in_loop(probe, infos[j].points):
                enclosers[i].append(j)
    depths = [len(enc) for enc in enclosers]
    parents: list[int | None] = [
        min(enc, key=lambda j: abs(infos[j].area2)) if enc else None for enc in enclosers
    ]
    return depths, parents


def _assign_stable_ids(
    candidates: list[tuple[Vector2, float, tuple[Vector3, ...], tuple[tuple[Vector3, ...], ...]]],
    prev_tracked: list[_TrackedRegion],
    next_id: int,
) -> tuple[list[PlanarRegion], list[_TrackedRegion], int]:
    """Match current outer regions to prior layer centroids for deterministic region_ids."""
    ordered = sorted(candidates, key=lambda item: (round(item[0][0], 3), round(item[0][1], 3)))
    used_prev: set[int] = set()
    regions: list[PlanarRegion] = []
    tracked: list[_TrackedRegion] = []
    for centroid, span, outer, holes in ordered:
        best_idx: int | None = None
        best_dist = float("inf")
        for p_idx, prev in enumerate(prev_tracked):
            if p_idx in used_prev:
                continue
            dist = math.dist(centroid, prev.centroid)
            limit = max(2.0, 0.75 * max(prev.span, span))
            if dist <= limit and dist < best_dist:
                best_idx, best_dist = p_idx, dist
        if best_idx is not None:
            used_prev.add(best_idx)
            rid = prev_tracked[best_idx].region_id
        else:
            rid = f"mesh-r{next_id}"
            next_id += 1
        regions.append(PlanarRegion(rid, outer, holes))
        tracked.append(_TrackedRegion(rid, centroid, span))
    return regions, tracked, next_id


def _loops_to_regions(
    loops: list[tuple[Vector3, ...]],
    prev_tracked: list[_TrackedRegion],
    next_id: int,
) -> tuple[list[PlanarRegion], list[_TrackedRegion], int]:
    """Build even-odd oriented outer/hole PlanarRegions with stable region_ids."""
    infos = _build_loop_infos(loops)
    if not infos:
        return [], [], next_id
    depths, parents = _containment_parents(infos)
    holes_by_outer: dict[int, list[tuple[Vector3, ...]]] = {}
    for i, parent in enumerate(parents):
        if depths[i] % 2 == 1 and parent is not None:
            cw = infos[i].points if infos[i].area2 < 0.0 else tuple(reversed(infos[i].points))
            holes_by_outer.setdefault(parent, []).append(cw)

    candidates: list[
        tuple[Vector2, float, tuple[Vector3, ...], tuple[tuple[Vector3, ...], ...]]
    ] = []
    for i, info in enumerate(infos):
        if depths[i] % 2 != 0:
            continue
        ccw = info.points if info.area2 > 0.0 else tuple(reversed(info.points))
        bx0, by0, bx1, by1 = info.bbox
        span = math.hypot(bx1 - bx0, by1 - by0)
        candidates.append((info.centroid, span, ccw, tuple(holes_by_outer.get(i, ()))))
    return _assign_stable_ids(candidates, prev_tracked, next_id)


__all__ = [
    "SUPPORTED_MESH_SUFFIXES",
    "TriangleMesh",
    "load_mesh",
    "slice_mesh_planar",
]
