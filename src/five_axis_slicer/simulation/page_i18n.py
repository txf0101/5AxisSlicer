"""Refresh the open simulation page when the host language changes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .i18n import sim_text

if TYPE_CHECKING:
    from .page import SimulationPage


def retranslate_page(page: SimulationPage, language: str) -> None:
    from ..i18n_catalog import base_ui_language

    page.language = base_ui_language(language)
    for control, key in (
        (page.page_title, "page_title"),
        (page.page_subtitle, "page_subtitle"),
        (page.return_workbench_button, "back_workbench"),
        (page.source_title, "source_title"),
        (page.binding_title, "binding_title"),
        (page.scene_title, "scene_title"),
        (page.advanced_button, "advanced"),
    ):
        control.setText(sim_text(page.language, key))
    for label, key in zip(
        page.binding_labels, ("binding_part", "binding_link", "binding_role"), strict=True
    ):
        label.setText(sim_text(page.language, key))
    for control, key in (
        (page.open_button, "open_job"), (page.load_button, "load"),
        (page.run_button, "check"), (page.cancel_button, "cancel"),
        (page.reopen_button, "reopen_result"), (page.jog_button, "jog"),
        (page.bind_button, "bind"), (page.save_button, "save_job"),
        (page.back_button, "previous"), (page.next_button, "next"),
    ):
        control.setText(sim_text(page.language, key))
    page.play_button.setText(sim_text(
        page.language, "pause" if page.play_timer.isActive() else "play"
    ))
    page.clearance.setSuffix(sim_text(page.language, "clearance_unit"))
    page.advanced_tabs.setTabText(0, "Repair" if page.language == "en" else "修正")
    page.advanced_tabs.setTabText(1, "Video" if page.language == "en" else "视频")
    page.repairs.set_language(page.language)
    page.video.set_language(page.language)
    page._show_scope()
    if page.result is not None:
        page._show_report()
        page._seek_slider(page.slider.value())
        if page.repairs.proposals:
            page.repairs._compare_candidate(page.repairs.candidate_selector.currentIndex())
    elif page.job is None:
        page.summary.setText(sim_text(page.language, "empty"))
        page.position_label.setText(sim_text(page.language, "position"))
    else:
        page.summary.setText(sim_text(
            page.language, "loaded", instances=len(page.job.scene.instances),
            segments=len(page.job.segments), issues=len(page.job.asset_issues),
        ))
