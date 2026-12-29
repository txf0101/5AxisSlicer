"""Curated built-in presets, clean bilingual display names, and user-library persistence
for 5-axis Machines, Nozzles, and Filaments (with flow ratio & fan speed extras).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, replace
from typing import Any

from .library import UserResourceLibrary, default_user_resource_library_root
from .machine import BuildSurface, JointSpec, MachineProfile, MountDatum
from .machine_catalog import infer_machine_architecture
from .resources import (
    MaterialProfile,
    MaterialRecommendations,
    NozzleProfile,
    SourceReference,
)

_SETTINGS_ORG = "5AxisSclicer"
_SETTINGS_APP = "5AxisSclicer V2.0"
_FILAMENT_EXTRAS_KEY = "filament_extra_specs_json"

HIDDEN_REFERENCE_MACHINE_IDS = frozenset(
    {
        "builtin.machine.cartesian_reference.v1",
        "builtin.machine.generic_xyzac_reference.v1",
    }
)


@dataclass(frozen=True, slots=True)
class FilamentExtraSpec:
    flow_ratio: float = 1.0
    fan_percent: int = 100
    pressure_advance: float | None = None
    max_volumetric_speed_mm3_s: float | None = None
    nozzle_temp_c: float | None = None
    bed_temp_c: float | None = None

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "flow_ratio": float(self.flow_ratio),
            "fan_percent": int(self.fan_percent),
        }
        if self.pressure_advance is not None:
            payload["pressure_advance"] = float(self.pressure_advance)
        if self.max_volumetric_speed_mm3_s is not None:
            payload["max_volumetric_speed_mm3_s"] = float(self.max_volumetric_speed_mm3_s)
        if self.nozzle_temp_c is not None:
            payload["nozzle_temp_c"] = float(self.nozzle_temp_c)
        if self.bed_temp_c is not None:
            payload["bed_temp_c"] = float(self.bed_temp_c)
        return payload

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> FilamentExtraSpec:
        return cls(
            flow_ratio=max(0.5, min(1.5, float(data.get("flow_ratio", 1.0)))),
            fan_percent=max(0, min(100, int(data.get("fan_percent", 100)))),
            pressure_advance=_opt_clamped(data.get("pressure_advance"), 0.0, 2.0),
            max_volumetric_speed_mm3_s=_opt_clamped(
                data.get("max_volumetric_speed_mm3_s"), 0.1, 200.0
            ),
            nozzle_temp_c=_opt_clamped(data.get("nozzle_temp_c"), 150.0, 380.0),
            bed_temp_c=_opt_clamped(data.get("bed_temp_c"), 0.0, 150.0),
        )


def _opt_clamped(raw: Any, lo: float, hi: float) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return max(lo, min(hi, val))


_LOCAL_SOURCE = SourceReference(
    title="5AxisSclicer Built-in Filament Catalog",
    url="https://local.5axissclicer/catalog",
    revision="v2",
    file_path="preset_catalog.py",
    sha256=hashlib.sha256(b"5AxisSclicer.preset_catalog.v2").hexdigest(),
)

_PRESET_FILAMENTS: tuple[tuple[str, str, str, float, float, float, float, float, int], ...] = (
    # id_slug, zh_name, material, diameter, density, noz_temp, bed_temp, flow, fan
    ("pla", "通用 PLA / Generic PLA", "PLA", 1.75, 1.24, 210.0, 60.0, 1.00, 100),
    ("petg", "通用 PETG / Generic PETG", "PETG", 1.75, 1.27, 235.0, 70.0, 0.98, 50),
    ("abs", "通用 ABS / Generic ABS", "ABS", 1.75, 1.05, 250.0, 95.0, 0.98, 20),
    ("asa", "通用 ASA / Generic ASA", "ASA", 1.75, 1.07, 255.0, 95.0, 0.98, 20),
    ("tpu95a", "柔性 TPU 95A / Flexible TPU 95A", "TPU", 1.75, 1.21, 225.0, 50.0, 1.02, 60),
    ("pacf", "尼龙碳纤 PA-CF / Nylon PA-CF", "PA-CF", 1.75, 1.18, 280.0, 80.0, 0.98, 15),
    ("pc", "聚碳酸酯 PC / Polycarbonate PC", "PC", 1.75, 1.20, 275.0, 105.0, 0.98, 15),
)

_PRESET_NOZZLE_ORIFICES: tuple[float, ...] = (0.2, 0.4, 0.6, 0.8, 1.0)

_DEFAULT_EXTRAS_BY_MAT: dict[str, FilamentExtraSpec] = {
    row[2]: FilamentExtraSpec(flow_ratio=row[7], fan_percent=row[8]) for row in _PRESET_FILAMENTS
}


def _slug(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")
    return cleaned or hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]


def _load_extras_store() -> dict[str, FilamentExtraSpec]:
    try:
        from PyQt5.QtCore import QSettings

        raw = QSettings(_SETTINGS_ORG, _SETTINGS_APP).value(_FILAMENT_EXTRAS_KEY, "")
        if isinstance(raw, str) and raw.strip():
            data = json.loads(raw)
            if isinstance(data, dict):
                return {
                    str(k): FilamentExtraSpec.from_json(v)
                    for k, v in data.items()
                    if isinstance(v, dict)
                }
    except Exception:
        pass
    return {}


def _save_extras_store(store: dict[str, FilamentExtraSpec]) -> None:
    try:
        from PyQt5.QtCore import QSettings

        settings = QSettings(_SETTINGS_ORG, _SETTINGS_APP)
        settings.setValue(
            _FILAMENT_EXTRAS_KEY,
            json.dumps({k: v.to_json() for k, v in store.items()}, ensure_ascii=False),
        )
        settings.sync()
    except Exception:
        pass


def filament_extra_spec(profile: MaterialProfile | None) -> FilamentExtraSpec:
    if profile is None:
        return FilamentExtraSpec()
    store = _load_extras_store()
    if profile.resource_id in store:
        return store[profile.resource_id]
    return _DEFAULT_EXTRAS_BY_MAT.get(profile.material, FilamentExtraSpec())


def build_nozzle_envelope(
    orifice_mm: float,
    length_mm: float,
    *,
    tip_radius_mm: float | None = None,
    cone_z_mm: float | None = None,
    upper_radius_mm: float = 3.0,
) -> tuple[tuple[float, float], ...]:
    orifice = max(0.05, float(orifice_mm))
    length = max(4.0, float(length_mm))
    r0 = max(
        orifice * 0.5, float(tip_radius_mm) if tip_radius_mm is not None else orifice * 0.5 + 0.15
    )
    r_top = max(r0 + 0.2, float(upper_radius_mm))
    z_cone = (
        max(1.0, min(length - 0.5, float(cone_z_mm)))
        if cone_z_mm is not None
        else min(max(1.8, length * 0.25), max(1.8, length - 0.5))
    )
    r_mid = max(r0, min(r_top, r_top * 0.84))
    return ((r0, 0.0), (r_mid, z_cone), (r_top, length))


def builtin_extra_material_profiles() -> tuple[MaterialProfile, ...]:
    items: list[MaterialProfile] = []
    for slug, label, mat, diam, density, n_temp, b_temp, _flow, _fan in _PRESET_FILAMENTS:
        items.append(
            MaterialProfile(
                resource_id=f"builtin.material.catalog.{slug}.v1",
                display_name=label,
                brand="Generic",
                material=mat,
                guid=f"5ax-catalog-{slug}-v1",
                upstream_version=1,
                filament_diameter_mm=diam,
                density_g_cm3=density,
                recommendations=MaterialRecommendations(n_temp, b_temp),
                source=_LOCAL_SOURCE,
                review_required=False,
                review_confirmed=True,
                is_builtin=True,
            )
        )
    return tuple(items)


def builtin_extra_nozzle_profiles() -> tuple[NozzleProfile, ...]:
    items: list[NozzleProfile] = []
    for orifice in _PRESET_NOZZLE_ORIFICES:
        tag = f"{orifice:.1f}".replace(".", "_")
        length = 12.5
        items.append(
            NozzleProfile(
                resource_id=f"builtin.nozzle.catalog.{tag}.v1",
                display_name=f"{orifice:.1f} mm 标准喷嘴 / {orifice:.1f} mm Standard Nozzle",
                orifice_diameter_mm=orifice,
                filament_diameter_mm=1.75,
                interface="M6",
                length_mm=length,
                construction_material="brass",
                temperature_limit_c=300.0,
                outer_profile_rz_mm=build_nozzle_envelope(orifice, length),
                source=_LOCAL_SOURCE,
                is_builtin=True,
            )
        )
    return tuple(items)


def list_step2_machines(controller: Any) -> list[MachineProfile]:
    """Return user-facing 5-axis machines (filtering internal reference-only templates)."""
    raw = list(controller.available_resource_profiles("machine"))
    active_snap = controller.setup.machine
    active_id = "" if active_snap is None else str(getattr(active_snap, "resource_id", ""))
    filtered = [
        m
        for m in raw
        if str(m.profile_id) not in HIDDEN_REFERENCE_MACHINE_IDS or str(m.profile_id) == active_id
    ]
    return filtered or raw


def list_step2_nozzles(controller: Any) -> list[NozzleProfile]:
    """Return curated standard nozzles (0.2–1.0 mm) plus user custom nozzles."""
    lib = UserResourceLibrary(default_user_resource_library_root())
    catalog = list(builtin_extra_nozzle_profiles())
    seen = {n.resource_id for n in catalog}
    for prof in lib.scan_user_profiles("nozzle").profiles:
        if isinstance(prof, NozzleProfile) and prof.resource_id not in seen:
            catalog.append(prof)
            seen.add(prof.resource_id)
    active_snap = controller.setup.nozzle
    active_id = "" if active_snap is None else str(getattr(active_snap, "resource_id", ""))
    if active_id and active_id not in seen:
        for orig in controller.available_resource_profiles("nozzle"):
            if orig.resource_id == active_id:
                catalog.insert(0, orig)
                break
    return catalog


def list_step2_materials(controller: Any) -> list[MaterialProfile]:
    """Return curated industrial filaments (PLA/PETG/ABS/ASA/TPU/PA-CF/PC) + user custom."""
    lib = UserResourceLibrary(default_user_resource_library_root())
    catalog = list(builtin_extra_material_profiles())
    seen = {m.resource_id for m in catalog}
    for prof in lib.scan_user_profiles("material").profiles:
        if isinstance(prof, MaterialProfile) and prof.resource_id not in seen:
            catalog.append(prof)
            seen.add(prof.resource_id)
    active_snap = controller.setup.material
    active_id = "" if active_snap is None else str(getattr(active_snap, "resource_id", ""))
    if active_id and active_id not in seen:
        for orig in controller.available_resource_profiles("material"):
            if orig.resource_id == active_id:
                catalog.insert(0, orig)
                break
    return catalog


def clean_resource_display_name(profile: Any, language: str) -> str:
    """Return crisp localized industrial name without internal developer suffixes."""
    from ..i18n_catalog import normalize_language_code, translate_en_text

    code = normalize_language_code(language)
    is_en = code != "zh"
    raw = str(getattr(profile, "display_name", None) or getattr(profile, "name", None) or "")
    if " / " in raw:
        zh_part, en_part = raw.split(" / ", 1)
        base = en_part.strip() if is_en else zh_part.strip()
    elif isinstance(profile, NozzleProfile):
        orifice = profile.orifice_diameter_mm
        if "identity" in raw.lower():
            base = f"{orifice:.1f} mm Standard Nozzle" if is_en else f"{orifice:.1f} mm 标准喷嘴"
        else:
            base = raw
    elif isinstance(profile, MaterialProfile):
        if raw.lower().startswith("cura generic "):
            mat = profile.material
            base = f"Generic {mat}" if is_en else f"通用 {mat}"
        else:
            base = raw
    else:
        base = raw
    if isinstance(profile, MaterialProfile):
        rec = profile.recommendations
        result = f"{base} ({profile.filament_diameter_mm:.2f} mm · {rec.nozzle_temperature_c:.0f}/{rec.build_plate_temperature_c:.0f}°C)"
    else:
        result = base
    return translate_en_text(result, code) if code not in {"zh", "en"} else result


def save_custom_material(
    *,
    name: str,
    material_type: str,
    diameter_mm: float,
    density_g_cm3: float,
    nozzle_temp_c: float,
    bed_temp_c: float,
    flow_ratio: float,
    fan_percent: int,
    pressure_advance: float | None = None,
    max_volumetric_speed_mm3_s: float | None = None,
    existing_id: str | None = None,
) -> MaterialProfile:
    rid = (
        existing_id
        if (existing_id and existing_id.startswith("user.material."))
        else f"user.material.{_slug(name)}"
    )
    profile = MaterialProfile(
        resource_id=rid,
        display_name=name.strip(),
        brand="Custom",
        material=material_type.strip() or "Custom",
        guid=f"user-mat-{_slug(rid)}",
        upstream_version=1,
        filament_diameter_mm=float(diameter_mm),
        density_g_cm3=float(density_g_cm3),
        recommendations=MaterialRecommendations(float(nozzle_temp_c), float(bed_temp_c)),
        source=_LOCAL_SOURCE,
        review_required=False,
        review_confirmed=True,
        is_builtin=False,
    )
    lib = UserResourceLibrary(default_user_resource_library_root())
    lib.save(profile)
    store = _load_extras_store()
    store[rid] = FilamentExtraSpec(
        flow_ratio=float(flow_ratio),
        fan_percent=int(fan_percent),
        pressure_advance=pressure_advance,
        max_volumetric_speed_mm3_s=max_volumetric_speed_mm3_s,
        nozzle_temp_c=float(nozzle_temp_c),
        bed_temp_c=float(bed_temp_c),
    )
    _save_extras_store(store)
    return profile


def save_custom_nozzle(
    *,
    name: str,
    orifice_mm: float,
    length_mm: float,
    tip_radius_mm: float,
    cone_z_mm: float,
    upper_radius_mm: float,
    temp_limit_c: float,
    existing_id: str | None = None,
) -> NozzleProfile:
    rid = (
        existing_id
        if (existing_id and existing_id.startswith("user.nozzle."))
        else f"user.nozzle.{_slug(name)}"
    )
    profile = NozzleProfile(
        resource_id=rid,
        display_name=name.strip(),
        orifice_diameter_mm=float(orifice_mm),
        filament_diameter_mm=1.75,
        interface="M6",
        length_mm=float(length_mm),
        construction_material="custom",
        temperature_limit_c=float(temp_limit_c),
        outer_profile_rz_mm=build_nozzle_envelope(
            orifice_mm,
            length_mm,
            tip_radius_mm=tip_radius_mm,
            cone_z_mm=cone_z_mm,
            upper_radius_mm=upper_radius_mm,
        ),
        source=_LOCAL_SOURCE,
        is_builtin=False,
    )
    lib = UserResourceLibrary(default_user_resource_library_root())
    lib.save(profile)
    return profile


def _override_joint(
    j: JointSpec,
    tilt_id: str,
    tx: float,
    ty: float,
    tz: float,
    t_lo: float,
    t_hi: float,
    vel: float,
    c_limits_deg: tuple[float | None, float | None] = (-360.0, 360.0),
) -> JointSpec:
    if j.joint_id == "X":
        hx = 0.5 * float(tx)
        return replace(j, soft_limit_min=-hx, soft_limit_max=hx, max_velocity=float(vel))
    if j.joint_id == "Y":
        hy = 0.5 * float(ty)
        return replace(j, soft_limit_min=-hy, soft_limit_max=hy, max_velocity=float(vel))
    if j.joint_id == "Z":
        return replace(j, soft_limit_min=-40.0, soft_limit_max=float(tz))
    if j.joint_id == tilt_id:
        return replace(
            j, soft_limit_min=math.radians(float(t_lo)), soft_limit_max=math.radians(float(t_hi))
        )
    if j.joint_id == "C":
        c_lo, c_hi = c_limits_deg
        if c_lo is None and c_hi is None:
            return replace(j, soft_limit_min=None, soft_limit_max=None)
        lo_rad = math.radians(float(-360.0 if c_lo is None else c_lo))
        hi_rad = math.radians(float(360.0 if c_hi is None else c_hi))
        return replace(j, soft_limit_min=lo_rad, soft_limit_max=hi_rad)
    return j


def _build_custom_robot_profile(
    rid: str, name: str, travels: tuple[float, float, float], table_diameter_mm: float
) -> MachineProfile:
    from .machine_catalog import robotic_arm_6axis_profile

    reach_scale = max(0.75, min(2.2, max(travels[0], travels[1]) / 320.0))
    return robotic_arm_6axis_profile(
        profile_id=rid,
        name=name,
        bed_diameter_mm=float(table_diameter_mm),
        base_x_mm=-420.0 * reach_scale,
        l2_mm=360.0 * reach_scale,
        d4_mm=340.0 * reach_scale,
    )


def _build_custom_machine_profile(
    rid: str,
    name: str,
    architecture: str,
    travels: tuple[float, float, float],
    table_diameter_mm: float,
    tilt_limits: tuple[float, float],
    max_speed_mm_s: float,
    c_limits_deg: tuple[float | None, float | None] = (-360.0, 360.0),
) -> MachineProfile:
    if architecture == "robotic_arm_6axis":
        return _build_custom_robot_profile(rid, name, travels, table_diameter_mm)
    from .machine_catalog import corexy_ac_profile, head_table_bc_profile, i3_ac_profile

    if architecture == "head_table_bc":
        template = head_table_bc_profile()
    elif architecture == "i3_ac":
        template = i3_ac_profile()
    else:
        template = corexy_ac_profile()
    tilt_id = "B" if architecture == "head_table_bc" else "A"
    tx, ty, tz = travels
    t_lo, t_hi = tilt_limits
    joints = tuple(
        _override_joint(j, tilt_id, tx, ty, tz, t_lo, t_hi, max_speed_mm_s, c_limits_deg)
        for j in template.joints
    )
    plate = BuildSurface(
        f"{_slug(rid)}_plate", f"{name} plate", "circle",
        diameter_mm=float(table_diameter_mm), thickness_mm=8.0,
    )
    datum = MountDatum("build_plate_mount", "Rotary center", "c_table", build_surface_id=plate.surface_id)
    return MachineProfile(
        rid, name, 1, joints, (datum,), (plate,),
        template.root_link_id, template.tool_link_id, template.workpiece_link_id,
        reference_only=False, manufacturer="Custom", model=f"Custom {architecture}",
        source_uri=f"user://machine/{_slug(rid)}",
    ).validate()


def save_custom_machine(
    *,
    name: str,
    architecture: str,
    travel_x_mm: float,
    travel_y_mm: float,
    travel_z_mm: float,
    table_diameter_mm: float,
    tilt_min_deg: float,
    tilt_max_deg: float,
    max_speed_mm_s: float,
    c_min_deg: float | None = -360.0,
    c_max_deg: float | None = 360.0,
    c_unlimited: bool = False,
    existing_id: str | None = None,
) -> MachineProfile:
    rid = (
        existing_id
        if (existing_id and existing_id.startswith("user.machine."))
        else f"user.machine.{_slug(name)}"
    )
    c_limits = (None, None) if c_unlimited else (c_min_deg, c_max_deg)
    profile = _build_custom_machine_profile(
        rid,
        name.strip(),
        architecture,
        (travel_x_mm, travel_y_mm, travel_z_mm),
        table_diameter_mm,
        (tilt_min_deg, tilt_max_deg),
        max_speed_mm_s,
        c_limits,
    )
    UserResourceLibrary(default_user_resource_library_root()).save(profile)
    return profile


def _joint_span_or(jm: Any, jid: str, default: float) -> float:
    j = jm.get(jid)
    if j is None or j.soft_limit_max is None:
        return default
    hi = float(j.soft_limit_max)
    lo = float(j.soft_limit_min) if j.soft_limit_min is not None else 0.0
    if jid in ("X", "Y") and lo < 0.0:
        return hi - lo
    return hi


def _tilt_limits_deg(jm: Any, arch: str) -> tuple[float, float]:
    if arch == "robotic_arm_6axis" and "J5" in jm:
        j = jm["J5"]
        return (
            math.degrees(float(j.soft_limit_min)) if j.soft_limit_min is not None else -135.0,
            math.degrees(float(j.soft_limit_max)) if j.soft_limit_max is not None else 135.0,
        )
    tid = "B" if (arch == "head_table_bc" and "B" in jm) else "A"
    lo, hi = (-95.0, 95.0) if arch == "head_table_bc" else (-105.0, 105.0)
    j = jm.get(tid)
    if j is None:
        return lo, hi
    return (
        math.degrees(float(j.soft_limit_min)) if j.soft_limit_min is not None else lo,
        math.degrees(float(j.soft_limit_max)) if j.soft_limit_max is not None else hi,
    )


def machine_c_limits_deg(
    profile: MachineProfile | None,
) -> tuple[float | None, float | None]:
    """Return C-axis soft limits in degrees, or ``(None, None)`` for slip-ring unlimited C."""
    jm = profile.joint_map if profile is not None else {}
    j = jm.get("C") or jm.get("J6")
    if j is None:
        return -360.0, 360.0
    if j.soft_limit_min is None and j.soft_limit_max is None:
        return None, None
    lo = -360.0 if j.soft_limit_min is None else math.degrees(float(j.soft_limit_min))
    hi = 360.0 if j.soft_limit_max is None else math.degrees(float(j.soft_limit_max))
    return lo, hi


def machine_summary_tuple(
    profile: MachineProfile | None,
) -> tuple[str, float, float, float, float, float, float, float]:
    """Extract editable machine parameters ``(arch, tx, ty, tz, diam, tilt_lo, tilt_hi, max_vel)``."""
    arch = infer_machine_architecture(profile)
    jm = profile.joint_map if profile is not None else {}
    surfaces = getattr(profile, "build_surfaces", ()) if profile is not None else ()
    diam = float(getattr(surfaces[0], "diameter_mm", None) or 220.0) if surfaces else 220.0
    if arch == "robotic_arm_6axis":
        t_lo, t_hi = _tilt_limits_deg(jm, arch)
        return arch, diam, diam, 350.0, diam, t_lo, t_hi, 250.0
    tx = _joint_span_or(jm, "X", 300.0)
    ty = _joint_span_or(jm, "Y", 300.0)
    tz = _joint_span_or(jm, "Z", 300.0)
    t_lo, t_hi = _tilt_limits_deg(jm, arch)
    jx = jm.get("X")
    vel = float(jx.max_velocity or 180.0) if jx is not None else 180.0
    return arch, tx, ty, tz, diam, t_lo, t_hi, vel


__all__ = [
    "FilamentExtraSpec",
    "HIDDEN_REFERENCE_MACHINE_IDS",
    "build_nozzle_envelope",
    "builtin_extra_material_profiles",
    "builtin_extra_nozzle_profiles",
    "clean_resource_display_name",
    "filament_extra_spec",
    "list_step2_machines",
    "list_step2_materials",
    "list_step2_nozzles",
    "machine_c_limits_deg",
    "machine_summary_tuple",
    "save_custom_machine",
    "save_custom_material",
    "save_custom_nozzle",
]
