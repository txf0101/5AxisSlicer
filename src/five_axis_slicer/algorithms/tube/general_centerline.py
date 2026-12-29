"""General centerline tracing and multi-edge port fitting for arbitrary tubes.

Supports CAD B-spline swept elbows, tapered reducers, filleted elbows, split
port edges, and triangle-mesh tubes whenever analytical cylinder/torus face
chaining does not classify the entire wall.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
from typing import TYPE_CHECKING

import numpy as np

from ...models import CadModel, EdgeInfo, Vector3

if TYPE_CHECKING:
    from .geometry import CenterlinePrimitive


class GeneralCenterlineError(ValueError):
    """Raised when general centerline tracing cannot recover a valid axis."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = str(code)
        self.detail = str(detail)
        super().__init__(f"{self.code}: {self.detail}")


@dataclass(frozen=True, slots=True)
class SectionStation:
    """One cross-section station with a Bishop parallel-transport frame."""

    distance_mm: float
    origin: Vector3
    tangent: Vector3
    normal: Vector3
    binormal: Vector3
    outer_radius_mm: float
    inner_radius_mm: float
    outer_contour: tuple[Vector3, ...] = ()
    inner_contour: tuple[Vector3, ...] = ()


@dataclass(frozen=True, slots=True)
class GeneralCenterline:
    """Smoothed C1 centerline curve with Bishop frames and local wall radii."""

    stations: tuple[SectionStation, ...]
    total_length_mm: float
    outer_radius_mm: float
    inner_radius_mm: float
    is_variable_radius: bool = False
    spline: object | None = None

    def point_tangent_at(self, distance_mm: float) -> tuple[Vector3, Vector3]:
        s = min(self.total_length_mm, max(0.0, float(distance_mm)))
        if len(self.stations) == 1:
            st = self.stations[0]
            return st.origin, st.tangent
        left, right, alpha = _bracket_station(self.stations, s)
        origin = _lerp_vec(left.origin, right.origin, alpha)
        tangent = _unit_vec(_lerp_vec(left.tangent, right.tangent, alpha))
        return origin, tangent

    def radii_at(self, distance_mm: float) -> tuple[float, float]:
        s = min(self.total_length_mm, max(0.0, float(distance_mm)))
        if len(self.stations) == 1:
            st = self.stations[0]
            return st.outer_radius_mm, st.inner_radius_mm
        left, right, alpha = _bracket_station(self.stations, s)
        outer_r = left.outer_radius_mm + alpha * (right.outer_radius_mm - left.outer_radius_mm)
        inner_r = left.inner_radius_mm + alpha * (right.inner_radius_mm - left.inner_radius_mm)
        return outer_r, inner_r

    def frame_at(self, distance_mm: float) -> SectionStation:
        s = min(self.total_length_mm, max(0.0, float(distance_mm)))
        if len(self.stations) == 1:
            return self.stations[0]
        left, right, alpha = _bracket_station(self.stations, s)
        origin = _lerp_vec(left.origin, right.origin, alpha)
        tangent = _unit_vec(_lerp_vec(left.tangent, right.tangent, alpha))
        normal_raw = _lerp_vec(left.normal, right.normal, alpha)
        normal = _project_orthogonal_unit(normal_raw, tangent)
        binormal = _cross(tangent, normal)
        outer_r = left.outer_radius_mm + alpha * (right.outer_radius_mm - left.outer_radius_mm)
        inner_r = left.inner_radius_mm + alpha * (right.inner_radius_mm - left.inner_radius_mm)
        return SectionStation(s, origin, tangent, normal, binormal, outer_r, inner_r)

    def as_primitives(
        self, source_face_id: str = "general_centerline"
    ) -> tuple[CenterlinePrimitive, ...]:
        from .geometry import CenterlinePrimitive

        primitives: list[CenterlinePrimitive] = []
        for left, right in zip(self.stations, self.stations[1:]):
            length = math.dist(left.origin, right.origin)
            if length <= 1.0e-9:
                continue
            primitives.append(
                CenterlinePrimitive("line", left.origin, right.origin, length, source_face_id)
            )
        if not primitives:
            raise GeneralCenterlineError("tube.general_centerline_empty", "no non-zero spans")
        return tuple(primitives)


