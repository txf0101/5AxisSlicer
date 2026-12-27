"""Tube end-face candidate enumeration and dual-color 3D viewport preview.

Renders the selected Start (Inlet) end-face in emerald green and the End (Outlet)
end-face in coral orange-red — with thick port edge rings and 3D direction arrows —
directly onto the OpenGL viewer overlays without painting the entire tube body blue.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

try:  # pragma: no cover - optional GL context
    from OpenGL.GL import GL_LINES, GL_TRIANGLES
except Exception:  # pragma: no cover
    GL_LINES = 1
    GL_TRIANGLES = 4

INLET_FACE_RGBA = (0.07, 0.72, 0.42, 0.94)
OUTLET_FACE_RGBA = (0.94, 0.35, 0.15, 0.94)
INLET_EDGE_RGBA = (0.04, 0.92, 0.50, 1.0)
OUTLET_EDGE_RGBA = (1.00, 0.42, 0.18, 1.0)


@dataclass(frozen=True, slots=True)
class TubePortCandidate:
    port_key: str
    face_id: str | None
    outer_edge_id: str
    inner_edge_id: str | None
    center: tuple[float, float, float]
    normal: tuple[float, float, float]
    radius_mm: float | None
    label_zh: str
    label_en: str


def _unit(v: Any) -> tuple[float, float, float] | None:
    if v is None or len(v) < 3:
        return None
    x, y, z = float(v[0]), float(v[1]), float(v[2])
    n = math.sqrt(x * x + y * y + z * z)
    return (x / n, y / n, z / n) if n > 1e-8 else None


def _fmt_norm(n: tuple[float, float, float]) -> str:
    return f"({n[0]:+.2f},{n[1]:+.2f},{n[2]:+.2f})"


def _circ_edges_by_face(model: Any, tube_body_id: str) -> tuple[dict[str, list[Any]], list[Any]]:
    by_face: dict[str, list[Any]] = {}
    all_circ: list[Any] = []
    for edge in getattr(model, "edges", ()):
        if getattr(edge, "body_id", None) != tube_body_id:
            continue
        if getattr(edge, "curve_type", "") != "circle":
            continue
        if getattr(edge, "center", None) is None or getattr(edge, "radius", None) is None:
            continue
        all_circ.append(edge)
        for fid in getattr(edge, "face_ids", ()) or getattr(edge, "adjacent_face_ids", ()) or ():
            by_face.setdefault(str(fid), []).append(edge)
    return by_face, all_circ


def _face_port_candidates(
    model: Any, tube_body_id: str, by_face: dict[str, list[Any]]
) -> list[TubePortCandidate]:
    out: list[TubePortCandidate] = []
    for face in getattr(model, "faces", ()):
        if (
            getattr(face, "body_id", None) != tube_body_id
            or getattr(face, "surface_type", "") != "plane"
        ):
            continue
        circ = sorted(
            by_face.get(str(face.face_id), ()), key=lambda e: float(e.radius or 0.0), reverse=True
        )
        if not circ:
            continue
        outer = circ[0]
        inner = (
            circ[1]
            if len(circ) >= 2 and float(circ[1].radius or 0.0) < float(outer.radius or 0.0) - 1e-3
            else None
        )
        norm = (
            _unit(getattr(face, "normal", None))
            or _unit(getattr(outer, "axis_direction", None))
            or (0.0, 0.0, 1.0)
        )
        cen = getattr(face, "centroid", None) or outer.center
        rad = float(outer.radius) if outer.radius is not None else None
        label = (
            f"{face.face_id} · Ø{rad * 2.0:.1f} · Z={float(cen[2]):.1f}mm"
            if rad is not None
            else f"{face.face_id} · Z={float(cen[2]):.1f}mm"
        )
        out.append(
            TubePortCandidate(
                str(face.face_id),
                str(face.face_id),
                str(outer.edge_id),
                None if inner is None else str(inner.edge_id),
                (float(cen[0]), float(cen[1]), float(cen[2])),
                norm,
                rad,
                label,
                label,
            )
        )
    return out


def _edge_port_candidates(all_circ: list[Any]) -> list[TubePortCandidate]:
    out: list[TubePortCandidate] = []
    for edge in all_circ:
        norm = _unit(getattr(edge, "axis_direction", None)) or (0.0, 0.0, 1.0)
        cen, rad = edge.center, float(edge.radius)
        label = f"{edge.edge_id} · Ø{rad * 2.0:.1f} · Z={float(cen[2]):.1f}mm"
        out.append(
            TubePortCandidate(
                str(edge.edge_id),
                None,
                str(edge.edge_id),
                None,
                (float(cen[0]), float(cen[1]), float(cen[2])),
                norm,
                rad,
                label,
                label,
            )
        )
    return out


def list_tube_port_candidates(
    model: Any | None, tube_body_id: str | None
) -> list[TubePortCandidate]:
    """Enumerate planar/annular end faces (or circular edges fallback) on *tube_body_id*."""
    if model is None or not tube_body_id:
        return []
    by_face, all_circ = _circ_edges_by_face(model, tube_body_id)
    out = _face_port_candidates(model, tube_body_id, by_face) or _edge_port_candidates(all_circ)
    out.sort(key=lambda c: (round(c.center[2], 2), c.port_key))
    return out


def build_detection_with_ports(
    detection: Any,
    inlet: TubePortCandidate,
    outlet: TubePortCandidate,
) -> Any:
    """Update *detection* with explicitly selected inlet & outlet port candidates."""
    inward = (-inlet.normal[0], -inlet.normal[1], -inlet.normal[2])
    dot = max(
        -1.0,
        min(
            1.0,
            inward[0] * outlet.normal[0]
            + inward[1] * outlet.normal[1]
            + inward[2] * outlet.normal[2],
        ),
    )
    bend_deg = math.degrees(math.acos(dot))
    in_desc = f"{inlet.face_id or inlet.outer_edge_id} (法向 {_fmt_norm(inlet.normal)})"
    out_desc = f"{outlet.face_id or outlet.outer_edge_id} (法向 {_fmt_norm(outlet.normal)})"
    dim_parts: list[str] = []
    if inlet.radius_mm is not None:
        dim_parts.append(f"外径 Ø{inlet.radius_mm * 2.0:.1f} mm")
    if detection.wall_thickness_mm is not None:
        dim_parts.append(f"壁厚 {detection.wall_thickness_mm:.2f} mm")
    dim_parts.append(f"弯角 {bend_deg:.1f}°")
    summary = (
        f"起始参考面：{in_desc}\n"
        f"终止参考面：{out_desc}\n"
        f"特征：{' · '.join(dim_parts)} | 中心线自动拟合"
    )
    return replace(
        detection,
        entry_port_id=inlet.outer_edge_id,
        exit_port_id=outlet.outer_edge_id,
        inlet_face_id=inlet.face_id,
        outlet_face_id=outlet.face_id,
        inlet_normal=inlet.normal,
        outlet_normal=outlet.normal,
        bend_angle_deg=bend_deg,
        reference_plane_summary=summary,
    )


def _arrow_lines(
    origin: tuple[float, float, float],
    direction: tuple[float, float, float],
    length: float,
) -> list[tuple[float, float, float]]:
    d = _unit(direction) or (0.0, 0.0, 1.0)
    tip = (origin[0] + d[0] * length, origin[1] + d[1] * length, origin[2] + d[2] * length)
    ref = (1.0, 0.0, 0.0) if abs(d[0]) < 0.8 else (0.0, 1.0, 0.0)
    # Cross products for arrow head wings.
    ux = d[1] * ref[2] - d[2] * ref[1]
    uy = d[2] * ref[0] - d[0] * ref[2]
    uz = d[0] * ref[1] - d[1] * ref[0]
    u = _unit((ux, uy, uz)) or (1.0, 0.0, 0.0)
    vx = d[1] * u[2] - d[2] * u[1]
    vy = d[2] * u[0] - d[0] * u[2]
    vz = d[0] * u[1] - d[1] * u[0]
    head = length * 0.28
    wing = length * 0.14
    pts: list[tuple[float, float, float]] = [origin, tip]
    for axis, sgn in ((u, 1.0), (u, -1.0), ((vx, vy, vz), 1.0), ((vx, vy, vz), -1.0)):
        base = (
            tip[0] - d[0] * head + axis[0] * wing * sgn,
            tip[1] - d[1] * head + axis[1] * wing * sgn,
            tip[2] - d[2] * head + axis[2] * wing * sgn,
        )
        pts.extend((tip, base))
    return pts


def _append_face_tris(
    verts: list[tuple[float, float, float]],
    cols: list[tuple[float, float, float, float]],
    face_triangles: dict[str, np.ndarray],
    face_id: str | None,
    rgba: tuple[float, float, float, float],
) -> None:
    if not face_id:
        return
    tris = face_triangles.get(face_id)
    if tris is None or not len(tris):
        return
    verts.extend(map(tuple, tris))
    cols.extend([rgba] * len(tris))


def _append_port_edges(
    verts: list[tuple[float, float, float]],
    cols: list[tuple[float, float, float, float]],
    edge_segments: Any,
    edge_ids: set[str],
    rgba: tuple[float, float, float, float],
) -> None:
    if not edge_ids:
        return
    for seg in edge_segments:
        if getattr(seg, "edge_id", None) in edge_ids:
            verts.extend((seg.start, seg.end))
            cols.extend((rgba, rgba))


def _append_port_arrow(
    e_verts: list[tuple[float, float, float]],
    e_cols: list[tuple[float, float, float, float]],
    model: Any,
    face_id: str | None,
    normal: tuple[float, float, float] | None,
    *,
    flip: bool,
    length: float,
    rgba: tuple[float, float, float, float],
) -> None:
    if not face_id or not normal or face_id not in model.face_map:
        return
    direction = (-normal[0], -normal[1], -normal[2]) if flip else normal
    pts = _arrow_lines(model.face_map[face_id].centroid, direction, length)
    e_verts.extend(pts)
    e_cols.extend([rgba] * len(pts))


def _write_gl_port_preview(viewer: Any, model: Any, detection: Any) -> None:
    viewer.selection.body_ids.clear()
    viewer.selection.face_ids.clear()
    viewer.selection.edge_ids.clear()
    for name in ("_refresh_body_buffer", "_refresh_edge_buffers"):
        if hasattr(viewer, name):
            getattr(viewer, name)()
    f_verts: list[tuple[float, float, float]] = []
    f_cols: list[tuple[float, float, float, float]] = []
    _append_face_tris(
        f_verts, f_cols, viewer._face_triangles, detection.inlet_face_id, INLET_FACE_RGBA
    )
    _append_face_tris(
        f_verts, f_cols, viewer._face_triangles, detection.outlet_face_id, OUTLET_FACE_RGBA
    )
    viewer._set_buffer("face_selected", f_verts, f_cols, GL_TRIANGLES)

    e_verts: list[tuple[float, float, float]] = []
    e_cols: list[tuple[float, float, float, float]] = []
    segs = getattr(viewer, "_edge_segments", ())
    _append_port_edges(
        e_verts,
        e_cols,
        segs,
        {detection.entry_port_id} if detection.entry_port_id else set(),
        INLET_EDGE_RGBA,
    )
    _append_port_edges(
        e_verts,
        e_cols,
        segs,
        {detection.exit_port_id} if detection.exit_port_id else set(),
        OUTLET_EDGE_RGBA,
    )
    arrow_len = max(14.0, float(detection.outer_radius_mm or 12.0) * 1.15)
    _append_port_arrow(
        e_verts,
        e_cols,
        model,
        detection.inlet_face_id,
        detection.inlet_normal,
        flip=True,
        length=arrow_len,
        rgba=INLET_EDGE_RGBA,
    )
    _append_port_arrow(
        e_verts,
        e_cols,
        model,
        detection.outlet_face_id,
        detection.outlet_normal,
        flip=False,
        length=arrow_len,
        rgba=OUTLET_EDGE_RGBA,
    )
    viewer._set_buffer("edge_selected", e_verts, e_cols, GL_LINES)
    if hasattr(viewer, "update"):
        viewer.update()


def apply_tube_port_3d_preview(
    viewer: Any | None,
    model: Any | None,
    detection: Any | None,
) -> None:
    """Highlight Inlet (emerald green) and Outlet (coral red) faces, rings & growth arrows."""
    if viewer is None or model is None or detection is None:
        return
    if (
        hasattr(viewer, "_set_buffer")
        and hasattr(viewer, "_face_triangles")
        and hasattr(viewer, "selection")
    ):
        _write_gl_port_preview(viewer, model, detection)
        return
    if hasattr(viewer, "set_selection"):
        face_ids = [fid for fid in (detection.inlet_face_id, detection.outlet_face_id) if fid]
        edge_ids = [eid for eid in (detection.entry_port_id, detection.exit_port_id) if eid]
        viewer.set_selection(body_ids=[], face_ids=face_ids, edge_ids=edge_ids, vertex_ids=[])


__all__ = [
    "INLET_EDGE_RGBA",
    "INLET_FACE_RGBA",
    "OUTLET_EDGE_RGBA",
    "OUTLET_FACE_RGBA",
    "TubePortCandidate",
    "apply_tube_port_3d_preview",
    "build_detection_with_ports",
    "list_tube_port_candidates",
]
