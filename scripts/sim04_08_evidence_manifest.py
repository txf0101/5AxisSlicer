"""Hash the SIM04—08 reference deliverables after validation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "docs/reviews/evidence/2026-09-28_sim04_08"


def main() -> None:
    files = [
        *sorted((ROOT / "src/five_axis_slicer/simulation").glob("*.py")),
        *sorted((ROOT / "schemas").glob("simulation_*.json")),
        *sorted((ROOT / "tests").glob("test_simulation_*.py")),
        *sorted((ROOT / "scripts").glob("sim04_08_*.py")),
        ROOT / "scripts/sim08a_backend_comparison.py",
        ROOT / "src/five_axis_slicer/ui.py",
        ROOT / "src/five_axis_slicer/automation.py",
        ROOT / "src/five_axis_slicer/automation_routes.py",
        ROOT / "src/five_axis_slicer/localization.py",
        ROOT / "src/five_axis_slicer/step_reader.py",
        ROOT / "src/five_axis_slicer/ui_menu_titles.py",
        ROOT / "pyproject.toml",
        ROOT / "docs/planning/motion_simulation_plan.md",
        ROOT / "docs/planning/motion_simulation_tracker.md",
        ROOT / "docs/guides/motion_simulation_zh.md",
        ROOT / "docs/reviews/2026-09-28_sim04_08_implementation_review.md",
        EVIDENCE / "backend_comparison.json",
        EVIDENCE / "real_nominal_probe.json",
        EVIDENCE / "focused_tests.xml",
        EVIDENCE / "nc_b16_tests.xml",
        EVIDENCE / "quality_gate.txt",
        EVIDENCE / "analytic_job/analytic_visual.stl",
        EVIDENCE / "analytic_job/simulation_job.json",
        EVIDENCE / "analytic_job/scope.json",
        EVIDENCE / "analytic_job/simulation_result/current.json",
        EVIDENCE / "analytic_job/cli_run.json",
        EVIDENCE / "analytic_job/native_vtk.png",
    ]
    files.extend(sorted((EVIDENCE / "analytic_job/simulation_result").glob("bundle_*/*")))
    wheels = sorted((ROOT / "tmp/sim04_08_dist").glob("*.whl"))
    files.extend(wheels)
    manifest = {
        "schema_version": 1,
        "scope": "analytic/reference steps 3-8; real machine and NC remain unqualified",
        "checks": {
            "focused_pytest": "54 passed, 4 subtests passed",
            "nc_b16_after_extension": "7 passed",
            "service_after_visual_qualification": "10 passed",
            "quality": "Ruff, migrated format, context budget, mypy 238 files passed",
            "native_qt_vtk": "2 actors, 1 event, VTK frame captured at X=5 mm",
            "wheel": "isolated wheel build and twine check passed",
        },
        "files": {
            str(path.relative_to(ROOT)).replace("\\", "/"): {
                "bytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            } for path in files
        },
    }
    destination = EVIDENCE / "validation_manifest.json"
    destination.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
    print(f"{len(files)} files indexed")


if __name__ == "__main__":
    main()
