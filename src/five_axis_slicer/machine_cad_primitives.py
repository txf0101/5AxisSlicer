"""Vectorized CAD primitives and standard hardware builders for 5-axis printer meshes.

Outputs contiguous ``float32`` arrays of shape ``(N, 11)`` laid out as
``[x, y, z, nx, ny, nz, r, g, b, metallic, roughness]`` with outward CCW winding.
"""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

Vec3 = tuple[float, float, float]
Material = tuple[float, float, float, float, float]

MAT_ALU_EXTRUSION: Material = (0.72, 0.75, 0.79, 0.68, 0.32)
MAT_ALU_CNC: Material = (0.77, 0.80, 0.84, 0.72, 0.30)
MAT_ALU_DARK: Material = (0.24, 0.27, 0.31, 0.62, 0.32)
MAT_ALU_BLACK: Material = (0.19, 0.21, 0.25, 0.48, 0.38)
MAT_CARBON_BEAM: Material = (0.16, 0.18, 0.21, 0.35, 0.28)
MAT_TEAL_ANODIZED: Material = (0.09, 0.49, 0.56, 0.68, 0.25)
MAT_CHROME_ROD: Material = (0.88, 0.90, 0.93, 0.92, 0.12)
MAT_STAINLESS_RAIL: Material = (0.78, 0.81, 0.85, 0.85, 0.18)
MAT_HIWIN_GREEN: Material = (0.14, 0.56, 0.28, 0.18, 0.42)
MAT_HIWIN_RED: Material = (0.72, 0.18, 0.18, 0.18, 0.42)
MAT_BRASS: Material = (0.89, 0.69, 0.24, 0.88, 0.20)
MAT_PEI_GOLD: Material = (0.80, 0.58, 0.19, 0.36, 0.38)
MAT_SILICONE_BLUE: Material = (0.14, 0.48, 0.82, 0.06, 0.55)
MAT_STATOR_BLACK: Material = (0.16, 0.18, 0.22, 0.30, 0.46)
MAT_POLYMER_DARK: Material = (0.22, 0.24, 0.28, 0.10, 0.54)
MAT_RUBBER_BELT: Material = (0.13, 0.14, 0.17, 0.06, 0.70)
MAT_SPIDER_RED: Material = (0.78, 0.16, 0.18, 0.12, 0.42)

_BOX_F = np.array(
    [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [2, 3, 7, 6], [0, 4, 7, 3], [1, 2, 6, 5]]
)
_BOX_N = np.array([[0, 0, -1], [0, 0, 1], [0, -1, 0], [0, 1, 0], [-1, 0, 0], [1, 0, 0]], np.float32)
_QIDX = np.array([0, 1, 2, 0, 2, 3], dtype=np.intp)
_MGN_HALF = ((6.0, 0.0), (6.0, 3.0), (4.7, 4.0), (4.7, 5.2), (6.0, 6.2), (6.0, 7.4), (5.4, 8.0))
_MGN12_POLY = np.array([*_MGN_HALF, *((-x, y) for x, y in reversed(_MGN_HALF))], dtype=np.float64)


def _empty() -> np.ndarray:
    return np.empty((0, 11), dtype=np.float32)


def _v3(v: Vec3) -> np.ndarray:
    return np.asarray(v, dtype=np.float64)


def _roll(a: np.ndarray) -> np.ndarray:
    return np.concatenate((a[1:], a[:1]), axis=0)


def _basis(u: np.ndarray, v: np.ndarray, w: np.ndarray) -> np.ndarray:
    return np.column_stack((u, v, w))


def _freeze(arr: np.ndarray) -> np.ndarray:
    arr.setflags(write=False)
    return arr


def _q(val: float) -> float:
    return round(float(val), 2)


