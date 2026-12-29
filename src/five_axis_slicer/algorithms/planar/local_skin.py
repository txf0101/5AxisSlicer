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


def _repair_or_fallback(candidate: cq.Shape, fallback: cq.Shape) -> cq.Shape:
    """Repair degenerate coplanar OCCT Boolean slivers, falling back conservatively to full skin.
    修复共面布尔运算产生的细碎退化面；若仍无效则保守退回整层实心外皮，避免薄叶尖切片中断。
    """
    if candidate.isValid():
        return candidate
    try:
        fixed = candidate.fix()
        if fixed.isValid():
            return fixed
    except Exception:
        pass
    return fallback


def partition_skin_and_sparse(internal: cq.Shape, mask: cq.Shape) -> tuple[cq.Shape, cq.Shape]:
    """Partition *internal* into strictly disjoint ``(skin, sparse)`` domains.

    Always subtracts the *resolved* ``skin`` shape from ``internal`` so fallback
    paths can never leave overlapping skin + sparse areas (200% double extrusion).
    """
    empty = cq.Compound.makeCompound([])
    skin = _repair_or_fallback(internal.intersect(mask), internal)
    if skin is internal:
        return internal, empty
    sparse = _repair_or_fallback(internal.cut(skin), empty)
    return skin, sparse


def _exposed(index, changed, layers, keys, shapes):
    current = _domain(index, layers, keys, shapes)
    covered = current
    for other in changed:
        neighbour = _domain(other, layers, keys, shapes)
        if not neighbour.Faces():
            return current
        covered = covered.intersect(neighbour)
        if not covered.isValid():
            covered = _repair_or_fallback(covered, cq.Compound.makeCompound([]))
        if not covered.Faces():
            return current
    # De Morgan's identity avoids fusing many overlapping, thin coplanar
    # difference faces. Degenerate coplanar slivers conservatively fall back to current skin.
    mask = current.cut(covered)
    return _repair_or_fallback(mask, current)


def local_skin_masks(layers, parameters, globally_solid, active_indices=None):
    """Project exposed material through the requested top/bottom layer counts.

    A point stays internal only if every neighbour through the shell thickness
    covers it. Material unions avoid false exposure between adjacent islands.
    Skips layers with 100% solid infill or no internal regions (thin walls).
    """
    if getattr(parameters, "infill_fraction", 0.0) >= 1.0:
        return [None] * len(layers)
    keys = [_key(layer) for layer in layers]
    shapes: dict[object, cq.Shape] = {}
    masks: dict[object, cq.Shape] = {}
    result: list[cq.Shape | None] = []
    for index, layer in enumerate(layers):
        if (
            index in globally_solid
            or not layer.regions
            or (active_indices is not None and index not in active_indices)
        ):
            result.append(None)
            continue
        neighbours = _neighbours(index, len(layers), parameters)
        seen_nkeys: dict[object, int] = {}
        for other in neighbours:
            other_key = keys[other]
            if other_key != keys[index] and other_key not in seen_nkeys:
                seen_nkeys[other_key] = other
        if not seen_nkeys:
            result.append(None)
            continue
        key = (keys[index], frozenset(seen_nkeys))
        if key not in masks:
            masks[key] = _exposed(index, list(seen_nkeys.values()), layers, keys, shapes)
        result.append(masks[key])
    return result
