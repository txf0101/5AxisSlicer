"""Exact B-Rep-free R-Z branch-and-bound distance solver for rounded beads and nozzles."""

from __future__ import annotations

from functools import lru_cache
import heapq
import math
from typing import Any, Sequence

from ..manufacturing.coordinates import RigidTransform
from ..manufacturing.resources import NozzleProfile

Point3 = tuple[float, float, float]
Trap = tuple[float, float, float, float, float, float]
Edge2 = tuple[float, float, float, float]
RZModel = tuple[tuple[Trap, ...], tuple[Edge2, ...]]


@lru_cache(maxsize=32)
def nozzle_rz_model(profile: NozzleProfile) -> RZModel:
    rb = profile.orifice_diameter_mm / 2
    pts = profile.outer_profile_rz_mm
    traps: list[Trap] = []
    edges: list[Edge2] = [
        (rb, 0.0, pts[0][0], 0.0),
        (rb, 0.0, rb, pts[-1][1]),
        (rb, pts[-1][1], pts[-1][0], pts[-1][1]),
    ]
    for (r0, z0), (r1, z1) in zip(pts[:-1], pts[1:]):
        edges.append((r0, z0, r1, z1))
        dz = z1 - z0
        if dz <= 1e-12:
            continue
        dr = r1 - r0
        ln = math.hypot(dr, dz)
        traps.append((z0, z1, r0, dz / ln, -dr / ln, rb))
    return tuple(traps), tuple(edges)


