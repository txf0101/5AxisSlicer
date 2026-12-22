from pathlib import Path
import math

import cadquery as cq
import numpy as np
import pytest

from five_axis_slicer.algorithms.fan.radial_solid_fill import (
    RadialSolidBladeSelection,
    RadialSolidFillParameters,
    _projected_gap,
    generate_radial_solid_fill,
)
from five_axis_slicer.postprocessing.indexed_tube import GenerationCancelled
from five_axis_slicer.step_loader import load_step


def test_radial_solid_fill_bridges_explicit_hub_gap(tmp_path: Path):
    hub = cq.Workplane("XY").circle(10).extrude(4)
    blade = cq.Workplane("XY").box(1.5, 1, 2, centered=(False, True, False)).translate((10.5, 0, 1))
    source = tmp_path / "radial-gap.step"
    cq.exporters.export(cq.Compound.makeCompound([hub.val(), blade.val()]), str(source))
    model = load_step(source)
    hub_body = max(model.bodies, key=lambda item: item.volume or 0)
    blade_body = min(model.bodies, key=lambda item: item.volume or 0)
    side_faces = [
        face
        for face in model.faces
        if face.body_id == blade_body.body_id
        and face.normal is not None
        and abs(face.normal[0]) > 0.9
    ]
    root = min(side_faces, key=lambda face: face.centroid[0])
    outer = max(side_faces, key=lambda face: face.centroid[0])
    paths, audit = generate_radial_solid_fill(
        model,
        (
            RadialSolidBladeSelection(
                blade_body.body_id,
                hub_body.body_id,
                root.face_id,
                outer.face_id,
            ),
        ),
        "analytic",
        RadialSolidFillParameters(sample_segments=32, face_metric_samples=17),
    )
    assert len(paths) == 1
    assert audit.bridge_layer_counts[0] >= 1
    assert audit.supported_first_radii_mm[0] < audit.cad_root_section_radii_mm[0]
    assert audit.first_layer_hub_gap_max_mm <= 0.201
    assert audit.maximum_radial_spacing_mm == 0.2
    assert audit.maximum_segment_length_mm <= 0.4 + 1e-6
    assert any(point.point_type == "deposition" for point in paths[0].points)


def test_radial_solid_fill_rejects_invalid_parameters():
    try:
        RadialSolidFillParameters(bead_width_mm=0)
    except ValueError as error:
        assert "bead_width_mm" in str(error)
    else:
        raise AssertionError("zero bead width accepted")


def test_hub_gap_distance_search_checks_cancellation_before_native_query():
    with pytest.raises(GenerationCancelled):
        _projected_gap(((10.0, 0.0, 0.0),), object(), 9.0, cancelled=lambda: True)


def _three_blade_model(tmp_path: Path, *, count: int = 3, length_mm: float = 3.0):
    hub = cq.Workplane("XY").circle(10).extrude(4).val()
    # Cylindrical outer face: a flat tip would leave sub-bead corner slivers
    # in the last radial section, which is a separate thin-region limitation.
    ring = cq.Workplane("XY").circle(10.0 + length_mm).circle(10.0).extrude(2.0).translate((0, 0, 1))
    blades = [
        ring.intersect(
            cq.Workplane("XY").box(length_mm + 2.0, 1.2, 2.0, centered=(False, True, False))
            .translate((9.0, 0.0, 1.0))
        )
        .val()
        .rotate((0, 0, 0), (0, 0, 1), 360.0 * index / count)
        for index in range(count)
    ]
    source = tmp_path / f"blades-{count}.step"
    cq.exporters.export(cq.Compound.makeCompound([hub, *blades]), str(source))
    model = load_step(source)
    hub_body = max(model.bodies, key=lambda item: item.volume or 0)
    selections = []
    for body in model.bodies:
        if body.body_id == hub_body.body_id:
            continue
        faces = [face for face in model.faces if face.body_id == body.body_id]

        def radial(face):
            return math.hypot(face.centroid[0], face.centroid[1])

        root = min(faces, key=radial)
        outer = max(faces, key=radial)
        selections.append(
            RadialSolidBladeSelection(body.body_id, hub_body.body_id, root.face_id, outer.face_id)
        )
    return model, tuple(selections)


def _half_space_violation(points, tolerance_mm: float) -> float:
    """Largest penetration of printed points into the outer half-space at each tip.

    With a radial nozzle that has nothing below its tip, a value <= 0 proves
    that no previously deposited centre-line point lies on the nozzle side of
    the tangent plane through the tip.
    """

    deposited = np.array(
        [p.position for p in points if p.point_type == "deposition"], dtype=float
    )
    worst = -math.inf
    for index in range(1, len(deposited), 7):
        tip = deposited[index]
        outward = np.array([tip[0], tip[1], 0.0]) / math.hypot(tip[0], tip[1])
        heights = (deposited[:index] - tip) @ outward
        worst = max(worst, float(heights.max()) - tolerance_mm)
    return worst