def fit_circle_from_points(
    points: Sequence[Vector3],
    *,
    plane_normal: Vector3 | None = None,
) -> tuple[Vector3, Vector3, float]:
    """Fit a 3D circle to coplanar samples using SVD plane + Kasa least squares."""
    arr = np.asarray(points, dtype=np.float64)
    if arr.ndim != 2 or arr.shape[1] != 3 or arr.shape[0] < 3:
        raise GeneralCenterlineError("tube.port_fit_insufficient_points", f"got {len(points)}")
    centroid = arr.mean(axis=0)
    centered = arr - centroid
    u_vec, v_vec, normal = _plane_axes_from_points(centered, plane_normal)
    x = centered @ u_vec
    y = centered @ v_vec
    mat = np.column_stack((2.0 * x, 2.0 * y, np.ones_like(x)))
    rhs = x * x + y * y
    solution, _res, rank, _sv = np.linalg.lstsq(mat, rhs, rcond=None)
    if rank < 3 or not np.all(np.isfinite(solution)):
        raise GeneralCenterlineError("tube.port_fit_degenerate", "points are collinear")
    cx, cy, c0 = float(solution[0]), float(solution[1]), float(solution[2])
    r_sq = c0 + cx * cx + cy * cy
    if r_sq <= 1.0e-12:
        raise GeneralCenterlineError("tube.port_fit_degenerate", "non-positive radius squared")
    center = centroid + cx * u_vec + cy * v_vec
    return (
        (float(center[0]), float(center[1]), float(center[2])),
        (float(normal[0]), float(normal[1]), float(normal[2])),
        math.sqrt(r_sq),
    )


def port_circle_from_edges(
    model: CadModel,
    edge_ids: Sequence[str],
    *,
    sample_segments: int = 24,
    plane_normal: Vector3 | None = None,
) -> tuple[Vector3, Vector3, float] | None:
    """Sample all edges in a port wire/loop and fit a single circular port."""
    samples: list[Vector3] = []
    for edge_id in edge_ids:
        shape = model.edge_shapes.get(edge_id)
        if shape is not None:
            samples.extend(_sample_occt_edge(shape, sample_segments))
            continue
        info = model.edge_map.get(edge_id)
        if info is not None:
            samples.extend(_sample_edge_info(info))
    unique = _dedupe_points(samples, tol=1.0e-6)
    if len(unique) < 3:
        return None
    try:
        return fit_circle_from_points(unique, plane_normal=plane_normal)
    except GeneralCenterlineError:
        return None


def trace_general_centerline(
    model: CadModel,
    body_id: str,
    start_center: Vector3,
    start_normal: Vector3,
    end_center: Vector3,
    end_normal: Vector3,
    *,
    initial_outer_radius_mm: float,
    initial_inner_radius_mm: float | None = None,
    max_steps: int = 2000,
) -> GeneralCenterline:
    """Trace centerline of an arbitrary CAD tube from start port to end port."""
    shape = model.shapes.get(body_id)
    if shape is None:
        raise GeneralCenterlineError("tube.general_body_missing", body_id)
    ds = max(0.5, 0.25 * float(initial_outer_radius_mm))
    in_r = (
        float(initial_inner_radius_mm)
        if initial_inner_radius_mm is not None and initial_inner_radius_mm > 0.0
        else max(0.1, 0.75 * float(initial_outer_radius_mm))
    )
    extent = max(model.bounds.diagonal if model.bounds is not None else 1000.0, 10.0) * 2.0
    raw = _march_sections(
        section_fn=lambda o, n, r: _occt_section_stats(shape, o, n, extent, r),
        start_center=start_center,
        start_normal=_orient_start_normal(start_center, start_normal, end_center),
        end_center=end_center,
        end_normal=end_normal,
        outer_r=float(initial_outer_radius_mm),
        inner_r=in_r,
        ds=ds,
        max_steps=max_steps,
    )
    return _build_general_centerline(raw, initial_outer_radius_mm, in_r, ds)


