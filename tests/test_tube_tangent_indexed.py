"""Independent extent/material checks for the changed Tube layer family."""

import math
from pathlib import Path
from unittest.mock import patch

from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
import pytest

from five_axis_slicer.algorithms.tube.geometry import CenterlinePrimitive, TubeFeature
from five_axis_slicer.algorithms.tube.tangent_indexed import (
    generate_tangent_bounded_toolpath,
    plan_tangent_bands,
)
from five_axis_slicer.manufacturing.setup import TubeProcessParameters
from five_axis_slicer.models import CadModel


def straight_inputs():
    length = 0.65  # Deliberately not divisible by the nominal layer height.
    shape = BRepAlgoAPI_Cut(
        BRepPrimAPI_MakeCylinder(2, length).Shape(), BRepPrimAPI_MakeCylinder(1, length).Shape()
    ).Shape()
    model = CadModel(Path("analytic.step"), "analytic", [], [], {"body": shape}, {})
    feature = TubeFeature(
        "body",
        "entry",
        "exit",
        2,
        1,
        (CenterlinePrimitive("line", (0, 0, 0), (0, 0, length), length),),
    )
    return model, feature, TubeProcessParameters(layer_height_mm=0.2, bead_width_mm=0.6)


def test_exact_end_coverage_no_thin_tail_and_independent_annulus_material():
    plan, path, residual = generate_tangent_bounded_toolpath("op", *straight_inputs())
    assert len(plan.layers) == 3 and residual == 0
    assert plan.band_records[0].boundary.entry_plane.origin == (0, 0, 0)
    assert plan.band_records[-1].boundary.exit_plane.origin == (0, 0, 0.65)
    for left, right in zip(plan.band_records, plan.band_records[1:]):
        assert left.boundary.exit_plane == right.boundary.entry_plane
    deposited = [p for p in path.points if p.point_type == "deposition"]
    assert all(p.layer_height_mm == pytest.approx(0.65 / 3) for p in deposited)
    assert sum(p.material_volume_mm3 for p in deposited) == pytest.approx(
        math.pi * 3 * 0.65, rel=0.02
    )
    assert not any(e.event_type == "index_start" for e in path.events)
    assert sum(
        e.context["extrusion_length_mm"]
        for e in path.events
        if e.event_type in {"prime", "retract"}
    ) == pytest.approx(1.0)


def test_tight_curvature_rejected_before_generating_paths():
    # Inner-side layer columns approach 20% of the station interval at R/r=5/4,
    # which is outside the existing minimum half nominal height.
    feature = TubeFeature(
        "body",
        "entry",
        "exit",
        4,
        3,
        (
            CenterlinePrimitive(
                "arc",
                (5, 0, 0),
                (0, 5, 0),
                5 * math.pi / 2,
                center=(0, 0, 0),
                axis=(0, 0, 1),
                sweep_rad=math.pi / 2,
            ),
        ),
    )
    with pytest.raises(ValueError, match="tangent_column_height_out_of_range"):
        plan_tangent_bands(feature, TubeProcessParameters(layer_height_mm=0.2))


def test_cancel_and_section_failure_do_not_publish_partial_candidate():
    def stop():
        raise RuntimeError("cancelled")

    with pytest.raises(RuntimeError, match="cancelled"):
        generate_tangent_bounded_toolpath("op", *straight_inputs(), checkpoint=stop)
    with patch(
        "five_axis_slicer.algorithms.tube.bounded_indexed.section_tube_layer",
        side_effect=ValueError("broken CAD section"),
    ):
        with pytest.raises(ValueError, match="broken CAD section"):
            generate_tangent_bounded_toolpath("op", *straight_inputs())
