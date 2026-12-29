"""Saved-artifact negative controls. The worker never imports this module."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Callable
from dataclasses import dataclass

from axiom.checks import State
from axiom.checks.files import inspect_file
from tests.test_discipline import MUTATIONS, run


@dataclass(frozen=True)
class Pair:
    family: str
    fault: str
    clean: Callable
    broken: Callable


def workbook(fault=""):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Values" if fault != "wrong sheet" else "Other"
    ws.append(["ID", "Force [kN]" if fault != "bad units" else "Force [N]"])
    ws.append(["A", 5 if fault != "transposition" else 50])
    ws.append(["A" if fault == "duplicate ID" else "B", 12])
    if fault == "missing ID":
        ws["A3"] = None
    formula = {
        "short range": "=SUM(B2:B2)",
        "wrong reference": "=SUM(A2:A3)",
        "stale cache": "=SUM(B2:B2)",
    }.get(fault, "=SUM(B2:B3)")
    ws.append(["sum", formula])
    if fault == "number as text":
        ws["B2"] = "5"
    if fault == "formula as text":
        ws["B4"].data_type = "s"
    if fault in {"outside sum", "hidden row"}:
        ws.append(["C", 3])
    out = io.BytesIO()
    wb.save(out)
    raw = out.getvalue()
    if fault in {"stale cache", "hidden row"}:
        dest = io.BytesIO()
        with zipfile.ZipFile(out) as original, zipfile.ZipFile(dest, "w") as changed:
            for entry in original.namelist():
                b = original.read(entry)
                if entry.endswith("worksheets/sheet1.xml"):
                    if fault == "stale cache":
                        b = b.replace(b"</f><v></v>", b"</f><v>17</v>")
                        assert b"<v>17</v>" in b
                    else:
                        b = b.replace(b"A1:B5", b"A1:B4")
                        assert b"A1:B4" in b
                changed.writestr(entry, b)
        return dest.getvalue()
    if fault == "corrupt ZIP":
        return raw[: len(raw) // 2]
    return raw


def workbook_check(raw):
    return inspect_file(
        "schedule.xlsx",
        raw,
        sheet="Values",
        headers=["ID", "Force [kN]"],
        id_field="ID",
        ids=["A", "B", "sum"],
        formulas={"B4": {"range": "B2:B3", "value": 17}},
    )


def memo(missing=False):
    from docx import Document

    d = Document()
    d.add_heading("Design basis", level=1)
    if not missing:
        d.add_paragraph("Limitations")
    d.add_paragraph("Source: primary table, row A")
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def cases():
    for method, key, field, value, suffix in MUTATIONS:
        yield Pair(
            method,
            f"{key} {field} {value} {suffix}",
            lambda m=method: run(m),
            lambda m=method, k=key, f=field, v=value: run(m, (k, f, v)),
        )
    raw = workbook()
    for fault in [
        "wrong sheet",
        "bad units",
        "duplicate ID",
        "missing ID",
        "short range",
        "wrong reference",
        "outside sum",
        "stale cache",
        "transposition",
        "number as text",
        "formula as text",
        "hidden row",
        "corrupt ZIP",
    ]:
        yield Pair(
            "workbook",
            fault,
            lambda: workbook_check(raw),
            lambda err=fault: workbook_check(workbook(err)),
        )
    for name, good, bad, options in [
        (
            "memo.docx",
            memo(),
            memo(True),
            dict(required=["Design basis", "Limitations", "primary table"]),
        ),
        (
            "memo.md",
            b"Results\nSource A\n",
            b"Results\nSource B\n",
            dict(required=["Results", "Source A"]),
        ),
        ("record.json", b'{"number":1}', b'{"number":1,"number":3}', {}),
        (
            "inventory.csv",
            b"id,count\n1,5\n2,9\n",
            b"id,count\n1,5\n1,9\n",
            dict(id_field="id", ids=["1", "2"]),
        ),
        ("table.csv", b"id,value\nA,1\n", b"id,id\nA,1\n", dict(headers=["id", "value"])),
        ("truncated.txt", b"output", b"", {}),
        ("invalid.txt", b"output", b"\xff", {}),
    ]:
        yield Pair(
            "document",
            name,
            lambda p=name, b=good, o=options: inspect_file(p, b, **o),
            lambda p=name, b=bad, o=options: inspect_file(p, b, **o),
        )


def measure():
    rows = []
    for case in cases():
        clean = case.clean()
        bad = case.broken()
        rows.append(
            {
                "family": case.family,
                "mutation": case.fault,
                "clean_pass": bool(clean) and all(c.state == State.PASS for c in clean),
                "false_alarm": any(c.state == State.FAIL for c in clean),
                "detected": any(c.state == State.FAIL for c in bad),
                "unknown_bad": any(c.state == State.UNKNOWN for c in bad),
            }
        )
    return {
        "label": "synthetic saved-file and invariant controls",
        "paired_cases": len(rows),
        "detected": sum(r["detected"] for r in rows),
        "clean_passes": sum(r["clean_pass"] for r in rows),
        "false_alarms": sum(r["false_alarm"] for r in rows),
        "rows": rows,
    }


if __name__ == "__main__":
    print(json.dumps(measure(), indent=2))
