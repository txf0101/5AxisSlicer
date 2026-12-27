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
import re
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

_RE_NOZZLE_STD = re.compile(r"^(\d+(?:\.\d+)?) mm Standard Nozzle$")
_RE_FILAMENT_SPEC = re.compile(r"^(.+?) \((\d+\.\d+ mm · \d+/\d+°C)\)$")
_RE_BUILTIN_TAG = re.compile(r"^(.+?)(\s+)\[Built-in\]$")
_RE_CUSTOM_COUNT = re.compile(r"^Custom \((\d+)\)$")
_RE_STEPS_COUNT = re.compile(r"^([\d,]+) steps$")
_RE_STEP1_SIZE = re.compile(r"^Size: (.+?) \| Bodies: (\d+)$")
_RE_HUD_FIL = re.compile(r"^Filament: ([\d.]+ m · [\d.]+ g)$")
_RE_HUD_TIME = re.compile(r"^Est\. Time: (.+?)  \|  ([\d,]+) segs$")
_RE_SIM_PASS = re.compile(
    r"^✓ Simulation PASSED \(([\d,]+) steps: 0 singularities, 0 collisions, 0 limits\)$"
)
_RE_SIM_FAIL = re.compile(
    r"^✕ Issues found: (\d+) singularities, (\d+) collisions, (\d+) limits$"
)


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


def is_zh_locale(language: str | None) -> bool:
    """Return True only for Simplified Chinese (``zh``)."""
    return normalize_language_code(language) == "zh"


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
        if not low or low in {"c", "posix"}:
            continue
        if low in {"zh_tw", "zh_hk", "zh_mo", "zh_hant"} or "hant" in low:
            return "zh_TW"
        if low.startswith("zh") or "chinese" in low:
            return "zh"
        for prefix, keyword in (
            ("fr", "french"),
            ("de", "german"),
            ("ja", "japanese"),
            ("ko", "korean"),
            ("ru", "russian"),
            ("es", "spanish"),
            ("pt", "portuguese"),
            ("en", "english"),
        ):
            if low.startswith(prefix) or keyword in low:
                return prefix
    return "en"


def base_ui_language(language: str) -> str:
    """Return the underlying 2-way engine language ('zh' or 'en') for legacy sub-pages."""
    return "zh" if normalize_language_code(language) == "zh" else "en"


@lru_cache(maxsize=16)
def load_locale_table(language: str) -> dict[str, str]:
    """Load the JSON translation dictionary for *language* (empty for native 'en'/'zh')."""
    code = normalize_language_code(language)
    if code in {"en", "zh"}:
        return {}
    path = _LOCALES_DIR / f"{code}.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def tr_text(en_text: str, language: str | None, zh_text: str | None = None) -> str:
    """Return text localized across all 10 supported languages from canonical EN (+ optional ZH)."""
    code = normalize_language_code(language)
    if code == "zh":
        return zh_text if zh_text is not None else en_text
    if code == "en":
        return en_text
    return translate_en_text(en_text, code)


_SIMPLE_DYNAMIC_RULES: tuple[tuple[re.Pattern[str], str, tuple[str, ...]], ...] = (
    (_RE_NOZZLE_STD, "{d} mm Standard Nozzle", ("d",)),
    (_RE_CUSTOM_COUNT, "Custom ({n})", ("n",)),
    (_RE_STEPS_COUNT, "{n} steps", ("n",)),
    (_RE_STEP1_SIZE, "Size: {size} | Bodies: {n}", ("size", "n")),
    (_RE_HUD_FIL, "Filament: {spec}", ("spec",)),
    (_RE_HUD_TIME, "Est. Time: {time}  |  {n} segs", ("time", "n")),
    (
        _RE_SIM_PASS,
        "✓ Simulation PASSED ({n} steps: 0 singularities, 0 collisions, 0 limits)",
        ("n",),
    ),
    (
        _RE_SIM_FAIL,
        "✕ Issues found: {s} singularities, {c} collisions, {l} limits",
        ("s", "c", "l"),
    ),
)


def _translate_dynamic_pattern(stripped: str, table: dict[str, str]) -> str | None:
    if (m := _RE_FILAMENT_SPEC.match(stripped)) is not None:
        head = table.get(m.group(1).strip())
        return f"{head} ({m.group(2)})" if head else None
    if (m := _RE_BUILTIN_TAG.match(stripped)) is not None:
        head_raw, space = m.group(1).strip(), m.group(2)
        return f"{table.get(head_raw, head_raw)}{space}{table.get('[Built-in]', '[Built-in]')}"
    for pattern, tpl_key, fields in _SIMPLE_DYNAMIC_RULES:
        if (m := pattern.match(stripped)) is not None:
            tpl = table.get(tpl_key)
            if tpl:
                return tpl.format(**dict(zip(fields, m.groups(), strict=True)))
            return None
    return None


def _translate_compound(stripped: str, table: dict[str, str]) -> str | None:
    if "  " in stripped:
        left, right = stripped.split("  ", 1)
        t_left = table.get(left.strip())
        t_right = table.get(right.strip())
        if t_left is not None or t_right is not None:
            return f"{t_left or left}  {t_right or right}"
    if ": " in stripped:
        head, tail = stripped.split(": ", 1)
        t_head = table.get(head + ":") or table.get(head)
        t_tail = table.get(tail)
        if t_head is not None or t_tail is not None:
            clean_head = (t_head or head).rstrip(":： ")
            return f"{clean_head}: {t_tail or tail}"
    if stripped.endswith(" ★"):
        t_base = table.get(stripped[:-2])
        if t_base is not None:
            return f"{t_base} ★"
    return None


