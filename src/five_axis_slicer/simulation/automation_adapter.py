"""HTTP route adapter for the same desktop simulation domain service."""

from __future__ import annotations

from typing import Any, Callable

from .illustrative import IllustrativeDimensions, create_illustrative_job


class SimulationAutomationRoutes:
    def __init__(self, window: Any) -> None:
        self.window = window
        self.routes: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "/simulation/open": self.open,
            "/simulation/run": self.run,
            "/simulation/cancel": self.cancel,
            "/simulation/state": self.state,
            "/simulation/seek": self.seek,
            "/simulation/report": self.report,
            "/simulation/reopen": self.reopen,
            "/simulation/clearance": self.clearance,
            "/simulation/illustrative": self.illustrative,
            "/simulation/propose": self.propose,
            "/simulation/candidates": self.candidates,
            "/simulation/accept": self.accept,
            "/simulation/video/export": self.video_export,
            "/simulation/video/state": self.video_state,
            "/simulation/video/cancel": self.video_cancel,
            "/simulation/video/reopen": self.video_reopen,
        }

    def open(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.window.open_simulation_page().open_job(str(payload["path"]))

    def run(self, _payload: dict[str, Any]) -> dict[str, Any]:
        return self.window.open_simulation_page().start_check()

    def cancel(self, _payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.simulation_page
        return {"simulation": page.cancel_check() if page is not None else {"loaded": False}}

    def state(self, _payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.simulation_page
        return {"simulation": page.state_json() if page is not None else {"loaded": False}}

    def seek(self, payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.open_simulation_page()
        page.slider.setValue(round(float(payload["position"]) * 1000))
        return {"simulation": page.state_json()}

    def report(self, _payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.simulation_page
        return {"report": page.result.report.to_json()
                if page is not None and page.result is not None else None}

    def reopen(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self.window.open_simulation_page().open_result(str(payload["path"]))

    def clearance(self, payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.open_simulation_page()
        page.clearance.setValue(float(payload["clearance_mm"]))
        return {"simulation": page.state_json()}

    def illustrative(self, payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.open_simulation_page()
        if page.job is None:
            raise ValueError("load a source simulation job first")
        dimensions = IllustrativeDimensions(**payload.get("dimensions_mm", {}))
        path = str(payload["output"])
        create_illustrative_job(
            path, page.job.source, page.job.segments, dimensions=dimensions,
            workpiece_stl=payload.get("workpiece_stl"),
            workpiece_source_unit=str(payload.get("workpiece_unit", "mm")),
        )
        return page.open_job(path)

    def propose(self, payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.open_simulation_page()
        dependencies = payload.get("dependencies", {})
        if not isinstance(dependencies, dict):
            raise ValueError("dependencies must be an object")
        return {"simulation": page.start_proposal(
            str(payload["kind"]), int(payload.get("segment_index", 0)),
            {str(key): tuple(value) for key, value in dependencies.items()},
            posture_tolerance_deg=(None if "tolerance_deg" not in payload
                                   else float(payload["tolerance_deg"])),
        )}

    def candidates(self, _payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.simulation_page
        if page is None:
            return {"candidates": [], "running": False}
        return {"candidates": [item.summary() for item in page.repairs.proposals],
                "running": page.repairs.running}

    def accept(self, payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.open_simulation_page()
        return {"simulation": page.start_accept_candidate(
            int(payload["index"]), str(payload["toolpath"]),
            str(payload["trajectory"]), str(payload["nozzle"]),
            str(payload["output"]),
            retract_length_mm=(None if "retract_mm" not in payload
                               else float(payload["retract_mm"])),
        )}

    def video_export(self, payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.open_simulation_page()
        return {"video": page.video.start_export(
            str(payload["output"]), kind=str(payload.get("range", "all")),
            first=str(payload.get("from", "")), last=str(payload.get("to", "")),
            speed=float(payload.get("speed", 1.0)), fps=int(payload.get("fps", 30)),
            width=int(payload.get("width", 1280)), height=int(payload.get("height", 720)),
        )}

    def video_state(self, _payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.simulation_page
        return {"video": page.video.state_json() if page is not None else {"running": False}}

    def video_cancel(self, _payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.simulation_page
        return {"video": page.video.cancel_export() if page is not None
                else {"running": False}}

    def video_reopen(self, payload: dict[str, Any]) -> dict[str, Any]:
        page = self.window.open_simulation_page()
        return {"video": page.video.open_export(str(payload["path"]))}
