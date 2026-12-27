<h1 align="center">5AxisSlicer V3.1</h1>

<p align="center"><strong>面向桌面级五轴增材制造的原生 STEP 五轴切片与运动仿真工作台</strong></p>

<p align="center">
  <a href="README.md">English</a> &nbsp;·&nbsp; <strong>简体中文</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Version-V3.1-1C7383?style=flat-square" alt="Version V3.1">
  <img src="https://img.shields.io/badge/Python-3.10%20--%203.12-3776AB?style=flat-square" alt="Python 3.10-3.12">
  <img src="https://img.shields.io/badge/UI-PyQt5%20%7C%20OpenGL%20%7C%20VTK-0F8B6C?style=flat-square" alt="PyQt5 OpenGL VTK">
  <img src="https://img.shields.io/badge/Languages-10%20Locales-4E555E?style=flat-square" alt="10 Languages">
  <img src="https://img.shields.io/badge/License-Non--Commercial-C84B31?style=flat-square" alt="Non-Commercial License">
</p>

---

## 👋 简介

**5AxisSlicer** 是一款专为五轴增材制造（聚合物 / 树脂五轴 FDM 等）打造的桌面切片软件。它直接读取原生 **CAD 实体模型（`.STEP` / `.STP`）**，保留精确的曲面法向与边界拓扑，不再受限于传统三角网格（STL）的台阶近似，帮助你免支撑打印弯管、叶轮、风扇叶片、曲面壳体与回转件；同时也支持 `.STL` / `.OBJ` / `.3MF` 网格一键快速切片。

- **5 步线性上手** &nbsp;配备工业风启动加载卡片与顶部五步向导（`1. 导入模型` → `2. 硬件与耗材` → `3. 坐标系装夹` → `4. 切片与参数` → `5. 仿真与导出`），一键自动识别零件特征，无需手写配置文件。
- **多机型与多固件免重切后处理** &nbsp;内置参数化 3D 机床装配体（`CoreXY + AC 双转台`、`i3 龙门 + AC 双转台`、`B 摆头 + C 转台`、`自有 AC 五轴打印机`、`六轴增材制造机械臂`，并支持导入自定义分体 STEP/STL 机床），行程、转台尺寸、喷嘴伸出长度与旋转限位均可按特征实时重算并校验合理性；支持 **Klipper 五轴**、**RepRapFirmware (Duet) 五轴**、**Marlin 2.1+ 五轴**、**Own-AC 标准方言** 与 **Robot 6-Axis AM 六轴机械臂方言** 即时输出。
- **60 FPS 立体料条预览与内部剖切** &nbsp;采用 GPU 实例化渲染，200 万段以上刀路旋转缩放仍保持流畅不退化为散点；悬浮切片结果面板提供分特征耗时/耗材统计、五轴稀疏填充（网格、陀螺、三角、同心、直线）以及 `Z 平面` / `柱坐标` / `球坐标` 多模式内部剖切。
- **整机碰撞仿真与限位闭环修复** &nbsp;向量化检测姿态奇异点、喷嘴/已沉积材料（IPW）/转台碰撞以及热床导线缠绕限位与机械臂可达域/腕部奇异；提供根因诊断与调整处方卡片，以及一键 **C 轴零位平移**、**旋转跳变细分**、**安全抬刀平滑退绕**、**保 TCP 倾角钳位** 与导出前风险拦截。
- **动态 GIF 参数词典** &nbsp;悬停核心参数标签即可弹出简洁图文说明卡片（内置 16 个动态演示 GIF），覆盖全部 10 种界面语言。

---

## 🆕 V3.1 核心更新

- **六轴增材制造机械臂（`robotic_arm_6axis`）与 `robot_6axis_am` 后处理器** &nbsp;内置 8 连杆 PBR 工业六轴机械臂与固定加热 PEI 打印台，支持五大工作台通用的解析式 Pieper 球腕 6R 正/逆运动学求解、`$BASE` / `$TOOL` + 笛卡尔 TCP/RPY（`X Y Z A B C`）+ `; JOINTS_DEG J1..J6` 代码导出与回读、第 2 步倾角/方位实时姿态预览，以及第 5 步可达域、`J1..J6` 关节限位与 `J5` 腕部奇异校验。
- **第 5 步根因诊断与调整处方卡片** &nbsp;将原始碰撞/奇异/超限明细按根因归类（已沉积层干涉、转台/卡盘碰撞、极点/腕部奇异、线缆缠绕或可达域超限），给出 **打印工艺（第 4 步）**、**硬件（第 2 步）**、**装夹位置（第 3 步）** 与 **CAD 模型** 维度的可执行修改建议，支持分类筛选、一键跳转对应步骤及一键旋转跳变细分修复。
- **重建零穿模 `B 摆头 + C 转台` 整机与 5×5 全排列矩阵验证** &nbsp;重做三维龙门结构（抬高 X 横梁避让 Y 导轨）、新增固定 Z 双导轨/丝杠立柱与滑移 Z 滑枕，消除零倾角相位跳变；全部 **5 种内置设备构型 × 5 大工作台（25/25 组合）** 均通过端到端切片、正逆解、G-code 严格回读与仿真验证。
- **多叶片蛇形排序与精确喷嘴锥体碰撞引擎** &nbsp;采用往复式多叶片层遍历消除单调 `±360°` C 轴缠绕跳变，为叶片尾缘薄壁增加单道中线回退填充；修正向下的喷嘴锥体与加热块 C++17 IPW 碰撞几何，并保留空走与换层关键采样段。

