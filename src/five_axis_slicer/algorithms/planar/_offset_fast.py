"""Fast exact 2D planar topology sweep-line, MakePolygon wire, and Voronoi-reusing multi-offset."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import cadquery as cq
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon
from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffset
from OCP.GeomAbs import GeomAbs_Arc
from OCP.gp import gp_Pnt

from ...models import Vector3
from .region import PlanarRegion

Loop3 = tuple[Vector3, ...]


def make_polygon_wire(loop: Loop3) -> cq.Wire:
    """Build a closed OCCT wire directly via BRepBuilderAPI_MakePolygon (avoids cq.Vector churn)."""
    builder = BRepBuilderAPI_MakePolygon()
    for x, y, z in loop[:-1]:
        builder.Add(gp_Pnt(x, y, z))
    builder.Close()
    return cq.Wire(builder.Wire())


def _loop_aabb(loop: Loop3) -> tuple[float, float, float, float]:
    xs = [p[0] for p in loop]
    ys = [p[1] for p in loop]
    return min(xs), max(xs), min(ys), max(ys)


def _clipped_events(
    loop: Loop3, side: int, ox0: float, ox1: float, oy0: float, oy1: float, tol: float
) -> list[tuple[float, float, float, float, int, Vector3, Vector3]]:
    events: list[tuple[float, float, float, float, int, Vector3, Vector3]] = []
    for i in range(len(loop) - 1):
        a, b = loop[i], loop[i + 1]
        x0, x1 = (a[0], b[0]) if a[0] <= b[0] else (b[0], a[0])
        if x1 + tol < ox0 or x0 - tol > ox1:
            continue
        y0, y1 = (a[1], b[1]) if a[1] <= b[1] else (b[1], a[1])
        if y1 + tol < oy0 or y0 - tol > oy1:
            continue
        events.append((x0, x1, y0, y1, side, a, b))
    return events


def _sweep_events(
    events: list[tuple[float, float, float, float, int, Vector3, Vector3]],
    tol: float,
    seg_intersect: Callable[[Vector3, Vector3, Vector3, Vector3], bool],
) -> bool:
    active: list[list[tuple[float, float, float, Vector3, Vector3]]] = [[], []]
    for x0, x1, y0, y1, side, p0, p1 in events:
        other = 1 - side
        kept = [item for item in active[other] if item[0] + tol >= x0]
        active[other] = kept
        for _, oy0, oy1, q0, q1 in kept:
            if oy1 + tol >= y0 and y1 + tol >= oy0:
                hit = seg_intersect(p0, p1, q0, q1) if side == 0 else seg_intersect(q0, q1, p0, p1)
                if hit:
                    return True
        active[side].append((x1, y0, y1, p0, p1))
    return False


def loops_intersect_sweepline(
    left: Loop3,
    right: Loop3,
    tol: float,
    seg_intersect: Callable[[Vector3, Vector3, Vector3, Vector3], bool],
) -> bool:
    """Exact AABB + X-sweep-line loop intersection test (mathematically identical to all-pairs)."""
    lx0, lx1, ly0, ly1 = _loop_aabb(left)
    rx0, rx1, ry0, ry1 = _loop_aabb(right)
    if lx1 + tol < rx0 or rx1 + tol < lx0 or ly1 + tol < ry0 or ry1 + tol < ly0:
        return False
    events = _clipped_events(left, 0, rx0, rx1, ry0, ry1, tol)
    events.extend(_clipped_events(right, 1, lx0, lx1, ly0, ly1, tol))
    if not events:
        return False
    events.sort(key=lambda item: item[0])
    return _sweep_events(events, tol, seg_intersect)


def _holes_disjoint(outers: list[Loop3], hole_loops: list[Loop3], off_mod: Any) -> bool:
    for i, hl in enumerate(hole_loops):
        if not any(off_mod._contains(hl[0], ol) for ol in outers):
            return False
        if any(off_mod._loops_intersect(hl, ol) for ol in outers):
            return False
        for other in hole_loops[i + 1 :]:
            if (
                off_mod._loops_intersect(hl, other)
                or off_mod._contains(hl[0], other)
                or off_mod._contains(other[0], hl)
            ):
                return False
    return True


def try_disjoint_holed_loops(
    outer_loops: tuple[Loop3, ...],
    expanded_groups: list[tuple[Loop3, ...]],
    off_mod: Any,
) -> tuple[Loop3, ...] | None:
    """Bypass OCCT Boolean cut when expanded holes stay strictly inside eroded outers & disjoint."""
    outers = [lp for lp in outer_loops if off_mod._area(lp) > 0.0]
    if len(outers) != len(outer_loops) or any(len(group) != 1 for group in expanded_groups):
        return None
    hole_loops = [group[0] for group in expanded_groups]
    if not _holes_disjoint(outers, hole_loops, off_mod):
        return None
    combined = tuple(outers) + tuple(off_mod._orient(hl, False) for hl in hole_loops)
    return off_mod._normalise_output(combined)


def offset_holed_face_fast(
    face: cq.Face, distance_mm: float, off_mod: Any
) -> tuple[tuple[Loop3, ...], tuple[str, str] | None]:
    """Erode exterior and subtract expanded holes via disjoint fast-path or single batched cut."""
    try:
        exterior = cq.Face.makeFromWires(face.outerWire())
        outer_loops, error = off_mod._offset_simple_face(exterior, distance_mm)
        if error or not outer_loops:
            return outer_loops, error
        expanded_groups: list[tuple[Loop3, ...]] = []
        for wire in face.innerWires():
            hole = cq.Face.makeFromWires(make_polygon_wire(off_mod._orient(off_mod._wire_loop(wire), True)))
            expanded, error = off_mod._offset_simple_face(hole, -distance_mm)
            if error:
                return (), error
            if not expanded:
                return (), ("planar.offset_kernel_failed", "expanded void disappeared")
            expanded_groups.append(expanded)
        fast = try_disjoint_holed_loops(outer_loops, expanded_groups, off_mod)
        if fast is not None:
            return fast, None
        return _boolean_cut_holes(outer_loops, expanded_groups, off_mod)
    except Exception as error:
        return (), ("planar.offset_kernel_failed", str(error))


def _extract_from_op(
    op: BRepOffsetAPI_MakeOffset, distance_mm: float, off_mod: Any
) -> tuple[tuple[Loop3, ...], tuple[str, str] | None]:
    try:
        op.Perform(-distance_mm)
        if not op.IsDone():
            return (), ("planar.offset_kernel_failed", f"offset {distance_mm:g} mm failed")
        wires = cq.Shape.cast(op.Shape()).Wires()
        loops = tuple(off_mod._wire_loop(wire) for wire in wires)
    except Exception as error:
        return (), ("planar.offset_kernel_failed", str(error))
    loops = tuple(loop for loop in loops if abs(off_mod._area(loop)) > off_mod._AREA_TOLERANCE)
    if any(off_mod._self_intersects(loop) for loop in loops):
        return (), ("planar.offset_output_self_intersection", "OCCT returned a crossing loop")
    return off_mod._normalise_output(loops), None


def _regions_from_loops(
    region_id: str, loops: tuple[Loop3, ...], off_mod: Any
) -> tuple[PlanarRegion, ...]:
    outers = [lp for lp in loops if off_mod._area(lp) > 0.0]
    holes = [lp for lp in loops if off_mod._area(lp) < 0.0]
    assigned = off_mod.assign_direct_holes(outers, holes, off_mod._contains, off_mod._area)
    return tuple(
        PlanarRegion(f"{region_id}-inset-{idx}", outer, hole_group)
        for idx, (outer, hole_group) in enumerate(zip(outers, assigned, strict=True), 1)
    )


def _holed_step(
    region_id: str,
    dist: float,
    ext_op: BRepOffsetAPI_MakeOffset,
    hole_ops: list[BRepOffsetAPI_MakeOffset],
    off_mod: Any,
) -> tuple[tuple[PlanarRegion, ...] | None, tuple[str, str] | None]:
    outer_loops, err = _extract_from_op(ext_op, dist, off_mod)
    if err is not None:
        return None, err
    if not outer_loops:
        return (), None
    expanded_groups: list[tuple[Loop3, ...]] = []
    for hop in hole_ops:
        expanded, herr = _extract_from_op(hop, -dist, off_mod)
        if herr is not None:
            return None, herr
        if not expanded:
            return None, ("planar.offset_kernel_failed", "expanded void disappeared")
        expanded_groups.append(expanded)
    loops = try_disjoint_holed_loops(outer_loops, expanded_groups, off_mod)
    if loops is None:
        loops, berr = _boolean_cut_holes(outer_loops, expanded_groups, off_mod)
        if berr is not None:
            return None, berr
    return _regions_from_loops(region_id, loops, off_mod), None


def _repair_shape(shape: cq.Shape) -> cq.Shape:
    from OCP.ShapeFix import ShapeFix_Shape

    fixer = ShapeFix_Shape(shape.wrapped)
    fixer.Perform()
    return cq.Shape.cast(fixer.Shape())


def _sequential_cut_holes(outer_loops: tuple[Loop3, ...], hole_faces: list[cq.Face], off_mod: Any) -> cq.Shape:
    cur: cq.Shape = off_mod._faces_from_offset_loops(outer_loops)
    for hf in hole_faces:
        cur = cur.cut(hf)
        if not cur.isValid():
            cur = _repair_shape(cur)
    return cur


def _boolean_cut_holes(
    outer_loops: tuple[Loop3, ...],
    expanded_groups: list[tuple[Loop3, ...]],
    off_mod: Any,
) -> tuple[tuple[Loop3, ...], tuple[str, str] | None]:
    material: cq.Shape = off_mod._faces_from_offset_loops(outer_loops)
    hole_faces = [
        face for group in expanded_groups for face in off_mod._faces_from_offset_loops(group).Faces()
    ]
    if hole_faces:
        try:
            material = material.cut(cq.Compound.makeCompound(hole_faces))
        except Exception:
            material = _sequential_cut_holes(outer_loops, hole_faces, off_mod)
        if not material.isValid():
            material = _sequential_cut_holes(outer_loops, hole_faces, off_mod)
        if not material.isValid():
            return (), ("planar.offset_kernel_failed", "invalid eroded material face")
    raw_loops = tuple(off_mod._wire_loop(w) for part in material.Faces() for w in part.Wires())
    if any(off_mod._self_intersects(lp) for lp in raw_loops):
        return (), ("planar.offset_output_self_intersection", "eroded boundary crosses itself")
    return off_mod._normalise_output(raw_loops), None


def inset_region_multi(
    region: PlanarRegion, distances: tuple[float, ...], off_mod: Any
) -> list[tuple[tuple[PlanarRegion, ...] | None, tuple[str, str] | None]]:
    """Compute multiple inward insets of *region*, reusing prepared face & Voronoi offsetters."""
    face, problem = off_mod._prepare_region(region)
    if problem is not None:
        raise off_mod.PlanarOffsetError(*problem)
    assert face is not None
    inner_wires = face.innerWires()
    if not inner_wires:
        op = BRepOffsetAPI_MakeOffset()
        op.Init(face.wrapped, GeomAbs_Arc, False)
        out: list[tuple[tuple[PlanarRegion, ...] | None, tuple[str, str] | None]] = []
        for dist in distances:
            if dist == 0.0:
                out.append(((region,), None))
                continue
            loops, err = _extract_from_op(op, dist, off_mod)
            out.append((None, err) if err is not None else (_regions_from_loops(region.region_id, loops, off_mod), None))
        return out

    exterior = cq.Face.makeFromWires(face.outerWire())
    ext_op = BRepOffsetAPI_MakeOffset()
    ext_op.Init(exterior.wrapped, GeomAbs_Arc, False)
    hole_ops: list[BRepOffsetAPI_MakeOffset] = []
    for wire in inner_wires:
        h_face = cq.Face.makeFromWires(make_polygon_wire(off_mod._orient(off_mod._wire_loop(wire), True)))
        hop = BRepOffsetAPI_MakeOffset()
        hop.Init(h_face.wrapped, GeomAbs_Arc, False)
        hole_ops.append(hop)
    return [
        ((region,), None)
        if dist == 0.0
        else _holed_step(region.region_id, dist, ext_op, hole_ops, off_mod)
        for dist in distances
    ]


__all__ = [
    "inset_region_multi",
    "loops_intersect_sweepline",
    "make_polygon_wire",
    "try_disjoint_holed_loops",
]
