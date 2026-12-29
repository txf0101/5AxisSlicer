"""5-mode quantitative slicer preview color mapping and legend widget.

Pure NumPy/RGB mapping (matplotlib-free) supporting:
1. ``role`` — Feature Role (特征类型)
2. ``speed`` — Surface Speed mm/s (实际表面速度)
3. ``layer_height`` — Layer Height mm (层高)
4. ``flow`` — Volumetric Flow mm³/s (体积流量)
5. ``tilt`` — Nozzle Tilt deg (喷嘴倾角)
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QLinearGradient, QPainter, QPaintEvent, QPen
from PyQt5.QtWidgets import QComboBox, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..gcode_preview import (
    DEFAULT_BEAD_WIDTH,
    DEFAULT_LAYER_HEIGHT,
    ROLE_COLORS,
    ROLE_NAMES,
)

PREVIEW_COLOR_MODES: tuple[str, ...] = ("role", "speed", "layer_height", "flow", "tilt")

_MODE_META: dict[str, tuple[str, str, str]] = {
    "role": ("特征类型", "Feature Role", ""),
    "speed": ("实际表面速度", "Surface Speed", "mm/s"),
    "layer_height": ("层高", "Layer Height", "mm"),
    "flow": ("体积流量", "Volumetric Flow", "mm³/s"),
    "tilt": ("喷嘴倾角", "Nozzle Tilt", "deg"),
}

_GPU_SCHEME_ALIAS: dict[str, str] = {
    "role": "role",
    "speed": "speed",
    "layer_height": "height",
    "height": "height",
    "flow": "flow",
    "tilt": "tilt",
}

# Matplotlib-free Turbo-inspired perceptual RGB stops (5 anchors over [0, 1]).
_TURBO_ANCHORS = np.asarray(
    [
        (0.122, 0.278, 0.800),
        (0.090, 0.659, 0.780),
        (0.161, 0.780, 0.349),
        (0.961, 0.769, 0.129),
        (0.902, 0.180, 0.141),
    ],
    dtype=np.float32,
)
_TURBO_POS = np.linspace(0.0, 1.0, len(_TURBO_ANCHORS), dtype=np.float32)

# Matplotlib-free Viridis-inspired RGB stops for nozzle tilt angle display.
_VIRIDIS_ANCHORS = np.asarray(
    [
        (0.267, 0.005, 0.329),
        (0.230, 0.322, 0.545),
        (0.128, 0.567, 0.551),
        (0.369, 0.789, 0.383),
        (0.993, 0.906, 0.144),
    ],
    dtype=np.float32,
)


@dataclass(frozen=True, slots=True)
class PreviewColorMapping:
    """Computed per-segment RGB colors plus numeric min/max legend metadata."""

    mode: str
    colors: np.ndarray
    vmin: float
    vmax: float
    unit: str


def normalize_color_mode(mode: str | None) -> str:
    """Normalize aliases (e.g. ``height`` -> ``layer_height``) to one of 5 canonical modes."""
    raw = str(mode or "role").strip().lower()
    if raw == "height":
        return "layer_height"
    return raw if raw in PREVIEW_COLOR_MODES else "role"


def sample_colormap(values_01: np.ndarray, *, palette: str = "turbo") -> np.ndarray:
    """Map normalized floats in ``[0, 1]`` to ``(N, 3)`` float32 RGB values."""
    t = np.clip(np.asarray(values_01, dtype=np.float32).reshape(-1), 0.0, 1.0)
    if t.size == 0:
        return np.empty((0, 3), dtype=np.float32)
    anchors = _VIRIDIS_ANCHORS if palette == "viridis" else _TURBO_ANCHORS
    out = np.empty((t.size, 3), dtype=np.float32)
    for ch in range(3):
        out[:, ch] = np.interp(t, _TURBO_POS, anchors[:, ch]).astype(np.float32)
    return out


def _tilt_deg_from_rotary_matrix(rot: np.ndarray) -> np.ndarray:
    if rot.ndim != 2 or rot.shape[1] == 0:
        return np.zeros((rot.shape[0] if rot.ndim >= 1 else 0,), dtype=np.float32)
    a = np.where(np.isfinite(rot[:, 0]), np.abs(rot[:, 0]), 0.0)
    b = (
        np.where(np.isfinite(rot[:, 1]), np.abs(rot[:, 1]), 0.0)
        if rot.shape[1] >= 2
        else np.zeros_like(a)
    )
    return np.maximum(a, b).astype(np.float32)


def _extract_from_mapping(data: Mapping[str, Any]) -> dict[str, np.ndarray]:
    ref = data.get("speed")
    if ref is None:
        ref = data.get("speeds")
    if ref is None:
        ref = data.get("layer_height")
    if ref is None:
        ref = data.get("flow")
    if ref is None:
        ref = data.get("tilt")
    if ref is None:
        ref = data.get("role_codes")
    n = int(len(ref)) if ref is not None else 0
    speed = np.asarray(data.get("speed", data.get("speeds", np.zeros(n))), dtype=np.float32)
    height = np.asarray(
        data.get("layer_height", data.get("heights", np.full(n, DEFAULT_LAYER_HEIGHT))),
        dtype=np.float32,
    )
    width = np.asarray(
        data.get("width", data.get("widths", np.full(n, DEFAULT_BEAD_WIDTH))),
        dtype=np.float32,
    )
    raw_flow = data.get("flow")
    flow = (
        np.asarray(raw_flow, dtype=np.float32)
        if raw_flow is not None
        else (speed * height * width).astype(np.float32)
    )
    raw_tilt = data.get("tilt")
    if raw_tilt is not None:
        tilt = np.abs(np.asarray(raw_tilt, dtype=np.float32))
    elif data.get("rotary_ends") is not None:
        tilt = _tilt_deg_from_rotary_matrix(np.asarray(data["rotary_ends"], dtype=np.float32))
    else:
        tilt = np.zeros(n, dtype=np.float32)
    role_codes = np.asarray(data.get("role_codes", np.zeros(n)), dtype=np.int32)
    return {
        "speed": speed.reshape(-1),
        "layer_height": height.reshape(-1),
        "flow": flow.reshape(-1),
        "tilt": tilt.reshape(-1),
        "role_codes": role_codes.reshape(-1),
    }


def _extract_from_timeline_arrays(ta: Any) -> dict[str, np.ndarray]:
    n = int(ta.count)
    feeds = np.asarray(ta.feedrates, dtype=np.float32)
    speed = np.where(np.isfinite(feeds) & (feeds > 0.0), feeds / 60.0, 0.0).astype(np.float32)
    heights = np.asarray(ta.heights, dtype=np.float32)
    height = np.where(np.isfinite(heights) & (heights > 0.0), heights, DEFAULT_LAYER_HEIGHT)
    widths = np.asarray(ta.widths, dtype=np.float32)
    width = np.where(np.isfinite(widths) & (widths > 0.0), widths, DEFAULT_BEAD_WIDTH)
    flow = (speed * height * width).astype(np.float32)
    tilt = _tilt_deg_from_rotary_matrix(np.asarray(ta.rotary_ends, dtype=np.float32))
    role_codes = np.asarray(ta.role_codes, dtype=np.int32)
    return {
        "speed": speed.reshape(n),
        "layer_height": height.astype(np.float32).reshape(n),
        "flow": flow.reshape(n),
        "tilt": tilt.reshape(n),
        "role_codes": role_codes.reshape(n),
    }


def _extract_from_segments(segments: Sequence[Any]) -> dict[str, np.ndarray]:
    n = len(segments)
    speed = np.empty(n, dtype=np.float32)
    height = np.empty(n, dtype=np.float32)
    flow = np.empty(n, dtype=np.float32)
    tilt = np.empty(n, dtype=np.float32)
    role_codes = np.zeros(n, dtype=np.int32)
    role_to_idx = {name: i for i, name in enumerate(ROLE_NAMES)}
    for i, seg in enumerate(segments):
        feed = getattr(seg, "feedrate", None)
        spd = float(feed) / 60.0 if feed is not None and float(feed) > 0.0 else 0.0
        h = float(getattr(seg, "height", None) or DEFAULT_LAYER_HEIGHT)
        w = float(getattr(seg, "width", None) or DEFAULT_BEAD_WIDTH)
        speed[i] = spd
        height[i] = h
        flow[i] = spd * h * w
        rot = getattr(seg, "rotary_end", None) or {}
        tilt[i] = max(abs(float(rot.get("A", 0.0))), abs(float(rot.get("B", 0.0))))
        role_codes[i] = role_to_idx.get(str(getattr(seg, "extrusion_role", "unknown")), 0)
    return {
        "speed": speed,
        "layer_height": height,
        "flow": flow,
        "tilt": tilt,
        "role_codes": role_codes,
    }


def extract_preview_channels(segments_or_arrays: Any) -> dict[str, np.ndarray]:
    """Extract normalized channel arrays from a preview, timeline_arrays, mapping, or sequence."""
    if isinstance(segments_or_arrays, Mapping):
        return _extract_from_mapping(segments_or_arrays)
    ta = getattr(segments_or_arrays, "timeline_arrays", None)
    if ta is not None and getattr(ta, "count", 0) > 0:
        return _extract_from_timeline_arrays(ta)
    if hasattr(segments_or_arrays, "rotary_ends") and hasattr(segments_or_arrays, "count"):
        return _extract_from_timeline_arrays(segments_or_arrays)
    seq = getattr(segments_or_arrays, "timeline", None) or getattr(
        segments_or_arrays, "segments", None
    )
    if seq is None:
        seq = segments_or_arrays
    return _extract_from_segments(seq)


def _role_colors_array(role_codes: np.ndarray) -> np.ndarray:
    palette = np.asarray(
        [ROLE_COLORS.get(name, (0.65, 0.68, 0.72)) for name in ROLE_NAMES],
        dtype=np.float32,
    )
    if role_codes.size == 0:
        return np.empty((0, 3), dtype=np.float32)
    idx = np.clip(role_codes.astype(np.int32), 0, len(ROLE_NAMES) - 1)
    return palette[idx]


def compute_preview_channel_colors(
    segments_or_arrays: Any,
    mode: str,
    *,
    vmin: float | None = None,
    vmax: float | None = None,
) -> PreviewColorMapping:
    """Compute ``(N, 3)`` RGB colors and legend min/max range for *mode*."""
    canon = normalize_color_mode(mode)
    channels = extract_preview_channels(segments_or_arrays)
    unit = _MODE_META[canon][2]
    if canon == "role":
        colors = _role_colors_array(channels["role_codes"])
        return PreviewColorMapping(mode=canon, colors=colors, vmin=0.0, vmax=1.0, unit="")
    vals = np.asarray(channels[canon], dtype=np.float32)
    if vals.size == 0:
        return PreviewColorMapping(
            mode=canon,
            colors=np.empty((0, 3), dtype=np.float32),
            vmin=0.0,
            vmax=0.0,
            unit=unit,
        )
    finite = vals[np.isfinite(vals)]
    lo = float(vmin) if vmin is not None else (float(finite.min()) if finite.size else 0.0)
    hi = float(vmax) if vmax is not None else (float(finite.max()) if finite.size else 1.0)
    span = hi - lo
    normed = np.zeros_like(vals) if span <= 1e-9 else (vals - lo) / span
    palette = "viridis" if canon == "tilt" else "turbo"
    colors = sample_colormap(normed, palette=palette)
    return PreviewColorMapping(mode=canon, colors=colors, vmin=lo, vmax=hi, unit=unit)


def apply_preview_color_scheme(viewer: Any, mode: str) -> str:
    """Apply one of the 5 color modes to *viewer*, refreshing GPU/CPU colors as needed."""
    canon = normalize_color_mode(mode)
    prusa = getattr(viewer, "_prusa", None)
    if prusa is not None:
        gpu_key = _GPU_SCHEME_ALIAS.get(canon, "role")
        prusa.color_scheme = gpu_key
    settings = getattr(viewer, "preview_settings", None)
    if settings is not None and hasattr(settings, "color_mode"):
        settings.color_mode = canon
    viewer._preview_color_mode = canon
    if hasattr(viewer, "_path_cache_key"):
        viewer._path_cache_key = None
    if hasattr(viewer, "refresh_path_preview") and getattr(viewer, "gcode_preview", None):
        viewer.refresh_path_preview()
    elif hasattr(viewer, "update"):
        viewer.update()
    return canon


class _LegendGradientBar(QWidget):
    """Horizontal gradient bar drawing Turbo or Viridis anchors without matplotlib."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._palette = "turbo"
        self.setFixedHeight(10)

    def set_palette(self, palette: str) -> None:
        self._palette = "viridis" if palette == "viridis" else "turbo"
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        w = max(1, self.width() - 1)
        h = max(1, self.height() - 1)
        anchors = _VIRIDIS_ANCHORS if self._palette == "viridis" else _TURBO_ANCHORS
        grad = QLinearGradient(0.0, 0.0, float(w), 0.0)
        for pos, rgb in zip(_TURBO_POS, anchors, strict=True):
            grad.setColorAt(
                float(pos),
                QColor(int(rgb[0] * 255), int(rgb[1] * 255), int(rgb[2] * 255)),
            )
        painter.fillRect(0, 0, w, h, grad)
        painter.setPen(QPen(QColor("#111418"), 1))
        painter.drawRect(0, 0, w, h)


