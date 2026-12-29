"""Confirm a labelled PDF reading against a second decoder and visible ink.

Run page inspection only in the isolated native parser. Source bytes stay
immutable. Temporary changes affect an in-memory display list only.
"""

from __future__ import annotations

import ctypes
import hashlib
import math
import re
from collections import defaultdict


def _glyphs(text, field, view, textpage, scale):
    from pypdfium2 import raw as pdf

    from .sources import TITLE_FIELDS, subject

    bitmap = view.render(scale=scale, draw_annots=True)
    try:
        mapping = bitmap.get_posconv(view)
        original = bitmap.to_pil().convert("RGB")
        objects = {}
        boxes = defaultdict(list)
        location = []
        start = 0
        for line in text.splitlines(keepends=True):
            offset, start = start, start + len(line)
            parts = re.split(r"[:=]", line, maxsplit=1)
            if len(parts) != 2:
                continue
            name = parts[0].strip().casefold()
            selected = name == field.strip().casefold()
            if not selected and name not in TITLE_FIELDS and not subject(name):
                continue
            for index, char in enumerate(line, offset):
                if char.isspace():
                    continue
                if pdf.FPDFText_GetUnicode(textpage, index) != ord(char):
                    raise ValueError("ambiguous glyph index")
                obj = textpage.get_textobj(index)
                if obj is None or pdf.FPDFTextObj_GetTextRenderMode(obj) not in (0, 1, 2):
                    raise ValueError("unsupported or invisible text mode")
                address = ctypes.cast(obj.raw, ctypes.c_void_p).value
                objects[address] = obj
                x, y, x2, y2 = textpage.get_charbox(index)
                if not all(math.isfinite(v) for v in (x, y, x2, y2)):
                    raise ValueError("non-finite glyph")
                a, b = mapping.to_bitmap(x, y)
                c, d = mapping.to_bitmap(x2, y2)
                left, top, right, bottom = min(a, c), min(b, d), max(a, c), max(b, d)
                if not (0 <= left < right <= bitmap.width and 0 <= top < bottom <= bitmap.height):
                    raise ValueError("cropped or unresolved glyph")
                boxes[address].append((left, top, right, bottom))
                if selected:
                    location.append((x, y, x2, y2))
                if len(objects) > 64 or len(boxes[address]) > 1024:
                    raise ValueError("excessive evidence marks")
        if not location or sum(map(len, boxes.values())) > 1024:
            raise ValueError("unbounded or absent measurement")
        return original, objects, boxes, location
    finally:
        bitmap.close()


def _visible(view, textpage, text, field):
    from PIL import ImageChops
    from pypdfium2 import raw as pdf

    width, height = view.get_size()
    if not (0 < width <= 100000 and 0 < height <= 100000):
        raise ValueError("invalid PDF size")
    scale = min(2.5, 1800 / max(width, height), math.sqrt(2_400_000 / (width * height)))
    seen, objects, boxes, location = _glyphs(text, field, view, textpage, scale)
    # Removing one text object at a time keeps the backgrounds, other
    # annotations and opaque masks in the comparison. The entire string
    # changing is insufficient. Each material glyph must affect its own box.
    for address, obj in objects.items():
        if not pdf.FPDFPageObj_SetIsActive(obj, 0):
            raise ValueError("cannot isolate the text")
        try:
            bitmap = view.render(scale=scale, draw_annots=True)
            try:
                alternative = bitmap.to_pil().convert("RGB")
            finally:
                bitmap.close()
            for rect in boxes[address]:
                difference = ImageChops.difference(seen.crop(rect), alternative.crop(rect))
                if max(pair[1] for pair in difference.getextrema()) < 12:
                    raise ValueError("insufficient visible evidence")
        finally:
            if not pdf.FPDFPageObj_SetIsActive(obj, 1):
                raise ValueError("incomplete display comparison")
    return [
        round(op(z), 2) for op, z in zip((min, min, max, max), zip(*location, strict=True), strict=True)
    ]


def inspect_page(raw: bytes, page: int, field: str) -> dict:
    """Isolated parser entry. No candidate measurement or matching ID is supplied."""
    import pypdfium2 as pdfium

    from .sources import labelled, pdf_page

    try:
        text, count = pdf_page(raw, page)
        if len(text) > 150000:
            raise ValueError("oversized page")
        primary = labelled(text, field)
        with pdfium.PdfDocument(raw) as document:
            if len(document) != count:
                raise ValueError("inconsistent page tree")
            view = document[page - 1]
            try:
                content = view.get_textpage()
                try:
                    n = content.count_chars()
                    if not 0 < n <= 150000:
                        raise ValueError("unreadable or oversized text layer")
                    other = content.get_text_range(errors="strict")
                    visible = content.get_text_bounded(errors="strict")
                    if len(other) != n or any(
                        labelled(s, field)[1:] != primary[1:] for s in (other, visible)
                    ):
                        raise ValueError("independent PDF readings disagree")
                    bounds = _visible(view, content, other, field)
                finally:
                    content.close()
            finally:
                view.close()
        return {"reading": [*primary, bounds]}
    except (ValueError, OverflowError, IndexError):
        return {"reading": None}


async def corroborate(raw, path, page, field, cache, seconds):
    """Cache only this audit's exact bytes, page and field. Recheck IDs on every use."""
    from ..parsers import isolated

    if not 1 <= page <= 10000 or not 0 < len(field.strip()) <= 256:
        raise ValueError("invalid PDF locator")
    key = ("visible", hashlib.sha256(raw).digest(), page, field)
    if cache is not None and key in cache:
        entry = cache[key]
    else:
        if seconds <= 0:
            raise ValueError("no time for PDF corroboration")
        try:
            reply = await isolated(
                "visible", path, raw, {"page": page, "field": field}, seconds=min(12, seconds)
            )
            entry = reply["reading"]
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise ValueError("PDF visibility check unavailable") from exc
        if cache is not None and len(cache) < 16:
            cache[key] = entry
    if not entry:
        raise ValueError("unable to confirm visible measurement and authority on the same PDF page")
    return entry
