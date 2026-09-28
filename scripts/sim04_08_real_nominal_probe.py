"""Reproducible reference-only collision probe on the supplied machine STEP."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from five_axis_slicer.manufacturing.own_printer import own_ac_profile
from five_axis_slicer.simulation.assets import load_scene
from five_axis_slicer.simulation.contracts import SimulationSource
from five_axis_slicer.simulation.geometry import load_step_collision_geometries
from five_axis_slicer.simulation.service import SimulationSegment, SimulationService


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scene", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    scene = load_scene(args.scene)
    all_geometry = load_step_collision_geometries(scene, deflection_mm=0.5)
    bound = {item.instance_id: all_geometry[item.instance_id] for item in scene.instances
             if item.placement_status not in {"unassigned", "baked_source"}}
    profile = own_ac_profile()
    start = dict(scene.reference_positions)
    end = start | {"X": start["X"] + 1.0}
    source = SimulationSource("generated_toolpath", "0" * 64, "geometry_only",
                              initial_positions=start,
                              unresolved=("synthetic_reference_jog_not_print_path",))
    result = SimulationService(max_queries_per_pair=5000, minimum_u_span=1 / 32).run(
        scene, profile, bound, source, (SimulationSegment(start, end),)
    )
    payload = {
        "scope": "single nominal X +1 mm reference jog; not an experiment NC path",
        "geometry_instances": len(all_geometry),
        "bound_instances": sorted(bound),
        "watertight_instances": sum(geometry.watertight for geometry in all_geometry.values()),
        "nonwatertight_instances": [key for key, value in all_geometry.items()
                                    if not value.watertight],
        "triangles": sum(len(geometry.triangles) for geometry in all_geometry.values()),
        "report": result.report.to_json(),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print(json.dumps({"outcome": result.report.outcome,
                      "coverage": result.report.coverage_fraction,
                      "events": result.report.collision_events}, ensure_ascii=False))


if __name__ == "__main__":
    main()
