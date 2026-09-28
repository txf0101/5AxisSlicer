"""Open the saved analytic result in the native Qt/VTK simulation page."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication

from five_axis_slicer.simulation.page import SimulationPage


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--screenshot", type=Path, required=True)
    args = parser.parse_args()
    app = QApplication([])
    page = SimulationPage(enable_vtk=True)
    page.resize(1280, 800)
    page.open_result(str(args.result.resolve()))
    page.show()
    page.slider.setValue(500)

    def capture() -> None:
        args.screenshot.parent.mkdir(parents=True, exist_ok=True)
        vtk_saved = False
        if page._vtk_view is not None:
            from vtkmodules.vtkIOImage import vtkPNGWriter
            from vtkmodules.vtkRenderingCore import vtkWindowToImageFilter

            render_window = page._vtk_view.GetRenderWindow()
            render_window.Render()
            window_image = vtkWindowToImageFilter()
            window_image.SetInput(render_window)
            window_image.Update()
            writer = vtkPNGWriter()
            writer.SetFileName(str(args.screenshot))
            writer.SetInputConnection(window_image.GetOutputPort())
            writer.Write()
            vtk_saved = args.screenshot.is_file()
        print(json.dumps({
            "vtk_screenshot_saved": vtk_saved,
            "vtk_view_created": page._vtk_view is not None,
            "actor_count": len(page._actors),
            "event_count": page.events.count(),
            "slider_value": page.slider.value(),
            "summary": page.summary.text(),
        }, ensure_ascii=False))
        page.shutdown()
        page.close()
        app.quit()

    QTimer.singleShot(500, capture)
    app.exec_()


if __name__ == "__main__":
    main()
