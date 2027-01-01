"""Exact dimensioned radicals and source-bound replay."""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.checks.arithmetic import evaluate_terms
from axiom.evidence import Quantity, evaluate_exact, expression, same_expression
from tests.memory import project
from tests.test_derivations import set_value, validate
from tests.test_quantity_contract import accept, offer

ORIGINAL = {"u": (Fraction(-3), "m"), "v": (Fraction(400), "cm")}
BASE = "Read offsets.txt. Compute length = sqrt(u**2 + v**2). Write only the number in mm to span.txt."
SOURCE = {"/app/offsets.txt": b"u: -3 m\nv: 400 cm\n"}


def quantities(raw):
    return {k: Quantity(k, None, unit, unit).with_exact(amount) for k, (amount, unit) in raw.items()}


@pytest.mark.parametrize(
    "formula,source,target,want",
    [
        ("sqrt(u ** 2 + v ** 2)", ORIGINAL, "mm", 5000),
        ("sqrt((-u)**2 + v**2) / 3", ORIGINAL, "cm", Fraction(500, 3)),
        ("-sqrt (u*u)", {"u": ORIGINAL["u"]}, "cm", -300),
        ("sqrt(v**4)**2", {"v": ORIGINAL["v"]}, "m2", None),
        ("sqrt(sqrt(u**4))", {"u": ORIGINAL["u"]}, "m", 3),
        ("sqrt(1 / u**2) * u", {"u": ORIGINAL["u"]}, "1", -1),
        ("sqrt(t)", {"t": (Fraction(0), "mm2")}, "ft", 0),
        ("sqrt(s)", {"s": (Fraction(169, 121), "mm2")}, "m", Fraction(13, 11000)),
        ("sqrt(a * a / 16)", {"a": (Fraction(3, 7), "kW")}, "W", Fraction(750, 7)),
        ("sqrt(f**2 + g**2)", {"f": (Fraction(3000), "N"), "g": (Fraction(4), "kN")}, "N", 5000),
        ("sqrt(z**2)", {"z": (Fraction(65), "%")}, "%", 65),
        ("sqrt(x**2)", {"x": (Fraction(125, 1000), "m/s")}, "km/h", Fraction(9, 20)),
        ("sqrt * sqrt", {"sqrt": (Fraction(3), "cm")}, "mm2", 900),
        ("2 + sqrt((u / u)**2)**-2", {"u": ORIGINAL["u"]}, "1", 3),
        ("sqrt(a**2)", {"a": (Fraction(10**36 + 1, 10**36), "m")}, "m", Fraction(10**36 + 1, 10**36)),
    ],
)
def test_two_routes_preserve_exact_magnitudes(formula, source, target, want):
    assert set(expression(formula)[1]) == source.keys()
    if want is None:
        with pytest.raises(ValueError):
            evaluate_exact(formula, quantities(source), target)
        with pytest.raises(ValueError):
            evaluate_terms(formula, source, target)
    else:
        assert evaluate_exact(formula, quantities(source), target) == want
        assert evaluate_terms(formula, source, target) == want


@pytest.mark.parametrize(
    "formula",
    [
        "sqrt(u)",
        "sqrt(u ** 2 + u)",
        "sqrt(-u*u)",
        "sqrt(2*u**2)",
        "sqrt(u**2 * 1.000000000000000000000000001)",
        "sqrt(2) * sqrt(2) * u",
        "sqrt(u**2)**0.5",
        "sqrt(u**2) / (u-u)",
        "sqrt(u**4)",
        "sqrt(u**2)*u",
    ],
)
def test_no_approximation_or_dimension_loss(formula):
    data = {"u": ORIGINAL["u"]}
    with pytest.raises(ValueError):
        evaluate_exact(formula, quantities(data), "m")
    with pytest.raises(ValueError):
        evaluate_terms(formula, data, "m")


@pytest.mark.parametrize(
    "text",
    [
        "abs(u)",
        "hypot(u,u)",
        "sqrt(u,u)",
        "sqrt(u,)",
        "sqrt(value=u)",
        "sqrt()",
        "sqrt(*u)",
        "sqrt(**u)",
        "SQRT(u)",
        "math.sqrt(u)",
        "(sqrt)(u)",
        "sqrt(u)(u)",
        "sqrt[u]",
        "sqrt(u for u in v)",
        "sqrt(lambda: u)",
        "sqrt(sqrt)",
        "sqrt(u) + sqrt",
        "sqrt(u.__class__)",
        "sqrt" + "(sqrt" * 40 + "(u)" + ")" * 40,
    ],
)
def test_function_name_cannot_reference_objects(text):
    with pytest.raises(ValueError):
        expression(text)


def test_frames_and_distinct_expressions():
    data = quantities(ORIGINAL)
    data["u"] = replace(data["u"], frame="a")
    data["v"] = replace(data["v"], frame="b")
    with pytest.raises(ValueError, match="coordinate frames"):
        evaluate_exact("sqrt(u**2 + v**2)", data, "m")
    assert same_expression("sqrt(u**2)", "sqrt (u ** 2.0)")
    assert not same_expression("sqrt(u**2)", "u")


def test_terminal_and_intermediate_derive_from_sources():
    p, _ = project({}, "Write radius.txt.")
    p.plan(
        inputs=[dict(key="u", value=Decimal(-3), unit="m"), dict(key="v", value=400, unit="cm")],
        calculations=[
            dict(key="span", expression="sqrt(u**2+v**2)", unit="cm"),
            dict(key="radius", expression="span / 2", unit="m"),
        ],
        outputs=[dict(path="radius.txt", text="{{radius}} m")],
    )
    assert p.facts["radius"].magnitude == Fraction(5, 2)
    assert all(r.state == State.PASS for r in validate(p).values())
    set_value(p, "span", Fraction(400))
    set_value(p, "radius", Fraction(2))
    checks = validate(p)
    assert checks["arithmetic/span"].state == State.FAIL
    assert checks["arithmetic/radius"].state == State.PASS


@pytest.mark.asyncio
async def test_full_review_and_save():
    q, mem = await offer(BASE, SOURCE)
    assert set(q.fields) == {"u", "v"}
    assert q.expected == b"5000\n"
    assert q.verify(b"5\n").state == State.FAIL
    assert q.verify(q.expected).state == State.PASS
    await accept(q)
    assert mem.files["/app/span.txt"] == q.expected
    assert q.project.audit_complete and not q.project.graph.pending()


@pytest.mark.asyncio
async def test_irrational_needs_display_contract():
    q, mem = await offer(BASE, {"/app/offsets.txt": b"u: 1 m\nv: 1 m\n"})
    assert q is None and not mem.promoted
