"""Read-only FAN01 input/contract audit; never regenerates historical evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess

from five_axis_slicer.step_loader import load_step


def audit(repo: Path) -> dict:
    evidence = repo / "docs/reviews/evidence/2026-09-20_fan_complete_program"
    contract_path = evidence / "fan_contract_v1.json"
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    model = load_step(repo / "example/扇叶/风扇扇叶(1).STEP")
    bodies = {body.body_id: body for body in model.bodies}
    references = [contract["geometry"]["hub"], *contract["geometry"]["blades"]]
    checks = []
    for reference in references:
        body = bodies.get(reference["object_id"])
        signature = reference["signature"]
        checks.append(
            {
                "body_id": reference["object_id"],
                "present": body is not None,
                "signature_matches": body is not None
                and body.signature == signature["geometry_sha256"],
                "volume_mm3": body.volume if body is not None else None,
                "recorded_volume_mm3": signature["volume_mm3"],
            }
        )
    source_files = [
        contract_path,
        repo / "src/five_axis_slicer/manufacturing/fan_job.py",
        repo / "scripts/audit_fan_contract_snapshot.py",
        repo / "scripts/audit_fan_rotary_motion.py",
    ]
    return {
        "head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip(),
        "source_sha256": model.source_hash,
        "source_matches_contract": model.source_hash == contract["source_sha256"],
        "body_count": len(bodies),
        "references": checks,
        "parameters_without_individual_provenance": sorted(
            set(contract["parameters"]) - set(contract["parameter_sources"])
        ),
        "recorded_numeric_validation_budgets": {
            key: value
            for key, value in contract["parameters"].items()
            if "tolerance" in key or "error" in key
        },
        "machine_measurements_complete": contract["machine_measurements_complete"],
        "files": {
            str(path.relative_to(repo)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in source_files
        },
        "scope": "Input identity and recorded contract only; no coverage, support, "
        "registration, collision, GUI or manufacturing qualification.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.repo.resolve())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