def _pt_seg_dist2(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    denom = dx * dx + dy * dy
    t = 0.0 if denom <= 1e-30 else min(1.0, max(0.0, ((px - ax) * dx + (py - ay) * dy) / denom))
    qx, qy = ax + t * dx - px, ay + t * dy - py
    return qx * qx + qy * qy


def _rz_box_nozzle_dist(model: RZModel, r_lo: float, r_hi: float, z_lo: float, z_hi: float) -> float:
    traps, edges = model
    for z0, z1, r0, nr, nz, rb in traps:
        if r_hi < rb or z_hi < z0 or z_lo > z1:
            continue
        cr = max(r_lo, rb)
        cz = min(z_hi, z1) if nz < 0.0 else max(z_lo, z0)
        if nr * (cr - r0) + nz * (cz - z0) <= 1e-12:
            return 0.0
    best2 = math.inf
    corners = ((r_lo, z_lo), (r_lo, z_hi), (r_hi, z_lo), (r_hi, z_hi))
    for ax, ay, bx, by in edges:
        for px, py in ((ax, ay), (bx, by)):
            dx = max(0.0, r_lo - px, px - r_hi)
            dy = max(0.0, z_lo - py, py - z_hi)
            d2 = dx * dx + dy * dy
            if d2 < best2:
                best2 = d2
        for cx, cy in corners:
            d2 = _pt_seg_dist2(cx, cy, ax, ay, bx, by)
            if d2 < best2:
                best2 = d2
    return math.sqrt(best2)


def _rz_point_dist(model: RZModel, pt: Point3) -> float:
    rho = math.hypot(pt[0], pt[1])
    return _rz_box_nozzle_dist(model, rho, rho, pt[2], pt[2])


def _trap_box_dist(
    trap: Trap, r1: float, r_lo: float, r_hi: float, z_lo: float, z_hi: float
) -> float:
    tz0, tz1, r0, nr, nz, rb = trap
    if r_hi >= rb and z_hi >= tz0 and z_lo <= tz1:
        cr = max(r_lo, rb)
        cz = min(z_hi, tz1) if nz < 0.0 else max(z_lo, tz0)
        if nr * (cr - r0) + nz * (cz - tz0) <= 1e-12:
            return 0.0
    edges = ((rb, tz0, r0, tz0), (rb, tz0, rb, tz1), (rb, tz1, r1, tz1), (r0, tz0, r1, tz1))
    corners = ((r_lo, z_lo), (r_lo, z_hi), (r_hi, z_lo), (r_hi, z_hi))
    best2 = math.inf
    for ax, ay, bx, by in edges:
        for px, py in ((ax, ay), (bx, by)):
            dx = max(0.0, r_lo - px, px - r_hi)
            dy = max(0.0, z_lo - py, py - z_hi)
            best2 = min(best2, dx * dx + dy * dy)
        for cx, cy in corners:
            best2 = min(best2, _pt_seg_dist2(cx, cy, ax, ay, bx, by))
    return math.sqrt(best2)


def _hull_rz_dist(model: RZModel, pts: Sequence[Point3]) -> float:
    traps, edges = model
    n = len(pts)
    mx = sum(c[0] for c in pts) / n
    my = sum(c[1] for c in pts) / n
    mn = math.hypot(mx, my)
    ux, uy = (mx / mn, my / mn) if mn > 1e-12 else (1.0, 0.0)
    projs = [ux * c[0] + uy * c[1] for c in pts]
    r_lo = max(0.0, min(projs) - 1e-12) if mn > 1e-12 else 0.0
    r_hi = max(math.hypot(c[0], c[1]) for c in pts) + 1e-12
    z_lo = min(c[2] for c in pts) - 1e-12
    z_hi = max(c[2] for c in pts) + 1e-12
    if not traps:
        return _rz_box_nozzle_dist(model, r_lo, r_hi, z_lo, z_hi)
    best = math.inf
    for idx, trap in enumerate(traps):
        tz0, tz1, r0, nr, nz, _ = trap
        r1 = edges[3 + idx][2]
        g_cone = min(nr * (pr - r0) + nz * (c[2] - tz0) for pr, c in zip(projs, pts)) - 1e-12
        g_z = max(0.0, tz0 - z_hi, z_lo - tz1)
        if g_cone >= best and g_z >= best:
            continue
        d_trap = max(g_cone, g_z)
        if d_trap <= 0.0:
            d_trap = max(d_trap, _trap_box_dist(trap, r1, r_lo, r_hi, z_lo, z_hi))
        best = min(best, d_trap)
    return max(0.0, best)


def _lerp3(a: Point3, b: Point3, u: float) -> Point3:
    return ((1 - u) * a[0] + u * b[0], (1 - u) * a[1] + u * b[1], (1 - u) * a[2] + u * b[2])


def _wedge_dist(
    model: RZModel, c0s: Point3, c1s: Point3,
    rl0: Point3, rn0: Point3, rl1: Point3, rn1: Point3,
    ua: float, ub: float, ta: float, tb: float, ea: float, eb: float,
) -> float:
    sec = 1.0 / math.cos(0.5 * (tb - ta))
    ca, sa, cb, sb = math.cos(ta) * sec, math.sin(ta) * sec, math.cos(tb) * sec, math.sin(tb) * sec
    da0 = (ca * rl0[0] + sa * rn0[0], ca * rl0[1] + sa * rn0[1], ca * rl0[2] + sa * rn0[2])
    db0 = (cb * rl0[0] + sb * rn0[0], cb * rl0[1] + sb * rn0[1], cb * rl0[2] + sb * rn0[2])
    da1 = (ca * rl1[0] + sa * rn1[0], ca * rl1[1] + sa * rn1[1], ca * rl1[2] + sa * rn1[2])
    db1 = (cb * rl1[0] + sb * rn1[0], cb * rl1[1] + sb * rn1[1], cb * rl1[2] + sb * rn1[2])
    pts = []
    for u in (ua, ub):
        cs, da, db = _lerp3(c0s, c1s, u), _lerp3(da0, da1, u), _lerp3(db0, db1, u)
        for e in (ea, eb):
            pts.append((cs[0] + e * da[0], cs[1] + e * da[1], cs[2] + e * da[2]))
            pts.append((cs[0] + e * db[0], cs[1] + e * db[1], cs[2] + e * db[2]))
    return _hull_rz_dist(model, pts)


def _box_strip_min(
    model: RZModel, e0m: Point3, e0p: Point3, e1m: Point3, e1p: Point3,
    rn0: Point3, rn1: Point3, u0: float, u1: float, need_sep: float, best_upper: float,
) -> tuple[float, float]:
    l_scale = max(math.dist(e0m, e0p), math.dist(e1m, e1p))
    if l_scale <= 1e-12:
        return math.inf, best_upper
    u_scale = max(math.dist(e0m, e1m), math.dist(e0p, e1p), 1e-6)
    v_scale = max(math.dist(rn0, (0.0, 0.0, 0.0)), math.dist(rn1, (0.0, 0.0, 0.0)), 1e-6)
    low0 = _hull_rz_dist(model, _strip_cell_points(e0m, e0p, e1m, e1p, rn0, rn1, u0, u1, 0.0, 1.0, -1.0, 1.0))
    seq = 0
    heap: list[tuple[float, int, float, float, float, float, float, float, int]] = [
        (low0, seq, u0, u1, 0.0, 1.0, -1.0, 1.0, 0)
    ]
    pops = 0
    while heap:
        low, _, ua, ub, la, lb, va, vb, depth = heapq.heappop(heap)
        pops += 1
        um, lm = 0.5 * (ua + ub), 0.5 * (la + lb)
        bm = _lerp3(_lerp3(e0m, e1m, um), _lerp3(e0p, e1p, um), lm)
        rnm = _lerp3(rn0, rn1, um)
        dw = _rz_point_dist(model, (bm[0] + vb * rnm[0], bm[1] + vb * rnm[1], bm[2] + vb * rnm[2]))
        if dw + 1e-11 <= need_sep:
            return dw, dw
        best_upper = min(best_upper, dw)
        if low > need_sep and low >= need_sep + 0.80 * (best_upper - need_sep):
            return low, best_upper
        if depth >= 26 or pops >= 96:
            return low, best_upper
        for c_ua, c_ub, c_la, c_lb, c_va, c_vb in _strip_children(
            ua, ub, la, lb, va, vb, u_scale, l_scale, v_scale
        ):
            seq += 1
            c_low = _hull_rz_dist(
                model, _strip_cell_points(e0m, e0p, e1m, e1p, rn0, rn1, c_ua, c_ub, c_la, c_lb, c_va, c_vb)
            )
            heapq.heappush(heap, (c_low, seq, c_ua, c_ub, c_la, c_lb, c_va, c_vb, depth + 1))
    return math.inf, best_upper


def _strip_cell_points(
    e0m: Point3, e0p: Point3, e1m: Point3, e1p: Point3, rn0: Point3, rn1: Point3,
    ua: float, ub: float, la: float, lb: float, va: float, vb: float,
) -> list[Point3]:
    pts: list[Point3] = []
    for u in (ua, ub):
        pm, pp, rn = _lerp3(e0m, e1m, u), _lerp3(e0p, e1p, u), _lerp3(rn0, rn1, u)
        for t in (la, lb):
            base = _lerp3(pm, pp, t)
            for v in (va, vb):
                pts.append((base[0] + v * rn[0], base[1] + v * rn[1], base[2] + v * rn[2]))
    return pts


def _strip_children(
    ua: float, ub: float, la: float, lb: float, va: float, vb: float,
    u_scale: float, l_scale: float, v_scale: float,
) -> tuple[
    tuple[float, float, float, float, float, float],
    tuple[float, float, float, float, float, float],
]:
    du, dl, dv = (ub - ua) * u_scale, (lb - la) * l_scale, (vb - va) * v_scale
    if du >= dl and du >= dv:
        um = 0.5 * (ua + ub)
        return ((ua, um, la, lb, va, vb), (um, ub, la, lb, va, vb))
    if dl >= dv:
        lm = 0.5 * (la + lb)
        return ((ua, ub, la, lm, va, vb), (ua, ub, lm, lb, va, vb))
    vm = 0.5 * (va + vb)
    return ((ua, ub, la, lb, va, vm), (ua, ub, la, lb, vm, vb))


def rz_bead_lower_bound(
    profile: NozzleProfile, sweep: Any, corr: float,
    l0: Point3, n0: Point3, l1: Point3, n1: Point3,
    rel: RigidTransform, u0: float, u1: float, need_sep: float,
) -> float:
    model = nozzle_rz_model(profile)
    a0 = max(0.0, (sweep.start_width_mm + corr - sweep.start_height_mm) / 2)
    a1 = max(0.0, (sweep.end_width_mm + corr - sweep.end_height_mm) / 2)
    r0, r1 = sweep.start_height_mm / 2, sweep.end_height_mm / 2
    c0, c1 = sweep.start_mm, sweep.end_mm
    e0m = rel.transform_point((c0[0] - a0 * l0[0], c0[1] - a0 * l0[1], c0[2] - a0 * l0[2]))
    e0p = rel.transform_point((c0[0] + a0 * l0[0], c0[1] + a0 * l0[1], c0[2] + a0 * l0[2]))
    e1m = rel.transform_point((c1[0] - a1 * l1[0], c1[1] - a1 * l1[1], c1[2] - a1 * l1[2]))
    e1p = rel.transform_point((c1[0] + a1 * l1[0], c1[1] + a1 * l1[1], c1[2] + a1 * l1[2]))
    r_max = max((1 - u0) * r0 + u0 * r1, (1 - u1) * r0 + u1 * r1)
    coarse = _hull_rz_dist(model, (_lerp3(e0m, e1m, u0), _lerp3(e0p, e1p, u0),
                                   _lerp3(e0m, e1m, u1), _lerp3(e0p, e1p, u1))) - r_max
    dw0 = _rz_point_dist(model, _lerp3(e0m, e1m, 0.5 * (u0 + u1)))
    if (coarse > need_sep and coarse >= 0.85 * dw0) or coarse < -max(r0, r1) - 0.05:
        return coarse
    rot = rel.rotation
    rl0: Point3 = tuple(sum(rot[i][j] * l0[j] for j in range(3)) * r0 for i in range(3))  # type: ignore[assignment]
    rn0: Point3 = tuple(sum(rot[i][j] * n0[j] for j in range(3)) * r0 for i in range(3))  # type: ignore[assignment]
    rl1: Point3 = tuple(sum(rot[i][j] * l1[j] for j in range(3)) * r1 for i in range(3))  # type: ignore[assignment]
    rn1: Point3 = tuple(sum(rot[i][j] * n1[j] for j in range(3)) * r1 for i in range(3))  # type: ignore[assignment]
    worst, best_upper = _box_strip_min(model, e0m, e0p, e1m, e1p, rn0, rn1, u0, u1, need_sep, math.inf)
    if worst <= need_sep:
        return worst
    return _wedge_min(model, e0m, e0p, e1m, e1p, rl0, rn0, rl1, rn1,
                      u0, u1, max(r0, r1, 1e-6), need_sep, worst, best_upper)


def _wedge_min(
    model: RZModel, e0m: Point3, e0p: Point3, e1m: Point3, e1p: Point3,
    rl0: Point3, rn0: Point3, rl1: Point3, rn1: Point3,
    u0: float, u1: float, r_scale: float, need_sep: float, worst: float, best_upper: float,
) -> float:
    u_scale = max(math.dist(e0m, e1m), math.dist(e0p, e1p), 1e-6)
    hp = 0.5 * math.pi
    seeds = (
        (e0p, e1p, u0, u1, -hp, 0.0, 0.0, 1.0), (e0p, e1p, u0, u1, 0.0, hp, 0.0, 1.0),
        (e0m, e1m, u0, u1, hp, math.pi, 0.0, 1.0), (e0m, e1m, u0, u1, math.pi, 3.0 * hp, 0.0, 1.0),
    )
    seq = 0
    heap: list[tuple[float, int, Point3, Point3, float, float, float, float, float, float, int]] = []
    for c0s, c1s, ua, ub, ta, tb, ea, eb in seeds:
        seq += 1
        low = _wedge_dist(model, c0s, c1s, rl0, rn0, rl1, rn1, ua, ub, ta, tb, ea, eb)
        heapq.heappush(heap, (low, seq, c0s, c1s, ua, ub, ta, tb, ea, eb, 0))
    pops = 0
    while heap:
        low, _, c0s, c1s, ua, ub, ta, tb, ea, eb, depth = heapq.heappop(heap)
        pops += 1
        um, tm = 0.5 * (ua + ub), 0.5 * (ta + tb)
        cs, rl, rn = _lerp3(c0s, c1s, um), _lerp3(rl0, rl1, um), _lerp3(rn0, rn1, um)
        ct, st = math.cos(tm), math.sin(tm)
        dw = _rz_point_dist(model, (cs[0] + eb * (ct * rl[0] + st * rn[0]),
                                    cs[1] + eb * (ct * rl[1] + st * rn[1]),
                                    cs[2] + eb * (ct * rl[2] + st * rn[2])))
        if dw + 1e-11 <= need_sep:
            return dw
        best_upper = min(best_upper, dw)
        cur = min(worst, low)
        if cur > need_sep and cur >= need_sep + 0.80 * (best_upper - need_sep):
            return cur
        if depth >= 30 or pops >= 128:
            return cur
        for c_ua, c_ub, c_ta, c_tb, c_ea, c_eb in _wedge_children(
            ua, ub, ta, tb, ea, eb, u_scale, r_scale
        ):
            seq += 1
            c_low = _wedge_dist(model, c0s, c1s, rl0, rn0, rl1, rn1, c_ua, c_ub, c_ta, c_tb, c_ea, c_eb)
            heapq.heappush(heap, (c_low, seq, c0s, c1s, c_ua, c_ub, c_ta, c_tb, c_ea, c_eb, depth + 1))
    return worst


def _wedge_children(
    ua: float, ub: float, ta: float, tb: float, ea: float, eb: float,
    u_scale: float, r_scale: float,
) -> tuple[
    tuple[float, float, float, float, float, float],
    tuple[float, float, float, float, float, float],
]:
    du, dt, de = (ub - ua) * u_scale, (tb - ta) * r_scale, (eb - ea) * r_scale
    if du >= dt and du >= de:
        um = 0.5 * (ua + ub)
        return ((ua, um, ta, tb, ea, eb), (um, ub, ta, tb, ea, eb))
    if dt >= de:
        tm = 0.5 * (ta + tb)
        return ((ua, ub, ta, tm, ea, eb), (ua, ub, tm, tb, ea, eb))
    em = 0.5 * (ea + eb)
    return ((ua, ub, ta, tb, ea, em), (ua, ub, ta, tb, em, eb))


def top_patch_annulus_distance(
    sweep: Any, corr: float, l0: Point3, n0: Point3,
    l1: Point3, n1: Point3, rel: RigidTransform,
    tool_z_link: tuple[float, ...], r_in: float, r_out: float,
    u0: float, u1: float, uncertainty: float,
) -> float | None:
    a0 = max(0.0, (sweep.start_width_mm + corr - sweep.start_height_mm) / 2)
    a1 = max(0.0, (sweep.end_width_mm + corr - sweep.end_height_mm) / 2)
    h0, h1 = sweep.start_height_mm / 2, sweep.end_height_mm / 2
    c0, c1 = sweep.start_mm, sweep.end_mm
    limit = uncertainty - 1e-9
    for lam in (0.0, -0.5, 0.5, -1.0, 1.0):
        p0 = rel.transform_point((c0[0] + lam * a0 * l0[0] + h0 * n0[0],
                                  c0[1] + lam * a0 * l0[1] + h0 * n0[1],
                                  c0[2] + lam * a0 * l0[2] + h0 * n0[2]))
        p1 = rel.transform_point((c1[0] + lam * a1 * l1[0] + h1 * n1[0],
                                  c1[1] + lam * a1 * l1[1] + h1 * n1[1],
                                  c1[2] + lam * a1 * l1[2] + h1 * n1[2]))
        hit = _annulus_segment_hit(p0, p1, r_in, r_out, u0, u1, limit)
        if hit is not None:
            return hit
    sx = sum(tool_z_link[i] * (l0[i] + l1[i]) for i in range(3))
    sy = sum(tool_z_link[i] * (n0[i] + n1[i]) for i in range(3))
    sm = math.hypot(sx, sy)
    if sm <= 1e-12:
        return None
    ca, sa = sx / sm, sy / sm
    for sign, ct, st in ((1.0 if ca >= 0.0 else -1.0, ca, sa),
                         (1.0, max(0.0, ca), sa), (-1.0, min(0.0, ca), sa)):
        nm = math.hypot(ct, st)
        if nm <= 1e-12:
            continue
        ct, st = ct / nm, st / nm
        p0 = rel.transform_point((c0[0] + (sign * a0 + h0 * ct) * l0[0] + h0 * st * n0[0],
                                  c0[1] + (sign * a0 + h0 * ct) * l0[1] + h0 * st * n0[1],
                                  c0[2] + (sign * a0 + h0 * ct) * l0[2] + h0 * st * n0[2]))
        p1 = rel.transform_point((c1[0] + (sign * a1 + h1 * ct) * l1[0] + h1 * st * n1[0],
                                  c1[1] + (sign * a1 + h1 * ct) * l1[1] + h1 * st * n1[1],
                                  c1[2] + (sign * a1 + h1 * ct) * l1[2] + h1 * st * n1[2]))
        hit = _annulus_segment_hit(p0, p1, r_in, r_out, u0, u1, limit)
        if hit is not None:
            return hit
    return None


def _annulus_segment_hit(
    p0: Point3, p1: Point3, r_in: float, r_out: float, u0: float, u1: float, limit: float
) -> float | None:
    samples = [u0, 0.75 * u0 + 0.25 * u1, 0.5 * (u0 + u1), 0.25 * u0 + 0.75 * u1, u1]
    dx, dy, dz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
    dxy2 = dx * dx + dy * dy
    if dxy2 > 1e-24:
        b_half = p0[0] * dx + p0[1] * dy
        samples.append(min(u1, max(u0, -b_half / dxy2)))
        r_mid = 0.5 * (r_in + r_out)
        disc = b_half * b_half - dxy2 * (p0[0] * p0[0] + p0[1] * p0[1] - r_mid * r_mid)
        if disc >= 0.0:
            root = math.sqrt(disc)
            samples.append(min(u1, max(u0, (-b_half - root) / dxy2)))
            samples.append(min(u1, max(u0, (-b_half + root) / dxy2)))
    if abs(dz) > 1e-15:
        samples.append(min(u1, max(u0, -p0[2] / dz)))
    for u in samples:
        rho = math.hypot(p0[0] + u * dx, p0[1] + u * dy)
        dist = math.hypot(max(0.0, r_in - rho, rho - r_out), p0[2] + u * dz)
        if dist <= limit:
            return dist
    return None
