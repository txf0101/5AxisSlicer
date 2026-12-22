"""Argument parsing and command handlers for motion simulation."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

from ..kinematics.xyzac import MachineAxisTrajectory
from ..manufacturing.resources import NozzleProfile
from ..manufacturing.toolpath import GeneratedToolpath
from .acceptance import accept_repair
from .cli_video import add_video_commands, export_command, inspect_command
from .corrections import (
    ProposalSearch, RepairProposal, air_travel_candidates,
    operation_order_candidates, placement_candidates, posture_candidates,
)
from .illustrative import IllustrativeDimensions, create_illustrative_job
from .job_io import SimulationJobInput, load_job, save_job
from .persistence import load_result, save_result
from .service import SimulationService
from .parallel import run_job


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    handlers = {"run": _run, "inspect": _inspect, "illustrative": _illustrative,
                "propose": lambda value: _propose(value, parser), "accept": _accept,
                "video": export_command, "video-inspect": inspect_command}
    return handlers[args.command](args)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Offline machine-motion simulation")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("job", type=Path)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--clearance-mm", type=float, default=0.0)
    run.add_argument("--workers", type=int, default=0,
                     help="Worker processes (0 = auto hardware-adaptive multi-core)")
    run.add_argument("--chunks", type=int)
    run.add_argument("--checkpoints", type=Path)
    commands.add_parser("inspect").add_argument("output", type=Path)
    illustrative = commands.add_parser("illustrative")
    illustrative.add_argument("source_job", type=Path)
    illustrative.add_argument("--output", type=Path, required=True)
    illustrative.add_argument("--dimensions", type=Path)
    illustrative.add_argument("--workpiece-stl", type=Path)
    illustrative.add_argument("--workpiece-unit", choices=("mm", "inch"), default="mm")
    _propose_parser(commands.add_parser("propose"))
    _accept_parser(commands.add_parser("accept"))
    add_video_commands(commands)
    return parser


def _propose_parser(command: argparse.ArgumentParser) -> None:
    command.add_argument("job", type=Path)
    command.add_argument("--kind", choices=("air", "posture", "placement", "order"),
                         required=True)
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--segment-index", type=int, default=0)
    command.add_argument("--tolerance-deg", type=float)
    command.add_argument("--offsets-deg", type=float, nargs="*", default=(-5.0, 0.0, 5.0))
    command.add_argument("--shifts-mm", type=Path)
    command.add_argument("--dependencies", type=Path)
    command.add_argument("--clearance-mm", type=float, default=0.0)


def _accept_parser(command: argparse.ArgumentParser) -> None:
    command.add_argument("proposal_directory", type=Path)
    command.add_argument("--index", type=int, required=True)
    command.add_argument("--original-job", type=Path, required=True)
    command.add_argument("--toolpath", type=Path, required=True)
    command.add_argument("--trajectory", type=Path, required=True)
    command.add_argument("--nozzle", type=Path, required=True)
    command.add_argument("--retract-mm", type=float)
    command.add_argument("--output", type=Path, required=True)


def _run(args: argparse.Namespace) -> int:
    job = load_job(args.job)
    result = run_job(job, workers=args.workers, chunks=args.chunks,
                     clearance_mm=args.clearance_mm, working_directory=args.job.parent,
                     checkpoint_directory=args.checkpoints)
    bundle = save_result(args.output, result, job.profile, job.geometries)
    print(json.dumps({"bundle": str(bundle), "report": result.report.to_json()},
                     ensure_ascii=False))
    return 0 if result.report.outcome == "passed" else 2


def _inspect(args: argparse.Namespace) -> int:
    result, _, _ = load_result(args.output)
    print(json.dumps(result.report.to_json(), ensure_ascii=False))
    return 0


def _illustrative(args: argparse.Namespace) -> int:
    original = load_job(args.source_job)
    dimensions = (IllustrativeDimensions() if args.dimensions is None else
                  IllustrativeDimensions(**_read_json(args.dimensions)))
    job = create_illustrative_job(
        args.output, original.source, original.segments,
        dimensions=dimensions, workpiece_stl=args.workpiece_stl,
        workpiece_source_unit=args.workpiece_unit,
    )
    print(json.dumps({"job": str(args.output), "mode": "illustrative_only",
                      "asset_issues": job.asset_issues}, ensure_ascii=False))
    return 0


def _propose(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    job = load_job(args.job)
    search = _search(job, args, parser)
    args.output.mkdir(parents=True, exist_ok=True)
    summaries = []
    for index, candidate in enumerate(search.candidates):
        candidate_path = args.output / f"candidate_{index}.json"
        save_job(candidate_path, candidate.job)
        summaries.append(candidate.summary() | {
            "candidate_job_sha256": hashlib.sha256(candidate_path.read_bytes()).hexdigest(),
        })
    manifest = {"schema_version": 1, "original_job": str(args.job.resolve()),
                "attempted": search.attempted, "reasons": search.reasons,
                "comparison": dict(search.comparison),
                "candidates": summaries}
    (args.output / "repair_proposals.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False))
    return 0 if search.candidates else 2


def _search(job: SimulationJobInput, args: argparse.Namespace,
            parser: argparse.ArgumentParser) -> ProposalSearch:
    if args.kind == "air":
        return air_travel_candidates(job, args.segment_index,
                                     clearance_mm=args.clearance_mm)
    if args.kind == "posture":
        if args.tolerance_deg is None:
            parser.error("posture requires a declared --tolerance-deg")
        return posture_candidates(
            job, angular_tolerance_rad=math.radians(args.tolerance_deg),
            offsets_rad=tuple(math.radians(value) for value in args.offsets_deg),
            clearance_mm=args.clearance_mm,
        )
    if args.kind == "placement":
        if args.shifts_mm is None:
            parser.error("placement requires --shifts-mm JSON")
        shifts = _read_json(args.shifts_mm)
        return placement_candidates(job, shifts_mm=tuple(tuple(value) for value in shifts),
                                    clearance_mm=args.clearance_mm)
    if args.dependencies is None:
        parser.error("order requires --dependencies JSON")
    dependencies = _read_json(args.dependencies)
    return operation_order_candidates(
        job, dependencies={key: tuple(value) for key, value in dependencies.items()},
        clearance_mm=args.clearance_mm,
    )


def _accept(args: argparse.Namespace) -> int:
    manifest = _read_json(args.proposal_directory / "repair_proposals.json")
    summary = manifest["candidates"][args.index]
    candidate_path = args.proposal_directory / f"candidate_{args.index}.json"
    if hashlib.sha256(candidate_path.read_bytes()).hexdigest() != summary["candidate_job_sha256"]:
        raise ValueError("saved proposal input changed")
    candidate = load_job(candidate_path)
    if (summary["candidate_scene_sha256"] != candidate.scene.fingerprint
            or summary["candidate_source_sha256"] != candidate.source.source_sha256):
        raise ValueError("saved proposal input changed")
    result = SimulationService().run(
        candidate.scene, candidate.profile, candidate.geometries,
        candidate.source, candidate.segments, deposit_steps=candidate.deposit_steps,
        input_issues=candidate.asset_issues,
        clearance_mm=float(summary["clearance_mm"]),
    )
    if result.report.outcome != summary["outcome"]:
        raise ValueError("saved proposal outcome changed")
    proposal = RepairProposal(
        summary["proposal_id"], summary["kind"], summary["original_scene_sha256"],
        summary["original_source_sha256"], candidate, result,
        int(summary["first_changed_segment"]), summary["explanation"],
        summary["process_change"], tuple(summary["origin_segment_indices"]),
    )
    return _accept_loaded(args, proposal)


def _accept_loaded(args: argparse.Namespace, proposal: RepairProposal) -> int:
    original = load_job(args.original_job)
    toolpath = GeneratedToolpath.from_json(_read_json(args.toolpath))
    trajectory = MachineAxisTrajectory.from_json(_read_json(args.trajectory))
    nozzle = NozzleProfile.from_json(_read_json(args.nozzle))
    accepted = accept_repair(proposal, original, toolpath, trajectory, nozzle,
                             args.output, retract_length_mm=args.retract_mm)
    print(json.dumps({"revision": str(accepted.directory),
                      "nc_status": accepted.nc_consistency.status,
                      "geometry_outcome": accepted.simulation.report.outcome},
                     ensure_ascii=False))
    return 0 if accepted.nc_consistency.status == "offline_consistent" else 2


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))
