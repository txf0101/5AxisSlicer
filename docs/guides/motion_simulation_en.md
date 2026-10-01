# Motion simulation and bounded correction

This guide covers the offline reference implementation through steps 3–14. A report covers only registered parts with usable collision geometry. The real assembly still lacks measured rigid groups, reference axis positions, and nozzle TCP. A default or visually set TCP keeps the real machine outcome `indeterminate`, even when the checked geometry has no collision.

## Open, check, and locate an event

After **Generate** in the Tube workbench, click **Motion Simulation (Illustrative)** below the path preview controls. The current operation's axis trajectory, tool length, and deposition dimensions are passed to a nominal nozzle, carriage, table, and base. The illustrative TCP is placed at the recorded distance below the tool mount. The page opens and starts the check automatically. **Back to Tube slicing** returns to the operation. Regenerate the path after changing operation or setup inputs.

For long paths, this shortcut checks up to 256 segments in windows spread from the beginning through the end. The page states the selected count and fraction. Other moves and material deposited between windows remain unchecked. “Selected segment coverage” in the report applies only to that sample. The job and result are saved under the system temporary directory's `5AxisSclicer/simulation_sessions/` folder; save a copy if you need to keep them. Nominal geometry, unmeasured TCP, and omitted motion remain qualification gaps, so an `indeterminate` report cannot release the real machine.

Open **Machine Motion Simulation** from the **Tools** menu and load `simulation_job.json`. Review each part's link, role, and offset; jog one axis at a time to check its direction. Save changed bindings as a new job and run **Check**. The event list names the pair, segment and NC line. Click an event to seek; the slider, Play/Pause and single step use the same cursor. Changing geometry, bindings, clearance or the path makes the previous report stale. Camera motion and replay speed leave the collision result unchanged.

![Native VTK view and collision event](assets/motion_simulation/ui_en_1280x720_top.png)

The [analytic sample job](assets/motion_simulation/analytic_collision_job.json) has an intentionally colliding tool and fixture. Run it from the repository root so its STL path resolves. It is a UI example, without real machine qualification. **Reopen result** verifies the saved bundle and its file hashes. Cancellation retains the prior report. A missing or modified asset degrades or rejects the check; it is never counted as a safe part.

## No machine assets: illustrative setup

Use **Create illustrative machine** after loading a source job with axis motion. Enter the simplified nozzle, carriage, table and base dimensions; a workpiece STL is optional. The generated job saves its dimensions, source and asset hashes. It is useful for quick model iteration. A standalone illustrative job puts the default TCP at the tool link origin; the Tube shortcut uses the recorded tool length. Neither TCP is measured. The `nominal_unverified` setup and `default_unmeasured` TCP keep the result indeterminate for real machine release.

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

## Process contact correction (2026-09-29)

New illustrative jobs distinguish nominal nozzle end-face tangency during extrusion and report its interval count separately. Side/upper-body penetration and coplanar travel remain checked. Approach/departure tangency is permitted only at one endpoint with a whole-interval non-penetration proof. Rotary intervals and unproven tangency retain the ordinary checks. Bead approximation remains an explicit qualification gap. Tube bead thickness follows the nozzle axis, consistent with the TCP half-height offset.

Existing jobs and results are preserved. Recreate the illustrative job from the current slicing result to use the updated model and policy; reopening an old result displays its historical conclusion. Neither the policy nor the default nozzle supplies measured machine calibration.

### Counts and validation scope

**Refined review (SIM09H):** All 564 flagged descending segments retain a positive solid intersection at their landing endpoint under the project's nominal nozzle and variable rounded bead model. Review landing positions and seam order; increasing the intermediate lift does not remove endpoint contact. Extrusion alarms also include geometry-model differences. Full-segment refinement of 24 selected object pairs found seven separated, 16 colliding, and one indeterminate. This diagnosis does not replace the full report below, and a clear static sample does not establish interval clearance. See the [refined review and action list](../reviews/2026-09-29_simulation_refined_geometry_review.md).

