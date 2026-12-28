<h1 align="center">5AxisSlicer V3.1</h1>

<p align="center"><strong>Native-STEP 5-Axis Additive Manufacturing Slicer &amp; Motion Simulation Workbench</strong></p>

<p align="center">
  <strong>English</strong> &nbsp;·&nbsp; <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Version-V3.1-1C7383?style=flat-square" alt="Version V3.1">
  <img src="https://img.shields.io/badge/Python-3.10%20--%203.12-3776AB?style=flat-square" alt="Python 3.10-3.12">
  <img src="https://img.shields.io/badge/UI-PyQt5%20%7C%20OpenGL%20%7C%20VTK-0F8B6C?style=flat-square" alt="PyQt5 OpenGL VTK">
  <img src="https://img.shields.io/badge/Languages-10%20Locales-4E555E?style=flat-square" alt="10 Languages">
  <img src="https://img.shields.io/badge/License-Non--Commercial-C84B31?style=flat-square" alt="Non-Commercial License">
</p>

---

## 👋 Overview

**5AxisSlicer** is a desktop 5-axis slicing workbench built for polymer/resin 5-axis additive manufacturing. Unlike mesh-only slicers that approximate curved surfaces with triangles, 5AxisSlicer operates directly on native **CAD B-Rep solids (`.STEP` / `.STP`)** to preserve exact surface normals and topology—enabling support-free printing of curved tubes, blisks, twisted fan blades, freeform shells, and rotary mandrels—while also supporting quick slicing of `.STL` / `.OBJ` / `.3MF` meshes.

- **5-Step Guided Workflow** &nbsp;Industrial startup splash card and linear top stepper (`1. Import Model` → `2. Hardware` → `3. Coordinates` → `4. Slicing` → `5. Simulation & Export`) with one-click geometry auto-detection—no manual JSON editing required.
- **Multi-Architecture & Multi-Firmware Post-Processing (Zero Re-Slicing)** &nbsp;Built-in parametric 3D CAD rigs (`CoreXY + AC Trunnion`, `i3 Gantry + AC Trunnion`, `B-Tilting Head + C-Table`, `Own AC FDM`, `6-Axis AM Robotic Arm`, plus custom multi-part STEP/STL machine import), parametric travel/turntable/nozzle/rotary-limit sizing with plausibility checks, and instant dialect output for **Klipper 5-Axis**, **RepRapFirmware (Duet) 5-Axis**, **Marlin 2.1+ 5-Axis**, **Own-AC Reference**, and **Robot 6-Axis AM**.
- **PrusaSlicer-Grade 60 FPS 3D Volumetric Preview & Section Cut** &nbsp;GPU-instanced 3D bead rendering handles 2M+ segments smoothly without point-cloud degradation, paired with a floating per-feature time/filament HUD, 5-axis sparse infill (`Grid`, `Gyroid`, `Triangles`, `Concentric`, `Lines`), and `Z-Plane` / `Cylindrical` / `Spherical` section cuts.
- **Full-Machine Collision Simulation & Closed-Loop Limit Recovery** &nbsp;Vectorized attitude singularity, nozzle/IPW/machine collision, and heated-bed cable-twist / 6R reach & wrist-singularity checking, root-cause diagnosis & adjustment prescription cards, plus one-click `C`-axis zero-offset shift, rotary-jump subdivision, safe lift & smooth `C` unwind, TCP-preserving `A/B` tilt clamping, and pre-export risk interception.
- **Interactive Animated Parameter Glossary** &nbsp;Hover any key parameter label for concise explanations paired with 16 animated GIFs localized across all 10 UI languages.

---

## 🆕 What's New in V3.1

