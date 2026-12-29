"""Step 5 rotary-limit repair action card and export safety guardrail."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PyQt5.QtCore import QObject, Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QApplication,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..i18n_catalog import normalize_language_code, tr_text
from ..simulation.quick_sim_engine import QuickSimCancelled, QuickSimReport, run_quick_simulation
from ..simulation.rotary_limit_repair import (
    RotaryLimitDiagnosis,
    apply_c_zero_shift,
    apply_safe_c_unwind,
    apply_tcp_preserving_tilt_clamp,
    diagnose_rotary_limits,
)


def _dspin(lo: float, hi: float, step: float, val: float, suffix: str) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(lo, hi)
    box.setSingleStep(step)
    box.setDecimals(1)
    box.setValue(val)
    box.setSuffix(suffix)
    return box


_REPAIR_CARD_STYLE = (
    "QFrame#simLimitRepairCard {"
    "  background-color: #F5F6F8;"
    "  border-top: 2px solid #FFFFFF;"
    "  border-left: 2px solid #FFFFFF;"
    "  border-right: 2px solid #4A5058;"
    "  border-bottom: 2px solid #4A5058;"
    "  border-radius: 0px;"
    "}"
)


class SimLimitRepairCard(QFrame):
    """Context-sensitive closed-loop repair panel shown only when limits are exceeded or repaired."""

    def __init__(
        self,
        parent: QWidget,
        *,
        on_apply_repair: Callable[[str], None],
        on_restore: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self.setObjectName("simLimitRepairCard")
        self.setStyleSheet(_REPAIR_CARD_STYLE)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self._locale, self._has_repaired = "en", False
        self._diag: RotaryLimitDiagnosis | None = None
        self._last_repair_badge = ""
        self._on_apply, self._on_restore = on_apply_repair, on_restore

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 7, 8, 7)
        lay.setSpacing(6)
        lay.setSizeConstraint(QLayout.SetMinimumSize)

        self.heading = QLabel(self)
        self.heading.setStyleSheet("font-weight: 700; color: #145562; font-size: 11px;")
        self.heading.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.diag_label = QLabel(self)
        self.diag_label.setWordWrap(True)
        self.diag_label.setStyleSheet("font-size: 11px; color: #1F2328;")
        self.diag_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        lay.addWidget(self.heading)
        lay.addWidget(self.diag_label)

        self._param_row = QWidget(self)
        pr = QHBoxLayout(self._param_row)
        pr.setContentsMargins(0, 0, 0, 0)
        pr.setSpacing(4)
        self._lbl_lift, self.lift_spin = QLabel(self._param_row), _dspin(1.0, 50.0, 1.0, 5.0, " mm")
        self._lbl_retract, self.retract_spin = QLabel(self._param_row), _dspin(0.0, 8.0, 0.2, 1.2, " mm")
        pr.addWidget(self._lbl_lift)
        pr.addWidget(self.lift_spin, 1)
        pr.addWidget(self._lbl_retract)
        pr.addWidget(self.retract_spin, 1)
        lay.addWidget(self._param_row)

        self.shift_c_btn, self.unwind_c_btn = QPushButton(self), QPushButton(self)
        self.clamp_tilt_btn, self.restore_btn = QPushButton(self), QPushButton(self)
        self.shift_c_btn.clicked.connect(lambda: self._on_apply("c_shift"))
        self.unwind_c_btn.clicked.connect(lambda: self._on_apply("c_unwind"))
        self.clamp_tilt_btn.clicked.connect(lambda: self._on_apply("tilt_clamp"))
        self.restore_btn.clicked.connect(self._on_restore)
        for btn in (self.shift_c_btn, self.unwind_c_btn, self.clamp_tilt_btn, self.restore_btn):
            btn.setMinimumHeight(28)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            lay.addWidget(btn)
        self.setVisible(False)
        self.set_language("en")

    def set_language(self, language: str) -> None:
        self._locale = normalize_language_code(language)
        loc = self._locale
        self.heading.setText(tr_text("Rotary Limit Recovery", loc, "旋转超限自动修复"))
        self._lbl_lift.setText(tr_text("Lift:", loc, "抬刀:"))
        self._lbl_retract.setText(tr_text("Retract:", loc, "回抽:"))
        self.shift_c_btn.setText(
            tr_text("↻ Shift Initial C Offset (Seamless)", loc, "↻ 自动平移初始 C 角（无接缝）")
        )
        self.unwind_c_btn.setText(
            tr_text("⚡ Insert Safe Lift & C-Unwind", loc, "⚡ 自动插入安全抬刀退绕")
        )
        self.clamp_tilt_btn.setText(
            tr_text("⚡ Clamp Tilt (Lock TCP) & Re-verify", loc, "⚡ 保 TCP 钳位倾角并重验")
        )
        self.restore_btn.setText(
            tr_text("↺ Restore Original Toolpath", loc, "↺ 恢复原始刀路")
        )
        self._refresh_diag_text()

    def _refresh_diag_text(self) -> None:
        loc = self._locale
        d = self._diag
        if self._has_repaired and (d is None or (d.c_exceed_count == 0 and d.tilt_exceed_count == 0)):
            base_msg = tr_text(
                "Repair applied and re-verified. Export uses the repaired G-code.",
                loc,
                "已应用修复并重新核验；导出将使用修复后的 G-code。",
            )
            badge = getattr(self, "_last_repair_badge", "")
            self.diag_label.setText(f"{badge}\n{base_msg}" if badge else base_msg)
            return
        if d is None:
            return
        parts: list[str] = []
        if d.c_exceed_count > 0:
            if d.can_shift_c_zero:
                parts.append(
                    tr_text(
                        f"C exceeds limits, but span fits (shift {d.recommended_c_shift_deg:+.1f}°).",
                        loc,
                        f"C 轴超限但总跨度够用（建议平移 {d.recommended_c_shift_deg:+.1f}°）。",
                    )
                )
            elif d.unwind_feasible:
                parts.append(
                    tr_text(
                        f"C span [{d.c_range_deg[0]:.0f}°, {d.c_range_deg[1]:.0f}°] exceeds cable limit; insert safe unwind.",
                        loc,
                        f"C 轴累计 [{d.c_range_deg[0]:.0f}°, {d.c_range_deg[1]:.0f}°] 超出导线限位，需安全退绕。",
                    )
                )
            else:
                parts.append(
                    tr_text(
                        "C limit span < 360°; widen C limits or enable slip-ring in Step 2.",
                        loc,
                        "C 轴限位总宽 < 360°，请回第 2 步放宽限位或开启滑环。",
                    )
                )
        if d.tilt_exceed_count > 0:
            parts.append(
                tr_text(
                    f"{d.tilt_axis} exceeds limits by {d.max_tilt_overshoot_deg:.1f}°.",
                    loc,
                    f"{d.tilt_axis} 轴超限 {d.max_tilt_overshoot_deg:.1f}°（可保 TCP 钳位）。",
                )
            )
        self.diag_label.setText("\n".join(parts))

    def sync_state(
        self,
        preview: Any | None,
        report: QuickSimReport | None,
        machine_profile: Any | None,
        architecture: str,
        *,
        has_repaired: bool,
    ) -> None:
        self._has_repaired = has_repaired
        has_limits = report is not None and report.limit_count > 0
        if preview is None or (not has_limits and not has_repaired):
            self._diag = None
            self.setVisible(False)
            return
        d = diagnose_rotary_limits(preview, machine_profile, architecture)
        self._diag = d
        self._param_row.setVisible(d.needs_c_unwind and d.unwind_feasible)
        self.shift_c_btn.setVisible(d.can_shift_c_zero)
        self.unwind_c_btn.setVisible(d.needs_c_unwind and d.unwind_feasible)
        self.clamp_tilt_btn.setVisible(d.can_clamp_tilt)
        self.restore_btn.setVisible(has_repaired)
        self._refresh_diag_text()
        self.setVisible(True)
        self.updateGeometry()
        parent = self.parentWidget()
        if parent is not None:
            parent.updateGeometry()

    def has_auto_repair(self) -> bool:
        d = self._diag
        if d is None:
            return False
        return bool(d.can_shift_c_zero or (d.needs_c_unwind and d.unwind_feasible) or d.can_clamp_tilt)

    def trigger_recommended_repair(self) -> bool:
        d = self._diag
        if d is None:
            return False
        if d.can_shift_c_zero:
            self._on_apply("c_shift")
            return True
        if d.needs_c_unwind and d.unwind_feasible:
            self._on_apply("c_unwind")
            return True
        if d.can_clamp_tilt:
            self._on_apply("tilt_clamp")
            return True
        return False


class _RepairProgressBridge(QObject):
    progressed = pyqtSignal(int, str)


def _set_repair_controls_enabled(page: Any, enabled: bool) -> None:
    if hasattr(page, "run_sim_btn"):
        page.run_sim_btn.setEnabled(enabled and page._preview is not None)
    if hasattr(page, "advisor_card") and hasattr(page.advisor_card, "subdiv_btn"):
        page.advisor_card.subdiv_btn.setEnabled(enabled)
    if hasattr(page, "repair_card"):
        page.repair_card.setEnabled(enabled)
    for attr in ("import_gcode_btn", "import_step_btn"):
        btn = getattr(page, attr, None)
        if btn is not None:
            btn.setEnabled(enabled)


def run_step5_repair_async(
    page: Any,
    work_fn: Callable[
        [Callable[[int, str], None], Callable[[], bool]],
        tuple[Any, str | None, bool],
    ],
) -> None:
    """Execute a Step 5 auto-repair on a background QThread with live SimStatusBar progress."""
    from .background_runner import run_in_background_thread

    if page._preview is None or getattr(page, "_repair_running", False):
        return
    page._repair_running = True
    if hasattr(page, "_play_timer"):
        page._play_timer.stop()
    if hasattr(page, "play_btn"):
        page.play_btn.setText("▶")
    page._cancel_event.clear()
    _set_repair_controls_enabled(page, False)
    page.sim_status_bar.start_running(mode="repair")
    bridge = _RepairProgressBridge(page)
    bridge.progressed.connect(page.sim_status_bar.update_stage, Qt.QueuedConnection)
    try:
        new_preview, new_gcode, applied = run_in_background_thread(
            lambda: work_fn(bridge.progressed.emit, page._cancel_event.is_set),
            parent=page,
        )
    except QuickSimCancelled:
        page.sim_status_bar.finish_error("Repair cancelled.")
        return
    except Exception as exc:
        page.sim_status_bar.finish_error(f"{type(exc).__name__}: {exc}")
        return
    finally:
        page._repair_running = False
        _set_repair_controls_enabled(page, True)
        bridge.deleteLater()
    if not applied:
        page.sim_status_bar.finish_error("No rotary jumps exceeded threshold.")
        return
    page.sim_status_bar.update_stage(92, "repair_preview")
    QApplication.processEvents()
    page._preview = new_preview
    page._repaired_gcode_text = new_gcode
    page._is_repaired = True
    page._reload_active_preview()
    page.start_simulation()


def _pick_imported_machine(meta: Any, cur_machine: Any | None) -> Any | None:
    from ..manufacturing.machine_catalog import (
        infer_machine_architecture,
        resolve_builtin_machine_profile,
    )

    mid = str(meta.machine_profile_id or "")
    arch = str(meta.architecture or "")
    if not mid and not arch:
        return cur_machine
    cur_id = str(getattr(cur_machine, "profile_id", "") or "")
    if cur_machine is not None:
        if mid and cur_id == mid:
            return cur_machine
        if not mid and arch and infer_machine_architecture(cur_machine) == arch:
            return cur_machine
    resolved = resolve_builtin_machine_profile(mid, arch)
    return resolved if resolved is not None else cur_machine


def _pick_imported_nozzle(meta: Any, cur_nozzle: Any | None) -> Any | None:
    from dataclasses import replace

    from ..manufacturing.preset_catalog import (
        build_nozzle_envelope,
        builtin_extra_nozzle_profiles,
    )

    length = meta.tool_length_mm
    if length is None or length <= 0.0:
        return cur_nozzle
    base = cur_nozzle if cur_nozzle is not None else builtin_extra_nozzle_profiles()[1]
    orifice = float(getattr(base, "orifice_diameter_mm", 0.4))
    return replace(
        base,
        length_mm=float(length),
        outer_profile_rz_mm=build_nozzle_envelope(orifice, float(length)),
    )


def _pick_imported_hw_cfg(meta: Any, cur_cfg: Any | None) -> Any | None:
    from dataclasses import replace

    from ..manufacturing.machine_catalog import FIRMWARE_SPECS, HardwareOutputConfig

    has_meta = any(
        getattr(meta, field) is not None
        for field in (
            "architecture",
            "machine_profile_id",
            "firmware_dialect",
            "pivot_arm_mm",
            "rotary_word_1",
            "rotary_word_2",
        )
    )
    if not has_meta:
        return cur_cfg
    base = cur_cfg if isinstance(cur_cfg, HardwareOutputConfig) else HardwareOutputConfig()
    updates: dict[str, Any] = {"architecture_override": "auto"}
    if meta.firmware_dialect in FIRMWARE_SPECS:
        updates["firmware_key"] = meta.firmware_dialect
    if meta.pivot_arm_mm is not None and meta.pivot_arm_mm > 0.0:
        updates["head_pivot_arm_mm"] = float(meta.pivot_arm_mm)
    for attr in ("rotary_word_1", "rotary_word_2", "rotary_sign_1", "rotary_sign_2"):
        val = getattr(meta, attr)
        if val is not None:
            updates[attr] = val
    return replace(base, **updates)


def _resolve_imported_hardware(
    meta: Any,
    cur_machine: Any | None,
    cur_nozzle: Any | None,
    cur_cfg: Any | None,
) -> tuple[Any | None, Any | None, Any | None]:
    return (
        _pick_imported_machine(meta, cur_machine),
        _pick_imported_nozzle(meta, cur_nozzle),
        _pick_imported_hw_cfg(meta, cur_cfg),
    )


def _load_gcode_and_text(
    src: Any,
    emit: Callable[[int, str], None],
    is_cancelled: Callable[[], bool],
) -> tuple[Any, str, Any]:
    from ..gcode_preview import GCodeLoadCancelled, load_gcode
    from ..gcode_preview_profile import read_gcode_header_metadata

    last_pct = [-1]

    def _on_prog(frac: float, _stage: str = "") -> None:
        pct = max(5, min(88, 5 + int(max(0.0, min(1.0, float(frac))) * 83.0)))
        if pct != last_pct[0]:
            last_pct[0] = pct
            emit(pct, "import_parse")

    meta = read_gcode_header_metadata(src)
    preview = load_gcode(src, progress_callback=_on_prog, cancel_check=is_cancelled)
    if is_cancelled():
        raise GCodeLoadCancelled("G-code loading cancelled")
    emit(90, "import_text")
    return preview, src.read_text(encoding="utf-8", errors="replace"), meta


def run_step5_gcode_import_async(page: Any, path: Any) -> None:
    """Load a G-code file on a background QThread with live SimStatusBar progress & cancel."""
    from pathlib import Path

    from ..gcode_preview import GCodeLoadCancelled
    from .background_runner import run_in_background_thread

    if getattr(page, "_repair_running", False):
        return
    src = Path(path)
    page._repair_running = True
    if hasattr(page, "_play_timer"):
        page._play_timer.stop()
    if hasattr(page, "play_btn"):
        page.play_btn.setText("▶")
    page._cancel_event.clear()
    _set_repair_controls_enabled(page, False)
    page.sim_status_bar.start_running(mode="import")
    bridge = _RepairProgressBridge(page)
    bridge.progressed.connect(page.sim_status_bar.update_stage, Qt.QueuedConnection)
    try:
        preview, gcode_text, meta = run_in_background_thread(
            lambda: _load_gcode_and_text(src, bridge.progressed.emit, page._cancel_event.is_set),
            parent=page,
        )
    except (GCodeLoadCancelled, QuickSimCancelled):
        page.sim_status_bar.finish_error("Import cancelled.")
        return
    except Exception as exc:
        page.sim_status_bar.finish_error(f"{type(exc).__name__}: {exc}")
        return
    finally:
        page._repair_running = False
        _set_repair_controls_enabled(page, True)
        bridge.deleteLater()
    page.sim_status_bar.update_stage(95, "import_preview")
    QApplication.processEvents()
    mach, noz, cfg = _resolve_imported_hardware(
        meta, page._machine_profile, page._nozzle_profile, page._hardware_config
    )
    page._handoff_sig = ("imported", str(src.resolve()))
    page._handoff_model_id = id(page._model) if page._model is not None else 0
    page.load_simulation_input(
        preview=preview, model=page._model, source_label=src.name, gcode_path=src,
        machine_profile=mach, nozzle_profile=noz,
        auto_run=True, auto_play=True, hardware_config=cfg,
        gcode_text=gcode_text,
    )


def extract_step_b_deg(preview: Any, step_idx: int, architecture: str) -> float | None:
    """Return 6-axis robot RPY B (pitch) angle in degrees, or None for 5-axis rigs."""
    if architecture != "robotic_arm_6axis":
        return None
    ta = preview.timeline_arrays
    if ta is not None and ta.count > 0:
        i = max(0, min(ta.count - 1, int(step_idx)))
        use_start = i == 0 and ta.count > 1
        has_start = use_start and ta.rotary_starts.shape == ta.rotary_ends.shape
        rot = ta.rotary_starts if has_start else ta.rotary_ends
        if rot.ndim == 2 and rot.shape[1] >= 2:
            raw_b = float(rot[i, 1])
            return raw_b if raw_b == raw_b else 0.0
        return 0.0
    seq: Any = preview.timeline if preview.timeline else preview.segments
    if not seq:
        return 0.0
    i = max(0, min(len(seq) - 1, int(step_idx)))
    s = seq[i]
    rmap = s.rotary_start if (i == 0 and len(seq) > 1 and s.rotary_start) else s.rotary_end
    return float(rmap.get("B", 0.0))


def execute_page_repair(page: Any, kind: str) -> None:
    """Apply the requested rotary-limit repair to *page* asynchronously and re-verify."""
    if page._preview is None:
        return
    preview = page._preview
    src_text = page._repaired_gcode_text if page._is_repaired else page._orig_gcode_text
    mach, arch, hw = page._machine_profile, page._architecture, page._hardware_config
    lift_mm = page.repair_card.lift_spin.value()
    retract_mm = page.repair_card.retract_spin.value()

    def _work(
        emit: Callable[[int, str], None], is_cancelled: Callable[[], bool]
    ) -> tuple[Any, str | None, bool]:
        emit(15, "repair_prepare")
        if is_cancelled():
            raise QuickSimCancelled("Repair cancelled.")
        d = diagnose_rotary_limits(preview, mach, arch)
        emit(55, "repair_apply")
        if is_cancelled():
            raise QuickSimCancelled("Repair cancelled.")
        if kind == "c_shift" and d.can_shift_c_zero:
            outcome = apply_c_zero_shift(preview, src_text, d.recommended_c_shift_deg)
        elif kind == "c_unwind" and d.c_limits_deg is not None and d.unwind_feasible:
            outcome = apply_safe_c_unwind(
                preview, src_text, d.c_limits_deg,
                lift_mm=lift_mm, retract_mm=retract_mm,
                machine_profile=mach, architecture=arch, hardware_config=hw,
            )
        elif kind == "tilt_clamp" and d.can_clamp_tilt:
            arm = float(getattr(hw, "head_pivot_arm_mm", 42.0)) if hw is not None else 42.0
            outcome = apply_tcp_preserving_tilt_clamp(
                preview, src_text, d.tilt_limits_deg,
                architecture=arch, machine_profile=mach, pivot_arm_mm=arm,
            )
        else:
            return preview, None, False
        from .viewport_ux_helpers import format_repair_outcome_badge

        if hasattr(page, "repair_card"):
            page.repair_card._last_repair_badge = format_repair_outcome_badge(
                outcome, getattr(page, "_language", "zh")
            )
        return outcome.preview, outcome.gcode_text, True

    run_step5_repair_async(page, _work)


_SAFETY_CANCELLED = object()


def _run_export_safety_check_async(
    window: Any,
    preview: Any,
    mach: Any | None,
    noz: Any | None,
    arch: str,
) -> Any:
    """Run export safety simulation on a background QThread with HUD progress & cancel."""
    from threading import Event

    from PyQt5.QtCore import Qt

    from ..simulation.quick_sim_engine import QuickSimCancelled
    from .background_runner import _ProgressBridge, run_in_background_thread

    cancel_event = Event()
    hud = getattr(window, "slice_progress_hud", None)
    was_visible = bool(hud is not None and hud.isVisible())
    bridge: _ProgressBridge | None = None
    progress_cb: Callable[[int, str, str], None] | None = None
    stage_text = "⚙ [1/5] Checking export safety (singularities & collisions)..."
    stage_map = {
        "extract": "Extracting 5-axis motion trajectory...",
        "singularity": "Checking singularities & axis limits...",
        "collision": "Running C++17 nozzle collision check...",
        "done": "Finalizing simulation report...",
    }
    if hud is not None:
        hud.set_language(normalize_language_code(getattr(window, "language", "en")))
        hud.start_export("safety check", on_cancel=cancel_event.set)
        hud.set_real_progress(5, stage_text, stage_map["extract"])
        bridge = _ProgressBridge(window)
        bridge.progress.connect(hud.set_real_progress, Qt.QueuedConnection)
        progress_cb = bridge.progress.emit

    def _on_sim_progress(pct: int, code: str) -> None:
        if progress_cb is not None:
            progress_cb(pct, stage_text, stage_map.get(code, "Simulating..."))

    try:
        report = run_in_background_thread(
            lambda: run_quick_simulation(
                preview, machine_profile=mach, nozzle_profile=noz, architecture=arch,
                progress=_on_sim_progress, is_cancelled=cancel_event.is_set,
            ),
            parent=window,
        )
        if hud is not None and not was_visible:
            hud.setVisible(False)
        return report
    except QuickSimCancelled:
        if hud is not None:
            hud.finish_export_error("Export cancelled", "Existing files preserved.")
        return _SAFETY_CANCELLED
    finally:
        if bridge is not None:
            bridge.deleteLater()


def _resolve_active_sim_report(window: Any) -> Any:
    sim_page = getattr(window, "step5_sim_page", None)
    if sim_page is not None and getattr(sim_page, "_preview", None) is not None:
        if getattr(sim_page, "_report", None) is not None:
            return sim_page._report
        mach, noz = sim_page._machine_profile, sim_page._nozzle_profile
        preview, arch = sim_page._preview, getattr(sim_page, "_architecture", "corexy_ac")
        cfg = getattr(sim_page, "_hardware_config", None)
    else:
        wb_key = str(getattr(window, "current_workbench_key", "planar"))
        page = getattr(window, f"{wb_key}_page", None)
        preview = getattr(getattr(page, "viewer", None), "gcode_preview", None) if page is not None else None
        if preview is None:
            return None
        from ..manufacturing.machine_catalog import infer_machine_architecture
        from .step5_handoff import _resolve_active_hardware, get_hardware_output_config

        mach, noz = _resolve_active_hardware(window)
        cfg = get_hardware_output_config(window)
        arch = infer_machine_architecture(mach, cfg)

    from .step5_handoff import _hardware_handoff_sig

    cache_key = (id(preview), _hardware_handoff_sig(mach, noz, cfg))
    cached = getattr(window, "_export_safety_cache", None)
    if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == cache_key:
        return cached[1]
    if isinstance(window, QWidget):
        report = _run_export_safety_check_async(window, preview, mach, noz, arch)
        if report is _SAFETY_CANCELLED:
            return _SAFETY_CANCELLED
    else:
        report = run_quick_simulation(preview, machine_profile=mach, nozzle_profile=noz, architecture=arch)
    try:
        window._export_safety_cache = (cache_key, report)
    except AttributeError:
        pass
    return report


def _guardrail_primary_label(loc: str, from_step5: bool, can_auto: bool) -> str:
    if can_auto:
        return tr_text("⚡ Auto-Repair Limits Now", loc, "⚡ 一键执行推荐修复")
    if from_step5:
        return tr_text("Inspect Issues", loc, "定位查看异常")
    return tr_text("Go to Step 5 to Repair / Inspect", loc, "前往第 5 步修复 / 查看")


def _dispatch_guardrail_primary(window: Any, sim_page: Any, from_step5: bool, can_auto: bool) -> None:
    if can_auto and sim_page is not None:
        sim_page.repair_card.trigger_recommended_repair()
    elif from_step5 and sim_page is not None and sim_page.issue_list.count() > 0:
        sim_page.issue_list.setCurrentRow(0)
        sim_page._on_issue_clicked(sim_page.issue_list.item(0))
    else:
        from .step5_handoff import open_step5_simulation_page

        open_step5_simulation_page(window)


def check_and_confirm_export_safety(window: Any, *, from_step5: bool = False) -> bool:
    """Block risky exports with a clear 3-button dialog when collisions or limits remain."""
    report = _resolve_active_sim_report(window)
    if report is _SAFETY_CANCELLED:
        return False
    if report is None:
        return True
    severe_sing = sum(1 for iss in report.issues if iss.kind == "singularity" and iss.severity == "error")
    if report.limit_count == 0 and report.collision_count == 0 and severe_sing == 0:
        return True

    loc = normalize_language_code(getattr(window, "language", "en"))
    sim_page = getattr(window, "step5_sim_page", None)
    summary = tr_text(
        f"Unresolved simulation risks detected:\n"
        f"• Axis limits exceeded: {report.limit_count}\n"
        f"• Nozzle/table collisions: {report.collision_count}\n"
        f"• Severe singularities: {severe_sing}\n\n"
        f"Repair or verify before running on the physical printer.",
        loc,
        f"当前刀路存在未消除的仿真风险：\n"
        f"• 轴行程/角度超限：{report.limit_count} 处\n"
        f"• 喷嘴/转台碰撞：{report.collision_count} 处\n"
        f"• 严重奇异点：{severe_sing} 处\n\n"
        f"建议先修复或定位确认后再导出上机。",
    )
    box = QMessageBox(window if isinstance(window, QWidget) else None)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle(tr_text("Export Risk Warning", loc, "导出风险拦截"))
    box.setText(summary)
    can_auto = bool(from_step5 and sim_page is not None and sim_page.repair_card.has_auto_repair())
    primary_btn = box.addButton(_guardrail_primary_label(loc, from_step5, can_auto), QMessageBox.AcceptRole)
    force_btn = box.addButton(tr_text("Export Anyway (Force)", loc, "已知风险，强制导出"), QMessageBox.DestructiveRole)
    box.addButton(tr_text("Cancel", loc, "取消"), QMessageBox.RejectRole)
    box.setDefaultButton(primary_btn)
    box.exec_()
    clicked = box.clickedButton()
    if clicked is force_btn:
        return True
    if clicked is primary_btn:
        _dispatch_guardrail_primary(window, sim_page, from_step5, can_auto)
    return False


def resolve_export_gcode_source(
    window: Any,
    target_info: tuple[Any, Any, str, Any] | None,
) -> tuple[str, str, Any | None, str | None, bool] | None:
    """Return ``(raw_gcode_text, stem, ctrl, op_id, can_bundle)`` without blocking the UI thread."""
    from pathlib import Path

    sim_page = getattr(window, "step5_sim_page", None)
    repaired = getattr(sim_page, "repaired_gcode_text", None) if sim_page is not None else None
    model = getattr(window, "model", None)
    source_path = getattr(model, "source_path", None) if model is not None else None

    if repaired:
        return repaired, (Path(str(source_path)).stem if source_path else "repaired_5axis"), None, None, False
    if target_info is not None:
        _page, ctrl, op_id, result = target_info
        can_b = bool(getattr(result, "exportable", getattr(result, "offline_exportable", False)))
        return str(getattr(result, "gcode", "")), (Path(str(source_path)).stem if source_path else op_id), ctrl, op_id, can_b
    imported = getattr(sim_page, "active_gcode_text", None) if sim_page is not None else None
    if imported:
        gpath = getattr(sim_page, "_gcode_path", None)
        return imported, (Path(str(gpath)).stem if gpath else "imported_5axis"), None, None, False
    return None


def run_export_job(
    direct_gcode_path: Any,
    gcode_text: str,
    ctrl: Any | None,
    op_id: str | None,
    bundle_dir: Any,
    can_bundle: bool,
    cancel_event: Any,
    progress_cb: Callable[[int, str, str], None] | None,
    is_en: bool,
    *,
    window: Any | None = None,
) -> tuple[bool, str]:
    """Stream-transpile G-code file and optional verification bundle to disk off the UI thread."""
    from ..postprocessing.artifact_io import write_gcode_streaming
    from ..postprocessing.firmware_post import write_transpiled_gcode_streaming
    from ..postprocessing.indexed_tube import GenerationCancelled

    stage_title = "⚙ [1/5] Writing ready-to-print G-code file..."
    if window is not None:
        from .step5_handoff import _resolve_active_hardware, get_hardware_output_config

        mach, _noz = _resolve_active_hardware(window)
        cfg = get_hardware_output_config(window)
        write_transpiled_gcode_streaming(
            direct_gcode_path, gcode_text, mach, cfg,
            cancelled=cancel_event.is_set, progress_callback=progress_cb,
            stage_title=stage_title, base_pct=2, span_pct=14,
        )
    else:
        write_gcode_streaming(
            direct_gcode_path, gcode_text,
            cancelled=cancel_event.is_set, progress_callback=progress_cb,
            stage_title=stage_title, base_pct=2, span_pct=8,
        )
    if not (can_bundle and ctrl is not None and op_id and hasattr(ctrl, "export_operation_product")):
        return False, ""
    try:
        ctrl.export_operation_product(op_id, str(bundle_dir), cancelled=cancel_event.is_set, progress_callback=progress_cb)
        return True, ""
    except GenerationCancelled:
        raise
    except TypeError:
        ctrl.export_operation_product(op_id, str(bundle_dir))
        return True, ""
    except Exception as exc:
        return False, (f"\n(Note: full verification bundle was not written: {exc})" if is_en else f"\n（注：完整校验包未写入：{exc}）")


def update_source_label(page: Any, format_tag_fn: Callable[..., str]) -> None:
    is_en = page._language == "en"
    if page._preview is None:
        page.source_value.setText(
            "No G-code loaded. Slice in Step 4 or click [Import G-code...]."
            if is_en
            else "未加载 G-code。请在第 4 步切片，或点击【导入 G-code...】。"
        )
        return
    name = format_tag_fn(
        page._raw_source_label,
        getattr(page, "_architecture", "corexy_ac"),
        getattr(page, "_hardware_config", None),
        page._language,
    )
    page._source_label_text = name
    page.source_value.setText(
        f"{name}\n{page._step_count:,} steps" if is_en else f"{name}\n共 {page._step_count:,} 步"
    )


def update_verdict_labels(page: Any) -> None:
    is_en = page._language == "en"
    rep = page._report
    if rep is None:
        page.sing_label.setText("Singularity / C-flip: —" if is_en else "奇异点 / 姿态突变：待检查")
        page.coll_label.setText("Nozzle / Table Collision: —" if is_en else "喷嘴 / 机床碰撞：待检查")
        page.limit_label.setText("Axis Limits: —" if is_en else "轴行程 / 角度限位：待检查")
        return
    s_ok = "✓" if rep.singularity_count == 0 else "✕"
    c_ok = "✓" if rep.collision_count == 0 else "✕"
    l_ok = "✓" if rep.limit_count == 0 else "✕"
    page.sing_label.setText(
        f"{s_ok} "
        + (f"Singularities: {rep.singularity_count}" if is_en else f"奇异点 / 姿态突变：{rep.singularity_count} 处")
    )
    page.coll_label.setText(
        f"{c_ok} "
        + (f"Collisions: {rep.collision_count}" if is_en else f"喷嘴 / 机床碰撞：{rep.collision_count} 处")
    )
    page.limit_label.setText(
        f"{l_ok} "
        + (f"Axis Limits: {rep.limit_count}" if is_en else f"轴行程 / 角度限位：{rep.limit_count} 处")
    )


def update_pose_readout(
    page: Any,
    *,
    tcp: tuple[float, float, float] | None = None,
    a_deg: float = 0.0,
    c_deg: float = 0.0,
    layer: int = 0,
    role: str = "unknown",
    role_labels_en: dict[str, str],
    role_labels_zh: dict[str, str],
) -> None:
    is_en = page._language == "en"
    if page._preview is None or tcp is None:
        page.pose_label.setText("X —  Y —  Z —\nA —  C —")
        return
    rname = (role_labels_en if is_en else role_labels_zh).get(role, role)
    c_disp = ((c_deg + 180.0) % 360.0) - 180.0 if abs(c_deg) > 360.0 else c_deg
    tilt_word = "B" if getattr(page, "_architecture", "") == "head_table_bc" else "A"
    page.pose_label.setText(
        f"X {tcp[0]:6.2f}  Y {tcp[1]:6.2f}  Z {tcp[2]:6.2f}\n"
        f"{tilt_word} {a_deg:6.1f}° C {c_disp:6.1f}° | L{layer} · {rname}"
    )


def frame_sim_machine_view(viewer: Any) -> None:
    import math

    import numpy as np

    mach = viewer._prusa.machine
    cx, cy, cz = mach.scene_focus_center()
    viewer._yaw = math.radians(38.0)
    viewer._pitch = math.radians(50.0)
    viewer._view_up = np.array([0.0, 0.0, 1.0], dtype=np.float32)
    viewer._center = np.array([cx, cy, cz], dtype=np.float32)
    viewer._pan = np.array([0.0, 0.0, 0.0], dtype=np.float32)
    rad = max(mach.bounding_radius(), 80.0)
    viewer._radius = rad
    viewer._distance = rad * 2.25
    viewer.update()


def _active_step_segment(preview: Any, step_idx: int) -> tuple[tuple[float, float, float], tuple[float, float, float]] | None:
    from ..gcode_preview import TIMELINE_FLAG_HAS_SPATIAL_LENGTH

    if preview is None:
        return None
    ta = getattr(preview, "timeline_arrays", None)
    if ta is not None and ta.count > 0:
        i = max(0, min(ta.count - 1, int(step_idx)))
        if int(ta.flags[i]) & TIMELINE_FLAG_HAS_SPATIAL_LENGTH:
            s, e = ta.starts[i], ta.ends[i]
            return (float(s[0]), float(s[1]), float(s[2])), (float(e[0]), float(e[1]), float(e[2]))
        return None
    seq = preview.timeline if preview.timeline else preview.segments
    if not seq:
        return None
    seg = seq[max(0, min(len(seq) - 1, int(step_idx)))]
    return (seg.start, seg.end) if getattr(seg, "has_spatial_length", True) else None


def apply_viewer_step_growth(
    viewer: Any,
    preview: Any,
    step_idx: int,
    step_count: int,
    *,
    progressive: bool,
) -> None:
    """Update GPU step-progress cap and active nozzle bead in O(1) without rebuilding VBOs."""
    from ..opengl_viewer import CURRENT_COLOR

    try:
        from OpenGL.GL import GL_LINES
    except Exception:  # pragma: no cover - headless fallback
        GL_LINES = 1

    idx = int(step_idx)
    empty_start = progressive and idx <= 0 and step_count > 1
    viewer.preview_settings.show_upcoming = not progressive
    viewer.preview_settings.progress_index = idx
    viewer._prusa.global_step_cap = None if not progressive else (-1 if empty_start else idx)
    if hasattr(viewer, "_set_buffer"):
        pts = None if (not progressive or empty_start) else _active_step_segment(preview, idx)
        if pts is None:
            viewer._set_buffer("current", [], [], GL_LINES)
        else:
            viewer._set_buffer("current", [pts[0], pts[1]], [CURRENT_COLOR, CURRENT_COLOR], GL_LINES)
    viewer.update()


def apply_step5_button_copy(page: Any, is_en: bool) -> None:
    page.fit_btn.setText("Fit View" if is_en else "适屏")
    page.iso_btn.setText("Iso View" if is_en else "等轴测")
    page.reset_btn.setToolTip("Reset to empty plate (Home)" if is_en else "回到空底板起点（Home）")
    page.prev_btn.setToolTip("Previous step" if is_en else "单步后退")
    page.play_btn.setToolTip("Play / Pause (Space)" if is_en else "播放 / 暂停（空格）")
    page.next_btn.setToolTip("Next step" if is_en else "单步前进")
    page.end_btn.setToolTip("Jump to finished part (End)" if is_en else "跳至成品终点（End）")


def handle_step5_key(page: Any, event: Any) -> bool:
    from PyQt5.QtCore import Qt

    key = event.key()
    if key == Qt.Key_Space:
        page.toggle_playback()
        return True
    if key == Qt.Key_Home:
        page._jump_to_step(0)
        return True
    if key == Qt.Key_End:
        page._jump_to_step(max(0, page._step_count - 1))
        return True
    return False


__all__ = [
    "SimLimitRepairCard",
    "apply_step5_button_copy",
    "apply_viewer_step_growth",
    "check_and_confirm_export_safety",
    "execute_page_repair",
    "frame_sim_machine_view",
    "handle_step5_key",
    "resolve_export_gcode_source",
    "run_export_job",
    "update_pose_readout",
    "update_source_label",
    "update_verdict_labels",
]
