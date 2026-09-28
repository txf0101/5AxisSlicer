"""Versioned PNG sequence and optional MP4 from a saved simulation result."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ..manufacturing.machine import MachineProfile
from .geometry import CollisionGeometry
from .replay_render import SceneFrameRenderer
from .replay_timeline import FramePlan, ReplayTimeline
from .service import SimulationResult, input_key


@dataclass(frozen=True, slots=True)
class VideoExportResult:
    directory: Path
    frame_count: int
    video_status: str
    manifest: dict[str, object]


def export_video(
    root: str | Path, result: SimulationResult, profile: MachineProfile,
    geometries: Mapping[str, CollisionGeometry], plan: FramePlan, *,
    ffmpeg: str | Path | None = None,
    cancelled: Callable[[], bool] | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> VideoExportResult:
    """Publish an export only after all requested frames have been written."""

    timeline = ReplayTimeline(result)
    if not timeline.start_s <= plan.selected.start_s <= plan.selected.end_s <= timeline.end_s:
        raise ValueError("frame plan does not match the result time range")
    destination = Path(root)
    destination.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".video_", dir=destination))
    frames = temporary / "frames"
    frames.mkdir()
    try:
        file_hashes = _render_frames(frames, result, profile, geometries, timeline,
                                     plan, cancelled, progress)
        encoder = _find_ffmpeg(ffmpeg)
        status, detail = _encode_mp4(encoder, temporary, plan, cancelled)
        _check_cancel(cancelled)
        if (temporary / "simulation.mp4").exists():
            file_hashes["simulation.mp4"] = _sha(temporary / "simulation.mp4")
        file_hashes["frame_times.csv"] = _sha(temporary / "frame_times.csv")
        manifest = _manifest(result, profile, geometries, timeline, plan,
                             file_hashes, status, detail, encoder)
        (temporary / "video_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        _check_cancel(cancelled)
        package_id = hashlib.sha256(_canonical(manifest)).hexdigest()[:20]
        published = destination / f"export_{package_id}"
        if published.exists():
            _verify_package(published)
            _remove_temporary(temporary)
        else:
            temporary.rename(published)
        pointer = destination / f".current_export_{os.getpid()}.json"
        pointer.write_text(json.dumps({"export": published.name}) + "\n", encoding="utf-8")
        os.replace(pointer, destination / "current_export.json")
        return VideoExportResult(published, plan.count, status, manifest)
    except Exception:
        _remove_temporary(temporary)
        raise


def load_video_export(root: str | Path) -> VideoExportResult:
    directory = Path(root)
    pointer = json.loads((directory / "current_export.json").read_text(encoding="utf-8"))
    name = pointer["export"]
    if not isinstance(name, str) or not name.startswith("export_") or Path(name).name != name:
        raise ValueError("invalid video export pointer")
    package = directory / name
    manifest = _verify_package(package)
    return VideoExportResult(package, int(str(manifest["frame_count"])),
                             str(manifest["video_status"]), manifest)


def _render_frames(frames: Path, result: SimulationResult, profile: MachineProfile,
                   geometries: Mapping[str, CollisionGeometry], timeline: ReplayTimeline,
                   plan: FramePlan, cancelled: Callable[[], bool] | None,
                   progress: Callable[[int, int], None] | None) -> dict[str, str]:
    renderer = SceneFrameRenderer(result, profile, geometries, plan.width, plan.height)
    hashes: dict[str, str] = {}
    try:
        with (frames.parent / "frame_times.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(("frame", "source_time_s", "display_time_s", "segment_position",
                             "file", "sha256"))
            for index in range(plan.count):
                _check_cancel(cancelled)
                sample = plan.sample(index, timeline)
                name = f"frame_{index:06d}.png"
                path = frames / name
                renderer.render_position(sample.position, sample.source_time_s)
                renderer.write_png(path)
                digest = _sha(path)
                hashes[f"frames/{name}"] = digest
                writer.writerow((index, f"{sample.source_time_s:.12g}",
                                 f"{sample.display_time_s:.12g}",
                                 f"{sample.position:.12g}", name, digest))
                if progress is not None:
                    progress(index + 1, plan.count)
    finally:
        renderer.window.Finalize()
    return hashes


def _find_ffmpeg(requested: str | Path | None) -> str | None:
    executable = str(requested) if requested is not None else shutil.which("ffmpeg")
    if executable is None:
        return None
    try:
        check = subprocess.run([executable, "-version"], capture_output=True,
                               timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return executable if check.returncode == 0 else None


def _encode_mp4(encoder: str | None, temporary: Path, plan: FramePlan,
                cancelled: Callable[[], bool] | None) -> tuple[str, str]:
    if encoder is None:
        return "unavailable", "FFmpeg executable was not found; PNG frames are complete"
    output = temporary / "simulation.tmp.mp4"
    command = [encoder, "-hide_banner", "-loglevel", "error", "-y",
               "-framerate", str(plan.fps), "-i", str(temporary / "frames" / "frame_%06d.png"),
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
               "-f", "mp4", str(output)]
    try:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.PIPE)
        while process.poll() is None:
            if cancelled is not None and cancelled():
                process.kill()
                process.communicate()
                raise InterruptedError("video export cancelled")
            time.sleep(0.1)
        _, error = process.communicate()
        if process.returncode != 0 or not output.exists() or output.stat().st_size == 0:
            return "failed", error.decode("utf-8", errors="replace")[-600:]
        os.replace(output, temporary / "simulation.mp4")
        return "encoded", ""
    except OSError as exc:
        return "failed", str(exc)
    finally:
        if output.exists():
            output.unlink()


def _manifest(result: SimulationResult, profile: MachineProfile,
              geometries: Mapping[str, CollisionGeometry], timeline: ReplayTimeline,
              plan: FramePlan, hashes: dict[str, str], status: str,
              detail: str, encoder: str | None) -> dict[str, object]:
    return {
        "schema_version": 1,
        "scene_sha256": result.scene.fingerprint,
        "source_sha256": result.source.source_sha256,
        "input_key": input_key(result.scene, profile, result.source, result.segments,
                               geometries=geometries, deposit_steps=result.deposit_steps,
                               clearance_mm=result.report.tolerance_mm or 0.0),
        "report_outcome": result.report.outcome,
        "time_basis": timeline.time_basis,
        "range": {"kind": plan.selected.kind, "first": plan.selected.first,
                  "last": plan.selected.last, "start_s": plan.selected.start_s,
                  "end_s": plan.selected.end_s},
        "speed": plan.speed, "fps": plan.fps, "width": plan.width,
        "height": plan.height, "frame_count": plan.count,
        "last_frame_source_time_s": plan.selected.end_s,
        "container_duration_s": plan.count / plan.fps,
        "last_frame_display_duration_s": 1 / plan.fps,
        "video_status": status, "video_detail": detail,
        "encoder": encoder, "machine_qualification": result.scene.setup_basis,
        "tcp_qualification": result.scene.tcp_basis,
        "files": hashes,
    }


def _verify_package(package: Path) -> dict[str, object]:
    manifest = json.loads((package / "video_manifest.json").read_text(encoding="utf-8"))
    if package.name != "export_" + hashlib.sha256(_canonical(manifest)).hexdigest()[:20]:
        raise ValueError("video export manifest changed")
    for relative, expected in manifest["files"].items():
        target = package / relative
        if not target.resolve().is_relative_to(package.resolve()) or _sha(target) != expected:
            raise ValueError(f"video export file changed: {relative}")
    return manifest


def _check_cancel(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise InterruptedError("video export cancelled")


def _remove_temporary(directory: Path) -> None:
    if not directory.exists():
        return
    frames = directory / "frames"
    if frames.is_dir():
        for path in frames.iterdir():
            if path.is_file():
                path.unlink()
        frames.rmdir()
    for path in directory.iterdir():
        if path.is_file():
            path.unlink()
    directory.rmdir()


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
