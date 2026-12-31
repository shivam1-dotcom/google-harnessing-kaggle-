"""Guard literal fidelity, aliases, precedence, units and rereads at the save boundary."""

from dataclasses import replace
from fractions import Fraction

import pytest

from axiom import quantity_request
from axiom.checks import State, result
from axiom.checks.arithmetic import display_value, recalculate
from axiom.repair import Regression
from tests.test_quantity_contract import offer

LENGTH = {"x": {"value": "2.5", "unit": "cm"}}
INSTRUCTION = (
    "Use bay.txt. Find clearance = overall - trim. "
    "Save clearance in mm to gap.txt as a number only rounded to 1 decimal place."
)
BAY = {"/app/bay.txt": b"overall: 1.025 m\ntrim: 12.45 mm\n"}


@pytest.mark.parametrize(
    "formula,inputs,unit,expected",
    [
        ("x", LENGTH, "mm", 25),
        ("-x**2", LENGTH, "mm2", -625),
        ("(-x) ** 2", LENGTH, "cm2", Fraction(25, 4)),
        ("+x * 3 / 2 / 5", LENGTH, "mm", Fraction(15, 2)),
        ("(x - x/2) - x", LENGTH, "m", Fraction(-1, 80)),
        ("x / (2 ** -2)", LENGTH, "mm", 100),
        ("x * 2**1**3", LENGTH, "mm", 50),
        ("x * 1.000000000000000000000000000001", LENGTH, "mm", 25 + Fraction(25, 10**30)),
        ("x * (1.e-2 + .75)", LENGTH, "mm", 19),
        ("x**2 / x", LENGTH, "m", Fraction(1, 40)),
        (
            "a / b",
            {"a": {"value": "2", "unit": "V"}, "b": {"value": "600", "unit": "Ω"}},
            "mA",
            Fraction(10, 3),
        ),
        (
            "a * b",
            {"a": {"value": "120", "unit": "mA"}, "b": {"value": "90", "unit": "min"}},
            "Ah",
            Fraction(9, 50),
        ),
        (
            "v1 / (v10 - v1)",
            {"v1": {"value": "1", "unit": "m"}, "v10": {"value": "140", "unit": "cm"}},
            "%",
            250,
        ),
        (
            "1 / (1/u + 1/v)",
            {"u": {"value": "1", "unit": "kΩ"}, "v": {"value": "1500", "unit": "ohm"}},
            "ohm",
            600,
        ),
    ],
)
def test_second_parser_reads_unbound_names(formula, inputs, unit, expected):
    assert recalculate(formula, inputs, unit) == expected


@pytest.mark.parametrize(
    "formula",
    [
        "",
        " ",
        "x+2",
        "x /",
        "x **",
        "x ((2))",
        "x x",
        "x*()",
        "x + y",
        "x/0",
        "x / (x-x)",
        "x/(x-x)**0",
        "x**(x/x+4)",
        "x**x",
        "x ** 0.5",
        "x**2",
        "x*1_5",
        "x*0xF",
        "x*1e-23000",
        "x*x⁻¹",
        "x @ x",
        "x#x",
        "x)",
        "(x",
        "x ** 0",
        "x % x",
        "x,2",
        "x\n+ x",
        "abs(x)",
        "x" + "*1" * 100,
        "(" * 70 + "x" + ")" * 70,
        "x" + " " * 512,
        "(x*1e999)**4",
        "x*1.2.3",
    ],
)
def test_expression_must_be_complete_and_dimensioned(formula):
    with pytest.raises(ValueError):
        recalculate(formula, LENGTH, "m")


@pytest.mark.parametrize("text", ["1,20", "1/2", "1_1", "2e99999", "", "NaN", "1" * 140])
def test_source_must_be_a_decimal(text):
    with pytest.raises(ValueError):
        recalculate("x", {"x": {"value": text, "unit": "m"}}, "m")


def test_account_for_every_input_in_the_review():
    with pytest.raises(ValueError):
        recalculate("x", {**LENGTH, "extra": LENGTH["x"]}, "cm")


@pytest.mark.parametrize("name", ["", "4", ".", "+", "z#", "x" * 41])
def test_fields_cannot_shadow_literal_or_punctuation(name):
    with pytest.raises(ValueError):
        recalculate(name, {name: LENGTH["x"]}, "cm")


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [b"\xff", b"", b"---", b"1012.6 mm\n", b"1012.60\n", b"1012.6\n" * 99])
async def test_corrupt_preview_bytes_do_not_override_a_healthy_reread(raw):
    q, _ = await offer(INSTRUCTION, BAY)
    fault = replace(q, expected=raw).verify(q.expected)
    assert fault.state == State.FAIL and "preview" in fault.observed


@pytest.mark.parametrize("places", [0, 1, 2, 8, 9])
def test_rounding_keeps_sign_and_ties(places):
    for n in range(-20, 21):
        for offset in (-1, 0, 1):
            scale = 10**places
            number = Fraction((2 * n + 1) * 10**16 + offset, 2 * 10**16 * scale)
            assert display_value(number, places) == Fraction(round(number * scale), scale)
            assert display_value(number, None) == number


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["binding", "renderer", "unrecognized"])
async def test_independent_route_suppresses_corrupt_preview(monkeypatch, damage):
    if damage == "binding":
        normal = quantity_request.bind

        def reversed_terms(formula, aliases):
            return normal("trim - overall", aliases)

        monkeypatch.setattr(quantity_request, "bind", reversed_terms)
    elif damage == "renderer":
        # Model a failure shared by the renderer and its usual layout check.
        monkeypatch.setattr(quantity_request, "printed", lambda *args: b"1012.7\n")
        monkeypatch.setattr(
            quantity_request.Project, "validate", lambda *args: [result("layout", State.PASS)]
        )
    else:
        monkeypatch.setattr(quantity_request, "recalculate", lambda *args: Fraction(0))
    q, mem = await offer(INSTRUCTION, BAY)
    assert q is None and not mem.promoted


@pytest.mark.asyncio
async def test_replacing_expected_bytes_cannot_authorize_a_wrong_write():
    q, mem = await offer(INSTRUCTION, BAY)
    assert q.expected == b"1012.6\n"
    wrong = replace(q, expected=b"1012.5\n")
    assert wrong.verify(wrong.expected).state == State.FAIL

    async def unreachable(data):
        pytest.fail("a fault reached the write path")

    with pytest.raises(Regression):
        await wrong.guard({wrong.spec.path: wrong.expected}, unreachable)
    assert not mem.promoted


@pytest.mark.asyncio
async def test_answer_must_agree_before_rounding_as_well_as_on_disk():
    q, mem = await offer(INSTRUCTION, BAY)
    assert q.verify(q.expected).state == State.PASS
    changed = replace(q, fields={**q.fields, "trim": {**q.fields["trim"], "value": "12.44"}})
    assert changed.verify(q.expected).state != State.PASS
    changed.fields["trim"]["unit"] = "kg"
    assert changed.verify(q.expected).state == State.UNKNOWN
    assert not mem.promoted
