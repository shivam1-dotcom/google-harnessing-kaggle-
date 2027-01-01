"""Selected engineering workbook cells with exact, independent expectations."""

from decimal import Decimal
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.formulas import Sheet, check_formulas
from axiom.checks.sources import Formula

BOOK = "/app/lengths.xlsx"


def inspect(text, value, *, actual=None, tolerance=0, inputs=None):
    rows = inputs if inputs is not None else [[-3, 4], [5, -12]]
    grid = [[*rows[0], Formula(actual or text)], *rows[1:]]
    (check,) = check_formulas(
        BOOK, grid, {"C1": dict(expression=text, value=value, tolerance=tolerance)}
    )
    return check


@pytest.mark.parametrize(
    "formula,want",
    [
        ("=ABS(A1)", 3),
        ("=SQRT(A1^2+B1^2)", 5),
        ("=SQRT((A2*A2)+(B2*B2))", 13),
        ("=sqrt(ABS(B2-4))", 4),
        ("=ABS(MIN(A1:B2))", 12),
        ("=SQRT(SUMPRODUCT(A1:B1,A1:B1))", 5),
        ("=ABS(SUM(A1:B2))", 6),
        ("=SQRT(1/16)", "0.25"),
        ("=SQRT((A1*B1)^2)", 12),
        ("=SQRT(ABS(0))", 0),
        ("=SQRT(ABS(B2)/A1*-3/3+5)", 3),
        ("=ABS(+A1/2)*8", 12),
        ("=SQRT(SQRT(81))", 3),
        ("=25%*B1", 1),
        ("=1+2%", "1.02"),
        ("=100*(1-17.5%)", "82.5"),
        ("=ABS(A1+B1)%", "0.01"),
        ("=(B1*25)%", 1),
        ("=2^3^2", 64),
        ("=2^(3^2)", 512),
        ("=-2^2", 4),
        ("=-(2^2)", -4),
        ("=-B1^2", 16),
        ("=(-B1)^2", 16),
        ("=B1^-2", "0.0625"),
        ("=B1^-2*B1^2", 1),
        ("=-50%^2", "0.25"),
        ("=SQRT(B1)^2", 4),
        ("=A1^0", 1),
        ("=SQRT(B1)+2^3*3-6/2", 23),
        ("=-(B1-B2)/(2^2)", -4),
        ("=A1--B1", 1),
        ("=500*2.5%+1", "13.5"),
        ("=A1^2+B1^2/4", 13),
        ("=(5^2-4^2)^2", 81),
        ("=SQRT(3^2+4^2)*2+(-1)", 9),
    ],
)
def test_exact_expression_and_binary_sensitivity(formula, want):
    claim = inspect(formula, want, tolerance="1e-12")
    assert claim.state == State.PASS
    assert Fraction(claim.observed) == Fraction(want)
    assert inspect(formula, Decimal(want) + 1, tolerance="1e-12").state == State.FAIL


@pytest.mark.parametrize(
    "formula",
    [
        "=SQRT(-1)",
        "=SQRT(A1)",
        "=SQRT(-B1)",
        "=ABS(1/0)",
        "=SQRT(C1^2)",
        "=ABS(C1)",
        "=A1/(B1-4)%",
        "=(B1-4)^-1",
        "=ABS(#REF!)",
        "=SQRT(A1/0)",
    ],
)
def test_mathematical_failures_and_loops(formula):
    assert inspect(formula, 0).state == State.FAIL


@pytest.mark.parametrize(
    "formula",
    [
        "=ABS()",
        "=SQRT()",
        "=ABS(1,2)",
        "=SQRT(A1:B1)",
        "=ABS(A1:B2)",
        "=SQRT(2)",
        "=SQRT(A1^2+A2^2)",
        "=SQRT(2)*SQRT(2)",
        "=2^99",
        "=2^-99",
        "=2^0.5",
        "=0^0",
        "=2^(3/2)",
        "=A1^",
        "=3 4",
        "=+(2+)",
        "=ABS(-)",
        "=A1()",
        "=ABS(2)SQRT(4)",
        "=A1(B1)",
        "=2**3",
        "=2^^3",
        "=%2",
        "=SUM(A1:B2,2)",
        "=1+TRUE",
        "=XLOOKUP(1,A1:B2)",
        "=ROUND(A1,1)",
        "=SQRT('missing'!B1)",
        "='[other.xlsx]Data'!A1^2",
        "=SQRT(2^999999)",
        "=SQRT(" + "1+" * 70 + "1)",
    ],
)
def test_outside_audited_subset_keeps_uncertainty(formula):
    assert inspect(formula, 0, tolerance=1000).state == State.UNKNOWN


@pytest.mark.parametrize(
    "expected,other",
    [
        ("=ABS(A1)", "=-A1"),
        ("=SQRT(B1^2)", "=B1"),
        ("=100*A1%", "=A1"),
        ("=A1^2", "=A1*A1"),
        ("=SQRT(A1^2+B1^2)", "=ABS(A2)"),
        ("=-(B1^2)", "=-B1^2"),
    ],
)
def test_equal_value_cannot_authorize_a_different_method(expected, other):
    assert inspect(expected, 0, actual=other, tolerance=1000).state == State.FAIL


def test_rational_and_binary_routes_survive_across_cells():
    sheet = Sheet([[1, 3, Formula("=A1/B1"), Formula("=SQRT(C1^2)"), Formula("=ABS(-D1)*3")]])
    assert sheet.value(("", 1, 4)).exact == Fraction(1, 3)
    assert sheet.value(("", 1, 5)).exact == 1
    # A lost digit in floating point makes a nonnegative exact radicand
    # negative. It cannot be treated as a successful cross-check.
    x = "=SQRT((10000000000000000+1-10000000000000000)-1)"
    assert inspect(x, 0).state == State.UNKNOWN
