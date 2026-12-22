<h1 align="center">5AxisSlicer V3.0</h1>

<p align="center"><strong>Native-STEP 5-Axis Additive Manufacturing Slicer &amp; Motion Simulation Workbench</strong></p>

<p align="center">
  <a href="README.md">简体中文</a> &nbsp;·&nbsp; <strong>English</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Version-V3.0-1C7383?style=flat-square" alt="Version V3.0">
  <img src="https://img.shields.io/badge/Python-3.10%20--%203.12-3776AB?style=flat-square" alt="Python 3.10-3.12">
  <img src="https://img.shields.io/badge/UI-PyQt5%20%7C%20OpenGL%20%7C%20VTK-0F8B6C?style=flat-square" alt="PyQt5 OpenGL VTK">
  <img src="https://img.shields.io/badge/Languages-10%20Locales-4E555E?style=flat-square" alt="10 Languages">
  <img src="https://img.shields.io/badge/License-Non--Commercial-C84B31?style=flat-square" alt="Non-Commercial License">
</p>

---

## 📰 News

- **V3.0 (Current Release)**: All five 5-axis workbenches (Planar, Curve, Freeform, Rotary, Tube) unified under a clean 5-step guided workflow; background-threaded slicing & O(1)-RAM streaming G-code export eliminate UI freezes across all operations; **10-language** live UI switching with automatic OS locale detection (defaults to English if unmatched); Bambu-style persistent craft presets; and 5 built-in parametric `.step` benchmark models.

---

## 👋 Overview

**5AxisSlicer** is a desktop 5-axis slicing workbench built for polymer/resin 5-axis additive manufacturing (especially XYZAC trunnion-table FDM printers). Unlike mesh-only slicers that approximate surfaces with triangles, 5AxisSlicer operates directly on native **CAD B-Rep solids (`.STEP` / `.STP`)** to preserve exact surface normals and topology—enabling support-free printing of curved tubes, blisks, twisted fan blades, freeform shells, and rotary mandrels.

- **5-Step Linear Workflow** &nbsp;Guided top bar (Import Model → Hardware → Coordinates → Slicing → Simulation & Export) with one-click geometry auto-detection—no manual JSON editing required.
- **60 FPS Viewport & Zero-Freeze Export** &nbsp;OpenGL VBO/IBO rendering with interactive LOD keeps million-segment toolpaths smooth during orbit/zoom; all slicing and streaming G-code exports run off the UI thread with live progress and instant cancellation.
- **Persistent Process Presets** &nbsp;Docked `① Geometry | ② Print Process` sidebar remembers your last edits across restarts, supports saving/switching/deleting named user presets, and offers one-click reset to defaults.
- **5-Axis Kinematics & Collision Checking** &nbsp;Built-in XYZAC inverse kinematics smoothing, `A ≈ 0°` pole-singularity protection, nozzle envelope & in-process workpiece (IPW) collision validation, and interactive motion replay.

---

## 🧩 Five-Axis Workbenches

<p align="center">
  <img src="example/benchmarks/benchmarks_preview.png" width="100%" alt="5AxisSlicer V3.0 Benchmark Models Preview">
</p>

| Workbench | Best For | Auto-Detection & Capabilities | Benchmark Model |
| :--- | :--- | :--- | :--- |
| **Tube** | Curved pipes, manifolds, flanged ducts | Auto-detects tube solid, base flange, and circular entry/exit ports; supports Buildup, Indexed Thin-Wall, and Continuous Spiral | `(a) 01_sbend_spatial_tube.step` |
| **Freeform** | Blisks, impellers, fans, freeform shells | One-click Hub + Blades detection; monolithic hub-and-blade radial growth, surface conformal, and solid fill | `(b) 02_twisted_blisk_impeller.step` |
| **Curve** | Spatial ribs, conductive traces, guiding curves | Auto-detects connected guide edge chains and adjacent support faces for 5-axis normal-driven deposition | `(c) 03_singularity_saddle_dome.step` |
| **Rotary** | Helical mandrels, cones, auger-like parts | Auto-detects mandrel body, rotary axis, and features; supports helical, thin-wall, and local wrap-around | `(d) 04_helical_rotary_mandrel.step` |
| **Planar** | Structural parts, indexed steps, brackets | Auto-detects target solids and build reference planes; supports Zigzag, Offset, Thin Wall, Spiral, and Support | `(e) 05_indexed_overhang_bracket.step` |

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

On Windows, you can also double-click `start_slicer.bat` in the project root.

### 3. Slice in 5 Steps

1. **Import Model**: Click **Import STEP Solid Model** (`.step` / `.stp`) or try a Quick Sample (also supports quick-slicing `.stl` / `.obj` / `.3mf` meshes).
2. **Hardware**: Confirm your 5-axis machine (`Own AC FDM`), nozzle orifice & stick-out length, and filament.
3. **Coordinates**: Keep the CAD origin (recommended) or center on the bounding-box bottom; adjust table placement if needed.
4. **Slicing**: Pick the recommended workbench, click **⚡ Auto-Detect** under `① Geometry`, tune layer height/speed/cooling under `② Print Process`, and click **▶ Slice Now**.
5. **Simulation & Export**: Inspect the 3D toolpath smoothly, click **↓ Export G-code...** to save directly as `.gcode`, or enter Step 5 for collision simulation and verification bundles.

---

## 🌍 Multi-Language Support (10 Locales)

On first launch, 5AxisSlicer automatically matches your OS system locale and falls back to **English** if unmatched. Switch live anytime via the top toolbar **Language dropdown** or `Tools → Language`:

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
