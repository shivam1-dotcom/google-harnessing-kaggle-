"""A formula must be supported by the actual visible cells it consumed."""

import io
from zipfile import ZipFile

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.engineering import invariant
from axiom.checks.files import inspect_file
from axiom.checks.saved_results import SavedResults
from tests.memory import project
from tests.test_saved_formulas import BASE, IN, OUT, question, sample, table


def altered(raw, tab, axis):
    book = openpyxl.load_workbook(io.BytesIO(raw))
    try:
        ws = book[tab]
        if axis.startswith("hide "):
            coord = axis.split()[1]
            if coord.isdigit():
                ws.row_dimensions[int(coord)].hidden = True
            else:
                ws.column_dimensions[coord].hidden = True
        elif axis == "group":
            ws.column_dimensions.group("A", "C", hidden=True)
        elif axis == "defaults":
            ws.sheet_format.zeroHeight = True
        elif axis == "tab":
            ws.sheet_state = "hidden"
        else:
            assert axis == "visible"
        f = io.BytesIO()
        book.save(f)
        return f.getvalue()
    finally:
        book.close()


def package():
    book = openpyxl.Workbook()
    out = book.active
    out.title = "Review"
    out.append(["Span", "Old", "Reaction", "Total", "Other"])
    out.append([6.5, 5, "=D2/2", "=A2*Source!C4", "=B2*3"])
    out.append([None, None, None, "=SUM(D2:D2)"])
    src = book.create_sheet("Source")
    src["B2"] = 3
    src["B3"] = 5
    src["C4"] = "=SUM(B2:B3)"
    src["A5"] = "=B3"
    f = io.BytesIO()
    book.save(f)
    book.close()
    return f.getvalue()


def details(raw, reverse=False, expected=52):
    specs = {
        "D2": dict(expression="=A2*Source!C4", value=expected),
        "D3": dict(expression="=SUM(D2:D2)", value=52),
        "C2": dict(expression="=D2/2", value=26),
        "E2": dict(expression="=B2*3", value=15),
    }
    if reverse:
        specs = dict(reversed(list(specs.items())))
    checks = inspect_file("frame.xlsx", raw, sheet="Review", formulas=specs)
    result = {c.key.rsplit("!", 1)[-1]: c for c in checks if "/formula/" in c.key}
    assert result.keys() == specs.keys()
    return result


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize(
    "tab,axis,blocked",
    [
        ("Review", "hide A", ("D2", "D3", "C2")),
        ("Review", "hide B", ("E2",)),
        ("Review", "hide C", ("C2",)),
        ("Review", "hide D", ("C2", "D2", "D3")),
        ("Review", "hide 2", ("C2", "D2", "D3", "E2")),
        ("Review", "hide 3", ("D3",)),
        ("Review", "hide 4", ()),
        ("Review", "hide G", ()),
        ("Source", "hide B", ("C2", "D2", "D3")),
        ("Source", "hide C", ("C2", "D2", "D3")),
        ("Source", "hide 2", ("C2", "D2", "D3")),
        ("Source", "hide 3", ("C2", "D2", "D3")),
        ("Source", "hide 4", ("C2", "D2", "D3")),
        ("Source", "hide 5", ()),
        ("Source", "group", ("C2", "D2", "D3")),
        ("Source", "defaults", ("C2", "D2", "D3")),
        ("Source", "hide A", ()),
        ("Source", "tab", ("C2", "D2", "D3")),
        ("Source", "visible", ()),
    ],
)
def test_exact_formula_ancestry_including_cached_intermediates(tab, axis, blocked, reverse):
    checks = details(altered(package(), tab, axis), reverse)
    for key, check in checks.items():
        assert check.state == (State.UNKNOWN if key in blocked else State.PASS)
        if key in blocked:
            assert "hidden" in check.reason or "concealed" in check.reason
            assert check.evidence == ("frame.xlsx#Review!" + key,)


@pytest.mark.parametrize("axis", ["hide 2", "hide B", "hide C", "group", "defaults", "tab"])
def test_confirmed_arithmetic_disagreement_is_still_a_failure(axis):
    raw = altered(package(), "Source", axis)
    checks = details(raw, expected=53)
    assert checks["D2"].state == State.FAIL
    assert checks["D3"].state == State.UNKNOWN
    assert checks["E2"].state == State.PASS


def test_saved_number_and_visibility_use_one_xml_scan_per_worksheet(monkeypatch):
    calls = []
    read = SavedResults._read

    def traced(self, path):
        calls.append(path)
        return read(self, path)

    monkeypatch.setattr(SavedResults, "_read", traced)
    checks = details(altered(package(), "Source", "hide B"))
    assert len(calls) == len(set(calls)) == 2
    assert checks["C2"].state == State.UNKNOWN and checks["E2"].state == State.PASS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scope", ["hide 1", "hide 2", "hide 3", "hide A", "group", "hide B", "hide 4", "visible"]
)
@pytest.mark.parametrize("direct", [True, False])
async def test_saved_balance_and_source_claim_share_visibility(scope, direct):
    src = sample("=Readings!A3")
    raw = altered(src, "Readings", scope)
    expected = State.PASS if scope in {"hide B", "hide 4", "visible"} else State.UNKNOWN
    results = invariant(raw, OUT, **table())
    if expected == State.PASS:
        assert all(c.state == expected for c in results)
    else:
        assert any(c.state == State.UNKNOWN for c in results)
    app, m = project({IN: BASE, OUT: raw}, "Read input.txt and check balance.xlsx.", "D")
    app.io.parsed = {}
    for content, verdict in ((src, State.PASS), (raw, expected), (raw, expected), (src, State.PASS)):
        m.files[OUT] = content
        report = await audit_claim(app.io, **question(direct=direct))
        assert report.check.state == verdict
    assert not m.promoted


@pytest.mark.parametrize("tab,expected", [(1, {"C2", "D2", "D3", "E2"}), (2, {"C2", "D2", "D3"})])
@pytest.mark.parametrize("axis", ["row", "col", "default", "range"])
def test_stored_dimensions_can_conceal_cells_without_hidden_flag(tab, expected, axis):
    address = f"xl/worksheets/sheet{tab}.xml"
    original = package()
    result = io.BytesIO()
    with ZipFile(io.BytesIO(original)) as src, ZipFile(result, "w") as out:
        for entry in src.infolist():
            raw = src.read(entry)
            if entry.filename == address:
                key, replacement = {
                    "row": (b'<row r="2"', b'<row ht="0" r="2"'),
                    "col": (
                        b"<sheetData>",
                        b'<cols><col min="1" max="5" width="0"/></cols><sheetData>',
                    ),
                    "default": (b"<sheetFormatPr ", b'<sheetFormatPr defaultColWidth="0" '),
                    "range": (
                        b"<sheetData>",
                        b'<cols><col min="2" max="1" width="0"/></cols><sheetData>',
                    ),
                }[axis]
                assert raw.count(key) == 1
                raw = raw.replace(key, replacement)
            out.writestr(entry, raw)
    actual = details(result.getvalue())
    assert {k for k, c in actual.items() if c.state == State.UNKNOWN} == expected
    assert all(c.state != State.FAIL for c in actual.values())
