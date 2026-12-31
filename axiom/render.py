"""Deterministic composition for linked tables and narrative claims."""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import replace
from pathlib import PurePosixPath

from . import worksheet
from .archive import pack, unpack
from .checks import State, result
from .checks.files import TABLE, inspect_file
from .checks.sources import Formula
from .evidence import Quantity, number

TOKEN = re.compile(
    r"\{\{([A-Za-z][A-Za-z0-9_]*)(?::(unit|revision|formula|as\([^(){}\r\n]{1,96}\)|(?:fixed)?[0-9]))?\}\}"
)


def citations(spec: dict) -> set[str]:
    if "members" in spec:
        return {key for child in spec["members"] for key in citations(child)}
    fields = TOKEN.findall(json.dumps([spec.get("rows"), spec.get("text")]))
    return {key for key, fmt in fields if fmt == "revision"} | {
        key for group in spec.get("common_issues", ()) for key in group
    }


def dependencies(spec: dict) -> tuple[str, ...]:
    if "members" in spec:
        return tuple(sorted({key for child in spec["members"] for key in dependencies(child)}))
    tokens = TOKEN.findall(json.dumps([spec.get("rows"), spec.get("text")]))
    return tuple(sorted({m[0] for m in tokens} | citations(spec)))


def display(q: Quantity, places: int | None = None, *, fixed: bool = False) -> str:
    """Pad decimals by default. Only explicit fixed formatting may discard digits."""
    if q.value is None:
        raise ValueError("unresolved quantity")
    v = format(q.value, "f")
    plain = v.rstrip("0").rstrip(".") if "." in v else v
    if places is None:
        return plain
    if not fixed:
        places = max(places, len(plain.partition(".")[2]))
    elif q.exact is not None:
        # Round once, ties to even. A rounded decimal proxy can sit on the
        # opposite side of a half-step from the exact value.
        scale = 10**places
        whole, tail = divmod(round(abs(q.exact) * scale), scale)
        sign = "-" if q.exact < 0 else ""
        return sign + str(whole) + (f".{tail:0{places}d}" if places else "")
    return f"{q.value:.{places}f}"


def material(spec: dict, facts: dict[str, Quantity]):
    ext = PurePosixPath(spec["path"]).suffix.lower()
    # A single issue number printed for a record must hold for every
    # operand, including one corrected independently during a later audit.
    for keys in spec.get("common_issues", ()):
        groups = {facts[k].revisions for k in keys}
        if len(groups) != 1 or len(next(iter(groups))) != 1:
            raise ValueError("record does not have a single governing issue")

    def fill(value, at=""):
        if type(value) in (int, float):
            number(value)
            return value
        if not isinstance(value, str):
            raise ValueError("templates use strings or numbers")
        link = spec.get("_links", {}).get(at)
        if link is not None:
            if not isinstance(link, worksheet.Link) or value != "{{" + link.key + ":formula}}":
                raise ValueError("worksheet binding changed")
            return link.formula

        def sub(m):
            q = facts[m[1]]
            fmt = m[2] or ""
            if fmt == "formula":
                raise ValueError("use {{result:formula}} as a whole linked XLSX cell")
            if fmt.startswith("as("):
                if ext != ".xlsx" or not TOKEN.fullmatch(value):
                    raise ValueError("use a converted variable as a whole numeric XLSX cell")
                return format(q.in_units(fmt[3:-1]), "f")
            if fmt == "unit":
                return q.unit
            if fmt == "revision":
                if not q.revisions:
                    raise ValueError("no verified revision for this input")
                return ", ".join(q.revisions)
            return display(q, int(fmt[-1]) if fmt else None, fixed=fmt.startswith("fixed"))

        text = TOKEN.sub(sub, value)
        if "{{" in text or "}}" in text:
            if ext != ".json":
                raise ValueError("unresolved template field")
        if ext == ".xlsx" and TOKEN.fullmatch(value) and not value.endswith((":unit}}", ":revision}}")):
            return float(number(text))
        return text

    if ext in TABLE:
        rows = spec["rows"]
        if (
            not isinstance(rows, list)
            or len(rows) > 5000
            or not rows
            or not all(isinstance(r, list) and 0 < len(r) <= 256 for r in rows)
            or sum(map(len, rows)) > 50000
        ):
            raise ValueError("empty or oversized table")
        if "_links" in spec:
            from openpyxl.utils import get_column_letter

            return [
                [fill(v, get_column_letter(j) + str(i)) for j, v in enumerate(r, 1)]
                for i, r in enumerate(rows, 1)
            ]
        return [[fill(v) for v in r] for r in rows]
    return fill(spec["text"])


