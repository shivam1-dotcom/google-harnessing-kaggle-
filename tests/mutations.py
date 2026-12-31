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
    target: str

    def detected(self, checks):
        # CAD pair keys end in runtime element identifiers. Everything else
        # must match a complete final path component or ordered suffix.
        def intended(key):
            if self.target.endswith("/"):
                return key.startswith(self.target) and len(key) > len(self.target)
            return key == self.target or key.endswith("/" + self.target)

        return any(c.state == State.FAIL and intended(c.key) for c in checks)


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
            suffix,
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
            {
                "wrong sheet": "parse",
                "bad units": "headers",
                "duplicate ID": "IDs",
                "missing ID": "IDs",
                "outside sum": "IDs",
                "hidden row": "IDs",
                "corrupt ZIP": "parse",
            }.get(fault, "formula/Values!B4"),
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
            {
                "memo.docx": "required/Limitations",
                "memo.md": "required/Source A",
                "inventory.csv": "IDs",
                "truncated.txt": "file/truncated.txt",
            }.get(name, "parse"),
        )
    yield from engineering_pairs()


def engineering_pairs():
    from axiom.checks.engineering import invariant
    from axiom.checks.geometry import model_report
    from tests.prisms import pair_file
    from tests.test_accumulation import TIME, arguments, audit
    from tests.test_balance import BASE, checked
    from tests.test_feeder import OPTIONS
    from tests.test_feeder import workbook as schedule
    from tests.test_setbacks import model

    for fault, changes, target in (
        ("reversed trapezoid", {4: -5, 5: -1}, "moment"),
        ("reversed couple", {8: -1.5}, "moment"),
        ("shifted point", {6: 3}, "moment"),
        ("short left reaction", {9: 5}, "vertical"),
        ("coincident supports", {1: 2}, "range"),
    ):
        broken = [changes.get(i, v) for i, v in enumerate(BASE)]
        yield Pair(
            "support actions",
            fault,
            lambda: checked(BASE),
            lambda b=broken: checked(b),
            "LC3/" + target,
        )

    def feeder(**overrides):
        return invariant(schedule(**overrides), **OPTIONS)

    for field, value, target in (
        ("phases", 1, "range"),
        ("current", 19, "current"),
        ("length", 90, "drop"),
        ("r", 1.9, "drop"),
        ("x", 0, "drop"),
        ("limit", 2.062499999, "limit"),
        ("ampacity", 26, "derated"),
    ):
        yield Pair(
            "balanced feeder",
            field,
            feeder,
            lambda k=field, v=value: feeder(**{k: v}),
            "A03/" + target,
        )
    for field, good, bad, target in [
        ("factor", "=4/5", "=3/4", "derated"),
        ("drop", "=8+1/4", "=8+1/3", "drop"),
    ]:
        yield Pair(
            "calculated feeder",
            field,
            lambda k=field, v=good: feeder(**{k: v}),
            lambda k=field, v=bad: feeder(**{k: v}),
            "A03/" + target,
        )
    for name, old, new, target in (
        ("lost sign", b"-8,11", b"8,11", "delta/p3"),
        ("wrong initial value", b"0,0,3", b"0,0,0", "delta/p1"),
        ("repeated time", b"p2,5", b"p2,2", "order/p2"),
    ):
        assert old in TIME
        altered = TIME.replace(old, new)
        yield Pair("signed accumulation", name, audit, lambda b=altered: audit(b), target)

    def wrong_scale():
        columns = arguments()["columns"]
        columns["rate"] = "net [W]"
        return audit(TIME.replace(b"[kW]", b"[W]"), columns=columns)

    yield Pair("signed accumulation", "mixed scale", audit, wrong_scale, "delta/p1")

    def setback(kind=""):
        raw, pair = model(kind)
        return model_report("site.dxf", raw, setbacks=[pair])[1]

    def gap(distance):
        raw, pair = pair_file((0, distance, 0), angle=38)
        return model_report("parts.ifc", raw, clearances=[dict(pair, minimum_m=0.4)])[1]

    yield Pair("site setback", "moved", setback, lambda: setback("moved"), "cad/site.dxf/setback/")
    yield Pair("IFC clearance", "moved", lambda: gap(1), lambda: gap(0.24), "cad/parts.ifc/clearance/")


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
                "target": case.target,
                "detected": case.detected(bad),
                "unknown_bad": any(c.state == State.UNKNOWN for c in bad),
            }
        )
    return {
        "label": "synthetic saved-file and invariant controls",
        "paired_cases": len(rows),
        "detected": sum(r["detected"] for r in rows),
        "missed": sum(not r["detected"] for r in rows),
        "clean_passes": sum(r["clean_pass"] for r in rows),
        "false_alarms": sum(r["false_alarm"] for r in rows),
        "rows": rows,
    }


def main() -> int:
    report = measure()
    print(json.dumps(report, indent=2))
    total = report["paired_cases"]
    return int(not total or report["clean_passes"] != total or report["detected"] != total)


if __name__ == "__main__":
    raise SystemExit(main())
