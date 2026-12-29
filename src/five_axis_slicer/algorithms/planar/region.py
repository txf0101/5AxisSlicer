"""B-rep planar sections with explicit island and hole topology.

All coordinates are in the workpiece build frame and all lengths are mm.
The module intentionally returns regions before any operation-specific path
generation: infill, offsets and spiral each need to make their own safe
decisions from the same recovered topology.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from collections.abc import Callable

from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Section
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from ...models import BoundingBox, CadModel, Vector3
from ...manufacturing.coordinates import RigidTransform
from .section_loops import SectionLoopError, recover_section_loops

Point2 = tuple[float, float]


class PlanarSectionError(ValueError):
    """A structured, user-visible planar slicing failure."""

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True, slots=True)
class PlanarRegion:
    """One exterior island and its holes, oriented in the slicing plane."""

    region_id: str
    outer: tuple[Vector3, ...]
    holes: tuple[tuple[Vector3, ...], ...] = ()

    def __post_init__(self) -> None:
        if len(self.outer) < 4 or self.outer[0] != self.outer[-1]:
            raise ValueError("outer contour must be a closed loop")
        if any(len(hole) < 4 or hole[0] != hole[-1] for hole in self.holes):
            raise ValueError("hole contour must be a closed loop")


@dataclass(frozen=True, slots=True)
class PlanarSliceLayer:
    layer_id: str
    z_mm: float
    regions: tuple[PlanarRegion, ...]


def slice_planar_layers(
    model: CadModel,
    body_ids: tuple[str, ...],
    *,
    first_layer_z_mm: float,
    layer_height_mm: float,
    last_layer_z_mm: float | None = None,
    sample_segments: int = 64,
    max_endpoint_correction_mm: float = 0.001,
    allow_bounded_topology_repair: bool = False,
    T_model_from_build: RigidTransform | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> tuple[PlanarSliceLayer, ...]:
    """Section selected solids by horizontal Build-XY planes.

    Empty layers are retained; this lets callers identify disconnected-height
    input without silently joining it to a neighbouring deposition layer.
    """

    _validate_layer_request(body_ids, first_layer_z_mm, layer_height_mm)
    transform = T_model_from_build or RigidTransform.identity("model")
    bodies, body_bounds = _selected_bodies(model, body_ids)
    upper = _last_layer_z(model, body_bounds, last_layer_z_mm, transform)
    if upper < first_layer_z_mm:
        raise PlanarSectionError("planar.layer_range_invalid", "last layer precedes first layer")
    count = int(math.floor((upper - first_layer_z_mm) / layer_height_mm + 1.0e-9)) + 1
    return _slice_layers(
        bodies,
        first_layer_z_mm,
        layer_height_mm,
        count,
        sample_segments,
        max_endpoint_correction_mm,
        allow_bounded_topology_repair,
        transform,
        cancelled,
    )


def _slice_layers(
    bodies: list[object],
    first_layer_z_mm: float,
    layer_height_mm: float,
    count: int,
    sample_segments: int,
    max_endpoint_correction_mm: float,
    allow_bounded_topology_repair: bool,
    transform: RigidTransform,
    cancelled: Callable[[], bool] | None,
) -> tuple[PlanarSliceLayer, ...]:
    layers: list[PlanarSliceLayer] = []
    for index in range(count):
        if cancelled is not None and cancelled():
            from ...postprocessing.indexed_tube import GenerationCancelled

            raise GenerationCancelled("Planar region generation cancelled")
        z_mm = first_layer_z_mm + index * layer_height_mm
        layers.append(
            PlanarSliceLayer(
                f"layer-{index + 1:05d}",
                z_mm,
                _section_regions(
                    bodies,
                    z_mm,
                    sample_segments,
                    transform,
                    max_endpoint_correction_mm,
                    allow_bounded_topology_repair,
                ),
            )
        )
    return tuple(layers)


def _validate_layer_request(
    body_ids: tuple[str, ...], first_layer_z_mm: float, layer_height_mm: float
) -> None:
    if not body_ids:
        raise PlanarSectionError("planar.body_missing", "select at least one solid body")
    if not math.isfinite(first_layer_z_mm) or not math.isfinite(layer_height_mm):
        raise PlanarSectionError("planar.layer_value_invalid", "layer values must be finite")
    if layer_height_mm <= 0.0:
        raise PlanarSectionError("planar.layer_height_invalid", "layer height must be positive")


def _selected_bodies(
    model: CadModel, body_ids: tuple[str, ...]
) -> tuple[list[object], list[BoundingBox]]:
    bodies: list[object] = []
    body_bounds = []
    for body_id in body_ids:
        shape = model.shapes.get(body_id)
        if shape is None:
            raise PlanarSectionError("planar.body_missing", body_id)
        bodies.append(shape)
        body = model.body_map.get(body_id)
        if body is not None and body.bounds is not None:
            body_bounds.append(body.bounds)
    return bodies, body_bounds


def _union_material_regions(regions: list[PlanarRegion], z_mm: float) -> tuple[PlanarRegion, ...]:
    """Union per-solid material faces, retaining each solid's genuine holes."""
    if len(regions) < 2:
        return tuple(regions)
    from dataclasses import replace
    from .support_geometry import layer_shape, shape_regions

    unique = tuple(replace(region, region_id=f"source-{i}") for i, region in enumerate(regions))
    try:
        material = layer_shape(PlanarSliceLayer("material-union", z_mm, unique))
        material = material.clean()
        if not material.isValid():
            raise ValueError("invalid union of material section faces")
        return shape_regions(material, z_mm, "region")
    except Exception as error:
        raise PlanarSectionError("planar.material_union_failed", str(error)) from error


