<h1 align="center">5AxisSlicer V3.0</h1>

<p align="center"><strong>面向桌面级五轴 FDM / 树脂增材制造的原生 STEP 五轴切片与运动仿真工作台</strong></p>

<p align="center">
  <strong>简体中文</strong> &nbsp;·&nbsp; <a href="README.en.md">English</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Version-V3.0-1C7383?style=flat-square" alt="Version V3.0">
  <img src="https://img.shields.io/badge/Python-3.10%20--%203.12-3776AB?style=flat-square" alt="Python 3.10-3.12">
  <img src="https://img.shields.io/badge/UI-PyQt5%20%7C%20OpenGL%20%7C%20VTK-0F8B6C?style=flat-square" alt="PyQt5 OpenGL VTK">
  <img src="https://img.shields.io/badge/Languages-10%20Locales-4E555E?style=flat-square" alt="10 Languages">
  <img src="https://img.shields.io/badge/License-Non--Commercial-C84B31?style=flat-square" alt="Non-Commercial License">
</p>

---

## 📰 更新动态

- **V3.0（当前版本）**：五大五轴工作台（平面 / 曲线 / 自由曲面 / 回转 / 管状）全面升级为统一的 5 步可视化向导；全链路后台线程切片与流式 G-code 导出彻底消除“未响应”；新增 **10 国语言**实时切换（默认跟随系统语言，未匹配回退英文）；新增工艺参数自动记忆与自定义预设；内置 5 个原生 `.step` 基准测试模型。

---

## 👋 简介

**5AxisSlicer** 是一款专为五轴增材制造（尤其是 XYZAC 双转台五轴 FDM 打印机）打造的桌面切片软件。它直接读取原生 **CAD 实体模型（`.STEP` / `.STP`）**，保留精确的曲面法向与边界拓扑，不再受限于传统三角网格（STL）的台阶近似，帮助你免支撑打印弯管、叶轮、风扇叶片、曲面壳体与回转件。

- **5 步线性上手** &nbsp;顶部五步向导（导入模型 → 硬件与耗材 → 坐标系装夹 → 切片与参数 → 仿真与导出），自动识别零件特征，点一下即可开切，无需手写配置文件。
- **百万段刀路丝滑预览** &nbsp;采用 OpenGL VBO/IBO 与交互式 LOD 渲染，旋转缩放 60 FPS 不卡顿；G-code 导出采用 O(1) 内存流式写入，导出超大路径不占内存、窗口不白屏。
- **仿拓竹工艺预设** &nbsp;左侧常驻【① 几何选区 | ② 打印工艺】双栏，修改参数自动持久化记忆，支持保存/切换/删除自定义预设，一键重置默认。
- **全路径运动学与防碰撞** &nbsp;内置 XYZAC 逆解平滑、极点奇异（`A ≈ 0°`）保护、喷嘴包络与已沉积材料（IPW）精确碰撞检查，并支持导出前逐层 3D 预览与运动仿真。

---

## 🧩 五大五轴切片工作台

<p align="center">
  <img src="example/benchmarks/benchmarks_preview.png" width="100%" alt="5AxisSlicer V3.0 五大工作台基准测试模型预览">
</p>

| 工作台 | 适用零件 | 自动识别与核心能力 | 对应测试模型 |
| :--- | :--- | :--- | :--- |
| **管状工作台 (Tube)** | 空间弯管、进排气歧管、带法兰管件 | 自动识别管体、底座与起止参考圆端面；支持加厚实体、分度薄壁与连续螺旋 | `(a) 01_sbend_spatial_tube.step` |
| **自由曲面工作台 (Freeform)** | 整体叶盘、多叶片叶轮、风扇、曲面壳体 | 一键识别中心轮毂 + 外围叶片；支持轮毂与叶片一体径向生长、曲面贴合与实体填充 | `(b) 02_twisted_blisk_impeller.step` |
| **曲线工作台 (Curve)** | 空间导引加强筋、导电轨迹、曲面特征线 | 自动识别导引边链与相邻支撑面，沿空间曲线驱动五轴法向沉积 | `(c) 03_singularity_saddle_dome.step` |
| **回转工作台 (Rotary)** | 螺旋芯轴、圆柱/圆锥变径件、蜗杆类零件 | 自动识别回转基体、回转轴与特征面；支持回转螺旋、回转薄壁与局部环绕 | `(d) 04_helical_rotary_mandrel.step` |
| **平面工作台 (Planar)** | 通用结构件、多角度分度台阶、悬垂支架 | 自动识别打印实体与建造参考面；支持往复填充、偏置轮廓、薄壁、螺旋与支撑 | `(e) 05_indexed_overhang_bracket.step` |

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

Windows 用户也可以在安装完环境后直接双击根目录下的 `start_slicer.bat` 启动。

### 3. 五步完成一次五轴切片

1. **导入模型**：点击【导入 STEP 实体模型】打开自己的 `.step` / `.stp` 文件，或直接点击【快速测试示例】体验内置算例（也支持 `.stl` / `.obj` / `.3mf` 一键快速切片）。
2. **硬件与耗材**：选择五轴机床（默认 `Own AC FDM`）、喷嘴口径与伸出总长、打印耗材。
3. **坐标系装夹**：保持 CAD 原始原点（推荐）或一键底面居中，可微调转台装夹偏置。
4. **切片与参数**：确认顶部推荐的工作台，在左侧【① 几何选区】点一次【⚡ 自动识别】，按需在【② 打印工艺】微调层高/线宽/速度/风扇，然后点击右上角 **▶ 开始切片**。
5. **仿真与导出**：在 3D 视口旋转检查刀路，切片完成后点击右上角亮起的 **↓ 导出 G-code...** 另存为 `.gcode`，或进入第 5 步进行碰撞仿真与校验包导出。

---

## 🌍 多语言支持（10 种语言）

软件首次启动会自动匹配操作系统的默认语言（未匹配时默认使用 **English**），也可随时通过顶部工具栏的**语言下拉菜单**或 `工具 → 语言` 实时切换，无需重启：

`English` · `简体中文` · `繁體中文` · `Français` · `Deutsch` · `日本語` · `한국어` · `Русский` · `Español` · `Português`

---

## 📂 内置参数化基准测试模型

仓库在 [`example/benchmarks/`](example/benchmarks/) 目录自带 5 个轻量级原生 `.step` 测试件（全部由 [`scripts/generate_benchmark_models.py`](scripts/generate_benchmark_models.py) 参数化生成，可直接导入软件测试全部 5 个工作台及 `A ≈ 0°` 极点奇异行为）：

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