The end-face process contact count represents pair intervals satisfying the allowance policy, not distinct physical contacts or hard collisions. Read collision events, unresolved material intervals, and allowed contact intervals separately. Zero collision events with unresolved items still means an indeterminate result.

SIM09F passed 83 automated regression tests and checks of 321 reference segments. SIM09G then recomputed all 91,516 segments with complete deposition history on 2026-09-29: 17,214 collision events across 5,396 path segments, 1,282,081 allowed end-face process contact intervals, and 9,383,092 unresolved material intervals. The old report's 485,803 collision events no longer describe the current result. The outcome remains **Review / Collision found**, with illustrative nozzle geometry, approximate beads, and unmeasured TCP limitations.

Real desktop clicks verified regeneration, the illustrative simulation shortcut, return to Tube, event seeking, play/pause/stepping, check cancellation, reopening the full result, and Chinese/English switching. A stale replay position after changing jobs was fixed; 15 relevant regression tests passed. The full result reaches segment 91,515 (zero-based), with 86,718 deposited material elements. See the [SIM09G review](../reviews/2026-09-29_simulation_full_gui_review.md) for current screenshots and evidence. The older screenshots and three window-size checks above are not new size-validation evidence.

To use the new policy, regenerate a valid path for the current Tube operation, click **Motion Simulation (Illustrative)**, wait for the new check, and review collisions, process contact, and unresolved counts. Reopening an old result does not recompute it or update its historical conclusion.

The September 29 shortcut created a 256/91,516-segment (0.28%) quick job; its seven collision events do not represent the full path. The current September 30 shortcut creates every original segment and checks the complete deposition history through the shared service. The page displays completed segments and the full denominator, and supports cancellation. Progress and cancellation were exercised on the native page with the 91,516-segment job. The page now uses up to four processes for jobs with at least 2,000 segments. Each chunk restores all prior material; inputs with native CAD handles retain serial checking. Desktop clicks verified four worker processes, segment progress and cancellation recovery; the full result remains pending.

Completed chunks are stored under `simulation_checkpoints` beside the job. Identical inputs, code, dependencies, partitions and checking parameters can reuse them; unfinished chunks are checked again. Failed cache verification raises an error, and cancellation does not publish a partial result. The CLI accepts `--workers`, `--chunks` and `--checkpoints`. Regression checks compare serial and parallel results for historical collisions across chunks, merging boundaries, cancellation and resume. A full report requires every chunk to finish.

The old full report remains at `docs/reviews/evidence/2026-09-29_sim_full_gui/full/simulation_results` and can be read with **Reopen result**. It uses old geometry and does not qualify the current path. Full recomputation and final acceptance with new geometry remain in progress. Interpret coverage together with the original segment count and qualification gaps. Events split at motion-type and layer boundaries to distinguish descent from extrusion.

## Selected nozzle and deposited geometry (2026-09-30, work in progress)

New Tube jobs use the complete R-Z outer profile of the selected Setup nozzle. Rounded beads retain both endpoint widths, layer thicknesses and thickness directions, while fitting the commanded material volume. Partial replay clips the same parent geometry. Existing jobs keep their saved geometry version; rebuild the job to use this correction.

Mesh screening still uses a solid outer proxy. Jobs with a saved selected profile now use OCCT nominal solids near historical material: the nozzle is revolved from R-Z and cut by a straight orifice, and constant-normal beads use volume-preserving rounded lofts. Measured internal geometry and profile provenance remain qualification gaps. Changing-normal rounded solids now use fixed parameter correspondence, with topology, self-intersection and nominal mass checks for the mother and its cuts. Complete product material and actual rotary curves still require verification.

A positive intersection above `1e-9 mm³` records a collision witness. Tangency and smaller intersections remain indeterminate. A positive witness may stop that pair early; its parameter point does not describe the whole penetration interval. A separated result still requires complete interval coverage. The fixed 24 pairs now yield 16 collisions, seven separated intervals and one indeterminate pair. Full acceptance of all four model families remains unfinished; historical full reports do not qualify new geometry or revised paths.

