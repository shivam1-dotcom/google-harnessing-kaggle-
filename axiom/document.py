"""Opt-in page reading and rasterization. Crop fractions are measured from top left."""

from __future__ import annotations

import io
import math

from .checks.sources import MAX_BYTES


def page_crop(data: bytes, page: int, box: list[float] | None = None, pixels: int = 1400) -> bytes:
    import pypdfium2 as pdfium

    if not data or len(data) > MAX_BYTES or type(page) is not int or not 1 <= page <= 10000:
        raise ValueError("PDF page out of bounds")
    x, y, x2, y2 = box or [0, 0, 1, 1]
    if not (0 <= x < x2 <= 1 and 0 <= y < y2 <= 1 and 128 <= pixels <= 1800):
        raise ValueError("use fractional crop [left,top,right,bottom]")
    with pdfium.PdfDocument(data) as pdf:
        if page > len(pdf):
            raise ValueError("page unavailable")
        view = pdf[page - 1]
        try:
            w, h = view.get_size()
            if not 0 < w <= 100000 or not 0 < h <= 100000 or not math.isfinite(w + h):
                raise ValueError("invalid page")
            scale = min(5, pixels / max((x2 - x) * w, (y2 - y) * h))
            image = view.render(scale=scale, crop=(x * w, (1 - y2) * h, (1 - x2) * w, y * h))
            try:
                png = io.BytesIO()
                image.to_pil().save(png, format="PNG")
                return png.getvalue()
            finally:
                image.close()
        finally:
            view.close()
