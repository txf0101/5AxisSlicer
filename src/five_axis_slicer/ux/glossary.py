"""Hover-tooltip glossary with animated GIF schematics for 5-axis additive manufacturing.

Supports all 10 UI locales, order-independent binding (works both before and after
``apply_i18n_to_window``), and crisp non-verbose bilingual/localized popups.
"""

from __future__ import annotations

from pathlib import Path

from PyQt5.QtCore import QEvent, QObject, QPoint, Qt
from PyQt5.QtGui import QCursor, QMovie
from PyQt5.QtWidgets import (
    QApplication,
    QFormLayout,
    QFrame,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ..i18n_catalog import normalize_language_code, tr_text
from .glossary_terms import TERM_GLOSSARY, GlossaryEntry

_GIF_DIR = Path(__file__).resolve().parent / "glossary_gifs"


class _GlossaryPopup(QFrame):
    """Lightweight Win2000 animated hover card (title + concise text + looping GIF)."""

    _instance: _GlossaryPopup | None = None

    @classmethod
    def shared(cls) -> _GlossaryPopup:
        from PyQt5 import sip

        inst = cls._instance
        if inst is None or sip.isdeleted(inst):
            inst = cls()
            cls._instance = inst
        else:
            lbl = getattr(inst, "_gif_label", None)
            if lbl is None or sip.isdeleted(lbl):
                inst = cls()
                cls._instance = inst
        return inst

    def __init__(self) -> None:
        super().__init__(None, Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setObjectName("glossaryPopup")
        self.setStyleSheet(
            "QFrame#glossaryPopup {"
            "  background-color: #FFFFFF;"
            "  border-top: 1px solid #FFFFFF;"
            "  border-left: 1px solid #FFFFFF;"
            "  border-right: 2px solid #40464E;"
            "  border-bottom: 2px solid #40464E;"
            "}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(9, 7, 9, 8)
        lay.setSpacing(5)

        self._title = QLabel(self)
        self._title.setStyleSheet(
            "color: #145562; font-weight: 700; font-size: 13px; background: transparent;"
        )
        self._title.setWordWrap(True)

        self._desc = QLabel(self)
        self._desc.setStyleSheet("color: #111111; font-size: 12px; background: transparent;")
        self._desc.setWordWrap(True)
        self._desc.setMaximumWidth(256)

        self._gif_label = QLabel(self)
        self._gif_label.setAlignment(Qt.AlignCenter)
        self._gif_label.setFixedSize(224, 120)
        self._gif_label.setStyleSheet("background: #FFFFFF; border: 1px solid #808080;")
        self._gif_label.setVisible(False)
        self._movie: QMovie | None = None

        lay.addWidget(self._title)
        lay.addWidget(self._desc)
        lay.addWidget(self._gif_label)

    def show_entry(self, entry: GlossaryEntry, language: str, global_pos: QPoint) -> None:
        loc = normalize_language_code(language)
        self._title.setText(tr_text(entry.title_en, loc, entry.title_zh))
        self._desc.setText(tr_text(entry.desc_en, loc, entry.desc_zh))

        if self._movie is not None:
            self._movie.stop()
            self._movie = None
        gif_path = (_GIF_DIR / entry.gif_name) if entry.gif_name else None
        if gif_path is not None and gif_path.is_file():
            movie = QMovie(str(gif_path))
            if movie.isValid():
                self._movie = movie
                self._gif_label.setMovie(movie)
                self._gif_label.setVisible(True)
                movie.start()
            else:
                self._gif_label.setVisible(False)
        else:
            self._gif_label.setVisible(False)

        self.adjustSize()
        pos = QPoint(global_pos.x() + 16, global_pos.y() + 18)
        screen = QApplication.screenAt(global_pos) or QApplication.primaryScreen()
        if screen is not None:
            geo = screen.availableGeometry()
            if pos.x() + self.width() > geo.right():
                pos.setX(max(geo.left(), global_pos.x() - self.width() - 12))
            if pos.y() + self.height() > geo.bottom():
                pos.setY(max(geo.top(), global_pos.y() - self.height() - 12))
        self.move(pos)
        self.show()

    def hide_popup(self) -> None:
        if self._movie is not None:
            self._movie.stop()
        self.hide()


class _GlossaryHoverFilter(QObject):
    """Intercepts QEvent.ToolTip on glossary-bound widgets to show the animated GIF card."""

    def __init__(self, parent: QWidget, entry: GlossaryEntry, language: str) -> None:
        super().__init__(parent)
        self.entry = entry
        self.language = normalize_language_code(language)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()
        if etype == QEvent.ToolTip:
            _GlossaryPopup.shared().show_entry(self.entry, self.language, QCursor.pos())
            return True
        if etype in (
            QEvent.Leave,
            QEvent.MouseButtonPress,
            QEvent.Wheel,
            QEvent.FocusOut,
            QEvent.Hide,
        ):
            _GlossaryPopup.shared().hide_popup()
        return super().eventFilter(obj, event)


def lookup_glossary_entry(text: str) -> GlossaryEntry | None:
    """Return the matching GlossaryEntry for *text*, or None."""
    cleaned = text.strip()
    if not cleaned:
        return None
    low = cleaned.lower()
    for entry in TERM_GLOSSARY:
        if any(kw.lower() in low for kw in entry.keywords):
            return entry
    return None


def format_glossary_tooltip(entry: GlossaryEntry, language: str = "en") -> str:
    """Format a localized plain-text tooltip for *entry* across all 10 locales."""
    loc = normalize_language_code(language)
    title = tr_text(entry.title_en, loc, entry.title_zh)
    desc = tr_text(entry.desc_en, loc, entry.desc_zh)
    return f"【{title}】\n{desc}" if loc in {"zh", "zh_TW", "ja"} else f"[{title}]\n{desc}"


def lookup_glossary_tooltip(text: str, language: str = "zh") -> str | None:
    """Return a formatted localized tooltip if *text* matches any glossary term."""
    entry = lookup_glossary_entry(text)
    if entry is None:
        return None
    return format_glossary_tooltip(entry, language)


def _label_glossary_entry(label: QLabel) -> GlossaryEntry | None:
    """Match *label* against current text, cached ``_i18n_pair``, or ``_glossary_src_text``."""
    entry = lookup_glossary_entry(label.text())
    if entry is not None:
        label.setProperty("_glossary_src_text", label.text())
        return entry
    pair = label.property("_i18n_pair")
    if isinstance(pair, tuple) and len(pair) == 2:
        entry = lookup_glossary_entry(str(pair[0]))
        if entry is not None:
            return entry
    cached = label.property("_glossary_src_text")
    if isinstance(cached, str) and cached:
        return lookup_glossary_entry(cached)
    return None


def _bind_widget(widget: QWidget, entry: GlossaryEntry, tip: str, language: str) -> None:
    loc = normalize_language_code(language)
    widget.setToolTip(tip)
    widget.setProperty("_glossary_bound", True)
    old_filter = widget.findChild(_GlossaryHoverFilter)
    if old_filter is not None and old_filter.parent() is widget:
        old_filter.entry = entry
        old_filter.language = loc
        return
    flt = _GlossaryHoverFilter(widget, entry, loc)
    widget.installEventFilter(flt)
    widget._glossary_hover_filter = flt  # type: ignore[attr-defined]


def install_glossary_tooltips(root: QWidget, language: str = "zh") -> int:
    """Attach animated hover-tooltip cards to every matching QLabel & paired form field."""
    loc = normalize_language_code(language)
    applied = 0
    matched_labels: dict[int, tuple[GlossaryEntry, str]] = {}
    for label in root.findChildren(QLabel):
        entry = _label_glossary_entry(label)
        if entry is None:
            continue
        tip = format_glossary_tooltip(entry, loc)
        _bind_widget(label, entry, tip, loc)
        label.setCursor(Qt.WhatsThisCursor)
        matched_labels[id(label)] = (entry, tip)
        applied += 1

    for form in root.findChildren(QFormLayout):
        for row in range(form.rowCount()):
            lbl_item = form.itemAt(row, QFormLayout.LabelRole)
            fld_item = form.itemAt(row, QFormLayout.FieldRole)
            if lbl_item is None or fld_item is None:
                continue
            lbl_w = lbl_item.widget()
            fld_w = fld_item.widget()
            if isinstance(lbl_w, QLabel) and fld_w is not None and id(lbl_w) in matched_labels:
                entry, tip = matched_labels[id(lbl_w)]
                _bind_widget(fld_w, entry, tip, loc)
    return applied


__all__ = [
    "GlossaryEntry",
    "TERM_GLOSSARY",
    "format_glossary_tooltip",
    "install_glossary_tooltips",
    "lookup_glossary_entry",
    "lookup_glossary_tooltip",
]