def _last_layer_z(
    model: CadModel,
    body_bounds: list[BoundingBox],
    requested: float | None,
    transform: RigidTransform,
) -> float:
    if requested is not None:
        return requested
    bounds = body_bounds or ([] if model.bounds is None else [model.bounds])
    if not bounds:
        raise PlanarSectionError("planar.bounds_missing", "model bounds are required")
    T_build_from_model = transform.inverse()
    return max(
        T_build_from_model.transform_point(corner)[2]
        for bound in bounds
        for corner in _bounds_corners(bound.minimum, bound.maximum)
    )


def _section_regions(
    bodies: list[object],
    z_mm: float,
    sample_segments: int,
    T_model_from_build: RigidTransform,
    max_endpoint_correction_mm: float,
    allow_bounded_topology_repair: bool,
) -> tuple[PlanarRegion, ...]:
    regions: list[PlanarRegion] = []
    origin_model = T_model_from_build.transform_point((0.0, 0.0, z_mm))
    normal_model = T_model_from_build.transform_vector((0.0, 0.0, 1.0))
    T_build_from_model = T_model_from_build.inverse()
    for body in bodies:
        plane = gp_Pln(gp_Pnt(*origin_model), gp_Dir(*normal_model))
        face = BRepBuilderAPI_MakeFace(plane, -1.0e6, 1.0e6, -1.0e6, 1.0e6).Face()
        section = BRepAlgoAPI_Section(body, face, False)
        section.ComputePCurveOn1(True)
        section.Approximation(True)
        section.Build()
        if not section.IsDone():
            raise PlanarSectionError("planar.section_kernel_failed", f"z={z_mm}")
        try:
            body_loops = _recover_loops(
                section.Shape(),
                sample_segments,
                max_endpoint_correction_mm=max_endpoint_correction_mm,
                allow_bounded_topology_repair=allow_bounded_topology_repair,
            )
        except PlanarSectionError as error:
            if error.code == "planar.section_branch_contour":
                # Coplanar horizontal step faces can produce a 3-way T-junction vertex
                # when a slice plane hits the step Z exactly. Perturb by ±1 µm to resolve
                # the clean interior cross-section and project back onto z_mm.
                recovered = None
                for dz in (-1.0e-3, 1.0e-3):
                    p_off = T_model_from_build.transform_point((0.0, 0.0, z_mm + dz))
                    f_off = BRepBuilderAPI_MakeFace(
                        gp_Pln(gp_Pnt(*p_off), gp_Dir(*normal_model)),
                        -1.0e6, 1.0e6, -1.0e6, 1.0e6,
                    ).Face()
                    s_off = BRepAlgoAPI_Section(body, f_off, False)
                    s_off.ComputePCurveOn1(True)
                    s_off.Approximation(True)
                    s_off.Build()
                    if not s_off.IsDone():
                        continue
                    try:
                        recovered = _recover_loops(
                            s_off.Shape(),
                            sample_segments,
                            max_endpoint_correction_mm=max_endpoint_correction_mm,
                            allow_bounded_topology_repair=allow_bounded_topology_repair,
                        )
                        break
                    except PlanarSectionError:
                        continue
                if recovered is None:
                    raise PlanarSectionError(error.code, f"z_mm={z_mm:.9g}, {error.detail}") from error
                body_loops = recovered
            elif allow_bounded_topology_repair and error.code == "planar.section_open_contour":
                body_loops = _common_face_loops(
                    body,
                    face,
                    sample_segments,
                    max_endpoint_correction_mm,
                    z_mm,
                    error,
                )
            else:
                raise PlanarSectionError(error.code, f"z_mm={z_mm:.9g}, {error.detail}") from error
        loops = [
            tuple(
                (pt[0], pt[1], z_mm)
                for pt in (T_build_from_model.transform_point(point) for point in loop)
            )
            for loop in body_loops
        ]
        regions.extend(_classify_loops(loops))
    return _union_material_regions(regions, z_mm)


