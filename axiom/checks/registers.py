"""Find same-entity records in additional named project tables, across formats.

Only printed selectors and the metric name travel between files. Worksheet names,
column positions, row numbers, nesting and units are local to each table.
"""

from __future__ import annotations

import hashlib
import io
import re
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from .cells import headings as issued_columns
from .sheet_view import SheetVisibility, TablePosition
from .sources import (
    MAX_BYTES,
    MAX_CELLS,
    IssueNotice,
    NoMatch,
    Reading,
    RecordIndex,
    WorkbookRecords,
    document,
    guard_zip,
    issue_notices,
    json_document,
    metric,
    read_series,
    records_to_readings,
    rows_from,
    sheet_rows,
    subject,
    table_records,
    workbook,
)

TABLES = frozenset({".xlsx", ".csv", ".tsv", ".json"})
MAX_TABLES = 8


@dataclass(frozen=True)
class Register:
    selector: str
    method: str
    rows: list[dict]
    _aligned_view: dict[tuple, RecordIndex] = field(default_factory=dict, compare=False, repr=False)
    json_path: tuple[str, ...] = ()
    layout: TablePosition | None = None
    json_array: bool = False

    def view(self, match):
        labels = tuple((subject(k), k) for k in match if subject(k))
        if labels in self._aligned_view:
            return self._aligned_view[labels]
        view = RecordIndex(_aligned(self.rows, match), layout=self.layout)
        if not self._aligned_view:
            self._aligned_view[labels] = view
        return view


def _json_tables(root):
    # Walk only object paths that an explicit locator could reproduce. A nested
    # list-of-lists or array of objects containing tables needs an explicit read.
    checks = [((), root)]
    records = []
    inspected = 0
    while checks:
        keys, obj = checks.pop()
        if len(keys) > 5 or len(records) >= MAX_TABLES:
            raise ValueError("unresolved JSON register structure")
        if isinstance(obj, dict):
            inspected += len(obj)
            simple = {k: v for k, v in obj.items() if not isinstance(v, (dict, list))}
            checks.extend((keys + (k,), v) for k, v in obj.items() if isinstance(v, (dict, list)))
            if simple:
                records.append(Register(str(list(keys)), "json", [simple], json_path=keys))
        elif isinstance(obj, list):
            inspected += len(obj)
            if any(isinstance(r, (list, dict)) for r in obj):
                if not all(isinstance(r, dict) for r in obj) or any(
                    isinstance(v, (dict, list)) for row in obj for v in row.values()
                ):
                    raise ValueError("mixed or nested JSON records")
                inspected += sum(len(r) for r in obj)
                records.append(Register(str(list(keys)), "json", obj, json_path=keys, json_array=True))
        else:
            raise ValueError("expected a JSON register")
        if len(checks) > MAX_TABLES or inspected > MAX_CELLS:
            raise ValueError("excessive JSON register")
    return records


