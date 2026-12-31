"""Cross-sheet references must stay within the same independently reopened workbook."""

import io
import zipfile

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.files import inspect_file

INPUT = "Survey's readings"
EXPECTED = {"B2": {"range": "Areas!C2:C3", "value": 20}}
FORMULA = "=SUM(Areas!C2:C3)"


def book(*, changes=None, cached=False, extra=False):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bill"
    ws.append(["ID", "Area"])
    ws.append(["T", FORMULA])
    ws.append(["Check", "=B2+Areas!C3"])
    ws = wb.create_sheet("Areas")
    ws.append(["ID", "Length", "Area"])
    ws.append(["A", "='Survey''s readings'!$B$2", "=B2*Widths!$B2"])
    ws.append(["B", "='Survey''s readings'!B3", "=B3*Widths!B$3"])
    for title, a, b in ((INPUT, 3, 2), ("Widths", 4, 4), ("Old", 12, 8)):
        tab = wb.create_sheet(title)
        tab.append(["ID", "Value", "Old"])
        tab.append(["A", a, a])
        tab.append(["B", b, b])
    if extra:
        wb.create_sheet("Unrelated")["XFD10"] = 1
    for (tab, cell), value in (changes or {}).items():
        wb[tab][cell] = value
    out = io.BytesIO()
    wb.save(out)
    wb.close()
    if not cached:
        return out.getvalue()
    # Change the cache directly. A displayed 20 must never override real inputs.
    altered = io.BytesIO()
    with zipfile.ZipFile(out) as src, zipfile.ZipFile(altered, "w") as dst:
        for item in src.infolist():
            data = src.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                assert b"</f><v></v>" in data
                data = data.replace(b"</f><v></v>", b"</f><v>20</v>", 1)
            dst.writestr(item, data)
    return altered.getvalue()


def check(spec=EXPECTED, *, sheet="Bill", **kwargs):
    return inspect_file("cost.xlsx", book(**kwargs), sheet=sheet, formulas=spec)[-1]


def test_sheet_chains_recompute_from_the_right_cells_and_ignore_unrelated_tabs():
    for name in ("", "Bill"):
        assert check(sheet=name, extra=True).state == State.PASS
    assert check({"B3": {"expression": "=B2+Areas!C3", "value": 28}}).state == State.PASS
    assert (
        check({"B2": {"expression": "='Survey''s readings'!B2", "value": 3}}, sheet="Areas").state
        == State.PASS
    )


@pytest.mark.parametrize(
    "formula",
    ["=SUM(areas!$C$2:$C$3)", "=SUM('Areas'!C2:C3)", "=sum(AREAS!C2:C3)"],
)
def test_reference_normalization_preserves_sheet_identity(formula):
    assert check(changes={("Bill", "B2"): formula}).state == State.PASS


@pytest.mark.parametrize(
    "tab,cell,replace",
    [
        (INPUT, "B2", 33),
        (INPUT, "B3", "2"),
        ("Widths", "B3", 0.4),
        ("Widths", "B3", True),
        ("Widths", "B3", None),
        ("Areas", "C2", "=B2*Widths!B2*10"),
        ("Areas", "B2", "=Bill!B2"),
        ("Bill", "B2", "=SUM(Old!C2:C3)"),
        ("Bill", "B2", "=SUM(Areas!C3:C3)"),
        ("Bill", "B2", 20),
        ("Areas", "B2", "='aReAs'!B2"),
        ("Areas", "B2", "=Widths!B2/0"),
    ],
)
def test_stale_cache_cannot_mask_wrong_sources_ranges_or_recursion(tab, cell, replace):
    assert check(changes={(tab, cell): replace}, cached=True).state == State.FAIL


@pytest.mark.parametrize(
    "formula",
    [
        "=[Other.xlsx]Areas!B3",
        "='[Other.xlsx]Rates'!B22",
        "=Missing!A1",
        "=SUM(Widths:Old!B2:B3)",
        "=SUM(Areas!C2:Old!C3)",
        "='Blank Tab'!B2",
        '=INDIRECT("Areas!C2")',
        "=SUM(Areas!C:C)",
        "=SUM(Areas!C2:C300000)",
        "=SUM(Areas!A1:XFD1048576)",
        "=XFE1",
        "=A1048577",
        "=Unrelated!XFD10",
    ],
)
def test_unsupported_references_are_never_passes(formula):
    expected = {"B2": {"expression": formula, "value": 20}}
    actual = check(expected, changes={("Bill", "B2"): formula}, extra=True)
    assert actual.state == State.UNKNOWN


def test_nested_wrong_reference_even_when_answer_coincides():
    spec = {"B2": {"expression": "='Survey''s readings'!B2", "value": 3}}
    result = check(spec, sheet="Areas", changes={("Areas", "B2"): "='Survey''s readings'!C2"})
    assert result.state == State.FAIL


def test_checks_attach_to_the_selected_sheet_and_share_a_work_budget(monkeypatch):
    from axiom.checks import formulas

    good = check()
    assert "Bill!B2" in good.key and good.evidence == ("cost.xlsx#Bill!B2",)
    assert check({}).state == State.UNKNOWN
    monkeypatch.setattr(formulas, "MAX_CELLS", 28)
    # Each tab fits individually. The transitive dependency set does not.
    assert check().state == State.UNKNOWN


def test_missing_sheet_does_not_poison_independent_checks_and_identical_cells_are_distinct():
    specs = {
        "B2": {"expression": "=Unknown!B2", "value": 20},
        "B3": {"expression": "=Areas!C2-Widths!B2", "value": 8},
    }
    changes = {("Bill", name): spec["expression"] for name, spec in specs.items()}
    checks = inspect_file("cost.xlsx", book(changes=changes), sheet="Bill", formulas=specs)
    assert [c.state for c in checks[-2:]] == [State.UNKNOWN, State.PASS]


def test_titles_with_currency_or_punctuation_are_not_aliased_by_reference_parsing():
    wb = openpyxl.Workbook()
    wb.active["A1"] = "='Bid$! total'!$A$1+'Bid! total'!A1"
    wb.create_sheet("Bid$! total")["A1"] = 12
    wb.create_sheet("Bid! total")["A1"] = 8
    out = io.BytesIO()
    wb.save(out)
    checks = inspect_file(
        "cost.xlsx",
        out.getvalue(),
        formulas={"A1": {"expression": wb.active["A1"].value, "value": 20}},
    )
    wb.close()
    assert checks[-1].state == State.PASS
