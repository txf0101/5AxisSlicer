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