def translate_en_text(text: str, language: str) -> str:
    """Translate canonical English UI text into *language* with multi-line & compound support."""
    code = normalize_language_code(language)
    if not text or code in {"en", "zh"}:
        return text
    table = load_locale_table(code)
    if not table:
        return text
    stripped = text.strip()
    if not stripped:
        return text
    direct = table.get(stripped)
    if direct is not None:
        return direct
    if "&&" in stripped:
        unesc = stripped.replace("&&", "&")
        t_unesc = table.get(unesc)
        if t_unesc is not None:
            return t_unesc.replace("&", "&&")
    dyn = _translate_dynamic_pattern(stripped, table)
    if dyn is not None:
        return dyn
    if "\n" in text:
        return "\n".join(translate_en_text(line, code) for line in text.split("\n"))
    comp = _translate_compound(stripped, table)
    return comp if comp is not None else text


def _canonical_and_translate(
    obj: Any, prop: str, current: str, language: str
) -> str:
    """Track ``(src_en, last_out)`` on a QObject so direct locale switching always works."""
    pair = obj.property(prop)
    if isinstance(pair, tuple) and len(pair) == 2 and current == pair[1]:
        src = str(pair[0])
    else:
        src = current
    if language == "en":
        obj.setProperty(prop, (src, src))
        return src
    out = translate_en_text(src, language)
    obj.setProperty(prop, (src, out))
    return out


def _translate_combo_and_tabs(child: Any, language: str, widgets: Any) -> None:
    if isinstance(child, widgets.QTabWidget):
        for i in range(child.count()):
            txt = child.tabText(i)
            out = _canonical_and_translate(child, f"_i18n_tab_{i}", txt, language) if txt else txt
            if out != txt:
                child.setTabText(i, out)
    elif isinstance(child, widgets.QComboBox):
        for i in range(child.count()):
            txt = child.itemText(i)
            out = _canonical_and_translate(child, f"_i18n_item_{i}", txt, language) if txt else txt
            if out != txt:
                child.setItemText(i, out)


def _translate_widget_item(child: Any, language: str, widgets: Any) -> None:
    if isinstance(child, (widgets.QLabel, widgets.QAbstractButton)):
        txt = child.text()
        out = _canonical_and_translate(child, "_i18n_pair", txt, language) if txt else txt
        if out != txt:
            child.setText(out)
    elif isinstance(child, widgets.QGroupBox):
        title = child.title()
        out = _canonical_and_translate(child, "_i18n_title_pair", title, language) if title else title
        if out != title:
            child.setTitle(out)
    elif isinstance(child, (widgets.QTabWidget, widgets.QComboBox)):
        _translate_combo_and_tabs(child, language, widgets)
    elif isinstance(child, widgets.QLineEdit):
        ph = child.placeholderText()
        out = _canonical_and_translate(child, "_i18n_ph_pair", ph, language) if ph else ph
        if out != ph:
            child.setPlaceholderText(out)


def _translate_tables_and_trees(window: Any, language: str, widgets: Any) -> None:
    for table_w in window.findChildren(widgets.QTableWidget):
        for c in range(table_w.columnCount()):
            hdr = table_w.horizontalHeaderItem(c)
            if hdr is not None and hdr.text():
                hdr.setText(translate_en_text(hdr.text(), language))
    for tree_w in window.findChildren(widgets.QTreeWidget):
        def _walk(item: Any) -> None:
            if item.text(0):
                item.setText(0, translate_en_text(item.text(0), language))
            for idx in range(item.childCount()):
                _walk(item.child(idx))

        for i in range(tree_w.topLevelItemCount()):
            _walk(tree_w.topLevelItem(i))


def _translate_menus_and_tables(window: Any, language: str, widgets: Any) -> None:
    lang_menu = getattr(window, "language_menu", None)
    if hasattr(window, "menuBar"):
        for act in window.menuBar().actions():
            if act.text():
                act.setText(_canonical_and_translate(act, "_i18n_pair", act.text(), language))
            menu = act.menu()
            for sub in () if menu is None else menu.actions():
                if not (sub.parent() is lang_menu and lang_menu is not None) and sub.text():
                    sub.setText(_canonical_and_translate(sub, "_i18n_pair", sub.text(), language))
    for act in window.findChildren(widgets.QAction):
        if not (lang_menu is not None and act.parent() is lang_menu) and act.text():
            act.setText(_canonical_and_translate(act, "_i18n_pair", act.text(), language))
    _translate_tables_and_trees(window, language, widgets)


def apply_i18n_to_window(window: Any, language: str) -> None:
    """Translate all visible Qt widgets, menus, tabs, combos, and headers on *window*."""
    code = normalize_language_code(language)
    if code == "zh":
        return
    if code != "en" and not load_locale_table(code):
        return

    from PyQt5 import QtWidgets as widgets

    if hasattr(window, "setWindowTitle") and hasattr(window, "windowTitle") and window.windowTitle():
        window.setWindowTitle(
            _canonical_and_translate(window, "_i18n_wt_pair", window.windowTitle(), code)
        )
    _translate_menus_and_tables(window, code, widgets)
    lang_combo = getattr(window, "language_combo", None)
    for child in window.findChildren(widgets.QWidget):
        if child is lang_combo:
            continue
        _translate_widget_item(child, code, widgets)


__all__ = [
    "SUPPORTED_LANGUAGES",
    "SUPPORTED_LANGUAGE_CODES",
    "apply_i18n_to_window",
    "base_ui_language",
    "detect_system_language",
    "is_zh_locale",
    "load_locale_table",
    "normalize_language_code",
    "tr_text",
    "translate_en_text",
]
