"""Tests for the industrial startup splash card and lazy staged startup."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtWidgets import QApplication

from five_axis_slicer import app as slicer_app
from five_axis_slicer.splash import StartupSplashCard, _HERO_IMAGE_PATH, splash_text

APP = QApplication.instance() or QApplication([])
ROOT = Path(__file__).resolve().parents[1]


def test_app_import_is_lightweight_before_splash() -> None:
    """Importing five_axis_slicer.app must not eagerly pull in ui, vtk, or cadquery."""
    probe = (
        "import sys; "
        f"sys.path.insert(0, {str(ROOT / 'src')!r}); "
        "import five_axis_slicer.app; "
        "loaded = [m for m in ('five_axis_slicer.ui', 'vtk', 'cadquery', 'OCP') if m in sys.modules]; "
        "assert not loaded, f'Unexpected eager imports: {loaded}'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_splash_card_stage_updates_and_cancel() -> None:
    """Splash card updates stage/progress, clamps range, and marks cancellation cleanly."""
    assert _HERO_IMAGE_PATH.is_file()

    card = StartupSplashCard(language="zh")
    try:
        assert card.windowTitle() == "5AxisSclicer Launcher"
        assert not card.cancelled
        assert card.progress_value == 4

        card.set_stage(55, splash_text("zh", "cad_cq"))
        assert card.progress_value == 55
        assert "CadQuery" in card.stage_text
        assert "55%" in card.metrics_label.text()

        card.set_stage(140, splash_text("zh", "ready"))
        assert card.progress_value == 100

        card.cancel_startup()
        assert card.cancelled
    finally:
        card.finish()


def test_splash_card_english_and_parser_flag() -> None:
    """Splash card supports English copy and CLI exposes --no-splash."""
    parser = slicer_app.build_parser()
    assert parser.parse_args([]).no_splash is False
    assert parser.parse_args(["--no-splash"]).no_splash is True

    card = StartupSplashCard(language="en")
    try:
        card.set_stage(30, splash_text("en", "render"))
        assert "VTK" in card.stage_text
    finally:
        card.finish()


def test_load_runtime_modules_aborts_when_cancelled() -> None:
    """Cancelling the splash card stops further staged module imports immediately."""
    card = StartupSplashCard(language="en")
    try:
        card.cancel_startup()
        with mock.patch.object(slicer_app.importlib, "import_module") as import_mock:
            ok = slicer_app._load_runtime_modules(APP, card, "en")
        assert ok is False
        import_mock.assert_not_called()
    finally:
        card.finish()


def test_startup_language_defaults_to_english_then_follows_last_saved() -> None:
    """First launch defaults to English; subsequent launches follow the last saved QSettings language."""
    from PyQt5.QtCore import QSettings

    from five_axis_slicer.ui import MainWindow

    settings = QSettings("5AxisSclicer", "5AxisSclicer V2.0")
    original = settings.value("language", None)
    try:
        # 1. Simulate fresh first launch (no saved language): both splash & MainWindow default to English.
        settings.remove("language")
        settings.sync()
        assert slicer_app._resolve_startup_language() == "en"

        window = MainWindow(http_port=0)
        try:
            assert window.language == "en"
            # 2. Switching language persists to QSettings immediately.
            window.set_language("zh")
            assert settings.value("language", None) == "zh"
            assert slicer_app._resolve_startup_language() == "zh"
        finally:
            window.close()
            APP.processEvents()

        # 3. Next launch restores the last used language ("zh") for both splash & MainWindow.
        window2 = MainWindow(http_port=0)
        try:
            assert window2.language == "zh"
        finally:
            window2.close()
            APP.processEvents()
    finally:
        if original is None:
            settings.remove("language")
        else:
            settings.setValue("language", original)
        settings.sync()