- **6-Axis AM Robotic Arm (`robotic_arm_6axis`) & `robot_6axis_am` Post-Processor** &nbsp;Built-in 8-link PBR 3D articulated industrial robot arm with a stationary heated PEI pedestal, closed-form Pieper spherical-wrist 6R inverse/forward kinematics across all 5 workbenches, `$BASE` / `$TOOL` + Cartesian TCP/RPY (`X Y Z A B C`) + `; JOINTS_DEG J1..J6` NC output and readback, live Step 2 Tilt/Azimuth pose preview, and Step 5 reach, `J1..J6` joint-limit, and `J5` wrist-singularity verification.
- **Actionable Step 5 Root-Cause Diagnosis & Adjustment Prescriptions** &nbsp;Groups raw issue entries by root cause (deposited-layer interference, table/chuck collision, pole/wrist singularity, cable twist / reach limits) into prescription cards with concrete guidance across **Print Process (Step 4)**, **Hardware (Step 2)**, **Placement (Step 3)**, and **CAD Geometry**, complete with category filter buttons, one-click Step 2/3/4 jump buttons, and one-click rotary-jump subdivision repair.
- **Rebuilt Zero-Clipping `B-Tilting Head + C-Table` Rig & 5×5 Matrix Verification** &nbsp;Re-engineered 3D gantry geometry with a raised X-bridge clearing Y-rails, dedicated vertical Z-axis dual-rail/ballscrew guide column with sliding Z-ram, continuous C-table kinematics without zero-tilt phase jumps, and end-to-end slicing, IK/FK, G-code readback, and simulation verified across all **5 built-in machine architectures × 5 workbenches (25/25 combinations)**.
- **Serpentine Multi-Blade Path Ordering & Accurate Nozzle-Cone Collision Engine** &nbsp;Boustrophedon multi-blade traversal eliminating monotonic `±360°` C-axis windup jumps, single-bead medial centerline fallback for thin blade trailing edges, and corrected downward nozzle-cone + heater-block C++17 IPW collision geometry with travel/layer-preserving segment sampling.
- **Accessibility-Cone Collision Avoidance, Session Persistence & Self-Configuring Import** &nbsp;Automatic accessibility-cone + incremental IPW/pedestal orientation optimization for both `robotic_arm_6axis` and `head_table_bc` rigs, JSON-backed auto-memory for last-used hardware selections and process craft presets across restarts, and background-threaded G-code import that reconstructs multi-architecture workpiece coordinates and auto-configures machine, nozzle, and firmware from file headers.

---

## ✨ 3D Volumetric Slicing & Internal Inspection

<p align="center">
  <img src="docs/guides/assets/readme_v3/freeform_slicing_bead_preview.jpg" width="100%" alt="5AxisSlicer V3.1 Step 4 Freeform 3D volumetric bead preview with floating Slicing Result HUD and Section Cut control">
</p>

- **Smooth 2M+ Segment Bead Preview**: Monolithic hub + 3 twisted fan blades (`2,118,482` segments, `38.00 m · 113.34 g`, est. `7h31m`) rendered in real-time **Bead width** mode via GPU instancing without stalling orbit or zoom.
- **Floating Slicing Result HUD**: Switch color schemes (`Line Type`, `Speed`, `Layer Height`) and toggle individual feature roles (`External perimeter`, `Perimeter`, `Internal infill`, `Solid infill`, `Top solid infill`, `Travel`, `Seam`) with exact time, percentage, and filament breakdown.
- **Multi-Mode Section Cut**: Slice the rendered toolpath interactively along a **Z-Plane (default)**, **Cylindrical**, or **Spherical** cut surface to inspect internal sparse infill, walls, and core-to-blade transitions before exporting.

---

## 🛡️ 5-Axis Attitude, Collision & Limit Simulation

<p align="center">
  <img src="docs/guides/assets/readme_v3/step5_machine_collision_simulation.jpg" width="100%" alt="5AxisSlicer V3.1 Step 5 CoreXY + AC full-machine collision and singularity simulation view with detected issues and playback scrubber">
</p>

- **Live Full-Machine Verification**: Evaluates `2,157,836` steps directly on the active parametric 3D rig (here `CoreXY + AC · Klipper 5-Axis`) in **12.57 s**, seamlessly handed off from Step 4 or loaded from external `.gcode` + `.step` files.
- **Actionable Diagnostics, Prescriptions & Replay**: Real-time **Attitude & Collision Check** reports **Singularities**, **Collisions** (nozzle/cone vs. deposited IPW & table), and **Axis Limits** (including heated-bed cable twist vs. slip-ring, plus 6R arm reach/`J1..J6` limits/`J5` wrist singularities). Root-cause prescription cards translate detected clusters into Step 2/3/4/CAD adjustments with category filters and jump links. Click any entry in **Detected Issues** to jump the 3D machine and nozzle straight to that pose (e.g., `A -90.0° C 136.6° | L655 · Perimeter`), and replay progressive deposition at `1×–100×`.
- **Closed-Loop Limit Repair & Export Guardrail**: When rotary limits or sudden angular jumps are detected, Step 5 offers one-click **C-axis zero-offset shift**, **rotary-jump subdivision**, **travel-first / mid-extrusion safe lift & smooth 20°-step C unwind**, and **TCP-preserving A/B tilt clamping** (recomputing machine `XYZ` in `Own-AC` / `head_table_bc` G-code). Both Step 4 and Step 5 intercept unresolved risks before export and prioritize the repaired toolpath.

