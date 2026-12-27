"""Persistent Bambu-style process craft presets and last-used parameter memory.

仿拓竹（Bambu Studio）打印工艺预设与“上次修改自动记忆”存储：
- 任意工作台或工艺选项卡修改参数后，自动持久化到本地 JSON（last_used），下次启动自动恢复；
- 支持用户将当前工艺参数命名保存为自定义预设、在下拉框中随时切换或删除；
- 支持一键恢复系统默认参数，并在多工作台已挂载的工艺面板之间实时同步。
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from weakref import WeakSet

from ..postprocessing.process_gcode import ProcessGCodeSettings

BUILTIN_PRESET_LABELS: dict[str, tuple[str, str]] = {
    "standard": ("0.20 mm 标准 PLA（系统默认）", "0.20 mm Standard PLA (Default)"),
    "fine": ("0.16 mm 精细质量 PLA", "0.16 mm Fine Quality PLA"),
    "draft": ("0.28 mm 快速原型 PLA", "0.28 mm Fast Draft PLA"),
}

DEFAULT_CRAFT_PARAMS: dict[str, Any] = {
    "layer_height_mm": 0.20,
    "first_layer_height_mm": 0.20,
    "bead_width_mm": 0.42,
    "seam_position": "aligned",
    "wipe_distance_mm": 1.0,
    "wall_loops": 2,
    "top_shell_layers": 4,
    "bottom_shell_layers": 3,
    "infill_density_percent": 20,
    "infill_pattern": "grid",
    "infill_angle_deg": 45.0,
    "infill_wall_overlap_percent": 15,
    "link_zigzag": True,
    "print_speed_mm_s": 40.0,
    "travel_speed_mm_s": 100.0,
    "first_layer_speed_factor": 0.60,
    "z_hop_mm": 0.60,
    "adhesion_type": "skirt",
    "adhesion_lines": 2,
    "skirt_distance_mm": 3.0,
    "fan_speed_percent": 100.0,
    "first_layer_fan_off": True,
    "min_layer_time_s": 8.0,
    "flow_ratio": 1.0,
}

BUILTIN_CRAFT_PRESETS: dict[str, dict[str, Any]] = {
    "standard": dict(DEFAULT_CRAFT_PARAMS),
    "fine": {
        **DEFAULT_CRAFT_PARAMS,
        "layer_height_mm": 0.16,
        "first_layer_height_mm": 0.20,
        "bead_width_mm": 0.40,
        "print_speed_mm_s": 30.0,
        "wall_loops": 3,
    },
    "draft": {
        **DEFAULT_CRAFT_PARAMS,
        "layer_height_mm": 0.28,
        "first_layer_height_mm": 0.28,
        "bead_width_mm": 0.46,
        "print_speed_mm_s": 60.0,
        "wall_loops": 2,
        "infill_density_percent": 15,
    },
}

USER_PRESET_PREFIX = "user:"


def preset_store_path() -> Path:
    """Return the JSON file path used to persist craft presets and last-used values."""
    override = os.environ.get("FIVE_AXIS_PRESET_STORE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".five_axis_slicer" / "craft_presets.json"


def normalize_craft_params(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Merge *raw* over :data:`DEFAULT_CRAFT_PARAMS` with safe type coercion."""
    result = dict(DEFAULT_CRAFT_PARAMS)
    if not isinstance(raw, Mapping):
        return result
    for key, default_val in DEFAULT_CRAFT_PARAMS.items():
        if key not in raw or raw[key] is None:
            continue
        val = raw[key]
        try:
            if isinstance(default_val, bool):
                result[key] = bool(val)
            elif isinstance(default_val, int):
                result[key] = int(val)
            elif isinstance(default_val, float):
                fval = float(val)
                if fval == fval:  # not NaN
                    result[key] = fval
            else:
                result[key] = str(val)
        except (TypeError, ValueError):
            continue
    return result


