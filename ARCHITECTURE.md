# Five-Axis Slicer V2.0 — 架构概览 / Architecture Overview

## 1. 核心流水线 / High-Level Pipeline

```text
STEP / STL / OBJ / 3MF
  -> Workbench Slicing (Planar / Tube / Curve / Freeform / Rotary / Fan)
  -> Collision & IPW Validation (nozzle envelope, travel clearance, in-process workpiece)
  -> Process G-code (flow rate, cooling fan, min-layer-time, Skirt/Brim, Seam, Wipe)
  -> XYZAC Kinematics (TCP/tool-axis to machine A/C rotary & X/Y/Z axes)
  -> OwnAC Postprocessing + Strict Readback (gcode_contract / gcode_readback)
  -> Fast FCL / OCCT Motion Simulation (full-path collision & material deposition replay)
```

**中文说明**：输入几何经由 `step_loader.py`（OCCT/B-Rep）或 `mesh_loader.py`（STL/OBJ/3MF 网格）加载并绑定至制造工装基准；各工作台算法生成带刀轴矢量与挤出属性的共享 `Toolpath`；经碰撞与在制件（IPW）校验后，由工艺 G-code 模块注入流量、风扇、最小层时间、Skirt/Brim、接缝对齐与擦嘴（Wipe）等工艺参数；随后通过 `XYZAC` 运动学解算与 `OwnAC` 后处理输出机床代码并执行严格回读校验；最终进入 FCL / OCCT 运动与材料堆积仿真完成全路径验收。

**English Summary**: Input models are loaded via `step_loader.py` (OCCT B-Rep) or `mesh_loader.py` (STL/OBJ/3MF), bound to the manufacturing setup, and sliced by workbench-specific algorithms into a shared `Toolpath` with tool-axis orientations. After collision and in-process workpiece (IPW) validation, process G-code enrichment applies flow, fan cooling, minimum layer time, Skirt/Brim adhesion, seam placement, and wipe moves. The `XYZAC` kinematics solver and `OwnAC` postprocessor generate controller-ready NC/G-code verified by strict readback, followed by fast FCL / OCCT full-path motion and deposition simulation.

---

## 2. 目录结构 / Directory Layout

```text
5AxisSclicer_V2.0/
├── run_app.py                         # 应用启动入口 / Uninstalled checkout entry point
├── src/five_axis_slicer/
│   ├── algorithms/                    # 工作台切片算法 / Workbench slicing algorithms
│   │   ├── planar/                    # 平面与多平面索引切片 / Planar & indexed slicing
│   │   ├── tube/                      # 管件/回转表面切片 / Tube slicing
│   │   ├── curve/                     # 空间曲线切片 / Spatial curve slicing
│   │   ├── freeform/                  # 自由曲面/实体五轴切片 / Freeform surface & solid slicing
│   │   ├── rotary/                    # 旋转轴连续切片 / Rotary continuous slicing
│   │   └── fan/                       # 叶轮/风扇专项切片 / Impeller & fan slicing
│   ├── kinematics/                    # 运动学解算 / Kinematics (`xyzac.py`, `rotary.py`)
│   ├── manufacturing/                 # 共享数据契约、机床配置、参考系、喷嘴包络与共享 Toolpath
│   │                                  # Shared contracts, machine setup, references, nozzle envelope, Toolpath
│   ├── postprocessing/                # OwnAC 后处理、工艺 G-code、温控/换刀、严格回读校验
│   │                                  # OwnAC postprocessor, process G-code, thermal/tool-change, strict readback
│   ├── simulation/                    # FCL / OCCT 全路径运动仿真、材料扫掠、回放与视频导出
│   │                                  # Fast FCL / OCCT full-path simulation, material sweep, replay & video export
│   ├── validation/                    # 几何、干涉、空移与工艺合格性验证
│   │                                  # Geometry, collision, travel & qualification validators
│   └── *.py                           # Qt/VTK/OpenGL 桌面界面、工作台控制器、CAD/网格加载与自动化接口
│                                      # Desktop UI (Qt/VTK/OpenGL), workbench controllers, loaders & automation API
├── scripts/                           # 核心辅助脚本（共 9 个）/ Core utility & smoke scripts (9 scripts)
│   ├── run_app.ps1                    # PowerShell 启动封装 / PowerShell launcher
│   ├── check_quality.py               # 代码质量与静态检查 / Quality & static checks
│   ├── check_context_budget.py        # 上下文预算检查 / Context budget check
│   ├── automation_client.py           # 本地自动化客户端 / Local automation HTTP client
│   ├── desktop_click_smoke.py         # 桌面点击冒烟测试 / Desktop UI click smoke test
│   ├── desktop_workbench_smoke.py     # 工作台端到端冒烟 / Desktop workbench smoke test
│   ├── fan15_example_audit.py         # FAN15 样例审计 / FAN15 example audit
│   ├── generate_sample_step.py        # 示例 STEP 生成 / Sample STEP generator
│   └── inspect_step_models.py         # STEP 模型拓扑检查 / STEP model inspector
└── tests/                             # 单元测试与回归测试 / Unit & regression test suite
```

---

## 3. 快速开始 / Quick-Start Commands

### 启动桌面应用 / Launch Desktop Application

```powershell
# 直接运行 / Direct run
python run_app.py

# 或通过 PowerShell 脚本 / Or via PowerShell launcher
.\scripts\run_app.ps1 -Python "tmp\pytest9\Scripts\python.exe"
```

### 运行测试 / Run Tests

```powershell
$env:PYTHONPATH = "src"

# 运行核心工艺与网格加载测试 / Run core process, adhesion/seam & loader tests
& "tmp\pytest9\Scripts\python.exe" -m pytest `
  tests/test_phase_a_bottlenecks.py `
  tests/test_process_gcode.py `
  tests/test_adhesion_and_seam.py `
  tests/test_mesh_loader.py -q

# 运行全部测试 / Run full test suite
& "tmp\pytest9\Scripts\python.exe" -m pytest -q
```

### 代码质量检查 / Run Quality Checks

```powershell
$env:PYTHONPATH = "src"
& "tmp\pytest9\Scripts\python.exe" scripts/check_quality.py
```
