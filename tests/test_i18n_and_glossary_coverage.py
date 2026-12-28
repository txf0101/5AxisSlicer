"""Regression tests for 10-language UI completeness, animated GIF glossary, and concise copy."""

from __future__ import annotations

import os
import re

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image
from PyQt5.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QGroupBox,
    QLabel,
    QWidget,
)

from five_axis_slicer.i18n_catalog import SUPPORTED_LANGUAGES, translate_en_text
from five_axis_slicer.manufacturing.machine_catalog import HardwareOutputConfig
from five_axis_slicer.ui import MainWindow
from five_axis_slicer.ux.glossary import _GIF_DIR
from five_axis_slicer.ux.glossary_terms import TERM_GLOSSARY
from five_axis_slicer.ux.hardware_customizer import (
    FilamentPresetDialog,
    MachinePresetDialog,
    NozzlePresetDialog,
)
from five_axis_slicer.ux.slicing_result_hud import SlicingResultHUD
from five_axis_slicer.ux.step2_hardware_panel import CustomMachineImportDialog

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_NON_CJK_LOCALES = ("en", "fr", "de", "ko", "ru", "es", "pt")
_JSON_LOCALES = ("zh_TW", "fr", "de", "ja", "ko", "ru", "es", "pt")
_APP_REF: QApplication | None = None


def _qapp() -> QApplication:
    global _APP_REF
    if _APP_REF is None:
        _APP_REF = QApplication.instance() or QApplication([])
    return _APP_REF


def _collect_cjk_leaks(root: QWidget, *, skip_widget: QWidget | None = None) -> list[tuple[str, str]]:
    leaks: list[tuple[str, str]] = []
    for child in [root, *root.findChildren(QWidget)]:
        if child is skip_widget:
            continue
        texts: list[str] = []
        if isinstance(child, (QLabel, QAbstractButton)):
            t = child.text().strip()
            if t and t != "中文":
                texts.append(t)
        elif isinstance(child, QGroupBox):
            if child.title().strip():
                texts.append(child.title().strip())
        elif isinstance(child, QComboBox):
            texts.extend(
                child.itemText(i).strip()
                for i in range(child.count())
                if child.itemText(i).strip()
            )
        for text in texts:
            if _CJK_RE.search(text):
                leaks.append((type(child).__name__, text[:70]))
    return leaks


def test_mainwindow_and_hud_have_zero_cjk_leaks_across_10_locales() -> None:
    app = _qapp()
    win = MainWindow(http_port=0)
    hud = SlicingResultHUD(
        win,
        on_color_scheme=lambda _s: None,
        on_role_toggled=lambda _k, _v: None,
        on_special_toggled=lambda _k, _v: None,
        on_layer_max_changed=lambda _v: None,
    )
    try:
        for code, _name in SUPPORTED_LANGUAGES:
            win.set_language(code)
            hud.set_language(code)
            app.processEvents()
            if code in _NON_CJK_LOCALES:
                leaks = _collect_cjk_leaks(win, skip_widget=getattr(win, "language_combo", None))
                leaks.extend(_collect_cjk_leaks(hud))
                assert leaks == [], f"CJK leak in locale={code}: {leaks[:8]}"
            bound = sum(
                1
                for lbl in win.findChildren(QLabel)
                if bool(lbl.property("_glossary_bound"))
            )
            assert bound >= 100, f"Too few glossary labels bound in {code}: {bound}"
        # Verify switching fr -> de -> en restores English cleanly.
        win.set_language("fr")
        win.set_language("de")
        win.set_language("en")
        app.processEvents()
        assert win.step2_hardware_page._lbl_machine.text() == "5-Axis Machine:"
        assert _collect_cjk_leaks(win, skip_widget=getattr(win, "language_combo", None)) == []
    finally:
        win.close()


def test_step2_dialogs_localized_and_glossary_bound() -> None:
    _qapp()
    for code in ("fr", "de", "ja", "ko", "ru", "es", "pt", "zh_TW", "en", "zh"):
        for cls, min_bound in (
            (MachinePresetDialog, 12),
            (NozzlePresetDialog, 6),
            (FilamentPresetDialog, 7),
        ):
            dlg = cls(None, None, code)
            try:
                if code in _NON_CJK_LOCALES:
                    assert _collect_cjk_leaks(dlg) == [], f"CJK leak in {cls.__name__} ({code})"
                bound = sum(
                    1
                    for lbl in dlg.findChildren(QLabel)
                    if bool(lbl.property("_glossary_bound"))
                )
                assert bound >= min_bound, f"{cls.__name__} ({code}) bound={bound} < {min_bound}"
            finally:
                dlg.close()

        cad_dlg = CustomMachineImportDialog(None, HardwareOutputConfig(), code)
        try:
            if code in _NON_CJK_LOCALES:
                assert _collect_cjk_leaks(cad_dlg) == [], f"CJK leak in CustomMachineImportDialog ({code})"
        finally:
            cad_dlg.close()


