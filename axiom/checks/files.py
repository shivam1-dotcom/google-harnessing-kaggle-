"""Reopen actual project bytes and validate structure, sections and critical rows."""

from __future__ import annotations

import ast
import csv
import hashlib
import io
import json
from decimal import Decimal
from pathlib import PurePosixPath
from time import perf_counter

from ..archive import unpack
from ..evidence import number
from ..jsondata import decode, same
from . import Check, State, compare, result
from .formulas import Sheet, inspect_sheet
from .preview import summary as summary
from .sheet_view import SheetVisibility, literal_cells_only
from .sources import (
    TITLE_FIELDS,
    Formula,
    document,
    measurement_sheet,
    rows_from,
    sheet_rows,
    table_records,
    workbook,
)

TABLE = {".csv", ".tsv", ".xlsx"}
TEXT = {".txt", ".md", ".docx", ".html", ".pdf", ".tex", ".rst", ".py"}


def _same_cell(actual, expected, *, workbook: bool) -> bool:
    if type(expected) in (int, float, Decimal):
        if workbook and type(actual) not in (int, float, Decimal):
            return False
        try:
            if number(actual) == number(expected):
                return True
            # The pinned XLSX writer serializes binary floats with 16
            # significant digits. Accept only that specific round trip,
            # never an absolute error floor around zero.
            return workbook and type(expected) is float and actual == float(format(expected, ".16g"))
        except ValueError:
            return False
    if workbook:
        if actual is None and expected == "":
            return True
        return type(actual) is type(expected) and actual == expected
    return str(actual if actual is not None else "") == str(expected)


def select_rows(
    raw: bytes,
    path: str,
    *,
    id_field: str,
    ids: list[str],
    columns: list[str] | None = None,
    sheet: str = "",
    header_row: int = 1,
    literal: bool = False,
) -> dict:
    """Return every exact hit, in requested order. Do not adjudicate revisions here.

    Ordinals refer to data records after this header, as in the primary reader.
    Keep printed units, revision status and coordinate metadata with each result.
    """
    ext = PurePosixPath(path).suffix.lower()
    if ext not in TABLE or (ext == ".xlsx") != bool(sheet):
        raise ValueError("use a CSV, TSV or an explicitly named Excel sheet")
    if (
        not isinstance(ids, list)
        or not 1 <= len(ids) <= 80
        or any(not isinstance(v, str) or not 0 < len(v) <= 200 or v != v.strip() for v in ids)
        or len(set(ids)) != len(ids)
    ):
        raise ValueError("use distinct nonempty text IDs with exact case and zeros")
    try:
        if ext == ".xlsx":
            table, visibility = measurement_sheet(raw, sheet, inspect_concealed=not literal)
        else:
            table = rows_from(raw, path, sheet)
    except (csv.Error, KeyError) as exc:
        raise ValueError("invalid sheet or delimited data") from exc
    if type(header_row) is not int or not 1 <= header_row < len(table):
        raise ValueError("expected a one-based header followed by data")
    if any(isinstance(cell, Formula) for cell in table[header_row - 1]):
        raise ValueError("header contains a formula")
    records = table_records(table[header_row - 1 :])
    headers = list(records[0])
    if len({name.casefold() for name in headers}) != len(headers) or id_field not in headers:
        raise ValueError("ambiguous header or ID field")
    if literal and table[header_row - 1] != headers:
        raise ValueError("cannot preserve nontext or padded headings literally")
    columns = headers if columns is None else columns
    if (
        not isinstance(columns, list)
        or not columns
        or any(c not in headers for c in columns)
        or len(set(columns)) != len(columns)
    ):
        raise ValueError("use the exact headings of distinct selected columns")
    retained = TITLE_FIELDS | {"unit", *(name.casefold() + "_unit" for name in columns)}
    names = [id_field, *(x for x in columns if x != id_field)]
    names.extend(x for x in headers if x not in names and x.casefold() in retained)
    by_id = {key: [] for key in ids}
    count = 0
    for index, record in enumerate(records, 1):
        ident = record[id_field]
        if (
            ident is None
            or isinstance(ident, Formula)
            or not str(ident)
            or str(ident).strip() != str(ident)
            or str(ident).startswith("=")
        ):
            raise ValueError("ambiguous or calculated ID in source register")
        if str(ident) not in by_id:
            continue
        count += 1
        if count > 120:
            raise ValueError("too many matches, narrow the selection")
        selected = [record[k] for k in names]
        if any(isinstance(v, Formula) or str(v).startswith("=") for v in selected):
            raise ValueError("selected cells include formulas, check the saved workbook independently")
        if literal and any(not isinstance(record[k], str) for k in [id_field, *columns]):
            raise ValueError("literal export requires text cells, check printed formatting explicitly")
        by_id[str(ident)].append([index, *("" if v is None else str(v) for v in selected)])
    result = {
        "sha256": hashlib.sha256(raw).hexdigest(),
        "path": path,
        "sheet": sheet,
        "header_row": header_row,
        "source_records": len(records),
        "id_field": id_field,
        "headings": names,
        "rows": [r for group in by_id.values() for r in group],
        "missing": [k for k, group in by_id.items() if not group],
        "repeated": [k for k, group in by_id.items() if len(group) > 1],
    }
    if ext == ".xlsx":
        # Include metadata used to identify issues. Keep unrelated annotations
        # and rows outside the requested range out of the export decision.
        positions = {i for i, label in enumerate(headers, 1) if label in names}
        matched = {header_row, *(header_row + row[0] for row in result["rows"])}
        try:
            if visibility is None:
                raise ValueError("worksheet defaults conceal cells")
            visibility.require(matched, positions)
        except ValueError:
            if literal:
                raise ValueError("review concealed cells before copying worksheet records") from None
            result["visibility"] = "concealed"
            result["warning"] = (
                "A selected row, heading or supporting column is hidden. "
                "Treat these as stored values and check the source before use."
            )
        else:
            result["visibility"] = "dimensions-checked"
    if len(json.dumps(result, ensure_ascii=False).encode()) > 14000:
        raise ValueError("selection too large to return intact, use fewer IDs or columns")
    return result