---

## ✨ 立体料条切片预览与内部剖切

<p align="center">
  <img src="docs/guides/assets/readme_v3/freeform_slicing_bead_preview.jpg" width="100%" alt="5AxisSlicer V3.1 第 4 步自由曲面工作台立体料条预览、悬浮切片结果面板与剖切滑条">
</p>

- **200 万段级立体料条流畅预览**：上图展示中心轮毂与 3 片三维扭曲叶片的一体化五轴切片（`2,118,482` 段，`38.00 m · 113.34 g`，预计 `7h31m`），在 **立体料条（Bead width）** 模式下无感旋转缩放。
- **悬浮切片结果面板（Slicing Result）**：支持切换配色方案（走线类型、速度、层高），按外墙、内墙、稀疏填充、实心填充、顶面填充、空驶与接缝独立显隐，并实时统计耗时、占比与耗材用量。
- **多模式内部剖切（Section Cut）**：默认提供三轴式 **Z 平面剖切**，也可切换为 **柱坐标** 或 **球坐标** 剖切，直接观察内部稀疏填充密度、壁厚与轮毂-叶片过渡结构。

---

## 🛡️ 五轴姿态、碰撞仿真与超限闭环修复

<p align="center">
  <img src="docs/guides/assets/readme_v3/step5_machine_collision_simulation.jpg" width="100%" alt="5AxisSlicer V3.1 第 5 步 CoreXY + AC 整机碰撞与奇异点仿真界面、问题列表与进度回放">
</p>

- **整机级高速校验**：切完自动接力至第 5 步（也支持直接导入外部 `.gcode` 与 `.step`），基于当前参数化 3D 机床与喷嘴模型（图为 `CoreXY + AC · Klipper 5-Axis`）在 **12.57 秒** 内完成 `2,157,836` 步全路径检查。
- **可点击定位、调整处方与渐进回放**：左侧 **姿态与碰撞检查** 汇总奇异点、喷嘴/已沉积材料碰撞与轴限位（区分线缆限位与滑环，并包含机械臂可达域/`J1..J6` 限位/`J5` 腕部奇异），并通过根因诊断处方卡片给出第 2/3/4 步及模型级调整方案（支持分类筛选与一键跳转）；点击 **检测问题** 中任意条目，机床与喷嘴立即跳转至对应五轴姿态（如 `A -90.0° C 136.6° | L655 · Perimeter`），底部独立仿真状态栏支持 `1×–100×` 倍速回放与渐进沉积显示。
- **闭环修复与导出风险拦截**：触发旋转限位或突变跳角时，可一键执行 **C 轴零位平移**、**旋转跳变细分**、**空走优先 + 挤出中断安全抬刀按 20° 平滑退绕**、或 **保 TCP 倾角钳位**（`Own-AC` / `head_table_bc` 下自动重算机床 `XYZ`）；第 4 步与第 5 步导出均会在存在未修复风险时弹窗拦截，并优先写出修复后的 G-code。

---

## 🧩 五大五轴切片工作台

<p align="center">
  <img src="example/benchmarks/benchmarks_preview.png" width="100%" alt="5AxisSlicer V3.1 五大工作台基准测试模型预览">
</p>

| 工作台 | 适用零件 | 自动识别与核心能力 | 对应测试模型 |
| :--- | :--- | :--- | :--- |
| **管状工作台 (Tube)** | 空间弯管、进排气歧管、带法兰管件 | 自动识别管体、底座与起止圆端面；支持加厚实体、分度薄壁、连续螺旋及壳层/稀疏填充 | `(a) 01_sbend_spatial_tube.step` |
| **自由曲面工作台 (Freeform)** | 整体叶盘、多叶片叶轮、风扇、曲面壳体 | 一键识别中心轮毂 + 外围叶片；支持轮毂叶片一体径向生长、曲面贴合、实心与稀疏填充 | `(b) 02_twisted_blisk_impeller.step` |
| **曲线工作台 (Curve)** | 空间导引加强筋、导电轨迹、曲面特征线 | 自动识别导引边链与相邻支撑面，沿空间曲线驱动五轴法向沉积 | `(c) 03_singularity_saddle_dome.step` |
| **回转工作台 (Rotary)** | 螺旋芯轴、圆柱/圆锥变径件、蜗杆类零件 | 自动识别回转基体、回转轴与特征面；支持回转螺旋、薄壁、局部环绕及稀疏填充 | `(d) 04_helical_rotary_mandrel.step` |
| **平面工作台 (Planar)** | 通用结构件、多角度分度台阶、悬垂支架 | 自动识别打印实体与建造参考面；支持往复、偏置、薄壁、螺旋、支撑与完整填充/壳层参数 | `(e) 05_indexed_overhang_bracket.step` |