def test_glossary_gifs_concise_copy_and_all_8_locale_translations() -> None:
    assert len(TERM_GLOSSARY) >= 60
    for entry in TERM_GLOSSARY:
        assert entry.gif_name, f"Missing GIF on {entry.title_en}"
        gif_path = _GIF_DIR / entry.gif_name
        assert gif_path.is_file(), f"GIF file missing: {gif_path}"
        with Image.open(gif_path) as im:
            assert getattr(im, "n_frames", 1) >= 2, f"GIF not animated: {gif_path}"
        assert len(entry.desc_zh) <= 85, f"Verbose desc_zh: {entry.desc_zh}"
        assert len(entry.desc_en) <= 180, f"Verbose desc_en: {entry.desc_en}"
        for code in _JSON_LOCALES:
            tr_desc = translate_en_text(entry.desc_en, code)
            assert tr_desc != entry.desc_en, f"Missing {code} desc for: {entry.desc_en}"


def test_progress_hud_and_templates_all_10_locales() -> None:
    from five_axis_slicer.i18n_catalog import load_locale_table
    from five_axis_slicer.ux.progress_i18n import (
        PROGRESS_DYNAMIC_SPECS,
        PROGRESS_STATIC_MAP,
        localize_progress_text,
    )
    from five_axis_slicer.ux.slice_progress_hud import SliceProgressHUD

    _qapp()
    for code in _JSON_LOCALES:
        table = load_locale_table(code)
        for en_key in PROGRESS_STATIC_MAP:
            assert en_key in table, f"Missing static key in {code}: {en_key}"
            assert table[en_key] != en_key, f"Untranslated static key in {code}: {en_key}"
        for en_tpl, fields in PROGRESS_DYNAMIC_SPECS:
            assert en_tpl in table, f"Missing dynamic key in {code}: {en_tpl}"
            assert table[en_tpl] != en_tpl, f"Untranslated dynamic key in {code}: {en_tpl}"
            sample = {f: f"<{f}>" for f in fields}
            rendered = table[en_tpl].format(**sample)
            for f in fields:
                assert f"<{f}>" in rendered, f"Placeholder {{{f}}} broken in {code}: {en_tpl}"

    samples = [
        ("⚙ [1/5] Geometry Slicing & Toolpath Generation", "Blade body_001 (1/3): computing 331 layer walls & infill..."),
        ("⚙ [1/5] 几何分层与刀路生成", "叶片 body_001 (1/3)：正在计算 331 层内外壁与填充..."),
        ("⚙ [2/5] 5-Axis Kinematics Solver (XYZAC)", "Solving A/C rotary & XYZ linear axes for 12,345 points..."),
        ("⚙ [3/5] Air-Move Planning & Collision Check", "Air-move collision check: 120 / 480 segments (L12)"),
        ("⚙ [4/5] G-code Compilation & Readback Check", "Encoding G-code: 1,000 / 2,000 pts"),
        ("⚙ [5/5] 3D Toolpath Preview & Validation Report", "Building GPU toolpath preview buffer (2,000 pts)..."),
        ("⚙ [1/5] Writing main G-code (main.gcode)...", "Writing main.gcode: 1.2 / 4.5 MB..."),
        ("⚙ [2/5] Streaming toolpath data (toolpath.json)...", "Streaming toolpath.json: 25,000 / 50,000 pts..."),
        ("⚙ [3/5] Streaming preview data (preview.json)...", "Streaming preview.json: 25,000 / 50,000 segs..."),
        ("⚙ [4/5] Writing machine axis table (machine_axes.csv)...", "Writing machine_axes.csv: 25,000 / 50,000 rows..."),
        ("⚙ [5/5] Committing export directory...", "Publishing export bundle to fan_5axis_export..."),
    ]

    hud = SliceProgressHUD()
    try:
        for code, _name in SUPPORTED_LANGUAGES:
            hud.set_language(code)
            hud.start_slicing("Freeform")
            if code in _NON_CJK_LOCALES:
                assert _collect_cjk_leaks(hud) == [], f"CJK leak start_slicing({code})"
            for stage, detail in samples:
                hud.set_real_progress(13, stage, detail)
                st_txt = hud.stage_label.text()
                dt_txt = hud.detail_label.text()
                if code in _NON_CJK_LOCALES:
                    assert not _CJK_RE.search(st_txt), f"CJK leak stage ({code}): {st_txt}"
                    assert not _CJK_RE.search(dt_txt), f"CJK leak detail ({code}): {dt_txt}"
                if code in _JSON_LOCALES:
                    assert st_txt != localize_progress_text(stage, "en"), f"EN fallback ({code}): {stage}"
            for tick in (15, 60, 140):
                hud._has_real_progress = False
                hud._running = True
                hud._stage_tick = tick - 1
                hud._on_tick()
                if code in _NON_CJK_LOCALES:
                    assert _collect_cjk_leaks(hud) == [], f"CJK leak tick={tick} ({code})"
            hud.finish_success("[Freeform] Slicing complete! Toolpath rendered in 3D viewport")
            hud.finish_error("Slicing cancelled by user")
            hud.start_export("fan.gcode")
            hud.finish_export_success("Export complete: fan.gcode", "Saved to: fan.gcode")
            hud.finish_export_error("Export cancelled", "Existing files preserved.")
            if code in _NON_CJK_LOCALES:
                assert _collect_cjk_leaks(hud) == [], f"CJK leak finish/export ({code})"

        # Live mid-run language switch updates currently visible stage & detail immediately.
        hud.set_language("zh")
        hud.set_real_progress(
            13,
            "⚙ [1/5] 几何分层与刀路生成",
            "叶片 body_001 (1/3)：正在计算 331 层内外壁与填充...",
        )
        assert "几何分层与刀路生成" in hud.stage_label.text()
        hud.set_language("en")
        assert hud.stage_label.text() == "⚙ [1/5] Geometry Slicing & Toolpath Generation"
        assert "Blade body_001 (1/3): computing 331 layer walls & infill..." in hud.detail_label.text()
        hud.set_language("fr")
        assert not _CJK_RE.search(hud.stage_label.text())
        assert "Pale body_001 (1/3)" in hud.detail_label.text()
        hud.set_language("ja")
        assert "ブレード body_001 (1/3)" in hud.detail_label.text()
        hud.set_language("zh_TW")
        assert "葉片 body_001 (1/3)" in hud.detail_label.text()
        full_wb_zh = localize_progress_text(
            "✓ [Freeform (5-Axis Blades / Conformal)] Slicing complete! Toolpath rendered in 3D viewport",
            "zh",
        )
        assert "自由曲面工作台" in full_wb_zh and "Freeform" not in full_wb_zh
    finally:
        hud.close()