def trace_mesh_centerline(
    triangles: np.ndarray,
    start_center: Vector3,
    start_normal: Vector3,
    end_center: Vector3,
    end_normal: Vector3,
    *,
    initial_outer_radius_mm: float,
    initial_inner_radius_mm: float | None = None,
    max_steps: int = 2000,
) -> GeneralCenterline:
    """Trace centerline of a triangle-mesh tube ``(N, 3, 3)`` between two ports."""
    tris = np.asarray(triangles, dtype=np.float64)
    if tris.ndim != 3 or tris.shape[1:] != (3, 3) or tris.shape[0] == 0:
        raise GeneralCenterlineError("tube.mesh_invalid", "expected non-empty (N, 3, 3) triangles")
    ds = max(0.5, 0.25 * float(initial_outer_radius_mm))
    in_r = (
        float(initial_inner_radius_mm)
        if initial_inner_radius_mm is not None and initial_inner_radius_mm > 0.0
        else max(0.1, 0.75 * float(initial_outer_radius_mm))
    )
    raw = _march_sections(
        section_fn=lambda o, n, r: _mesh_section_stats(tris, o, n, r),
        start_center=start_center,
        start_normal=_orient_start_normal(start_center, start_normal, end_center),
        end_center=end_center,
        end_normal=end_normal,
        outer_r=float(initial_outer_radius_mm),
        inner_r=in_r,
        ds=ds,
        max_steps=max_steps,
    )
    return _build_general_centerline(raw, initial_outer_radius_mm, in_r, ds)


def _march_sections(
    *,
    section_fn,
    start_center: Vector3,
    start_normal: Vector3,
    end_center: Vector3,
    end_normal: Vector3,
    outer_r: float,
    inner_r: float,
    ds: float,
    max_steps: int,
) -> list[tuple[Vector3, float, float, tuple[Vector3, ...], tuple[Vector3, ...]]]:
    t_dir = _unit_vec(start_normal)
    curr = start_center
    curr_outer = outer_r
    curr_inner = inner_r
    raw: list[tuple[Vector3, float, float, tuple[Vector3, ...], tuple[Vector3, ...]]] = [
        (curr, curr_outer, curr_inner, (), ())
    ]
    prev_end_dist = math.dist(curr, end_center)
    for _step in range(max_steps):
        predicted = _add_vec(curr, _scale_vec(t_dir, ds))
        hit = section_fn(predicted, t_dir, max(curr_outer * 1.8, ds * 3.0))
        if hit is None:
            break
        center, new_outer, new_inner, outer_loop, inner_loop = hit
        if math.dist(center, curr) <= 1.0e-4:
            break
        step_dir = _unit_vec(_sub_vec(center, curr))
        if _dot(step_dir, t_dir) < -0.2:
            break
        t_dir = _unit_vec(_add_vec(_scale_vec(step_dir, 0.8), _scale_vec(t_dir, 0.2)))
        curr = center
        curr_outer, curr_inner = new_outer, new_inner
        raw.append((curr, curr_outer, curr_inner, outer_loop, inner_loop))
        end_dist = math.dist(curr, end_center)
        if end_dist <= 1.25 * ds or (end_dist > prev_end_dist and prev_end_dist <= 2.5 * ds):
            break
        prev_end_dist = end_dist
    if math.dist(raw[-1][0], end_center) > 1.0e-4:
        raw.append((end_center, raw[-1][1], raw[-1][2], (), ()))
    if len(raw) < 2:
        raise GeneralCenterlineError("tube.general_centerline_too_short", "could not march tube")
    return raw


def _build_general_centerline(
    raw: list[tuple[Vector3, float, float, tuple[Vector3, ...], tuple[Vector3, ...]]],
    fallback_outer: float,
    fallback_inner: float,
    ds: float,
) -> GeneralCenterline:
    pts = [item[0] for item in raw]
    spline = _fit_occt_bspline(pts)
    tangents = _smooth_tangents(pts, spline)
    normals, binormals = _bishop_frames(pts, tangents)
    stations: list[SectionStation] = []
    dist_acc = 0.0
    for idx, (pt, outer_r, inner_r, o_loop, i_loop) in enumerate(raw):
        if idx > 0:
            dist_acc += math.dist(pts[idx - 1], pt)
        stations.append(
            SectionStation(
                dist_acc, pt, tangents[idx], normals[idx], binormals[idx],
                outer_r, inner_r, o_loop, i_loop,
            )
        )
    outer_vals = [s.outer_radius_mm for s in stations if s.outer_radius_mm > 0.0]
    inner_vals = [s.inner_radius_mm for s in stations if s.inner_radius_mm > 0.0]
    outer_med = float(np.median(outer_vals)) if outer_vals else fallback_outer
    inner_med = float(np.median(inner_vals)) if inner_vals else fallback_inner
    var_r = (
        (max(outer_vals) - min(outer_vals) > max(0.05, 0.02 * outer_med))
        if len(outer_vals) >= 2
        else False
    )
    del ds
    return GeneralCenterline(tuple(stations), dist_acc, outer_med, inner_med, var_r, spline)


