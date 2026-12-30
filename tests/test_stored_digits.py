"""The decision, including its precision requirement, belongs to the caller."""

import io
from fractions import Fraction
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from axiom.checks import State
from axiom.checks.engineering import invariant
from axiom.checks.files import inspect_file
from axiom.checks.recalculation import saved_reading
from axiom.checks.saved_results import SavedResults
from axiom.checks.sources import read_primary
from axiom.project import complete
from tests.test_saved_formulas import NS, OUT, sample, table

LOC = dict(path=OUT, sheet="Balance", field="in [kg/s]", match={"ID": "P-01"})
TINY = "3.50000000000000000001"


def change(raw, token, *, page=1, address="E2"):
    out = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as source, ZipFile(out, "w") as target:
        for entry in source.infolist():
            body = source.read(entry)
            if entry.filename == f"xl/worksheets/sheet{page}.xml":
                root = ET.fromstring(body)
                cell = next(c for c in root.iter(NS + "c") if c.get("r") == address)
                if token == "multiple":
                    ET.SubElement(cell, NS + "v").text = "3.5"
                else:
                    cell.find(NS + "v").text = token
                body = ET.tostring(root)
            target.writestr(entry, body)
    return out.getvalue()


def check(raw, *, expression="=E2-F2", expected="2.25", tolerance=0):
    spec = {"G2": dict(expression=expression, value=expected, tolerance=tolerance)}
    return inspect_file(OUT, raw, sheet="Balance", formulas=spec)[-1]


@pytest.mark.parametrize("token", [TINY, "349999999999999999999E-20"])
def test_inspect_both_sides_of_a_threshold(token):
    raw = change(sample(), token)
    warm = {}
    read = saved_reading(raw, LOC, cache=warm)
    assert read.computed.binary == Fraction("3.5")
    assert read.computed.exact == Fraction(token)
    assert read.computed.address == "Balance!E2"
    with pytest.raises(ValueError, match="precision"):
        read_primary(raw, LOC, cache=warm)
    assert check(raw).state == State.UNKNOWN
    assert (
        check(
            raw, expected="2.25000000000000000001" if token == TINY else "2.24999999999999999999"
        ).state
        == State.UNKNOWN
    )
    assert check(raw, expected="2.0").state == State.FAIL
    assert check(raw, tolerance="1e-20").state == State.PASS
    assert check(raw, tolerance="0.999999e-20").state == State.UNKNOWN
    # A net derived from the same input still balances, for either reading.
    assert complete(invariant(raw, OUT, **table(), tolerance=0))


@pytest.mark.parametrize("token", ["3.5000000000000000000", "35E-1", "+.35e+1"])
def test_equivalent_format_does_not_reduce_coverage(token):
    raw = change(sample(), token)
    assert check(raw).state == State.PASS
    assert read_primary(raw, LOC).value == Fraction("3.5")


@pytest.mark.parametrize("token", ["multiple", "3500e-4000", "9e701", "3.5" + "0" * 150])
def test_ambiguous_and_unbounded_literals_cannot_certify_a_formula(token):
    raw = change(sample(), token)
    assert check(raw).state == State.UNKNOWN
    with pytest.raises(ValueError):
        read_primary(raw, LOC)


def test_overlapping_dependencies_reuse_one_inspection_per_sheet(monkeypatch):
    loaded = []
    original = SavedResults._read

    def collect(self, path):
        loaded.append(path)
        return original(self, path)

    monkeypatch.setattr(SavedResults, "_read", collect)
    expr = "=Readings!A3"
    raw = change(sample(expr), TINY, page=2, address="A1")
    # Share the original cell through multiple memoized internal precedents.
    specs = {
        "A3": dict(expression="=A1-A2", value="2.25"),
        "A4": dict(expression="=A3+1", value="3.25"),
        "A5": dict(expression="=SUM(A3:A4)", value="5.5"),
        "A6": dict(expression="=A1-A1", value=0),
    }
    result = io.BytesIO()
    with ZipFile(io.BytesIO(raw)) as source, ZipFile(result, "w") as target:
        for entry in source.infolist():
            body = source.read(entry)
            if entry.filename.endswith("/sheet2.xml"):
                root = ET.fromstring(body)
                data = root.find(NS + "sheetData")
                for i in range(4, 7):
                    row = ET.SubElement(data, NS + "row", r=str(i))
                    cell = ET.SubElement(row, NS + "c", r=f"A{i}")
                    ET.SubElement(cell, NS + "f").text = specs[f"A{i}"]["expression"][1:]
                body = ET.tostring(root)
            target.writestr(entry, body)
    verdicts = inspect_file(OUT, result.getvalue(), sheet="Readings", formulas=specs)
    assert [v.state for v in verdicts[-4:]] == [State.UNKNOWN] * 3 + [State.PASS]
    assert len(loaded) == len(set(loaded)) == 1
    loaded.clear()
    assert check(raw, expression=expr).state == State.UNKNOWN
    assert len(loaded) == len(set(loaded)) == 2
