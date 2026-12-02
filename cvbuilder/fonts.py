"""Поиск файлов шрифтов и регистрация их в ReportLab."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import registerFontFamily
from reportlab.pdfbase.ttfonts import TTFont

from .config import Config, DISPLAY_STYLES, FONT_STYLES, FontFamily

FAMILY = "CV"                                       # текст: имена, под которыми шрифты живут в ReportLab
BOLD, ITALIC, BOLD_ITALIC = f"{FAMILY}-Bold", f"{FAMILY}-Italic", f"{FAMILY}-BoldItalic"
HEAD, HEAD_BLACK = "CV-Head", "CV-Head-Black"       # заголовки разделов и имя
HEAD_BOLD = f"{HEAD}-Bold"
MONO = "CV-Mono"                                    # даты, контакты, стек, маркеры

_SYSTEM_FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
# Системные шрифты Windows: семейство → файлы regular, bold, italic, bold italic, black.
_WINDOWS_FAMILIES = {
    "calibri": ("calibri.ttf", "calibrib.ttf", "calibrii.ttf", "calibriz.ttf", None),
    "segoe ui": ("segoeui.ttf", "segoeuib.ttf", "segoeuii.ttf", "segoeuiz.ttf", "segoeuibl.ttf"),
    "times new roman": ("times.ttf", "timesbd.ttf", "timesi.ttf", "timesbi.ttf", None),
    "georgia": ("georgia.ttf", "georgiab.ttf", "georgiai.ttf", "georgiaz.ttf", None),
    "verdana": ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf", None),
    "consolas": ("consola.ttf", "consolab.ttf", None, None, None),
    "tahoma": ("tahoma.ttf", "tahomabd.ttf", None, None, None),
}
_STYLES = ("regular", "bold", "italic", "bold_italic", "black")
# Чем заменить недостающее начертание.
_FALLBACK = {"bold": "regular", "italic": "regular", "bold_italic": "italic", "black": "bold"}


class FontError(Exception):
    """Не найден файл шрифта."""


@dataclass(frozen=True)
class FontSet:
    regular: str
    bold: str
    italic: str
    bold_italic: str
    heading: str
    heading_bold: str
    heading_black: str
    mono: str
    label: str


def load_fonts(cfg: Config) -> FontSet:
    """Находит файлы шрифтов, регистрирует их в ReportLab и возвращает набор для вёрстки."""
    text = _resolve(cfg.fonts.text, FONT_STYLES, cfg, "font")
    heading = _resolve(cfg.fonts.heading, DISPLAY_STYLES, cfg, "font.heading")
    mono = _resolve(cfg.fonts.mono, ("regular",), cfg, "font.mono")
    for name, path in ((FAMILY, text["regular"]), (BOLD, text["bold"]), (ITALIC, text["italic"]),
                       (BOLD_ITALIC, text["bold_italic"]), (HEAD, heading["regular"]),
                       (HEAD_BOLD, heading["bold"]), (HEAD_BLACK, heading["black"]), (MONO, mono["regular"])):
        pdfmetrics.registerFont(TTFont(name, str(path)))
    registerFontFamily(FAMILY, normal=FAMILY, bold=BOLD, italic=ITALIC, boldItalic=BOLD_ITALIC)
    return FontSet(str(text["regular"]), str(text["bold"]), str(text["italic"]), str(text["bold_italic"]),
                   str(heading["regular"]), str(heading["bold"]), str(heading["black"]), str(mono["regular"]),
                   cfg.fonts.text.family or Path(text["regular"]).stem)


def _resolve(family: FontFamily, styles: tuple[str, ...], cfg: Config, where: str) -> dict[str, Path]:
    """Файлы всех начертаний семейства: свои TTF, затем системные, затем ближайшее имеющееся."""
    system = _WINDOWS_FAMILIES.get(family.family.strip().casefold())
    found: dict[str, Path] = {}
    for n, style in enumerate(_STYLES):
        if style in family.files:
            if family.files[style].is_file():
                found[style] = family.files[style]
                continue
            cfg.notes.append(f"[{where}.files] {style}: файл {family.files[style]} не найден — берём системный шрифт")
        if system and system[n] and (_SYSTEM_FONTS / system[n]).is_file():
            found[style] = _SYSTEM_FONTS / system[n]

    if "regular" not in found:
        known = ", ".join(sorted(_WINDOWS_FAMILIES))
        raise FontError(
            f"Шрифт «{family.family or where}» не найден. Системные шрифты Windows: {known}. "
            f"Свой шрифт положите в папку резюме и укажите его файлы в [{where}.files] cv.toml."
        )

    for style in styles:                              # regular идёт первым, поэтому замена уже найдена
        if style not in found:
            found[style] = found[_FALLBACK[style]]
    # Без начертаний bold/italic теги <b> и <i> останутся обычным текстом — предупредим об этом.
    for style in ("bold", "italic", "bold_italic"):
        if style in styles and style not in family.files and not (system and system[_STYLES.index(style)]):
            cfg.notes.append(f"У шрифта «{family.family or where}» нет начертания {style} — выделение в тексте не сработает")
    return found
