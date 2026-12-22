"""Regression and counterexample tests for cross-workbench slicing & collision fixes."""

from __future__ import annotations

import math

import pytest

from five_axis_slicer.algorithms.curve.chain import CurveSample
from five_axis_slicer.algorithms.curve.toolpath import (
    CurveGeometryError,
    height_offset_curve_samples,
)
from five_axis_slicer.algorithms.rotary import build_rotary_plan
from five_axis_slicer.kinematics.xyzac import solve_xyzac_trajectory
from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.manufacturing.resources import NozzleProfile
from five_axis_slicer.manufacturing.rotary_parameters import (
    RotaryFrame,
    RotaryGeometrySelection,
    RotaryOperationDefinition,
    RotaryProcessParameters,
    RotaryProfile,
)
from five_axis_slicer.manufacturing.toolpath import GeneratedToolpath, ToolpathPoint
from five_axis_slicer.postprocessing.curve_product import _curve_collision_issues
from five_axis_slicer.postprocessing.operation_transition import (
    plan_machine_non_deposition_travels,
)
from five_axis_slicer.postprocessing.tool_change_service import (
    ToolChangeCollisionError,
    check_non_deposition_travel_safety,
)


def test_rotary_table_sweep_catches_thin_outer_pillar_and_replans_hop() -> None:
    """Counterexample P3: pure rotary C-sweep at R=100 mm past a thin printed pillar.

    With a short 2 mm nozzle (reach ~2.04 mm), estimating sample count from
    nozzle dimensions alone took only ~7 samples across a 157 mm workpiece arc
    and jumped straight over a 0.4 mm pillar at 45 deg. Including the workpiece
    rotary lever arm samples at <= 0.5 mm arc step and catches the collision.
    """

    machine = own_ac_profile()
    nozzle = NozzleProfile(
        "short-tip",
        "Short test tip",
        0.4,
        1.75,
        interface="M6",
        length_mm=2.0,
        outer_profile_rz_mm=((0.2, 0.0), (0.4, 2.0)),
    )
    radius = 100.0
    pillar_xy = (radius * math.cos(math.pi / 4.0), radius * math.sin(math.pi / 4.0))
    points = (
        # Build a vertical pillar at R=100 mm, theta=45 deg from z=0 to z=15 mm.
        ToolpathPoint(
            "point-0000001",
            (pillar_xy[0], pillar_xy[1], 0.0),
            (0.0, 0.0, 1.0),
            (0.0, 0.0, -1.0),
            "op-pillar",
            "test",
            "layer-001",
            "pillar",
            "approach",
            feedrate_mm_min=1800.0,
        ),
        ToolpathPoint(
            "point-0000002",
            (pillar_xy[0], pillar_xy[1], 15.0),
            (0.0, 0.0, 1.0),
            (0.0, 0.0, -1.0),
            "op-pillar",
            "test",
            "layer-001",
            "pillar",
            "deposition",
            extrusion_role="buildup",
            feedrate_mm_min=600.0,
            bead_width_mm=0.4,
            layer_height_mm=0.4,
            material_volume_mm3=2.4,
        ),
        # Move to theta=0 at z=8 mm (radially tilted so C must track theta).
        ToolpathPoint(
            "point-0000003",
            (radius, 0.0, 20.0),
            (1.0, 0.0, 0.0),
            (-math.sin(0.2), 0.0, -math.cos(0.2)),
            "op-pillar",
            "test",
            "layer-002",
            "arc",
            "travel",
            feedrate_mm_min=1800.0,
        ),
        ToolpathPoint(
            "point-0000004",
            (radius, 0.0, 8.0),
            (0.0, 1.0, 0.0),
            (-math.sin(0.2), 0.0, -math.cos(0.2)),
            "op-pillar",
            "test",
            "layer-002",
            "arc",
            "travel",
            feedrate_mm_min=1800.0,
        ),
        # Pure 90-deg C rotation at z=8 mm from theta=0 to theta=90 deg, sweeping
        # right through the pillar at theta=45 deg, z=0..15 mm!
        ToolpathPoint(
            "point-0000005",
            (0.0, radius, 8.0),
            (-1.0, 0.0, 0.0),
            (0.0, -math.sin(0.2), -math.cos(0.2)),
            "op-pillar",
            "test",
            "layer-002",
            "arc",
            "travel",
            feedrate_mm_min=1800.0,
        ),
    )
    toolpath = GeneratedToolpath("pillar-sweep-v1", "op-pillar", points=points)
    trajectory = solve_xyzac_trajectory(toolpath, machine, tool_length_mm=2.0)

    with pytest.raises(ToolChangeCollisionError):
        check_non_deposition_travel_safety(toolpath, trajectory, machine, nozzle)

    replanned_path, replanned_traj = plan_machine_non_deposition_travels(
        toolpath, trajectory, machine, nozzle, safe_clearance_mm=10.0
    )
    assert len(replanned_path.points) > len(toolpath.points)
    checked, _contacts = check_non_deposition_travel_safety(
        replanned_path, replanned_traj, machine, nozzle
    )
    assert checked > 200


