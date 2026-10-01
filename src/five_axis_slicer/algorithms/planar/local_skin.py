"""Identify exposed planar material through neighbouring layer domains."""

from __future__ import annotations

import cadquery as cq

from .support_geometry import layer_shape


def _key(layer):
    return tuple(
        (tuple(p[:2] for p in r.outer), tuple(tuple(p[:2] for p in h) for h in r.holes))
        for r in layer.regions
    )


def _neighbours(index, size, parameters):
    return [
        index + direction * depth
        for direction, count in (
            (1, parameters.top_solid_layers),
            (-1, parameters.bottom_solid_layers),
        )
        for depth in range(1, count + 1)
        if 0 <= index + direction * depth < size
    ]


def _domain(index, layers, keys, shapes):
    key = keys[index]
    if key not in shapes:
        shapes[key] = layer_shape(layers[index])
    return shapes[key]


def _exposed(index, changed, layers, keys, shapes):
    current = _domain(index, layers, keys, shapes)
    covered = current
    for other in changed:
        neighbour = _domain(other, layers, keys, shapes)
        if not neighbour.Faces():
            return current
        covered = covered.intersect(neighbour)
        if not covered.isValid():
            raise ValueError(f"planar.local_skin_boolean_invalid: {layers[index].layer_id}")
        if not covered.Faces():
            return current
    # De Morgan's identity avoids fusing many overlapping, thin coplanar
    # difference faces. Validity checks still apply to every Boolean result.
    mask = current.cut(covered)
    if not mask.isValid():
        raise ValueError(f"planar.local_skin_union_invalid: {layers[index].layer_id}")
    return mask


def local_skin_masks(layers, parameters, globally_solid):
    """Project exposed material through the requested top/bottom layer counts.

    A point stays internal only if every neighbour through the shell thickness
    covers it. Material unions avoid false exposure between adjacent islands.
    """
    keys = [_key(layer) for layer in layers]
    shapes: dict[object, cq.Shape] = {}
    masks: dict[object, cq.Shape] = {}
    result: list[cq.Shape | None] = []
    for index, layer in enumerate(layers):
        if index in globally_solid or not layer.regions:
            result.append(None)
            continue
        neighbours = _neighbours(index, len(layers), parameters)
        changed = [other for other in neighbours if keys[other] != keys[index]]
        if not changed:
            result.append(None)
            continue
        key = (keys[index], tuple(keys[other] for other in changed))
        if key not in masks:
            masks[key] = _exposed(index, changed, layers, keys, shapes)
        result.append(masks[key])
    return result