---

## 🔧 支持的机床构型与固件方言

几何切片与机型运动学、固件方言解耦，在第 2 步切换配置后无需重新切片。

| 层级 | 支持选项 | 核心能力 |
| :--- | :--- | :--- |
| **机床构型** | `自有 AC 五轴打印机`、`CoreXY + AC 双转台`、`i3 龙门 + AC 双转台`、`B 摆头 + C 转台`、`六轴增材制造机械臂（6R + 固定热床台）`、自定义分体 `.STEP`/`.STL` | 参数化行程、转台直径、喷嘴伸出总长、`A/B/C` 与 `J1..J6` 轴限位（热床导线限位 / 滑环），离谱尺寸自动弹出合理性警告 |
| **固件方言** | `Klipper 五轴`、`RepRapFirmware (Duet) 五轴`、`Marlin 2.1+ 五轴`、`Own-AC 标准方言`、`六轴机械臂增材方言 (Robot 6-Axis AM)` | 压力/线性提前（`SET_PRESSURE_ADVANCE` / `M572` / `M900`）、风扇量程（`S0–255` / `S0–1`）、旋转轴字母、`$BASE`/`$TOOL` + `; JOINTS_DEG`、相对/绝对挤出与严格回读校验 |

---

## 🚀 快速开始

### 1. 安装依赖（Python 3.10 – 3.12，推荐 Windows）

```bash
git clone https://github.com/txf0101/5AxisSlicer.git
cd 5AxisSlicer
python -m venv .venv
.venv\Scripts\activate
python -m pip install -e .
```

### 2. 启动工作台

```bash
python run_app.py
```

Windows 用户可使用根目录下的 `start_slicer.vbs` 无黑框静默启动，或直接双击 `start_slicer.bat` 启动（均带 V3.1 加载进度卡片）。

### 3. 五步完成五轴切片与校验

1. **导入模型**：点击【导入 STEP 实体模型】打开 `.step` / `.stp` 文件，或点击内置示例（也支持 `.stl` / `.obj` / `.3mf` 快速切片）。
2. **硬件与耗材**：选择机床构型（`CoreXY + AC`、`i3 + AC`、`B 摆头 + C 转台`、`自有 AC 五轴`、`六轴增材制造机械臂` 或自定义机型）、喷嘴尺寸、旋转/关节限位、打印耗材与固件方言。
3. **坐标系装夹**：保持 CAD 原始原点（推荐）或一键底面居中，可微调转台装夹偏置。
4. **切片与参数**：确认推荐工作台，在【① 几何选区】点击【⚡ 自动识别】，在【② 打印工艺】调整层高、壁厚、稀疏填充、速度与风扇后点击 **▶ 开始切片**。
5. **仿真与导出**：旋转检查立体料条与内部剖切，进入第 5 步检查奇异点、碰撞与旋转限位（超限时可一键闭环修复），确认后点击 **↓ 导出 G-code...**。

---

## 🌍 多语言支持（10 种语言）

软件首次启动默认使用 **English**，之后自动记住并沿用上次所选语言；也可随时通过顶部工具栏的**语言下拉菜单**或 `工具 → 语言` 实时切换（含参数提示与动态 GIF 词典说明），无需重启：

`English` · `简体中文` · `繁體中文` · `Français` · `Deutsch` · `日本語` · `한국어` · `Русский` · `Español` · `Português`

---

## 📂 内置参数化基准测试模型

仓库在 [`example/benchmarks/`](example/benchmarks/) 目录自带 5 个轻量级原生 `.step` 测试件（由 [`scripts/generate_benchmark_models.py`](scripts/generate_benchmark_models.py) 参数化生成，可直接导入软件测试全部 5 个工作台及 `A ≈ 0°` 极点奇异行为）：

- `01_sbend_spatial_tube.step` — 法兰底座 + S 型双弯空心管（管状工作台）
- `02_twisted_blisk_impeller.step` — 锥形轮毂 + 6 片三维扭曲叶片（自由曲面工作台）
- `03_singularity_saddle_dome.step` — 法向掠过 `+Z` 极点的双曲马鞍球冠（曲线 / 奇异点压测）
- `04_helical_rotary_mandrel.step` — 阶梯圆锥芯轴 + 螺旋肋筋（回转工作台）
- `05_indexed_overhang_bracket.step` — 多台阶带孔悬垂支架（平面工作台）

更多操作手册与格式规范请查阅 [`docs/guides/`](docs/guides/) 与 [`ARCHITECTURE.md`](ARCHITECTURE.md)。

---

## 📄 授权与版权声明

本项目采用 **5AxisSclicer Non-Commercial Source-Available License (v1.0)**，完整条款见 [`LICENSE`](LICENSE)：

- 仅允许用于**个人学习、学术研究与非商业用途**。
- **严禁**任何未经作者书面许可的商业使用、商用分发、SaaS 托管或集成到商业软硬件产品中；违者将依法追究法律责任。
- **严禁**使用任何人工智能系统、大语言模型（LLM）或智能体（Agent）对本项目进行复刻、反向工程、重写、覆写或用于模型训练。
