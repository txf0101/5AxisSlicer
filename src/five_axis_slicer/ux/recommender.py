"""Lightweight geometry-based workbench recommender and human-friendly error translator.

轻量级工作台推荐与人话错误翻译模块（零 Qt 依赖，毫秒级运行）：
- 导入 STEP / STL / OBJ / 3MF 后快速体检几何特征，给出最合适的工作台推荐；
- 用户选错工作台时生成温和提示与一键切换目标；
- 切片或校验失败时将底层英文错误码翻译为“原因 + 改法 + 一键操作”。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import math
from typing import Any

from ..mesh_loader import TriangleMesh
from ..models import CadModel

WORKBENCH_DISPLAY: dict[str, tuple[str, str]] = {
    "planar": ("平面工作台（通用三轴）", "Planar (Standard 3-Axis)"),
    "tube": ("管状工作台（弯管逐层生长）", "Tube (Curved Pipe)"),
    "freeform": ("自由曲面工作台（五轴轮毂+叶片/共形）", "Freeform (5-Axis Blades / Conformal)"),
    "rotary": ("回转工作台（圆柱/圆锥薄壁）", "Rotary (Cylinder / Cone)"),
    "curve": ("曲线工作台（空间边线走线）", "Curve (3D Edge Path)"),
}


@dataclass(frozen=True, slots=True)
class WorkbenchRecommendation:
    """Recommended workbench and plain-language explanation. / 推荐工作台及大白话原因。"""

    workbench_key: str
    reason_zh: str
    reason_en: str
    alternatives: tuple[str, ...] = ()
    is_mesh_only: bool = False


@dataclass(frozen=True, slots=True)
class WorkbenchMismatchNotice:
    """Gentle warning shown when the active workbench does not fit the model. / 选错工作台提示。"""

    current_key: str
    recommended_key: str
    message_zh: str
    message_en: str
    blocking: bool = False


@dataclass(frozen=True, slots=True)
class IssueGuidance:
    """Plain-language diagnosis & one-click recovery action for an error code. / 错误人话诊断与恢复动作。"""

    code: str
    title_zh: str
    title_en: str
    suggestion_zh: str
    suggestion_en: str
    action_kind: str  # "back_to_geometry" | "switch_workbench" | "tune_parameters"
    target_workbench: str | None = None


def recommend_workbench_for_mesh(mesh: TriangleMesh) -> WorkbenchRecommendation:
    """Recommend Planar slicing for STL/OBJ/3MF triangle meshes. / 三角网格推荐平面切片。"""
    sx, sy, sz = mesh.size_mm
    return WorkbenchRecommendation(
        workbench_key="planar",
        reason_zh=(
            f"当前导入的是三角网格（{mesh.triangle_count:,} 面，{sx:.1f}×{sy:.1f}×{sz:.1f} mm），"
            "最适合用【平面工作台】或一键网格切片；五轴选面模式需要导入 .step 实体模型。"
        ),
        reason_en=(
            f"Triangle mesh ({mesh.triangle_count:,} tris, {sx:.1f}x{sy:.1f}x{sz:.1f} mm) "
            "fits Planar / Quick Slice best; 5-axis face-selection modes require a .step solid."
        ),
        alternatives=(),
        is_mesh_only=True,
    )


def _make_step_rules(
    bodies: Sequence[Any],
    faces: Sequence[Any],
    face_types: dict[str, int],
) -> tuple[tuple[bool, WorkbenchRecommendation], ...]:
    n = len(bodies)
    return (
        (_looks_like_hub_and_blades(bodies) or _looks_like_single_body_impeller(bodies, faces, face_types), WorkbenchRecommendation("freeform", f"检测到轮毂与周期性径向叶片结构（{n} 个实体），推荐【自由曲面工作台】的五轴分层同步生长模式。", f"Detected hub with periodic radial blades ({n} body/bodies); Freeform 5-axis mode is recommended.", ("rotary", "planar"))),
        (_looks_like_substrate_and_conformal_feature(bodies, faces, face_types), WorkbenchRecommendation("freeform", "检测到中心基体 + 外围螺旋/自由曲面特征，推荐【自由曲面工作台】共形生长。", "Detected central substrate + wrapping helical/freeform feature; Freeform Workbench is recommended.", ("rotary", "planar"))),
        (n >= 5 and (face_types.get("sphere", 0) > 0 or face_types.get("bsplinesurface", 0) > 20), WorkbenchRecommendation("freeform", f"检测到 {n} 个实体且含大量曲面特征，推荐【自由曲面工作台】。", f"Detected {n} bodies with rich freeform/spherical faces; Freeform Workbench is recommended.", ("planar",))),
        (_looks_like_tube(bodies, face_types), WorkbenchRecommendation("tube", "检测到连续管壁与圆柱/曲面特征，推荐【管状工作台】沿管路中心线逐层生长。", "Detected tubular/cylindrical wall features; Tube Workbench is recommended.", ("planar", "freeform"))),
        (_looks_like_rotary_axisymmetric(bodies, faces, face_types), WorkbenchRecommendation("rotary", "检测到回转对称壳体/芯轴特征（圆柱/圆锥/圆角/阶梯轴），推荐【回转工作台】连续回转沉积。", "Detected axisymmetric shell/mandrel geometry; Rotary Workbench is recommended.", ("planar", "freeform"))),
        (_looks_like_curve_rib_or_edge_shell(bodies, faces), WorkbenchRecommendation("curve", "检测到细长薄筋或开放曲面边线特征，推荐【曲线工作台】沿空间导引边线堆叠打印。", "Detected thin rib or open-edge surface geometry; Curve Workbench is recommended.", ("planar", "freeform"))),
        (face_types.get("bsplinesurface", 0) >= 4, WorkbenchRecommendation("freeform", "检测到显著自由曲面特征，推荐【自由曲面工作台】共形切片。", "Detected prominent B-spline surfaces; Freeform Workbench is recommended.", ("planar", "curve"))),
    )


def recommend_workbench_for_step(model: CadModel) -> WorkbenchRecommendation:
    """Inspect loaded STEP bodies & face types in O(N) to recommend a workbench."""
    bodies, faces = model.bodies, model.faces
    face_types = _count_face_types(faces)
    for matched, rec in _make_step_rules(bodies, faces, face_types):
        if matched:
            return rec
    return WorkbenchRecommendation(
        "planar",
        "当前零件结构规则，推荐从【平面工作台】开始（流程最简单，直接生成可用 G-code）。",
        "Regular solid geometry detected; Planar Workbench is the simplest place to start.",
        alternatives=("freeform", "rotary"),
    )


def check_workbench_mismatch(
    current_key: str,
    recommendation: WorkbenchRecommendation | None,
) -> WorkbenchMismatchNotice | None:
    """Return a gentle mismatch notice if *current_key* differs from *recommendation*.
    当用户选中的工作台与模型体检结果不符时，返回温和提示与推荐切换目标。
    """
    if recommendation is None or current_key == recommendation.workbench_key:
        return None
    rec_zh, rec_en = WORKBENCH_DISPLAY.get(
        recommendation.workbench_key, (recommendation.workbench_key, recommendation.workbench_key)
    )
    if recommendation.is_mesh_only and current_key != "planar":
        return WorkbenchMismatchNotice(
            current_key=current_key,
            recommended_key="planar",
            message_zh=f"三角网格（STL/OBJ/3MF）不支持该工作台的实体选面，请切换到【{rec_zh}】。",
            message_en=f"Triangle meshes do not support B-Rep face selection here; switch to {rec_en}.",
            blocking=True,
        )
    if current_key in recommendation.alternatives:
        return WorkbenchMismatchNotice(
            current_key=current_key,
            recommended_key=recommendation.workbench_key,
            message_zh=f"提示：此模型通常更适合【{rec_zh}】（{recommendation.reason_zh}），你也可以继续当前模式。",
            message_en=f"Tip: {rec_en} usually fits this part better, though you may continue here.",
            blocking=False,
        )
    return WorkbenchMismatchNotice(
        current_key=current_key,
        recommended_key=recommendation.workbench_key,
        message_zh=f"当前模型与所选工作台可能不匹配，建议切换到【{rec_zh}】以免选区失败。",
        message_en=f"This part may not fit the active workbench; consider switching to {rec_en}.",
        blocking=False,
    )


_GUIDANCE_RULES: tuple[tuple[tuple[str, ...], str, str, str, str, str], ...] = (
    (
        ("wall_too_thin", "region_too_narrow"),
        "零件壁厚小于当前线宽要求",
        "Part wall is too thin for the current bead width",
        "请将【挤出线宽】调小至壁厚的 1/2 以下（如 0.4 mm），或改用普通平面切片。",
        "Reduce bead width below half the wall thickness (e.g. 0.4 mm), or switch to Planar.",
        "tune_parameters",
    ),
    (
        ("not_a_tube", "port", "centerline"),
        "所选零件不是可识别的中空弯管",
        "Selected body is not a recognizable hollow tube",
        "若不是弯管，请保留当前模型直接切换到推荐工作台；若是弯管，请返回第 3 步重选入口/出口环边。",
        "Switch to the recommended workbench if not a pipe, or re-pick entry/exit ports in Step 3.",
        "switch_or_geometry",
    ),
    (
        ("cusp", "self_intersection"),
        "曲面/曲线法向偏置过大导致自相交",
        "Normal offset exceeds local curvature radius",
        "请减小总偏置高度或层高，或在凹角处改用平面/自由曲面填充模式。",
        "Reduce offset height or layer height, or use Planar / Freeform fill.",
        "tune_parameters",
    ),
    (
        ("ipw_collision", "collision"),
        "检测到喷嘴与已打印部分存在碰撞风险",
        "Nozzle collision with printed material detected",
        "请增大抬刀高度（Z-hop）/ 安全净空，或在自由曲面模式下确认已开启分层同步生长。",
        "Increase Z-hop / safe clearance, or verify layer-synchronous growth is enabled.",
        "tune_parameters",
    ),
    (
        ("spiral_holes_unsupported", "spiral_multiple_regions"),
        "该零件截面含内孔或多岛，不支持螺旋花瓶模式",
        "Section has holes or multiple islands; spiral mode is unsupported",
        "请在平面工作台改选【往复填充（Zigzag）】或【偏置填充（Offset）】。",
        "Switch Planar mode from Spiral to Zigzag or Offset.",
        "back_to_geometry",
    ),
)


def translate_issue_to_guidance(
    code: str,
    current_key: str,
    recommendation: WorkbenchRecommendation | None = None,
) -> IssueGuidance:
    """Map an internal validation/slicing error code into plain-language recovery guidance.
    将底层错误码翻译为新手看得懂的“原因 + 改法 + 一键跳转动作”。
    """
    rec_key = recommendation.workbench_key if recommendation else "planar"
    for tokens, t_zh, t_en, s_zh, s_en, action in _GUIDANCE_RULES:
        if any(tok in code for tok in tokens):
            if action == "switch_or_geometry":
                switch = rec_key != current_key
                return IssueGuidance(code, t_zh, t_en, s_zh, s_en, "switch_workbench" if switch else "back_to_geometry", rec_key if switch else None)
            return IssueGuidance(code, t_zh, t_en, s_zh, s_en, action)
    switch = rec_key != current_key
    return IssueGuidance(
        code,
        f"当前步骤校验未通过（{code}）",
        f"Validation issue ({code})",
        "请检查第 3 步选区是否完整，或尝试切换到更匹配的工作台。",
        "Check Step 3 geometry selection or switch to the recommended workbench.",
        "switch_workbench" if switch else "back_to_geometry",
        rec_key if switch else None,
    )


def _count_face_types(faces: Sequence[Any]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for face in faces:
        kind = str(getattr(face, "surface_type", "") or "").lower()
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def _looks_like_hub_and_blades(bodies: Sequence[Any]) -> bool:
    """Detect 1 central hub + >= 2 outer blade bodies of comparable radial distance.
    识别“1 个中心轮毂 + 多个外围叶片”的典型多体结构（如三叶扇、八叶叶轮）。
    """
    if not (3 <= len(bodies) <= 24):
        return False
    vols = [float(getattr(b, "volume", 0.0) or 0.0) for b in bodies]
    if max(vols, default=0.0) <= 0.0:
        return False
    # Check if there is 1 dominant hub (or central body) and >=2 outer bodies with similar volume.
    sorted_bodies = sorted(bodies, key=lambda b: float(getattr(b, "volume", 0.0) or 0.0), reverse=True)
    outer = sorted_bodies[1:]
    if len(outer) < 2:
        return False
    outer_vols = [float(getattr(b, "volume", 0.0) or 0.0) for b in outer]
    min_v, max_v = min(outer_vols), max(outer_vols)
    if min_v <= 0.0 or max_v / min_v > 2.5:
        return False
    hub_box = getattr(sorted_bodies[0], "bounds", None)
    if hub_box is None:
        return True
    hub_cx, hub_cy = _box_center_xy(hub_box)
    radii = []
    for b in outer:
        bb = getattr(b, "bounds", None)
        if bb is None:
            continue
        cx, cy = _box_center_xy(bb)
        radii.append(math.hypot(cx - hub_cx, cy - hub_cy))
    return len(radii) >= 2 and min(radii) > 1.0


def _box_center_xy(box: Any) -> tuple[float, float]:
    lo = getattr(box, "minimum", None)
    hi = getattr(box, "maximum", None)
    if lo is not None and hi is not None:
        return (lo[0] + hi[0]) * 0.5, (lo[1] + hi[1]) * 0.5
    return (box[0] + box[3]) * 0.5, (box[1] + box[4]) * 0.5


def _body_bounds_tuple(body: Any) -> tuple[float, float, float, float, float, float] | None:
    box = getattr(body, "bounds", None)
    if box is None:
        return None
    lo = getattr(box, "minimum", None)
    hi = getattr(box, "maximum", None)
    if lo is not None and hi is not None:
        return (float(lo[0]), float(lo[1]), float(lo[2]), float(hi[0]), float(hi[1]), float(hi[2]))
    return (float(box[0]), float(box[1]), float(box[2]), float(box[3]), float(box[4]), float(box[5]))


def _body_face_types(faces: Sequence[Any]) -> dict[str, dict[str, int]]:
    per_body: dict[str, dict[str, int]] = {}
    for face in faces:
        bid = str(getattr(face, "body_id", "") or "")
        kind = str(getattr(face, "surface_type", "") or "").lower()
        counts = per_body.setdefault(bid, {})
        counts[kind] = counts.get(kind, 0) + 1
    return per_body


def _bodies_z_overlap_ratio(b1: tuple[float, ...], b2: tuple[float, ...]) -> float:
    overlap = max(0.0, min(b1[5], b2[5]) - max(b1[2], b2[2]))
    min_h = max(1e-6, min(b1[5] - b1[2], b2[5] - b2[2]))
    return overlap / min_h


def _is_wrapping_feature(
    core_bb: tuple[float, ...], feat_bb: tuple[float, ...]
) -> bool:
    if _bodies_z_overlap_ratio(core_bb, feat_bb) < 0.25:
        return False
    core_dx, core_dy = core_bb[3] - core_bb[0], core_bb[4] - core_bb[1]
    feat_dx, feat_dy = feat_bb[3] - feat_bb[0], feat_bb[4] - feat_bb[1]
    core_span = max(core_dx, core_dy, 1e-6)
    feat_span = max(feat_dx, feat_dy)
    cx_diff = abs((feat_bb[0] + feat_bb[3]) * 0.5 - (core_bb[0] + core_bb[3]) * 0.5)
    cy_diff = abs((feat_bb[1] + feat_bb[4]) * 0.5 - (core_bb[1] + core_bb[4]) * 0.5)
    return feat_span > core_span * 1.02 or math.hypot(cx_diff, cy_diff) <= 0.5 * core_span


def _is_core_face_set(ft: dict[str, int]) -> bool:
    return any(ft.get(k, 0) >= 1 for k in ("cylinder", "cone", "sphere"))


def _split_core_and_features(
    bodies: Sequence[Any], per_body: dict[str, dict[str, int]]
) -> tuple[list[Any], list[Any]]:
    cores: list[Any] = []
    features: list[Any] = []
    for body in bodies:
        bid = str(getattr(body, "body_id", getattr(body, "id", "")) or "")
        ft = per_body.get(bid, {})
        if ft.get("bsplinesurface", 0) >= 1:
            features.append(body)
        elif _is_core_face_set(ft):
            cores.append(body)
    return cores, features


def _looks_like_substrate_and_conformal_feature(
    bodies: Sequence[Any], faces: Sequence[Any], face_types: dict[str, int]
) -> bool:
    """Detect a central mandrel/substrate body wrapped by helical or freeform feature body(ies)."""
    if not (2 <= len(bodies) <= 4):
        return False
    if face_types.get("torus", 0) > 0 or face_types.get("bsplinesurface", 0) < 1:
        return False
    cores, features = _split_core_and_features(bodies, _body_face_types(faces))
    if len(cores) != 1 or not features:
        return False
    core_bb = _body_bounds_tuple(cores[0])
    if core_bb is None:
        return False
    feat_bbs = [_body_bounds_tuple(feat) for feat in features]
    return all(bb is not None and _is_wrapping_feature(core_bb, bb) for bb in feat_bbs)


def _looks_like_single_body_impeller(
    bodies: Sequence[Any],
    faces: Sequence[Any],
    face_types: dict[str, int],
) -> bool:
    """Detect a single-body impeller/rotor via periodic radial fin centroids around a central hub."""
    if len(bodies) != 1 or not faces:
        return False
    if face_types.get("cylinder", 0) < 1 and face_types.get("cone", 0) < 1:
        return False
    bb = _body_bounds_tuple(bodies[0])
    if bb is None:
        return False
    cx0, cy0 = (bb[0] + bb[3]) * 0.5, (bb[1] + bb[4]) * 0.5
    max_r = max(bb[3] - bb[0], bb[4] - bb[1]) * 0.5
    if max_r < 2.0:
        return False
    angles = _outer_blade_angles(faces, cx0, cy0, max_r)
    if len(angles) < 6:
        return False
    return _has_periodic_angular_clusters(angles)


def _outer_blade_angles(
    faces: Sequence[Any], cx0: float, cy0: float, max_r: float
) -> list[float]:
    angles: list[float] = []
    for face in faces:
        stype = str(getattr(face, "surface_type", "") or "").lower()
        if stype not in {"bsplinesurface", "plane"}:
            continue
        c = getattr(face, "centroid", None)
        if c is None or len(c) < 2:
            continue
        r = math.hypot(float(c[0]) - cx0, float(c[1]) - cy0)
        if 0.35 * max_r <= r <= max_r * 1.05:
            angles.append(math.degrees(math.atan2(float(c[1]) - cy0, float(c[0]) - cx0)) % 360.0)
    return sorted(angles)


def _has_periodic_angular_clusters(sorted_angles: list[float]) -> bool:
    bins = [0] * 12
    for ang in sorted_angles:
        bins[min(11, int(ang // 30.0))] += 1
    active = sum(1 for v in bins if v >= 1)
    if active < 3:
        return False
    # Periodic radial blades leave repeated multi-sector occupancy with balanced counts.
    return max(bins) >= 2 and (sum(bins) / max(active, 1)) >= 1.5 and active <= 12 and len(sorted_angles) >= 9


def _looks_like_rotary_axisymmetric(
    bodies: Sequence[Any],
    faces: Sequence[Any],
    face_types: dict[str, int],
) -> bool:
    """Detect axisymmetric shells/mandrels (cylinder, cone, filleted torus, stepped coaxial)."""
    if len(bodies) != 1 or not faces:
        return False
    rotary_count = (
        face_types.get("cylinder", 0)
        + face_types.get("cone", 0)
        + face_types.get("torus", 0)
    )
    if rotary_count < 1 or face_types.get("bsplinesurface", 0) > 0:
        return False
    total = max(len(faces), 1)
    plane_count = face_types.get("plane", 0)
    if (rotary_count + plane_count) < total * 0.85:
        return False
    bb = _body_bounds_tuple(bodies[0])
    if bb is None:
        return False
    dx, dy, dz = bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]
    if min(dx, dy) < 1.0 or dz < 1.0:
        return False
    return abs(dx - dy) <= max(dx, dy) * 0.25 and (rotary_count >= 2 or face_types.get("cone", 0) >= 1)


def _looks_like_curve_rib_or_edge_shell(
    bodies: Sequence[Any],
    faces: Sequence[Any],
) -> bool:
    """Detect thin ribs or open surface-edge geometries suited for Curve Workbench."""
    if not bodies or not faces:
        return False
    if any(not getattr(b, "is_solid", True) for b in bodies):
        return True
    if len(bodies) != 1:
        return False
    bb = _body_bounds_tuple(bodies[0])
    if bb is None:
        return False
    dims = sorted((bb[3] - bb[0], bb[4] - bb[1], bb[5] - bb[2]))
    return dims[0] > 0.0 and dims[0] <= 2.5 and (dims[2] / dims[0]) >= 12.0


def _looks_like_tube(bodies: Sequence[Any], face_types: dict[str, int]) -> bool:
    """Detect curved/straight hollow pipe assemblies (1-2 bodies with cylindrical/toroidal/spline walls).
    识别弯管/直管装配（1~2 个实体且含圆柱/圆环/B样条管壁特征）。
    """
    if not (1 <= len(bodies) <= 2):
        return False
    cyl = face_types.get("cylinder", 0)
    torus = face_types.get("torus", 0)
    bspline = face_types.get("bsplinesurface", 0)
    if (torus >= 2) or (cyl >= 2 and torus >= 1):
        return True
    if cyl >= 2 and bspline >= 1:
        if len(bodies) == 1:
            return True
        b0 = _body_bounds_tuple(bodies[0])
        b1 = _body_bounds_tuple(bodies[1])
        return b0 is None or b1 is None or _bodies_z_overlap_ratio(b0, b1) <= 0.15
    return False


__all__ = [
    "IssueGuidance",
    "WORKBENCH_DISPLAY",
    "WorkbenchMismatchNotice",
    "WorkbenchRecommendation",
    "check_workbench_mismatch",
    "recommend_workbench_for_mesh",
    "recommend_workbench_for_step",
    "translate_issue_to_guidance",
]