def _cross3(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return np.array(
        (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
    )


def _unit(vec: np.ndarray, fb: Vec3 = (0.0, 0.0, 1.0)) -> np.ndarray:
    n = math.sqrt(float(vec[0] * vec[0] + vec[1] * vec[1] + vec[2] * vec[2]))
    return np.asarray(fb, dtype=np.float64) if n <= 1e-12 else vec / n


@lru_cache(maxsize=16)
def _unit_circle(sides: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    ang = np.linspace(0.0, 2.0 * math.pi, sides + 1)[:-1]
    ca, sa = np.cos(ang), np.sin(ang)
    return _freeze(ca), _freeze(sa), _freeze(_roll(ca)), _freeze(_roll(sa))


def _pack(pos: np.ndarray, norm: np.ndarray, mat: Material) -> np.ndarray:
    if pos.shape[0] == 0:
        return _empty()
    out = np.empty((pos.shape[0], 11), dtype=np.float32)
    out[:, :3], out[:, 3:6], out[:, 6:11] = pos, norm, mat
    return out


def _quads(
    q00: np.ndarray,
    q10: np.ndarray,
    q11: np.ndarray,
    q01: np.ndarray,
    n0: np.ndarray,
    n1: np.ndarray,
    mat: Material,
) -> np.ndarray:
    m = q00.shape[0]
    pos, nrm = np.empty((m * 6, 3), np.float32), np.empty((m * 6, 3), np.float32)
    pos[0::6], pos[1::6], pos[2::6], pos[3::6], pos[4::6], pos[5::6] = q00, q10, q11, q00, q11, q01
    nrm[0::6], nrm[1::6], nrm[2::6], nrm[3::6], nrm[4::6], nrm[5::6] = n0, n1, n1, n0, n1, n0
    return _pack(pos, nrm, mat)


def _cap_fan(
    ring: np.ndarray, ctr: np.ndarray, nrm: np.ndarray, mat: Material, flip: bool
) -> np.ndarray:
    m, nxt = ring.shape[0], _roll(ring)
    pos = np.empty((m * 3, 3), dtype=np.float32)
    pos[0::3], pos[1::3], pos[2::3] = ctr, (nxt if flip else ring), (ring if flip else nxt)
    return _pack(pos, np.broadcast_to(nrm, (m * 3, 3)), mat)


def _hollow_band(
    o0: np.ndarray,
    o1: np.ndarray,
    i0: np.ndarray,
    i1: np.ndarray,
    on0: np.ndarray,
    on1: np.ndarray,
    in0: np.ndarray,
    in1: np.ndarray,
    w: np.ndarray,
    mat: Material,
) -> np.ndarray:
    nt = np.broadcast_to(w, (o0.shape[0], 3))
    c0 = _quads(o0, _roll(o0), _roll(o1), o1, on0, on1, mat)
    c1 = _quads(i1, _roll(i1), _roll(i0), i0, in0, in1, mat)
    c2 = _quads(i1, o1, _roll(o1), _roll(i1), nt, nt, mat)
    return pack_parts([c0, c1, c2, _quads(o0, i0, _roll(i0), _roll(o0), -nt, -nt, mat)])


def _cyl_z(
    out: list[np.ndarray],
    z0: float,
    z1: float,
    r: float,
    mat: Material,
    x: float = 0.0,
    y: float = 0.0,
    sides: int = 20,
    caps: bool = True,
) -> None:
    append_cylinder_axis(out, (x, y, z0), (x, y, z1), r, r, mat, sides=sides, caps=caps)


def _poly_area(poly: np.ndarray) -> float:
    nxt = _roll(poly)
    return 0.5 * float(np.sum(poly[:, 0] * nxt[:, 1] - nxt[:, 0] * poly[:, 1]))


def _is_ear(poly: np.ndarray, order: list[int], pos: int) -> bool:
    n = len(order)
    ia, ib, ic = order[(pos - 1) % n], order[pos], order[(pos + 1) % n]
    a, b, c = poly[ia], poly[ib], poly[ic]
    if (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]) <= 1e-10:
        return False
    for k in order:
        if k in (ia, ib, ic):
            continue
        p = poly[k]
        s = (
            (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]),
            (c[0] - b[0]) * (p[1] - b[1]) - (c[1] - b[1]) * (p[0] - b[0]),
            (a[0] - c[0]) * (p[1] - c[1]) - (a[1] - c[1]) * (p[0] - c[0]),
        )
        if min(s) >= -1e-9:
            return False
    return True


def _triangulate_ccw(poly: np.ndarray) -> np.ndarray:
    order, tris, idx = list(range(poly.shape[0])), [], 0
    for _ in range(len(order) * len(order)):
        if len(order) <= 3:
            break
        if _is_ear(poly, order, (pos := idx % len(order))):
            n = len(order)
            tris.append((order[(pos - 1) % n], order[pos], order[(pos + 1) % n]))
            del order[pos]
            idx = pos % len(order)
        else:
            idx += 1
    return np.asarray([*tris, (order[0], order[1], order[2])] if len(order) == 3 else tris, np.intp)


def _chamfer_rect(w: float, h: float, ch: float) -> np.ndarray:
    hx, hy, c = w * 0.5, h * 0.5, max(0.0, min(ch, min(w, h) * 0.225))
    a, b = ((hx - c, -hy), (hx, -hy + c)), ((hx, hy - c), (hx - c, hy))
    return np.asarray([*a, *b, *((-x, -y) for x, y in a), *((-x, -y) for x, y in b)], np.float64)


def _edge_normals(poly: np.ndarray, ex: np.ndarray, ey: np.ndarray) -> np.ndarray:
    e = _roll(poly) - poly
    sn = e[:, 1:2] * ex - e[:, :1] * ey
    return sn / np.maximum(np.linalg.norm(sn, axis=1, keepdims=True), 1e-12)


def pack_parts(chunks: list[np.ndarray]) -> np.ndarray:
    """Concatenate non-empty ``(N, 11)`` vertex chunks into a contiguous ``float32`` array."""
    valid = [c for c in chunks if c.size > 0]
    return _empty() if not valid else np.ascontiguousarray(np.vstack(valid), dtype=np.float32)


def transform_part(
    verts: np.ndarray, rot3: np.ndarray | None = None, offset: Vec3 = (0.0, 0.0, 0.0)
) -> np.ndarray:
    """Apply an optional 3x3 rotation and translation to an ``(N, 11)`` mesh array."""
    if verts.size == 0:
        return _empty()
    out = np.ascontiguousarray(verts, dtype=np.float32).copy()
    if rot3 is not None:
        r = np.asarray(rot3, dtype=np.float32)
        out[:, :3] = out[:, :3] @ r.T
        nrm = out[:, 3:6] @ r.T
        lens = np.linalg.norm(nrm, axis=1, keepdims=True)
        out[:, 3:6] = np.where(lens > 1e-8, nrm / np.maximum(lens, 1e-8), nrm)
    out[:, :3] += np.asarray(offset, dtype=np.float32)
    return out


def orthonormal_frame(
    axis_dir: Vec3, up_hint: Vec3 = (0.0, 0.0, 1.0)
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build a right-handed orthonormal frame ``(u, v, w)`` with ``w`` along ``axis_dir``."""
    w, hint = _unit(_v3(axis_dir)), _unit(_v3(up_hint))
    if abs(float(hint[0] * w[0] + hint[1] * w[1] + hint[2] * w[2])) > 0.98:
        hint = _v3((0.0, 1.0, 0.0) if abs(w[2]) > 0.9 else (0.0, 0.0, 1.0))
    u = _unit(_cross3(hint, w))
    return u, _cross3(w, u), w


def extrude_polygon_2d(
    poly_uv: np.ndarray, p0: Vec3, p1: Vec3, up_hint: Vec3, mat: Material, *, caps: bool = True
) -> np.ndarray:
    """Extrude a closed 2D CCW contour ``(K, 2)`` from ``p0`` to ``p1``."""
    poly, start, end = np.asarray(poly_uv, np.float64), _v3(p0), _v3(p1)
    if poly.shape[0] < 3 or float(np.linalg.norm(end - start)) <= 1e-8:
        return _empty()
    if _poly_area(poly) < 0.0:
        poly = poly[::-1].copy()
    u, v, w = orthonormal_frame(tuple((end - start).tolist()), up_hint)
    pts0, pts1 = (
        start + poly[:, :1] * u + poly[:, 1:2] * v,
        end + poly[:, :1] * u + poly[:, 1:2] * v,
    )
    sn = _edge_normals(poly, u, v)
    chunks = [_quads(pts0, _roll(pts0), _roll(pts1), pts1, sn, sn, mat)]
    if caps and (tris := _triangulate_ccw(poly)).size > 0:
        nt = np.broadcast_to(w, (tris.shape[0] * 3, 3))
        chunks += [
            _pack(pts0[tris[:, ::-1]].reshape(-1, 3), -nt, mat),
            _pack(pts1[tris].reshape(-1, 3), nt, mat),
        ]
    return pack_parts(chunks)


def append_box_mat(out: list[np.ndarray], center: Vec3, size: Vec3, mat: Material) -> None:
    """Append an axis-aligned rectangular prism with flat face normals."""
    cx, cy, cz = center
    hx, hy, hz = size[0] * 0.5, size[1] * 0.5, size[2] * 0.5
    pts = [
        (cx + sx, cy + sy, cz + sz)
        for sz in (-hz, hz)
        for sy, sx in ((-hy, -hx), (-hy, hx), (hy, hx), (hy, -hx))
    ]
    pos = np.asarray(pts, dtype=np.float32)[_BOX_F[:, _QIDX]].reshape(-1, 3)
    out.append(_pack(pos, np.repeat(_BOX_N, 6, axis=0), mat))


def _bevel_geometry(hx: float, hy: float, hz: float, c: float) -> tuple[np.ndarray, ...]:
    ix, iy, iz, s2, s3 = hx - c, hy - c, hz - c, 0.70710678, 0.57735027
    quads = [
        [[hx, -iy, -iz], [hx, iy, -iz], [hx, iy, iz], [hx, -iy, iz]],
        [[-hx, iy, -iz], [-hx, -iy, -iz], [-hx, -iy, iz], [-hx, iy, iz]],
        [[ix, hy, -iz], [-ix, hy, -iz], [-ix, hy, iz], [ix, hy, iz]],
        [[-ix, -hy, -iz], [ix, -hy, -iz], [ix, -hy, iz], [-ix, -hy, iz]],
        [[-ix, -iy, hz], [ix, -iy, hz], [ix, iy, hz], [-ix, iy, hz]],
        [[ix, -iy, -hz], [-ix, -iy, -hz], [-ix, iy, -hz], [ix, iy, -hz]],
    ]
    norms: list[list[float]] = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]]
    for a in (-1.0, 1.0):
        for b in (-1.0, 1.0):
            es = (
                (
                    [
                        [a * hx, b * iy, -iz],
                        [a * ix, b * hy, -iz],
                        [a * ix, b * hy, iz],
                        [a * hx, b * iy, iz],
                    ],
                    [a * s2, b * s2, 0.0],
                ),
                (
                    [
                        [a * ix, -iy, b * hz],
                        [a * hx, -iy, b * iz],
                        [a * hx, iy, b * iz],
                        [a * ix, iy, b * hz],
                    ],
                    [a * s2, 0.0, b * s2],
                ),
                (
                    [
                        [-ix, a * hy, b * iz],
                        [-ix, a * iy, b * hz],
                        [ix, a * iy, b * hz],
                        [ix, a * hy, b * iz],
                    ],
                    [0.0, a * s2, b * s2],
                ),
            )
            for p, n in es:
                quads.append(p if a * b > 0 else [p[1], p[0], p[3], p[2]])
                norms.append(n)
    ct, cn = [], []
    for sx, sy, sz in ((x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)):
        t = [[sx * hx, sy * iy, sz * iz], [sx * ix, sy * hy, sz * iz], [sx * ix, sy * iy, sz * hz]]
        ct.append(t if sx * sy * sz > 0 else [t[0], t[2], t[1]])
        cn.append([sx * s3, sy * s3, sz * s3])
    return np.asarray(quads), np.asarray(norms), np.asarray(ct), np.asarray(cn)


def append_chamfered_box(
    out: list[np.ndarray], center: Vec3, size: Vec3, mat: Material, *, chamfer: float = 1.2
) -> None:
    """Append a 12-edge chamfered prism (44 triangles) centered at ``center``."""
    sx, sy, sz = size
    c = min(float(chamfer), 0.35 * min(sx, sy, sz))
    if c <= 1e-4:
        append_box_mat(out, center, size, mat)
        return
    off = _v3(center)
    q, qn, ct, cn = _bevel_geometry(sx * 0.5, sy * 0.5, sz * 0.5, c)
    pos = np.vstack(((q + off)[:, _QIDX, :].reshape(-1, 3), (ct + off).reshape(-1, 3)))
    out.append(_pack(pos, np.vstack((np.repeat(qn, 6, 0), np.repeat(cn, 3, 0))), mat))


def append_cylinder_axis(
    out: list[np.ndarray],
    p0: Vec3,
    p1: Vec3,
    r0: float,
    r1: float,
    mat: Material,
    *,
    sides: int = 28,
    caps: bool = True,
) -> None:
    """Append a cylinder or conical frustum between ``p0`` and ``p1``."""
    a, b, w, rad, _, length = _rad_ring(p0, p1, sides)
    if length <= 1e-8 or (r0 <= 1e-8 and r1 <= 1e-8):
        return
    sn = rad + ((r0 - r1) / length) * w
    sn /= np.maximum(np.linalg.norm(sn, axis=1, keepdims=True), 1e-12)
    r0p, r1p = a + r0 * rad, b + r1 * rad
    chunks = [_quads(r0p, _roll(r0p), _roll(r1p), r1p, sn, _roll(sn), mat)]
    if caps and r0 > 1e-6:
        chunks.append(_cap_fan(r0p, a, -w, mat, True))
    if caps and r1 > 1e-6:
        chunks.append(_cap_fan(r1p, b, w, mat, False))
    out.append(pack_parts(chunks))


def append_tube_axis(
    out: list[np.ndarray],
    p0: Vec3,
    p1: Vec3,
    r_outer: float,
    r_inner: float,
    mat: Material,
    *,
    sides: int = 28,
) -> None:
    """Append a hollow cylindrical tube with inner/outer walls and annular endcaps."""
    a, b, w, rad, _, length = _rad_ring(p0, p1, sides)
    if length <= 1e-8 or r_outer <= r_inner + 1e-6:
        return
    nr = _roll(rad)
    o0, o1, i0, i1 = a + r_outer * rad, b + r_outer * rad, a + r_inner * rad, b + r_inner * rad
    out.append(_hollow_band(o0, o1, i0, i1, rad, nr, -rad, -nr, w, mat))


def _rad_ring(
    p0: Vec3, p1: Vec3, sides: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    a, b = _v3(p0), _v3(p1)
    delta = b - a
    u, v, w = orthonormal_frame(tuple(delta.tolist()))
    ca, sa, _, _ = _unit_circle(sides)
    length = math.sqrt(float(delta[0] * delta[0] + delta[1] * delta[1] + delta[2] * delta[2]))
    return a, b, w, ca[:, None] * u + sa[:, None] * v, delta, length


def append_revolved_profile(
    out: list[np.ndarray],
    profile_rz: tuple[tuple[float, float], ...],
    mat: Material,
    *,
    sides: int = 40,
    z_shift: float = 0.0,
) -> None:
    """Revolve an ``(r, z)`` profile around +Z with crisp creases between segments."""
    if len(profile_rz) < 2:
        return
    prof = np.asarray(profile_rz, dtype=np.float64)
    dr, dz = np.diff(prof[:, 0]), np.diff(prof[:, 1])
    seg, r0, r1 = np.hypot(dr, dz), prof[:-1, 0], prof[1:, 0]
    mask = (seg > 1e-8) & ((r0 > 1e-8) | (r1 > 1e-8))
    ca, sa, nca, nsa = _unit_circle(sides)
    chunks: list[np.ndarray] = []
    if np.any(mask):
        r0v, r1v = r0[mask, None], r1[mask, None]
        z0v, z1v = prof[:-1, 1][mask, None] + z_shift, prof[1:, 1][mask, None] + z_shift
        nrv, nzv = (dz[mask] / seg[mask])[:, None], (-dr[mask] / seg[mask])[:, None]
        shp = (r0v.shape[0], sides)
        zg0, zg1, ng = (np.broadcast_to(v, shp) for v in (z0v, z1v, nzv))
        s6 = (
            (r0v, ca, sa, zg0),
            (r0v, nca, nsa, zg0),
            (r1v, nca, nsa, zg1),
            (r1v, ca, sa, zg1),
            (nrv, ca, sa, ng),
            (nrv, nca, nsa, ng),
        )
        p = [np.stack((r * c, r * s, z), -1).reshape(-1, 3) for r, c, s, z in s6]
        chunks.append(_quads(p[0], p[1], p[2], p[3], p[4], p[5], mat))
    for (r, zr), sgn in ((profile_rz[0], -1.0), (profile_rz[-1], 1.0)):
        if r > 1e-5:
            z = zr + z_shift
            ring = np.column_stack((r * ca, r * sa, np.full(sides, z)))
            chunks.append(_cap_fan(ring, np.array((0, 0, z)), np.array((0, 0, sgn)), mat, sgn < 0))
    if chunks:
        out.append(pack_parts(chunks))


def append_hex_nut_z(
    out: list[np.ndarray],
    cx: float,
    cy: float,
    z0: float,
    z1: float,
    flat_to_flat: float,
    mat: Material,
    *,
    chamfer_top: bool = True,
) -> None:
    """Append a Z-aligned hexagonal nut with optional beveled top lip."""
    if z1 <= z0 + 1e-6:
        return
    ang = np.linspace(0.0, 2.0 * math.pi, 7)[:-1]
    rad = flat_to_flat / math.sqrt(3.0)
    poly = np.column_stack((rad * np.cos(ang), rad * np.sin(ang)))
    ch = min(0.18 * (z1 - z0), 0.7) if chamfer_top else 0.0
    zm = z1 - ch
    out.append(
        extrude_polygon_2d(poly, (cx, cy, z0), (cx, cy, zm), (0, 1, 0), mat, caps=not chamfer_top)
    )
    if chamfer_top and ch > 1e-4:
        rm = np.column_stack((cx + poly[:, 0], cy + poly[:, 1], np.full(6, zm)))
        rt = np.column_stack((cx + 0.86 * poly[:, 0], cy + 0.86 * poly[:, 1], np.full(6, z1)))
        rb = np.column_stack((cx + poly[:, 0], cy + poly[:, 1], np.full(6, z0)))
        mn = np.column_stack(
            (np.cos(ang + math.pi / 6), np.sin(ang + math.pi / 6), np.full(6, 0.7))
        )
        mn /= np.linalg.norm(mn, axis=1, keepdims=True)
        out.append(_quads(rm, _roll(rm), _roll(rt), rt, mn, mn, mat))
        out.append(_cap_fan(rt, np.array((cx, cy, z1)), np.array((0, 0, 1)), mat, False))
        out.append(_cap_fan(rb, np.array((cx, cy, z0)), np.array((0, 0, -1)), mat, True))


def append_tri_gusset(
    out: list[np.ndarray],
    corner: Vec3,
    dir_a: Vec3,
    len_a: float,
    dir_b: Vec3,
    len_b: float,
    thickness: float,
    mat: Material,
) -> None:
    """Append a triangular gusset plate spanning ``dir_a * len_a`` and ``dir_b * len_b``."""
    da, db = _unit(_v3(dir_a)), _unit(_v3(dir_b))
    axis = _unit(_cross3(da, db))
    u, v, _ = orthonormal_frame(tuple(axis.tolist()), tuple(db.tolist()))
    pa, pb, c, h = da * len_a, db * len_b, _v3(corner), axis * (thickness * 0.5)
    poly = np.array([[0.0, 0.0], [float(pa @ u), float(pa @ v)], [float(pb @ u), float(pb @ v)]])
    p0, p1 = tuple((c - h).tolist()), tuple((c + h).tolist())
    out.append(extrude_polygon_2d(poly, p0, p1, tuple(v.tolist()), mat))


def _tslot_pts(span: float, centers: tuple[float, ...]) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for c in centers:
        pts.extend([(c - 3.0, span), (c - 3.0, span - 4.2), (c + 3.0, span - 4.2), (c + 3.0, span)])
    return pts


def _extrusion_poly(
    hx: float, hy: float, sx: tuple[float, ...], sy: tuple[float, ...]
) -> np.ndarray:
    c = 1.2
    pts = [(-hx + c, -hy), *((x, -y) for x, y in _tslot_pts(hy, sx)), (hx - c, -hy)]
    pts += [(hx, -hy + c), *((y, x) for x, y in _tslot_pts(hx, sy)), (hx, hy - c)]
    pts += [(hx - c, hy), *((x, y) for x, y in _tslot_pts(hy, sx)[::-1]), (-hx + c, hy)]
    pts += [(-hx, hy - c), *((-y, x) for x, y in _tslot_pts(hx, sy)[::-1]), (-hx, -hy + c)]
    return np.asarray(pts, dtype=np.float64)


_TSLOT_2020 = _extrusion_poly(10.0, 10.0, (0.0,), (0.0,))
_TSLOT_2040 = _extrusion_poly(10.0, 20.0, (0.0,), (-10.0, 10.0))


@lru_cache(maxsize=16)
def _proto_extrusion(kind: str, mat: Material, slot_mat: Material) -> np.ndarray:
    sy: tuple[float, ...] = (-10.0, 10.0) if kind == "2040" else (0.0,)
    poly, hy = (_TSLOT_2040, 20.0) if kind == "2040" else (_TSLOT_2020, 10.0)
    chunks = [extrude_polygon_2d(poly, (0, 0, 0), (0, 0, 1), (0, 1, 0), mat)]
    stx = np.array([[-2.6, -0.35], [2.6, -0.35], [2.6, 0.35], [-2.6, 0.35]])
    specs = [(stx, 0.0, s * (hy - 3.815)) for s in (-1.0, 1.0)]
    specs += [(stx[:, ::-1], s * 6.185, cy) for cy in sy for s in (-1.0, 1.0)]
    for st, ox, oy in specs:
        chunks.append(
            extrude_polygon_2d(st, (ox, oy, 0), (ox, oy, 1), (0, 1, 0), slot_mat, caps=False)
        )
    return _freeze(pack_parts(chunks))


def _place_extrusion(
    out: list[np.ndarray], kind: str, p0: Vec3, p1: Vec3, hint: Vec3, mat: Material, sm: Material
) -> None:
    d = _v3(p1) - _v3(p0)
    ln = math.sqrt(float(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]))
    if ln <= 1e-8:
        return
    tpl = _proto_extrusion(kind, mat, sm)
    rot = np.asarray(_basis(*orthonormal_frame(tuple(d.tolist()), hint)), np.float32)
    res = tpl.copy()
    res[:, 2] *= np.float32(ln)
    res[:, :3] = res[:, :3] @ rot.T + np.asarray(p0, np.float32)
    res[:, 3:6] = tpl[:, 3:6] @ rot.T
    out.append(res)


def append_extrusion_2020(
    out: list[np.ndarray],
    p0: Vec3,
    p1: Vec3,
    *,
    up_hint: Vec3 = (0.0, 0.0, 1.0),
    mat: Material = MAT_ALU_EXTRUSION,
    slot_mat: Material = MAT_ALU_BLACK,
) -> None:
    """Append a 20x20 mm T-slot extrusion with chamfered corners and dark slot cores."""
    _place_extrusion(out, "2020", p0, p1, up_hint, mat, slot_mat)


def append_extrusion_2040(
    out: list[np.ndarray],
    p0: Vec3,
    p1: Vec3,
    *,
    wide_dir: Vec3 = (1.0, 0.0, 0.0),
    mat: Material = MAT_ALU_EXTRUSION,
    slot_mat: Material = MAT_ALU_BLACK,
) -> None:
    """Append a heavy 20x40 mm dual T-slot extrusion (40 mm along ``wide_dir``)."""
    _place_extrusion(out, "2040", p0, p1, wide_dir, mat, slot_mat)


@lru_cache(maxsize=32)
def _proto_bracket2020(size_q: float, mat: Material) -> np.ndarray:
    t, w, hs, sb = 3.6, size_q * 0.88, size_q * 0.5, size_q * 0.55
    chunks: list[np.ndarray] = []
    for c, sz, b0, b1 in (
        ((hs, t * 0.5, 0), (size_q, t, w), (sb, t, 0), (sb, t + 2.2, 0)),
        ((t * 0.5, hs, 0), (t, size_q, w), (t, sb, 0), (t + 2.2, sb, 0)),
    ):
        append_chamfered_box(chunks, c, sz, mat, chamfer=0.5)
        append_cylinder_axis(chunks, b0, b1, 4.2, 3.8, MAT_CHROME_ROD, sides=16)
    for sgn in (-1.0, 1.0):
        wc = (t, t, sgn * (w * 0.5 - 1.4))
        append_tri_gusset(chunks, wc, (1, 0, 0), size_q - t, (0, 1, 0), size_q - t, 2.4, mat)
    return _freeze(pack_parts(chunks))


def append_corner_bracket_2020(
    out: list[np.ndarray],
    corner: Vec3,
    dir1: Vec3,
    dir2: Vec3,
    normal_dir: Vec3,
    *,
    size: float = 20.0,
    mat: Material = MAT_ALU_BLACK,
) -> None:
    """Append a cast 2020 L-gusset corner bracket with two stainless M5 button screws."""
    del normal_dir
    d1, d2 = _unit(_v3(dir1)), _unit(_v3(dir2))
    e3 = _unit(_cross3(d1, d2))
    e2 = _unit(_cross3(e3, d1))
    out.append(transform_part(_proto_bracket2020(_q(size), mat), _basis(d1, e2, e3), corner))


def append_mgn12_rail(
    out: list[np.ndarray],
    p0: Vec3,
    p1: Vec3,
    normal_dir: Vec3,
    *,
    mat: Material = MAT_STAINLESS_RAIL,
) -> None:
    """Append a profiled 12x8 mm MGN12 linear rail with M3 counterbore bolts every 25 mm."""
    a, b = _v3(p0), _v3(p1)
    delta = b - a
    length = float(np.linalg.norm(delta))
    if length <= 1e-6:
        return
    chunks = [extrude_polygon_2d(_MGN12_POLY, p0, p1, normal_dir, mat)]
    _, v, w = orthonormal_frame(tuple(delta.tolist()), normal_dir)
    for i in range(max(1, int(length // 25.0))):
        if (dist := 12.5 + i * 25.0) >= length - 5.0:
            break
        bp = a + w * dist + v * 7.85
        append_cylinder_axis(
            chunks,
            tuple(bp.tolist()),
            tuple((bp + v * 0.4).tolist()),
            2.4,
            2.4,
            MAT_ALU_BLACK,
            sides=12,
        )
    out.append(pack_parts(chunks))


@lru_cache(maxsize=32)
def _proto_mgn12h() -> np.ndarray:
    tmp: list[np.ndarray] = []
    append_chamfered_box(tmp, (0, 7.2, 0), (27.0, 10.6, 32.0), MAT_STAINLESS_RAIL, chamfer=0.8)
    for sgn in (-1.0, 1.0):
        append_chamfered_box(
            tmp, (0, 7.2, sgn * 19.25), (26.4, 10.0, 6.5), MAT_HIWIN_GREEN, chamfer=0.6
        )
        append_box_mat(tmp, (0, 7.4, sgn * 15.8), (25.2, 9.2, 1.2), MAT_HIWIN_RED)
    for sx, sz in ((x, z) for x in (-10.0, 10.0) for z in (-10.0, 10.0)):
        append_cylinder_axis(
            tmp, (sx, 12.3, sz), (sx, 13.7, sz), 2.1, 2.1, MAT_CHROME_ROD, sides=12
        )
    return _freeze(pack_parts(tmp))


def append_mgn12h_carriage(
    out: list[np.ndarray], center: Vec3, rail_dir: Vec3, normal_dir: Vec3
) -> None:
    """Append an MGN12H linear carriage with green end-wipers, red trim, and 4 M3 bolts."""
    out.append(
        transform_part(_proto_mgn12h(), _basis(*orthonormal_frame(rail_dir, normal_dir)), center)
    )


@lru_cache(maxsize=32)
def _proto_nema17(body_len_q: float, shaft_len_q: float, pulley_r_q: float) -> np.ndarray:
    bf, br = min(9.0, body_len_q * 0.25), min(8.0, body_len_q * 0.22)
    st = max(4.0, body_len_q - bf - br)
    fp, sp = _chamfer_rect(42.3, 42.3, 5.2), _chamfer_rect(41.2, 41.2, 5.8)
    tmp = [
        extrude_polygon_2d(fp, (0, 0, -bf), (0, 0, 0), (0, 1, 0), MAT_ALU_CNC),
        extrude_polygon_2d(sp, (0, 0, -bf - st), (0, 0, -bf), (0, 1, 0), MAT_STATOR_BLACK),
        extrude_polygon_2d(fp, (0, 0, -body_len_q), (0, 0, -bf - st), (0, 1, 0), MAT_ALU_CNC),
    ]
    _cyl_z(tmp, 0.0, 2.0, 11.0, MAT_ALU_CNC, sides=24)
    _cyl_z(tmp, 1.5, shaft_len_q, 2.5, MAT_CHROME_ROD, sides=16)
    for sx, sy in ((x, y) for x in (-15.5, 15.5) for y in (-15.5, 15.5)):
        append_cylinder_axis(tmp, (sx, sy, 0), (sx, sy, 1.8), 2.3, 2.1, MAT_CHROME_ROD, sides=10)
    if pulley_r_q > 0.0:
        append_gt2_pulley(
            tmp, (0, 0, max(5.5, shaft_len_q - 5.0)), (0, 0, 1), radius=pulley_r_q, width=8.5
        )
    return _freeze(pack_parts(tmp))


def append_nema17_motor(
    out: list[np.ndarray],
    mount_center: Vec3,
    shaft_dir: Vec3,
    up_dir: Vec3,
    *,
    body_len: float = 38.0,
    shaft_len: float = 16.0,
    pulley_r: float = 6.5,
) -> None:
    """Append a NEMA 17 stepper motor with endbells, stator core, M3 bolts, and optional pulley."""
    proto = _proto_nema17(_q(body_len), _q(shaft_len), _q(pulley_r))
    out.append(transform_part(proto, _basis(*orthonormal_frame(shaft_dir, up_dir)), mount_center))


@lru_cache(maxsize=32)
def _proto_pancake36(body_len_q: float) -> np.ndarray:
    fl = min(3.8, body_len_q * 0.22)
    tmp: list[np.ndarray] = []
    for z0, z1, r, m in (
        (-fl, 0.0, 18.0, MAT_ALU_CNC),
        (-body_len_q + fl, -fl, 17.6, MAT_STATOR_BLACK),
        (-body_len_q, -body_len_q + fl, 18.0, MAT_ALU_CNC),
    ):
        _cyl_z(tmp, z0, z1, r, m, sides=28)
    for z in (-body_len_q * 0.35, -body_len_q * 0.65):
        _cyl_z(tmp, z - 0.5, z + 0.5, 17.95, MAT_ALU_DARK, sides=24, caps=False)
    for sx in (-19.5, 19.5):
        _cyl_z(tmp, -fl, 0.0, 4.2, MAT_ALU_CNC, x=sx, sides=16)
        append_cylinder_axis(tmp, (sx, 0, 0), (sx, 0, 1.5), 2.1, 1.9, MAT_CHROME_ROD, sides=10)
    _cyl_z(tmp, 0.0, 1.8, 11.0, MAT_ALU_CNC, sides=20)
    _cyl_z(tmp, 1.5, 10.0, 2.5, MAT_CHROME_ROD, sides=14)
    return _freeze(pack_parts(tmp))


def append_pancake_stepper_36(
    out: list[np.ndarray], mount_center: Vec3, shaft_dir: Vec3, *, body_len: float = 19.0
) -> None:
    """Append a round 36 mm pancake extruder stepper motor with mounting ears and pinion shaft."""
    out.append(
        transform_part(
            _proto_pancake36(_q(body_len)), _basis(*orthonormal_frame(shaft_dir)), mount_center
        )
    )


@lru_cache(maxsize=32)
def _proto_t8_nut() -> np.ndarray:
    ntmp: list[np.ndarray] = []
    _cyl_z(ntmp, -5.0, 6.5, 5.2, MAT_BRASS, sides=18)
    _cyl_z(ntmp, -1.8, 1.8, 11.0, MAT_BRASS, sides=18)
    for k in range(4):
        ang = k * (math.pi * 0.5) + math.pi * 0.25
        _cyl_z(ntmp, 1.8, 3.4, 2.0, MAT_CHROME_ROD, 8.0 * math.cos(ang), 8.0 * math.sin(ang), 10)
    return _freeze(pack_parts(ntmp))


def append_t8_leadscrew(
    out: list[np.ndarray], p0: Vec3, p1: Vec3, *, nut_pos: Vec3 | None = None
) -> None:
    """Append an 8 mm stainless T8 leadscrew with ACME thread profile and optional brass nut."""
    delta = _v3(p1) - _v3(p0)
    length = float(np.linalg.norm(delta))
    if length <= 1e-6:
        return
    rot = _basis(*orthonormal_frame(tuple(delta.tolist())))
    n_ribs = min(130, max(4, int(round(length / 7.0))))
    p, rr, rc = length / n_ribs, 3.55, 4.05
    pts = [(0.0, 0.0), (rr, 0.0)]
    for i in range(n_ribs):
        z = i * p
        pts.extend([(rr, z + 0.16 * p), (rc, z + 0.30 * p), (rc, z + 0.70 * p), (rr, z + 0.84 * p)])
    pts.extend([(rr, length), (0.0, length)])
    rod: list[np.ndarray] = []
    append_revolved_profile(rod, tuple(pts), MAT_CHROME_ROD, sides=16)
    chunks = [transform_part(pack_parts(rod), rot, p0)]
    if nut_pos is not None:
        chunks.append(transform_part(_proto_t8_nut(), rot, nut_pos))
    out.append(pack_parts(chunks))


@lru_cache(maxsize=32)
def _proto_plum_coupler() -> np.ndarray:
    tmp: list[np.ndarray] = []
    for z0, z1, r, m in (
        (-12.5, -3.5, 10.0, MAT_ALU_CNC),
        (-3.6, 3.6, 9.85, MAT_SPIDER_RED),
        (3.5, 12.5, 10.0, MAT_ALU_CNC),
    ):
        _cyl_z(tmp, z0, z1, r, m, sides=24)
    for z in (-8.5, 8.5):
        append_box_mat(tmp, (7.6, 0, z), (5.2, 1.0, 6.2), MAT_ALU_BLACK)
        append_cylinder_axis(tmp, (6.0, -5.0, z), (6.0, 5.0, z), 2.0, 2.0, MAT_CHROME_ROD, sides=10)
    return _freeze(pack_parts(tmp))


def append_plum_coupler(out: list[np.ndarray], center: Vec3, axis_dir: Vec3) -> None:
    """Append a 20x25 mm aluminum jaw coupler with a red elastomer spider core."""
    out.append(transform_part(_proto_plum_coupler(), _basis(*orthonormal_frame(axis_dir)), center))


@lru_cache(maxsize=32)
def _proto_sc_block(w_q: float, l_q: float, h_q: float) -> np.ndarray:
    tmp: list[np.ndarray] = []
    append_chamfered_box(tmp, (0, 0, 0), (w_q, h_q, l_q), MAT_ALU_CNC, chamfer=1.1)
    append_tube_axis(
        tmp,
        (0, 0, -l_q * 0.56),
        (0, 0, l_q * 0.56),
        h_q * 0.34,
        h_q * 0.22,
        MAT_CHROME_ROD,
        sides=22,
    )
    for sx, sz in ((x, z) for x in (-w_q * 0.35, w_q * 0.35) for z in (-l_q * 0.32, l_q * 0.32)):
        append_cylinder_axis(
            tmp, (sx, h_q * 0.48, sz), (sx, h_q * 0.56, sz), 2.6, 2.3, MAT_CHROME_ROD, sides=10
        )
    return _freeze(pack_parts(tmp))


def append_sc_pillow_block(
    out: list[np.ndarray],
    center: Vec3,
    rod_dir: Vec3,
    normal_dir: Vec3,
    *,
    width: float = 34.0,
    length: float = 30.0,
    height: float = 22.0,
) -> None:
    """Append an SC8UU/SC10UU machined pillow bearing block with chrome sleeve and M4 bolts."""
    proto = _proto_sc_block(_q(width), _q(length), _q(height))
    out.append(transform_part(proto, _basis(*orthonormal_frame(rod_dir, normal_dir)), center))


@lru_cache(maxsize=32)
def _proto_gt2_pulley(r_q: float, w_q: float, mat: Material) -> np.ndarray:
    hw, rf = w_q * 0.5, r_q + 1.6
    tmp: list[np.ndarray] = []
    p1 = ((0, -hw), (rf, -hw), (rf, -hw + 1.1), (r_q, -hw + 1.25))
    prof = (*p1, (r_q, hw - 1.25), (rf, hw - 1.1), (rf, hw), (0, hw))
    append_revolved_profile(tmp, prof, mat, sides=24)
    _cyl_z(tmp, hw - 0.1, hw + 1.2, max(2.1, r_q * 0.30), MAT_ALU_DARK, sides=16)
    return _freeze(pack_parts(tmp))


def append_gt2_pulley(
    out: list[np.ndarray],
    center: Vec3,
    axis_dir: Vec3,
    *,
    radius: float = 8.0,
    width: float = 9.0,
    mat: Material = MAT_ALU_CNC,
) -> None:
    """Append a flanged GT2 timing pulley centered on ``center`` along ``axis_dir``."""
    proto = _proto_gt2_pulley(_q(radius), _q(width), mat)
    out.append(transform_part(proto, _basis(*orthonormal_frame(axis_dir)), center))


def _belt_contour(dist: float, r1: float, r2: float, segs: int = 18) -> np.ndarray:
    alpha = math.acos(max(-0.999, min(0.999, (r1 - r2) / dist)))
    a1, a2 = np.linspace(alpha, 2.0 * math.pi - alpha, segs), np.linspace(-alpha, alpha, segs)
    p1 = np.column_stack((r1 * np.cos(a1), r1 * np.sin(a1)))
    return np.vstack((p1, np.column_stack((dist + r2 * np.cos(a2), r2 * np.sin(a2)))))


def append_timing_belt_loop(
    out: list[np.ndarray],
    c1: Vec3,
    r1: float,
    c2: Vec3,
    r2: float,
    axis_dir: Vec3,
    *,
    width: float = 6.0,
) -> None:
    """Append a closed 1.3 mm thick rubber timing belt wrapping pulleys ``(c1, r1)`` and ``(c2, r2)``."""
    p1, p2 = _v3(c1), _v3(c2)
    dist = float(np.linalg.norm(p2 - p1))
    if dist <= abs(r1 - r2) + 1e-4 or dist <= 1e-5:
        return
    ex = (p2 - p1) / dist
    ey = _unit(_cross3(_unit(_v3(axis_dir)), ex))
    w, hw = _cross3(ex, ey), width * 0.5
    inn, out_c = _belt_contour(dist, r1, r2), _belt_contour(dist, r1 + 1.3, r2 + 1.3)
    o0 = p1 + out_c[:, :1] * ex + out_c[:, 1:2] * ey - hw * w
    i0 = p1 + inn[:, :1] * ex + inn[:, 1:2] * ey - hw * w
    on = _edge_normals(out_c, ex, ey)
    out.append(
        _hollow_band(o0, o0 + width * w, i0, i0 + width * w, on, on, -on, -on, w, MAT_RUBBER_BELT)
    )


def _fan_shroud(size: float, depth: float, r_bore: float, sides: int = 36) -> np.ndarray:
    hs, hd, ch = size * 0.5, depth * 0.5, max(0.8, size * 0.08)
    ca, sa, _, _ = _unit_circle(sides)
    ro = np.minimum(
        hs / np.maximum(np.maximum(np.abs(ca), np.abs(sa)), 1e-6),
        (2.0 * hs - ch) / np.maximum(np.abs(ca) + np.abs(sa), 1e-6),
    )
    oxy, ixy = np.column_stack((ro * ca, ro * sa)), np.column_stack((r_bore * ca, r_bore * sa))
    z0, z1 = np.full(sides, -hd), np.full(sides, hd)
    on = _edge_normals(oxy, np.array((1.0, 0.0, 0.0)), np.array((0.0, 1.0, 0.0)))
    ir = np.column_stack((-ca, -sa, np.zeros(sides)))
    o0, o1 = np.column_stack((oxy, z0)), np.column_stack((oxy, z1))
    i0, i1 = np.column_stack((ixy, z0)), np.column_stack((ixy, z1))
    return _hollow_band(
        o0, o1, i0, i1, on, on, ir, _roll(ir), np.array((0, 0, 1)), MAT_POLYMER_DARK
    )


def _fan_blades(r_hub: float, r_tip: float, depth: float, blades: int) -> np.ndarray:
    ch_h, ht, cp, sp = depth * 0.34, 0.45, math.cos(math.radians(32)), math.sin(math.radians(32))
    poly = np.array(
        [
            [-ch_h * cp, -ch_h * sp],
            [ch_h * cp, ch_h * sp],
            [ch_h * cp - ht * sp, ch_h * sp + ht * cp],
            [-ch_h * cp - ht * sp, -ch_h * sp + ht * cp],
        ]
    )
    angs = [i * (2.0 * math.pi / blades) for i in range(blades)]
    ps = [
        (
            (r_hub * 0.9 * math.cos(a), r_hub * 0.9 * math.sin(a), 0),
            (r_tip * math.cos(a), r_tip * math.sin(a), 0),
        )
        for a in angs
    ]
    return pack_parts([extrude_polygon_2d(poly, p0, p1, (0, 0, 1), MAT_ALU_DARK) for p0, p1 in ps])


@lru_cache(maxsize=32)
def _proto_axial_fan(size_q: float, depth_q: float, blades: int) -> np.ndarray:
    rb, rh, hole = size_q * 0.43, size_q * 0.17, size_q * 0.40
    tmp = [_fan_shroud(size_q, depth_q, rb), _fan_blades(rh, rb * 0.94, depth_q, blades)]
    _cyl_z(tmp, -depth_q * 0.38, depth_q * 0.36, rh, MAT_STATOR_BLACK, sides=20)
    for sx, sy in ((x, y) for x in (-hole, hole) for y in (-hole, hole)):
        _cyl_z(tmp, depth_q * 0.48, depth_q * 0.56, 1.65, MAT_CHROME_ROD, x=sx, y=sy, sides=10)
    return _freeze(pack_parts(tmp))


def append_axial_fan(
    out: list[np.ndarray],
    center: Vec3,
    blow_dir: Vec3,
    up_dir: Vec3,
    *,
    size: float = 30.0,
    depth: float = 10.0,
    blades: int = 7,
) -> None:
    """Append a chamfered axial cooling fan with hollow shroud, hub, screws, and pitched blades."""
    proto = _proto_axial_fan(_q(size), _q(depth), int(blades))
    out.append(transform_part(proto, _basis(*orthonormal_frame(blow_dir, up_dir)), center))


__all__ = [
    "MAT_ALU_BLACK",
    "MAT_ALU_CNC",
    "MAT_ALU_DARK",
    "MAT_ALU_EXTRUSION",
    "MAT_BRASS",
    "MAT_CARBON_BEAM",
    "MAT_CHROME_ROD",
    "MAT_HIWIN_GREEN",
    "MAT_HIWIN_RED",
    "MAT_PEI_GOLD",
    "MAT_POLYMER_DARK",
    "MAT_RUBBER_BELT",
    "MAT_SILICONE_BLUE",
    "MAT_SPIDER_RED",
    "MAT_STAINLESS_RAIL",
    "MAT_STATOR_BLACK",
    "MAT_TEAL_ANODIZED",
    "Material",
    "Vec3",
    "append_axial_fan",
    "append_box_mat",
    "append_chamfered_box",
    "append_corner_bracket_2020",
    "append_cylinder_axis",
    "append_extrusion_2020",
    "append_extrusion_2040",
    "append_gt2_pulley",
    "append_hex_nut_z",
    "append_mgn12_rail",
    "append_mgn12h_carriage",
    "append_nema17_motor",
    "append_pancake_stepper_36",
    "append_plum_coupler",
    "append_revolved_profile",
    "append_sc_pillow_block",
    "append_t8_leadscrew",
    "append_timing_belt_loop",
    "append_tri_gusset",
    "append_tube_axis",
    "extrude_polygon_2d",
    "orthonormal_frame",
    "pack_parts",
    "transform_part",
]
