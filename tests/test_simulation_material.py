"""B07-B10: process-ordered material and pair-local event semantics."""

from __future__ import annotations

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.simulation.contracts import ContactRule, SimulationEvent
from five_axis_slicer.simulation.material import (
    DepositStep, MaterialLedger, contact_allowed, merge_events,
)


def _step(index: int, end: tuple[float, float, float], *,
          start: tuple[float, float, float] = (0, 0, 0),
          event: str = "extrude", volume: float = 8) -> DepositStep:
    return DepositStep(index, start, end, "c_table", "layer_1", event, volume, 1, 0.4)


def test_b08_future_material_absent_and_long_segment_sees_own_history() -> None:
    ledger = MaterialLedger(max_substep_mm=1)
    seen: list[tuple[int, float, float]] = []
    created = ledger.apply(
        _step(0, (4, 0, 0)),
        lambda existing, lo, hi: seen.append((len(existing), lo, hi)),
    )
    assert [count for count, _, _ in seen] == [0, 1, 2, 3]
    assert len(created) == 4
    assert sum(bead.material_mm3 for bead in created) == 8
    assert {bead.layer_id for bead in ledger.beads} == {"layer_1"}
    world_from_table = RigidTransform.from_translation(
        (0, 0, 0), source_frame="c_table", target_frame="machine"
    )
    assert created[0].body(world_from_table).link_id == "c_table"
    checkpoint = ledger.checkpoint()
    ledger.apply(_step(1, (1, 0, 0), event="travel", volume=0))
    assert len(ledger.beads) == checkpoint
    ledger.apply(_step(2, (1, 0, 0)))
    ledger.restore(checkpoint)
    assert ledger.beads == created
    assert ledger.query_aabb("c_table", (-1, -1, -1), (1, 1, 1)) == (created[0], created[1])
    assert ledger.query_aabb("c_table", (100, 100, 100), (101, 101, 101)) == ()


def test_b07_allowance_is_local_to_tip_and_extrusion() -> None:
    rule = ContactRule("tip", "stock", 0, True, "first layer contact", "extrude", "tip")
    assert contact_allowed(rule, "tip", "stock", event_type="extrude", local_region_id="tip")
    assert not contact_allowed(rule, "hot_block", "stock", event_type="extrude",
                               local_region_id="tip")
    assert not contact_allowed(rule, "tip", "stock", event_type="travel",
                               local_region_id="tip")
    assert not contact_allowed(rule, "tip", "stock", event_type="extrude",
                               local_region_id="whole_tool")


def test_b10_contiguous_pair_events_merge_but_concurrent_pair_remains_separate() -> None:
    events = (
        SimulationEvent("a", "collision", "tool", "fixture", 0, 0.2, 1),
        SimulationEvent("b", "collision", "tool", "fixture", 1, 0, 0.4),
        SimulationEvent("c", "collision", "tool", "stock", 0, 0.2, 1),
        SimulationEvent("d", "collision", "tool", "fixture", 2, 0.1, 0.2),
    )
    merged = merge_events(events)
    assert len(merged) == 3
    assert next(item.source_event_ids for item in merged
                if item.second_instance_id == "fixture" and len(item.source_event_ids) > 1) == (
                    "a", "b"
                )