## Complete Freeform NC jobs (development API)

`simulation.freeform_bridge.job_from_freeform_nc` accepts the generated path, complete axis trajectory, saved machine/nozzle/controller, NC text and destination. Supply the same thermal parameters for a thermal program and the same `T_workpiece_from_build` for placement. Strict Own AC readback precedes decoding every spatial G1, including tool-change routes outside POINT commands. Save the returned job with `simulation.job_io.save_job`, then check it through the existing CLI or simulation page. There is no Freeform one-click button for this API yet.

Material volume follows the actual relative E commands. Layer thickness follows the physical nozzle axis from machine FK, with the bead center half a layer below TCP. CAD surface normals do not directly define thickness. This nominal material model still needs product coverage validation. Initial axes before the first command, station extrusion, actuator macros and complete product geometry retain qualification gaps. Complete spatial command coverage does not establish collision or machine acceptance.

Earlier straight-bead Freeform jobs use `rounded_ruled_v3`: NC material volume is fitted to the nominal rounded mother solid. Substeps and partial replay use analytic cuts of that same mother. The mesh is a screening proxy with an error bound. Solid refinement uses adaptive mass integration; invalid or self-intersecting mothers remain indeterminate. Existing `rounded_ruled_v2` jobs keep their saved version and must be rebuilt to use the new model.

The Freeform development API now defaults to `rounded_curve_v4`. It retains each original NC command’s endpoint joints and tool length, reconstructs the curve through FK under the joint interpolation assumption, and adaptively subdivides the complete bead width when material is born. The default geometry bound is 0.001 mm; commanded material is distributed uniformly in the command parameter. Exhausted cell budgets and unresolved geometry remain indeterminate. Existing straight-bead jobs retain `rotary_deposition_centerline_chord_unqualified` and must be rebuilt. Explicitly setting `curved_material=False` in the development API also retains that limitation.

Curve bounds and complete material construction do not establish coverage, support or full collision acceptance. Controller interpolation, the relation between extrusion and joint parameter, and initial axes still require qualification. Final acceptance of all four model families remains open.


## Preparing a long replay seek (2026-10-01)

When a seek requires material history that has not been built, the page shows its preparation progress and keeps the previous complete view. The selected position appears when preparation finishes. Use **Cancel seek** to return to the previous position. A later seek reuses the prepared cache. Playback pauses during preparation.

Preparation includes every original material command before the selected position. Its progress is separate from collision verification. Complete curved commands and fractional positions prepare material data in the background, then stage meshes in batches on the GUI thread. Seeking can be cancelled or another job loaded; the displayed material stays at the previous position until preparation finishes, including after cancellation. During playback, material preparation retains the current frame, then playback resumes from the committed position and stops at the selected range end. Cancelling a seek keeps playback paused. Final large mesh assembly can still take time. Paths, NC and saved collision reports remain unchanged; video frames continue to contain complete chronological material.


## Tube wedge layers and complete bead width (2026-10-01, work in progress)

The current Tube case’s complete boundary audit found that a rounded bead can extend beyond its region boundary even when center-column endpoints lie on that boundary. Endpoint and thickness-range checks do not establish complete width, material coverage or support. A nozzle lift or pose change alone does not guarantee a repair: uniform height changes affect material volume, and orientation changes affect the bottom interface. Revised paths, extrusion, axis trajectories and complete material history must be checked again. Final collision acceptance of this case remains open.


An actual-tangent indexing candidate is under validation. It shares layer boundaries along the tube centerline, covers both exact ends, and reuses bead flow and connection actions. The default slicer has not switched. Complete axis motion, chronological collision and NC checks are required before integration. Nominal interlayer gaps of single-digit micrometres are recorded as process uncertainty for subsequent flow calibration or measurement; nozzle solid-collision criteria are unchanged.


