"""Detect coherent numerical errors and exercise precise proof invalidation."""

from dataclasses import replace
from fractions import Fraction

import pytest

from axiom import render
from axiom.checks import State, derivations
from axiom.project import complete
from axiom.repair import Regression
from tests.memory import project
from tests.test_repair_transfer_selective import TASK, pump

SHEET = "/app/rates.csv"
NOTE = "/app/review.txt"


def build(policy="E"):
    p, mem = project({}, "Write rates.csv and review.txt.", policy)
    p.plan(
        inputs=[
            dict(key="volume", unit="L", value=11),
            dict(key="hours", unit="min", value=7),
            dict(key="units", unit="1", value=12),
        ],
        calculations=[
            dict(key="total", expression="rate * 2", unit="m3/s"),
            dict(key="rate", expression="volume / hours", unit="L/s"),
            dict(key="reserve", expression="units * 1.025", unit="1"),
        ],
        outputs=[
            dict(
                path="rates.csv",
                rows=[
                    ["source", "output", "reserve"],
                    ["{{rate:fixed6}}", "{{total:fixed7}}", "{{reserve}}"],
                ],
            ),
            dict(path="review.txt", text="Twice the rate {{total:fixed7}} m3/s\n"),
        ],
    )
    return p, mem


def rendered(p):
    return {name: render.render(spec, p.facts) for name, spec in p.specs.items()}


def set_value(p, name, amount):
    q = p.facts[name].with_exact(amount)
    p.facts[name] = q
    p.graph.put(q)


def validate(p):
    checks = p.validate(rendered(p))
    assert all(r.state == State.PASS for r in checks if not r.key.startswith("arithmetic"))
    return {r.key: r for r in checks if r.key.startswith("arithmetic")}


@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize(
    "fault",
    [
        "intermediate",
        "answer",
        "rounding",
        "operand",
        "alias",
        "unit",
        "lineage",
        "method",
        "edge",
        "link",
        "identifier",
        "display",
        "input_graph",
        "output_graph",
        "removed",
        "unregistered",
    ],
)
def test_linked_files_cannot_vouch_for_the_same_error(policy, warm, fault):
    p, mem = build(policy)
    old = rendered(p)
    if warm:
        assert complete(list(validate(p).values()))
    if fault == "intermediate":
        set_value(p, "rate", Fraction(1, 6))
        p.calculate("total")
        assert all(rendered(p)[k] != old[k] for k in old)
    if fault == "answer":
        set_value(p, "total", Fraction(1, 100))
    if fault == "rounding":
        set_value(p, "total", p.facts["total"].magnitude + Fraction(1, 10**30))
        assert rendered(p) == old
    if fault == "operand":
        set_value(p, "volume", Fraction(12))
    if fault == "alias":
        p.calcs["rate"]["expression"] = "volume*1/hours"
    if fault == "unit":
        p.calcs["rate"]["unit"] = "m3/s"
    if fault == "lineage":
        p.facts["total"] = replace(p.facts["total"], lineage=("units",))
        p.graph.put(p.facts["total"])
    if fault == "method":
        p.graph.nodes["calc/rate"] = replace(p.graph.nodes["calc/rate"], expression="hours/volume")
    if fault == "edge":
        p.graph.upstream["calc/total"].clear()
    if fault == "link":
        p.graph.upstream["total"].clear()
    if fault == "identifier":
        p.calcs["total"]["key"] = "other"
    if fault == "display":
        p.facts["total"] = replace(p.facts["total"], unit="L/s")
    if fault == "input_graph":
        p.graph.put(replace(p.facts["hours"], unit="s"))
    if fault == "output_graph":
        p.graph.put(replace(p.facts["rate"], unit="m3/s"))
    if fault == "removed":
        del p.derivations["rate"]
    if fault == "unregistered":
        del p.calcs["rate"]
    found = validate(p)
    assert not complete(list(found.values()))
    bad = [r for r in found.values() if r.state != State.PASS]
    assert all(r.hard and set(r.outputs) == {SHEET, NOTE} for r in bad)
    assert not mem.promoted


@pytest.mark.parametrize("policy", "BCDE")
def test_each_numeric_signature_requires_one_successful_check(policy):
    p, _ = build(policy)
    for _ in range(4):
        checks = validate(p)
        if policy == "B":
            assert not checks and not p.derivations
            assert "arithmetic_evaluations" not in p.report()
        else:
            assert complete(list(checks.values()))
            assert set(checks) == {"arithmetic/" + name for name in p.calcs}
            assert p.report()["arithmetic_evaluations"] == 3
            assert set(checks["arithmetic/rate"].evidence) == {"calc/rate", "hours", "volume"}
            assert checks["arithmetic/reserve"].outputs == (SHEET,)
    if policy == "B":
        return
    original = p.facts["volume"]
    p.facts["volume"] = replace(original, kind="observed", lineage=("primary",))
    p.graph.put(p.facts["volume"])
    assert complete(list(validate(p).values())) and p.report()["arithmetic_evaluations"] == 3
    set_value(p, "volume", Fraction(12))
    for _ in range(2):
        assert validate(p)["arithmetic/rate"].state == State.FAIL
    assert p.report()["arithmetic_evaluations"] == 5
    p.calculate("rate")
    p.calculate("total")
    assert complete(list(validate(p).values()))
    assert p.report()["arithmetic_evaluations"] == 7
    assert p.derivations["reserve"].evaluations == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("offset", [505, 515])
async def test_repair_rechecks_only_changed_numeric_inputs(policy, offset):
    data, plan = pump(outlet=offset)
    p, mem = project(data, TASK, policy)
    p.plan(**plan)
    await p.first_save()
    assert p.report()["arithmetic_evaluations"] == 4
    await p.audit()
    assert complete(p.checks) and not p.graph.pending()
    assert p.report()["arithmetic_evaluations"] == (6 if offset == 505 else 8)
    assert mem.files["/app/duration.md"] == p.saved["/app/duration.md"]
    assert p.derivations["power"].evaluations == (1 if offset == 505 else 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["broken", "wrong"])
async def test_unverified_calculation_cannot_reach_a_file(monkeypatch, fault):
    def error(*_):
        if fault == "broken":
            raise ValueError("unrecognized operator")
        return Fraction(999)

    p, mem = build()
    monkeypatch.setattr(derivations, "evaluate_terms", error)
    expected = State.UNKNOWN if fault == "broken" else State.FAIL
    assert all(r.state == expected for r in validate(p).values())
    with pytest.raises(Regression):
        await p.first_save()
    assert not mem.promoted and not mem.files and not p.saved
    assert all(not proof.verified for proof in p.derivations.values())


def test_exact_zero_from_a_recurring_quotient_and_a_long_name():
    p, _ = build()
    assert p.facts["rate"].exact is not None
    assert p.facts["total"].magnitude == Fraction(11, 210000)
    fresh, _ = project({}, "Write test.txt.", "E")
    name = "k" * 48
    fresh.plan(
        inputs=[dict(key=name, unit="m", value="0.7")],
        calculations=[dict(key="v", unit="m", expression="(" + name + " / 3\n * 3 - " + name + ")")],
        outputs=[dict(path="test.txt", text="{{v}}")],
    )
    assert fresh.facts["v"].magnitude == 0
    assert complete(list(validate(fresh).values()))
