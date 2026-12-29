"""Ordered STEP edge-chain sampling with explicit normal ownership."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.GCPnts import GCPnts_AbscissaPoint, GCPnts_QuasiUniformDeflection
from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCP.GeomLProp import GeomLProp_SLProps
from OCP.TopAbs import TopAbs_IN, TopAbs_ON, TopAbs_REVERSED
from OCP.gp import gp_Pnt, gp_Vec

from ...manufacturing.coordinates import RigidTransform
from ...manufacturing.curve_parameters import CurveGeometrySelection, CurveProcessParameters
from ...models import CadModel, Vector3

CancelCheck = Callable[[], bool]


class CurveGeometryError(ValueError):
    def __init__(self, code: str, object_id: str | None = None, detail: str = "") -> None:
        self.code = str(code)
        self.object_id = object_id
        self.detail = str(detail)
        suffix = f" [{object_id}]" if object_id else ""
        super().__init__(f"{self.code}{suffix}: {self.detail}".rstrip(": "))


@dataclass(frozen=True, slots=True)
class CurveSample:
    position: Vector3
    tangent: Vector3
    surface_normal: Vector3
    source_edge_id: str
    edge_parameter: float
    chain_distance_mm: float


@dataclass(frozen=True, slots=True)
class CurvePlan:
    plan_id: str
    operation_id: str
    samples: tuple[CurveSample, ...]
    edge_ids: tuple[str, ...]
    edge_lengths_mm: tuple[float, ...]
    total_length_mm: float
    closed: bool
    normal_source: str
    coordinate_frame: str = "workpiece_build"

    def to_json(self) -> dict[str, object]:
        return {
            "schema_version": 1,
            "plan_id": self.plan_id,
            "operation_id": self.operation_id,
            "edge_ids": list(self.edge_ids),
            "edge_lengths_mm": list(self.edge_lengths_mm),
            "total_length_mm": self.total_length_mm,
            "closed": self.closed,
            "normal_source": self.normal_source,
            "coordinate_frame": self.coordinate_frame,
            "samples": [
                {
                    "position": list(item.position),
                    "tangent": list(item.tangent),
                    "surface_normal": list(item.surface_normal),
                    "source_edge_id": item.source_edge_id,
                    "edge_parameter": item.edge_parameter,
                    "chain_distance_mm": item.chain_distance_mm,
                }
                for item in self.samples
            ],
        }


def build_curve_plan(
    model: CadModel,
    operation_id: str,
    geometry: CurveGeometrySelection,
    parameters: CurveProcessParameters,
    *,
    T_build_from_source: RigidTransform | None = None,
    cancelled: CancelCheck | None = None,
) -> CurvePlan:
    """Sample the selected chain at near-uniform arclength in Build frame."""

    if not geometry.edges:
        raise CurveGeometryError("curve.chain_empty", detail="select one or more STEP edges")
    transform = T_build_from_source or RigidTransform.identity("source")
    if transform.source_frame not in {"source", "model"}:
        raise ValueError("Curve input transform must start in Source/Model frame")
    normal_face_ids = _validate_normal_source(model, geometry)
    edge_samples, lengths = _sample_chain_edges(model, geometry, parameters, cancelled)
    _auto_orient_chain(edge_samples, parameters.chain_tolerance_mm)
    _validate_chain(edge_samples, geometry, parameters.chain_tolerance_mm)
    output = _samples_in_build(model, geometry, edge_samples, lengths, transform, normal_face_ids)
    if len(output) < 2:
        raise CurveGeometryError("curve.chain_degenerate", detail="chain has fewer than two points")
    closed = math.dist(output[0].position, output[-1].position) <= parameters.chain_tolerance_mm
    return CurvePlan(
        f"{operation_id}-curve-plan-v1",
        operation_id,
        tuple(output),
        tuple(item.edge.object_id for item in geometry.edges),
        tuple(lengths),
        sum(lengths),
        closed,
        _normal_source_label(geometry, normal_face_ids),
    )


def _sample_chain_edges(
    model: CadModel,
    geometry: CurveGeometrySelection,
    parameters: CurveProcessParameters,
    cancelled: CancelCheck | None,
) -> tuple[list[list[tuple[Vector3, Vector3, float, float]]], list[float]]:
    edge_samples: list[list[tuple[Vector3, Vector3, float, float]]] = []
    lengths: list[float] = []
    for selected in geometry.edges:
        _checkpoint(cancelled)
        edge_id = selected.edge.object_id
        edge_info = model.edge_map.get(edge_id)
        shape = model.edge_shapes.get(edge_id)
        if edge_info is None or shape is None:
            raise CurveGeometryError("curve.edge_missing", edge_id)
        if edge_info.exact_length is not None and edge_info.exact_length <= 1.0e-9:
            raise CurveGeometryError("curve.edge_degenerate", edge_id, "zero-length edge")
        sampled, length = _sample_edge(
            shape,
            parameters.sampling_step_mm,
            selected.reversed,
            chord_error_mm=parameters.chord_error_mm,
        )
        if length <= 1.0e-9 or len(sampled) < 2:
            raise CurveGeometryError("curve.edge_degenerate", edge_id, "insufficient extent")
        edge_samples.append(sampled)
        lengths.append(length)
    return edge_samples, lengths


def _samples_in_build(
    model: CadModel,
    geometry: CurveGeometrySelection,
    edge_samples: list[list[tuple[Vector3, Vector3, float, float]]],
    lengths: list[float],
    transform: RigidTransform,
    normal_face_ids: tuple[str, ...],
) -> list[CurveSample]:
    output: list[CurveSample] = []
    chain_base = 0.0
    for selected, sampled, edge_length in zip(geometry.edges, edge_samples, lengths, strict=True):
        edge_id = selected.edge.object_id
        for index, (point, tangent, parameter, local_distance) in enumerate(sampled):
            if output and index == 0:
                continue
            normal = (
                geometry.specified_normal
                if geometry.normal_mode == "specified"
                else _nearest_face_normal(model, normal_face_ids, point)
            )
            assert normal is not None
            build_point = transform.transform_point(point)
            build_tangent = _unit(transform.transform_vector(tangent), "curve.tangent_degenerate")
            build_normal = _unit(transform.transform_vector(normal), "curve.normal_degenerate")
            if abs(_dot(build_tangent, build_normal)) > 0.999:
                raise CurveGeometryError(
                    "curve.normal_parallel_tangent", edge_id, "normal cannot define nozzle pose"
                )
            output.append(
                CurveSample(
                    build_point,
                    build_tangent,
                    build_normal,
                    edge_id,
                    parameter,
                    chain_base + local_distance,
                )
            )
        chain_base += edge_length
    return output


def _normal_source_label(geometry: CurveGeometrySelection, face_ids: tuple[str, ...]) -> str:
    if geometry.normal_mode == "specified":
        return f"specified:{geometry.specified_normal}"
    if len(face_ids) == 1:
        return f"adjacent_face:{face_ids[0]}"
    return f"adjacent_faces:{','.join(face_ids)}"


def _sample_edge(
    edge_shape: object,
    step_mm: float,
    reversed_direction: bool,
    *,
    chord_error_mm: float = 0.05,
) -> tuple[list[tuple[Vector3, Vector3, float, float]], float]:
    curve = BRepAdaptor_Curve(edge_shape)
    first, last = float(curve.FirstParameter()), float(curve.LastParameter())
    length = float(GCPnts_AbscissaPoint.Length_s(curve, first, last, 1.0e-9))
    deflection = max(1.0e-4, float(chord_error_mm))
    sampler = GCPnts_QuasiUniformDeflection(curve, deflection, first, last)
    if not sampler.IsDone() or sampler.NbPoints() < 2:
        raise CurveGeometryError("curve.edge_sampling_failed")
    raw_params = [float(sampler.Parameter(index)) for index in range(1, sampler.NbPoints() + 1)]
    parameters = _reconcile_deflection_and_step(curve, raw_params, first, last, length, step_mm)
    if reversed_direction:
        parameters.reverse()
    start_parameter = parameters[0]
    result: list[tuple[Vector3, Vector3, float, float]] = []
    for parameter in parameters:
        point, derivative = gp_Pnt(), gp_Vec()
        curve.D1(parameter, point, derivative)
        tangent = (float(derivative.X()), float(derivative.Y()), float(derivative.Z()))
        if reversed_direction:
            tangent = tuple(-value for value in tangent)  # type: ignore[assignment]
        tangent = _unit(tangent, "curve.tangent_degenerate")
        local = abs(float(GCPnts_AbscissaPoint.Length_s(curve, start_parameter, parameter, 1e-9)))
        result.append((_point(point), tangent, parameter, local))
    return result, length


def _reconcile_deflection_and_step(
    curve: BRepAdaptor_Curve,
    raw_params: list[float],
    first: float,
    last: float,
    length: float,
    max_step_mm: float,
) -> list[float]:
    """Use QuasiUniformDeflection parameters, bounded uniformly by *max_step_mm*."""
    from OCP.GCPnts import GCPnts_UniformAbscissa

    step_count = max(2, int(math.ceil(length / max_step_mm)) + 1)
    if len(raw_params) <= step_count:
        uniform = GCPnts_UniformAbscissa()
        uniform.Initialize(curve, step_count, first, last, 1.0e-9)
        if uniform.IsDone() and uniform.NbPoints() >= 2:
            return [float(uniform.Parameter(i)) for i in range(1, uniform.NbPoints() + 1)]
    return _subdivide_params_by_step(curve, raw_params, max_step_mm)


def _subdivide_params_by_step(curve: BRepAdaptor_Curve, raw_params: list[float], max_step_mm: float) -> list[float]:
    """Ensure deflection-sampled parameters never leave spans exceeding *max_step_mm*."""
    out = [raw_params[0]]
    for left, right in zip(raw_params, raw_params[1:], strict=False):
        span = abs(float(GCPnts_AbscissaPoint.Length_s(curve, left, right, 1.0e-9)))
        n_div = max(1, math.ceil(span / max_step_mm))
        for k in range(1, n_div + 1):
            out.append(left + (right - left) * k / n_div)
    return out


def _reverse_edge_samples(
    samples: list[tuple[Vector3, Vector3, float, float]],
) -> list[tuple[Vector3, Vector3, float, float]]:
    total = samples[-1][3]
    return [
        (pt, (-tx, -ty, -tz), param, total - dist)
        for pt, (tx, ty, tz), param, dist in reversed(samples)
    ]


def _auto_orient_chain(
    sampled_edges: list[list[tuple[Vector3, Vector3, float, float]]],
    tolerance: float,
) -> None:
    """Auto-orient adjacent edges head-to-tail when swapping matches within *tolerance*."""
    if len(sampled_edges) < 2:
        return
    # Orient first edge if reversing it connects cleanly to the second edge.
    e0, e1 = sampled_edges[0], sampled_edges[1]
    if (
        math.dist(e0[-1][0], e1[0][0]) > tolerance
        and math.dist(e0[-1][0], e1[-1][0]) > tolerance
        and min(math.dist(e0[0][0], e1[0][0]), math.dist(e0[0][0], e1[-1][0])) <= tolerance
    ):
        sampled_edges[0] = _reverse_edge_samples(e0)
    for idx in range(1, len(sampled_edges)):
        prev_end = sampled_edges[idx - 1][-1][0]
        cur = sampled_edges[idx]
        if math.dist(prev_end, cur[0][0]) > tolerance and math.dist(prev_end, cur[-1][0]) <= tolerance:
            sampled_edges[idx] = _reverse_edge_samples(cur)


def extend_tangent_edge_chain(
    model: CadModel,
    seed_edge_ids: tuple[str, ...] | list[str],
    *,
    max_angle_deg: float = 5.0,
    tolerance_mm: float = 0.01,
) -> tuple[str, ...]:
    """Extend *seed_edge_ids* along connected G1-tangent edges (angle <= *max_angle_deg*)."""
    if not seed_edge_ids:
        return ()
    cos_limit = math.cos(math.radians(max(0.0, float(max_angle_deg))))
    chain = [eid for eid in seed_edge_ids if eid in model.edge_shapes]
    visited = set(chain)
    while chain:
        extended = _try_extend_end(model, chain[-1], visited, cos_limit, tolerance_mm, at_start=False)
        if extended is not None:
            chain.append(extended)
            visited.add(extended)
            continue
        extended = _try_extend_end(model, chain[0], visited, cos_limit, tolerance_mm, at_start=True)
        if extended is not None:
            chain.insert(0, extended)
            visited.add(extended)
            continue
        break
    return tuple(chain)


def _edge_end_frame(shape: object, at_start: bool) -> tuple[Vector3, Vector3]:
    curve = BRepAdaptor_Curve(shape)
    param = float(curve.FirstParameter() if at_start else curve.LastParameter())
    pt, deriv = gp_Pnt(), gp_Vec()
    curve.D1(param, pt, deriv)
    t = _unit((float(deriv.X()), float(deriv.Y()), float(deriv.Z())), "curve.tangent_degenerate")
    return _point(pt), ((-t[0], -t[1], -t[2]) if at_start else t)


def _try_extend_end(model: CadModel, edge_id: str, visited: set[str], cos_limit: float, tol: float, *, at_start: bool) -> str | None:
    end_pt, end_tan = _edge_end_frame(model.edge_shapes[edge_id], at_start=at_start)
    best: tuple[float, str] | None = None
    for cand_id, cand_shape in model.edge_shapes.items():
        if cand_id in visited:
            continue
        for cand_at_start in (True, False):
            c_pt, c_tan = _edge_end_frame(cand_shape, at_start=cand_at_start)
            if math.dist(end_pt, c_pt) > tol:
                continue
            outward = (-c_tan[0], -c_tan[1], -c_tan[2])
            align = _dot(end_tan, outward)
            if align >= cos_limit and (best is None or align > best[0]):
                best = (align, cand_id)
    return None if best is None else best[1]


def _validate_chain(
    sampled_edges: list[list[tuple[Vector3, Vector3, float, float]]],
    geometry: CurveGeometrySelection,
    tolerance: float,
) -> None:
    for index, (left, right) in enumerate(zip(sampled_edges, sampled_edges[1:])):
        gap = math.dist(left[-1][0], right[0][0])
        if gap > tolerance:
            raise CurveGeometryError(
                "curve.chain_disconnected",
                geometry.edges[index + 1].edge.object_id,
                f"gap {gap:.9g} mm exceeds {tolerance:.9g} mm",
            )


def _validate_normal_source(model: CadModel, geometry: CurveGeometrySelection) -> tuple[str, ...]:
    if geometry.normal_mode == "specified":
        if geometry.specified_normal is None:
            raise CurveGeometryError("curve.normal_missing")
        return ()
    if geometry.support_face_ids:
        face_ids = geometry.support_face_ids
    elif geometry.normal_face is not None:
        face_ids = (geometry.normal_face.object_id,)
    else:
        raise CurveGeometryError("curve.normal_face_missing")
    for face_id in face_ids:
        if face_id not in model.face_map or face_id not in model.face_shapes:
            raise CurveGeometryError("curve.normal_face_missing", face_id)
    for selected in geometry.edges:
        edge = model.edge_map.get(selected.edge.object_id)
        if edge is None or not any(fid in edge.face_ids for fid in face_ids):
            raise CurveGeometryError(
                "curve.normal_face_not_adjacent", selected.edge.object_id, ",".join(face_ids)
            )
    return face_ids


def _nearest_face_normal(model: CadModel, face_ids: tuple[str, ...], point: Vector3) -> Vector3:
    if len(face_ids) == 1:
        return _face_normal(model, face_ids[0], point)
    best_fid = face_ids[0]
    best_dist = math.inf
    qp = gp_Pnt(*point)
    for fid in face_ids:
        surface = BRep_Tool.Surface_s(model.face_shapes[fid])
        projector = GeomAPI_ProjectPointOnSurf(qp, surface)
        if projector.NbPoints() >= 1:
            dist = float(projector.LowerDistance())
            if dist < best_dist:
                best_dist = dist
                best_fid = fid
    return _face_normal(model, best_fid, point)


def _face_normal(model: CadModel, face_id: str, point: Vector3) -> Vector3:
    face = model.face_shapes[face_id]
    surface = BRep_Tool.Surface_s(face)
    projector = GeomAPI_ProjectPointOnSurf(gp_Pnt(*point), surface)
    if projector.NbPoints() < 1:
        raise CurveGeometryError("curve.normal_projection_failed", face_id)
    u, v = projector.LowerDistanceParameters()
    props = GeomLProp_SLProps(surface, float(u), float(v), 1, 1.0e-9)
    if not props.IsNormalDefined():
        raise CurveGeometryError("curve.normal_undefined", face_id)
    direction = props.Normal()
    normal = (float(direction.X()), float(direction.Y()), float(direction.Z()))
    if face.Orientation() == TopAbs_REVERSED:
        normal = tuple(-value for value in normal)  # type: ignore[assignment]
    return _unit(normal, "curve.normal_undefined")


def face_normal_at(model: CadModel, face_id: str, point: Vector3) -> Vector3:
    """Evaluate the oriented trimmed-face normal for shared surface workflows."""

    if face_id not in model.face_shapes:
        raise CurveGeometryError("curve.normal_face_missing", face_id)
    return _face_normal(model, face_id, point)


def project_point_to_face(model: CadModel, face_id: str, point: Vector3) -> Vector3:
    """Project to the authoritative surface and reject points outside its trim."""

    face = model.face_shapes.get(face_id)
    if face is None:
        raise CurveGeometryError("curve.normal_face_missing", face_id)
    surface = BRep_Tool.Surface_s(face)
    projector = GeomAPI_ProjectPointOnSurf(gp_Pnt(*point), surface)
    if projector.NbPoints() < 1:
        raise CurveGeometryError("curve.offset_projection_failed", face_id)
    projected = projector.NearestPoint()
    classifier = BRepClass_FaceClassifier(face, projected, 1.0e-7)
    if classifier.State() not in {TopAbs_IN, TopAbs_ON}:
        raise CurveGeometryError(
            "curve.offset_outside_face", face_id, "offset crosses the trimmed face boundary"
        )
    return _point(projected)


def _point(point: gp_Pnt) -> Vector3:
    return (float(point.X()), float(point.Y()), float(point.Z()))


def _unit(value: Vector3, code: str) -> Vector3:
    length = math.sqrt(sum(item * item for item in value))
    if length <= 1.0e-12:
        raise CurveGeometryError(code)
    return tuple(item / length for item in value)  # type: ignore[return-value]


def _dot(left: Vector3, right: Vector3) -> float:
    return sum(a * b for a, b in zip(left, right))


def _checkpoint(cancelled: CancelCheck | None) -> None:
    if cancelled is not None and cancelled():
        from ...postprocessing.indexed_tube import GenerationCancelled

        raise GenerationCancelled("Curve generation cancelled")


def project_point_to_face_group(model: CadModel, face_ids: tuple[str, ...], point: Vector3) -> Vector3:
    """Project *point* to the nearest valid trimmed face across CAD seams."""
    if not face_ids:
        raise CurveGeometryError("curve.normal_face_missing")
    if len(face_ids) == 1:
        return project_point_to_face(model, face_ids[0], point)
    best: tuple[float, Vector3] | None = None
    qp = gp_Pnt(*point)
    for fid in face_ids:
        face = model.face_shapes.get(fid)
        if face is None:
            continue
        projector = GeomAPI_ProjectPointOnSurf(qp, BRep_Tool.Surface_s(face))
        if projector.NbPoints() < 1:
            continue
        projected = projector.NearestPoint()
        if BRepClass_FaceClassifier(face, projected, 1.0e-7).State() in {TopAbs_IN, TopAbs_ON}:
            dist = float(projector.LowerDistance())
            if best is None or dist < best[0]:
                best = (dist, _point(projected))
    if best is None:
        raise CurveGeometryError("curve.offset_outside_face", ",".join(face_ids), "offset crosses trimmed face group")
    return best[1]


__all__ = [
    "CurveGeometryError",
    "CurvePlan",
    "CurveSample",
    "build_curve_plan",
    "extend_tangent_edge_chain",
    "face_normal_at",
    "project_point_to_face",
    "project_point_to_face_group",
]
