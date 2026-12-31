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


def _glyphs(text, field, view, textpage, scale, records=None):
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
            if records is not None:
                if offset not in records:
                    continue
                selected = True
            else:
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


def _visible(view, textpage, text, field, records=None):
    from PIL import ImageChops
    from pypdfium2 import raw as pdf

    width, height = view.get_size()
    if not (0 < width <= 100000 and 0 < height <= 100000):
        raise ValueError("invalid PDF size")
    scale = min(2.5, 1800 / max(width, height), math.sqrt(2_400_000 / (width * height)))
    seen, objects, boxes, location = _glyphs(text, field, view, textpage, scale, records)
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
                # The display list can no longer be trusted for another field.
                raise RuntimeError("incomplete display comparison")
    return [
        round(op(z), 2) for op, z in zip((min, min, max, max), zip(*location, strict=True), strict=True)
    ]


def _records(text, subject):
    """Return the heading and complete matching records in extraction order."""
    token = re.compile(r"(?<![\w./-])" + re.escape(subject) + r"(?![\w/-]|\.\w)")
    rows = {}
    position = 0
    for line in text.splitlines(keepends=True):
        if (not rows and line.strip()) or token.search(line):
            rows[position] = tuple(line.split())
        position += len(line)
    if not 2 <= len(rows) <= 17:
        raise ValueError("ambiguous PDF rows")
    return rows


def inspect_rows(raw: bytes, page: int, subject: str) -> dict:
    """The header and every occurrence of the ID must agree, including order."""
    import pypdfium2 as pdfium

    from .sources import pdf_page

    if not subject or len(subject) > 128:
        raise ValueError("invalid subject")
    text, pages = pdf_page(raw, page)
    if len(text) > 150000:
        raise ValueError("page exceeds inspection budget")
    expected = list(_records(text, subject).values())
    with pdfium.PdfDocument(raw) as document:
        if len(document) != pages:
            raise ValueError("inconsistent page tree")
        view = document[page - 1]
        try:
            content = view.get_textpage()
            try:
                n = content.count_chars()
                if not 0 < n <= 150000:
                    raise ValueError("unreadable or oversized text layer")
                other = content.get_text_range(errors="strict")
                shown = content.get_text_bounded(errors="strict")
                rows = _records(other, subject)
                if (
                    len(other) != n
                    or list(rows.values()) != expected
                    or list(_records(shown, subject).values()) != expected
                ):
                    raise ValueError("different selected records")
                _visible(view, content, other, None, rows)
            finally:
                content.close()
        finally:
            view.close()
    return {"visible": True, "count": len(expected) - 1}


def _matching_lines(text, phrase):
    rows = {}
    offset = 0
    for line in text.splitlines(keepends=True):
        if phrase.casefold() in line.casefold():
            rows[offset] = tuple(line.split())
            if len(rows) > 16:
                raise ValueError("too many occurrences to corroborate")
        offset += len(line)
    return rows


def inspect_phrases(raw: bytes, page: int, phrases: list[str]) -> dict:
    """Confirm whole matching lines, including digits, symbols and units.

    Run only inside the isolated parser. Extraction by itself is insufficient
    for white, clipped, invisible or partially overpainted type.
    """
    import pypdfium2 as pdfium

    from .sources import pdf_page

    if not 0 < len(phrases) <= 64 or any(
        not isinstance(p, str) or not p.strip() or len(p) > 512 for p in phrases
    ):
        raise ValueError("invalid printed phrases")
    text, count = pdf_page(raw, page)
    if len(text) > 150000:
        raise ValueError("page exceeds inspection budget")
    verified = []
    groups = {}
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
                bounded = content.get_text_bounded(errors="strict")
                if len(other) != n or len(bounded) > 150000:
                    raise ValueError("ambiguous character indexing")
                for phrase in phrases:
                    try:
                        rows = _matching_lines(other, phrase)
                        expected = list(_matching_lines(text, phrase).values())
                        if (
                            not expected
                            or list(rows.values()) != expected
                            or (list(_matching_lines(bounded, phrase).values()) != expected)
                        ):
                            verified.append(False)
                            continue
                        # Multiple obligations on the same lines reuse the
                        # same rendered ink test, never an adjacent line's.
                        key = tuple(rows)
                        if key not in groups:
                            groups[key] = False
                            _visible(view, content, other, None, rows)
                            groups[key] = True
                        verified.append(groups[key])
                    except ValueError:
                        verified.append(False)
            finally:
                content.close()
        finally:
            view.close()
    return {"verified": verified, "digest": hashlib.sha256(raw).hexdigest(), "page": page}


def inspect_page(raw: bytes, page: int, field: str, also=()) -> dict:
    """Isolated parser entry. No candidate measurement or matching ID is supplied."""
    import pypdfium2 as pdfium

    from .sources import labelled, pdf_page

    names = (field, *also)
    if (
        len(names) > 8
        or len(set(names)) != len(names)
        or any(not isinstance(name, str) or not 0 < len(name) <= 256 for name in names)
    ):
        raise ValueError("invalid field group")
    readings = dict.fromkeys(names)
    try:
        text, count = pdf_page(raw, page)
        if len(text) > 150000:
            raise ValueError("oversized page")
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
                    if len(other) != n:
                        raise ValueError("ambiguous indices in text layer")
                    for name in names:
                        try:
                            primary = labelled(text, name)
                            if any(labelled(s, name)[1:] != primary[1:] for s in (other, visible)):
                                continue
                            bounds = _visible(view, content, other, name)
                            readings[name] = [*primary, bounds]
                        except (ValueError, OverflowError, IndexError):
                            # One missing or obscured field never authenticates
                            # or invalidates another field on the same page.
                            continue
                finally:
                    content.close()
            finally:
                view.close()
    except (ValueError, OverflowError, IndexError):
        readings = dict.fromkeys(names)
    return {"reading": readings.pop(field), "also": readings}


async def corroborate(raw, path, page, field, cache, seconds, also=()):
    """Cache only this audit's exact bytes, page and field. Recheck IDs on every use."""
    from ..parsers import isolated

    if not 1 <= page <= 10000 or not 0 < len(field.strip()) <= 256:
        raise ValueError("invalid PDF locator")
    group = ("visible", hashlib.sha256(raw).digest(), page)
    key = (*group, field)
    if cache is not None and key in cache:
        entry = cache[key]
    else:
        if seconds <= 0:
            raise ValueError("no time for PDF corroboration")
        options = {"page": page, "field": field}
        extra = []
        if cache is not None and seconds >= 2 and len(cache) < 15:
            extra = [name for name in also if name != field and (*group, name) not in cache][
                : min(7, 15 - len(cache))
            ]
            if extra:
                options["also"] = extra
        try:
            reply = await isolated("visible", path, raw, options, seconds=min(12, seconds))
            entry = reply["reading"]
            if set(reply.get("also", {})) != set(extra):
                raise ValueError("unmatched page observations")
        except (KeyError, TypeError, ValueError, OSError) as exc:
            raise ValueError("PDF visibility check unavailable") from exc
        if cache is not None and len(cache) < 16:
            cache[key] = entry
            for name in extra:
                cache[(*group, name)] = reply["also"][name]
    if not entry:
        raise ValueError("unable to confirm visible measurement and authority on the same PDF page")
    return entry
