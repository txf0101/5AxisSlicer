"""Capture the actual simulation page in representative languages and sizes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication, QScrollArea

from five_axis_slicer.simulation.page import SimulationPage


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--language", choices=("zh", "en"), required=True)
    parser.add_argument("--width", type=int, required=True)
    parser.add_argument("--height", type=int, required=True)
    parser.add_argument("--scroll", choices=("top", "bottom"), default="top")
    parser.add_argument("--video-export", type=Path)
    args = parser.parse_args()
    app = QApplication([])
    page = SimulationPage(enable_vtk=True, language=args.language)
    page.resize(args.width, args.height)
    page.open_result(str(args.result.resolve()))
    if args.video_export is not None:
        page.video.open_export(str(args.video_export.resolve()))
    page.show()

    def capture() -> None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        if args.scroll == "bottom":
            scroll = page.findChild(QScrollArea)
            assert scroll is not None
            scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
            app.processEvents()
        if page._vtk_view is not None:
            page._vtk_view.GetRenderWindow().Render()
        screen = app.primaryScreen()
        pixmap = screen.grabWindow(int(page.winId()))
        saved = pixmap.save(str(args.output), "PNG")
        print(json.dumps({
            "saved": saved, "language": args.language,
            "size": [args.width, args.height],
            "captured_size": [pixmap.width(), pixmap.height()],
            "screen_size": [screen.geometry().width(), screen.geometry().height()],
            "native_vtk": page._vtk_view is not None,
            "actors": len(page._actors),
            "video_controls_visible": page.video.export_button.isVisible(),
            "candidate_controls_visible": page.repairs.propose_button.isVisible(),
            "content_width": page.content.width(),
            "minimum_content_width": page.content.minimumSizeHint().width(),
            "outcome": page.result.report.outcome if page.result is not None else None,
        }, ensure_ascii=False))
        page.shutdown()
        page.close()
        app.quit()

    QTimer.singleShot(700, capture)
    app.exec_()


if __name__ == "__main__":
    main()
