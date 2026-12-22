from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ThemeTokens:
    """Semantic colors and fonts shared by the Qt application shell."""

    window: str
    panel: str
    border: str
    text: str
    muted_text: str
    primary: str
    primary_hover: str
    primary_pressed: str
    primary_subtle: str
    input_background: str
    hover_background: str
    selected_background: str
    disabled_background: str
    disabled_text: str
    success: str
    warning: str
    error: str
    code_background: str
    code_gutter: str
    ui_font_family: str
    code_font_family: str

    def qss_values(self) -> dict[str, str]:
        """Return explicit template values for building a Qt style sheet."""

        return {
            "WINDOW": self.window,
            "PANEL": self.panel,
            "BORDER": self.border,
            "TEXT": self.text,
            "MUTED_TEXT": self.muted_text,
            "PRIMARY": self.primary,
            "PRIMARY_HOVER": self.primary_hover,
            "PRIMARY_PRESSED": self.primary_pressed,
            "PRIMARY_SUBTLE": self.primary_subtle,
            "INPUT_BACKGROUND": self.input_background,
            "HOVER_BACKGROUND": self.hover_background,
            "SELECTED_BACKGROUND": self.selected_background,
            "DISABLED_BACKGROUND": self.disabled_background,
            "DISABLED_TEXT": self.disabled_text,
            "SUCCESS": self.success,
            "WARNING": self.warning,
            "ERROR": self.error,
            "CODE_BACKGROUND": self.code_background,
            "CODE_GUTTER": self.code_gutter,
            "UI_FONT_FAMILY": self.ui_font_family,
            "CODE_FONT_FAMILY": self.code_font_family,
        }


@dataclass(frozen=True, slots=True)
class TypographyTokens:
    """Application type ramp shared by the shell and result-preview page."""

    body_px: int
    secondary_px: int
    label_px: int
    code_px: int
    card_title_px: int
    section_title_px: int
    page_title_px: int
    badge_px: int

    def qss_values(self) -> dict[str, str]:
        return {
            "BODY_FONT_PX": str(self.body_px),
            "SECONDARY_FONT_PX": str(self.secondary_px),
            "CODE_FONT_PX": str(self.code_px),
        }


# 千禧年冷淡黑白灰 + 晴空青蓝点缀（Windows 2000 立体几何风格）
# Cool monochrome white/grey Win2000 3D beveled palette with restrained cerulean teal accents.
LIGHT_THEME = ThemeTokens(
    window="#FFFFFF",
    panel="#F2F3F5",
    border="#7C828A",
    text="#111418",
    muted_text="#4E555E",
    primary="#1C7383",
    primary_hover="#258C9E",
    primary_pressed="#145662",
    primary_subtle="#E8F3F5",
    input_background="#FFFFFF",
    hover_background="#EBF3F5",
    selected_background="#D5E8EC",
    disabled_background="#F1F2F4",
    disabled_text="#8E949C",
    success="#14634C",
    warning="#9A6700",
    error="#C84B31",
    code_background="#FFFFFF",
    code_gutter="#F2F3F5",
    ui_font_family='"Tahoma", "Microsoft YaHei UI", "Segoe UI"',
    code_font_family='"Consolas", "Courier New"',
)


UI_TYPOGRAPHY = TypographyTokens(
    body_px=13,
    secondary_px=12,
    label_px=12,
    code_px=13,
    card_title_px=14,
    section_title_px=14,
    page_title_px=18,
    badge_px=11,
)


__all__ = ["LIGHT_THEME", "ThemeTokens", "TypographyTokens", "UI_TYPOGRAPHY"]