def _fit_occt_bspline(points: Sequence[Vector3]) -> object | None:
    if len(points) < 3:
        return None
    try:
        from OCP.GeomAPI import GeomAPI_Interpolate
        from OCP.TColgp import TColgp_HArray1OfPnt
        from OCP.gp import gp_Pnt

        arr = TColgp_HArray1OfPnt(1, len(points))
        for idx, pt in enumerate(points, start=1):
            arr.SetValue(idx, gp_Pnt(*pt))
        interp = GeomAPI_Interpolate(arr, False, 1.0e-3)
        interp.Perform()
        return interp.Curve() if interp.IsDone() else None
    except Exception:
        return None


def _smooth_tangents(points: Sequence[Vector3], spline: object | None) -> list[Vector3]:
    if spline is not None:
        try:
            from OCP.gp import gp_Pnt, gp_Vec

            first = float(spline.FirstParameter())  # type: ignore[attr-defined]
            last = float(spline.LastParameter())  # type: ignore[attr-defined]
            result: list[Vector3] = []
            for idx in range(len(points)):
                u = first + (last - first) * idx / max(1, len(points) - 1)
                pnt = gp_Pnt()
                vec = gp_Vec()
                spline.D1(u, pnt, vec)  # type: ignore[attr-defined]
                if vec.Magnitude() > 1.0e-9:
                    result.append(_unit_vec((vec.X(), vec.Y(), vec.Z())))
                else:
                    result.append(_finite_diff_tangent(points, idx))
            return result
        except Exception:
            pass
    return [_finite_diff_tangent(points, idx) for idx in range(len(points))]


def _finite_diff_tangent(points: Sequence[Vector3], idx: int) -> Vector3:
    left = max(0, idx - 1)
    right = min(len(points) - 1, idx + 1)
    if left == right:
        return (0.0, 0.0, 1.0)
    return _unit_vec(_sub_vec(points[right], points[left]))


def _bishop_frames(
    points: Sequence[Vector3], tangents: Sequence[Vector3]
) -> tuple[list[Vector3], list[Vector3]]:
    t0 = tangents[0]
    ref: Vector3 = (1.0, 0.0, 0.0) if abs(t0[0]) < 0.8 else (0.0, 1.0, 0.0)
    n_curr = _project_orthogonal_unit(ref, t0)
    normals = [n_curr]
    binormals = [_cross(t0, n_curr)]
    for idx in range(1, len(points)):
        chord = _sub_vec(points[idx], points[idx - 1])
        c2 = _dot(chord, chord)
        t_prev = tangents[idx - 1]
        t_next = tangents[idx]
        if c2 > 1.0e-20:
            n_ref = _sub_vec(n_curr, _scale_vec(chord, 2.0 * _dot(chord, n_curr) / c2))
            t_ref = _sub_vec(t_prev, _scale_vec(chord, 2.0 * _dot(chord, t_prev) / c2))
            v2 = _sub_vec(t_next, t_ref)
            v2_sq = _dot(v2, v2)
            n_next = n_ref if v2_sq <= 1.0e-20 else _sub_vec(n_ref, _scale_vec(v2, 2.0 * _dot(v2, n_ref) / v2_sq))
        else:
            n_next = n_curr
        n_curr = _project_orthogonal_unit(n_next, t_next)
        normals.append(n_curr)
        binormals.append(_cross(t_next, n_curr))
    return normals, binormals


def _occt_section_stats(shape: object, origin: Vector3, normal: Vector3, extent: float, search_r: float):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

    plane = gp_Pln(gp_Pnt(*origin), gp_Dir(*normal))
    face = BRepBuilderAPI_MakeFace(plane, -extent, extent, -extent, extent).Face()
    sec = BRepAlgoAPI_Section(shape, face, False)
    sec.Approximation(True)
    sec.Build()
    if not sec.IsDone():
        return None
    chains: list[list[Vector3]] = []
    exp = TopExp_Explorer(sec.Shape(), TopAbs_EDGE)
    while exp.More():
        pts = _sample_occt_edge(TopoDS.Edge_s(exp.Current()), 24)
        if len(pts) >= 2:
            chains.append(pts)
        exp.Next()
    return _pair_stats_from_loops(_stitch_chains(chains), origin, normal, search_r)


