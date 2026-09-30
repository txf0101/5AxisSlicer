"""Fixed-correspondence rational rounded lofts and cuts of their mother solid."""
from __future__ import annotations

from functools import lru_cache
import math
from typing import Any

import cadquery as cq
import numpy as np
from OCP.BRepAlgoAPI import BRepAlgoAPI_Check
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeVertex
from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCP.Geom import Geom_BSplineCurve
from OCP.TColgp import TColgp_Array1OfPnt
from OCP.TColStd import TColStd_Array1OfInteger, TColStd_Array1OfReal
from OCP.gp import gp_Pnt

from .bead_geometry import BeadSweep


def rounded_ruled_solid(sweep: BeadSweep, lo: float, hi: float) -> Any:
    if not 0 <= lo < hi <= 1:
        raise ValueError("invalid nominal rounded cut interval")
    mother = _mother(sweep)
    return mother if (lo, hi) == (0, 1) else _verified(sweep, lo, hi)


@lru_cache(maxsize=256)
def _mother(sweep: BeadSweep) -> Any:
    return _verified(sweep, 0, 1)


def _verified(sweep: BeadSweep, lo: float, hi: float) -> Any:
    solid = _checked(_build(sweep, lo, hi))
    # Rational surfaces require adaptive mass integration, not CQ's default rule.
    expected = sweep.nominal_volume(lo, hi)
    actual = float(solid.Volume(1e-10))
    if not math.isfinite(actual) or abs(actual-expected) > max(1e-8, expected*1e-7):
        raise ValueError("nominal rounded solid volume mismatch")
    return solid


def _checked(solid: Any) -> Any:
    if not solid.isValid() or not BRepAlgoAPI_Check(solid.wrapped, False, True).IsValid():
        raise ValueError("nominal rounded solid is invalid or self-intersecting")
    return solid


def _build(sweep: BeadSweep, lo: float, hi: float) -> Any:
    correction = sweep.nominal_width_adjustment()
    controls = _endpoint_controls(sweep, correction)
    sections = [(1-u)*controls[0]+u*controls[1] for u in (lo, hi)]
    rings = [_wire(p) for p in sections]
    # Per-edge construction preserves arc parameters when a straight side collapses.
    faces = _ruling_faces(*sections)
    for u, ring in zip((lo, hi), rings, strict=True):
        center = (1-u)*np.asarray(sweep.start_mm)+u*np.asarray(sweep.end_mm)
        cap = BRepOffsetAPI_ThruSections(False, True, 1e-9)
        cap.CheckCompatibility(False)
        cap.AddVertex(BRepBuilderAPI_MakeVertex(gp_Pnt(*center)).Vertex())
        cap.AddWire(ring.wrapped)
        cap.Build()
        if not cap.IsDone():
            raise ValueError("nominal rounded radial cap build failed")
        faces.extend(cq.Shape.cast(cap.Shape()).Faces())
    return cq.Solid.makeSolid(cq.Shell.makeShell(faces))


def _ruling_faces(first: np.ndarray, second: np.ndarray) -> list[Any]:
    faces = [cq.Face.makeRuledSurface(_arc(a), _arc(b))
             for a, b in zip(first, second, strict=True)]
    for i, j in ((0, 1), (1, 0)):
        a, b, c, d = first[i][-1], first[j][0], second[j][0], second[i][-1]
        if np.linalg.norm(a-b) > 1e-10 and np.linalg.norm(c-d) > 1e-10:
            faces.append(cq.Face.makeRuledSurface(
                cq.Edge.makeLine(cq.Vector(*a), cq.Vector(*b)),
                cq.Edge.makeLine(cq.Vector(*d), cq.Vector(*c))))
        elif np.linalg.norm(a-b) > 1e-10:
            faces.append(cq.Face.makeFromWires(cq.Wire.makePolygon([tuple(a), tuple(b), tuple(c)], close=True)))
        elif np.linalg.norm(c-d) > 1e-10:
            faces.append(cq.Face.makeFromWires(cq.Wire.makePolygon([tuple(a), tuple(c), tuple(d)], close=True)))
    return faces


def _endpoint_controls(sweep: BeadSweep, correction: float) -> np.ndarray:
    direction = np.asarray(sweep.end_mm, dtype=float)-np.asarray(sweep.start_mm, dtype=float)
    direction /= np.linalg.norm(direction)
    endpoints = []
    for center, width, height, normal in (
        (sweep.start_mm, sweep.start_width_mm, sweep.start_height_mm, sweep.start_normal),
        (sweep.end_mm, sweep.end_width_mm, sweep.end_height_mm, sweep.end_normal),
    ):
        n = np.asarray(normal, dtype=float)
        n /= np.linalg.norm(n)
        lateral = np.cross(n, direction)
        lateral /= np.linalg.norm(lateral)
        arcs = []
        for sign, offset in ((1, -math.pi/2), (-1, math.pi/2)):
            arcs.append([np.asarray(center)+sign*(width+correction-height)/2*lateral
                + height/2*(math.cos(offset+i*math.pi/4)*lateral
                            + math.sin(offset+i*math.pi/4)*n)/(1 if i%2 == 0 else math.sqrt(0.5))
                         for i in range(5)])
        endpoints.append(arcs)
    return np.asarray(endpoints)


def _arc(points: np.ndarray) -> cq.Edge:
    poles = TColgp_Array1OfPnt(1, 5)
    weights = TColStd_Array1OfReal(1, 5)
    for i, p in enumerate(points, 1):
        poles.SetValue(i, gp_Pnt(*p))
        weights.SetValue(i, 1 if i%2 else math.sqrt(0.5))
    knots = TColStd_Array1OfReal(1, 3)
    multiples = TColStd_Array1OfInteger(1, 3)
    for i, (k, m) in enumerate(zip((0, 0.5, 1), (3, 2, 3), strict=True), 1):
        knots.SetValue(i, k)
        multiples.SetValue(i, m)
    return cq.Edge(BRepBuilderAPI_MakeEdge(
        Geom_BSplineCurve(poles, weights, knots, multiples, 2, False)).Edge())


def _wire(points: np.ndarray) -> cq.Wire:
    first, second = (_arc(p) for p in points)
    edges = [first]
    for arc, a, b in ((second, points[0][-1], points[1][0]),
                      (None, points[1][-1], points[0][0])):
        if np.linalg.norm(a-b) > 1e-10:
            edges.append(cq.Edge.makeLine(cq.Vector(*a), cq.Vector(*b)))
        if arc is not None:
            edges.append(arc)
    return cq.Wire.assembleEdges(edges)