Candidate correction: the Tube v2 inspection job omitted the half-height conversion from bead centres to nozzle TCPs. Its trajectory, NC and collision input are invalid; centre geometry and layer plans remain valid. v3_tcp uses the formal conversion, checks actual working-end positions and repeats NC readback; full collision verification is pending. A logo bottom-point gap must be assessed together with the complete bead width and previously printed substrate, rather than used alone to infer an unsupported bead or uniform thickening.


## Opening large complete jobs

Jobs are read item by item to reduce temporary loading memory while retaining every motion, material command and source location. Axis trajectories and deposited history still require memory; additional workers increase memory use. A successful open confirms loaded input. Collision status requires the complete check report. Malformed files or mismatched material counts are rejected.

Large jobs are written item by item to a temporary file in the destination directory, then replace the target after successful serialization. A serialization failure preserves the original job and removes this attempt’s temporary file. Power-loss durability is outside this verification.


On Windows, a bundle-directory rename denied by access or sharing conflicts is attempted up to four times, with at most 0.35 seconds of total retry delay. Persistent failure remains a save error and preserves the previous current result. This only retries directory renaming; it does not alter permissions or copy an incomplete bundle.


### Full collision-check runtime

Material checks include nozzle contact, solid containment and motion-interval validation against earlier beads. A diagnostic over actual pipe segments 39000 through 39011 retained all preceding material. Caching the immutable bead section fit reduced this profiled 12-segment interval from 5.234 to 3.281 seconds, with identical events, unknowns, check counts and material counts. This local comparison does not establish a whole-job speedup.


Fixed mesh and three containment-ray parameters are precomputed and reused, retaining at most 128 mesh datasets. Query positions, poses and ray votes remain dynamic. The same 12 pipe segments measured 2.938 versus 2.218 seconds with identical state. All 16,514 thin-wall, hole and near-edge point classifications matched, including 679 unknowns. These local results do not establish whole-job runtime or final acceptance.


Each fixed collision geometry computes its radius bound once at construction using the original formula and stores one scalar. A 12-segment pipe comparison with the complete earlier deposition history measured 2.891 versus 2.484 seconds with identical check-state SHA; 43 related regressions passed. Other full jobs ran concurrently, so this local measurement does not establish whole-job speedup.


Bead subsegment meshes batch the same parameter clipping while preserving face order, vertex merging and cap reduction order, with no extra retained mesh cache. Four original fan segments (750–753), retaining all earlier deposits, measured 4.328 versus 3.844 seconds with identical state SHA. All 576 coordinate-byte and face-index comparisons matched the previous implementation; 34 related regressions passed. This does not establish whole-job speed or acceptance. An exact mesh-cache candidate had 453 misses and zero hits in the real interval and was withdrawn.


Nominal bead contact within its curve geometry error can retain larger unresolved intervals using material support height and conservative motion bounds. Such intervals remain indeterminate and do not count as safe or allowed contact. The tool normal must stay fixed; positive clearance requests keep ordinary checking. Fixed material orientation uses projected translation; one fixed rotary axis uses projected velocity and a second derivative bound, while other material motion keeps the original displacement bound. Deep intrusion and intermediate rotary collisions remain detectable. Original fan segment 26654, retaining every earlier deposit, measured 195.435 versus 6.213 seconds with identical events, unresolved pair set, material geometry and boundaries; unresolved interval count changed from 2067 to 3. This local measurement does not establish whole-case or real-machine acceptance.


Each parallel worker now reuses fully formed material history within its frozen job and receives partitions in path order. An earlier partition removes future beads and rebuilds the spatial index; cancellation, exceptions and initialization of another job discard the cache. Reports, events and check counts remain separate for each partition. Three prefixes (26654/26658/26662) from the original complete fan job measured 76.754 seconds with repeated reconstruction versus 25.267 seconds with reuse; the last two increments took 0.098/0.087 seconds. Every bead payload, spatial index, link set and collision margin matched. This measures history preparation only; complete collision runtime and acceptance require separate evidence.
