"""Menu heading translations shared by the main window lifecycle."""

from __future__ import annotations

from typing import Any

from .i18n_catalog import translate_en_text
from .localization import tr


def set_menu_titles(host: Any) -> None:
    for menu, key in (
        (host.file_menu, "menu_file"),
        (host.model_menu, "menu_model"),
        (host.slice_menu, "menu_slice"),
        (host.preview_menu, "menu_preview"),
        (host.gcode_menu, "menu_gcode"),
        (host.tools_menu, "menu_tools"),
        (host.help_menu, "menu_help"),
        (host.standard_view_menu, "view_tools"),
        (host.visibility_menu, "visibility_title"),
        (host.quality_menu, "quality_mode"),
    ):
        menu.setTitle(tr(host.language, key))
    host.language_menu.setTitle(
        "语言" if host.language == "zh" else translate_en_text("Language", host.language)
    )