def _common_face_loops(
    body: object,
    face: object,
    sample_segments: int,
    max_endpoint_correction_mm: float,
    z_mm: float,
    original_error: PlanarSectionError,
) -> list[tuple[Vector3, ...]]:
    """Recover a closed material face when the section edge graph is open."""

    common = BRepAlgoAPI_Common(body, face)
    common.Build()
    if not common.IsDone():
        raise PlanarSectionError(
            original_error.code,
            f"z_mm={z_mm:.9g}, {original_error.detail}; common-face fallback failed",
        ) from original_error
    try:
        return _recover_loops(
            common.Shape(),
            sample_segments,
            max_endpoint_correction_mm=max_endpoint_correction_mm,
            allow_bounded_topology_repair=False,
        )
    except PlanarSectionError as fallback_error:
        raise PlanarSectionError(
            fallback_error.code,
            f"z_mm={z_mm:.9g}, section={original_error.detail}, common={fallback_error.detail}",
        ) from fallback_error


def _bounds_corners(minimum: Vector3, maximum: Vector3) -> tuple[Vector3, ...]:
    return tuple(
        (x, y, z)
        for x in (minimum[0], maximum[0])
        for y in (minimum[1], maximum[1])
        for z in (minimum[2], maximum[2])
    )


def _adaptive_section_segments(
    shape: object,
    fallback_segments: int,
    max_deflection_mm: float = 0.01,
) -> int:
    """Compute chord-deflection segment count (<= 0.01 mm, clamped [8, 512]) for curved edges."""
    from OCP.BRepAdaptor import BRepAdaptor_Curve
    from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS

    needed = max(8, min(96, int(fallback_segments)))
    explorer = TopExp_Explorer(shape, TopAbs_EDGE)
    saw_curve = False
    while explorer.More():
        edge = TopoDS.Edge_s(explorer.Current())
        curve = BRepAdaptor_Curve(edge)
        ctype = curve.GetType()
        if ctype != GeomAbs_Line:
            saw_curve = True
            first, last = float(curve.FirstParameter()), float(curve.LastParameter())
            if ctype == GeomAbs_Circle:
                radius = float(curve.Circle().Radius())
                if radius > max_deflection_mm and radius > 1.0e-9:
                    cos_half = max(-1.0, min(1.0, 1.0 - max_deflection_mm / radius))
                    step_ang = max(1.0e-4, 2.0 * math.acos(cos_half))
                    needed = max(needed, min(128, math.ceil(abs(last - first) / step_ang)))
            else:
                needed = max(needed, 64)
        explorer.Next()
    return min(128, max(8, needed)) if saw_curve else max(8, min(96, int(fallback_segments)))


