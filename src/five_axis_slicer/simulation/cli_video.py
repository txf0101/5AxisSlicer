"""CLI commands for reproducible simulation frames and optional MP4."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .persistence import load_result
from .replay_timeline import FramePlan, ReplayTimeline
from .video_export import export_video, load_video_export


def add_video_commands(commands: argparse._SubParsersAction) -> None:
    export = commands.add_parser("video")
    export.add_argument("result", type=Path)
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--range", choices=("all", "time", "operation", "layer", "nc_line"),
                        default="all")
    export.add_argument("--from", dest="first", default="")
    export.add_argument("--to", dest="last", default="")
    export.add_argument("--speed", type=float, default=1.0)
    export.add_argument("--fps", type=int, default=30)
    export.add_argument("--width", type=int, default=1280)
    export.add_argument("--height", type=int, default=720)
    export.add_argument("--ffmpeg", type=Path)
    commands.add_parser("video-inspect").add_argument("output", type=Path)


def export_command(args: argparse.Namespace) -> int:
    result, profile, geometries = load_result(args.result)
    timeline = ReplayTimeline(result)
    selected = timeline.select(args.range, args.first, args.last)
    plan = FramePlan.create(selected, speed=args.speed, fps=args.fps,
                            width=args.width, height=args.height)
    exported = export_video(args.output, result, profile, geometries, plan,
                            ffmpeg=args.ffmpeg)
    print(json.dumps({"directory": str(exported.directory),
                      "video_status": exported.video_status,
                      "frame_count": exported.frame_count,
                      "time_basis": timeline.time_basis}, ensure_ascii=False))
    return 0 if exported.video_status != "failed" else 2


def inspect_command(args: argparse.Namespace) -> int:
    print(json.dumps(load_video_export(args.output).manifest, ensure_ascii=False))
    return 0
