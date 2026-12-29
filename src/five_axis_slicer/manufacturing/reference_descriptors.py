"""Source CS/mm descriptors and geometric value resolution for CAD references."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, TypeGuard, cast

from ..models import BodyInfo, CadModel, EdgeInfo, FaceInfo, VertexInfo
from .coordinates import GeometryReference, PointReference, Vector3

REFERENCE_SIGNATURE_SCHEMA_VERSION = 1
CadEntity = BodyInfo | FaceInfo | EdgeInfo | VertexInfo


class CadDescriptorIndex:
    """One-pass topology lookup and descriptor cache for one CAD model."""

    def __init__(self, model: CadModel) -> None:
        require_cad_model(model)
        self.model = model
        self.body_map = {item.body_id: item for item in model.bodies}
        self.face_map = {item.face_id: item for item in model.faces}
        self.edge_map = {item.edge_id: item for item in model.edges}
        self.vertex_map = {item.vertex_id: item for item in model.vertices}
        self.faces_by_body = _group_by_body(model.faces)
        self.edges_by_body = _group_by_body(model.edges)
        self.vertices_by_body = _group_by_body(model.vertices)
        self.body_descriptors: dict[str, dict[str, Any]] = {}
        self.references: dict[tuple[str, str], GeometryReference] = {}

    def entities(self, geometry_type: str) -> tuple[CadEntity, ...]:
        if geometry_type == "body":
            return tuple(body for body in self.model.bodies if body.is_solid)
        if geometry_type == "shell":
            return tuple(body for body in self.model.bodies if not body.is_solid)
        if geometry_type == "face":
            return tuple(self.model.faces)
        if geometry_type == "edge":
            return tuple(self.model.edges)
        if geometry_type == "vertex":
            return tuple(self.model.vertices)
        raise ValueError(f"unsupported geometry type: {geometry_type!r}")

    def locate(self, object_id: str, geometry_type: str | None) -> tuple[str, CadEntity]:
        identifier = str(object_id).strip()
        if not identifier:
            raise ValueError("object_id must not be empty")
        canonical = None if geometry_type is None else str(geometry_type).strip().lower()
        if canonical in {"body", "shell"}:
            return self._locate_body(identifier, canonical)
        maps: dict[str, Mapping[str, CadEntity]] = {
            "body": self.body_map,
            "face": self.face_map,
            "edge": self.edge_map,
            "vertex": self.vertex_map,
        }
        if canonical is not None:
            return canonical, _mapped_entity(maps, canonical, identifier, geometry_type)
        found = [(kind, items[identifier]) for kind, items in maps.items() if identifier in items]
        if len(found) != 1:
            raise ValueError(f"object_id {identifier!r} does not identify one CAD entity")
        kind, entity = found[0]
        return ("shell" if kind == "body" and not cast(BodyInfo, entity).is_solid else kind), entity

    def _locate_body(self, identifier: str, geometry_type: str) -> tuple[str, BodyInfo]:
        body = self.body_map.get(identifier)
        if body is None:
            raise KeyError(identifier)
        if geometry_type == "body" and not body.is_solid:
            raise ValueError(f"{identifier!r} is not a solid body")
        if geometry_type == "shell" and body.is_solid:
            raise ValueError(f"{identifier!r} is not a shell body")
        return geometry_type, body

    def body_descriptor(self, body: BodyInfo) -> dict[str, Any]:
        descriptor = self.body_descriptors.get(body.body_id)
        if descriptor is None:
            descriptor = _body_descriptor(self, body)
            self.body_descriptors[body.body_id] = descriptor
        return descriptor

    def reference(self, object_id: str, geometry_type: str | None = None) -> GeometryReference:
        entity_type, entity = self.locate(object_id, geometry_type)
        object_id = entity_id(entity_type, entity)
        cache_key = entity_type, object_id
        if cached := self.references.get(cache_key):
            return cached
        parent_id = _parent_body_id(entity_type, entity)
        parent = None if parent_id is None else self.body_map.get(parent_id)
        signature = {
            "schema_version": REFERENCE_SIGNATURE_SCHEMA_VERSION,
            "geometry_type": entity_type,
            "descriptor": _entity_descriptor(self, entity_type, entity),
            "parent_body": None if parent is None else self.body_descriptor(parent),
            "kernel_signature": str(getattr(entity, "signature", "")),
        }
        assembly_name = _assembly_name(entity_type, entity, parent)
        result = GeometryReference(object_id, entity_type, signature, parent_id, assembly_name)
        self.references[cache_key] = result
        return result


def geometry_reference(
    model: CadModel,
    object_id: str,
    geometry_type: str | None = None,
) -> GeometryReference:
    return CadDescriptorIndex(model).reference(object_id, geometry_type)


def project_point_to_face(
    model: CadModel,
    face_id: str,
    point_in_source_mm: Sequence[float],
) -> Vector3:
    """Project a Source CS/mm point onto an authoritative trimmed face."""

    require_cad_model(model)
    point = vector3_value(point_in_source_mm, name="point_in_source_mm")
    identifier = str(face_id).strip()
    face = model.face_map.get(identifier)
    if face is None:
        raise KeyError(identifier)
    if shape := model.face_shapes.get(identifier):
        if projected := _project_point_to_occ_face(shape, point):
            return projected
    return _project_point_to_planar_face(face, point)


def resolve_point(
    reference: PointReference,
    rebound_geometry: GeometryReference,
    model: CadModel,
    *,
    source_model: CadModel | None,
) -> Vector3:
    object_id = rebound_geometry.object_id
    kind = reference.reference_type
    if kind == "vertex":
        return model.vertex_map[object_id].point
    if kind in {"circle_center", "ellipse_center"}:
        return _edge_center(model.edge_map[object_id], kind)
    if kind == "arc_midpoint":
        point = model.edge_map[object_id].arc_length_midpoint
        if point is None:
            raise ValueError("selected edge has no arc-length midpoint")
        return point
    if kind == "face_centroid":
        return model.face_map[object_id].centroid
    if kind == "face_pick":
        return _resolve_face_pick(reference, model, object_id, source_model)
    raise ValueError(f"unsupported point reference type: {kind!r}")


def resolve_direction(
    reference_type: str,
    rebound_geometry: GeometryReference,
    model: CadModel,
) -> Vector3:
    object_id = rebound_geometry.object_id
    if reference_type == "line_edge":
        return _line_direction(model.edge_map[object_id])
    face = model.face_map[object_id]
    if reference_type == "plane_normal":
        if face.surface_type != "plane" or face.normal is None:
            raise ValueError("selected face has no plane normal")
        return face.normal
    if reference_type == "surface_axis":
        if face.surface_type not in {"cylinder", "cone"} or face.axis_direction is None:
            raise ValueError("selected face has no supported surface axis")
        return face.axis_direction
    raise ValueError(f"unsupported direction reference type: {reference_type!r}")


def rebound_two_point(
    old_point: Vector3 | None,
    old_geometry: GeometryReference | None,
    rebound_geometry: GeometryReference | None,
    model: CadModel,
) -> Vector3 | None:
    if rebound_geometry is None:
        return old_point
    object_id = rebound_geometry.object_id
    if rebound_geometry.geometry_type == "vertex":
        return model.vertex_map[object_id].point
    if rebound_geometry.geometry_type == "face":
        return model.face_map[object_id].centroid
    if rebound_geometry.geometry_type == "edge":
        return _nearest_edge_point(model.edge_map[object_id], old_point)
    if old_geometry is not None and rebound_geometry.geometry_type in {"body", "shell"}:
        return model.body_map[object_id].centroid
    return old_point


def align_direction(direction: Vector3, previous: Vector3 | None) -> Vector3:
    if previous is not None and dot(direction, previous) < 0.0:
        return -direction[0], -direction[1], -direction[2]
    return direction


def entity_id(geometry_type: str, entity: CadEntity) -> str:
    if geometry_type in {"body", "shell"}:
        return cast(BodyInfo, entity).body_id
    if geometry_type == "face":
        return cast(FaceInfo, entity).face_id
    if geometry_type == "edge":
        return cast(EdgeInfo, entity).edge_id
    if geometry_type == "vertex":
        return cast(VertexInfo, entity).vertex_id
    raise ValueError(geometry_type)


def require_cad_model(model: CadModel) -> None:
    if not isinstance(model, CadModel):
        raise TypeError("model must be CadModel")


def subtract(left: Sequence[float], right: Sequence[float]) -> Vector3:
    return (
        float(left[0]) - float(right[0]),
        float(left[1]) - float(right[1]),
        float(left[2]) - float(right[2]),
    )


def add(left: Sequence[float], right: Sequence[float]) -> Vector3:
    return (
        float(left[0]) + float(right[0]),
        float(left[1]) + float(right[1]),
        float(left[2]) + float(right[2]),
    )


def dot(left: Sequence[float], right: Sequence[float]) -> float:
    return sum(float(a) * float(b) for a, b in zip(left, right, strict=False))


def _group_by_body(items: Iterable[Any]) -> dict[str, list[Any]]:
    result: dict[str, list[Any]] = {}
    for item in items:
        result.setdefault(item.body_id, []).append(item)
    return result


def _mapped_entity(
    maps: Mapping[str, Mapping[str, CadEntity]],
    geometry_type: str,
    identifier: str,
    original_type: str | None,
) -> CadEntity:
    selected = maps.get(geometry_type)
    if selected is None:
        raise ValueError(f"unsupported geometry type: {original_type!r}")
    entity = selected.get(identifier)
    if entity is None:
        raise KeyError(identifier)
    return entity


def _assembly_name(
    geometry_type: str,
    entity: CadEntity,
    parent: BodyInfo | None,
) -> str | None:
    if geometry_type in {"body", "shell"}:
        return cast(BodyInfo, entity).assembly_path
    return None if parent is None else parent.assembly_path


def _body_descriptor(index: CadDescriptorIndex, body: BodyInfo) -> dict[str, Any]:
    faces = index.faces_by_body.get(body.body_id, ())
    edges = index.edges_by_body.get(body.body_id, ())
    vertices = index.vertices_by_body.get(body.body_id, ())
    return {
        "kind": body.kind,
        "assembly_path": body.assembly_path,
        "bounds_mm": _bounds_descriptor(body.bounds),
        "dimensions_mm": _bounds_dimensions(body.bounds),
        "volume_mm3": body.volume,
        "surface_area_mm2": body.surface_area,
        "centroid_mm": _vector(body.centroid),
        "topology": {
            "face_count": len(faces) if faces else len(body.face_ids),
            "edge_count": len(edges) if edges else len(body.edge_ids),
            "vertex_count": len(vertices) if vertices else len(body.vertex_ids),
            "surface_types": _histogram(face.surface_type for face in faces),
            "curve_types": _histogram(edge.curve_type for edge in edges),
            "vertex_edge_degrees": sorted(len(vertex.edge_ids) for vertex in vertices),
        },
    }


def _face_descriptor(index: CadDescriptorIndex, face: FaceInfo) -> dict[str, Any]:
    adjacent = [index.edge_map[item] for item in face.edge_ids if item in index.edge_map]
    return {
        "surface_type": face.surface_type,
        "area_mm2": face.area,
        "centroid_mm": _vector(face.centroid),
        "bounds_mm": _bounds_descriptor(face.bounds),
        "dimensions_mm": _bounds_dimensions(face.bounds),
        "normal": _canonical_axis(face.normal),
        "axis_origin_mm": _vector(face.axis_origin),
        "axis_direction": _canonical_axis(face.axis_direction),
        "radius_mm": face.radius,
        "secondary_radius_mm": face.secondary_radius,
        "semi_angle_rad": face.semi_angle_rad,
        "orientation": face.orientation,
        "adjacency": {
            "edge_count": len(face.edge_ids),
            "curve_types": sorted(edge.curve_type for edge in adjacent),
            "edge_face_degrees": sorted(len(edge.face_ids) for edge in adjacent),
        },
    }


def _edge_descriptor(index: CadDescriptorIndex, edge: EdgeInfo) -> dict[str, Any]:
    faces = [index.face_map[item] for item in edge.face_ids if item in index.face_map]
    vertices = [index.vertex_map[item] for item in edge.vertex_ids if item in index.vertex_map]
    points = list(edge.endpoints or ())
    points.extend(point for point in (edge.center, edge.arc_length_midpoint) if point is not None)
    return {
        "curve_type": edge.curve_type,
        "length_mm": edge.exact_length if edge.exact_length is not None else edge.length_hint,
        "bounds_mm": _point_bounds(points),
        "endpoints_mm": _canonical_endpoints(edge.endpoints),
        "arc_length_midpoint_mm": _vector(edge.arc_length_midpoint),
        "center_mm": _vector(edge.center),
        "axis_direction": _canonical_axis(edge.axis_direction),
        "radius_mm": edge.radius,
        "adjacency": {
            "vertex_count": len(edge.vertex_ids),
            "face_count": len(edge.face_ids),
            "face_surface_types": sorted(face.surface_type for face in faces),
            "vertex_edge_degrees": sorted(len(vertex.edge_ids) for vertex in vertices),
        },
    }


def _vertex_descriptor(index: CadDescriptorIndex, vertex: VertexInfo) -> dict[str, Any]:
    edges = [index.edge_map[item] for item in vertex.edge_ids if item in index.edge_map]
    face_ids = {face_id for edge in edges for face_id in edge.face_ids}
    return {
        "point_mm": _vector(vertex.point),
        "bounds_mm": {"minimum": _vector(vertex.point), "maximum": _vector(vertex.point)},
        "adjacency": {
            "edge_count": len(vertex.edge_ids),
            "curve_types": sorted(edge.curve_type for edge in edges),
            "face_surface_types": sorted(
                index.face_map[item].surface_type for item in face_ids if item in index.face_map
            ),
        },
    }


def _entity_descriptor(
    index: CadDescriptorIndex,
    geometry_type: str,
    entity: CadEntity,
) -> dict[str, Any]:
    factories: dict[str, Callable[[], dict[str, Any]]] = {
        "body": lambda: index.body_descriptor(cast(BodyInfo, entity)),
        "shell": lambda: index.body_descriptor(cast(BodyInfo, entity)),
        "face": lambda: _face_descriptor(index, cast(FaceInfo, entity)),
        "edge": lambda: _edge_descriptor(index, cast(EdgeInfo, entity)),
        "vertex": lambda: _vertex_descriptor(index, cast(VertexInfo, entity)),
    }
    try:
        return factories[geometry_type]()
    except KeyError as exc:
        raise ValueError(f"unsupported geometry type: {geometry_type!r}") from exc


def _parent_body_id(geometry_type: str, entity: CadEntity) -> str | None:
    return None if geometry_type in {"body", "shell"} else entity.body_id


def _edge_center(edge: EdgeInfo, reference_type: str) -> Vector3:
    expected_curve = reference_type.removesuffix("_center")
    if edge.curve_type != expected_curve or edge.center is None:
        raise ValueError("selected edge does not expose the requested centre")
    return edge.center


def _resolve_face_pick(
    reference: PointReference,
    model: CadModel,
    object_id: str,
    source_model: CadModel | None,
) -> Vector3:
    if reference.point_in_source_mm is None or reference.geometry is None:
        raise ValueError("face pick has no source point or geometry")
    face = model.face_map[object_id]
    descriptor = reference.geometry.signature.get("descriptor", {})
    old_centroid = descriptor.get("centroid_mm") if isinstance(descriptor, Mapping) else None
    if not _is_vector3(old_centroid) and source_model is not None:
        old_face = source_model.face_map.get(reference.geometry.object_id)
        if old_face is not None:
            old_centroid = old_face.centroid
    candidate = reference.point_in_source_mm
    if _is_vector3(old_centroid):
        candidate = add(candidate, subtract(face.centroid, old_centroid))
    return project_point_to_face(model, object_id, candidate)


def _line_direction(edge: EdgeInfo) -> Vector3:
    if edge.curve_type != "line":
        raise ValueError("selected edge is not linear")
    if edge.axis_direction is not None:
        return edge.axis_direction
    if edge.endpoints is not None:
        return subtract(edge.endpoints[1], edge.endpoints[0])
    raise ValueError("selected line has no direction")


def _nearest_edge_point(edge: EdgeInfo, old_point: Vector3 | None) -> Vector3:
    values = (
        edge.center,
        edge.arc_length_midpoint,
        None if edge.endpoints is None else edge.endpoints[0],
        None if edge.endpoints is None else edge.endpoints[1],
    )
    candidates = [point for point in values if point is not None]
    if not candidates:
        raise ValueError("edge has no resolvable point")
    return (
        candidates[0]
        if old_point is None
        else min(candidates, key=lambda p: math.dist(p, old_point))
    )


def _project_point_to_planar_face(face: FaceInfo, point: Vector3) -> Vector3:
    if face.surface_type != "plane" or face.normal is None:
        raise ValueError("authoritative face projection is unavailable")
    normal = _unit_vector(face.normal)
    origin = face.axis_origin or face.centroid
    offset = dot(subtract(point, origin), normal)
    projected = subtract(point, tuple(offset * value for value in normal))
    if not _point_in_bounds(projected, face.bounds, tolerance=1.0e-7):
        raise ValueError("point projects outside the trimmed planar face bounds")
    return projected


def _project_point_to_occ_face(face_shape: object, point: Vector3) -> Vector3 | None:
    """Use OCP lazily so descriptor-only domain tests remain kernel independent."""

    try:
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.gp import gp_Pnt
    except ImportError:
        return None
    try:
        vertex = BRepBuilderAPI_MakeVertex(gp_Pnt(*point)).Vertex()
        distance = BRepExtrema_DistShapeShape(vertex, face_shape)
        distance.Perform()
        if not distance.IsDone() or distance.NbSolution() < 1:
            return None
        projected = distance.PointOnShape2(1)
        result = float(projected.X()), float(projected.Y()), float(projected.Z())
        return result if all(math.isfinite(item) for item in result) else None
    except (AttributeError, RuntimeError, TypeError, ValueError):
        return None


def _histogram(values: Iterable[str]) -> dict[str, int]:
    result: dict[str, int] = {}
    for value in values:
        key = str(value)
        result[key] = result.get(key, 0) + 1
    return dict(sorted(result.items()))


def _bounds_descriptor(bounds: Any) -> dict[str, list[float]] | None:
    if bounds is None:
        return None
    return {
        "minimum": list(_vector(bounds.minimum) or ()),
        "maximum": list(_vector(bounds.maximum) or ()),
    }


def _bounds_dimensions(bounds: Any) -> list[float] | None:
    if bounds is None:
        return None
    return [
        float(right) - float(left)
        for left, right in zip(bounds.minimum, bounds.maximum, strict=False)
    ]


def _point_bounds(points: Sequence[Vector3]) -> dict[str, list[float]] | None:
    if not points:
        return None
    return {
        "minimum": [min(point[axis] for point in points) for axis in range(3)],
        "maximum": [max(point[axis] for point in points) for axis in range(3)],
    }


def _canonical_endpoints(
    endpoints: tuple[Vector3, Vector3] | None,
) -> list[list[float]] | None:
    return None if endpoints is None else [list(point) for point in sorted(endpoints)]


def _canonical_axis(vector: Vector3 | None) -> list[float] | None:
    if vector is None:
        return None
    length = math.sqrt(sum(float(value) ** 2 for value in vector))
    if not math.isfinite(length) or length <= 1.0e-15:
        return None
    result = [float(value) / length for value in vector]
    for value in result:
        if abs(value) > 1.0e-14:
            return [-item for item in result] if value < 0.0 else result
    return result


def _vector(value: Sequence[float] | None) -> list[float] | None:
    return None if value is None else [float(item) for item in value]


def _is_vector3(value: Any) -> TypeGuard[Sequence[float]]:
    return (
        isinstance(value, tuple | list)
        and len(value) == 3
        and all(isinstance(item, int | float) and math.isfinite(float(item)) for item in value)
    )


def vector3_value(value: Sequence[float], *, name: str) -> Vector3:
    if not _is_vector3(value):
        raise ValueError(f"{name} must contain three finite numbers")
    return float(value[0]), float(value[1]), float(value[2])


def _unit_vector(value: Sequence[float]) -> Vector3:
    length = math.sqrt(sum(float(item) ** 2 for item in value))
    if not math.isfinite(length) or length <= 1.0e-15:
        raise ValueError("surface normal must be finite and non-zero")
    return float(value[0]) / length, float(value[1]) / length, float(value[2]) / length


def _point_in_bounds(point: Sequence[float], bounds: Any, *, tolerance: float) -> bool:
    return all(
        float(lower) - tolerance <= float(value) <= float(upper) + tolerance
        for value, lower, upper in zip(point, bounds.minimum, bounds.maximum, strict=False)
    )


_FREEFORM_TYPES = frozenset({"bspline", "nurbs", "bezier", "freeform", "other"})


def score_reference_similarity(
    expected_signature: Mapping[str, Any],
    actual_signature: Mapping[str, Any],
) -> float:
    """Return a [0.0, 1.0] scale-normalized geometric similarity score."""
    gtype = expected_signature.get("geometry_type")
    if gtype != actual_signature.get("geometry_type"):
        return 0.0
    exp_desc = expected_signature.get("descriptor")
    act_desc = actual_signature.get("descriptor")
    if not isinstance(exp_desc, Mapping) or not isinstance(act_desc, Mapping):
        return 0.0
    exp_parent = expected_signature.get("parent_body")
    act_parent = actual_signature.get("parent_body")
    if gtype in {"body", "shell"}:
        return _score_body_desc(exp_desc, act_desc)
    if gtype == "face":
        return _score_face_desc(exp_desc, act_desc, exp_parent, act_parent)
    if gtype == "edge":
        return _score_edge_desc(exp_desc, act_desc, exp_parent, act_parent)
    if gtype == "vertex":
        return _score_vertex_desc(exp_desc, act_desc, exp_parent, act_parent)
    return 0.0


def _score_body_desc(exp: Mapping[str, Any], act: Mapping[str, Any]) -> float:
    if exp.get("kind") != act.get("kind"):
        return 0.0
    vol_sim = (
        _ratio_similarity(exp.get("volume_mm3"), act.get("volume_mm3"))
        if exp.get("kind") == "solid"
        else None
    )
    area_sim = _ratio_similarity(exp.get("surface_area_mm2"), act.get("surface_area_mm2"))
    dims_sim = _dims_similarity(exp.get("dimensions_mm"), act.get("dimensions_mm"))
    cent_sim = _centroid_similarity(
        exp.get("centroid_mm"),
        act.get("centroid_mm"),
        exp.get("bounds_mm"),
        act.get("bounds_mm"),
    )
    topo_sim = _topology_similarity(exp.get("topology"), act.get("topology"))
    return _weighted_average(
        ((0.25, vol_sim), (0.20, area_sim), (0.20, dims_sim), (0.15, cent_sim), (0.20, topo_sim))
    )


def _score_face_desc(
    exp: Mapping[str, Any],
    act: Mapping[str, Any],
    exp_parent: Any,
    act_parent: Any,
) -> float:
    type_sim = _type_compat(exp.get("surface_type"), act.get("surface_type"))
    normal_sim = _axis_alignment(exp.get("normal"), act.get("normal"))
    axis_sim = _axis_alignment(exp.get("axis_direction"), act.get("axis_direction"))
    dir_sim = normal_sim if normal_sim is not None else axis_sim
    size_sim = _weighted_average(
        (
            (0.55, _ratio_similarity(exp.get("area_mm2"), act.get("area_mm2"))),
            (0.30, _dims_similarity(exp.get("dimensions_mm"), act.get("dimensions_mm"))),
            (0.15, _ratio_similarity(exp.get("radius_mm"), act.get("radius_mm"))),
        )
    )
    cent_sim = _centroid_similarity(
        exp.get("centroid_mm"),
        act.get("centroid_mm"),
        _bounds_from_parent_or_self(exp_parent, exp),
        _bounds_from_parent_or_self(act_parent, act),
    )
    adj_sim = _face_adjacency_similarity(exp.get("adjacency"), act.get("adjacency"))
    parent_sim = _parent_size_similarity(exp_parent, act_parent)
    return _weighted_average(
        (
            (0.15, type_sim),
            (0.15, dir_sim),
            (0.35, size_sim),
            (0.15, cent_sim),
            (0.10, adj_sim),
            (0.10, parent_sim),
        )
    )


def _score_edge_desc(
    exp: Mapping[str, Any],
    act: Mapping[str, Any],
    exp_parent: Any,
    act_parent: Any,
) -> float:
    type_sim = _type_compat(exp.get("curve_type"), act.get("curve_type"))
    axis_sim = _axis_alignment(exp.get("axis_direction"), act.get("axis_direction"))
    size_sim = _weighted_average(
        (
            (0.50, _ratio_similarity(exp.get("length_mm"), act.get("length_mm"))),
            (0.30, _dims_similarity(exp.get("dimensions_mm"), act.get("dimensions_mm"))),
            (0.20, _ratio_similarity(exp.get("radius_mm"), act.get("radius_mm"))),
        )
    )
    exp_pos = exp.get("arc_length_midpoint_mm") or exp.get("center_mm")
    act_pos = act.get("arc_length_midpoint_mm") or act.get("center_mm")
    pos_sim = _centroid_similarity(
        exp_pos,
        act_pos,
        _bounds_from_parent_or_self(exp_parent, exp),
        _bounds_from_parent_or_self(act_parent, act),
    )
    adj_sim = _edge_adjacency_similarity(exp.get("adjacency"), act.get("adjacency"))
    parent_sim = _parent_size_similarity(exp_parent, act_parent)
    return _weighted_average(
        (
            (0.15, type_sim),
            (0.15, axis_sim),
            (0.35, size_sim),
            (0.15, pos_sim),
            (0.10, adj_sim),
            (0.10, parent_sim),
        )
    )


def _score_vertex_desc(
    exp: Mapping[str, Any],
    act: Mapping[str, Any],
    exp_parent: Any,
    act_parent: Any,
) -> float:
    pos_sim = _centroid_similarity(
        exp.get("point_mm"),
        act.get("point_mm"),
        _bounds_from_parent_or_self(exp_parent, exp),
        _bounds_from_parent_or_self(act_parent, act),
    )
    adj_sim = _vertex_adjacency_similarity(exp.get("adjacency"), act.get("adjacency"))
    parent_sim = _parent_size_similarity(exp_parent, act_parent)
    return _weighted_average(((0.37, pos_sim), (0.25, adj_sim), (0.38, parent_sim)))


def _parent_size_similarity(exp_parent: Any, act_parent: Any) -> float | None:
    if not isinstance(exp_parent, Mapping) or not isinstance(act_parent, Mapping):
        return None
    vol = _ratio_similarity(exp_parent.get("volume_mm3"), act_parent.get("volume_mm3"))
    area = _ratio_similarity(exp_parent.get("surface_area_mm2"), act_parent.get("surface_area_mm2"))
    dims = _dims_similarity(exp_parent.get("dimensions_mm"), act_parent.get("dimensions_mm"))
    return _weighted_average(((0.45, vol), (0.40, area), (0.15, dims)))


def _bounds_from_parent_or_self(parent: Any, desc: Mapping[str, Any]) -> Any:
    if isinstance(parent, Mapping) and isinstance(parent.get("bounds_mm"), Mapping):
        return parent["bounds_mm"]
    return desc.get("bounds_mm")


def _topology_similarity(exp_topo: Any, act_topo: Any) -> float | None:
    if not isinstance(exp_topo, Mapping) or not isinstance(act_topo, Mapping):
        return None
    return _weighted_average(
        (
            (
                0.40,
                _histogram_similarity(exp_topo.get("surface_types"), act_topo.get("surface_types")),
            ),
            (0.30, _histogram_similarity(exp_topo.get("curve_types"), act_topo.get("curve_types"))),
            (0.15, _ratio_similarity(exp_topo.get("face_count"), act_topo.get("face_count"))),
            (0.15, _ratio_similarity(exp_topo.get("edge_count"), act_topo.get("edge_count"))),
        )
    )


def _face_adjacency_similarity(exp_adj: Any, act_adj: Any) -> float | None:
    if not isinstance(exp_adj, Mapping) or not isinstance(act_adj, Mapping):
        return None
    return _weighted_average(
        (
            (0.65, _histogram_similarity(exp_adj.get("curve_types"), act_adj.get("curve_types"))),
            (0.35, _ratio_similarity(exp_adj.get("edge_count"), act_adj.get("edge_count"))),
        )
    )


def _edge_adjacency_similarity(exp_adj: Any, act_adj: Any) -> float | None:
    if not isinstance(exp_adj, Mapping) or not isinstance(act_adj, Mapping):
        return None
    return _weighted_average(
        (
            (
                0.70,
                _histogram_similarity(
                    exp_adj.get("face_surface_types"), act_adj.get("face_surface_types")
                ),
            ),
            (0.30, _ratio_similarity(exp_adj.get("face_count"), act_adj.get("face_count"))),
        )
    )


def _vertex_adjacency_similarity(exp_adj: Any, act_adj: Any) -> float | None:
    if not isinstance(exp_adj, Mapping) or not isinstance(act_adj, Mapping):
        return None
    return _weighted_average(
        (
            (0.40, _histogram_similarity(exp_adj.get("curve_types"), act_adj.get("curve_types"))),
            (
                0.40,
                _histogram_similarity(
                    exp_adj.get("face_surface_types"), act_adj.get("face_surface_types")
                ),
            ),
            (0.20, _ratio_similarity(exp_adj.get("edge_count"), act_adj.get("edge_count"))),
        )
    )


def _ratio_similarity(left: Any, right: Any) -> float | None:
    if left is None or right is None:
        return None
    try:
        a, b = abs(float(left)), abs(float(right))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(a) or not math.isfinite(b):
        return None
    if a == 0.0 and b == 0.0:
        return 1.0
    if a == 0.0 or b == 0.0:
        return 0.0
    return min(a / b, b / a)


def _dims_similarity(left: Any, right: Any) -> float | None:
    if not _is_vector3(left) or not _is_vector3(right):
        return None
    ratios = [_ratio_similarity(a, b) for a, b in zip(left, right, strict=True)]
    valid = [r for r in ratios if r is not None]
    return sum(valid) / len(valid) if valid else None


def _type_compat(expected: Any, actual: Any) -> float:
    left, right = str(expected or "").lower(), str(actual or "").lower()
    if left == right:
        return 1.0
    if left in _FREEFORM_TYPES or right in _FREEFORM_TYPES:
        return 0.6
    return 0.0


def _axis_alignment(left: Any, right: Any) -> float | None:
    if left is None and right is None:
        return None
    if not _is_vector3(left) or not _is_vector3(right):
        return 0.0
    try:
        u = _unit_vector(left)
        v = _unit_vector(right)
    except ValueError:
        return 0.0
    return min(1.0, abs(dot(u, v)))


def _bounds_span_and_diag(bounds: Any) -> tuple[Vector3, Vector3, float] | None:
    if not isinstance(bounds, Mapping):
        return None
    lo, hi = bounds.get("minimum"), bounds.get("maximum")
    if not _is_vector3(lo) or not _is_vector3(hi):
        return None
    bmin = (float(lo[0]), float(lo[1]), float(lo[2]))
    span = tuple(max(float(h) - float(m), 1.0) for m, h in zip(lo, hi, strict=True))
    diag = math.sqrt(sum((float(h) - float(m)) ** 2 for m, h in zip(lo, hi, strict=True)))
    return bmin, (span[0], span[1], span[2]), max(diag, 1.0)


def _centroid_similarity(
    exp_pt: Any,
    act_pt: Any,
    exp_bounds: Any,
    act_bounds: Any,
) -> float | None:
    if not _is_vector3(exp_pt) or not _is_vector3(act_pt):
        return None
    eb = _bounds_span_and_diag(exp_bounds)
    ab = _bounds_span_and_diag(act_bounds)
    abs_dist = math.dist(
        (float(exp_pt[0]), float(exp_pt[1]), float(exp_pt[2])),
        (float(act_pt[0]), float(act_pt[1]), float(act_pt[2])),
    )
    if eb is None or ab is None:
        return math.exp(-abs_dist / 10.0)
    norm_e = tuple((float(exp_pt[i]) - eb[0][i]) / eb[1][i] for i in range(3))
    norm_a = tuple((float(act_pt[i]) - ab[0][i]) / ab[1][i] for i in range(3))
    norm_sim = max(0.0, 1.0 - math.dist(norm_e, norm_a))
    diag = max(eb[2], ab[2], 1.0)
    abs_sim = math.exp(-abs_dist / max(0.15 * diag, 1.0))
    return 0.5 * norm_sim + 0.5 * abs_sim


def _histogram_similarity(expected: Any, actual: Any) -> float | None:
    left = _to_count_map(expected)
    right = _to_count_map(actual)
    if left is None or right is None:
        return None
    keys = set(left) | set(right)
    if not keys:
        return 1.0
    inter = sum(min(left.get(k, 0), right.get(k, 0)) for k in keys)
    union = sum(max(left.get(k, 0), right.get(k, 0)) for k in keys)
    return inter / union if union > 0 else 1.0


def _to_count_map(value: Any) -> dict[str, int] | None:
    if isinstance(value, Mapping):
        return {str(k): int(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        counts: dict[str, int] = {}
        for item in value:
            key = str(item)
            counts[key] = counts.get(key, 0) + 1
        return counts
    return None


def _weighted_average(terms: Sequence[tuple[float, float | None]]) -> float:
    total_w = 0.0
    total_v = 0.0
    for weight, value in terms:
        if value is not None:
            total_w += weight
            total_v += weight * max(0.0, min(1.0, float(value)))
    return total_v / total_w if total_w > 0.0 else 0.0
