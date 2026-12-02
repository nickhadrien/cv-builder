"""Вёрстка резюме в PDF: стили, блоки markdown и подбор плотности под одну страницу."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from xml.sax.saxutils import escape

from markdown_it.token import Token
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import getAscentDescent, getFont, stringWidth
from reportlab.platypus import (BaseDocTemplate, Flowable, Frame, HRFlowable, PageTemplate, Paragraph,
                                Spacer, Table, TableStyle)
from reportlab.platypus.doctemplate import LayoutError

from .config import Config, Level, tint
from .content import MD, Profile, Section, plain
from .fonts import BOLD, BOLD_ITALIC, FAMILY, HEAD, HEAD_BLACK, HEAD_BOLD, ITALIC, MONO

BODY_PT = 10.0            # кегль текста (уровень «normal»)
BODY_LEADING_PT = 13.4    # базовый интервал строк
MONO_PT = 9.0             # моноширинные подписи: даты, контакты, стек
MIN_FONT_PT = 9.0         # мельче 9 pt (12 px) текст не уменьшается даже на самом плотном уровне
MIN_LEADING_PT = 12.0
INDENT_PT = 13.0          # шаг отступа в списках
MAX_DEPTH = 4
PHOTO_GAP_PT = 12.0       # от текста шапки до фото
PHOTO_BRACKET_PT = 3.5    # отступ уголков рамки от фото
_META_PADDING_PT = 8.0    # от текста записи до дат справа
CREATOR = "CV Builder"

_CHIP_SPLIT = re.compile(r"\s*[·|;]\s*|\s*,\s*")
_NESTED_MARKERS = ("–", "·")


class BuildError(Exception):
    """Резюме не удалось сверстать."""


@dataclass
class BuildResult:
    data: bytes
    pages: int
    level: Level
    fill: float           # доля полосы набора, занятая текстом
    overflow_pt: float    # сколько пунктов текста не поместилось (0, если страница одна)
    notes: list[str]

    @property
    def ok(self) -> bool:
        return self.pages == 1


# ── Стили ──────────────────────────────────────────────────────────────────


@dataclass
class Styles:
    width: float
    spacing: float
    body: ParagraphStyle
    indents: dict[int, ParagraphStyle]   # глубина списка → текст пункта без маркера (продолжение, вложенные блоки)
    name: ParagraphStyle
    tagline: ParagraphStyle
    meta: ParagraphStyle
    section: ParagraphStyle
    entry: ParagraphStyle
    entry_meta: ParagraphStyle
    entry_sub: ParagraphStyle
    subheading: ParagraphStyle
    quote: ParagraphStyle
    code: ParagraphStyle
    link_color: str
    marker_color: str
    muted_color: str
    divider: dict
    chips: dict


def make_styles(level: Level, cfg: Config) -> Styles:
    """Стили для одного уровня плотности. Шрифт и строки растягиваются пропорционально,
    промежутки — по своему множителю; ниже MIN_FONT_PT и MIN_LEADING_PT ничего не опускается."""
    pal, sp = cfg.palette, level.spacing

    def size(base: float) -> float:
        return max(MIN_FONT_PT, base * level.font)

    def leading(base: float) -> float:
        return max(MIN_LEADING_PT, base * level.font * level.leading)

    def make(name: str, font: str, base: float, lead: float, **extra) -> ParagraphStyle:
        return ParagraphStyle(name, fontName=font, fontSize=size(base), leading=leading(lead), **extra)

    body = make("body", FAMILY, BODY_PT, BODY_LEADING_PT, textColor=pal.text, spaceAfter=2.5 * sp)
    mono = make("mono", MONO, MONO_PT, BODY_LEADING_PT)
    # обычный абзац стоит у края; продолжение пункта списка выравнивается под его текст, а не под маркер
    indents = {depth: ParagraphStyle(f"text{depth}", parent=body, leftIndent=INDENT_PT * depth + (12 if depth else 0))
               for depth in range(MAX_DEPTH + 1)}

    return Styles(
        width=cfg.width_pt,
        spacing=sp,
        body=body,
        indents=indents,
        name=make("name", HEAD_BLACK, 21, 23, textColor=pal.text, spaceAfter=1),
        tagline=make("tagline", MONO, MONO_PT, 13.5, textColor=pal.accent, spaceAfter=1),
        meta=ParagraphStyle("meta", parent=mono, textColor=pal.muted, spaceAfter=0.5),
        section=make("section", HEAD_BOLD, 10.5, 13.5, textColor=pal.accent, spaceBefore=9 * sp),
        entry=make("entry", BOLD, 11, 13.6, spaceBefore=3 * sp, spaceAfter=1.5),
        entry_meta=ParagraphStyle("entry_meta", parent=mono, leading=leading(13.6), textColor=pal.muted,
                                  alignment=TA_RIGHT),
        entry_sub=ParagraphStyle("entry_sub", parent=mono, textColor=pal.muted, spaceAfter=2 * sp),
        subheading=make("subheading", BOLD, BODY_PT, BODY_LEADING_PT, spaceBefore=4 * sp, spaceAfter=0.5),
        quote=make("quote", ITALIC, BODY_PT, BODY_LEADING_PT, textColor=pal.muted, leftIndent=INDENT_PT,
                   spaceAfter=2.5 * sp),
        code=ParagraphStyle("code", parent=mono, textColor=pal.text, spaceAfter=2.5 * sp),
        link_color="#" + pal.accent.hexval()[2:],
        marker_color="#" + pal.accent.hexval()[2:],
        muted_color="#" + pal.muted.hexval()[2:],
        divider=dict(bar=pal.neon, line=tint(pal.accent, 0.4), node=pal.accent,
                     space_before=2.5, space_after=2 + 1.5 * sp),
        chips=dict(font=MONO, size=mono.fontSize, text_color=pal.text, fill=tint(pal.accent, 0.07),
                   outline=tint(pal.accent, 0.45), space_before=3 * sp, space_after=5 * sp,
                   shape=cfg.style.chip_shape),
    )


def _cell_font(style: ParagraphStyle) -> list[tuple]:
    """Шрифт ячеек таблицы: без него ReportLab выставляет свой невстроенный Helvetica."""
    return [("FONTNAME", (0, 0), (-1, -1), style.fontName),
            ("FONTSIZE", (0, 0), (-1, -1), style.fontSize),
            ("LEADING", (0, 0), (-1, -1), style.leading)]


# ── Специальные flowables ───────────────────────────────────────────────────


class Divider(Flowable):
    """Разделитель раздела: короткий неоновый брусок, тонкая линия и квадратный «узел» на конце."""

    BAR_PT = 22.0
    THICK_PT = 2.4

    def __init__(self, bar, line, node, space_before: float = 2.5, space_after: float = 0.0):
        super().__init__()
        self.bar, self.line, self.node = bar, line, node
        self.spaceBefore, self.spaceAfter = space_before, space_after
        self.width, self.height = 0.0, self.THICK_PT

    def wrap(self, avail_width: float, avail_height: float) -> tuple[float, float]:
        self.width = avail_width
        return self.width, self.height

    def draw(self) -> None:
        canvas = self.canv
        canvas.setFillColor(self.bar)
        canvas.rect(0, 0, self.BAR_PT, self.THICK_PT, stroke=0, fill=1)
        canvas.setStrokeColor(self.line)
        canvas.setLineWidth(0.6)
        canvas.line(self.BAR_PT + 3, self.THICK_PT / 2, self.width - self.THICK_PT - 3, self.THICK_PT / 2)
        canvas.setFillColor(self.node)
        canvas.rect(self.width - self.THICK_PT, 0, self.THICK_PT, self.THICK_PT, stroke=0, fill=1)


class Chips(Flowable):
    """«Таблетки» навыков: заполняют строку слева направо и переносятся, как текст.

    shape: round — скруглённые углы, cut — два срезанных угла (как у HUD-элементов), square — прямые."""

    CUT_PT = 3.2               # размер срезанного угла

    def __init__(self, rows: list[list[str]], font: str, size: float, text_color, fill, outline=None,
                 space_after: float = 0.0, pad_x: float = 5.0, pad_y: float = 2.6, gap: float = 4.0,
                 line_gap: float = 4.5, radius: float = 1.5, space_before: float = 0.0, shape: str = "round"):
        super().__init__()
        self.rows, self.font, self.size = rows, font, size
        self.text_color, self.fill, self.outline = text_color, fill, outline
        self.pad_x, self.gap, self.line_gap, self.radius = pad_x, gap, line_gap, radius
        self.spaceBefore, self.spaceAfter = space_before, space_after
        self.shape = shape
        ascent, descent = getAscentDescent(font, size)
        self.baseline = pad_y - descent
        self.chip_h = 2 * pad_y + ascent - descent
        self.lines: list[list[tuple[float, float, str]]] = []

    def wrap(self, avail_width: float, avail_height: float) -> tuple[float, float]:
        self.lines = []
        self.width = avail_width
        for row in self.rows:
            line, x = [], 0.0
            for label in row:
                w = stringWidth(label, self.font, self.size) + 2 * self.pad_x
                if line and x + w > avail_width:
                    self.lines.append(line)
                    line, x = [], 0.0
                line.append((x, w, label))
                x += w + self.gap
            self.lines.append(line)
        self.height = len(self.lines) * self.chip_h + (len(self.lines) - 1) * self.line_gap
        return self.width, self.height

    def _box(self, x: float, y: float, w: float, h: float) -> None:
        """Коробочка одной «таблетки»."""
        canvas, stroke = self.canv, self.outline is not None
        if self.shape == "cut":
            c = self.CUT_PT
            path = canvas.beginPath()
            path.moveTo(x + c, y)
            path.lineTo(x + w, y)
            path.lineTo(x + w, y + h - c)
            path.lineTo(x + w - c, y + h)
            path.lineTo(x, y + h)
            path.lineTo(x, y + c)
            path.close()
            canvas.drawPath(path, stroke=stroke, fill=1)
        elif self.shape == "square":
            canvas.rect(x, y, w, h, stroke=stroke, fill=1)
        else:
            canvas.roundRect(x, y, w, h, self.radius, stroke=stroke, fill=1)

    def draw(self) -> None:
        canvas, y = self.canv, self.height - self.chip_h
        for line in self.lines:
            canvas.setFillColor(self.fill)
            if self.outline is not None:
                canvas.setStrokeColor(self.outline)
                canvas.setLineWidth(0.5)
            for x, w, _ in line:
                self._box(x, y, w, self.chip_h)
            canvas.setFillColor(self.text_color)
            canvas.setFont(self.font, self.size)
            for x, _, label in line:
                canvas.drawString(x + self.pad_x, y + self.baseline, label)
            y -= self.chip_h + self.line_gap


class Photo(Flowable):
    """Фотография в рамке заданного размера; по желанию — с уголками-«прицелом» вокруг.

    path=None — пустая рамка того же размера: оставленное под фото место, пока файла нет."""

    ARM_PT = 9.0
    PAD_PT = PHOTO_BRACKET_PT

    def __init__(self, path: str | None, width: float, height: float, radius: float = 0.0, corners=None,
                 pad: float | None = None):
        super().__init__()
        self.path, self.radius, self.corners = path, radius, corners
        # отступ под уголки; пустая рамка берёт тот же отступ, чтобы фото вставилось без сдвига макета
        self.pad = (self.PAD_PT if corners is not None else 0.0) if pad is None else pad
        self.image = (width, height)
        self.width, self.height = width + 2 * self.pad, height + 2 * self.pad

    def wrap(self, avail_width: float, avail_height: float) -> tuple[float, float]:
        return self.width, self.height

    def draw(self) -> None:
        canvas, (w, h), pad = self.canv, self.image, self.pad
        if self.path:
            if self.radius > 0:
                frame = canvas.beginPath()
                frame.roundRect(pad, pad, w, h, self.radius)
                canvas.saveState()
                canvas.clipPath(frame, stroke=0, fill=0)
            canvas.drawImage(self.path, pad, pad, w, h, mask="auto")
            if self.radius > 0:
                canvas.restoreState()
        if self.corners is None:
            return
        canvas.setStrokeColor(self.corners)
        canvas.setLineWidth(1.1)
        for x, dx in ((0, 1), (self.width, -1)):
            for y, dy in ((0, 1), (self.height, -1)):
                canvas.line(x, y, x + dx * self.ARM_PT, y)
                canvas.line(x, y, x, y + dy * self.ARM_PT)


# ── Markdown → flowables ────────────────────────────────────────────────────


def _matching(tokens: list[Token], i: int) -> int:
    """Индекс закрывающего токена для открывающего tokens[i]."""
    close_type = tokens[i].type.replace("_open", "_close")
    depth = 0
    for j in range(i + 1, len(tokens)):
        if tokens[j].type == tokens[i].type:
            depth += 1
        elif tokens[j].type == close_type:
            if depth == 0:
                return j
            depth -= 1
    raise ValueError(f"нет закрывающего токена для {tokens[i].type}")


def _split_meta(text: str) -> tuple[str, str | None]:
    """«Заголовок | дата» → («Заголовок», «дата»); разделитель — последняя вертикальная черта."""
    left, sep, right = text.rpartition("|")
    if not sep or not right.strip():
        return text, None
    return left.rstrip(), right.strip()


def _inline(text: str) -> Token:
    """Строка с разметкой markdown → inline-токен."""
    return MD.parseInline(text)[0]


class Renderer:
    """Токены markdown → flowables ReportLab для одного уровня плотности."""

    def __init__(self, st: Styles, cfg: Config):
        self.st, self.cfg = st, cfg
        self.source = None            # файл, который верстается сейчас — для сообщений
        self.missing: dict[str, set[str]] = {}   # символ без глифа в шрифте → файлы, где он встретился
        self.notes: list[str] = []
        self.index = 0                # счётчик разделов — номера перед заголовками

    def warnings(self) -> list[str]:
        if not self.missing:
            return self.notes
        chars = ", ".join(f"«{ch}» U+{ord(ch):04X}" for ch in sorted(self.missing))
        files = ", ".join(sorted({name for names in self.missing.values() for name in names}))
        return self.notes + [f"Символы, которых нет в шрифте (в PDF они не появятся): {chars} — файлы: {files}"]

    # Шапка: имя, должность, контакты; фото — справа.

    def header(self, profile: Profile, photo: Photo | None) -> list[Flowable]:
        self.source = profile.source
        st = self.st
        if self.cfg.style.uppercase_headings:
            flow: list[Flowable] = [Paragraph(escape(plain(profile.name).upper()), st.name)]
        else:
            flow = [Paragraph(self.inline(profile.name), st.name)]
        i = 0
        while i < len(profile.tokens):
            is_paragraph = profile.tokens[i].type == "paragraph_open"
            if is_paragraph and i == 0:          # первый абзац — должность
                marker = self.cfg.style.tagline_prefix.strip()
                head = f'<font color="{st.muted_color}">{escape(marker)}</font>\u00a0' if marker else ""
                flow.append(Paragraph(head + self.inline(profile.tokens[1]), st.tagline))
                i += 3
                continue
            more, i = self.blocks(profile.tokens, i, style=st.meta if is_paragraph else None)
            flow += more
        gap = Spacer(1, 2 + 1.5 * st.spacing)
        rule = [Divider(**st.divider)] if self.cfg.style.header_rule else []   # рамка шапки, как у разделов
        if photo is None:
            return rule + flow + [gap]
        table = Table([[flow, photo]], colWidths=[st.width - photo.width - PHOTO_GAP_PT, photo.width],
                      hAlign="LEFT")
        table.setStyle(TableStyle(_cell_font(st.meta) + [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        return rule + [table, gap]

    def section(self, section: Section) -> list[Flowable]:
        self.source = section.source
        out: list[Flowable] = self._heading(section.title, 1)
        i, after_entry = 0, False
        while i < len(section.tokens):
            token = section.tokens[i]
            # абзац сразу после `##` — подпись к записи (стек, специальность) — набирается приглушённым
            style = self.st.entry_sub if after_entry and token.type == "paragraph_open" else None
            more, i = self.blocks(section.tokens, i, style=style)
            out += more
            after_entry = token.type == "heading_open" and token.tag == "h2"
        return out

    def blocks(self, tokens: list[Token], i: int, depth: int = 0,
               style: ParagraphStyle | None = None) -> tuple[list[Flowable], int]:
        """Один блок markdown, начинающийся в tokens[i] → (flowables, индекс следующего блока)."""
        token = tokens[i]
        if token.type == "heading_open":
            return self._heading(tokens[i + 1], int(token.tag[1])), i + 3
        if token.type == "paragraph_open":
            style = style or self.st.indents[min(depth, MAX_DEPTH)]
            return [Paragraph(self.inline(tokens[i + 1]), style)], i + 3
        if token.type in ("bullet_list_open", "ordered_list_open"):
            return self._list(tokens, i, depth)
        if token.type in ("fence", "code_block"):
            return self._code(token), i + 1
        if token.type == "hr":
            return [HRFlowable(width="100%", thickness=0.6, color=tint(self.cfg.palette.accent, 0.4),
                               spaceBefore=1.5, spaceAfter=1.5, hAlign="LEFT")], i + 1
        if token.type == "blockquote_open":
            end, out, j = _matching(tokens, i), [], i + 1
            while j < end:
                more, j = self.blocks(tokens, j, depth, self.st.quote)
                out += more
            return out, end + 1
        if token.type == "html_block":
            text = token.content.strip()
            return ([] if text.startswith("<!--") else [Paragraph(escape(text), self.st.body)]), i + 1
        return [], i + 1

    def _heading(self, inline: Token, level: int) -> list[Flowable]:
        st = self.st
        if level == 1:                        # название раздела
            markup = escape(plain(inline).upper()) if self.cfg.style.uppercase_headings else self.inline(inline)
            if self.cfg.style.section_index:
                self.index += 1
                markup = f'<font color="{st.muted_color}">{self.index:02d}</font>\u00a0\u00a0\u00a0{markup}'
            return [Paragraph(markup, st.section), Divider(**st.divider)]
        if level > 2:                         # подзаголовок внутри записи
            return [Paragraph(self.inline(inline), st.subheading)]

        title, meta = _split_meta(inline.content)
        if meta is not None and self.cfg.style.bracket_dates:
            meta = f"[{meta}]"                # даты как элемент кода: [11.2023 — н. в.]
        heading = Paragraph(self.inline(_inline(title)), st.entry)
        if meta is None:
            return [heading]
        # «Компания — должность | даты»: даты прижимаются вправо к той же строке
        meta_inline = _inline(meta)
        text_width = stringWidth(plain(meta_inline), MONO, st.entry_meta.fontSize)
        meta_width = min(text_width + _META_PADDING_PT + 2, st.width * 0.45)
        table = Table([[heading, Paragraph(self.inline(meta_inline), st.entry_meta)]],
                      colWidths=[st.width - meta_width, meta_width], hAlign="LEFT")
        table.setStyle(TableStyle(_cell_font(st.entry) + [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (0, 0), 0), ("RIGHTPADDING", (0, 0), (0, 0), 0),
            ("LEFTPADDING", (1, 0), (1, 0), _META_PADDING_PT), ("RIGHTPADDING", (1, 0), (1, 0), 0),
            ("TOPPADDING", (0, 0), (-1, -1), st.entry.spaceBefore),
            ("BOTTOMPADDING", (0, 0), (-1, -1), st.entry.spaceAfter),
        ]))
        return [table]

    def _list(self, tokens: list[Token], i: int, depth: int) -> tuple[list[Flowable], int]:
        ordered = tokens[i].type == "ordered_list_open"
        end = _matching(tokens, i)
        loose = any(t.type == "paragraph_open" and not t.hidden for t in tokens[i:end])
        number = int((tokens[i].attrs or {}).get("start", 1))
        out: list[Flowable] = []
        i += 1
        while i < end:
            stop = _matching(tokens, i)          # list_item_close
            item = tokens[i + 1:stop]
            if ordered:
                marker = f"{number}."
                number += 1
            else:
                marker = self.cfg.style.bullet if depth == 0 else _NESTED_MARKERS[min(depth, len(_NESTED_MARKERS)) - 1]
            first = 3 if item and item[0].type == "paragraph_open" else 0
            out.append(self._bullet(marker, self.inline(item[1]) if first else "", depth, loose))
            j = first
            while j < len(item):                 # вложенные списки и продолжение пункта
                more, j = self.blocks(item, j, depth + 1)
                out += more
            i = stop + 1
        return out, end + 1

    def _bullet(self, marker: str, text: str, depth: int, loose: bool) -> Paragraph:
        """Пункт списка: акцентный моноширинный маркер, висячий отступ выравнивает переносы строк."""
        st = self.st
        self._check_glyphs(marker, MONO)
        width = stringWidth(marker, MONO, st.body.fontSize)
        gap = 2 * stringWidth("\u00a0", FAMILY, st.body.fontSize)
        style = ParagraphStyle("bullet", parent=st.body, leftIndent=INDENT_PT * depth + 1.5 + width + gap,
                               firstLineIndent=-(width + gap),
                               spaceAfter=(2.5 if loose else 1.2) * st.spacing)
        head = f'<font name="{MONO}" color="{st.marker_color}">{marker}</font>\u00a0\u00a0'
        return Paragraph(head + text, style)

    def _code(self, token: Token) -> list[Flowable]:
        if token.type == "fence" and token.info.split(" ")[0] == "chips":
            rows = [[part.strip() for part in _CHIP_SPLIT.split(line) if part.strip()]
                    for line in token.content.splitlines()]
            rows = [row for row in rows if row]
            for row in rows:
                for label in row:
                    self._check_glyphs(label, MONO)
            return [Chips(rows, **self.st.chips)] if rows else []
        self._check_glyphs(token.content, MONO)
        lines = token.content.rstrip("\n").split("\n")
        return [Paragraph("<br/>".join(escape(line) for line in lines), self.st.code)]

    # Строчная разметка.

    def inline(self, token: Token) -> str:
        """Inline-токен markdown (с children) → разметка ReportLab Paragraph."""
        out: list[str] = []
        bold = italic = False
        links = 0
        for t in token.children or []:
            if t.type == "text":
                self._check_glyphs(t.content, self._font(bold, italic))
                out.append(escape(t.content))
            elif t.type == "code_inline":
                self._check_glyphs(t.content, MONO)
                out.append(f'<font name="{MONO}">{escape(t.content)}</font>')
            elif t.type == "softbreak":
                out.append(" ")
            elif t.type == "hardbreak":
                out.append("<br/>")
            elif t.type == "strong_open":
                bold = True
                out.append("<b>")
            elif t.type == "strong_close":
                bold = False
                out.append("</b>")
            elif t.type == "em_open":
                italic = True
                out.append("<i>")
            elif t.type == "em_close":
                italic = False
                out.append("</i>")
            elif t.type == "link_open":
                href = (t.attrs or {}).get("href")
                if href:
                    links += 1
                    out.append(f'<a href="{escape(href, {chr(34): "&quot;"})}" color="{self.st.link_color}">')
            elif t.type == "link_close" and links:
                links -= 1
                out.append("</a>")
            elif t.type == "image":
                self.notes.append(f"В {self._file()} картинка внутри текста не поддерживается — "
                                  f"вставлен только её текст «{t.content}»")
                out.append(escape(t.content))
            elif t.type == "html_inline":
                out.append(escape(t.content))
            elif t.type == "s_open":
                out.append("<strike>")
            elif t.type == "s_close":
                out.append("</strike>")
        return "".join(out)

    def _font(self, bold: bool, italic: bool) -> str:
        return BOLD_ITALIC if bold and italic else BOLD if bold else ITALIC if italic else FAMILY

    def _check_glyphs(self, text: str, font_name: str) -> None:
        cmap = getFont(font_name).face.charToGlyph
        for ch in set(text):
            if not ch.isspace() and ord(ch) not in cmap:
                self.missing.setdefault(ch, set()).add(self._file())

    def _file(self) -> str:
        return self.source.name if self.source else "резюме"


# ── Сборка PDF ──────────────────────────────────────────────────────────────


class _ResumeDoc(BaseDocTemplate):
    """BaseDocTemplate, который помнит свободное место внизу каждой страницы."""

    def __init__(self, target, cfg: Config, title: str, author: str, subject: str):
        margin = cfg.margin_mm * mm
        frame = Frame(margin, margin, cfg.width_pt, cfg.height_pt, id="page",
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        # initialFontName — чтобы ReportLab не объявлял в преамбуле страницы невстроенный Helvetica
        super().__init__(target, pagesize=A4, leftMargin=margin, rightMargin=margin, topMargin=margin,
                         bottomMargin=margin, title=title, author=author, subject=subject, creator=CREATOR,
                         initialFontName=FAMILY, initialFontSize=BODY_PT)
        self.addPageTemplates([PageTemplate(id="page", frames=[frame])])
        self.free_pt: list[float] = []

    def afterPage(self) -> None:
        self.free_pt.append(self.frame._y - self.frame._y1)


def build_resume(profile: Profile, sections: list[Section], cfg: Config, photo: str | None = None) -> BuildResult:
    """Собирает PDF, перебирая уровни плотности, пока резюме не влезет в одну страницу.

    photo — путь к подготовленному JPEG или None. Если не помещается даже на самом плотном
    уровне, возвращается он: PDF всё равно готов, а result.ok будет False.
    """
    result = None
    for level in cfg.levels():
        result = _attempt(profile, sections, cfg, level, photo)
        if result.ok:
            return result
    return result


def _photo_flow(cfg: Config, photo: str | None) -> Photo | None:
    """Фото в шапке; без файла — пустое место того же размера, если оно оставлено в настройках."""
    size = (cfg.photo.width_mm * mm, cfg.photo.height_mm * mm)
    framed = cfg.style.photo_corners            # уголки вокруг фото — их отступ входит в размер рамки
    if photo:
        return Photo(photo, *size, cfg.photo.corner_mm * mm, cfg.palette.accent if framed else None)
    if cfg.photo.reserve:
        shown = framed and cfg.photo.placeholder
        return Photo(None, *size, 0.0, cfg.palette.accent if shown else None, pad=Photo.PAD_PT if framed else 0.0)
    return None


def _attempt(profile: Profile, sections: list[Section], cfg: Config, level: Level, photo: str | None) -> BuildResult:
    st = make_styles(level, cfg)
    renderer = Renderer(st, cfg)
    photo_flow = _photo_flow(cfg, photo)

    story = renderer.header(profile, photo_flow)
    for section in sections:
        story += renderer.section(section)

    name = plain(profile.name)
    tagline = plain(profile.tagline) if profile.tagline else ""
    buf = io.BytesIO()
    doc = _ResumeDoc(buf, cfg, title=f"{name} — {'CV' if cfg.lang else 'резюме'}", author=name,
                     subject=tagline or "Резюме")
    try:
        doc.build(story)
    except LayoutError as e:
        raise BuildError(f"Не удалось сверстать резюме (какой-то блок больше страницы): {e}") from None

    used = [cfg.height_pt - free for free in doc.free_pt]
    pages = len(used)
    return BuildResult(
        data=buf.getvalue(),
        pages=pages,
        level=level,
        fill=used[0] / cfg.height_pt,
        overflow_pt=max(0.0, sum(used) - cfg.height_pt),
        notes=renderer.warnings(),
    )
