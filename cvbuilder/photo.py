"""Поиск и подготовка фотографии: поворот по EXIF, кадрирование под рамку, сжатие."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import ASSETS_DIR, PhotoSettings

STEM = "photo"
EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")
PRINT_DPI = 350   # разрешения, которого хватает для печати; больше — только лишний вес файла


class PhotoError(Exception):
    """Фото не найдено или не читается."""


def find_photo(settings: PhotoSettings, root: Path) -> Path | None:
    """Явно указанный файл или assets/photo.<расширение>; None — фото нет."""
    if settings.file is not None:
        if not settings.file.is_file():
            raise PhotoError(f"Фото не найдено: {settings.file}")
        return settings.file
    for ext in EXTENSIONS:
        candidate = root / ASSETS_DIR / f"{STEM}{ext}"
        if candidate.is_file():
            return candidate
    return None


def crop_box(width: int, height: int, ratio: float, anchor: str = "top") -> tuple[int, int, int, int]:
    """Кадр с пропорцией ratio (ширина/высота) внутри изображения: (left, top, right, bottom)."""
    if width / height > ratio:              # изображение шире рамки — срезаем по бокам
        cropped = round(height * ratio)
        left = (width - cropped) // 2
        return left, 0, left + cropped, height
    cropped = round(width / ratio)          # изображение выше рамки — срезаем сверху или снизу
    top = {"top": 0, "center": (height - cropped) // 2, "bottom": height - cropped}[anchor]
    return 0, top, width, top + cropped


def prepare(src: Path, settings: PhotoSettings) -> str:
    """Готовит фото к печати и возвращает путь к временному JPEG (удалить после сборки)."""
    try:
        image = ImageOps.exif_transpose(Image.open(src))
    except (UnidentifiedImageError, OSError, ValueError):
        raise PhotoError(f"Файл {src} не читается как изображение (нужен JPG, PNG или WebP)") from None
    image = _on_white(image)
    box = crop_box(image.width, image.height, settings.width_mm / settings.height_mm, settings.crop)
    image = image.crop(box)
    # Для печати хватает PRINT_DPI; маленькое фото не растягиваем — крупнее оно от этого не станет
    limit_w = settings.width_mm / 25.4 * PRINT_DPI
    limit_h = settings.height_mm / 25.4 * PRINT_DPI
    scale = min(1.0, limit_w / image.width, limit_h / image.height)
    if scale < 1.0:
        image = image.resize((round(image.width * scale), round(image.height * scale)), Image.LANCZOS)

    fd, path = tempfile.mkstemp(prefix="cv_photo_", suffix=".jpg")
    os.close(fd)
    image.save(path, "JPEG", quality=88, optimize=True)
    return path


def _on_white(image: Image.Image) -> Image.Image:
    """Приводит изображение к RGB, подложив белый фон под прозрачность."""
    if image.mode == "RGB":
        return image
    has_alpha = image.mode in ("RGBA", "LA", "PA") or (image.mode == "P" and "transparency" in image.info)
    if not has_alpha:
        return image.convert("RGB")
    rgba = image.convert("RGBA")
    white = Image.new("RGB", rgba.size, "white")
    white.paste(rgba, mask=rgba.getchannel("A"))
    return white
