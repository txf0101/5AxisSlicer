"""Record scoped D3 scaling and four existing product qualifications."""

from __future__ import annotations

import argparse
import json
import platform
import time
from pathlib import Path
from types import SimpleNamespace

import psutil

from five_axis_slicer.simulation.job_io import load_job
from five_axis_slicer.simulation.replay_timeline import FramePlan, ReplayTimeline
from five_axis_slicer.simulation.service import SimulationService


def _timeline_scale(job, sizes: tuple[int, ...]) -> list[dict[str, object]]:
    process = psutil.Process()
    data: list[dict[str, object]] = []
    for count in sizes:
        result = SimpleNamespace(segments=(job.segments[0],) * count, source=job.source)
        before = process.memory_info().rss
        start = time.perf_counter()
        timeline = ReplayTimeline(result)
        plan = FramePlan.create(timeline.select("time", "0", "1"), fps=30)
        terminal = plan.sample(plan.count - 1, timeline)
        data.append({
            "segments": count, "timeline_build_s": round(time.perf_counter() - start, 6),
            "rss_before_bytes": before, "rss_after_bytes": process.memory_info().rss,
            "terminal_position": terminal.position, "frame_count": plan.count,
            "scope": "timeline_index_and_frame_plan_only",
        })
        del timeline, result
    return data


def _collision_probe(job, count: int) -> dict[str, object]:
    start = time.perf_counter()
    result = SimulationService().run(
        job.scene, job.profile, job.geometries, job.source,
        (job.segments[0],) * count,
    )
    return {"segments": count, "elapsed_s": round(time.perf_counter() - start, 6),
            "outcome": result.report.outcome, "collision_events": result.report.collision_events,
            "scope": "repeated_analytic_segment_one_pair_no_deposition"}


def _products(root: Path) -> list[dict[str, object]]:
    cases = (
        ("tube", "pipe_offline_nc_v5_20260921", "delivery.json"),
        ("emblem", "logo_public_product_20260921", "acceptance.json"),
        ("fan", "three_leaf_public_product_20260921", "acceptance.json"),
        ("impeller", "impeller_public_product_20260921", "acceptance.json"),
    )
    output = []
    for name, directory, filename in cases:
        path = root / directory / filename
        data = json.loads(path.read_text(encoding="utf-8"))
        output.append({
            "case": name, "record": str(path.as_posix()), "points": data["points"],
            "existing_readback_passed": data["readback"]["passed"],
            "existing_machine_executable": data["readback"].get("machine_executable", False),
            "full_machine_simulation": "not_run_missing_measured_rigid_groups_axes_tcp",
        })
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    job = load_job(Path("docs/reviews/evidence/2026-09-28_sim04_08/analytic_job/")
                   / "simulation_job.json")
    root = Path("docs/reviews/evidence/2026-09-20_fan15_repairs")
    result = {
        "platform": platform.platform(), "python": platform.python_version(),
        "cpu": platform.processor(), "scope": "reference_offline_D3_not_real_machine",
        "timeline_scale": _timeline_scale(job, (10_000, 100_000, 1_000_000)),
        "collision_probe": _collision_probe(job, 100),
        "existing_product_inputs": _products(root),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
