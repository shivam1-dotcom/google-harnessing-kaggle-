"""Reopen actual project bytes and validate structure, sections and critical rows."""

from __future__ import annotations

import ast
import io
import json
from pathlib import PurePosixPath
from time import perf_counter

from ..archive import unpack
from ..evidence import number
from . import Check, State, compare, result
from .formulas import check_formulas
from .sources import MAX_BYTES, document, rows_from, spreadsheet, table_records, unique_dict

TABLE = {".csv", ".tsv", ".xlsx"}
TEXT = {".txt", ".md", ".docx", ".html", ".pdf", ".tex", ".rst", ".py"}


def summary(raw: bytes, path: str, sheet: str = "", page: int = 1) -> dict:
    ext = PurePosixPath(path).suffix.lower()
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("empty or oversized")
    if ext in TABLE:
        rows = rows_from(raw, path, sheet)
        if not rows:
            raise ValueError("empty table")
        return {"rows": len(rows), "sample": rows[:25], "omitted_rows": max(0, len(rows) - 25)}
    if ext in TEXT:
        text = document(raw, path, page)
        return {"page": page, "text": text[:18000], "omitted_chars": max(0, len(text) - 18000)}
    if ext == ".json":
        return {"json": json.loads(raw, object_pairs_hook=unique_dict)}
    if ext == ".zip":
        files = unpack(raw)
        return {
            "files": len(files),
            "members": [[name, len(data)] for name, data in sorted(files.items())[:120]],
        }
    return {"bytes": len(raw), "unparsed": True}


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
            or (sheet or formulas)
            and ext != ".xlsx"
            or (members or exact_members)
            and ext != ".zip"
            or page != 1
            and ext != ".pdf"
        ):
            check("/applicability", None, ext, "compatible requested checks")
        if ext in TABLE:
            if ext == ".xlsx":
                actual_sheet, rows = spreadsheet(raw, sheet)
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
            if headers or ids or id_field:
                records = table_records(rows)
                if headers:
                    check("/headers", all(h in records[0] for h in headers), list(records[0]), headers)
                if id_field or ids:
                    name = id_field or str(rows[0][0])
                    found = [str(r[name]).strip() if r.get(name) is not None else "" for r in records]
                    check(
                        "/IDs",
                        bool(found)
                        and all(found)
                        and len(set(found)) == len(found)
                        and (not ids or set(found) == set(map(str, ids))),
                        found,
                        ids or "unique IDs",
                    )
            if expected_rows is not None:

                def equal(x, y):
                    if isinstance(y, (int, float)) and not isinstance(y, bool):
                        try:
                            return abs(number(x) - number(y)) <= max(
                                number("1e-12"), abs(number(y)) * number("1e-14")
                            )
                        except ValueError:
                            return False
                    return str(x if x is not None else "") == str(y)

                mismatches = []
                if len(rows) != len(expected_rows):
                    mismatches.append("row count")
                for i, (a, b) in enumerate(zip(rows, expected_rows, strict=False)):
                    if len(a) != len(b) or not all(equal(x, y) for x, y in zip(a, b, strict=True)):
                        mismatches.append(i + 1)
                check("/values", not mismatches, mismatches, "no changed rows")
            if formulas:
                checks.extend(check_formulas(path, rows, formulas))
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
            obj = json.loads(raw, object_pairs_hook=unique_dict, parse_constant=lambda s: number(s))
            text = raw.decode("utf-8-sig")
            check("", obj not in (None, {}, [], ""), type(obj).__name__, "populated JSON")
            if expected_text is not None:
                check(
                    "/values", obj == json.loads(expected_text), "decoded object", "exact expected data"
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
                checks.extend(inspect_file(path + "!" + name, files[name], **opts))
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
        for section in required:
            supported = ext in TABLE | TEXT | {".json"} and bool(text.strip())
            check(
                "/required/" + str(section),
                str(section).casefold() in text.casefold() if supported else None,
                "searched reopened file",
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
