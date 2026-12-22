"""Generate 5 parametric native STEP benchmark models covering all 5 workbenches & A=0 singularity.

Outputs in `example/benchmarks/`:
1. 01_sbend_spatial_tube.step      -> Tube Workbench (Flange base + S-bend hollow tube)
2. 02_twisted_blisk_impeller.step  -> Freeform Workbench (Center hub + 6 twisted blades, multi-body)
3. 03_singularity_saddle_dome.step -> Curve / Freeform Singularity Benchmark (normal sweeps across +Z pole)
4. 04_helical_rotary_mandrel.step  -> Rotary Workbench (Stepped mandrel + helical fin)
5. 05_indexed_overhang_bracket.step -> Planar Workbench (Multi-stepped & angled bracket)
"""

from __future__ import annotations

import math
from pathlib import Path
import cadquery as cq

OUT_DIR = Path("example/benchmarks")
OUT_DIR.mkdir(parents=True, exist_ok=True)


def build_01_sbend_spatial_tube() -> Path:
    """Flange base + S-bend hollow tube with exact circular inlet/outlet ports (2 solids)."""
    base = cq.Workplane("XY").circle(24.0).extrude(5.0)

    # Exact G1-continuous tangent S-bend path in Y-Z plane:
    # Vertical straight (z=5..17) -> 55 deg arc (R=26) -> straight -> -45 deg arc (R=26) -> straight
    R = 26.0
    a1 = math.radians(55.0)
    a2 = math.radians(10.0)  # net 45 deg bend back
    p0 = (0.0, 5.0)
    p1 = (0.0, 17.0)
    # Arc 1 center at (R, 17.0), curving toward +Y
    c1y, c1z = R, 17.0
    p2 = (c1y - R * math.cos(a1), c1z + R * math.sin(a1))
    m1 = (c1y - R * math.cos(a1 * 0.5), c1z + R * math.sin(a1 * 0.5))
    # Straight tangent segment of length 10 mm along (sin(a1), cos(a1))
    ty1, tz1 = math.sin(a1), math.cos(a1)
    p3 = (p2[0] + 10.0 * ty1, p2[1] + 10.0 * tz1)
    # Arc 2 curves back toward +Z (center at p3 + R * (-cos(a1), sin(a1)))
    c2y, c2z = p3[0] - R * math.cos(a1), p3[1] + R * math.sin(a1)
    p4 = (c2y + R * math.cos(a2), c2z - R * math.sin(a2))
    m2 = (c2y + R * math.cos(0.5 * (a1 + a2)), c2z - R * math.sin(0.5 * (a1 + a2)))
    # Exit straight tangent segment of length 12 mm along (sin(a2), cos(a2))
    ty2, tz2 = math.sin(a2), math.cos(a2)
    p5 = (p4[0] + 12.0 * ty2, p4[1] + 12.0 * tz2)

    path = (
        cq.Workplane("YZ")
        .moveTo(*p0)
        .lineTo(*p1)
        .threePointArc(m1, p2)
        .lineTo(*p3)
        .threePointArc(m2, p4)
        .lineTo(*p5)
    )
    outer = cq.Workplane("XY").workplane(offset=5.0).circle(12.0).sweep(path, isFrenet=False)
    inner = cq.Workplane("XY").workplane(offset=5.0).circle(9.5).sweep(path, isFrenet=False)
    tube = outer.cut(inner)

    asm = cq.Assembly(name="sbend_spatial_tube")
    asm.add(base, name="flange_base")
    asm.add(tube, name="sbend_tube")
    out = OUT_DIR / "01_sbend_spatial_tube.step"
    asm.export(str(out))
    return out


def build_02_twisted_blisk_impeller() -> Path:
    """Center tapered hub + 6 twisted 3D airfoil-like blades (7 bodies for Hub+Blades auto-detection)."""
    # Tapered hub cylinder (r=16 at bottom -> r=12 at top, height 34 mm)
    hub = (
        cq.Workplane("XY")
        .circle(16.0)
        .workplane(offset=34.0)
        .circle(12.0)
        .loft(combine=True)
    )

    # Single twisted blade lofted radially from r=14.2 mm out to r=42 mm
    def make_blade(angle_deg: float) -> cq.Workplane:
        # Build blade along +X, then rotate around Z
        # Root section at x=14.2 (tilted 22 deg), mid at x=28 (tilted 38 deg), tip at x=42 (tilted 52 deg)
        sections = [
            (14.2, 16.0, 2.8, 12.0, 22.0),
            (28.0, 17.5, 2.2, 15.0, 38.0),
            (42.0, 19.0, 1.8, 13.0, 52.0),
        ]
        wp = cq.Workplane("YZ")
        wires = []
        for x_pos, z_ctr, thick, chord, twist in sections:
            w = (
                cq.Workplane("YZ")
                .workplane(offset=x_pos)
                .center(0.0, z_ctr)
                .transformed(rotate=(0.0, 0.0, twist))
                .slot2D(chord, thick)
            )
            wires.append(w.val())
        blade_solid = cq.Solid.makeLoft(wires, ruled=False)
        blade_wp = cq.Workplane(obj=blade_solid).rotate((0, 0, 0), (0, 0, 1), angle_deg)
        return blade_wp

    asm = cq.Assembly(name="twisted_blisk_impeller")
    asm.add(hub, name="center_hub")
    for idx in range(6):
        asm.add(make_blade(idx * 60.0), name=f"blade_{idx + 1:02d}")
    out = OUT_DIR / "02_twisted_blisk_impeller.step"
    asm.export(str(out))
    return out