def params_equal(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """Compare two craft parameter dicts with float tolerance."""
    a = normalize_craft_params(left)
    b = normalize_craft_params(right)
    for key, default_val in DEFAULT_CRAFT_PARAMS.items():
        va, vb = a[key], b[key]
        if isinstance(default_val, float):
            if abs(float(va) - float(vb)) > 1e-4:
                return False
        elif va != vb:
            return False
    return True


def craft_params_to_process_settings(params: Mapping[str, Any]) -> ProcessGCodeSettings:
    norm = normalize_craft_params(params)
    return ProcessGCodeSettings(
        flow_ratio=float(norm["flow_ratio"]),
        first_layer_speed_factor=float(norm["first_layer_speed_factor"]),
        min_layer_time_s=float(norm["min_layer_time_s"]),
        fan_speed_percent=float(norm["fan_speed_percent"]),
        first_layer_fan_off=bool(norm["first_layer_fan_off"]),
    )


def _read_store_dict(path: Path | None = None) -> dict[str, Any]:
    target = preset_store_path() if path is None else path
    if not target.is_file():
        return {
            "schema_version": 1,
            "active_preset": "standard",
            "last_used": dict(DEFAULT_CRAFT_PARAMS),
            "user_presets": {},
        }
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("invalid store root")
    except Exception:
        return {
            "schema_version": 1,
            "active_preset": "standard",
            "last_used": dict(DEFAULT_CRAFT_PARAMS),
            "user_presets": {},
        }
    raw_user = data.get("user_presets")
    user_presets: dict[str, dict[str, Any]] = {}
    if isinstance(raw_user, Mapping):
        for name, vals in raw_user.items():
            clean_name = str(name).strip()
            if clean_name and isinstance(vals, Mapping):
                user_presets[clean_name] = normalize_craft_params(vals)
    active = str(data.get("active_preset") or "standard")
    if active.startswith(USER_PRESET_PREFIX):
        if active[len(USER_PRESET_PREFIX):] not in user_presets:
            active = "standard"
    elif active not in BUILTIN_CRAFT_PRESETS:
        active = "standard"
    return {
        "schema_version": 1,
        "active_preset": active,
        "last_used": normalize_craft_params(data.get("last_used")),
        "user_presets": user_presets,
    }


def _write_store_dict(payload: Mapping[str, Any], path: Path | None = None) -> None:
    target = preset_store_path() if path is None else path
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(tmp, target)
    except OSError:
        # Never crash GUI if user home directory is read-only in a sandboxed test.
        return


_LIVE_PANELS: WeakSet[Any] = WeakSet()


def register_craft_panel(panel: Any) -> None:
    _LIVE_PANELS.add(panel)


def broadcast_craft_sync(source_panel: Any, active_key: str, params: Mapping[str, Any]) -> None:
    """Propagate preset list and parameter edits across all mounted workbench craft panels."""
    for panel in list(_LIVE_PANELS):
        if panel is source_panel:
            continue
        sync_fn = getattr(panel, "sync_from_store", None)
        if callable(sync_fn):
            try:
                sync_fn(active_key, params)
            except Exception:
                continue


def load_craft_state(path: Path | None = None) -> tuple[str, dict[str, Any], dict[str, dict[str, Any]]]:
    """Return ``(active_preset_key, last_used_params, user_presets_by_name)``."""
    data = _read_store_dict(path)
    return data["active_preset"], data["last_used"], data["user_presets"]


def load_last_process_settings(path: Path | None = None) -> ProcessGCodeSettings:
    """Load the last-used :class:`ProcessGCodeSettings` for startup initialization."""
    _, last_used, _ = load_craft_state(path)
    return craft_params_to_process_settings(last_used)


def save_last_craft_state(
    active_preset: str,
    params: Mapping[str, Any],
    *,
    path: Path | None = None,
) -> None:
    """Persist the user's latest edited craft parameters and active preset key."""
    data = _read_store_dict(path)
    data["active_preset"] = str(active_preset or "standard")
    data["last_used"] = normalize_craft_params(params)
    _write_store_dict(data, path)


def save_user_craft_preset(
    name: str,
    params: Mapping[str, Any],
    *,
    path: Path | None = None,
) -> str:
    """Save *params* under a named user preset and return its combo key ``user:<name>``."""
    clean = str(name).strip()
    if not clean:
        raise ValueError("preset name cannot be empty")
    data = _read_store_dict(path)
    norm = normalize_craft_params(params)
    data["user_presets"][clean] = norm
    key = f"{USER_PRESET_PREFIX}{clean}"
    data["active_preset"] = key
    data["last_used"] = norm
    _write_store_dict(data, path)
    return key


def delete_user_craft_preset(
    name: str,
    *,
    path: Path | None = None,
) -> bool:
    """Delete a named user preset; returns True if it existed."""
    clean = str(name).strip()
    data = _read_store_dict(path)
    if clean not in data["user_presets"]:
        return False
    del data["user_presets"][clean]
    if data["active_preset"] == f"{USER_PRESET_PREFIX}{clean}":
        data["active_preset"] = "standard"
    _write_store_dict(data, path)
    return True


def preset_params_for_key(
    key: str,
    user_presets: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Resolve parameter values for a built-in or ``user:<name>`` preset key."""
    if key.startswith(USER_PRESET_PREFIX):
        name = key[len(USER_PRESET_PREFIX):]
        if user_presets and name in user_presets:
            return normalize_craft_params(user_presets[name])
    return dict(BUILTIN_CRAFT_PRESETS.get(key, DEFAULT_CRAFT_PARAMS))


def load_last_infill_params(path: Path | None = None) -> dict[str, Any]:
    """Return normalized last-used shell & sparse-infill parameters for all workbenches."""
    _, last_used, _ = load_craft_state(path)
    return {
        "wall_loops": int(last_used["wall_loops"]),
        "top_shell_layers": int(last_used["top_shell_layers"]),
        "bottom_shell_layers": int(last_used["bottom_shell_layers"]),
        "infill_density_percent": int(last_used["infill_density_percent"]),
        "infill_pattern": str(last_used["infill_pattern"]),
        "infill_angle_deg": float(last_used["infill_angle_deg"]),
        "infill_wall_overlap_percent": int(last_used["infill_wall_overlap_percent"]),
        "link_zigzag": bool(last_used["link_zigzag"]),
    }


__all__ = [
    "BUILTIN_CRAFT_PRESETS",
    "BUILTIN_PRESET_LABELS",
    "DEFAULT_CRAFT_PARAMS",
    "USER_PRESET_PREFIX",
    "broadcast_craft_sync",
    "craft_params_to_process_settings",
    "delete_user_craft_preset",
    "load_craft_state",
    "load_last_infill_params",
    "load_last_process_settings",
    "normalize_craft_params",
    "params_equal",
    "preset_params_for_key",
    "preset_store_path",
    "register_craft_panel",
    "save_last_craft_state",
    "save_user_craft_preset",
]
