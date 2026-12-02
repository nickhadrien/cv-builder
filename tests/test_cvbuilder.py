"""Автотесты сборщика: python -m unittest discover -s tests -t ."""

from __future__ import annotations

import io
import os
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from cvbuilder import (Config, ConfigError, ContentError, FontError, LEVELS, PhotoError, PhotoSettings,
                       build_resume, find_photo, load_config, load_content, load_fonts, prepare)
from cvbuilder.config import FontFamily
from cvbuilder.content import MD, plain
from cvbuilder.photo import crop_box
from cvbuilder.render import (INDENT_PT, MIN_FONT_PT, Chips, Divider, Photo, Renderer, _inline, _photo_flow,
                              make_styles)
from build import main

ROOT = Path(".").resolve()
FONTS = ROOT / "fonts"
SEGOE = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segoeui.ttf"
needs_windows_fonts = unittest.skipUnless(SEGOE.is_file(), "нужны системные шрифты Windows (Segoe UI)")
needs_mono = unittest.skipUnless((FONTS / "JetBrainsMono-Regular.ttf").is_file(), "нужен шрифт из fonts/")

PROFILE = "# Тест Имя\n\nИнженер\n\nГород · [mail@example.com](mailto:mail@example.com)\n"
SECTION = "# Раздел\n\nТекст раздела.\n"
JOB = "# Опыт\n\n## Компания — Должность | 2020 — 2021\n\nстек\n"       # таблица в тексте
LONG_SECTION = "# Длинный\n\n" + "\n".join(f"- пункт {n}" for n in range(400)) + "\n"


def make_cv(folder: Path, extra: dict[str, str] | None = None) -> Path:
    """Пишет минимальное резюме в folder/content и возвращает эту папку."""
    content = folder / "content"
    content.mkdir()
    (content / "profile.md").write_text(PROFILE, encoding="utf-8")
    (content / "01-section.md").write_text(SECTION, encoding="utf-8")
    for name, text in (extra or {}).items():
        (content / name).write_text(text, encoding="utf-8")
    return content


class ContentTest(unittest.TestCase):
    def test_sections_are_ordered_by_file_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            content = make_cv(Path(tmp), {"03-c.md": "# C\n\nтекст\n", "02-b.md": "# B\n\nтекст\n"})
            profile, sections = load_content(content)
        self.assertEqual(plain(profile.name), "Тест Имя")
        self.assertEqual(plain(profile.tagline), "Инженер")
        self.assertEqual([plain(section.title) for section in sections], ["Раздел", "B", "C"])

    def test_front_matter_bom_and_invisible_chars_are_dropped(self):
        notes = "\ufeff---\nlayout: x\n---\n<!-- подсказка -->\n# Замет\u00adки\n\nтекст\u200b\n"
        with tempfile.TemporaryDirectory() as tmp:
            _, sections = load_content(make_cv(Path(tmp), {"02-notes.md": notes}))
        self.assertEqual(plain(sections[1].title), "Заметки")

    def test_errors_name_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            content = make_cv(folder)
            with self.assertRaisesRegex(ContentError, "profile.md"):
                load_content(folder / "missing")

            (content / "02-bad.md").write_text("Текст без заголовка\n", encoding="utf-8")
            with self.assertRaisesRegex(ContentError, "02-bad.md"):
                load_content(content)

            (content / "02-bad.md").unlink()
            (content / "profile.md").write_text("# Имя\n\n# Лишний\n", encoding="utf-8")
            with self.assertRaisesRegex(ContentError, "profile.md"):
                load_content(content)