### 🤖 6-Axis Robotic Arm Simulation, Accessibility-Cone Avoidance & Wrist Singularity Diagnostics

<p align="center">
  <img src="docs/guides/assets/readme_v3/step5_robot6axis_simulation.jpg" width="100%" alt="5AxisSlicer V3.1 Step 5 6-axis robotic arm simulation of a twisted blisk impeller showing 0 collisions, 0 limits, 247 J5 wrist singularity warnings, and Win2000 diagnostic prescription card">
</p>

- **Real-Time 6R Verification**: Freeform twisted blisk impeller (`379,725` steps, `354,979` segments, `11.14 m · 33.21 g`, est. `2h40m`) evaluated directly on `robotic_arm_6axis · LinuxCNC / ROS2` in **7.15 s** with full ZYX RPY wrist visualization and `1×–100×` progressive deposition replay.
- **0 Collisions & 0 Limit Violations**: Accessibility-cone + incremental IPW/pedestal orientation optimization tilts the 6R wrist (and `head_table_bc` tilting head) clear of both the stationary heated pedestal and previously deposited geometry during toolpath generation.
- **Wrist Singularity (`J5 ≈ 0°`) Diagnostics & Closed-Loop Prescriptions**: Detects `247` wrist-singularity events (`L81–L191`) with per-step `J5` and `ΔJ4+ΔJ6` readouts, clickable 3D pose inspection, Win2000-styled root-cause prescription cards with one-click Step 2/3/4 jump actions, and linear-time one-click **Auto Subdivide Rotary Jumps**.

---

## 🧩 Five-Axis Workbenches

<p align="center">
  <img src="example/benchmarks/benchmarks_preview.png" width="100%" alt="5AxisSlicer V3.1 Benchmark Models Preview">
</p>

| Workbench | Best For | Auto-Detection & Core Capabilities | Benchmark Model |
| :--- | :--- | :--- | :--- |
| **Tube** | Curved pipes, manifolds, flanged ducts | Auto-detects tube solid, base flange, and circular ports; Buildup, Indexed Thin-Wall, Continuous Spiral, plus shell & sparse infill | `(a) 01_sbend_spatial_tube.step` |
| **Freeform** | Blisks, impellers, fans, freeform shells | One-click Hub + Blades detection; monolithic radial growth, surface conformal, solid/sparse infill | `(b) 02_twisted_blisk_impeller.step` |
| **Curve** | Spatial ribs, conductive traces, guide curves | Auto-detects connected guide edge chains and adjacent support faces for 5-axis normal-driven deposition | `(c) 03_singularity_saddle_dome.step` |
| **Rotary** | Helical mandrels, cones, auger-like parts | Auto-detects mandrel body, rotary axis, and features; helical, thin-wall, wrap-around, and sparse infill | `(d) 04_helical_rotary_mandrel.step` |
| **Planar** | Structural parts, indexed steps, brackets | Auto-detects solids and build planes; Zigzag, Offset, Thin Wall, Spiral, Support, and full infill/shell controls | `(e) 05_indexed_overhang_bracket.step` |

---

## 🔧 Machine Architectures & Firmware Dialects

Hardware kinematics and controller dialects are decoupled from geometry slicing—switch machines or firmware post-processors in **Step 2** without re-slicing.

