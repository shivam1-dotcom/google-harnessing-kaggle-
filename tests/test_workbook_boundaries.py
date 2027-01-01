"""Test worksheet expressions against generated arithmetic and actual file I/O."""

from decimal import Decimal
from fractions import Fraction
from itertools import product

import pytest

from axiom.checks import State
from axiom.checks.formulas import Sheet, check_formulas
from axiom.checks.sources import Formula
from tests.simulator import Evaluator, Model, call, server
from tests.test_workbook_math import inspect
from tests.test_workbook_span import FILES, TEXT, plan, reopen


@pytest.mark.parametrize(
    "canonical,altered,value",
    [
        ("=ABS(-4)", "=AB\u017f(-4)", 4),
        ("=SQRT(9)", "=\u017fQRT(9)", 3),
        ("=SUM(A1:B1)", "=\u017fUM(A1:B1)", 1),
        ("=SQRT(9)", "=SQ\nRT(9)", 3),
        ("=ABS(-4)", "=AB\rS(-4)", 4),
        ("=12", "=1\n2", 12),
        ("=400", "=4\n00", 400),
        ("=B1", "=B\n1", 4),
        ("=-A1", "=-A\r\n1", 3),
        ("=1E3", "=1\nE3", 1000),
        ("=1.0+1", "=1.\uff10+1", 2),
        ("=SQRT(4)", "=SQRT(\u0664)", 2),
        ("=1E-1", "=1E-\uff11", "0.1"),
        ("=2", "=\x002", 2),
    ],
)
def test_invalid_spelling_cannot_certify_an_expected_formula(canonical, altered, value):
    assert inspect(canonical, value).state is State.PASS
    assert inspect(canonical, value, actual=altered).state is not State.PASS
    assert inspect(altered, value).state is not State.PASS


@pytest.mark.parametrize("title", ["Δ offsets", "ß", "測量", "O'Brien", "A B", "A1"])
def test_quoted_sheet_names_keep_their_own_identity(title):
    label = title.replace("'", "''")
    expr = f"=SQRT('{label}'!A1^2+'{label}'!B1^2)"
    claim = {"C1": {"value": 5, "expression": expr}}
    grid = [[3, 4, Formula(expr)]]
    (result,) = check_formulas("data.xlsx", grid, claim, title=title)
    assert result.state is State.PASS
    (unavailable,) = check_formulas("data.xlsx", grid, claim, title="other")
    assert unavailable.state is State.UNKNOWN


def test_nearby_names_and_multiline_literals_remain_distinct():
    assert inspect("=SQRT(A1^2+B1^2)", 5, actual="=SQRT(\n A1^2 +\r\n B1^2\t)").state is State.PASS
    sheet = Sheet([[8]], title="SS")
    sheet.views["ß"] = [[5]]
    assert sheet.calculate("='ß'!A1+SS!A1", "").exact == 13
    rows = [[5, Formula("='source\nfile'!A1")]]
    (result,) = check_formulas(
        "data.xlsx", rows, {"B1": {"value": 5, "expression": "='source file'!A1"}}, title="source file"
    )
    assert result.state is not State.PASS


@pytest.mark.parametrize("n", [0, 1, 2, 3, 4, 7, 12])
def test_generated_exact_arithmetic_uses_excel_precedence(n):
    # Build the expression and its oracle separately. Never feed a saved
    # display value back into either calculation.
    for x, y in product([-4, -1, 1, 3], [1, 2, 5, 10]):
        grid = Sheet([[x, y]])
        x, y = Fraction(x), Fraction(y)
        for expr, expected in [
            (f"=-A1^{n}+B1", (-x) ** n + y),
            (f"=-(A1^{n})-B1", -(x**n) - y),
            (f"=-A1%^{n}*B1", (-x / 100) ** n * y),
            (f"=A1^-{n}/B1", x ** (-n) / y),
            (f"=A1^{n}^2", (x**n) ** 2),
            (f"=SQRT((A1/B1)^{n * 2})" if n <= 6 else f"=ABS((A1/B1)^{n})", abs((x / y) ** n)),
        ]:
            value = grid.calculate(expr, "")
            assert value.exact == expected
            assert value.floating == pytest.approx(float(expected), rel=1e-12, abs=0)


@pytest.mark.parametrize("factor", ["1.25", "0.1", "3", "1e-5"])
def test_pythagorean_components_with_an_independent_decimal_scale(factor):
    for a, b, c in [(3, 4, 5), (5, 12, 13), (8, 15, 17), (20, 21, 29), (11, 60, 61)]:
        scale = Decimal(factor)
        values = [[-a * scale, b * scale]]
        claim = "=SQRT(A1^2+B1^2)"
        expected = c * scale
        tol = expected * Decimal("1e-12")
        assert inspect(claim, expected, inputs=values, tolerance=tol).state is State.PASS
        assert inspect(claim, expected + scale, inputs=values, tolerance=tol).state is State.FAIL


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
async def test_reopen_revised_root_workbook_and_both_companions_on_disk(policy):
    script = [[call("linked_outputs", plan(), "calc")], "Files saved."]
    async with Model(script) as model, server(model, policy) as url:
        fixture = Evaluator(FILES, TEXT, model, real_storage=True)
        await fixture.run(url)
    reopen(fixture.memory.files, 5000, 1200, 13)
    for key, value in FILES.items():
        assert fixture.memory.files[key] == value