def render(spec: dict, facts: dict[str, Quantity], previous: bytes | None = None) -> bytes:
    ext = PurePosixPath(spec["path"]).suffix.lower()
    if ext == ".zip" and "members" in spec:
        prior = unpack(previous) if previous else {}
        files = {}
        for child in spec["members"]:
            name = child["path"]
            # Carry over the original bytes, including incidental Office metadata,
            # when every dependent value still verifies against the new facts.
            if name in prior and all(c.state == State.PASS for c in verify(child, prior[name], facts)):
                files[name] = prior[name]
            else:
                files[name] = render(child, facts)
        return pack(files)
    body = material(spec, facts)
    if "template" in spec:
        from .workbook_template import render as fill_form

        return fill_form(spec, facts, body)
    if ext in {".csv", ".tsv"}:
        out = io.StringIO(newline="")
        csv.writer(out, delimiter="\t" if ext == ".tsv" else ",", lineterminator="\n").writerows(body)
        return out.getvalue().encode()
    if ext == ".xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter

        wb = Workbook()
        ws = wb.active
        ws.title = spec.get("sheet", "Schedule")
        ws.freeze_panes = "A2"
        if "_links" in spec:
            wb.calculation.calcMode = "auto"
            wb.calculation.fullCalcOnLoad = True
        for row in body:
            if any(
                isinstance(x, str)
                and not isinstance(x, Formula)
                and (x.startswith("=") or len(x) > 32767)
                for x in row
            ):
                raise ValueError("use linked calculations for numeric cells")
            ws.append(row)
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="143452")
        for col in range(1, ws.max_column + 1):
            ws.column_dimensions[get_column_letter(col)].width = min(
                65, 4 + max(len(str(r[col - 1])) for r in body if len(r) >= col)
            )
        out = io.BytesIO()
        wb.save(out)
        wb.close()
        if "_links" in spec:
            return worksheet.cache_new(out.getvalue(), worksheet.obligations(spec, facts))
        return out.getvalue()
    if ext == ".docx":
        from docx import Document

        doc = Document()
        for line in body.rstrip("\n").split("\n"):
            doc.add_paragraph(line)
        out = io.BytesIO()
        doc.save(out)
        return out.getvalue()
    if ext not in {".txt", ".md", ".json", ".html", ".tex", ".rst", ".py"}:
        raise ValueError("unsupported linked output format")
    return (body.rstrip("\n") + "\n").encode()


def verify(spec: dict, raw: bytes | None, facts: dict[str, Quantity]):
    if "members" in spec:
        path = spec["path"]
        try:
            files = unpack(raw or b"")
        except Exception:
            return inspect_file(path, raw, missing=raw is None)
        if set(files) != {m["path"] for m in spec["members"]}:
            return [
                result(
                    "package/" + path,
                    State.FAIL,
                    sorted(files),
                    "exact requested files",
                    outputs=(path,),
                )
            ]
        return [
            replace(c, key="package/" + path + "/" + c.key, outputs=(path,))
            for m in spec["members"]
            for c in verify(m, files[m["path"]], facts)
        ]
    value = material(spec, facts)
    if "template" in spec:
        from .checks.template import verify as check_form
        from .workbook_template import claims

        return check_form(
            spec,
            raw,
            claims(spec, facts, value),
            worksheet.obligations(spec, facts) if "_links" in spec else {},
        )
    kwargs = {"expected_rows": value} if isinstance(value, list) else {"expected_text": value}
    rules = worksheet.obligations(spec, facts) if "_links" in spec else None
    checks = inspect_file(
        spec["path"],
        raw,
        headers=spec.get("headers", ()),
        required=spec.get("required", ()),
        sheet=spec.get("sheet", ""),
        id_field=spec.get("id_field", ""),
        ids=spec.get("ids", ()),
        formulas=rules,
        **kwargs,
    )
    if rules and raw:
        checks.append(worksheet.check_cache(spec, raw, value, rules))
    return checks
