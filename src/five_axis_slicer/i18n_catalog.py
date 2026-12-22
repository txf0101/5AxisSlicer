"""Multi-language (10 locales) catalog, system locale detection, and Qt UI translator.

Supported languages:
- en    : English (default fallback if system locale is unsupported)
- zh    : 简体中文 (Simplified Chinese)
- zh_TW : 繁體中文 (Traditional Chinese)
- fr    : Français (French)
- de    : Deutsch (German)
- ja    : 日本語 (Japanese)
- ko    : 한국어 (Korean)
- ru    : Русский (Russian)
- es    : Español (Spanish)
- pt    : Português (Portuguese)
"""

from __future__ import annotations

import json
import locale
from functools import lru_cache
from pathlib import Path
from typing import Any

SUPPORTED_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("en", "English"),
    ("zh", "简体中文"),
    ("zh_TW", "繁體中文"),
    ("fr", "Français"),
    ("de", "Deutsch"),
    ("ja", "日本語"),
    ("ko", "한국어"),
    ("ru", "Русский"),
    ("es", "Español"),
    ("pt", "Português"),
)

SUPPORTED_LANGUAGE_CODES: frozenset[str] = frozenset(code for code, _ in SUPPORTED_LANGUAGES)
_LOCALES_DIR = Path(__file__).resolve().parent / "locales"


def normalize_language_code(raw: str | None) -> str:
    """Map arbitrary locale tags (e.g. 'zh-CN', 'zh_TW', 'fr-FR', 'ja_JP') to a supported code.

    Falls back to ``'en'`` whenever the input does not match any supported language.
    """
    if not raw:
        return "en"
    tag = str(raw).strip().replace("-", "_")
    if tag in SUPPORTED_LANGUAGE_CODES:
        return tag
    low = tag.lower()
    if low in {"zh_tw", "zh_hk", "zh_mo", "zh_hant", "zh_hant_tw", "zh_hant_hk"} or "hant" in low:
        return "zh_TW"
    if low.startswith("zh"):
        return "zh"
    prefix = low.split("_", 1)[0]
    if prefix in {"en", "fr", "de", "ja", "ko", "ru", "es", "pt"}:
        return prefix
    return "en"


def detect_system_language() -> str:
    """Detect the OS / Qt system locale and map it to one of the 10 supported languages.

    Returns ``'en'`` if the system locale does not match any supported language.
    """
    candidates: list[str] = []
    try:
        from PyQt5.QtCore import QLocale

        sys_loc = QLocale.system()
        bcp47 = sys_loc.bcp47Name()
        if bcp47:
            candidates.append(bcp47)
        name = sys_loc.name()
        if name:
            candidates.append(name)
    except Exception:
        pass
    try:
        loc_tuple = locale.getlocale()
        if loc_tuple and loc_tuple[0]:
            candidates.append(str(loc_tuple[0]))
    except Exception:
        pass
    for raw in candidates:
        low = str(raw).strip().replace("-", "_").lower()
        if not low or low == "c" or low == "posix":
            continue
        if low in {"zh_tw", "zh_hk", "zh_mo", "zh_hant"} or "hant" in low:
            return "zh_TW"
        if low.startswith("zh") or "chinese" in low:
            return "zh"
        if low.startswith("fr") or "french" in low:
            return "fr"
        if low.startswith("de") or "german" in low:
            return "de"
        if low.startswith("ja") or "japanese" in low:
            return "ja"
        if low.startswith("ko") or "korean" in low:
            return "ko"
        if low.startswith("ru") or "russian" in low:
            return "ru"
        if low.startswith("es") or "spanish" in low:
            return "es"
        if low.startswith("pt") or "portuguese" in low:
            return "pt"
        if low.startswith("en") or "english" in low:
            return "en"
    return "en"


def base_ui_language(language: str) -> str:
    """Return the underlying 2-way engine language ('zh' or 'en') for legacy sub-pages."""
    return "zh" if language == "zh" else "en"