def read_tables(raw: bytes, path: str, *, form_fields=(), cache=None) -> list[Register]:
    ext = PurePosixPath(path).suffix.lower()
    if not raw or len(raw) > MAX_BYTES or ext not in TABLES:
        raise ValueError("unreadable register")
    if ext == ".json":
        return _json_tables(json_document(raw, cache=cache))
    if ext != ".xlsx":
        return [Register("", "delimited", table_records(rows_from(raw, path)))]
    import openpyxl

    guard_zip(raw)
    book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
    try:
        if not 1 <= len(book.worksheets) <= MAX_TABLES:
            raise ValueError("workbook requires explicit locators")
        result = []
        cells = 0
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                raise ValueError("review hidden register separately")
            rows = sheet_rows(sheet)
            cells += len(rows) * (len(rows[0]) if rows else 0)
            if cells > MAX_CELLS:
                raise ValueError("workbook inspection budget")
            if rows and any(any(c is not None for c in r) for r in rows):
                visible = SheetVisibility.read(
                    raw, sheet._worksheet_path, measurement_rows=rows, reconcile=True
                )
                offset = 0
                if form_fields:
                    # A verified form may contain both unstructured layout and
                    # ordinary registers. Check all rows on every named tab.
                    # No row can select an entity without its identifier heading.
                    matches = [
                        i
                        for i, row in enumerate(rows)
                        if any(
                            isinstance(v, str) and (subject(v) or v.strip()) in form_fields for v in row
                        )
                    ]
                    if not matches:
                        continue
                    if len(matches) != 1:
                        raise ValueError("identify all competing form registers")
                    offset = matches[0]
                layout = TablePosition(
                    visible,
                    offset + 1,
                    offset + 2,
                    tuple(range(1, len(rows[0]) + 1)),
                )
                label = sheet.title if not offset else f"{sheet.title} header {offset + 1}"
                result.append(Register(label, "worksheet", table_records(rows[offset:]), layout=layout))
        if not result and not form_fields:
            raise ValueError("empty workbook")
        return result
    finally:
        book.close()


def labelled_peer(raw: bytes, path: str, anchor: Reading, *, cache=None) -> list[Reading]:
    """Compare a bounded named text source against a printed, anchored ID."""
    field = anchor.field
    expected = {k: v for k, v in anchor.entity if subject(k)}
    if not expected:
        raise ValueError("no printed subject for document lookup")
    if PurePosixPath(path).suffix.lower() == ".docx":
        from .word import evidence_lines

        if cache is None:
            cache = {}
        text = "\n".join(line for _, line in evidence_lines(raw, cache))
    else:
        text = document(raw, path)
    if not any(
        re.split(r"[:=]", line, maxsplit=1)[0].strip().casefold() == field
        for line in text.splitlines()
        if ":" in line or "=" in line
    ):
        raise NoMatch("different document quantity")
    entries = read_series(raw, {"path": path, "field": field}, cache=cache)
    identified = dict(entries[0].entity)
    if not expected.keys() <= identified.keys():
        raise ValueError("document lacks identifying fields")
    if any(identified[k] != v for k, v in expected.items()):
        raise NoMatch("different printed subject")
    return entries


def _aligned(rows, match):
    """Map spelling variants of an identity heading, preserving cell text."""
    aliases = {subject(k): k for k in match if subject(k)}
    if not aliases:
        return rows
    # JSON rows can introduce a different heading anywhere in the array.
    # Avoid copying every record when none of the headings need alignment.
    names = {k for row in rows for k in row}
    rename = {k: label for k in names if (label := aliases.get(subject(k))) and label != k}
    if not rename:
        return rows
    result = []
    for row in rows:
        revised = {rename.get(k, k): v for k, v in row.items()}
        if len(revised) != len(row):
            raise ValueError("repeated register identity heading")
        result.append(revised)
    return result


def _siblings(raw, path, digest, cache, cited, only):
    """Decode permitted sibling sheets in one open. Never count the cited rows twice."""
    book = cache.get(("workbook", path, digest)) or WorkbookRecords()
    key = ("sibling-tables", path, digest)
    known = cache.get(key, {})
    if len(cache) < 8:
        cache.setdefault(key, known)
    needed = ({only} if only else set(book.names)) - cited
    if not book.names or not needed <= known.keys():
        context = workbook(raw)
    else:
        context = nullcontext()
    tables = []
    with context as opened:
        names = book.names or tuple(ws.title for ws in opened.worksheets)
        if only:
            if only not in names:
                raise ValueError("the requested sheet is unavailable")
            names = (only,)
        if not 1 <= len(names) <= MAX_TABLES or not cited <= set(names):
            raise ValueError("identify all contributing worksheets")
        cells = 0
        for name in names:
            if name in cited:
                continue
            if name not in known:
                view = book.sheet(raw, name, opened=opened)
                rows = view.rows
                size = len(rows) * max(1, len(rows[0]) if rows else 0)
                if cells + size > MAX_CELLS:
                    raise ValueError("worksheet history exceeds inspection budget")
                headings = [
                    i
                    for i, row in enumerate(rows, 1)
                    if any(isinstance(v, str) and subject(v) for v in row)
                    and sum(isinstance(v, str) and bool(v.strip()) for v in row) >= 2
                    and (i == 1 or issued_columns(row))
                ]
                if len(headings) > 1:
                    raise ValueError("identify the applicable register on each worksheet")
                table = None
                if headings and headings[0] < len(rows):
                    header = headings[0]
                    records = view.register(header)
                    label = name if header == 1 else f"{name} header {header}"
                    table = Register(label, "worksheet", records.rows, layout=records.layout)
                known[name] = (size, table)
            size, table = known[name]
            cells += size
            if cells > MAX_CELLS:
                raise ValueError("worksheet history exceeds inspection budget")
            if table is not None:
                tables.append(table)
    return tables


