"""Joint behavior at a governed operating point and after a source repair."""

from copy import deepcopy
from decimal import Decimal

import pytest

from axiom.checks import State, relations
from axiom.evidence import convert
from axiom.repair import Regression, RejectedMethod
from tests.memory import project

TASK = "An ideal DC load draws constant electrical input power. Determine the power.\nRead design.txt. Write out.txt and detail.txt."
PATH = "/app/out.txt"
OTHER = "/app/detail.txt"
INPUT = "/app/design.txt"
POWER = "voltage*current"
LINEAR = "ref_a*current+(voltage-ref_a)*ref_b"
MIXED = "(voltage-ref_a)*(current-ref_b)"


def test_milliwatt_is_a_distinct_power_scale():
    assert convert("250", "mW", "W") == Decimal(".25")
    assert convert(1, "MW", "mW") == Decimal("1e9")
    with pytest.raises(ValueError):
        convert(1, "mW", "J")


def prepare(expression, *, supply=30, declared=30, prior=30, extra=0, policy="E"):
    fields = [
        ("voltage", supply, "V"),
        ("current", 140, "mA"),
        ("ref_a", 30, "V"),
        ("ref_b", 140, "mA"),
        ("datum", prior, "V"),
    ]
    source = (
        "status: approved\nrevision: A3\n" + "".join(f"{k}: {v} {u}\n" for k, v, u in fields)
    ).encode()
    p, m = project({INPUT: source}, TASK, policy)
    data = [
        dict(key=k, unit=u, value=v, sources=[dict(path="design.txt", field=k)]) for k, v, u in fields
    ]
    data[0]["value"] = declared
    aux = [dict(key=f"other_{i}", unit="V", expression=f"datum*{i + 1}") for i in range(extra)]
    program = dict(
        inputs=data,
        calculations=[
            *aux,
            dict(key="combined", expression=expression, unit="mW"),
            dict(key="power", expression="combined", unit="W"),
        ],
        outputs=[dict(path="out.txt", text="{{power}} W"), dict(path="detail.txt", text="{{datum}} V")],
    )
    return p, m, program


@pytest.mark.parametrize(
    "expr", [LINEAR, "voltage*ref_b+current*ref_a-ref_a*ref_b", POWER + "-0.4*" + MIXED]
)
@pytest.mark.parametrize("policy", ["C", "D", "E"])
def test_first_order_agreement_is_insufficient(expr, policy):
    p, m, program = prepare(expr, policy=policy)
    keeps = deepcopy(m.files)
    with pytest.raises(RejectedMethod, match="joint change"):
        p.plan(**program)
    assert m.files == keeps and not m.promoted
    assert p.facts["power"].value == Decimal("4.2")
    assert p.physical()[0].state == State.PASS
    assert p.physical(probe=True)[0].state == State.FAIL


@pytest.mark.parametrize(
    "expr", [POWER, "(" + LINEAR + ")+" + MIXED, "current*(voltage-ref_a)+current*ref_a"]
)
@pytest.mark.parametrize("extra", [0, 20])
@pytest.mark.asyncio
async def test_replay_is_local_and_preserves_algebra(monkeypatch, expr, extra):
    p, m, program = prepare(expr, supply=45, extra=extra)
    calls = []
    old = relations.evaluate

    def observe(formula, *args):
        calls.append(formula)
        return old(formula, *args)

    monkeypatch.setattr(relations, "evaluate", observe)
    p.plan(**program)
    assert len(calls) == 8 and set(calls) == {expr, "combined"}
    assert list(p.contributing(p.relations[0])) == ["combined", "power"]
    first = deepcopy(p.facts)
    axes = [dict(changes) for _, changes in p.relations[0].challenges() if len(changes) >= 2]
    assert len(axes) == 2 and set(axes[0]) == {"voltage", "current"}
    a, b = [(q["voltage"] - 1, q["current"] - 1) for q in axes]
    assert a[0] * b[1] != a[1] * b[0]
    await p.first_save()
    assert first == p.facts
    await p.audit()
    assert calls == [expr, "combined"] * 8
    assert p.repairs == 1 and p.regenerated == [PATH]
    assert m.files[PATH].strip() == b"6.3 W" and m.files[OTHER].strip() == b"30 V"
    assert not p.graph.stale and all(c.state == State.PASS for c in p.checks)


@pytest.mark.asyncio
async def test_new_operating_point_invalidates_the_earlier_sensitivity():
    # The erroneous correction term vanished for every perturbation when
    # datum and ref_a agreed. At the real datum it vanishes only at ref_b.
    p, m, program = prepare(POWER + "+(datum-ref_a)*(current-ref_b)", supply=45, prior=32)
    program["inputs"][-1]["value"] = 30
    p.plan(**program)
    await p.first_save()
    keep = deepcopy(p.saved)
    with pytest.raises(Regression, match="operating point"):
        await p.audit()
    assert len(m.promoted) == 2 and not p.repairs
    assert p.saved == keep and all(m.files[k] == raw for k, raw in keep.items())
    assert p.facts["voltage"].value == 30 and p.facts["datum"].value == 30
    assert any(c.state == State.FAIL for c in p.initial)


def test_scope_is_required_and_generic_policy_is_an_unchanged_control():
    for scope in ["B", "AC"]:
        p, m, program = prepare(LINEAR, policy="B" if scope == "B" else "E")
        if scope == "AC":
            p.io.contracts.instruction = TASK.replace("ideal DC", "variable AC")
        p.plan(**program)
        assert not p.relations and not m.promoted
