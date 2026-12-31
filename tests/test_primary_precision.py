"""Equality must survive the path from primary records to a saved claim."""

from decimal import Decimal, Inexact, localcontext
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.claims import audit_claim
from axiom.checks.sources import read_primary, resolve, verify_source
from axiom.evidence import Quantity, convert, describe, evaluate, evaluate_exact, exact_convert
from axiom.measurement import Operation
from tests.memory import project


def reading(x, label, age="A", prior=""):
    raw = (f"value,unit,revision,supersedes,status\n{x},{label},{age},{prior},approved\n").encode()
    return read_primary(raw, {"path": age + ".csv"})


@pytest.mark.parametrize("order", [False, True])
@pytest.mark.parametrize("power", [26, 41, 65, 83])
def test_nearby_distinct_documents_need_authority(order, power):
    v = 10**power
    a = reading(v, "kW")
    b = reading(v * 1000 + 1, "W", "B")
    c = reading(v * 1000, "W", "C")
    d = reading(v * 1000 + 1, "W", "B", "A")
    for other, expected in [(b, None), (c, v), (d, Decimal(f"{v}.001"))]:
        answer = resolve([a, other][::-1] if order else [a, other], "kW")
        assert answer.value == expected
        assert answer.state == (State.UNKNOWN if expected is None else State.PASS)


def test_fractional_scale_is_not_an_exact_rounded_claim():
    primary = reading(1, "m3/h")
    near = convert(1, "m3/h", "m3/s")
    assert Fraction(near) != Fraction(1, 3600)
    q = Quantity("flow", near, "m3/s", "m3/s")
    check, choice = verify_source(q, [primary], ("s.csv",))
    assert choice.exact == Fraction(1, 3600)
    assert check.state == State.FAIL
    assert check.observed != check.expected == "1/3600"
    other = reading(near, "m3/s", "B")
    assert resolve([primary, other], "m3/s").state == State.UNKNOWN


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("tail", ["", "." + "0" * 57 + "1"])
def test_tolerance_is_not_implicitly_rounded(sign, tail):
    q = Quantity("x", Decimal(str(sign) + tail), "m", "m", Decimal(1))
    check, _ = verify_source(q, [reading("0", "m")], ())
    assert check.state == (State.FAIL if tail else State.PASS)


def test_expression_keeps_small_residual_in_a_large_sum():
    facts = {
        "x": Quantity("x", Decimal("1e80"), "N", "N"),
        "y": Quantity("y", Decimal("0.003"), "N", "N"),
    }
    with localcontext() as ctx:
        ctx.prec = 6
        ctx.traps[Inexact] = True
        ctx.clear_flags()
        assert evaluate("(x+y)-x", facts, "N") == Decimal(".003")
        assert evaluate_exact("y / 7", facts, "N") == Fraction(3, 7000)
        assert describe(exact_convert(1, "m3/h", "L/s")) == Fraction(5, 18)
        assert convert(1, "ft", "mm") == Decimal("304.8")
        assert ctx.prec == 6 and not ctx.flags[Inexact]


def test_catalogue_preserves_caller_context_on_import():
    import runpy

    import axiom.evidence

    with localcontext() as ctx:
        ctx.prec = 4
        ctx.traps[Inexact] = True
        ctx.clear_flags()
        api = runpy.run_path(axiom.evidence.__file__)
        assert api["unit"]("km/h")[0] == Decimal("0.2777777777777777777777777778")
        assert not ctx.flags[Inexact]


def test_bounded_rational_expression_has_a_hard_work_limit():
    text = "1.00001"
    for _ in range(7):
        text = "(" + text + ") ** 4"
    with pytest.raises(ValueError, match="precision"):
        evaluate_exact(text, {}, "1")
    for exponent in (-91, 91):
        with pytest.raises(ValueError, match="extreme"):
            evaluate_exact(f"1e{exponent}", {}, "1")
    assert evaluate_exact("1e-45 * 1e-45", {}, "1") == Fraction(1, 10**90)
    with pytest.raises(ValueError, match="extreme"):
        evaluate_exact("1e-46 * 1e-45", {}, "1")


@pytest.mark.parametrize(
    "method,x,true,wrong",
    [
        ("m3/h", "3600", "1", "0.99999999999999999999999999"),
        ("psi", "0.00064516", "4.4482216152605", "4.44822161526049999999999999999"),
    ],
)
def test_exact_direct_unit_factors(method, x, true, wrong):
    op = Operation("convert", method, "Pa" if method == "psi" else "m3/s")
    assert Decimal(op.propose(Decimal(x)).decode()) == Decimal(true)
    assert op.valid(Decimal(x), Decimal(true))
    assert not op.valid(Decimal(x), Decimal(wrong))
    with pytest.raises(Inexact):
        op.propose(Decimal("1"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method,token,tol,accepted",
    [
        ("x * 3600", "1", "0", True),
        ("x * 3600", "1.000000000000000000000000000001", "0", False),
        ("x", "0.0002777777777777777777777777778", "0", False),
        ("x", "0.0002777777777777777777777777778", "1e-29", True),
    ],
)
async def test_source_rebound_in_other_units_keeps_printed_value(method, token, tol, accepted):
    files = {
        "/app/data.csv": b"value,unit\n1,m3/h\n",
        "/app/done.csv": f"value,unit\n{token},m3/s\n".encode(),
    }
    obj, _ = project(files, "Read data.csv. Write done.csv.", "E")
    review = await audit_claim(
        obj.io,
        inputs=[dict(key="x", unit="m3/s", sources=[dict(path="data.csv")])],
        output=dict(path="done.csv"),
        unit_label="m3/s",
        formula=method,
        tolerance=tol,
    )
    assert review.check.state == (State.PASS if accepted else State.FAIL)
    assert review.graph.nodes["x"].value == 1
    assert review.graph.nodes["x"].unit == "m3/h"
    if not accepted:
        assert review.check.expected != review.check.observed
