from __future__ import annotations

import ctypes
import sys
import tempfile
import traceback
from pathlib import Path


def _show_fatal_error(exc: BaseException) -> None:
    details = traceback.format_exc()
    log_path = Path(tempfile.gettempdir()) / "five_axis_slicer_startup_error.log"
    try:
        log_path.write_text(details, encoding="utf-8")
    except OSError:
        pass
    if sys.stderr is not None:
        sys.stderr.write(details)
        sys.stderr.flush()
        return
    if sys.platform == "win32":
        message = f"5AxisSclicer failed to start:\n{exc}\n\nLog: {log_path}"
        ctypes.windll.user32.MessageBoxW(0, message, "5AxisSclicer", 0x10)


def run() -> int:
    """Start from an uninstalled checkout; packaged users call the console script."""
    source_root = Path(__file__).resolve().parent / "src"
    sys.path.insert(0, str(source_root))

    try:
        from five_axis_slicer.app import main

        return main()
    except Exception as exc:
        _show_fatal_error(exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
