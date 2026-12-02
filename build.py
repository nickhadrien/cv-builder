"""Сборка резюме: python build.py → PDF на одну страницу. Текст — content/*.md, настройки — cv.toml."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from cvbuilder import (AUTO, LEVELS, BuildError, ConfigError, ContentError, FontError,
                       PhotoError, build_resume, find_photo, load_config, load_content, load_fonts,
                       prepare)

EXIT_NOT_ONE_PAGE, EXIT_ERROR, EXIT_NOT_WRITTEN = 1, 2, 3


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):   # чтобы «—» и ««»» не роняли вывод в консоли с другой кодировкой
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = _parse_args(argv)
    try:
        return _build(args)
    except (ConfigError, ContentError, FontError, PhotoError, BuildError) as e:
        print(f"Ошибка: {e}", file=sys.stderr)
        return EXIT_ERROR


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Собрать одностраничное резюме в PDF из markdown-файлов.")
    parser.add_argument("root", nargs="?", default=str(Path(__file__).resolve().parent),
                        help="папка резюме (по умолчанию — папка скрипта)")
    parser.add_argument("-o", "--output", help="куда записать PDF (по умолчанию — output из cv.toml)")
    parser.add_argument("--level", help=f"уровень плотности: {AUTO} (по умолчанию) или "
                                        + ", ".join(level.name for level in LEVELS))
    parser.add_argument("--photo", help="файл фото только для этого запуска")
    parser.add_argument("--no-photo", action="store_true", help="собрать без фото и без места под него")
    parser.add_argument("--lang", help="копия на другом языке: код раздела [languages.<код>] из cv.toml (например, en)")
    return parser.parse_args(argv)


def _build(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    cfg = load_config(root, lang=args.lang)
    if args.level:
        cfg.level = args.level
    output = Path(args.output) if args.output else cfg.output

    load_fonts(cfg)
    profile, sections = load_content(cfg.content)

    notes: list[str] = []
    if args.no_photo:
        cfg.photo.reserve = False
    photo_file = None if args.no_photo else find_photo(cfg.photo, root)
    if args.photo:
        photo_file = Path(args.photo)
        if not photo_file.is_file():
            raise PhotoError(f"Фото не найдено: {photo_file}")
    elif photo_file is None:
        notes.append("Место под фото оставлено пустым — положите assets/photo.jpg, чтобы оно появилось в шапке."
                     if cfg.photo.reserve else
                     "Фото не задано — резюме собрано без него. Положите файл assets/photo.jpg, "
                     "чтобы он появился в шапке.")
    temporary = prepare(photo_file, cfg.photo) if photo_file else None
    try:
        result = build_resume(profile, sections, cfg, temporary)
    finally:
        if temporary:
            Path(temporary).unlink(missing_ok=True)

    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        output.write_bytes(result.data)
    except PermissionError:
        print(f"Ошибка: не удалось записать {output} — файл открыт в другой программе. "
              f"Закройте PDF и повторите.", file=sys.stderr)
        return EXIT_NOT_WRITTEN

    for note in notes + cfg.notes + result.notes:
        print(f"  ! {note}")
    if not result.ok:
        print(f"  НЕ ПОМЕСТИЛОСЬ: {output} — {_pages(result.pages)} даже на самом плотном уровне "
              f"«{result.level.name}», лишнего текста примерно на {result.overflow_pt / 12:.0f} строк. "
              f"Сократите текст или уберите фото (--no-photo).")
        return EXIT_NOT_ONE_PAGE
    print(f"OK {output} — 1 страница, плотность «{result.level.name}», заполнено {result.fill:.0%}")
    return 0


def _pages(count: int) -> str:
    """1 страница, 2 страницы, 5 страниц."""
    if count % 100 in (11, 12, 13, 14):
        return f"{count} страниц"
    return f"{count} страница" if count % 10 == 1 else f"{count} страницы" if count % 10 in (2, 3, 4) else f"{count} страниц"


if __name__ == "__main__":
    sys.exit(main())
