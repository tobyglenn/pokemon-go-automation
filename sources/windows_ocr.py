"""Local Windows.Media.Ocr, shared by the inventory and battle readers.

Screenshots remain in memory. The same worker thread owns the WinRT engine
across successive reads, including calls from an existing asyncio event loop.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path

from PIL import Image


@dataclass(frozen=True)
class Line:
    text: str
    x: int
    y: int
    width: int
    height: int


_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="windows-ocr")


@lru_cache(maxsize=1)
def _engine():
    from winrt.runtime import ApartmentType, init_apartment

    init_apartment(ApartmentType.MULTI_THREADED)
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine

    engine = OcrEngine.try_create_from_language(Language("en-US"))
    if engine is None:
        raise RuntimeError("Install English (United States) OCR in Windows language settings.")
    return engine


def _boxes(lines, sx: float, sy: float) -> list[Line]:
    """Return pixel boxes in original coordinates, keeping separated columns apart."""
    result = []
    for line in lines:
        words = []
        right = 0.0
        for word in line.words:
            rect = word.bounding_rect
            if rect.width <= 0 or rect.height <= 0 or not word.text.strip():
                continue
            if words and rect.x - right > 1.5 * max(rect.height, bottom - top):
                result.append(_line(words, left, top, right, bottom, sx, sy))
                words = []
            if not words:
                left, top = rect.x, rect.y
                right, bottom = rect.x + rect.width, rect.y + rect.height
            else:
                left, top = min(left, rect.x), min(top, rect.y)
                right, bottom = max(right, rect.x + rect.width), max(bottom, rect.y + rect.height)
            words.append(word.text)
        if words:
            result.append(_line(words, left, top, right, bottom, sx, sy))
    return result


def _line(words, left, top, right, bottom, sx, sy):
    x, y = round(left * sx), round(top * sy)
    return Line(" ".join(words), x, y, max(1, round(right * sx) - x), max(1, round(bottom * sy) - y))


async def _read(image: Image.Image, timeout: float) -> list[Line]:
    engine = _engine()
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    gray = image.convert("L")
    limit = OcrEngine.max_image_dimension
    if max(gray.size) > limit:
        gray.thumbnail((limit, limit), Image.Resampling.LANCZOS)
    writer = DataWriter()
    try:
        writer.write_bytes(gray.tobytes())
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(), BitmapPixelFormat.GRAY8, gray.width, gray.height
        )
    finally:
        writer.close()
    try:
        result = await asyncio.wait_for(engine.recognize_async(bitmap), timeout)
        return _boxes(result.lines, image.width / gray.width, image.height / gray.height)
    finally:
        bitmap.close()


def recognize(image: Image.Image, timeout: float = 30.0) -> list[Line]:
    if image.width == 0 or image.height == 0:
        return []
    task = _worker.submit(lambda: asyncio.run(_read(image, timeout)))
    try:
        return task.result(timeout=timeout)
    except TimeoutError as exc:
        task.cancel()
        raise RuntimeError("Windows OCR timed out") from exc
    except ImportError as exc:
        raise RuntimeError("Windows OCR bindings missing. Install windows/ocr-requirements.txt.") from exc
    except OSError as exc:
        raise RuntimeError(f"Windows OCR failed: {exc}") from exc


def smoke_test() -> None:
    """Read a real synthetic menu twice, checking both adapters on a packaged host."""
    from PIL import ImageDraw, ImageFont
    from . import gbl_vision, vision_ocr

    image = Image.new("RGB", (900, 300), "white")
    font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / "arial.ttf"), 62)
    ImageDraw.Draw(image).text((180, 100), "BATTLE", fill="black", font=font)
    inventory = vision_ocr.ocr(image)
    battle = gbl_vision.recognize(image, crop=(100, 60, 800, 250))
    if not any(b.text.upper() == "BATTLE" and b.x > 150 and b.y > 90 for b in inventory):
        raise RuntimeError(f"Unexpected Windows inventory OCR result: {inventory}")
    if not any(b.text.upper() == "BATTLE" and b.x > 150 and b.y > 90 for b in battle):
        raise RuntimeError(f"Unexpected Windows battle OCR result: {battle}")
    print("Windows OCR read the synthetic menu through both adapters.")
