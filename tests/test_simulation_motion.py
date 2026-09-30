"""Independent analytic obstacles for full-interval joint motion (B03-B06)."""

from __future__ import annotations

import math
import pytest

pytest.importorskip("fcl")

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.simulation.contracts import SceneAsset, SceneInstance, SimulationScene
from five_axis_slicer.simulation.geometry import CollisionGeometry
from five_axis_slicer.simulation.motion import MotionValidator


def _scene(
    tool_link: str, tool_origin: tuple[float, float, float],
    obstacle_link: str, obstacle_origin: tuple[float, float, float],
) -> SimulationScene:
    asset = SceneAsset("a", "fixture.stl", "a" * 64, "stl", "mm", "visual")
    instances = tuple(
        SceneInstance(
            name, name, "tool" if name == "moving" else "fixture", link, "a", "a", name,
            RigidTransform.from_translation(origin, source_frame=name, target_frame=link),
            "calibrated",
        )
        for name, link, origin in (
            ("moving", tool_link, tool_origin),
            ("obstacle", obstacle_link, obstacle_origin),
        )
    )
    return SimulationScene("analytic", GENERIC_XYZAC_REFERENCE.profile_id, (asset,), instances)


def _check(scene: SimulationScene, start: dict[str, float], end: dict[str, float],
           *, obstacle: CollisionGeometry | None = None, **kwargs: object):
    geometries = {
        "moving": CollisionGeometry("sphere", (0.4,)),
        "obstacle": obstacle or CollisionGeometry("sphere", (0.4,)),
    }
    validator = MotionValidator(scene, GENERIC_XYZAC_REFERENCE, geometries, **kwargs)
    return validator.check_pair("moving", "obstacle", start, end)


def test_b03_mid_segment_thin_obstacle_and_playback_speed_independence() -> None:
    scene = _scene("tool", (0, 0, 0), "machine", (5, 0, 0))
    result = _check(scene, {"X": 0}, {"X": 10},
                    obstacle=CollisionGeometry("box", (0.05, 2, 2)))
    assert result.outcome == "collision"
    # FCL's primitive CCD reports no hit on this 0.05 mm slab; the interval
    # displacement bound still forces subdivision and finds the collision.
    assert all(cell.reason != "fcl_ccd" for cell in result.cells)
    assert any(cell.u_start < 0.5 < cell.u_end or cell.u_start == 0.5
               for cell in result.cells if cell.classification == "collision")
    # No time or playback speed enters the validator.
    assert _check(scene, {"X": 0}, {"X": 10},
                  obstacle=CollisionGeometry("box", (0.05, 2, 2))).cells == result.cells


def test_b04_pure_rotary_crosses_offset_obstacle() -> None:
    scene = _scene("c_table", (5, 0, 0), "machine", (0, 5, 0))
    result = _check(scene, {"C": 0}, {"C": math.pi})
    assert result.outcome == "collision"
    assert any(cell.u_start <= 0.5 <= cell.u_end
               for cell in result.cells if cell.classification == "collision")


def test_early_positive_witness_never_claims_full_interval_coverage() -> None:
    scene = _scene("tool", (0, 0, 0), "machine", (5, 0, 0))
    result = _check(scene, {"X": 0}, {"X": 10}, stop_at_first_collision=True)
    assert result.outcome == "collision"
    assert result.witness_only
    witness = next(c for c in result.cells if c.classification == "collision")
    assert witness.u_start == witness.u_end == 0.5
    assert witness.reason == "positive_collision_witness"
    clear = _check(scene, {"X": 0}, {"X": 1}, stop_at_first_collision=True)
    assert clear.outcome == "passed"
    assert not clear.witness_only
    assert clear.cells[0].u_start == 0 and clear.cells[-1].u_end == 1


def test_applicable_primitive_ccd_adds_positive_witness() -> None:
    scene = _scene("tool", (0, 0, 0), "machine", (2, 0, 0))
    validator = MotionValidator(scene, GENERIC_XYZAC_REFERENCE, {
        "moving": CollisionGeometry("sphere", (0.2,)),
        "obstacle": CollisionGeometry("box", (1, 0.1, 1)),
    })
    result = validator.check_pair("moving", "obstacle", {"X": 0}, {"X": 4})
    assert any(cell.reason == "fcl_ccd" for cell in result.cells)


def test_b05_complete_turn_is_not_reduced_to_zero_motion() -> None:
    scene = _scene("c_table", (5, 0, 0), "machine", (-5, 0, 0))
    result = _check(scene, {"C": 0}, {"C": 2 * math.pi})
    assert result.outcome == "collision"
    assert result.queries > 2


def test_b06_both_bodies_move_and_budget_is_explicit() -> None:
    scene = _scene("tool", (0, 0, 0), "c_table", (0, -5, 0))
    result = _check(scene, {"X": 0, "C": 0}, {"X": 10, "C": math.pi})
    assert result.outcome == "collision"
    unresolved = _check(scene, {"X": 0, "C": 0}, {"X": 10, "C": math.pi}, max_queries=1)
    assert unresolved.outcome == "indeterminate"
    assert all(cell.reason == "query_budget" for cell in unresolved.cells)


def test_near_clearance_is_certified_unknown_without_64_duplicate_queries() -> None:
    scene = _scene("tool", (0, 0, 0), "machine", (0.9, 0, 0))
    validator = MotionValidator(scene, GENERIC_XYZAC_REFERENCE, {
        "moving": CollisionGeometry("sphere", (0.4,), approximation_mm=0.12),
        "obstacle": CollisionGeometry("sphere", (0.4,), approximation_mm=0.12),
    }, minimum_u_span=1 / 64)
    result = validator.check_pair("moving", "obstacle", {"X": 0}, {"X": 0.01})
    assert result.outcome == "indeterminate"
    assert len(result.cells) == 1
    assert result.cells[0].reason == "interval_within_uncertainty"
    assert result.queries <= 2
