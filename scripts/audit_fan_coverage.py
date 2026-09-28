"""Save analytic FAN coverage convergence; this does not qualify the real fan."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from five_axis_slicer.algorithms.planar.region import PlanarRegion
from five_axis_slicer.validation.fan_coverage import BeadSegment, measure_chart_coverage


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    region = PlanarRegion("rectangle", ((0, 0, 0), (4, 0, 0), (4, 2, 0), (0, 2, 0), (0, 0, 0)))
    full = tuple(
        BeadSegment((-1, y), (5, y), 0.4, str(i)) for i, y in enumerate((0.2, 0.6, 1, 1.4, 1.8))
    )
    rows = []
    for grid in (0.08, 0.04, 0.02):
        for name, segments in (("full", full), ("missing_middle", full[:2] + full[3:])):
            measurement = measure_chart_coverage(region, segments, grid_mm=grid)
            rows.append({"case": name, **asdict(measurement)})
    files = (
        Path(__file__),
        Path("src/five_axis_slicer/validation/fan_coverage.py"),
        Path("tests/test_fan_coverage.py"),
    )
    result = {
        "scope": "Analytic chart fixtures only, deliberately extending beyond the target. "
        "Outside material is reported. No real CAD/path, release or physical bond qualification.",
        "truth": {"area_mm2": 8, "missing_strip_area_mm2": 1.6, "empty_disk_diameter_mm": 0.4},
        "rows": rows,
        "files": {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
        "limitations": [
            "Area is a sample estimate; disk bounds describe the largest inscribed disk, "
            "not the extent of a connected void.",
            "Support uses only the supplied previous deposited footprints in a common "
            "cylindrical chart; actual hub/root contact and normal layer thickness need separate checks.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
