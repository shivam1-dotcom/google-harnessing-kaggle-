"""Selected spreadsheet obligations must exercise numeric dependencies, not display text."""

import io

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.files import inspect_file
from tests.mutations import workbook, workbook_check


def schedule(changes=None):
    wb = openpyxl.Workbook()
    sht = wb.active
    sht.title = "Pours"
    sht.append(["ID", "Area [m2]", "Depth [m]", "Volume [m3]"])
    sht.append(["A", 20, 0.25, "=B2 * $C$2"])
    sht.append(["B", 10, 0.15, "=B3*C3"])
    sht.append(["Total", None, None, "=SUM($D$2:D3)"])
    sht.append(["Allowance", None, None, "=D4*(1+0.10)"])
    for cell, content in (changes or {}).items():
        sht[cell] = content
    result = io.BytesIO()
    wb.save(result)
    wb.close()
    return result.getvalue()


def read(specs, changes=None):
    return inspect_file("bill.xlsx", schedule(changes), sheet="Pours", formulas=specs)


DETAILS = {
    "D2": {"expression": "=B2*C2", "value": 5},
    "D3": {"expression": "=B3*C3", "value": 1.5},
    "D4": {"range": "D2:D3", "value": 6.5},
    "D5": {"expression": "=$D4 * (1 + 0.10)", "value": 7.15, "tolerance": 1e-8},
}


@pytest.mark.parametrize("fault", ["number as text", "formula as text", "hidden row"])
def test_structural_workbook_damage_has_a_specific_failure(fault):
    result = workbook_check(workbook(fault))
    assert any(c.state == State.FAIL for c in result), result


def test_nested_row_calculations_and_summary_use_actual_cells_and_ranges():
    result = read(DETAILS)
    assert len(result) == 6 and all(c.state == State.PASS for c in result)
    assert result[-1].observed.startswith("7.15")


@pytest.mark.parametrize(
    "cell,value",
    [
        ("B2", 200),
        ("C3", 0.015),
        ("D2", "=C2*B2"),
        ("D3", "=B2*C3"),
        ("D4", "=SUM(D2:D2)"),
        ("D5", 7.15),
        ("D4", "=D2+D3"),
    ],
)
def test_altered_cell_reference_constant_and_range_fail(cell, value):
    results = read(DETAILS, {cell: value})
    assert any(c.state == State.FAIL for c in results), results


@pytest.mark.parametrize(
    "unsupported",
    [
        "=SUM(E2:E3)",
        "=Other!B2",
        "=IF(B2>0,B2,0)",
        "=B2^2",
        "=B2^13",
        "=B2^0.5",
        "=ROUND(B2,0)",
        "=NOW()",
    ],
)
def test_unsupported_or_unseen_operand_is_unknown(unsupported):
    claim = {"D2": {"expression": unsupported, "value": 5}}
    result = read(claim, {"D2": unsupported})
    if unsupported == "=B2^2":
        # Powers now have an independent evaluator. Keep the original
        # disputed case and require a definitive verdict for known inputs.
        assert result[-1].state is State.FAIL, result
        correct = {"D2": {"expression": unsupported, "value": 400}}
        assert read(correct, {"D2": unsupported})[-1].state is State.PASS
        # The expression still cannot certify a value from an unseen source.
        result = read(claim, {"D2": unsupported, "B2": "=Other!B2"})
    assert result[-1].state is State.UNKNOWN, result


@pytest.mark.parametrize("invalid", ["=D3", "=D4", "=B2/0", "=1+#REF!"])
def test_cycle_reference_error_or_divide_by_zero_cannot_pass(invalid):
    results = read({"D4": DETAILS["D4"]}, {"D3": invalid})
    assert any(c.state == State.FAIL for c in results), results


@pytest.mark.parametrize("bad", [None, True, "5", "=5", "", "1.0E1"])
def test_missing_and_non_numeric_literal_cells_do_not_certify_a_total(bad):
    # A real formula '=5' computes 5 when the target only requires a SUM.
    rows = read({"D4": DETAILS["D4"]}, {"D2": bad})
    assert (rows[-1].state == State.PASS) == (bad == "=5")


def test_unreadable_specification_does_not_grant_a_pass():
    for spec in [
        {"value": 6.5},
        {"range": "D2:D3", "value": 6.5, "tolerance": -1},
        {"range": "D2:D3", "value": 6.5, "expression": "=SUM(D2:D3)"},
    ]:
        assert read({"D4": spec})[-1].state == State.UNKNOWN