def _visibility(raw, ws, reader):
    if ws.sheet_state != "visible":
        return None
    # Prefer the physical inspection already done for formulas, including
    # its negative result. Raw dimensions are needed only for other checks.
    path = ws._worksheet_path
    if reader is not None and path in reader.pages:
        return reader.visibility.get(path)
    try:
        return SheetVisibility.read(raw, path)
    except (ValueError, OverflowError):
        return None


def inspect_file(
    path: str,
    raw: bytes | None,
    *,
    headers=(),
    ids=(),
    id_field="",
    required=(),
    sheet="",
    page=1,
    formulas=None,
    missing=False,
    truncated=False,
    expected_rows=None,
    expected_text=None,
    members=None,
    exact_members=False,
    literal_cells=False,
    _printed=None,
) -> list[Check]:
    """Distinct checks, so a format pass never masks an unknown semantic constraint."""
    start = perf_counter()
    base = {"outputs": (path,), "start": start}
    key = "file/" + path
    checks = []
    if truncated or (raw is None and not missing):
        return [result(key, State.UNKNOWN, "incomplete", "complete read", **base)]
    if not raw:
        return [result(key, State.FAIL, "missing or empty", "non-empty file", **base)]
    ext = PurePosixPath(path).suffix.lower()

    def check(part, ok, obs, exp):
        checks.append(compare(key + part, ok, obs, exp, **base))

    try:
        if (
            (headers or ids or id_field or expected_rows is not None)
            and ext not in TABLE
            or (sheet or formulas is not None)
            and ext != ".xlsx"
            or (members or exact_members)
            and ext != ".zip"
            or page != 1
            and ext != ".pdf"
        ):
            check("/applicability", None, ext, "compatible requested checks")
        if ext in TABLE:
            checked_formulas = []
            layout = None
            if ext == ".xlsx":
                with workbook(raw) as wb:
                    if literal_cells:
                        plain = literal_cells_only(wb)
                        check(
                            "/literal_cells",
                            plain,
                            "literals" if plain else "cell formula",
                            "no cell formulas on any worksheet",
                        )
                    ws = wb[sheet] if sheet else wb.worksheets[0]
                    actual_sheet, rows = ws.title, sheet_rows(ws)
                    reader = None
                    if formulas is not None:
                        engine = Sheet(rows, actual_sheet, wb)
                        checked_formulas = inspect_sheet(path, engine, formulas, title=actual_sheet)
                        reader = engine.saved
                    if headers or ids or id_field or expected_rows is not None or required:
                        layout = _visibility(raw, ws, reader)
                if sheet:
                    check("/sheet", actual_sheet == sheet, actual_sheet, sheet)
            else:
                rows = rows_from(raw, path)
            check(
                "",
                bool(rows and any(any(c not in (None, "") for c in r) for r in rows)),
                len(rows),
                "nonempty table",
            )

            def exposed(i, j):
                return ext != ".xlsx" or (layout is not None and layout.exposed(i, j))

            def check_cells(part, match, got, expected, visible):
                if match and not visible:
                    check(part, None, "matched cells have unresolved visibility", expected)
                else:
                    check(part, match, got, expected)

            if headers or ids or id_field:
                records = table_records(rows)
                indices = {h: j for j, h in enumerate(records[0], 1)}
                if headers:
                    check_cells(
                        "/headers",
                        all(h in indices for h in headers),
                        list(indices),
                        headers,
                        all(exposed(1, indices[h]) for h in headers if h in indices),
                    )
                if id_field or ids:
                    name = id_field or str(rows[0][0])
                    found = [str(r[name]).strip() if r.get(name) is not None else "" for r in records]
                    check_cells(
                        "/IDs",
                        bool(found)
                        and all(found)
                        and len(set(found)) == len(found)
                        and (not ids or set(found) == set(map(str, ids))),
                        found,
                        ids or "unique IDs",
                        all(exposed(i, indices[name]) for i in range(1, len(rows) + 1)),
                    )
            if expected_rows is not None:
                mismatches = []
                if len(rows) != len(expected_rows):
                    mismatches.append("row count")
                for i, (a, b) in enumerate(zip(rows, expected_rows, strict=False)):
                    if len(a) != len(b) or not all(
                        _same_cell(x, y, workbook=ext == ".xlsx") for x, y in zip(a, b, strict=True)
                    ):
                        mismatches.append(i + 1)
                visible = ext != ".xlsx" or all(
                    exposed(i, j)
                    for i, row in enumerate(rows, 1)
                    for j, value in enumerate(row, 1)
                    if value not in (None, "")
                )
                check_cells("/values", not mismatches, mismatches, "no changed rows", visible)
            checks.extend(checked_formulas)
            text = "\n".join("\t".join(str(c) for c in row) for row in rows)
        elif ext in TEXT:
            text = document(raw, path, page)
            if ext == ".py":
                if len(raw) > 1_000_000:
                    raise ValueError("script exceeds syntax inspection budget")
                tree = ast.parse(text, mode="exec")
                check("/syntax", bool(tree.body), len(tree.body), "nonempty Python syntax tree only")
            if ext == ".pdf":
                check("", True, "parsed page " + str(page), "parseable PDF")
                if not text.strip():
                    check("/text", None, "no embedded text", "readable claims")
            else:
                check("", bool(text.strip()), len(text), "non-empty text")
            if expected_text is not None:
                check(
                    "/values",
                    text.rstrip("\n") == expected_text.rstrip("\n"),
                    "compared decoded contents",
                    "all versioned claims and surrounding content",
                )
        elif ext == ".json":
            obj = decode(raw, parse_float=Decimal)
            text = raw.decode("utf-8-sig")
            check("", obj not in (None, {}, [], ""), type(obj).__name__, "populated JSON")
            if expected_text is not None:
                check(
                    "/values",
                    same(obj, decode(expected_text, parse_float=Decimal), numeric=True),
                    "decoded object",
                    "exact expected data",
                )
        elif ext == ".zip":
            files = unpack(raw)
            check("", True, len(files), "safe files with verified CRC")
            expected_members = set(required)
            if members is not None and not isinstance(members, dict):
                raise ValueError("member options must map exact names to checks")
            if members:
                if len(members) > 64:
                    raise ValueError("requested ZIP inspections exceed budget")
                expected_members.update(members)
            if exact_members or expected_members:
                check(
                    "/members",
                    expected_members == files.keys()
                    if exact_members
                    else expected_members <= files.keys(),
                    sorted(files),
                    sorted(expected_members),
                )
            for name, opts in (members or {}).items():
                if name not in files:
                    continue
                if PurePosixPath(name).suffix.lower() in {".zip", ".ifc", ".dxf"}:
                    check("/member/" + name, None, "requires separate inspection", "supported member")
                    continue
                if not isinstance(opts, dict) or set(opts) - {
                    "headers",
                    "ids",
                    "id_field",
                    "required",
                    "formulas",
                    "sheet",
                    "page",
                }:
                    raise ValueError("invalid member checks")
                checks.extend(inspect_file(path + "!" + name, files[name], _printed=_printed, **opts))
            return checks
        elif ext in {".png", ".jpeg", ".jpg", ".webp", ".tif", ".tiff"}:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as image:
                image.verify()
                mime = {".jpeg": "JPEG", ".jpg": "JPEG", ".tif": "TIFF", ".tiff": "TIFF"}.get(
                    ext, ext[1:].upper()
                )
                check("", image.format == mime, image.format, mime)
            text = ""
        elif ext in {".ifc", ".dxf"}:
            from .geometry import inspect_model

            checks.extend(inspect_model(path, raw))
            text = ""
        else:
            return [result(key, State.UNKNOWN, ext, "supported parser", **base)]
        verified = frozenset()
        if required and ext == ".pdf" and _printed is not None:
            verified = _printed.verified(raw, page, required)
        elif required and ext == ".docx":
            from .word import printed_phrases

            try:
                verified = printed_phrases(raw, required)
            except Exception:
                # The package was readable, but this is no proof of visibility.
                verified = frozenset()
        elif required and ext == ".xlsx":
            # Keep row/column separators. Concealed or calculated text
            # cannot be joined to adjacent cells to manufacture a phrase.
            visible = "\n".join(
                "\t".join(
                    str(value)
                    if exposed(i, j) and value is not None and not isinstance(value, Formula)
                    else ""
                    for j, value in enumerate(row, 1)
                )
                for i, row in enumerate(rows, 1)
            ).casefold()
            verified = frozenset(s for s in required if isinstance(s, str) and s.casefold() in visible)
        searchable = ext in TABLE | TEXT | {".json"} and bool(text.strip())
        folded = text.casefold() if required and searchable else ""
        for section in required:
            supported = searchable and isinstance(section, str) and bool(section.strip())
            matched = section.casefold() in folded if supported else None
            observed = "searched reopened file"
            if matched and ext in {".pdf", ".docx", ".xlsx"}:
                if section not in verified:
                    matched = None
                    observed = "extracted text found, visibility unresolved"
                elif ext == ".pdf":
                    observed = f"visible text confirmed on page {page}"
                elif ext == ".xlsx":
                    observed = "literal text in visible worksheet cells"
                else:
                    observed = "body text and Word visibility styles agree"
            check(
                "/required/" + str(section),
                matched,
                observed,
                section,
            )
    except ImportError as exc:
        checks.append(result(key + "/parser", State.UNKNOWN, "package unavailable", exc.name, **base))
    except Exception as exc:
        # Corruption, unsafe archives and unsupported shapes never imply success.
        state = (
            State.UNKNOWN
            if any(s in str(exc) for s in ("exceed", "expansion", "unsupported", "encrypted"))
            else State.FAIL
        )
        checks.append(
            result(key + "/parse", state, type(exc).__name__, "readable requested format", **base)
        )
    return checks