| Layer | Supported Options | Key Capabilities |
| :--- | :--- | :--- |
| **Machine Architecture** | `Own AC FDM`, `CoreXY + AC Trunnion`, `i3 Gantry + AC Trunnion`, `B-Tilting Head + C-Table`, `6-Axis AM Robotic Arm (6R + Fixed Pedestal)`, Custom multi-part `.STEP`/`.STL` | Parametric travel envelope, turntable diameter, nozzle stick-out, `A/B/C` & `J1..J6` joint limits (cable-limited vs. slip-ring), and hardware plausibility warnings |
| **Firmware Dialect** | `Klipper 5-Axis`, `RepRapFirmware (Duet) 5-Axis`, `Marlin 2.1+ 5-Axis`, `Own-AC Reference`, `Robot 6-Axis AM` | Pressure/Linear Advance (`SET_PRESSURE_ADVANCE`, `M572`, `M900`), fan scaling (`S0–255` / `S0–1`), rotary axis letters, `$BASE`/`$TOOL` + `; JOINTS_DEG`, relative/absolute extrusion, and strict offline readback |

---

## 🚀 Quick Start

### 1. Install (Python 3.10 – 3.12, Windows recommended)

```bash
git clone https://github.com/txf0101/5AxisSlicer.git
cd 5AxisSlicer
python -m venv .venv
.venv\Scripts\activate
python -m pip install -e .
```

### 2. Launch

```bash
python run_app.py
```

On Windows, you can also launch silently via `start_slicer.vbs` (no console window) or double-click `start_slicer.bat`. Both display the V3.1 startup splash card while loading.

### 3. Slice & Verify in 5 Steps

1. **Import Model**: Click **Import STEP Solid Model** (`.step` / `.stp`) or try a built-in sample (also supports quick-slicing `.stl` / `.obj` / `.3mf` meshes).
2. **Hardware**: Pick your machine architecture (`CoreXY + AC`, `i3 + AC`, `B-Head + C-Table`, `Own AC FDM`, `6-Axis AM Robotic Arm`, or custom rig), nozzle, rotary/joint limits, filament, and firmware dialect.
3. **Coordinates**: Keep the CAD origin (recommended) or center on the bounding-box bottom; adjust table placement if needed.
4. **Slicing**: Pick the recommended workbench, click **⚡ Auto-Detect** under `① Geometry`, tune layer height, shells, sparse infill, speed, and cooling under `② Print Process`, and click **▶ Slice Now**.
5. **Simulation & Export**: Inspect volumetric beads and internal section cuts, jump into Step 5 to check singularities, collisions, and rotary limits (apply closed-loop repair if flagged), then click **↓ Export G-code...**.

---

## 🌍 Multi-Language Support (10 Locales)

5AxisSlicer defaults to **English** on first launch, automatically remembers and restores your last selected language on subsequent launches, and supports live switching across all UI views, tooltips, and animated glossary cards via the top toolbar **Language dropdown** or `Tools → Language`:

`English` · `简体中文` · `繁體中文` · `Français` · `Deutsch` · `日本語` · `한국어` · `Русский` · `Español` · `Português`

---

## 📂 Built-in Parametric Benchmark Models

Five lightweight native `.step` test parts are included in [`example/benchmarks/`](example/benchmarks/) (generated parametrically by [`scripts/generate_benchmark_models.py`](scripts/generate_benchmark_models.py)) to test all 5 workbenches and `A ≈ 0°` pole-singularity behavior out of the box:

- `01_sbend_spatial_tube.step` — Flange base + S-bend hollow tube (Tube Workbench)
- `02_twisted_blisk_impeller.step` — Tapered hub + 6 twisted 3D blades (Freeform Workbench)
- `03_singularity_saddle_dome.step` — Hyperbolic saddle dome sweeping across the `+Z` pole (Curve / Singularity)
- `04_helical_rotary_mandrel.step` — Stepped conical mandrel + helical flight (Rotary Workbench)
- `05_indexed_overhang_bracket.step` — Multi-stepped bracket with overhangs (Planar Workbench)

For detailed guides and file format specifications, see [`docs/guides/`](docs/guides/) and [`ARCHITECTURE.md`](ARCHITECTURE.md).

---

## 📄 License

This project is distributed under the **5AxisSclicer Non-Commercial Source-Available License (v1.0)** — see [`LICENSE`](LICENSE) for full terms:

- Permitted **strictly for personal learning, academic research, and non-commercial use**.
- **Commercial use** without prior written authorization from the copyright holder is strictly prohibited and subject to legal action.
- **Cloning, reverse-engineering, rewriting, or training** via any AI system, LLM, or autonomous agent is strictly prohibited.
