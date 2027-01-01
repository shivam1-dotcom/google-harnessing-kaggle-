"""The source square, requested scale and final digit all need a proof."""

import json
from dataclasses import replace
from decimal import Decimal, localcontext
from fractions import Fraction
from random import Random

import pytest

from axiom.checks import State, arithmetic
from axiom.checks.arithmetic import evaluate_terms, reported_root
from axiom.evidence import evaluate_exact, evaluate_result
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_derivations import set_value, validate
from tests.test_exact_root import quantities
from tests.test_quantity_contract import accept, offer

BRIEF = (
    "Use axes.txt. Calculate distance = sqrt(ax**2 + ay**2). "
    "Write the number and unit in mm to delta.txt rounded to 3 decimal places."
)
SOURCE = {"/app/axes.txt": b"ax: 1 m\nay: -100 cm\n"}
DEST = "/app/delta.txt"


def roots(data, formula="sqrt(area)", target="m", places=0):
    return (
        evaluate_result(formula, quantities(data), target, root_places=places),
        evaluate_terms(formula, data, target, root_places=places),
    )


@pytest.mark.parametrize("places", range(10))
def test_both_sides_of_exact_midpoints_at_every_scale(places):
    ticks = 10**places
    for lower in [0, 1, 2, 7, 10, 99, 100, 157, 3000001, 99999998]:
        middle = Fraction(2 * lower + 1, 2 * ticks)
        for side in [-1, 0, 1]:
            square = middle**2 + Fraction(side, 10**55)
            extra = int(side > 0 or (side == 0 and lower % 2))
            want = Fraction(lower + extra, ticks)
            assert roots({"area": (square, "m2")}, places=places) == (want, want)


@pytest.mark.parametrize("places", range(10))
def test_against_unrelated_high_precision_numeric_reference(places):
    rng = Random(24583 + places)
    with localcontext() as ctx:
        ctx.prec = 128
        for _ in range(24):
            square = Fraction(rng.randint(1, 10**15), rng.randint(1, 10**12))
            expected = (Decimal(square.numerator) / Decimal(square.denominator)).sqrt() * 1000
            want = Fraction(round(expected, places))
            assert roots({"area": (square, "m2")}, "((sqrt ( area )))", "mm", places) == (want, want)


@pytest.mark.parametrize(
    "formula,data,unit,places,want",
    [
        ("sqrt(a)", Fraction(2), "mm", 3, "1414.214"),
        ("sqrt(a)", Fraction(2), "cm", 3, "141.421"),
        ("sqrt(a)", Fraction(2), "m", 0, "1"),
        ("sqrt(a)", Fraction(0), "cm", 6, "0"),
        ("sqrt( (a * 2) / 3 )", Fraction(1, 7), "m", 4, "0.3086"),
        ("sqrt(sqrt(a*a))", Fraction(2), "m", 5, "1.41421"),
        ("sqrt(a)", Fraction(1, 4000000), "mm", 0, "0"),
        ("sqrt(a)", Fraction(9, 4000000), "mm", 0, "2"),
        ("sqrt(a)", Fraction(25, 4000000), "mm", 0, "2"),
    ],
)
def test_scale_before_rounding(formula, data, unit, places, want):
    assert roots({"a": (data, "m2")}, formula, unit, places) == (Fraction(want),) * 2


@pytest.mark.parametrize("places", [-1, 10, 2.0, True, "2", [], 5000])
def test_invalid_precision(places):
    data = {"a": (Fraction(2), "m2")}
    with pytest.raises(ValueError):
        evaluate_result("sqrt(a)", quantities(data), "m", root_places=places)
    with pytest.raises(ValueError):
        evaluate_terms("sqrt(a)", data, "m", root_places=places)
    with pytest.raises(ValueError):
        reported_root(Fraction(2), places)


@pytest.mark.parametrize(
    "formula,target",
    [
        ("sqrt(-a)", "m"),
        ("sqrt(a)", "cm2"),
        ("sqrt(a**2)", "m"),
        ("a", "m2"),
        ("sqrt(2)*sqrt(a)", "m"),
        ("sqrt(a) / 3", "m"),
        ("sqrt(a) + sqrt(a)", "m"),
        ("-sqrt(a)", "m"),
        ("sqrt(a)**2", "m2"),
        ("sqrt(a)*1", "m"),
        ("(sqrt(a)*1)", "m"),
        ("sqrt(sqrt(a))", "m"),
        ("sqrt(2) / sqrt(a)", "1"),
        ("sqrt(a/0)", "m"),
    ],
)
def test_no_rounding_of_invalid_or_nonterminal_roots(formula, target):
    data = {"a": (Fraction(2), "m2")}
    with pytest.raises(ValueError):
        evaluate_result(formula, quantities(data), target, root_places=3)
    with pytest.raises(ValueError):
        evaluate_terms(formula, data, target, root_places=3)
    if formula == "a":
        # A direct measurement is valid in ordinary exact arithmetic.
        assert evaluate_exact(formula, quantities(data), target) == 2
    else:
        with pytest.raises(ValueError):
            evaluate_exact(formula, quantities(data), target)