def test_sim_status_bar_export_runner_and_tube_picker_i18n() -> None:
    from five_axis_slicer.simulation.quick_sim_engine import QuickSimReport
    from five_axis_slicer.ux.background_runner import run_export_with_hud
    from five_axis_slicer.ux.slice_progress_hud import SliceProgressHUD
    from five_axis_slicer.ux.step5_simulation_page import SimStatusBar
    from five_axis_slicer.ux.tube_picker import TubeGeometryPickerWidget

    _qapp()
    pass_rep = QuickSimReport(120, 0, 0, 0, (), frozenset(), 0.25, "pass", (-15.0, 15.0), (0.0, 180.0))
    fail_rep = QuickSimReport(120, 1, 2, 3, (), frozenset(), 0.40, "fail", (-30.0, 30.0), (0.0, 360.0))

    bar_parent = QWidget()
    bar = SimStatusBar(bar_parent, on_cancel=lambda: None)
    try:
        for code, _name in SUPPORTED_LANGUAGES:
            bar.set_language(code)
            bar.set_idle()
            bar.start_running()
            for sc in ("extract", "singularity", "collision", "done"):
                bar.update_stage(50, sc)
                if code in _NON_CJK_LOCALES:
                    assert _collect_cjk_leaks(bar) == [], f"CJK leak SimStatusBar[{sc}] ({code})"
            bar.finish_report(pass_rep)
            if code in _NON_CJK_LOCALES:
                assert _collect_cjk_leaks(bar) == [], f"CJK leak SimStatusBar pass ({code})"
            bar.finish_report(fail_rep)
            if code in _NON_CJK_LOCALES:
                assert _collect_cjk_leaks(bar) == [], f"CJK leak SimStatusBar fail ({code})"
    finally:
        bar.close()
        bar_parent.close()

    hud = SliceProgressHUD()
    try:
        res = run_export_with_hud(
            lambda _c, _p: "ok", parent=hud, target_name="fan.gcode", hud=hud, language="fr"
        )
        assert res == "ok"
        assert _collect_cjk_leaks(hud) == []
        assert "Export terminé" in hud.stage_label.text()
    finally:
        hud.close()

    parent_w = QWidget()
    picker = TubeGeometryPickerWidget(parent_w, on_selection_changed=lambda *_a: None)
    try:
        picker.set_language("en")
        picker.set_model(None)
        assert _collect_cjk_leaks(picker) == []
        picker.auto_detect_and_apply()
        assert _collect_cjk_leaks(picker) == []
    finally:
        picker.close()
        parent_w.close()