def _mesh_section_stats(tris: np.ndarray, origin: Vector3, normal: Vector3, search_r: float):
    o = np.asarray(origin, dtype=np.float64)
    n = np.asarray(_unit_vec(normal), dtype=np.float64)
    d = (tris - o) @ n
    has_pos = np.any(d > 0.0, axis=1)
    has_neg = np.any(d < 0.0, axis=1)
    mask = has_pos & has_neg
    if not np.any(mask):
        return None
    chains: list[list[Vector3]] = []
    for tri, dt in zip(tris[mask], d[mask]):
        hits = _triangle_plane_hits(tri, dt)
        if len(hits) == 2:
            chains.append(hits)
    return _pair_stats_from_loops(_stitch_chains(chains), origin, normal, search_r)


def _triangle_plane_hits(tri: np.ndarray, dt: np.ndarray) -> list[Vector3]:
    hits: list[Vector3] = []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        di, dj = float(dt[i]), float(dt[j])
        if (di > 0.0 and dj < 0.0) or (di < 0.0 and dj > 0.0):
            t = di / (di - dj)
            p = tri[i] + t * (tri[j] - tri[i])
            hits.append((float(p[0]), float(p[1]), float(p[2])))
        elif abs(di) <= 1.0e-12:
            hits.append((float(tri[i][0]), float(tri[i][1]), float(tri[i][2])))
    unique = _dedupe_points(hits, tol=1.0e-7)
    return unique[:2] if len(unique) >= 2 else []


def _stitch_chains(chains: list[list[Vector3]], tol: float = 0.05) -> list[tuple[Vector3, ...]]:
    pool = [list(c) for c in chains if len(c) >= 2]
    loops: list[tuple[Vector3, ...]] = []
    while pool:
        curr = pool.pop(0)
        progressed = True
        while progressed and math.dist(curr[0], curr[-1]) > tol:
            progressed = False
            best = _find_next_chain(curr[-1], pool, tol)
            if best is not None:
                idx, rev = best
                nxt = pool.pop(idx)
                if rev:
                    nxt.reverse()
                curr.extend(nxt[1:])
                progressed = True
        if len(curr) >= 4 and math.dist(curr[0], curr[-1]) <= max(tol * 4.0, 0.25):
            curr[-1] = curr[0]
            loops.append(tuple(curr))
    return loops


def _find_next_chain(point: Vector3, pool: list[list[Vector3]], tol: float) -> tuple[int, bool] | None:
    best_dist = tol
    best: tuple[int, bool] | None = None
    for idx, seg in enumerate(pool):
        d0 = math.dist(point, seg[0])
        if d0 <= best_dist:
            best_dist, best = d0, (idx, False)
        d1 = math.dist(point, seg[-1])
        if d1 <= best_dist:
            best_dist, best = d1, (idx, True)
    return best


def _pair_stats_from_loops(
    loops: list[tuple[Vector3, ...]],
    origin: Vector3,
    normal: Vector3,
    search_r: float,
):
    if not loops:
        return None
    u, v = _basis(normal)
    records = []
    for lp in loops:
        c = _centroid(lp[:-1])
        dist = math.dist(c, origin)
        if dist <= search_r:
            area = abs(_signed_area_2d(lp, origin, u, v))
            r_eff = math.sqrt(max(area / math.pi, 0.0))
            records.append((dist, area, r_eff, c, lp))
    if not records:
        return None
    records.sort(key=lambda item: (item[0], -item[1]))
    outer = records[0]
    inner = next((r for r in records[1:] if r[1] < outer[1] and math.dist(r[3], outer[3]) <= outer[2]), None)
    if inner is None:
        return outer[3], outer[2], max(0.05, 0.75 * outer[2]), outer[4], ()
    return outer[3], outer[2], inner[2], outer[4], inner[4]


def _sample_occt_edge(edge: object, segments: int) -> list[Vector3]:
    from OCP.BRepAdaptor import BRepAdaptor_Curve

    curve = BRepAdaptor_Curve(edge)
    first = float(curve.FirstParameter())
    last = float(curve.LastParameter())
    if not (math.isfinite(first) and math.isfinite(last)) or first == last:
        return []
    count = max(3, int(segments) + 1)
    return [
        (float(p.X()), float(p.Y()), float(p.Z()))
        for p in (curve.Value(first + (last - first) * i / (count - 1)) for i in range(count))
    ]