@pytest.mark.asyncio
async def test_verified_digits_are_identified_as_display_only():
    q, m = await offer(BRIEF, SOURCE)
    assert q.expected == b"1414.214 mm\n" and not m.promoted
    preview = json.loads(q.preview())
    assert "before_display" not in preview and "ties to even" in preview["display_rounding"]
    assert q.project.graph.nodes["calc/result"].root_places == 3
    assert q.verify(b"1414.213 mm\n").state == State.FAIL
    assert q.verify(b"1414.2140 mm\n").state == State.FAIL
    assert q.verify(b"1.414 m\n").state == State.FAIL
    assert replace(q, spec=replace(q.spec, places=2)).verify(q.expected).state == State.UNKNOWN
    await accept(q)
    assert m.files[DEST] == q.expected
    assert "rounded to 3" in q.receipt()


@pytest.mark.asyncio
async def test_inconsistent_rounding_cannot_reach_review(monkeypatch):
    monkeypatch.setattr(arithmetic, "reported_root", lambda *args: Fraction(1414213, 1000))
    q, m = await offer(BRIEF, SOURCE)
    assert q is None and not m.promoted and m.files == SOURCE


@pytest.mark.asyncio
async def test_changed_rounded_answer_cannot_be_saved():
    q, _ = await offer(BRIEF, SOURCE)
    set_value(q.project, "result", Fraction(1414213, 1000))
    check = q.project.derivations["result"].inspect(
        q.project.graph, q.project.facts, q.project.calcs["result"]
    )
    assert check.state is State.FAIL
    assert q.verify(b"1414.213 mm\n").state is State.FAIL


def plan():
    return dict(
        inputs=[dict(key="a", unit="m2", value=2)],
        calculations=[dict(key="result", unit="m", expression="sqrt(a)")],
        outputs=[dict(path="delta.txt", text="{{result:fixed3}}")],
        root_places=3,
    )


@pytest.mark.parametrize(
    "invalid", ["child", "worksheet", "extra", "wrong", "precision", "identity", "freeze", "archive"]
)
def test_no_rounded_values_in_linked_data(invalid):
    p, _ = project({}, "Write delta.txt.")
    setup = plan()
    if invalid == "child":
        setup["calculations"].append(dict(key="twice", unit="m", expression="2*result"))
    if invalid == "worksheet":
        setup["outputs"][0]["path"] = "delta.xlsx"
    if invalid == "extra":
        setup["outputs"].append(dict(path="check.md", text="{{result:fixed3}}"))
    if invalid == "precision":
        setup["root_places"] = True
    if invalid == "wrong":
        setup["outputs"][0]["text"] = "{{result:fixed5}}"
    if invalid == "identity":
        setup["calculations"][0]["check"] = "sqrt(a)"
    if invalid == "freeze":
        setup["calculations"][0]["expression"] = "sqrt(a) * 1"
    if invalid == "archive":
        setup["archive"] = "result.zip"
    with pytest.raises(ValueError):
        p.plan(**setup)


def test_replay_cannot_change_declared_places():
    p, _ = project({}, "Write delta.txt.")
    p.plan(**plan())
    assert validate(p)["arithmetic/result"].state is State.PASS
    node = p.graph.nodes["calc/result"]
    p.graph.put(replace(node, root_places=4))
    assert validate(p)["arithmetic/result"].state is State.FAIL


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["approve", "stale", "overwrite"])
async def test_file_backed_review(event):
    def review(doc):
        if event == "stale":
            runner.backing_file("/app/axes.txt").write_bytes(b"ax: 1 m\nay: -101 cm\n")
        return [call("show_tools" if event == "overwrite" else "save_result", {}, "choice")]

    def alternative(doc):
        if event == "overwrite":
            return [call("write_file", {"path": "delta.txt", "content": "1414.213 mm\n"}, "wrong")]
        return "Hold."

    async with Model([review, alternative, "End.", "End."]) as m, server(m, "E") as url:
        runner = Evaluator(dict(SOURCE), BRIEF, m, real_storage=True)
        await runner.run(url)
    assert m.seen[0]["tools"][0]["function"]["name"] == "save_result"
    if event == "approve":
        assert runner.memory.files[DEST] == b"1414.214 mm\n"
        assert runner.logs[-1]["quantity_verified"]
    else:
        assert DEST not in runner.memory.files and not runner.memory.promoted