class ConfigTest(unittest.TestCase):
    def test_defaults_without_file(self):
        cfg = load_config(Path("C:/nowhere"))
        self.assertEqual(cfg.level, "auto")
        self.assertEqual(cfg.levels(), list(LEVELS))
        self.assertAlmostEqual(cfg.width_pt, 595.28 - 2 * 15 * 2.8346, places=1)
        self.assertEqual((cfg.lang, cfg.content, cfg.photo.reserve), (None, Path("C:/nowhere") / "content", False))

    def test_reads_toml_and_reports_unknown_keys(self):
        text = (
            'output = "out/x.pdf"\n[layout]\nlevel = "tight"\nlevl = 1\n[photo]\nwidth_mm = 30\ncrop = "center"\n'
            'reserve = true\nplaceholder = true\n'
            '[palette]\naccent = "#112233"\nneon = "#44cc44"\n[style]\nuppercase_headings = false\nbullet = "▸"\n'
            'tagline_prefix = ">> "\nsection_index = true\nchip_shape = "cut"\nbracket_dates = true\nheader_rule = true\n'
            '[font]\nfamily = "Verdana"\n[font.heading]\nfiles = { regular = "fonts/a.ttf", '
            'bold = "fonts/b.ttf", black = "fonts/JetBrainsMono-ExtraBold.ttf" }\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cv.toml").write_text(text, encoding="utf-8")
            cfg = load_config(root)
        self.assertEqual(cfg.output, root / "out" / "x.pdf")
        self.assertEqual([level.name for level in cfg.levels()], ["tight"])
        self.assertEqual((cfg.photo.width_mm, cfg.photo.crop), (30.0, "center"))
        self.assertEqual((cfg.photo.reserve, cfg.photo.placeholder), (True, True))
        self.assertEqual(cfg.palette.accent.hexval(), "0x112233")
        self.assertEqual(cfg.palette.neon.hexval(), "0x44cc44")
        self.assertEqual((cfg.style.uppercase_headings, cfg.style.bullet, cfg.style.tagline_prefix), (False, "▸", ">>"))
        self.assertEqual((cfg.style.section_index, cfg.style.chip_shape, cfg.style.bracket_dates, cfg.style.header_rule),
                         (True, "cut", True, True))
        self.assertEqual(cfg.fonts.text.family, "Verdana")
        self.assertEqual(cfg.fonts.heading.files["black"], root / "fonts" / "JetBrainsMono-ExtraBold.ttf")
        self.assertTrue(any("levl" in note for note in cfg.notes), cfg.notes)

    def test_language_copy_gets_its_own_content_and_output(self):
        text = ('output = "out/cv.pdf"\n[languages.en]\ncontent = "content.en"\n[languages.de]\ncontent = "content.de"\n'
                'output = "out/de.pdf"\n')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cv.toml").write_text(text, encoding="utf-8")
            base, en, de = load_config(root), load_config(root, "en"), load_config(root, "de")
            with self.assertRaisesRegex(ConfigError, "fr"):
                load_config(root, "fr")
        self.assertEqual((base.lang, base.content, base.output), (None, root / "content", root / "out" / "cv.pdf"))
        self.assertEqual((en.lang, en.content, en.output), ("en", root / "content.en", root / "out" / "cv_EN.pdf"))
        self.assertEqual((de.lang, de.content, de.output), ("de", root / "content.de", root / "out" / "de.pdf"))
        self.assertEqual(en.level, de.level)

    def test_rejects_bad_values(self):
        bad = [
            ('[layout]\nlevel = "huge"\n', "level"),
            ("[photo]\nwidth_mm = 1\n", "width_mm"),
            ('[photo]\ncrop = "middle"\n', "crop"),
            ('[palette]\naccent = "violet"\n', "accent"),
            ("[page]\nmargin_mm = \"много\"\n", "margin_mm"),
            ('[style]\nphoto_corners = "yes"\n', "photo_corners"),
            ("[font]\nfamily = 5\n", "family"),
            ('[photo]\nreserve = "yes"\n', "reserve"),
            ('[style]\nchip_shape = "oval"\n', "chip_shape"),
        ]
        for text, word in bad:
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "cv.toml").write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ConfigError, word):
                    load_config(Path(tmp))


@needs_windows_fonts
class FontsTest(unittest.TestCase):
    def setUp(self):
        self.cfg = Config(root=ROOT)

    @needs_mono
    def test_bundled_files_are_registered(self):
        mono = FontFamily(files={"regular": FONTS / "JetBrainsMono-Regular.ttf"})
        fonts = load_fonts(replace(self.cfg, fonts=replace(self.cfg.fonts, mono=mono)))
        self.assertEqual(Path(fonts.mono), FONTS / "JetBrainsMono-Regular.ttf")
        self.assertEqual(Path(fonts.heading), Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "consola.ttf")

    @needs_mono
    def test_missing_file_falls_back_to_system_font(self):
        heading = FontFamily("Consolas", files={"regular": FONTS / "nope.ttf",
                                                "black": FONTS / "JetBrainsMono-ExtraBold.ttf"})
        cfg = replace(self.cfg, fonts=replace(self.cfg.fonts, heading=heading))
        fonts = load_fonts(cfg)
        self.assertTrue(any("nope.ttf" in note for note in cfg.notes), cfg.notes)
        self.assertEqual(Path(fonts.heading), Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "consola.ttf")
        self.assertEqual(Path(fonts.heading_black), FONTS / "JetBrainsMono-ExtraBold.ttf")

    def test_unknown_family_is_an_error(self):
        text = FontFamily(family="No Such Font")
        with self.assertRaisesRegex(FontError, "No Such Font"):
            load_fonts(replace(self.cfg, fonts=replace(self.cfg.fonts, text=text)))


