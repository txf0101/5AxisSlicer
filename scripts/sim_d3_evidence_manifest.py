"""Hash D3 source, documentation, wheel, tests and native UI evidence."""

from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

from PIL import Image

from five_axis_slicer.simulation.video_export import load_video_export


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    root = Path.cwd()
    evidence = root / "docs/reviews/evidence/2026-09-28_sim_d3"
    wheel = max((root / "tmp/sim_d3_wheels").glob("*.whl"),
                key=lambda path: path.stat().st_mtime_ns)
    documents = (
        "docs/planning/motion_simulation_plan.md",
        "docs/planning/motion_simulation_tracker.md",
        "docs/planning/progress_tracker.md",
        "docs/guides/motion_simulation_zh.md",
        "docs/guides/motion_simulation_en.md",
        "docs/reviews/2026-09-28_sim_d3_implementation_review.md",
    )
    sources = (
        "src/five_axis_slicer/simulation/replay_timeline.py",
        "src/five_axis_slicer/simulation/replay_render.py",
        "src/five_axis_slicer/simulation/video_export.py",
        "src/five_axis_slicer/simulation/video_page.py",
        "src/five_axis_slicer/simulation/page.py",
        "src/five_axis_slicer/simulation/repair_page.py",
        "src/five_axis_slicer/simulation/i18n.py",
        "src/five_axis_slicer/simulation/page_i18n.py",
        "src/five_axis_slicer/simulation/page_controls.py",
        "src/five_axis_slicer/simulation/cli_video.py",
        "src/five_axis_slicer/simulation/cli_impl.py",
        "src/five_axis_slicer/simulation/automation_adapter.py",
        "src/five_axis_slicer/simulation/shell.py",
        "src/five_axis_slicer/ui.py",
        "tests/test_simulation_video.py",
        "scripts/sim_d3_acceptance.py",
        "scripts/sim_d3_ui_smoke.py",
        "scripts/sim_d3_evidence_manifest.py",
    )
    paths = [root / value for value in (*documents, *sources)]
    paths.append(root / "pyproject.toml")
    paths.extend((root / "docs/guides/assets/motion_simulation").glob("*"))
    paths.extend(path for path in evidence.rglob("*") if path.is_file()
                 and path.name != "manifest.json")
    paths.append(wheel)
    screenshots = {}
    for width, height in ((1280, 720), (1366, 768), (1600, 900), (1920, 1080)):
        for language in ("zh", "en"):
            path = evidence / f"ui_{language}_{width}x{height}_top.png"
            with Image.open(path) as picture:
                assert picture.size == (width, height)
            screenshots[path.relative_to(root).as_posix()] = [width, height]
    with ZipFile(wheel) as package:
        names = package.namelist()
        for suffix in ("simulation/video_export.py", "simulation/replay_render.py",
                       "guides/motion_simulation_zh.md", "guides/motion_simulation_en.md",
                       "guides/assets/motion_simulation/analytic_collision_job.json",
                       "guides/assets/motion_simulation/ui_zh_1280x720_top.png"):
            assert any(name.endswith(suffix) for name in names), suffix
    video = load_video_export(evidence / "video_demo")
    junit = ET.parse(evidence / "pytest.xml").getroot()
    suite = junit if "tests" in junit.attrib else junit.find("testsuite")
    assert suite is not None
    manifest = {
        "schema_version": 1,
        "qualification": "offline_reference; real_machine_indeterminate",
        "tests": int(suite.attrib["tests"]), "failures": int(suite.attrib["failures"]),
        "errors": int(suite.attrib["errors"]),
        "video_status": video.video_status, "video_frames": video.frame_count,
        "native_ui_dimensions": screenshots,
        "files": {path.relative_to(root).as_posix(): {
            "size": path.stat().st_size, "sha256": _sha(path),
        } for path in sorted(set(paths))},
    }
    output = evidence / "manifest.json"
    output.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                      encoding="utf-8")
    print(output, len(manifest["files"]), manifest["tests"], manifest["video_status"])


if __name__ == "__main__":
    main()