class PreviewColorLegendWidget(QFrame):
    """Compact 5-mode slicer color legend bar with quantitative min/max readout."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        on_mode_changed: Callable[[str], None] | None = None,
        language: str = "zh",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("previewColorLegend")
        self._on_mode_changed = on_mode_changed
        self._language = "en" if str(language).lower().startswith("en") else "zh"
        self._mode = "role"
        self._vmin = 0.0
        self._vmax = 0.0
        self._unit = ""
        self.setStyleSheet(
            "QFrame#previewColorLegend {"
            "  background: #FFFFFF; border: 1px solid #8A919A; border-radius: 0px;"
            "}"
            "QFrame#previewColorLegend QLabel { color: #111418; font-size: 11px; }"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.title_label = QLabel(self)
        self.mode_combo = QComboBox(self)
        for key in PREVIEW_COLOR_MODES:
            zh, en, unit = _MODE_META[key]
            txt = f"{en} ({unit})" if (self._language == "en" and unit) else (
                f"{zh} ({unit})" if unit else (en if self._language == "en" else zh)
            )
            self.mode_combo.addItem(txt, key)
        self.mode_combo.currentIndexChanged.connect(self._handle_combo_changed)
        top.addWidget(self.title_label, 0)
        top.addWidget(self.mode_combo, 1)
        root.addLayout(top)

        self.gradient_bar = _LegendGradientBar(self)
        root.addWidget(self.gradient_bar)

        range_row = QHBoxLayout()
        self.min_label = QLabel("—", self)
        self.max_label = QLabel("—", self)
        self.min_label.setStyleSheet("font-family: Consolas, monospace; font-size: 10px;")
        self.max_label.setStyleSheet("font-family: Consolas, monospace; font-size: 10px;")
        self.max_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        range_row.addWidget(self.min_label)
        range_row.addStretch(1)
        range_row.addWidget(self.max_label)
        root.addLayout(range_row)

        self.set_language(self._language)
        self._update_range_labels()

    def set_language(self, language: str) -> None:
        self._language = "en" if str(language).lower().startswith("en") else "zh"
        is_en = self._language == "en"
        self.title_label.setText("Color Mode:" if is_en else "着色模式:")
        for i, key in enumerate(PREVIEW_COLOR_MODES):
            zh, en, unit = _MODE_META[key]
            base = en if is_en else zh
            self.mode_combo.setItemText(i, f"{base} ({unit})" if unit else base)
        self._update_range_labels()

    def set_mode(self, mode: str, *, emit: bool = False) -> None:
        canon = normalize_color_mode(mode)
        self._mode = canon
        idx = self.mode_combo.findData(canon)
        if idx >= 0 and self.mode_combo.currentIndex() != idx:
            self.mode_combo.blockSignals(True)
            self.mode_combo.setCurrentIndex(idx)
            self.mode_combo.blockSignals(False)
        self.gradient_bar.set_palette("viridis" if canon == "tilt" else "turbo")
        self._update_range_labels()
        if emit and self._on_mode_changed is not None:
            self._on_mode_changed(canon)

    def update_from_preview(self, preview: Any | None) -> PreviewColorMapping | None:
        if preview is None:
            self._vmin, self._vmax, self._unit = 0.0, 0.0, ""
            self._update_range_labels()
            return None
        mapping = compute_preview_channel_colors(preview, self._mode)
        self._vmin, self._vmax, self._unit = mapping.vmin, mapping.vmax, mapping.unit
        self.gradient_bar.set_palette("viridis" if self._mode == "tilt" else "turbo")
        self._update_range_labels()
        return mapping

    def set_range(self, vmin: float, vmax: float, unit: str = "") -> None:
        self._vmin = float(vmin)
        self._vmax = float(vmax)
        self._unit = str(unit)
        self._update_range_labels()

    def _update_range_labels(self) -> None:
        is_en = self._language == "en"
        if self._mode == "role":
            self.gradient_bar.setVisible(False)
            self.min_label.setText("Categorical roles" if is_en else "按特征类别着色")
            self.max_label.setText("Wall / Infill / Support" if is_en else "外墙 / 填充 / 支撑")
            return
        self.gradient_bar.setVisible(True)
        suffix = f" {self._unit}" if self._unit else ""
        self.min_label.setText(f"{self._vmin:.2f}{suffix}")
        self.max_label.setText(f"{self._vmax:.2f}{suffix}")

    def _handle_combo_changed(self, _index: int) -> None:
        self._mode = normalize_color_mode(self.mode_combo.currentData())
        self.gradient_bar.set_palette("viridis" if self._mode == "tilt" else "turbo")
        self._update_range_labels()
        if self._on_mode_changed is not None:
            self._on_mode_changed(self._mode)


__all__ = [
    "PREVIEW_COLOR_MODES",
    "PreviewColorLegendWidget",
    "PreviewColorMapping",
    "apply_preview_color_scheme",
    "compute_preview_channel_colors",
    "extract_preview_channels",
    "normalize_color_mode",
    "sample_colormap",
]