@needs_windows_fonts
class RenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = Config(root=ROOT)
        load_fonts(cls.cfg)

    def renderer(self) -> Renderer:
        return Renderer(make_styles(LEVELS[2], self.cfg), self.cfg)

    def test_inline_markup_becomes_reportlab_markup(self):
        renderer = self.renderer()
        renderer.source = Path("x.md")
        markup = renderer.inline(_inline('**жирный**, *курсив*, `код`, [ссылка](https://t.me/x) и <b>& сырой</b>'))
        self.assertEqual(
            markup,
            '<b>жирный</b>, <i>курсив</i>, <font name="CV-Mono">код</font>, '
            '<a href="https://t.me/x" color="#1a7897">ссылка</a> и &lt;b&gt;&amp; сырой&lt;/b&gt;',
        )

    def test_chars_missing_from_font_are_reported(self):
        renderer = self.renderer()
        renderer.source = Path("skills.md")
        renderer.inline(_inline("привет \U0001F600"))
        self.assertEqual(len(renderer.warnings()), 1)
        self.assertIn("skills.md", renderer.warnings()[0])
        self.assertIn("1F600", renderer.warnings()[0])

    def test_header_uppercases_name_and_prefixes_tagline(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile, _ = load_content(make_cv(Path(tmp)))
            flow = self.renderer().header(profile, None)
        self.assertEqual(flow[0].text, "ТЕСТ ИМЯ")
        self.assertTrue(flow[1].text.startswith('<font color="#838079">//</font>\u00a0Инженер'), flow[1].text)

    def test_section_heading_is_uppercase_and_gets_divider(self):
        flow = self.renderer()._heading(_inline("Навыки"), 1)
        self.assertEqual(flow[0].text, "НАВЫКИ")
        self.assertIsInstance(flow[1], Divider)
        self.assertEqual(flow[1].wrap(300, 1000), (300, Divider.THICK_PT))

    def test_entry_heading_puts_dates_on_the_right(self):
        renderer = self.renderer()
        table = renderer._heading(_inline("КМ Лаб — Инженер | 11.2023 — н. в."), 2)[0]
        left, right = table._cellvalues[0]
        self.assertEqual(left.text, "КМ Лаб — Инженер")
        self.assertEqual(right.text, "11.2023 — н. в.")
        self.assertAlmostEqual(sum(table._argW), renderer.st.width)
        self.assertEqual(renderer._heading(_inline("Без даты"), 2)[0].text, "Без даты")

    def test_chips_fence_becomes_outlined_chips(self):
        fence = MD.parse("```chips\nSQL · Git, Docker\n```")[0]
        chips = self.renderer()._code(fence)[0]
        self.assertIsInstance(chips, Chips)
        self.assertEqual(chips.rows, [["SQL", "Git", "Docker"]])
        self.assertIsNotNone(chips.outline)

    def test_chips_wrap_like_text(self):
        chips = Chips([["SQL"] * 30], font="CV-Mono", size=10, text_color=None, fill=None)
        _, height = chips.wrap(200, 1000)
        rows = len(chips.lines)
        self.assertGreater(rows, 1)
        self.assertAlmostEqual(height, rows * chips.chip_h + (rows - 1) * chips.line_gap)
        self.assertTrue(all(x + w <= 200 + 1e-6 for line in chips.lines for x, w, _ in line))

    def test_photo_corners_add_air_around_the_image(self):
        self.assertEqual(Photo("x.jpg", 100, 130).wrap(0, 0), (100, 130))
        framed = Photo("x.jpg", 100, 130, corners="accent")
        self.assertEqual(framed.wrap(0, 0), (100 + 2 * Photo.PAD_PT, 130 + 2 * Photo.PAD_PT))

    def test_reserved_photo_space_matches_the_photo_frame(self):
        cfg = replace(self.cfg, photo=replace(self.cfg.photo, reserve=True))
        blank = _photo_flow(cfg, None)
        self.assertIsNone(blank.path)
        self.assertEqual(_photo_flow(self.cfg, None), None)                      # без reserve места нет
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "photo.jpg"
            Image.new("RGB", (300, 400), "white").save(src)
            photo = _photo_flow(cfg, prepare(src, cfg.photo))                    # то же место, что и фото
            try:
                self.assertEqual(blank.wrap(0, 0), photo.wrap(0, 0))
            finally:
                Path(photo.path).unlink()
        self.assertIsNotNone(_photo_flow(replace(cfg, photo=replace(cfg.photo, placeholder=True)), None).corners)

    def test_reserved_space_keeps_layout_when_photo_appears(self):
        cfg = replace(self.cfg, photo=replace(self.cfg.photo, reserve=True))
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "photo.jpg"
            Image.new("RGB", (300, 400), "white").save(src)
            profile, sections = load_content(make_cv(Path(tmp), {"02-job.md": JOB}))
            blank = build_resume(profile, sections, cfg)
            prepared = prepare(src, cfg.photo)
            try:
                with_photo = build_resume(profile, sections, cfg, prepared)
            finally:
                Path(prepared).unlink()
        self.assertTrue(blank.ok and with_photo.ok)
        self.assertAlmostEqual(blank.fill, with_photo.fill)

    def test_paragraphs_start_at_margin_and_chips_keep_their_distance(self):
        st = make_styles(LEVELS[2], self.cfg)
        self.assertEqual(st.indents[0].leftIndent, 0)                     # обычный абзац — у края
        self.assertGreaterEqual(st.indents[1].leftIndent, INDENT_PT)      # продолжение пункта — под текстом пункта
        self.assertGreater(st.chips["space_before"], 0)
        self.assertGreater(st.chips["space_after"], st.chips["space_before"])

    def test_optional_cyberpunk_details(self):
        cfg = replace(self.cfg, style=replace(self.cfg.style, section_index=True, bracket_dates=True,
                                              chip_shape="cut", header_rule=True))
        st = make_styles(LEVELS[2], cfg)
        self.assertEqual(st.chips["shape"], "cut")
        renderer = Renderer(st, cfg)
        self.assertTrue(renderer._heading(_inline("Навыки"), 1)[0].text.startswith('<font color="#838079">01</font>'))
        self.assertTrue(renderer._heading(_inline("Опыт"), 1)[0].text.startswith('<font color="#838079">02</font>'))
        table = renderer._heading(_inline("КМ Лаб | 11.2023 — н. в."), 2)[0]
        self.assertEqual(table._cellvalues[0][1].text, "[11.2023 — н. в.]")
        with tempfile.TemporaryDirectory() as tmp:
            profile, _ = load_content(make_cv(Path(tmp)))
            self.assertIsInstance(renderer.header(profile, None)[0], Divider)       # линия над шапкой
        for shape in ("round", "cut", "square"):                                    # каждая форма рисуется
            chips = Chips([["SQL", "Git"]], font="CV-Mono", size=10, text_color="#000000", fill="#ffffff",
                          outline="#000000", shape=shape)
            chips.wrap(200, 1000)
            canvas = Canvas(io.BytesIO())
            chips.drawOn(canvas, 0, 800)

    def test_font_never_shrinks_below_floor(self):
        for level in LEVELS:
            self.assertGreaterEqual(make_styles(level, self.cfg).body.fontSize, MIN_FONT_PT)

    def test_build_fits_one_page_at_the_airiest_level(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile, sections = load_content(make_cv(Path(tmp)))
            result = build_resume(profile, sections, self.cfg)
        self.assertTrue(result.ok)
        self.assertEqual(result.level.name, "spacious")
        self.assertTrue(result.data.startswith(b"%PDF"))

    def test_pdf_contains_only_embedded_fonts(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "photo.jpg"
            Image.new("RGB", (300, 400), "white").save(src)
            profile, sections = load_content(make_cv(Path(tmp), {"02-job.md": JOB}))
            prepared = prepare(src, PhotoSettings())
            try:
                result = build_resume(profile, sections, self.cfg, prepared)     # таблица с фото в шапке
            finally:
                Path(prepared).unlink()
        self.assertNotIn(b"Helvetica", result.data)
        self.assertIn(b"SegoeUI", result.data)

    def test_overflow_is_reported_not_hidden(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile, sections = load_content(make_cv(Path(tmp), {"02-long.md": LONG_SECTION}))
            auto = build_resume(profile, sections, self.cfg)
            pinned = build_resume(profile, sections, replace(self.cfg, level="tight"))
        self.assertFalse(auto.ok)
        self.assertEqual(auto.level.name, "compact")
        self.assertGreater(auto.overflow_pt, 0)
        self.assertFalse(pinned.ok)
        self.assertEqual(pinned.level.name, "tight")


class PhotoTest(unittest.TestCase):
    def test_crop_box(self):
        self.assertEqual(crop_box(4000, 3000, 0.75), (875, 0, 3125, 3000))     # широкое — режем бока
        self.assertEqual(crop_box(1000, 4000, 0.75, "top"), (0, 0, 1000, 1333))
        self.assertEqual(crop_box(1000, 4000, 0.75, "center"), (0, 1333, 1000, 2666))
        self.assertEqual(crop_box(1000, 4000, 0.75, "bottom"), (0, 2667, 1000, 4000))
        self.assertEqual(crop_box(300, 400, 0.75), (0, 0, 300, 400))           # уже в пропорции

    def test_prepare_crops_converts_and_shrinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "photo.png"
            Image.new("RGBA", (2000, 1000), (200, 30, 30, 128)).save(src)
            prepared = prepare(src, PhotoSettings())
            try:
                with Image.open(prepared) as image:
                    self.assertEqual((image.format, image.mode), ("JPEG", "RGB"))
                    self.assertEqual(image.size, (372, 496))
            finally:
                Path(prepared).unlink()

    def test_prepare_keeps_small_photo_unscaled(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "small.jpg"
            Image.new("RGB", (100, 130), "white").save(src)
            prepared = prepare(src, PhotoSettings())
            try:
                with Image.open(prepared) as image:
                    self.assertEqual(image.size, (98, 130))
            finally:
                Path(prepared).unlink()

    def test_prepare_reports_unreadable_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "photo.jpg"
            src.write_bytes(b"not an image")
            with self.assertRaisesRegex(PhotoError, "не читается"):
                prepare(src, PhotoSettings())

    def test_find_photo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertIsNone(find_photo(PhotoSettings(), root))
            (root / "assets").mkdir()
            (root / "assets" / "photo.png").write_bytes(b"x")
            self.assertEqual(find_photo(PhotoSettings(), root), root / "assets" / "photo.png")
            with self.assertRaises(PhotoError):
                find_photo(PhotoSettings(file=root / "missing.jpg"), root)


@needs_windows_fonts
class CliTest(unittest.TestCase):
    def test_exit_codes_and_output_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            content = make_cv(root, {"02-long.md": LONG_SECTION})
            out = Path(tmp) / "out" / "cv.pdf"
            self.assertEqual(main([str(root), "-o", str(out)]), 1)      # не поместилось
            self.assertTrue(out.read_bytes().startswith(b"%PDF"))

            (content / "02-long.md").unlink()
            self.assertEqual(main([str(root), "-o", str(out)]), 0)      # одна страница

            self.assertEqual(main([str(root), "--level", "nope"]), 2)   # ошибка в аргументах

    def test_language_copy_is_built_by_lang_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            content = make_cv(root)
            english = content.parent / "content.en"
            english.mkdir()
            for path in content.glob("*.md"):
                (english / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            (english / "profile.md").write_text(PROFILE.replace("Тест Имя", "John Copy"), encoding="utf-8")
            (root / "cv.toml").write_text('[languages.en]\ncontent = "content.en"\n', encoding="utf-8")
            out = Path(tmp) / "out" / "cv.pdf"
            self.assertEqual(main([str(root), "-o", str(out), "--lang", "en"]), 0)
            self.assertIn("John Copy", pdf_info(out.read_bytes(), b"Title"))  # в PDF — текст из content.en
            self.assertEqual(main([str(root), "-o", str(out), "--lang", "fr"]), 2)   # нет такого языка


def pdf_info(data: bytes, key: bytes) -> str:
    """Строковое поле словаря Info: ReportLab пишет его как текст, а без кириллицы — вовсе без UTF-16;
    байты вне ASCII — восьмеричными escape-последовательностями."""
    field = re.search(rb"/" + key + rb" \((.*?)\) /", data, re.S)
    raw = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m.group(1), 8)]), field.group(1))
    return raw.decode("utf-16") if raw.startswith(b"\xfe\xff") else raw.decode("latin-1")


if __name__ == "__main__":
    unittest.main()