def discover(
    raw: bytes,
    path: str,
    anchor: dict,
    *,
    cache: dict,
    cited: set[str | tuple[str, ...]] | None = None,
    only: str = "",
    form_version: str | None = None,
) -> list[Reading | IssueNotice]:
    """Check all bounded candidate tables. A malformed match cannot be skipped."""
    if not anchor.get("match") or anchor.get("cell"):
        raise ValueError("an independent entity key is required")
    digest = hashlib.sha256(raw).hexdigest()
    form_fields = ()
    if form_version is not None:
        if form_version != digest or not path.lower().endswith(".xlsx") or cited or only:
            raise ValueError("form recognition requires the same complete source")
        form_fields = tuple(sorted(subject(k) or k for k in anchor["match"]))
    cache_key = ("registers", path, digest, form_fields) if form_fields else ("registers", path, digest)
    tables = (
        _siblings(raw, path, digest, cache, cited or set(), only)
        if only or (cited and path.lower().endswith(".xlsx"))
        else cache.get(cache_key)
    )
    if tables is None:
        tables = read_tables(raw, path, form_fields=form_fields, cache=cache)
        if len(cache) < 8 and sum(len(r) for t in tables for r in t.rows) <= MAX_CELLS:
            cache[cache_key] = tables
    expected = metric(anchor.get("field", "value"))
    found = []
    for table in tables:
        if cited and table.method == "json" and table.json_path in cited:
            continue
        rows = table.view(anchor["match"])
        # Only material columns in rows with the requested entity can bear
        # evidence. A different attribute in a separate table is irrelevant.
        hits = rows.select(anchor["match"])
        candidates = {k for _, row in hits for k in row}
        columns = {k for k in candidates if metric(k) == expected}
        if not columns:
            for notice in issue_notices(
                rows,
                hits,
                path=path,
                digest=digest,
                selector=table.selector,
                method=table.method,
                match=anchor["match"],
                expected=expected,
            ):
                found.append(notice)
                if len(found) > 64:
                    raise ValueError("excessive issue notices")
            continue
        if len(columns) != 1:
            raise ValueError("ambiguous register measurement")
        label = anchor.get("unit_field")
        if label and not any(k.strip().casefold() == label.strip().casefold() for k in candidates):
            label = None
        findings = records_to_readings(
            rows,
            path=path,
            digest=digest,
            field=next(iter(columns)),
            match=anchor["match"],
            selector=table.selector,
            method=table.method,
            unit_field=label,
        )
        if cited and table.json_array:
            # Validate the entire history, including duplicate issue IDs,
            # before excluding explicitly addressed rows from the peer set.
            findings = [
                item
                for (index, _), item in zip(hits, findings, strict=True)
                if (*table.json_path, str(index)) not in cited
            ]
        found.extend(findings)
        if len(found) > 64:
            raise ValueError("excessive register history")
    if not found:
        raise NoMatch("no matching register")
    return found
