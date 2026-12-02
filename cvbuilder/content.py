"""Резюме в markdown → токены для вёрстки."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.token import Token

PROFILE_FILE = "profile.md"
MD = MarkdownIt("commonmark")

_FRONT_MATTER = re.compile(r"\A---\n.*?\n(?:---|\.\.\.)[ \t]*\n?", re.DOTALL)
# Невидимые символы, попадающие в текст при копировании из Word и веба.
_INVISIBLE = {0x200B: "", 0x200C: "", 0x200D: "", 0xFEFF: "", 0x00AD: "", 0x2011: "-", 0x202F: "\u00a0", 0x2007: "\u00a0"}


class ContentError(Exception):
    """Ошибка в markdown-файлах резюме."""


@dataclass
class Profile:
    name: Token                 # заголовок `#` — имя с разметкой
    tagline: Token | None       # первый абзац после имени — должность
    tokens: list[Token]         # должность и контакты, всё что после имени
    source: Path


@dataclass
class Section:
    title: Token                # заголовок `#` раздела с разметкой
    tokens: list[Token]         # содержимое раздела
    source: Path


def plain(inline: Token) -> str:
    """Токен inline без разметки — для метаданных PDF и служебных сообщений."""
    parts: list[str] = []
    for token in inline.children or []:
        if token.type in ("text", "code_inline", "html_inline"):
            parts.append(token.content)
        elif token.type == "softbreak":
            parts.append(" ")
        elif token.children:
            parts.append(plain(token))
    return "".join(parts)


def load_content(content_dir: Path) -> tuple[Profile, list[Section]]:
    """Читает profile.md и разделы из папки content (порядок разделов — по имени файла)."""
    profile_path = content_dir / PROFILE_FILE
    if not profile_path.is_file():
        raise ContentError(f"Нет файла {profile_path}: его заголовок `#` — это имя, далее должность и контакты")
    tokens = _parse(profile_path)
    _require_title(tokens, profile_path)
    name = tokens[1]
    for token in tokens[3:]:
        if token.type == "heading_open" and token.tag == "h1":
            raise ContentError(
                f"{profile_path.name}: второй заголовок `#`. В этом файле только имя и контакты, "
                f"разделы резюме — отдельные файлы в {content_dir.name}/"
            )
    profile = Profile(name, _first_paragraph(tokens[3:]), tokens[3:], profile_path)

    sections = []
    for path in sorted(content_dir.glob("*.md"), key=lambda p: p.name.casefold()):
        if path == profile_path:
            continue
        tokens = _parse(path)
        _require_title(tokens, path)
        sections.append(Section(tokens[1], tokens[3:], path))
    return profile, sections


def _parse(path: Path) -> list[Token]:
    text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    text = _FRONT_MATTER.sub("", text, count=1).translate(_INVISIBLE)
    tokens = MD.parse(text)
    while tokens and tokens[0].type == "html_block" and tokens[0].content.strip().startswith("<!--"):
        tokens.pop(0)                # подсказки-комментарии в начале файла не считаются содержимым
    return tokens


def _first_paragraph(tokens: list[Token]) -> Token | None:
    """Inline-токен первого абзаца, если он же — первый блок (это должность в шапке)."""
    if tokens and tokens[0].type == "paragraph_open":
        return tokens[1]
    return None


def _require_title(tokens: list[Token], path: Path) -> None:
    if not tokens or tokens[0].type != "heading_open" or tokens[0].tag != "h1":
        raise ContentError(f"{path.name}: файл должен начинаться с заголовка `# Название`")