def test_layer_synchronous_blades_grow_inside_convex_cylinder(tmp_path: Path):
    model, selections = _three_blade_model(tmp_path)
    parameters = RadialSolidFillParameters(sample_segments=32, face_metric_samples=17)
    paths, audit = generate_radial_solid_fill(model, selections, "sync", parameters)

    assert len(paths) == 1
    assert audit.blade_order == "layer_synchronous"
    assert audit.blade_growth_monotonic
    assert audit.transfer_count > 0
    assert audit.minimum_transfer_margin_mm >= parameters.transfer_clearance_mm - 1e-9
    assert all(count > 0 for count in audit.paths_per_body)
    path = paths[0]
    radii = [
        math.hypot(*point.position[:2]) for point in path.points if point.point_type == "deposition"
    ]
    assert all(b >= a - parameters.layer_height_mm - 1e-6 for a, b in zip(radii, radii[1:]))
    assert _half_space_violation(path.points, parameters.layer_height_mm) <= 1e-6


def test_layer_synchronous_transfers_stay_above_printed_material(tmp_path: Path):
    model, selections = _three_blade_model(tmp_path)
    parameters = RadialSolidFillParameters(sample_segments=32, face_metric_samples=17)
    (path,), _audit = generate_radial_solid_fill(model, selections, "sync", parameters)
    printed = 0.0
    points = path.points
    for index, point in enumerate(points):
        radius = math.hypot(*point.position[:2])
        if point.point_type == "deposition":
            printed = max(printed, radius + parameters.layer_height_mm)
            continue
        following = points[index + 1] if index + 1 < len(points) else None
        # Every non-depositing point except the final radial approach target
        # lies on the transfer arc above all printed blade material.
        if following is not None and following.point_type != "deposition":
            assert radius >= printed + parameters.transfer_clearance_mm - 1e-6


def test_blade_sequential_is_explicit_and_reports_non_monotonic_growth(tmp_path: Path):
    model, selections = _three_blade_model(tmp_path)
    parameters = RadialSolidFillParameters(
        sample_segments=32, face_metric_samples=17, blade_order="blade_sequential"
    )
    paths, audit = generate_radial_solid_fill(model, selections, "seq", parameters)
    assert len(paths) == 3
    assert audit.blade_order == "blade_sequential"
    assert not audit.blade_growth_monotonic


def test_dense_blades_only_stay_collision_free_when_grown_together(tmp_path: Path):
    """Eight 10 mm blades 45 deg apart: a finished neighbour reaches r*cos45 > root.

    Sequential printing therefore puts printed material on the nozzle side of
    the tangent plane at a later blade root; synchronous growth never does.
    """

    model, selections = _three_blade_model(tmp_path, count=8, length_mm=10.0)
    common = dict(sample_segments=32, face_metric_samples=17, layer_height_mm=0.5,
                  travel_hop_mm=1.0)
    (sync_path,), _ = generate_radial_solid_fill(
        model, selections, "sync", RadialSolidFillParameters(**common)
    )
    sequential_paths, _ = generate_radial_solid_fill(
        model, selections, "seq",
        RadialSolidFillParameters(**common, blade_order="blade_sequential"),
    )
    combined = [point for path in sequential_paths for point in path.points]
    assert _half_space_violation(sync_path.points, 0.5) <= 1e-6
    assert _half_space_violation(combined, 0.5) > 1.0


def test_synchronous_and_sequential_deposit_the_same_material(tmp_path: Path):
    model, selections = _three_blade_model(tmp_path)
    sync = generate_radial_solid_fill(
        model, selections, "a", RadialSolidFillParameters(sample_segments=32, face_metric_samples=17)
    )[1]
    sequential = generate_radial_solid_fill(
        model,
        selections,
        "b",
        RadialSolidFillParameters(
            sample_segments=32, face_metric_samples=17, blade_order="blade_sequential"
        ),
    )[1]
    assert sync.material_volume_mm3 == pytest.approx(sequential.material_volume_mm3, rel=1e-12)
    assert sync.paths_per_body == sequential.paths_per_body
    assert sync.first_layer_hub_gap_max_mm == pytest.approx(sequential.first_layer_hub_gap_max_mm)


def test_radial_parameters_reject_unknown_order_and_low_hop():
    with pytest.raises(ValueError, match="blade_order"):
        RadialSolidFillParameters(blade_order="random")
    with pytest.raises(ValueError, match="travel_hop_mm"):
        RadialSolidFillParameters(travel_hop_mm=0.1)
