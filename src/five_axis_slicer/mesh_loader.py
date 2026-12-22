"""Lightweight STL / OBJ / 3MF triangle-mesh loader and planar mesh slicer.

轻量级三角网格导入与平面切片模块（零额外第三方依赖）：
- 支持二进制与 ASCII `.stl`、`.obj`、`.3mf` 网格文件读取 / Loads binary & ASCII STL, OBJ, 3MF.
- 提供网格边界盒计算与水平等高线切片 / Computes bounds and slices triangle meshes into PlanarSliceLayer.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import struct
import xml.etree.ElementTree as ET
import zipfile

from .algorithms.planar.region import PlanarRegion, PlanarSliceLayer

Vector3 = tuple[float, float, float]
Triangle = tuple[Vector3, Vector3, Vector3]
SUPPORTED_MESH_SUFFIXES = (".stl", ".obj", ".3mf")
_EPS = 1.0e-7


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
            tris: list[Triangle] = []
            offset = 84
            for _ in range(tri_count):
                # Skip 12-byte facet normal, read 3 vertices (9 floats), skip 2-byte attr.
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
    # Fallback to ASCII STL / 回退到 ASCII STL 解析
    verts: list[Vector3] = []
    tris = []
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
            idxs = []
            for token in line.split()[1:]:
                raw_idx = int(token.split("/")[0])
                idxs.append(raw_idx - 1 if raw_idx > 0 else len(vertices) + raw_idx)
            for i in range(1, len(idxs) - 1):
                tris.append((vertices[idxs[0]], vertices[idxs[i]], vertices[idxs[i + 1]]))
    return tris


def _load_3mf(path: Path) -> list[Triangle]:
    """Read triangles from a 3MF ZIP archive (`3D/3dmodel.model`). / 读取 3MF 压缩包中的网格。"""
    tris: list[Triangle] = []
    with zipfile.ZipFile(path, "r") as zf:
        model_names = [n for n in zf.namelist() if n.lower().endswith(".model")]
        if not model_names:
            raise ValueError("3MF archive contains no .model XML payload")
        root = ET.fromstring(zf.read(model_names[0]))
    for mesh_el in root.iter():
        if not mesh_el.tag.endswith("mesh"):
            continue
        verts: list[Vector3] = []
        for child in mesh_el:
            if child.tag.endswith("vertices"):
                for v in child:
                    verts.append((float(v.attrib["x"]), float(v.attrib["y"]), float(v.attrib["z"])))
            elif child.tag.endswith("triangles"):
                for t in child:
                    tris.append(
                        (verts[int(t.attrib["v1"])], verts[int(t.attrib["v2"])], verts[int(t.attrib["v3"])])
                    )
    return tris


def _compute_bounds(tris: list[Triangle]) -> tuple[Vector3, Vector3]:
    xs = [p[0] for tri in tris for p in tri]
    ys = [p[1] for tri in tris for p in tri]
    zs = [p[2] for tri in tris for p in tri]
    return (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))


def slice_mesh_planar(
    mesh: TriangleMesh,
    layer_height_mm: float,
) -> tuple[PlanarSliceLayer, ...]:
    """Slice *mesh* with horizontal Z planes into closed PlanarSliceLayer contours.
    按固定层高对三角网格进行水平平面切片，提取闭合二维轮廓用于平面刀路生成。
    """
    if not math.isfinite(layer_height_mm) or layer_height_mm <= 0.0:
        raise ValueError("layer_height_mm must be finite and positive")
    z_min, z_max = mesh.bounds_min[2], mesh.bounds_max[2]
    count = max(1, int(math.floor((z_max - z_min) / layer_height_mm)))
    layers: list[PlanarSliceLayer] = []
    for idx in range(count):
        z = z_min + (idx + 0.5) * layer_height_mm
        segments = _intersect_mesh_z(mesh.triangles, z)
        loops = _stitch_segments_2d(segments, z)
        regions = _loops_to_regions(loops, idx)
        if regions:
            layers.append(PlanarSliceLayer(f"layer-{idx + 1:05d}", z, tuple(regions)))
    return tuple(layers)


def _intersect_mesh_z(
    triangles: tuple[Triangle, ...],
    z: float,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Collect horizontal intersection segments of all triangles at height *z*. / 求网格在 Z 平面的截交线段。"""
    segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for tri in triangles:
        pts: list[tuple[float, float]] = []
        for a, b in ((tri[0], tri[1]), (tri[1], tri[2]), (tri[2], tri[0])):
            za, zb = a[2] - z, b[2] - z
            if (za <= 0.0 < zb) or (zb <= 0.0 < za):
                t = -za / (zb - za)
                pts.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
        if len(pts) == 2 and math.dist(pts[0], pts[1]) > _EPS:
            segs.append((pts[0], pts[1]))
    return segs


def _stitch_segments_2d(
    segments: list[tuple[tuple[float, float], tuple[float, float]]],
    z: float,
) -> list[tuple[Vector3, ...]]:
    """Chain unordered 2D intersection segments into closed loops. / 将无序截交线段首尾拼接为闭合轮廓。"""
    remaining = list(segments)
    loops: list[tuple[Vector3, ...]] = []
    while remaining:
        a, b = remaining.pop()
        chain = [a, b]
        while True:
            tail = chain[-1]
            match_idx = next(
                (
                    i
                    for i, (s0, s1) in enumerate(remaining)
                    if math.dist(tail, s0) <= 1.0e-4 or math.dist(tail, s1) <= 1.0e-4
                ),
                None,
            )
            if match_idx is None:
                break
            s0, s1 = remaining.pop(match_idx)
            nxt = s1 if math.dist(tail, s0) <= math.dist(tail, s1) else s0
            chain.append(nxt)
            if math.dist(nxt, chain[0]) <= 1.0e-4:
                break
        if len(chain) >= 4 and math.dist(chain[0], chain[-1]) <= 1.0e-3:
            chain[-1] = chain[0]
            loops.append(tuple((p[0], p[1], z) for p in chain))
    return loops


def _loops_to_regions(loops: list[tuple[Vector3, ...]], layer_idx: int) -> list[PlanarRegion]:
    """Orient closed loops CCW and build PlanarRegion entries. / 规范化逆时针轮廓并构建切片区域。"""
    regions: list[PlanarRegion] = []
    for r_idx, loop in enumerate(loops):
        area2 = sum(
            a[0] * b[1] - b[0] * a[1]
            for a, b in zip(loop, loop[1:], strict=False)
        )
        if abs(area2) <= _EPS:
            continue
        ccw = loop if area2 > 0.0 else tuple(reversed(loop))
        regions.append(PlanarRegion(f"mesh-l{layer_idx}-r{r_idx}", ccw, ()))
    return regions


__all__ = [
    "SUPPORTED_MESH_SUFFIXES",
    "TriangleMesh",
    "load_mesh",
    "slice_mesh_planar",
]
