# Motion simulation and bounded correction

This guide covers the offline reference implementation through steps 3–14. A report covers only registered parts with usable collision geometry. The real assembly still lacks measured rigid groups, reference axis positions, and nozzle TCP. A default or visually set TCP keeps the real machine outcome `indeterminate`, even when the checked geometry has no collision.

## Open, check, and locate an event

Open **Motion simulation** from the **Slicing** menu and load `simulation_job.json`. Review each part's link, role, and offset; jog one axis at a time to check its direction. Save changed bindings as a new job and run **Check**. The event list names the pair, segment and NC line. Click an event to seek; the slider, Play/Pause and single step use the same cursor. Changing geometry, bindings, clearance or the path makes the previous report stale. Camera motion and replay speed leave the collision result unchanged.

![Native VTK view and collision event](assets/motion_simulation/ui_en_1280x720_top.png)

The [analytic sample job](assets/motion_simulation/analytic_collision_job.json) has an intentionally colliding tool and fixture. Run it from the repository root so its STL path resolves. It is a UI example, without real machine qualification. **Reopen result** verifies the saved bundle and its file hashes. Cancellation retains the prior report. A missing or modified asset degrades or rejects the check; it is never counted as a safe part.

## No machine assets: illustrative setup

Use **Create illustrative machine** after loading a source job with axis motion. Enter the simplified nozzle, carriage, table and base dimensions; a workpiece STL is optional. The generated job saves its dimensions, source and asset hashes. It is useful for quick model iteration. Its `nominal_unverified` setup and `default_unmeasured` TCP keep the result indeterminate for real machine release.

## Correction candidates

Choose air travel, deposition posture, fixture placement or operation order. **Try correction** compares bounded candidates after a full path check; it does not enlarge the entered process posture tolerance. Air travel searches finite lift and detour templates. Placement is limited to explicit translations, and order candidates respect declared dependencies. Select a candidate and use **Accept and recheck** with the original Toolpath, axis trajectory and nozzle files. The accepted version regenerates Toolpath, IK/time and NC, reads NC back independently, and checks the full motion again. If no candidate works, inspect the reasons or change the setup and run a new check. A successful offline result does not authorize machine execution.

## Range, speed and video bundle

After a check or reopen, choose Full path, Time, Operation, Layer or NC line. The selected interval is continuous from its first to last matching segment. Choose 1×, 8×, 32×, 64×, 165× or Custom speed, then fps and frame size. **Export frames/video** writes PNG frames, `frame_times.csv`, a hash manifest and a current version pointer. MP4 is optional and appears only when FFmpeg is available and encoding succeeds. The current environment has no FFmpeg, so the example reports **MP4 unavailable** while preserving its frames. **Cancel export** leaves the prior bundle; **Reopen video bundle** checks every file hash.

![Range controls and reopened frame bundle](assets/motion_simulation/ui_en_1280x720_export.png)

Frame `k` samples source time `min(end, start + k × speed / fps)`. Both endpoints are included. A fixed fps MP4 displays the final frame for another `1/fps` second, so the container duration is `frame_count/fps`; `frame_times.csv` is the record of path times. If the segments have no qualified timestamps, the manifest says `synthetic_segment_time` and uses one synthetic second per segment. A single export is limited to 100,000 frames.

```powershell
python -m five_axis_slicer.simulation.cli video tmp/my_simulation --output tmp/my_video --range nc_line --from 12 --to 40 --speed 32 --fps 30 --width 1280 --height 720
python -m five_axis_slicer.simulation.cli video-inspect tmp/my_video
```

The HTTP adapter provides `/simulation/video/export`, `/simulation/video/state`, `/simulation/video/cancel` and `/simulation/video/reopen` using the same saved result. Other job and correction commands are in the [Chinese reference guide](motion_simulation_zh.md). The desktop controls were checked at 1280×720, 1600×900 and 1920×1080 in both languages; smaller windows scroll vertically.

## Qualification and limits

The B01–B16 checks use analytic cases and the supported offline NC dialect. Existing tube, emblem, fan and impeller products have path and NC evidence, but their full measured machine bindings are unavailable. The report does not prove controller behavior, machine dynamics, material bead shape or on-machine clearance.