@lru_cache(maxsize=16)
def load_locale_table(language: str) -> dict[str, str]:
    """Load the JSON translation dictionary for *language* (empty for native 'en'/'zh')."""
    if language in {"en", "zh"}:
        return {}
    path = _LOCALES_DIR / f"{language}.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def translate_en_text(text: str, language: str) -> str:
    """Translate canonical English UI text into *language* with multi-line & compound support."""
    if not text or language in {"en", "zh"}:
        return text
    table = load_locale_table(language)
    if not table:
        return text
    stripped = text.strip()
    if not stripped:
        return text
    direct = table.get(stripped)
    if direct is not None:
        return direct

    # Multi-line text: translate each line independently if full block wasn't matched.
    if "\n" in text:
        lines = [translate_en_text(line, language) for line in text.split("\n")]
        return "\n".join(lines)

    # Stepper chevron buttons: "1. Import Model  ✓ Ready"
    if "  " in stripped:
        left, right = stripped.split("  ", 1)
        t_left = table.get(left.strip())
        t_right = table.get(right.strip())
        if t_left is not None or t_right is not None:
            return f"{t_left or left}  {t_right or right}"

    # Key: value labels such as "Machine: Own AC FDM" or "Size: 50.0 x 50.0 mm"
    if ": " in stripped:
        head, tail = stripped.split(": ", 1)
        t_head = table.get(head + ":") or table.get(head)
        t_tail = table.get(tail)
        if t_head is not None or t_tail is not None:
            clean_head = (t_head or head).rstrip(":")
            return f"{clean_head}: {t_tail or tail}"

    # Workbench star badge: "Planar Workbench ★"
    if stripped.endswith(" ★"):
        base = stripped[:-2]
        t_base = table.get(base)
        if t_base is not None:
            return f"{t_base} ★"

    return text


def apply_i18n_to_window(window: Any, language: str) -> None:
    """Translate all visible Qt widgets, menus, tabs, combos, and headers on *window*."""
    if language in {"en", "zh"}:
        return
    table = load_locale_table(language)
    if not table:
        return

    from PyQt5.QtWidgets import (
        QAbstractButton,
        QAction,
        QComboBox,
        QGroupBox,
        QLabel,
        QLineEdit,
        QTableWidget,
        QTabWidget,
        QTreeWidget,
        QWidget,
    )

    def tr_fn(s: str) -> str:
        return translate_en_text(s, language)
    if hasattr(window, "setWindowTitle") and hasattr(window, "windowTitle"):
        window.setWindowTitle(tr_fn(window.windowTitle()))

    lang_combo = getattr(window, "language_combo", None)
    lang_menu = getattr(window, "language_menu", None)

    if hasattr(window, "menuBar"):
        for act in window.menuBar().actions():
            if act.text():
                act.setText(tr_fn(act.text()))
            menu = act.menu()
            if menu is not None:
                for sub in menu.actions():
                    if sub.menu() is lang_menu and lang_menu is not None:
                        if sub.text():
                            sub.setText(tr_fn(sub.text()))
                        continue
                    if sub.parent() is lang_menu:
                        continue
                    if sub.text():
                        sub.setText(tr_fn(sub.text()))

    for act in window.findChildren(QAction):
        if lang_menu is not None and act.parent() is lang_menu:
            continue
        if act.text():
            act.setText(tr_fn(act.text()))

    for child in window.findChildren(QWidget):
        if child is lang_combo:
            continue
        if isinstance(child, (QLabel, QAbstractButton)):
            txt = child.text()
            if txt:
                new_txt = tr_fn(txt)
                if new_txt != txt:
                    child.setText(new_txt)
        elif isinstance(child, QGroupBox):
            title = child.title()
            if title:
                new_title = tr_fn(title)
                if new_title != title:
                    child.setTitle(new_title)
        elif isinstance(child, QTabWidget):
            for i in range(child.count()):
                txt = child.tabText(i)
                if txt:
                    new_txt = tr_fn(txt)
                    if new_txt != txt:
                        child.setTabText(i, new_txt)
        elif isinstance(child, QComboBox):
            for i in range(child.count()):
                txt = child.itemText(i)
                if txt:
                    new_txt = tr_fn(txt)
                    if new_txt != txt:
                        child.setItemText(i, new_txt)
        elif isinstance(child, QLineEdit):
            ph = child.placeholderText()
            if ph:
                new_ph = tr_fn(ph)
                if new_ph != ph:
                    child.setPlaceholderText(new_ph)
        elif isinstance(child, QTableWidget):
            for c in range(child.columnCount()):
                hdr = child.horizontalHeaderItem(c)
                if hdr is not None and hdr.text():
                    new_txt = tr_fn(hdr.text())
                    if new_txt != hdr.text():
                        hdr.setText(new_txt)
        elif isinstance(child, QTreeWidget):
            def _walk(item: Any) -> None:
                txt = item.text(0)
                if txt:
                    new_txt = tr_fn(txt)
                    if new_txt != txt:
                        item.setText(0, new_txt)
                for idx in range(item.childCount()):
                    _walk(item.child(idx))

            for i in range(child.topLevelItemCount()):
                _walk(child.topLevelItem(i))


__all__ = [
    "SUPPORTED_LANGUAGES",
    "SUPPORTED_LANGUAGE_CODES",
    "apply_i18n_to_window",
    "base_ui_language",
    "detect_system_language",
    "load_locale_table",
    "normalize_language_code",
    "translate_en_text",
]