def build_03_singularity_saddle_dome() -> Path:
    """Smooth dome-saddle shell whose surface normal sweeps directly across the +Z (A=0) pole."""
    # Parametric grid of a dome with subtle hyperbolic saddle modulation, extruded as a solid shell
    # Build via lofted smooth B-spline sections along Y from -32 to +32 mm
    y_vals = [-30.0, -20.0, -10.0, 0.0, 10.0, 20.0, 30.0]
    x_vals = [-30.0, -20.0, -10.0, 0.0, 10.0, 20.0, 30.0]

    def z_top(x: float, y: float) -> float:
        r2 = (x * x + y * y) / (32.0 * 32.0)
        # Dome peak at (0,0) with saddle curvature so normal crosses +Z cleanly
        return 22.0 - 9.0 * r2 + 2.5 * ((x * x - y * y) / (32.0 * 32.0))

    wires = []
    thickness = 3.2
    for y in y_vals:
        top_pts = [(x, z_top(x, y)) for x in x_vals]
        bot_pts = [(x, z_top(x, y) - thickness) for x in reversed(x_vals)]
        # Build closed wire in XZ plane at offset y
        e_top = cq.Edge.makeSpline([cq.Vector(x, y, z) for x, z in top_pts])
        e_r = cq.Edge.makeLine(
            cq.Vector(top_pts[-1][0], y, top_pts[-1][1]),
            cq.Vector(bot_pts[0][0], y, bot_pts[0][1]),
        )
        e_bot = cq.Edge.makeSpline([cq.Vector(x, y, z) for x, z in bot_pts])
        e_l = cq.Edge.makeLine(
            cq.Vector(bot_pts[-1][0], y, bot_pts[-1][1]),
            cq.Vector(top_pts[0][0], y, top_pts[0][1]),
        )
        wires.append(cq.Wire.assembleEdges([e_top, e_r, e_bot, e_l]))

    solid = cq.Solid.makeLoft(wires, ruled=False)
    # Shift so minimum Z rests cleanly at Z >= 0
    bb = solid.BoundingBox()
    wp = cq.Workplane(obj=solid).translate((0.0, 0.0, -bb.zmin))
    out = OUT_DIR / "03_singularity_saddle_dome.step"
    cq.exporters.export(wp, str(out))
    return out


def build_04_helical_rotary_mandrel() -> Path:
    """Stepped cylindrical-conical mandrel with helical raised rib (for Rotary Workbench)."""
    # Stepped revolved core along Z: r=16 (z=0..18) -> cone to r=11 (z=18..44) -> cylinder r=11 (z=44..62)
    profile = [
        (0.0, 0.0),
        (16.0, 0.0),
        (16.0, 18.0),
        (11.0, 44.0),
        (11.0, 62.0),
        (0.0, 62.0),
    ]
    core = cq.Workplane("XZ").polyline(profile).close().revolve(360.0, (0, 0, 0), (0, 1, 0))

    # Add a clear helical raised flight wrapping around the mandrel (2.5 turns)
    helix = cq.Wire.makeHelix(pitch=14.0, height=35.0, radius=15.0, center=cq.Vector(0, 0, 6.0))
    rib_profile = (
        cq.Workplane("XZ")
        .center(15.0, 6.0)
        .circle(2.6)
    )
    rib = rib_profile.sweep(cq.Workplane(obj=helix), isFrenet=True)
    combined = core.union(rib)
    out = OUT_DIR / "04_helical_rotary_mandrel.step"
    cq.exporters.export(combined, str(out))
    return out


def build_05_indexed_overhang_bracket() -> Path:
    """Multi-stepped & angled aerospace bracket with overhangs (for Planar Workbench)."""
    # Base plate with chamfered corners + stepped boss + angled overhanging flange
    base = (
        cq.Workplane("XY")
        .rect(56.0, 40.0)
        .extrude(6.0)
        .edges("|Z")
        .fillet(4.0)
    )
    # Central riser with lightening pocket
    riser = (
        cq.Workplane("XY")
        .workplane(offset=6.0)
        .rect(36.0, 26.0)
        .extrude(18.0)
    )
    pocket = (
        cq.Workplane("XY")
        .workplane(offset=10.0)
        .rect(22.0, 14.0)
        .extrude(16.0)
    )
    # Top overhanging wing ledge
    top_ledge = (
        cq.Workplane("XY")
        .workplane(offset=24.0)
        .center(8.0, 0.0)
        .rect(48.0, 26.0)
        .extrude(5.0)
    )
    # Mounting holes
    part = base.union(riser).cut(pocket).union(top_ledge)
    part = (
        part.faces("<Z")
        .workplane()
        .pushPoints([(-21.0, -13.0), (-21.0, 13.0), (21.0, -13.0), (21.0, 13.0)])
        .hole(5.0)
    )
    out = OUT_DIR / "05_indexed_overhang_bracket.step"
    cq.exporters.export(part, str(out))
    return out


def main() -> None:
    builders = [
        ("01_sbend_spatial_tube", build_01_sbend_spatial_tube),
        ("02_twisted_blisk_impeller", build_02_twisted_blisk_impeller),
        ("03_singularity_saddle_dome", build_03_singularity_saddle_dome),
        ("04_helical_rotary_mandrel", build_04_helical_rotary_mandrel),
        ("05_indexed_overhang_bracket", build_05_indexed_overhang_bracket),
    ]
    for name, fn in builders:
        path = fn()
        print(f"[OK] Generated {name} -> {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
