"""10-language localization for slicing, export, and simulation progress/HUD text.

Translates canonical English progress strings (and legacy Simplified Chinese
strings passed directly by callers) into all 10 supported UI locales without
falling back to Chinese in non-Chinese languages.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..i18n_catalog import load_locale_table, normalize_language_code, translate_en_text

# Canonical EN -> Simplified Chinese mapping for all static HUD/progress messages.
_STATIC_EN_TO_ZH: dict[str, str] = {
    # Freeform / pipeline stage titles
    "⚙ [1/5] Geometry Slicing & Toolpath Generation": "⚙ [1/5] 几何分层与刀路生成",
    "⚙ [2/5] 5-Axis Kinematics Solver (XYZAC)": "⚙ [2/5] 五轴运动学求解 (XYZAC)",
    "⚙ [3/5] Air-Move Planning & Collision Check": "⚙ [3/5] 空移规划与防碰撞校核",
    "⚙ [4/5] G-code Compilation & Readback Check": "⚙ [4/5] G-code 编译与回读校验",
    "⚙ [5/5] 3D Toolpath Preview & Validation Report": "⚙ [5/5] 3D 刀路预览与校验报告",
    # Export streaming stage titles
    "⚙ [1/5] Writing G-code file...": "⚙ [1/5] 正在写入 G-code 文件...",
    "⚙ [1/5] Writing main G-code (main.gcode)...": "⚙ [1/5] 正在写入主 G-code (main.gcode)...",
    "⚙ [1/5] Writing ready-to-print G-code file...": "⚙ [1/5] 正在写入直接可用的 G-code 文件...",
    "⚙ [1/5] Checking export safety (singularities & collisions)...": "⚙ [1/5] 正在进行导出前安全核验（奇异点与碰撞）...",
    "⚙ [2/5] Streaming toolpath data (toolpath.json)...": "⚙ [2/5] 正在流式写入刀路数据 (toolpath.json)...",
    "⚙ [3/5] Streaming preview data (preview.json)...": "⚙ [3/5] 正在流式写入预览数据 (preview.json)...",
    "⚙ [4/5] Writing machine axis table (machine_axes.csv)...": "⚙ [4/5] 正在写入机床轴轨迹表 (machine_axes.csv)...",
    "⚙ [5/5] Committing export directory...": "⚙ [5/5] 正在原子提交导出目录...",
    # Fallback heartbeat stages (SliceProgressHUD._on_tick)
    "⚙ [2/4] Generating 5-axis deposition toolpaths and safe transitions...": "⚙ [2/4] 正在生成五轴沉积刀路与安全过渡路径...",
    "⚙ [3/4] Solving 5-axis kinematics (XYZAC) and compiling G-code...": "⚙ [3/4] 正在求解五轴运动学 (XYZAC) 并编译 G-code...",
    "⚙ [4/4] Finalizing validation report & 3D toolpath preview...": "⚙ [4/4] 正在整理校验报告与 3D 刀路预览...",
    # Static progress detail & status messages
    "Reading solids and surface boundaries...": "准备读取实体与曲面边界...",
    "Verifying blade volume and root fit accuracy...": "正在核算叶片体积与根部贴合精度...",
    "Merging substrate & feature toolpaths and applying coordinate transform...": "正在合并基体与特征刀路并应用坐标系变换...",
    "Planning safe inter-operation transitions (substrate → feature)...": "正在规划工序间安全过渡路径（基体 → 特征）...",
    "Running G-code readback consistency check...": "正在执行 G-code 回读一致性校验...",
    "Computing in background thread; UI stays responsive. Click Cancel anytime...": "后台线程计算中，界面保持响应，可随时点击右侧取消...",
    "UI stays responsive; click Cancel anytime...": "窗口保持响应，可随时点击右侧取消...",
    "Computing surface normals, slicing layers, and infill tracks...": "正在计算曲面法向、切片分层与填充轨迹（后台计算中）...",
    "Running inverse kinematics smoothing and nozzle collision verification...": "正在进行反向运动学平滑与喷嘴碰撞/回读校核...",
    "Dense curved toolpath still computing in background; UI stays responsive...": "复杂曲面点数较多，后台仍在持续计算，窗口保持响应...",
    "Streaming to disk with low memory usage; click Cancel anytime...": "流式写入中，低内存占用、窗口保持响应，可随时点击右侧取消...",
    "Toolpath loaded into 3D viewport. Go to [5. Simulation & Export] to check collisions or export G-code.": "路径已加载到 3D 视口，可进入【5. 仿真与导出】检查碰撞或导出 G-code。",
    "Check geometry selection or parameter hints on the left and retry.": "请检查左侧几何选区或参数提示后重试。",
    "Check target folder permissions or disk space and try again.": "请检查目标目录权限或磁盘空间后重试。",
    "Ready: click [▶ Slice Now] at the top-right to generate 5-axis toolpaths.": "就绪：点击右上角【▶ 开始切片】生成五轴打印路径。",
    "Slicing cancelled by user": "用户已手动取消切片",
    "Export cancelled": "已取消导出",
    "Existing files preserved.": "已保留目标目录原有文件。",
    "Existing files were preserved; no incomplete bundle written.": "已保留目标目录原有文件，未写入不完整的导出包。",
    "Quick Mesh Slicer": "一键网格切片",
    # Step 5 simulation status bar
    "Simulation ready: click [Run Simulation Check] to verify singularities & collisions.": "仿真就绪：点击左侧【▶ 开始仿真检查】，执行奇异点与喷嘴碰撞核验。",
    "Running 5-axis singularity & collision simulation...": "正在执行五轴奇异点与碰撞仿真计算...",
    "Checking rotary pole flips, axis limits, table clearance, and deposited material.": "正在检查旋转奇异点、轴限位、转台干涉与已沉积材料碰撞。",
    "Extracting 5-axis motion trajectory...": "正在提取五轴运动轨迹...",
    "Checking singularities & axis limits...": "正在检测奇异点与轴限位...",
    "Running C++17 nozzle collision check...": "正在执行 C++17 喷嘴与材料碰撞检测...",
    "Finalizing simulation report...": "正在汇总仿真核验报告...",
    "Simulating...": "仿真计算中...",
    "Click any event on the left to jump nozzle & machine to that pose.": "点击左侧异常事件列表，即可定位喷嘴与机床到对应冲突姿态。",
    "Simulation cancelled.": "已取消仿真检查。",
    "Simulation failed": "仿真检查失败",
    # Step 5 async rotary repair status bar
    "Applying rotary path repair...": "正在执行旋转轴路径自动修复...",
    "Processing in background; UI stays responsive. Click Cancel anytime.": "后台线程处理中，界面保持响应，可随时点击右侧取消。",
    "Preparing G-code trajectory for repair...": "正在准备待修复的 G-code 轨迹...",
    "Subdividing large rotary jumps...": "正在细分过大旋转跨步...",
    "Applying rotary axis repair...": "正在应用旋转轴自动修复...",
    "Updating 3D toolpath preview...": "正在更新 3D 刀路预览...",
    "Repair cancelled.": "已取消路径修复。",
    "No rotary jumps exceeded threshold.": "未发现超阈值的旋转跨步，无需修改。",
    # Step 5 async G-code import status bar
    "Importing G-code trajectory...": "正在后台导入并解析 G-code 轨迹...",
    "Parsing G-code motion lines...": "正在后台解析 G-code 运动指令...",
    "Caching G-code text for export...": "正在缓存 G-code 文本以便修复与导出...",
    "Building 3D toolpath preview...": "正在加载 3D 刀路预览...",
    "Import cancelled.": "已取消导入 G-code。",
}

_STATIC_ZH_TO_EN: dict[str, str] = {zh: en for en, zh in _STATIC_EN_TO_ZH.items()}

PROGRESS_STATIC_MAP: dict[str, str] = _STATIC_EN_TO_ZH


@dataclass(frozen=True)
class _DynamicRule:
    en_re: re.Pattern[str]
    zh_re: re.Pattern[str]
    en_tpl: str
    zh_tpl: str
    fields: tuple[str, ...]
    translate_fields: frozenset[str] = frozenset()


def _rule(
    en_pat: str,
    zh_pat: str,
    en_tpl: str,
    zh_tpl: str,
    fields: tuple[str, ...],
    translate_fields: frozenset[str] = frozenset(),
) -> _DynamicRule:
    return _DynamicRule(
        re.compile(en_pat),
        re.compile(zh_pat),
        en_tpl,
        zh_tpl,
        fields,
        translate_fields,
    )


_DYNAMIC_RULES: tuple[_DynamicRule, ...] = (
    # Blade / radial solid fill
    _rule(
        r"^Blade (.+?) \((\d+/\d+)\): extracting cylindrical sections\.\.\.$",
        r"^叶片 (.+?) \((\d+/\d+)\)：正在提取圆柱截面\.\.\.$",
        "Blade {body} ({idx}): extracting cylindrical sections...",
        "叶片 {body} ({idx})：正在提取圆柱截面...",
        ("body", "idx"),
    ),
    _rule(
        r"^Blade (.+?) \((\d+/\d+)\): slicing section (\d+/\d+) \(R=([\d.]+) mm\)$",
        r"^叶片 (.+?) \((\d+/\d+)\)：截面分层 (\d+/\d+) 层 \(R=([\d.]+) mm\)$",
        "Blade {body} ({idx}): slicing section {sec} (R={r} mm)",
        "叶片 {body} ({idx})：截面分层 {sec} 层 (R={r} mm)",
        ("body", "idx", "sec", "r"),
    ),
    _rule(
        r"^Blade (.+?) \((\d+/\d+)\): computing (\d+) layer walls & infill\.\.\.$",
        r"^叶片 (.+?) \((\d+/\d+)\)：正在计算 (\d+) 层内外壁与填充\.\.\.$",
        "Blade {body} ({idx}): computing {layers} layer walls & infill...",
        "叶片 {body} ({idx})：正在计算 {layers} 层内外壁与填充...",
        ("body", "idx", "layers"),
    ),
    _rule(
        r"^Sync toolpath: (.+?) layer (\d+) \((\d+/\d+) layers, R=([\d.]+) mm\)$",
        r"^同步生成刀路：(.+?) 第 (\d+) 层（总进度 (\d+/\d+) 层，R=([\d.]+) mm）$",
        "Sync toolpath: {body} layer {layer} ({done} layers, R={r} mm)",
        "同步生成刀路：{body} 第 {layer} 层（总进度 {done} 层，R={r} mm）",
        ("body", "layer", "done", "r"),
    ),
    _rule(
        r"^Sequential toolpath: (.+?) layer (\d+/\d+)$",
        r"^逐片生成刀路：(.+?) 第 (\d+/\d+) 层$",
        "Sequential toolpath: {body} layer {layer}",
        "逐片生成刀路：{body} 第 {layer} 层",
        ("body", "layer"),
    ),
    _rule(
        r"^Center hub / substrate (.+?): generating layered toolpath\.\.\.$",
        r"^中心基体/轮毂 (.+?)：正在生成分层打印路径\.\.\.$",
        "Center hub / substrate {body}: generating layered toolpath...",
        "中心基体/轮毂 {body}：正在生成分层打印路径...",
        ("body",),
    ),
    # Freeform / kinematics / collision / G-code / readback / preview
    _rule(
        r"^Generating 5-axis toolpath along ([\d,]+) guide curves\.\.\.$",
        r"^正在沿 ([\d,]+) 条导引曲线生成五轴刀路\.\.\.$",
        "Generating 5-axis toolpath along {n} guide curves...",
        "正在沿 {n} 条导引曲线生成五轴刀路...",
        ("n",),
    ),
    _rule(
        r"^Solving A/C rotary & XYZ linear axes for ([\d,]+) points\.\.\.$",
        r"^共 ([\d,]+) 个刀路点，正在批量解算 A/C 旋转轴与 XYZ 线性轴\.\.\.$",
        "Solving A/C rotary & XYZ linear axes for {n} points...",
        "共 {n} 个刀路点，正在批量解算 A/C 旋转轴与 XYZ 线性轴...",
        ("n",),
    ),
    _rule(
        r"^Building deposited-path spatial index \(([\d,]+) pts\)\.\.\.$",
        r"^正在构建已沉积路径空间索引（共 ([\d,]+) 个点）\.\.\.$",
        "Building deposited-path spatial index ({n} pts)...",
        "正在构建已沉积路径空间索引（共 {n} 个点）...",
        ("n",),
    ),
    _rule(
        r"^Air-move collision check: ([\d,]+) / ([\d,]+) segments \((.+?)\)$",
        r"^空移碰撞校核：([\d,]+) / ([\d,]+) 段（(.+?)）$",
        "Air-move collision check: {done} / {total} segments ({layer})",
        "空移碰撞校核：{done} / {total} 段（{layer}）",
        ("done", "total", "layer"),
    ),
    _rule(
        r"^Checking deposition nozzle-vs-IPW interference \(([\d,]+) pts\)\.\.\.$",
        r"^正在校核沉积阶段喷嘴本体干涉 IPW（共 ([\d,]+) 点）\.\.\.$",
        "Checking deposition nozzle-vs-IPW interference ({n} pts)...",
        "正在校核沉积阶段喷嘴本体干涉 IPW（共 {n} 点）...",
        ("n",),
    ),
    _rule(
        r"^Encoding G-code \(([\d,]+) pts\)\.\.\.$",
        r"^开始编码 G-code（共 ([\d,]+) 点）\.\.\.$",
        "Encoding G-code ({n} pts)...",
        "开始编码 G-code（共 {n} 点）...",
        ("n",),
    ),
    _rule(
        r"^Encoding G-code: ([\d,]+) / ([\d,]+) pts$",
        r"^正在编码 G-code：([\d,]+) / ([\d,]+) 点$",
        "Encoding G-code: {done} / {total} pts",
        "正在编码 G-code：{done} / {total} 点",
        ("done", "total"),
    ),
    _rule(
        r"^Verifying G-code command stream \(([\d,]+) lines\)\.\.\.$",
        r"^正在核对 G-code 指令流（共 ([\d,]+) 行）\.\.\.$",
        "Verifying G-code command stream ({n} lines)...",
        "正在核对 G-code 指令流（共 {n} 行）...",
        ("n",),
    ),
    _rule(
        r"^Readback checking coordinates & extrusion \(([\d,]+) pts\)\.\.\.$",
        r"^正在逐点回读核对坐标与挤出量（共 ([\d,]+) 点）\.\.\.$",
        "Readback checking coordinates & extrusion ({n} pts)...",
        "正在逐点回读核对坐标与挤出量（共 {n} 点）...",
        ("n",),
    ),
    _rule(
        r"^Building GPU toolpath preview buffer \(([\d,]+) pts\)\.\.\.$",
        r"^正在构建 GPU 刀路预览缓冲（([\d,]+) 点）\.\.\.$",
        "Building GPU toolpath preview buffer ({n} pts)...",
        "正在构建 GPU 刀路预览缓冲（{n} 点）...",
        ("n",),
    ),
    # Streaming artifact export
    _rule(
        r"^Writing (.+?) \(~([\d.]+) MB\)\.\.\.$",
        r"^正在写入 (.+?)（约 ([\d.]+) MB）\.\.\.$",
        "Writing {name} (~{mb} MB)...",
        "正在写入 {name}（约 {mb} MB）...",
        ("name", "mb"),
    ),
    _rule(
        r"^Writing (.+?): ([\d.]+) / ([\d.]+) MB\.\.\.$",
        r"^正在写入 (.+?)：([\d.]+) / ([\d.]+) MB\.\.\.$",
        "Writing {name}: {written} / {mb} MB...",
        "正在写入 {name}：{written} / {mb} MB...",
        ("name", "written", "mb"),
    ),
    _rule(
        r"^(.+?) written \(([\d.]+) MB\)$",
        r"^(.+?) 写入完成（([\d.]+) MB）$",
        "{name} written ({mb} MB)",
        "{name} 写入完成（{mb} MB）",
        ("name", "mb"),
    ),
    _rule(
        r"^Preparing to stream toolpath\.json \(([\d,]+) pts\)\.\.\.$",
        r"^准备流式写入 toolpath\.json（共 ([\d,]+) 个刀路点）\.\.\.$",
        "Preparing to stream toolpath.json ({n} pts)...",
        "准备流式写入 toolpath.json（共 {n} 个刀路点）...",
        ("n",),
    ),
    _rule(
        r"^Streaming toolpath\.json: ([\d,]+) / ([\d,]+) pts\.\.\.$",
        r"^正在流式写入(?: toolpath\.json)?：([\d,]+) / ([\d,]+) 点\.\.\.$",
        "Streaming toolpath.json: {done} / {total} pts...",
        "正在流式写入 toolpath.json：{done} / {total} 点...",
        ("done", "total"),
    ),
    _rule(
        r"^toolpath\.json written \(([\d,]+) pts\)$",
        r"^toolpath\.json 写入完成（([\d,]+) 点）$",
        "toolpath.json written ({n} pts)",
        "toolpath.json 写入完成（{n} 点）",
        ("n",),
    ),
    _rule(
        r"^Preparing to stream preview\.json \(([\d,]+) segs\)\.\.\.$",
        r"^准备流式写入 preview\.json（共 ([\d,]+) 条预览段）\.\.\.$",
        "Preparing to stream preview.json ({n} segs)...",
        "准备流式写入 preview.json（共 {n} 条预览段）...",
        ("n",),
    ),
    _rule(
        r"^Streaming preview\.json: ([\d,]+) / ([\d,]+) segs\.\.\.$",
        r"^正在流式写入 preview\.json：([\d,]+) / ([\d,]+) 段\.\.\.$",
        "Streaming preview.json: {done} / {total} segs...",
        "正在流式写入 preview.json：{done} / {total} 段...",
        ("done", "total"),
    ),
    _rule(
        r"^preview\.json written \(([\d,]+) segs\)$",
        r"^preview\.json 写入完成（([\d,]+) 段）$",
        "preview.json written ({n} segs)",
        "preview.json 写入完成（{n} 段）",
        ("n",),
    ),
    _rule(
        r"^Preparing to write machine_axes\.csv \(([\d,]+) rows\)\.\.\.$",
        r"^准备写入 machine_axes\.csv（共 ([\d,]+) 行）\.\.\.$",
        "Preparing to write machine_axes.csv ({n} rows)...",
        "准备写入 machine_axes.csv（共 {n} 行）...",
        ("n",),
    ),
    _rule(
        r"^Writing machine_axes\.csv: ([\d,]+) / ([\d,]+) rows\.\.\.$",
        r"^正在写入 machine_axes\.csv：([\d,]+) / ([\d,]+) 行\.\.\.$",
        "Writing machine_axes.csv: {done} / {total} rows...",
        "正在写入 machine_axes.csv：{done} / {total} 行...",
        ("done", "total"),
    ),
    _rule(
        r"^machine_axes\.csv written \(([\d,]+) rows\)$",
        r"^machine_axes\.csv 写入完成（([\d,]+) 行）$",
        "machine_axes.csv written ({n} rows)",
        "machine_axes.csv 写入完成（{n} 行）",
        ("n",),
    ),
    _rule(
        r"^Publishing export bundle to (.+?)\.\.\.$",
        r"^正在发布导出包到 (.+?)\.\.\.$",
        "Publishing export bundle to {name}...",
        "正在发布导出包到 {name}...",
        ("name",),
    ),
    # HUD start / stage / finish / export banners
    _rule(
        r"^⚙ \[1/5\] Starting \[(.+?)\] and validating geometry & process\.\.\.$",
        r"^⚙ \[1/5\] 正在启动【(.+?)】并校核几何选区与工艺参数\.\.\.$",
        "⚙ [1/5] Starting [{wb}] and validating geometry & process...",
        "⚙ [1/5] 正在启动【{wb}】并校核几何选区与工艺参数...",
        ("wb",),
        frozenset({"wb"}),
    ),
    _rule(
        r"^⚙ \[1/5\] Applying \[(.+?)\] geometry & process\.\.\.$",
        r"^⚙ \[1/5\] 正在应用【(.+?)】几何选区与工艺参数\.\.\.$",
        "⚙ [1/5] Applying [{wb}] geometry & process...",
        "⚙ [1/5] 正在应用【{wb}】几何选区与工艺参数...",
        ("wb",),
        frozenset({"wb"}),
    ),
    _rule(
        r"^⚙ \[1/5\] Computing \[(.+?)\] 5-axis toolpath\.\.\.$",
        r"^⚙ \[1/5\] 正在后台计算【(.+?)】五轴切片刀路\.\.\.$",
        "⚙ [1/5] Computing [{wb}] 5-axis toolpath...",
        "⚙ [1/5] 正在后台计算【{wb}】五轴切片刀路...",
        ("wb",),
        frozenset({"wb"}),
    ),
    _rule(
        r"^⚙ \[2/5\] Computing \[(.+?)\] planar layered toolpath\.\.\.$",
        r"^⚙ \[2/5\] 正在后台计算【(.+?)】平面分层刀路\.\.\.$",
        "⚙ [2/5] Computing [{op}] planar layered toolpath...",
        "⚙ [2/5] 正在后台计算【{op}】平面分层刀路...",
        ("op",),
        frozenset({"op"}),
    ),
    _rule(
        r"^Body: (.+?) \| UI stays responsive; click Cancel anytime\.\.\.$",
        r"^实体: (.+?) \| 窗口保持响应，可随时取消\.\.\.$",
        "Body: {body} | UI stays responsive; click Cancel anytime...",
        "实体: {body} | 窗口保持响应，可随时取消...",
        ("body",),
    ),
    _rule(
        r"^⚙ \[1/5\] Exporting G-code & verification bundle \((.+?)\)\.\.\.$",
        r"^⚙ \[1/5\] 正在后台导出 G-code 与校验包 \((.+?)\)\.\.\.$",
        "⚙ [1/5] Exporting G-code & verification bundle ({name})...",
        "⚙ [1/5] 正在后台导出 G-code 与校验包 ({name})...",
        ("name",),
    ),
    _rule(
        r"^\[(.+?)\] Slicing complete! Toolpath rendered in 3D viewport$",
        r"^【(.+?)】切片完成！刀路已渲染到 3D 视口$",
        "[{wb}] Slicing complete! Toolpath rendered in 3D viewport",
        "【{wb}】切片完成！刀路已渲染到 3D 视口",
        ("wb",),
        frozenset({"wb"}),
    ),
    _rule(
        r"^\[(.+?)\] Slicing pipeline finished$",
        r"^【(.+?)】切片流程已执行完毕$",
        "[{wb}] Slicing pipeline finished",
        "【{wb}】切片流程已执行完毕",
        ("wb",),
        frozenset({"wb"}),
    ),
    _rule(
        r"^Export complete: (.+)$",
        r"^导出完成：(.+)$",
        "Export complete: {name}",
        "导出完成：{name}",
        ("name",),
    ),
    _rule(
        r"^G-code export complete: (.+)$",
        r"^G-code 导出完成：(.+)$",
        "G-code export complete: {name}",
        "G-code 导出完成：{name}",
        ("name",),
    ),
    _rule(
        r"^G-code exported: (.+)$",
        r"^G-code 已导出：(.+)$",
        "G-code exported: {name}",
        "G-code 已导出：{name}",
        ("name",),
    ),
    _rule(
        r"^Saved to: (.+)$",
        r"^已保存到：(.+)$",
        "Saved to: {path}",
        "已保存到：{path}",
        ("path",),
    ),
    _rule(
        r"^✕ Slicing incomplete: (.+)$",
        r"^✕ 切片未完成：(.+)$",
        "✕ Slicing incomplete: {reason}",
        "✕ 切片未完成：{reason}",
        ("reason",),
        frozenset({"reason"}),
    ),
    _rule(
        r"^✕ G-code export incomplete: (.+)$",
        r"^✕ G-code 导出未完成：(.+)$",
        "✕ G-code export incomplete: {reason}",
        "✕ G-code 导出未完成：{reason}",
        ("reason",),
        frozenset({"reason"}),
    ),
)

PROGRESS_DYNAMIC_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    (rule.en_tpl, rule.fields) for rule in _DYNAMIC_RULES
)

# Workbench names that may appear inside [{wb}] dynamic messages.
_WB_EN_TO_ZH: dict[str, str] = {
    "Planar": "平面工作台",
    "Curve": "曲线工作台",
    "Freeform": "自由曲面工作台",
    "Rotary": "回转工作台",
    "Tube": "管状工作台",
    "Quick Mesh Slicer": "一键网格切片",
    "Planar (Standard 3-Axis)": "平面工作台（通用三轴）",
    "Tube (Curved Pipe)": "管状工作台（弯管逐层生长）",
    "Freeform (5-Axis Blades / Conformal)": "自由曲面工作台（五轴轮毂+叶片/共形）",
    "Rotary (Cylinder / Cone)": "回转工作台（圆柱/圆锥薄壁）",
    "Curve (3D Edge Path)": "曲线工作台（空间边线走线）",
}
_WB_ZH_TO_EN: dict[str, str] = {zh: en for en, zh in _WB_EN_TO_ZH.items()}


def _localize_field(value: str, code: str) -> str:
    if code == "zh":
        return _WB_EN_TO_ZH.get(value) or _STATIC_EN_TO_ZH.get(value) or value
    en_val = _WB_ZH_TO_EN.get(value) or _STATIC_ZH_TO_EN.get(value) or value
    if code == "en":
        return en_val
    return translate_en_text(en_val, code)


def _format_rule(rule: _DynamicRule, values: dict[str, str], code: str) -> str:
    mapped = {
        k: (_localize_field(v, code) if k in rule.translate_fields else v)
        for k, v in values.items()
    }
    if code == "zh":
        return rule.zh_tpl.format(**mapped)
    if code == "en":
        return rule.en_tpl.format(**mapped)
    table = load_locale_table(code)
    tpl = table.get(rule.en_tpl) or rule.en_tpl
    try:
        return tpl.format(**mapped)
    except (KeyError, ValueError):
        return rule.en_tpl.format(**mapped)


def _match_dynamic(text: str, code: str) -> str | None:
    for rule in _DYNAMIC_RULES:
        m = rule.en_re.match(text)
        if m is None:
            m = rule.zh_re.match(text)
        if m is not None:
            return _format_rule(rule, dict(zip(rule.fields, m.groups(), strict=True)), code)
    return None


def _localize_static(text: str, code: str) -> str | None:
    if text in _STATIC_EN_TO_ZH:
        if code == "zh":
            return _STATIC_EN_TO_ZH[text]
        return text if code == "en" else translate_en_text(text, code)
    if text in _STATIC_ZH_TO_EN:
        en_text = _STATIC_ZH_TO_EN[text]
        if code == "zh":
            return text
        return en_text if code == "en" else translate_en_text(en_text, code)
    return None


def localize_progress_text(text: str, language: str | None) -> str:
    """Localize any HUD/progress string across all 10 supported locales."""
    if not text:
        return text
    code = normalize_language_code(language)
    stripped = text.strip()
    if not stripped:
        return text
    if stripped.startswith("✓ "):
        return "✓ " + localize_progress_text(stripped[2:], code)
    static_hit = _localize_static(stripped, code)
    if static_hit is not None:
        return static_hit
    dyn_hit = _match_dynamic(stripped, code)
    if dyn_hit is not None:
        return dyn_hit
    if code in {"zh", "en"}:
        return text
    return translate_en_text(stripped, code)


__all__ = [
    "PROGRESS_DYNAMIC_SPECS",
    "PROGRESS_STATIC_MAP",
    "localize_progress_text",
]
