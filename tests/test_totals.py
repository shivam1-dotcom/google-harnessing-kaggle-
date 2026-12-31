"""Calculation and reproducibility have separate roles in a workbook check."""

import io
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.files import inspect_file
from axiom.checks.formulas import Sheet, check_formulas
from axiom.checks.sources import Formula
from axiom.worksheet import values


def inspect(entries, formula, expected, *, tolerance=0, cross=False):
    book = openpyxl.Workbook()
    destination = book.active
    destination.title = "Result"
    original = book.create_sheet("Grid") if cross else destination
    for i, entry in enumerate(entries, 1):
        original[f"A{i}"] = entry
    destination["B1"] = formula
    buffer = io.BytesIO()
    book.save(buffer)
    book.close()
    tests = {"B1": {"expression": formula, "value": expected, "tolerance": tolerance}}
    return inspect_file("review.xlsx", buffer.getvalue(), sheet="Result", formulas=tests)[-1]


@pytest.mark.parametrize("scale", [10**18, 10**35, 10**64])
@pytest.mark.parametrize("cross", [False, True])
def test_loss_in_sum_is_distinct_from_a_false_obligation(scale, cross):
    formula = "=SUM(Grid!A1:A3)" if cross else "=SUM(A1:A3)"
    lost = [scale, 1, -scale]
    unstable = inspect(lost, formula, 1, cross=cross)
    assert unstable.state == State.UNKNOWN and "binary64" in unstable.reason
    wrong = inspect(lost, formula, 0, cross=cross)
    assert wrong.state == State.FAIL and wrong.observed == "1"
    ordered = inspect([scale, -scale, 1], formula, 1, cross=cross)
    assert ordered.state == State.PASS


@pytest.mark.parametrize("d", [3, 7, 11, 27, 37])
def test_intermediate_decimals_never_replace_ratios(d):
    grid = [[1], [d], [Formula("=A1/A2")], [Formula("=A3*A2")]]
    with localcontext() as ctx:
        ctx.prec = 6
        ctx.traps[Inexact] = True
        ctx.clear_flags()
        sheet = Sheet(grid)
        assert sheet.value(("", 3, 1)).exact == Fraction(1, d)
        assert sheet.value(("", 4, 1)).exact == 1
        assert not any(ctx.flags.values())
    reading = inspect([1, d, "=A1/A2"], "=A3*A2", 1, tolerance="1e-12")
    assert reading.state == State.PASS


def test_claiming_a_rounded_ratio_needs_a_tolerance():
    rounded = "0.3333333333333333333333333333"
    assert inspect([1, 3], "=A1/A2", rounded).state == State.FAIL
    assert inspect([1, 3], "=A1/A2", rounded, tolerance="1e-12").state == State.PASS
    assert inspect([0.1, 0.2], "=A1+A2", "0.3").state == State.UNKNOWN
    assert inspect([0.1, 0.2], "=A1+A2", "0.3", tolerance="1e-12").state == State.PASS


def test_exact_and_floating_zero_denominators_are_distinguished():
    terms = [1e60, 1, -1e60]
    target = "=1/(A1+A2+A3)"
    result = inspect(terms, target, 1)
    assert result.state == State.UNKNOWN and "undefined" in result.reason
    assert inspect(terms, target, 0).state == State.FAIL
    assert inspect([1e60, 0, -1e60], target, 1).state == State.FAIL
    grid = [[v] for v in terms] + [[Formula(target)]]
    with pytest.raises(ValueError, match="unstable"):
        values(grid, {"A4": {"value": Decimal(1), "tolerance": Decimal(0)}})


def test_range_can_cancel_at_intermediate_precision_limits():
    row = [Decimal("1e90")] * 12 + [Decimal("-1e90")] * 12 + [Decimal("0.5")]
    grid = [[x] for x in row] + [[Formula("=SUM(A1:A25)")]]
    assert Sheet(grid).value(("", 26, 1)).exact == Fraction(1, 2)


def test_rational_expansion_is_bounded_even_when_magnitude_is_ordinary():
    grid = [[Formula("=1.00000000000000000001")]]
    for i in range(1, 10):
        grid.append([Formula(f"=A{i}*A{i}")])
    result = check_formulas("out.xlsx", grid, {"A10": {"expression": "=A9*A9", "value": 1}})
    assert result[0].state == State.UNKNOWN
    sheet = Sheet(grid)
    with pytest.raises(ValueError, match="precision"):
        sheet.value(("", 10, 1))
    assert not sheet.stack


def test_a_whole_range_with_many_inputs_cannot_evade_dependency_budget():
    grid = [[i] for i in range(1000)] + [[Formula("=SUM(A1:A1000)")]]
    sheet = Sheet(grid)
    sheet.fuel = 100
    with pytest.raises(ValueError, match="budget"):
        sheet.value(("", 1001, 1))
    assert not sheet.stack
