"""Write an analytic collision job for replay and three-entry smoke checks."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from five_axis_slicer.manufacturing.coordinates import RigidTransform
from five_axis_slicer.manufacturing.machine import GENERIC_XYZAC_REFERENCE
from five_axis_slicer.simulation.contracts import (
    SceneAsset, SceneInstance, SimulationScene, SimulationSource,
)
from five_axis_slicer.simulation.geometry import CollisionGeometry
from five_axis_slicer.simulation.job_io import SimulationJobInput, save_job
from five_axis_slicer.simulation.persistence import save_result
from five_axis_slicer.simulation.service import SimulationSegment, SimulationService


_TETRA = """solid analytic_visual
facet normal 0 0 -1
outer loop
vertex 0 0 0
vertex 1 0 0
vertex 0 1 0
endloop
endfacet
facet normal 0 -1 0
outer loop
vertex 0 0 0
vertex 0 0 1
vertex 1 0 0
endloop
endfacet
facet normal -1 0 0
outer loop
vertex 0 0 0
vertex 0 1 0
vertex 0 0 1
endloop
endfacet
facet normal 1 1 1
outer loop
vertex 1 0 0
vertex 0 0 1
vertex 0 1 0
endloop
endfacet
endsolid analytic_visual
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    visual = output / "analytic_visual.stl"
    visual.write_text(_TETRA, encoding="ascii")
    asset = SceneAsset("visual", str(visual), hashlib.sha256(visual.read_bytes()).hexdigest(),
                       "stl", "mm", "visual")
    profile = GENERIC_XYZAC_REFERENCE
    instances = tuple(SceneInstance(
        name, name, role, link, "visual", "visual", name,
        RigidTransform.from_translation((x, 0, 0),
                                        source_frame=name, target_frame=link),
        "calibrated",
    ) for name, role, link, x in (
        ("analytic_tool", "tool", "tool", 0),
        ("analytic_fixture", "fixture", "machine", 5),
    ))
    scene = SimulationScene(
        "analytic_collision_fixture", profile.profile_id, (asset,), instances,
        T_tool_from_tcp=RigidTransform.from_translation(
            (0, 0, 0), source_frame="tcp", target_frame="tool"),
        tcp_basis="measured",
    )
    segments = (SimulationSegment({"X": 0}, {"X": 10}, nc_line=9),)
    payload = json.dumps([dict(segments[0].start_positions), dict(segments[0].end_positions)],
                         sort_keys=True).encode()
    source = SimulationSource("generated_toolpath", hashlib.sha256(payload).hexdigest(),
                              "geometry_only", initial_positions={"X": 0})
    geometries = {key: CollisionGeometry("sphere", (0.5,))
                  for key in ("analytic_tool", "analytic_fixture")}
    job = SimulationJobInput(scene, profile, source, segments, geometries, (), ())
    save_job(output / "simulation_job.json", job)
    result = SimulationService().run(scene, profile, geometries, source, segments)
    save_result(output / "simulation_result", result, profile, geometries)
    (output / "scope.json").write_text(json.dumps({
        "qualification": "analytic_fixture_only",
        "actual_machine": False,
        "actual_print_path": False,
        "expected_outcome": "collision",
        "report_outcome": result.report.outcome,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(result.report.outcome)


if __name__ == "__main__":
    main()
