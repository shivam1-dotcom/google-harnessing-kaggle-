"""Reopen complete reductions, keeping row and column identity for paired arrays."""

from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.formulas import Broken, CellValue, Sheet, check_formulas
from axiom.checks.sources import Formula
from tests.test_formulas import read


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("=SUMPRODUCT(B2:B3,C2:C3)", 6.5),
        ("=SUMPRODUCT(B2:C3,B2:C3)", 500.085),
        ("=AVERAGE(D2:D3)", 3.25),
        ("=MAX(D2:D3)", 5),
        ("=min(D2:D3)", 1.5),
        ("=max(D2:D3)-min(D2:D3)", 3.5),
        ("=SUMPRODUCT($B$2:B3,C2:C3)+AVERAGE(D2:D3)*2", 13),
    ],
)
def test_saved_reductions_against_independent_numeric_obligations(expression, expected):
    spec = {"D4": {"expression": expression, "value": expected, "tolerance": 1e-10}}
    ok = read(spec, {"D4": expression})
    assert all(c.state == State.PASS for c in ok)
    # Both items influence all of these expressions. Use a large change so
    # the maximum and minimum also switch.
    altered = read(spec, {"D4": expression, "B3": 80, "B2": 3})
    assert any(c.key.endswith("!D4") and c.state == State.FAIL for c in altered)


def test_equal_value_cannot_mask_a_different_reference_or_method():
    spec = {"D4": {"expression": "=MAX(D2:D3)", "value": 5}}
    for alternative in ("=MAX(D2:D2)", "=MIN(D2:D3)", "=AVERAGE(D2:D3)", "=B2*C2"):
        checks = read(spec, {"D4": alternative, "D3": "=D2"})
        assert any(c.key.endswith("!D4") and c.state == State.FAIL for c in checks)


@pytest.mark.parametrize(
    "expression",
    [
        "=MAX(A1)",
        "=AVERAGE(A1:A2,B1:B2)",
        "=SUMPRODUCT(A1:B1,A1:A2)",
        "=SUMPRODUCT(A1:A2)",
        "=SUMPRODUCT(A1:A2,2)",
        "=SUMPRODUCT(A1:A2,B1:B2,3)",
        "=SUMPRODUCT(A1:A2*B1:B2)",
        "=SUMPRODUCT(A1:A2;B1:B2)",
        "=SUMPRODUCT(A2:A1,B2:B1)",
        "=MAX(A1:XFD1048576)",
        "=MAX('[other.xlsx]Plot'!A1:A2)",
        "=MEDIAN(A1:A2)",
    ],
)
def test_unsupported_operations_cannot_become_numeric_evidence(expression):
    checks = check_formulas(
        "load.xlsx",
        [[2, 3, Formula(expression)], [4, 5, None]],
        {"C1": {"expression": expression, "value": 0}},
    )
    assert [c.state for c in checks] == [State.UNKNOWN]


@pytest.mark.parametrize("bad", [None, False, "1", Formula("=C1"), Formula("=1/0")])
@pytest.mark.parametrize("method", ["MIN", "MAX", "AVERAGE", "SUMPRODUCT"])
def test_each_entry_is_checked_even_when_the_limit_would_not_change(method, bad):
    expression = "=SUMPRODUCT(A1:A2,B1:B2)" if method == "SUMPRODUCT" else f"={method}(B1:B2)"
    sheet = Sheet([[0, bad, Formula(expression)], [1, 4, None]])
    with pytest.raises(Broken):
        sheet.value(("", 1, 3))
    assert not sheet.stack


def test_fuel_counts_repeated_visits_but_shape_mismatch_does_no_reads():
    a = Sheet([[1, 2], [3, 4]])
    limit = a.fuel
    with pytest.raises(ValueError, match="same shape"):
        a.calculate("=SUMPRODUCT(A1:A2,A1:B1)", "")
    assert a.fuel == limit and not a.values
    a.fuel = 8
    assert a.calculate("=SUMPRODUCT(A1:B2,A1:B2)", "") == CellValue(Fraction(30), 30.0)
    assert a.fuel == 0
    with pytest.raises(ValueError, match="budget"):
        a.calculate("=MIN(A1:A2)", "")


def test_extrema_keep_exact_and_rounded_winners_independent():
    # The first mathematical result is 1 but the floating route loses a unit.
    sheet = Sheet([[Formula("=(1E20+1)-1E20"), 0.5]])
    hi = sheet.calculate("=MAX(A1:B1)", "")
    lo = sheet.calculate("=MIN(A1:B1)", "")
    assert hi == CellValue(Fraction(1), 0.5)
    assert lo == CellValue(Fraction(1, 2), 0.0)
    assert hi.agrees(1, 0) is None
    assert lo.agrees(0.5, 0) is None
