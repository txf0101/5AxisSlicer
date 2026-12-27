from __future__ import annotations

import argparse
import importlib
import os
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

import PyQt5
from PyQt5.QtCore import QCoreApplication, QLibraryInfo, QSettings, Qt, QTimer
from PyQt5.QtGui import QSurfaceFormat
from PyQt5.QtWidgets import QApplication, QMessageBox

from .i18n_catalog import SUPPORTED_LANGUAGE_CODES
from .splash import StartupSplashCard, splash_text

DEFAULT_STARTUP_LANGUAGE = "en"

_STARTUP_IMPORT_STAGES: tuple[tuple[int, str, tuple[str, ...]], ...] = (
    (14, "math", ("numpy",)),
    (28, "render", ("vtk", "OpenGL.GL")),
    (46, "cad_ocp", ("OCP.BRep",)),
    (62, "cad_cq", ("cadquery",)),
    (
        74,
        "kinematics",
        (
            "fcl",
            "five_axis_slicer.manufacturing.setup",
            "five_axis_slicer.simulation.shell",
        ),
    ),
    (84, "workbench", ("five_axis_slicer.ui",)),
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="5AxisSclicer V3.1 workbench and NC preview")
    parser.add_argument("--model", help="STEP/STP file to open on startup")
    parser.add_argument("--gcode", help="NC/G-code file to open on startup")
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Load the built-in impeller STEP and complete G-code project",
    )
    parser.add_argument(
        "--results", action="store_true", help="Open the slicing-result preview page"
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP automation host")
    parser.add_argument("--port", default=8765, type=int, help="HTTP automation port")
    parser.add_argument(
        "--allow-remote-automation",
        action="store_true",
        help=(
            "Allow a non-loopback automation bind; also requires a token in "
            "FIVE_AXIS_SLICER_AUTOMATION_TOKEN"
        ),
    )
    parser.add_argument(
        "--no-splash",
        action="store_true",
        help="Skip the startup loading splash card",
    )
    return parser


def _ensure_qt_plugin_path() -> None:
    # Some Windows Qt5 wheels lose Unicode characters in their embedded prefix.
    # Use the installed binding's real directory only when that prefix is invalid.
    if not Path(QLibraryInfo.location(QLibraryInfo.PluginsPath)).is_dir():
        plugins = Path(PyQt5.__file__).resolve().parent / "Qt5" / "plugins"
        if plugins.is_dir():
            QCoreApplication.addLibraryPath(str(plugins))


def _resolve_startup_language() -> str:
    try:
        settings = QSettings("5AxisSclicer", "5AxisSclicer V2.0")
        saved = settings.value("language", None)
        if saved is not None and str(saved) in SUPPORTED_LANGUAGE_CODES:
            return str(saved)
    except Exception:
        pass
    return DEFAULT_STARTUP_LANGUAGE


def _advance_splash(
    app: QApplication,
    splash: StartupSplashCard | None,
    percent: int,
    language: str,
    stage_key: str,
) -> bool:
    if splash is None:
        return True
    if splash.cancelled:
        return False
    splash.set_stage(percent, splash_text(language, stage_key))
    app.processEvents()
    return not splash.cancelled


def _load_runtime_modules(
    app: QApplication,
    splash: StartupSplashCard | None,
    language: str,
) -> bool:
    for percent, stage_key, modules in _STARTUP_IMPORT_STAGES:
        if not _advance_splash(app, splash, percent, language, stage_key):
            return False
        for module_name in modules:
            importlib.import_module(module_name)
        if splash is not None:
            app.processEvents()
            if splash.cancelled:
                return False
    return True


def _schedule_startup_inputs(window: Any, args: argparse.Namespace) -> None:
    if not (args.demo or args.results or args.model or args.gcode):
        return

    def load_startup_inputs() -> None:
        if args.demo:
            window.load_results_demo()
            return
        if args.results:
            window.show_results_page()
            if args.model or args.gcode:
                window.start_result_load(model_path=args.model, gcode_path=args.gcode)
            return
        if args.model:
            window.start_model_load(
                args.model,
                prompt_for_unknown_unit=True,
                show_dialog=True,
            )
        if args.gcode:
            window.start_gcode_load(args.gcode)

    QTimer.singleShot(100, load_startup_inputs)


def _report_startup_failure(exc: BaseException) -> None:
    details = traceback.format_exc()
    log_path = Path(tempfile.gettempdir()) / "five_axis_slicer_startup_error.log"
    try:
        log_path.write_text(details, encoding="utf-8")
    except OSError:
        pass
    if sys.stderr is not None:
        sys.stderr.write(details)
        sys.stderr.flush()
    else:
        QMessageBox.critical(
            None,
            "5AxisSclicer",
            f"Startup failed: {exc}\n\nDetails saved to:\n{log_path}",
        )


def _create_and_show_window(
    app: QApplication,
    args: argparse.Namespace,
    splash: StartupSplashCard | None,
    language: str,
) -> Any | None:
    if not _load_runtime_modules(app, splash, language):
        return None
    if not _advance_splash(app, splash, 90, language, "workbench"):
        return None

    from .ui import MainWindow

    window = MainWindow(
        http_host=args.host,
        http_port=args.port,
        http_allow_remote=args.allow_remote_automation,
        http_token=os.environ.get("FIVE_AXIS_SLICER_AUTOMATION_TOKEN"),
    )
    if not _advance_splash(app, splash, 96, language, "viewport"):
        window.close()
        return None

    window.show()
    for viewer in (window.viewer, window.result_page.viewer):
        if hasattr(viewer, "Initialize"):
            viewer.Initialize()

    if splash is not None:
        splash.set_stage(100, splash_text(language, "ready"))
        app.processEvents()
        splash.finish()
        window.raise_()
        window.activateWindow()
    return window


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _ensure_qt_plugin_path()
    fmt = QSurfaceFormat()
    fmt.setDepthBufferSize(24)
    fmt.setSamples(4)
    QSurfaceFormat.setDefaultFormat(fmt)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_UseHighDpiPixmaps, True)
    app = QApplication(sys.argv[:1])
    language = _resolve_startup_language()

    splash: StartupSplashCard | None = None
    if not args.no_splash:
        splash = StartupSplashCard(language=language)
        splash.show()
        app.processEvents()

    try:
        window = _create_and_show_window(app, args, splash, language)
    except Exception as exc:
        if splash is not None:
            splash.finish()
        _report_startup_failure(exc)
        return 1

    if window is None:
        return 0

    _schedule_startup_inputs(window, args)
    return int(app.exec_())


if __name__ == "__main__":
    raise SystemExit(main())
