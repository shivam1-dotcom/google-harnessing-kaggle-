"""Task-local file navigation. A search hit locates evidence, never verifies a fact."""

from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath

from ..archive import unpack
from ..jsondata import InexactNumber, decode
from .sources import (
    MAX_BYTES,
    Formula,
    document,
    pdf_page,
    rows_from,
    sheet_rows,
    workbook,
)

# Leave room for the controller's budget cue. Price escaping before selecting
# records so serializing the result cannot cut a row, match or JSON string.
BODY = 15_400
PAGE = 10_000


def complete_view(view, version):
    """Only an unfiltered, complete page can confirm this version was inspected."""
    return (
        version is not None
        and view.get("sha256") == version
        and view.get("start") == 1
        and "find" not in view
        and view.get("next") is None
        and not any(view.get(k) for k in ("omitted_rows", "omitted_chars", "partial_rows"))
        and ("text" in view or "sample" in view)
    )


def size(data) -> int:
    return len(json.dumps(data, default=str, ensure_ascii=False, allow_nan=False).encode("utf8"))


def excerpt(text: str, index: int, length: int) -> dict:
    begin = max(0, index - 90)
    end = min(len(text), index + length + 110)
    return {
        "position": index + 1,
        "from": begin + 1,
        "through": end,
        "text": text[begin:end],
    }