def test_curve_collision_runs_ipw_check_even_without_external_obstacles() -> None:
    """Fix P2: Curve IPW self-collision must not be skipped when obstacles=()."""

    nozzle = NozzleProfile(
        "wide-cone",
        "Wide cone nozzle",
        0.4,
        1.75,
        interface="M6",
        length_mm=10.0,
        outer_profile_rz_mm=((0.2, 0.0), (4.0, 3.0), (4.0, 10.0)),
    )
    # Pass 1 deposits 4 segments along z=5 mm; pass 2 deposits underneath at z=0 mm
    # so the upper nozzle body (r=4 mm at z+3..10 mm) collides with pass 1's IPW beads.
    pass1 = [
        ToolpathPoint(
            f"point-{idx + 1:07d}",
            (5.0 * idx, 0.0, 5.0),
            (1.0, 0.0, 0.0),
            (0.0, 0.0, -1.0),
            "curve-op",
            "curve_multi_pass",
            "layer-0001",
            "pass-0001",
            "approach" if idx == 0 else "deposition",
            extrusion_role="none" if idx == 0 else "buildup",
            feedrate_mm_min=600.0,
            bead_width_mm=None if idx == 0 else 0.8,
            layer_height_mm=None if idx == 0 else 0.4,
            material_volume_mm3=0.0 if idx == 0 else 1.6,
        )
        for idx in range(5)
    ]
    points = (
        *pass1,
        ToolpathPoint(
            "point-0000006",
            (2.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 0.0, -1.0),
            "curve-op",
            "curve_multi_pass",
            "layer-0002",
            "pass-0001",
            "travel",
            feedrate_mm_min=1200.0,
        ),
        ToolpathPoint(
            "point-0000007",
            (8.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (0.0, 0.0, -1.0),
            "curve-op",
            "curve_multi_pass",
            "layer-0002",
            "pass-0001",
            "deposition",
            extrusion_role="buildup",
            feedrate_mm_min=600.0,
            bead_width_mm=0.8,
            layer_height_mm=0.4,
            material_volume_mm3=1.92,
        ),
    )
    toolpath = GeneratedToolpath("curve-ipw-test", "curve-op", points=points)
    issues, checked = _curve_collision_issues(toolpath, nozzle, (), check_ipw=True)
    assert checked > 0
    assert any("ipw" in issue.code for issue in issues)


def test_curve_height_offset_rejects_concave_cusp_and_self_intersection() -> None:
    """Fix P5: normal offset beyond concave radius of curvature must fail closed."""

    # Concave circular arc of radius R = 2.0 mm in XZ with normals pointing toward center (0, 0, 2).
    radius = 2.0
    arc_samples = []
    for index in range(21):
        theta = -0.6 + 1.2 * index / 20.0
        pos = (radius * math.sin(theta), 0.0, radius * (1.0 - math.cos(theta)))
        tangent = (math.cos(theta), 0.0, math.sin(theta))
        normal = (-math.sin(theta), 0.0, math.cos(theta))
        arc_samples.append(CurveSample(pos, tangent, normal, "edge-1", index / 20.0, float(index)))
    samples = tuple(arc_samples)

    valid = height_offset_curve_samples(samples, 0.8, bead_width_mm=0.4)
    assert len(valid) == len(samples)

    with pytest.raises(CurveGeometryError) as exc_info:
        height_offset_curve_samples(samples, 2.2, bead_width_mm=0.4)
    assert exc_info.value.code == "curve.height_offset_cusp"


def test_rotary_thin_wall_grows_conformal_shells_outward_and_clears_cone_peak() -> None:
    """Multi-pass rotary thin wall deposits inner shell completely before outer shells."""

    operation = RotaryOperationDefinition(
        "rotary-conformal-shells",
        "setup-test",
        operation_type="rotary_thin_wall",
        geometry=RotaryGeometrySelection(
            RotaryFrame((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)),
            # Cone tapering from R=16 at z=0 down to R=10 at z=6.
            RotaryProfile(0.0, 6.0, 16.0, 10.0),
        ),
        parameters=RotaryProcessParameters(
            axial_step_mm=2.0,
            radial_pass_count=3,
            radial_spacing_mm=0.8,
            wall_thickness_mm=2.4,
            bead_width_mm=0.8,
            layer_height_mm=0.4,
            connection_clearance_mm=3.0,
            sampling_angle_rad=math.radians(15.0),
        ),
    )
    plan = build_rotary_plan(operation)
    shell_ids = [path.region_id for path in plan.paths]
    assert shell_ids == ["radial-0001"] * 4 + ["radial-0002"] * 4 + ["radial-0003"] * 4
    # When shell 1 finishes at the narrow cone end (R=10.4 at z=6) and returns to
    # z=0 for shell 2 (R=17.2), the transit must clear the widest already-printed
    # ring (R=16.4) + 3.0 mm clearance.
    printed_max = 0.0
    for point in plan.points:
        if point.point_type == "deposition":
            printed_max = max(printed_max, point.radius_mm)
        elif point.point_type == "travel" and printed_max > 0.0:
            assert point.radius_mm >= printed_max + 3.0 - 1e-6


def test_simulation_service_retains_indeterminate_when_curved_material_unresolvable(
    tmp_path,
) -> None:
    """When curved_deposit_cells exhausts resolution (e.g. height > width), retain indeterminate."""

    from five_axis_slicer.simulation.curved_command import CurvedCommand
    from five_axis_slicer.simulation.illustrative import build_illustrative_job
    from five_axis_slicer.simulation.material import DepositStep
    from five_axis_slicer.simulation.service import SimulationSegment, SimulationService
    from five_axis_slicer.simulation.source import SimulationSource

    machine = own_ac_profile()
    q0 = {"X": 20.0, "Y": 0.0, "Z": 15.0, "A": 0.0, "C": 0.0}
    q1 = {"X": 20.0, "Y": 0.0, "Z": 15.0, "A": 0.0, "C": 0.5}
    segments = (SimulationSegment(q0, q1, "extrude", nc_line=1),)
    cmd = CurvedCommand(tuple(q0.items()), tuple(q1.items()), 12.5)
    # width=0.4 < height=1.5 cannot fit a rounded stadium bead; must degrade to indeterminate.
    deposits = (
        DepositStep(
            0,
            (20.0, 0.0, 1.75),
            (17.55, -9.59, 1.75),
            "c_table",
            "L1",
            "extrude",
            2.0,
            0.4,
            1.5,
            (0.0, 0.0, 1.0),
            0.4,
            1.5,
            (0.0, 0.0, 1.0),
            "rounded_curve_v4",
            curve_command=cmd,
        ),
    )
    source = SimulationSource(
        "imported_nc",
        "a" * 64,
        "geometry_only",
        initial_modal={"units": "mm"},
        unresolved=("test_fixture",),
    )
    job = build_illustrative_job(
        tmp_path / "unresolvable_job",
        source,
        segments,
        profile=machine,
        deposit_steps=deposits,
        tool_length_mm=12.5,
    )
    result = SimulationService().run(
        job.scene, job.profile, job.geometries, job.source, job.segments,
        deposit_steps=job.deposit_steps,
    )
    assert result.report.outcome == "indeterminate"
    assert "curved_material_unresolved:0" in result.report.unknown_items
    assert result.report.unresolved_intervals >= 1