def _sample_edge_info(edge: EdgeInfo) -> list[Vector3]:
    pts: list[Vector3] = []
    if edge.endpoints is not None:
        pts.extend(edge.endpoints)
    if edge.arc_length_midpoint is not None:
        pts.append(edge.arc_length_midpoint)
    return pts


def _plane_axes_from_points(centered: np.ndarray, plane_normal: Vector3 | None):
    if plane_normal is not None:
        n = np.asarray(_unit_vec(plane_normal), dtype=np.float64)
    else:
        _, _, vt = np.linalg.svd(centered, full_matrices=False)
        n = vt[2]
        n = n / np.linalg.norm(n)
    ref = np.array([1.0, 0.0, 0.0]) if abs(n[0]) < 0.8 else np.array([0.0, 1.0, 0.0])
    u = np.cross(n, ref)
    u = u / np.linalg.norm(u)
    v = np.cross(n, u)
    return u, v, n


def _bracket_station(
    stations: tuple[SectionStation, ...], s: float
) -> tuple[SectionStation, SectionStation, float]:
    for left, right in zip(stations, stations[1:]):
        if s <= right.distance_mm + 1.0e-9:
            span = right.distance_mm - left.distance_mm
            alpha = 0.0 if span <= 1.0e-12 else max(0.0, min(1.0, (s - left.distance_mm) / span))
            return left, right, alpha
    return stations[-2], stations[-1], 1.0


def _orient_start_normal(start: Vector3, normal: Vector3, end: Vector3) -> Vector3:
    n = _unit_vec(normal)
    delta = _sub_vec(end, start)
    if _dot(n, delta) < 0.0:
        return _scale_vec(n, -1.0)
    return n


def _dedupe_points(points: Sequence[Vector3], tol: float) -> list[Vector3]:
    out: list[Vector3] = []
    for pt in points:
        if not any(math.dist(pt, prev) <= tol for prev in out):
            out.append(pt)
    return out


def _signed_area_2d(pts: Sequence[Vector3], origin: Vector3, u: Vector3, v: Vector3) -> float:
    xy = [(_dot(_sub_vec(p, origin), u), _dot(_sub_vec(p, origin), v)) for p in pts]
    return 0.5 * sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(xy, xy[1:]))


def _basis(normal: Vector3) -> tuple[Vector3, Vector3]:
    n = _unit_vec(normal)
    ref: Vector3 = (1.0, 0.0, 0.0) if abs(n[0]) < 0.8 else (0.0, 1.0, 0.0)
    u = _unit_vec(_cross(n, ref))
    return u, _cross(n, u)


def _centroid(pts: Sequence[Vector3]) -> Vector3:
    count = max(1, len(pts))
    return (
        sum(p[0] for p in pts) / count,
        sum(p[1] for p in pts) / count,
        sum(p[2] for p in pts) / count,
    )


def _lerp_vec(a: Vector3, b: Vector3, alpha: float) -> Vector3:
    return (
        a[0] + alpha * (b[0] - a[0]),
        a[1] + alpha * (b[1] - a[1]),
        a[2] + alpha * (b[2] - a[2]),
    )


def _project_orthogonal_unit(vec: Vector3, axis: Vector3) -> Vector3:
    t = _unit_vec(axis)
    proj = _dot(vec, t)
    return _unit_vec(_sub_vec(vec, _scale_vec(t, proj)))


def _unit_vec(v: Vector3) -> Vector3:
    length = math.sqrt(_dot(v, v))
    if length <= 1.0e-12:
        raise GeneralCenterlineError("tube.general_zero_vector", str(v))
    return _scale_vec(v, 1.0 / length)


def _add_vec(a: Vector3, b: Vector3) -> Vector3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _sub_vec(a: Vector3, b: Vector3) -> Vector3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _scale_vec(v: Vector3, s: float) -> Vector3:
    return (v[0] * s, v[1] * s, v[2] * s)


def _dot(a: Vector3, b: Vector3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vector3, b: Vector3) -> Vector3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


__all__ = [
    "GeneralCenterline",
    "GeneralCenterlineError",
    "SectionStation",
    "fit_circle_from_points",
    "port_circle_from_edges",
    "trace_general_centerline",
    "trace_mesh_centerline",
]