def reading(text: str, offset: int, find: str | None) -> dict:
    """Offsets address the decoded text, on this PDF page if a page was selected."""
    if offset > len(text):
        raise ValueError("start beyond the selected text")
    result = {
        "characters": len(text),
        "unit": "1-based character in decoded text",
        "start": offset + 1,
        "next": None,
    }
    if find is not None:
        hits = []
        charge = 0
        cursor = offset
        line = text.count("\n", 0, offset) + 1
        while (index := text.find(find, cursor)) >= 0:
            line += text.count("\n", cursor, index)
            item = dict(excerpt(text, index, len(find)), line=line)
            charge += size(item) + 2
            if charge > PAGE or len(hits) == 20:
                result["next"] = index + 1
                break
            hits.append(item)
            # Advance one character, so overlapping occurrences are visible.
            cursor = index + 1
            if text[index] == "\n":
                line += 1
        return dict(result, matches=hits)
    length = min(PAGE, len(text) - offset)
    while size(text[offset : offset + length]) > PAGE:
        length = max(1, length * 3 // 4)
    end = offset + length
    result.update(
        text=text[offset:end],
        next=end + 1 if end < len(text) else None,
        omitted_chars=len(text) - end,
        first_line=text.count("\n", 0, offset) + 1,
    )
    if offset == 0 and len(text) > end:
        # Preserve the last lines in the opening view, separate from the page.
        tail = max(end, len(text) - 240)
        result.update(tail_start=tail + 1, tail=text[tail:])
    return result


def table(rows, offset: int, find: str | None) -> dict:
    if not rows or offset >= len(rows):
        raise ValueError("empty or beyond the selected table")
    view = {
        "rows": len(rows),
        "unit": "1-based row including headers, skip empty CSV records",
        "start": offset + 1,
        "next": None,
        "partial_rows": [],
        "formula_cells": [],
    }
    if (find or offset) and size(rows[0]) <= 1200:
        view["first_row"] = rows[0]
    sample = []
    indices = []
    charge = 0
    for i in range(offset, len(rows)):
        row = rows[i]
        if find is not None and not any(find in str(v) for v in row if v is not None):
            continue
        positions = [[i + 1, j] for j, v in enumerate(row, 1) if isinstance(v, Formula)]
        cost = size(row) + size(positions) + 24
        if sample and (len(sample) == 25 or charge + cost > PAGE):
            view["next"] = i + 1
            break
        if cost > PAGE:
            # No split records. An oversized row is a locator with at most
            # one explicit excerpt, not a complete data record.
            j = next(
                (k for k, v in enumerate(row) if v is not None and (find is None or find in str(v))), 0
            )
            text = str(row[j]) if row else ""
            partial = dict(
                row=i + 1,
                column=j + 1,
                columns=len(row),
                **excerpt(text, text.find(find) if find else 0, len(find or "")),
            )
            view["partial_rows"].append(partial)
            view["next"] = i + 2 if i + 1 < len(rows) else None
            break
        charge += cost
        indices.append(i + 1)
        sample.append(row)
        view["formula_cells"].extend(positions)
    view.update(
        row_numbers=indices,
        sample=sample,
        omitted_rows=len(rows) - len(sample),
    )
    return view


def summary(
    raw: bytes,
    path: str,
    sheet: str = "",
    page: int = 1,
    *,
    start: int = 1,
    find: str | None = None,
    sha256: str = "",
) -> dict:
    """Build a bounded response from complete protocol bytes, with version checking."""
    ext = PurePosixPath(path).suffix.lower()
    if len(raw) > MAX_BYTES:
        raise ValueError("oversized file")
    version = hashlib.sha256(raw).hexdigest()
    if sha256 and sha256 != version:
        raise ValueError("file version changed, restart inspection before combining readings")
    if type(start) is not int or start < 1 or type(page) is not int or page < 1:
        raise ValueError("one-based start and page required")
    if (sheet and ext != ".xlsx") or (page != 1 and ext != ".pdf"):
        raise ValueError("incorrect file type for requested location")
    if find is not None and (not isinstance(find, str) or not find.strip() or len(find) > 160):
        raise ValueError("use a nonempty literal search of up to 160 characters")
    view = {"bytes": len(raw), "sha256": version}
    if find:
        view.update(find=find, search="literal case-sensitive substring in this selection only")
    if ext in {".xlsx", ".tsv", ".csv"}:
        if ext == ".xlsx":
            with workbook(raw) as wb:
                ws = wb[sheet] if sheet else wb.worksheets[0]
                titles = []
                for item in wb.worksheets:
                    if len(titles) >= 40 or size(titles) + size(item.title) > 1200:
                        break
                    titles.append(item.title)
                view.update(
                    sheet=ws.title,
                    sheet_state=ws.sheet_state,
                    sheets=titles,
                    omitted_sheets=len(wb.worksheets) - len(titles),
                )
                rows = sheet_rows(ws)
        else:
            rows = rows_from(raw, path)
        view.update(table(rows, start - 1, find))
    elif ext == ".zip":
        if find is not None:
            raise ValueError("search extracted text, not a ZIP file")
        files = unpack(raw)
        listing = sorted(files)
        if start > len(listing):
            raise ValueError("start beyond member count")
        members = []
        charge = 0
        for name in listing[start - 1 : start + 119]:
            charge += size(name) + 22
            if charge > PAGE:
                break
            members.append([name, len(files[name])])
        if not members:
            raise ValueError("member name exceeds preview budget")
        cursor = start + len(members)
        view.update(
            files=len(files),
            members=members,
            unit="1-based member",
            start=start,
            next=cursor if cursor <= len(files) else None,
        )
    else:
        if ext == ".pdf":
            text, count = pdf_page(raw, page)
            view.update(
                page=page, pages=count, extraction="embedded page text only, check the page image"
            )
        elif ext == ".docx":
            text = document(raw, path)
            view.update(extraction="paragraphs then table cells, excludes drawings and headers")
        else:
            text = raw.decode("utf-8-sig")
            if "\0" in text:
                raise ValueError("not a UTF-8 text document")
            if ext == ".json":
                try:
                    parsed = decode(raw)
                except InexactNumber:
                    # Paginate the original text instead of rounding a reading.
                    view["extraction"] = "JSON source text with original numeric precision"
                else:
                    if find is None and start == 1 and size(parsed) <= PAGE:
                        return dict(view, json=parsed, next=None)
        view.update(reading(text, start - 1, find))
    if size(view) > BODY:
        raise ValueError("preview metadata exceeds budget, use a narrower task-side read")
    return view