def _simplify_collinear(loop: tuple[Vector3, ...], tol: float = 1.0e-7) -> tuple[Vector3, ...]:
    verts = loop[:-1]
    if len(verts) <= 3:
        return loop
    kept: list[Vector3] = []
    n = len(verts)
    for i in range(n):
        a, b, c = verts[i - 1], verts[i], verts[(i + 1) % n]
        dx, dy = c[0] - a[0], c[1] - a[1]
        span = math.hypot(dx, dy)
        dist = abs(dx * (b[1] - a[1]) - dy * (b[0] - a[0])) / span if span > 1.0e-12 else 0.0
        if dist > tol:
            kept.append(b)
    if len(kept) < 3:
        return loop
    return (*kept, kept[0])


def _recover_loops(
    shape: object,
    sample_segments: int,
    *,
    max_endpoint_correction_mm: float = 0.001,
    allow_bounded_topology_repair: bool = False,
) -> list[tuple[Vector3, ...]]:
    try:
        adaptive = _adaptive_section_segments(shape, sample_segments)
        raw = recover_section_loops(
            shape,
            adaptive,
            max_endpoint_correction_mm=max_endpoint_correction_mm,
            allow_bounded_topology_repair=allow_bounded_topology_repair,
        )
        return [_simplify_collinear(loop) for loop in raw]
    except SectionLoopError as error:
        raise PlanarSectionError(error.code, error.detail) from error


def _classify_loops(loops: list[tuple[Vector3, ...]]) -> tuple[PlanarRegion, ...]:
    records = [(loop, abs(_area(loop)), loop[0][:2]) for loop in loops if abs(_area(loop)) > 1.0e-9]
    regions: list[PlanarRegion] = []
    for outer, area, center in sorted(records, key=lambda item: item[1], reverse=True):
        if _nesting_depth(center, area, records) % 2:
            continue
        holes = _direct_holes(outer, area, records)
        regions.append(
            PlanarRegion(
                f"region-{len(regions) + 1:04d}",
                _orient(outer, True),
                tuple(_orient(hole, False) for hole in holes),
            )
        )
    return tuple(regions)


def _nesting_depth(
    center: Point2, area: float, records: list[tuple[tuple[Vector3, ...], float, Point2]]
) -> int:
    return sum(
        candidate_area > area and _contains(center, candidate)
        for candidate, candidate_area, _ in records
    )


def _direct_holes(
    outer: tuple[Vector3, ...],
    area: float,
    records: list[tuple[tuple[Vector3, ...], float, Point2]],
) -> tuple[tuple[Vector3, ...], ...]:
    # A concave loop's vertex mean can lie outside its material. For disjoint
    # section boundaries, a boundary vertex is a valid witness in other loops.
    depth = _nesting_depth(outer[0][:2], area, records)
    return tuple(
        loop
        for loop, smaller_area, center in records
        if smaller_area < area
        and _contains(center, outer)
        and _nesting_depth(center, smaller_area, records) == depth + 1
    )


def _area(loop: tuple[Vector3, ...]) -> float:
    return 0.5 * sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(loop, loop[1:]))


def _centroid2(loop: tuple[Vector3, ...]) -> Point2:
    count = len(loop) - 1
    return (
        sum(point[0] for point in loop[:-1]) / count,
        sum(point[1] for point in loop[:-1]) / count,
    )


def _contains(point: Point2, loop: tuple[Vector3, ...]) -> bool:
    x, y = point
    return (
        sum(
            (a[1] > y) != (b[1] > y) and x < (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]) + a[0]
            for a, b in zip(loop, loop[1:])
        )
        % 2
        == 1
    )


def _orient(loop: tuple[Vector3, ...], ccw: bool) -> tuple[Vector3, ...]:
    return loop if (_area(loop) > 0.0) == ccw else tuple(reversed(loop))
