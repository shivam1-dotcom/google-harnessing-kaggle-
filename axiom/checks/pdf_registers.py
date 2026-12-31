"""Look for the same labelled field in other authorized PDF files.

The native child receives field names only. Identity, applicability, units
and precedence are resolved independently in the caller, just as they are
for labelled text documents. Never pick the first or last page on trust.
"""

from __future__ import annotations

import re
from hashlib import sha256

from .sources import MAX_BYTES, NoMatch, _measurement, labelled, subject

MAX_PAGES = 256
MAX_READINGS = 64


def _has_field(text: str, requested: str) -> bool:
    return any(
        re.split(r"[:=]", line, maxsplit=1)[0].strip().casefold() == requested
        for line in text.splitlines()
        if ":" in line or "=" in line
    )


def inspect_issues(raw: bytes, fields: list[str]) -> dict:
    """Native child operation. A partial traversal can never establish absence."""
    import io

    import pypdfium2 as pdfium
    from pypdf import PdfReader

    from .visible import _visible

    if (
        not raw
        or len(raw) > MAX_BYTES
        or not 1 <= len(fields) <= 8
        or any(
            not isinstance(f, str) or not 0 < len(f) <= 256 or f != f.strip().casefold() for f in fields
        )
        or len(set(fields)) != len(fields)
    ):
        raise ValueError("invalid PDF register request")
    parsed = PdfReader(io.BytesIO(raw))
    if parsed.is_encrypted or not 1 <= len(parsed.pages) <= MAX_PAGES:
        raise ValueError("PDF register requires a complete bounded review")
    results = {f: [] for f in fields}
    remaining = 1_000_000
    with pdfium.PdfDocument(raw) as document:
        if len(document) != len(parsed.pages):
            raise ValueError("different PDF page trees")
        for i, page in enumerate(parsed.pages, 1):
            text = page.extract_text() or ""
            view = document[i - 1]
            try:
                content = view.get_textpage()
                try:
                    n = content.count_chars()
                    if (
                        not text.strip()
                        and n == 0
                        and not page.get("/Annots")
                        and not any(view.get_objects())
                    ):
                        continue
                    if not text.strip() or not 0 < n <= 150000 or len(text) > 150000:
                        raise ValueError("unreadable or oversized issue page")
                    other = content.get_text_range(errors="strict")
                    shown = content.get_text_bounded(errors="strict")
                    remaining -= max(n, len(text), len(shown))
                    if len(other) != n or remaining < 0 or len(shown) > 150000:
                        raise ValueError("unsupported PDF page text")
                    for field, records in results.items():
                        if records is None or not any(
                            _has_field(t, field) for t in (text, other, shown)
                        ):
                            continue
                        try:
                            primary = labelled(text, field)
                            if len(records) >= MAX_READINGS or any(
                                labelled(t, field)[1:] != primary[1:] for t in (other, shown)
                            ):
                                raise ValueError("ambiguous PDF register field")
                            bounds = _visible(view, content, other, field)
                            records.append([i, *primary, bounds])
                        except (ValueError, OverflowError, IndexError):
                            # An unreadable entry does not disappear. Keep
                            # independent fields eligible for a full decision.
                            results[field] = None
                finally:
                    content.close()
            finally:
                view.close()
    return {"digest": sha256(raw).hexdigest(), "pages": len(parsed.pages), "fields": results}


def _checked(reply, digest, names):
    if (
        not isinstance(reply, dict)
        or reply.get("digest") != digest
        or type(reply.get("pages")) is not int
        or not 1 <= reply["pages"] <= MAX_PAGES
        or not isinstance(reply.get("fields"), dict)
        or set(reply["fields"]) != set(names)
    ):
        raise ValueError("incomplete native register audit")
    for records in reply["fields"].values():
        if records is None:
            continue
        if not isinstance(records, list) or len(records) > MAX_READINGS:
            raise ValueError("unsupported PDF register size")
        previous = 0
        for record in records:
            if not isinstance(record, list) or len(record) != 6:
                raise ValueError("unsupported PDF register entry")
            page, line, value, unit, row, bounds = record
            if (
                type(page) is not int
                or not previous < page <= reply["pages"]
                or type(line) is not int
                or line < 1
                or not isinstance(value, str)
                or not isinstance(unit, str)
                or not isinstance(row, dict)
                or not isinstance(bounds, list)
                or len(bounds) != 4
            ):
                raise ValueError("inconsistent PDF issue evidence")
            previous = page
    return reply["fields"]


async def printed_peer(raw, path, anchor, *, cache, seconds, also=()):
    """Recheck identity even for a cached extraction of an unchanged file."""
    from ..parsers import isolated

    expected = {k: v for k, v in anchor.entity if subject(k)}
    if not expected:
        raise ValueError("unidentified PDF lookup")
    digest = sha256(raw).hexdigest()
    field = anchor.field
    key = digest, field
    if key not in cache:
        if seconds <= 0:
            raise ValueError("no time for PDF register review")
        names = [field]
        for extra in also:
            if len(names) == 8:
                break
            if extra not in names and (digest, extra) not in cache:
                names.append(extra)
        reply = await isolated("pdf_issues", path, raw, {"fields": names}, seconds=min(12, seconds))
        results = _checked(reply, digest, names)
        for name, entries in results.items():
            if len(cache) < 64:
                cache[digest, name] = entries
        records = results[field]
    else:
        records = cache[key]
    if records is None:
        raise ValueError("unresolved PDF issue")
    matches = []
    for page, line, value, unit, row, bounds in records:
        selector = f"page {page} line {line} {field} visible PDF bounds {bounds}"
        r = _measurement(digest, path, row, selector, "labelled text", value, unit, field, {})
        actual = dict(r.entity)
        if not expected.keys() <= actual.keys():
            raise ValueError("PDF issue lacks identifying fields")
        if all(actual[k] == v for k, v in expected.items()):
            matches.append(r)
    if not matches:
        raise NoMatch("no corresponding printed measurement")
    return matches
