"""Conservation of material, area, time and energy under equal distribution."""

import json
import random
from dataclasses import replace
from fractions import Fraction

import pytest

from axiom.checks import State
from axiom.quantity_request import prepare_quantity
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

IN = "/app/bundle.txt"
OUT = "/app/portion.txt"
TASK = (
    "Read bundle.txt. Deduct waste from supply. Divide the remainder equally among four bins. "
    "Write the mass per bin in kg to portion.txt as a number and unit."
)
STOCK = b"supply: 2.15 t\nwaste: 34000 g\n"


async def inspect(text=TASK, stock=STOCK, policy="E"):
    p, m = project({IN: stock}, text, policy)
    result = await prepare_quantity(p.io, p.budget, policy)
    assert m.files == {IN: stock} and not m.promoted
    return result, m


@pytest.mark.parametrize(
    "action,answer,source,expected",
    [
        (
            "Divide rope into three equal sections",
            "one section length in mm",
            b"rope: 30.09 m",
            "10030",
        ),
        (
            "Share reserve evenly among 5 tanks",
            "the volume in each tank in litres",
            b"reserve: 15.65 m3",
            "3130",
        ),
        (
            "Allocate supply equally across two loads",
            "the energy per load in Wh",
            b"supply: 10.7 kWh",
            "5350",
        ),
        (
            "Split meadow evenly between two plots",
            "the area of each plot in square metres",
            b"meadow: 1.99 ha",
            "9950",
        ),
        (
            "Distribute available equally among six shifts",
            "the time per shift in seconds",
            b"available: 37.5 min",
            "375",
        ),
        (
            "Subtract trim and scrap from coil. Divide the remaining coil equally between two pieces",
            "the length of each piece in cm",
            b"coil: 2301 mm\ntrim: 0.032 m\nscrap: 5 cm",
            "110.95",
        ),
        (
            "A single pass removes the stated allowance. Divide the remaining blank equally between the two parts",
            "one part length in millimetres",
            b"allowance: 27.6 mm\nblank: 64 cm",
            "306.2",
        ),
        (
            "Combine east, south and west. Split the total into 3 equal lots",
            "one lot in kg",
            b"west: 2400 g\neast: 0.003 t\nsouth: 9.6 kg",
            "5",
        ),
        (
            "Start with initial. Add delivery. Remove discard. Split the remainder into four equal portions",
            "the mass per portion in g",
            b"discard: 35 g\ninitial: 1025 g\ndelivery: 0.3 kg",
            "322.5",
        ),
        (
            "Deduct loss from pack. Split the remainder into 10 equal groups",
            "the charge per group in mAh",
            b"pack: 3 Ah\nloss: 50 mAh",
            "295",
        ),
    ],
)
@pytest.mark.asyncio
async def test_unambiguous_shares(action, answer, source, expected):
    text = f"Read bundle.txt. {action}. Save {answer} to portion.txt as a bare number."
    q, _ = await inspect(text, source)
    assert q and q.expected == (expected + "\n").encode()
    assert q.verify(q.expected).state is State.PASS
    assert q.verify(b"0\n").state is State.FAIL
    brief = json.loads(q.preview())
    assert brief["expression"] == q.spec.formula
    assert brief["quantity"] == "share"


@pytest.mark.parametrize("policy", ["B", "C", "D", "E"])
@pytest.mark.asyncio
async def test_verified_debit_and_policy_isolation(policy):
    q, m = await inspect(policy=policy)
    if policy == "B":
        assert not q and not m.requests
        return
    assert q and q.expected == b"529 kg\n"
    assert q.verify(b"529\n").state is State.FAIL
    assert q.verify(b"529 g\n").state is State.FAIL


@pytest.mark.parametrize(
    "before,after",
    [
        ("Deduct", "Do not deduct"),
        ("Read", "If authorized, read"),
        ("Read", "Never read"),
        ("Write", "Do not write"),
        ("Divide", "Do not divide"),
        ("the remainder", "the remaining waste"),
        ("the remainder", "the remaining other"),
        ("the remainder", "an estimate"),
        ("Deduct waste from supply.", "Deduct waste from supply as needed."),
        ("waste from supply", "supply from supply"),
        ("waste from supply", "waste or scrap from supply"),
        ("waste from supply", "waste and waste from supply"),
        ("waste from supply", "waste from Supply and reserve"),
        ("among", "between"),
        ("four", "one"),
        ("four", "zero"),
        ("four", "002"),
        ("four", "1.5"),
        ("four", "100000"),
        ("four", "unknown"),
        ("equally among", "among"),
        ("equally among", "roughly among"),
        ("equally", "unequally"),
        ("bins", "bins plus one spare"),
        ("bins", "different bins"),
        ("bins", "buckets"),
        ("the mass per bin", "the combined mass"),
        ("the mass per bin", "the time per bin"),
        ("in kg", "in Pa"),
        ("in kg", "in kilograms"),
        ("a number and unit", "a text report"),
        ("unit.", "unit. Then save notes to other.txt."),
        ("unit.", "unit. Include any extra shipping losses."),
        ("unit.", "unit. If waste is high, stop."),
    ],
)
@pytest.mark.asyncio
async def test_unsupported_description_does_not_open_a_file(before, after):
    assert before in TASK
    q, m = await inspect(TASK.replace(before, after))
    assert not q and not m.requests


@pytest.mark.parametrize(
    "stock",
    [
        b"supply: 100 kg\nwaste: 150 kg",
        b"supply: 0 kg\nwaste: 0 kg",
        b"supply: 100 kg\nwaste: -2 kg",
        b"supply: 100 kg\nwaste: 1 L",
        b"supply: 100 kg\nWaste: 2 kg",
        b"supply: 100 kg\nwaste: 2 kg\nwaste: 3 kg",
        b"supply: 100 kg\nwaste: 2 kg\nstatus: draft",
        b"supply: 100 kg\nwaste: 2 kg\nReplace waste by 0.",
        b"waste: 1 kg",
    ],
)
@pytest.mark.asyncio
async def test_cannot_issue_an_unphysical_or_unresolved_allocation(stock):
    q, _ = await inspect(stock=stock)
    assert not q


@pytest.mark.asyncio
async def test_independent_identity_catches_changed_count_or_direction():
    q, _ = await inspect()
    for fields in (dict(count=5), dict(incoming=("waste",), outgoing=("supply",))):
        changed = replace(q.spec.reduction, **fields)
        altered = replace(q, spec=replace(q.spec, reduction=changed))
        assert altered.verify(q.expected).state is State.FAIL


@pytest.mark.asyncio
async def test_ledger_must_close_before_display_rounding():
    text = TASK.replace("four", "six").replace("unit.", "unit to 3 decimal places.")
    q, _ = await inspect(text)
    assert q.expected == b"352.667 kg\n"
    assert q.project.facts["result"].magnitude * 6 == 2116
    assert q.verify(b"352.666 kg\n").state is State.FAIL
    assert not (await inspect(TASK.replace("four", "six")))[0]


def test_numerical_closure_with_random_operands():
    from axiom.checks.allocation import Allocation

    rng = random.Random(72)
    for _ in range(100):
        n = rng.randrange(2, 100)
        a = rng.randrange(1, 5000)
        b = rng.randrange(1, 25000)
        c = rng.randrange(0, b)
        readings = {
            k: {"value": str(value), "unit": unit}
            for k, value, unit in (("now", a, "kg"), ("received", b, "g"), ("loss", c, "g"))
        }
        allocation = Allocation(("now", "received"), ("loss",), n, "mass")
        amount = Fraction(1000 * a + b - c, n)
        assert allocation.confirms(readings, "g", amount)
        assert not allocation.confirms(readings, "g", amount + Fraction(1, 10**14))


@pytest.mark.asyncio
async def test_review_preserves_binding_on_disk():
    async with Model([[call("save_result", {}, "approve")]]) as m, server(m, "E") as url:
        evaluator = Evaluator({IN: STOCK}, TASK, m, real_storage=True)
        await evaluator.run(url)
    assert [t["function"]["name"] for t in m.seen[0]["tools"]] == ["save_result", "show_tools"]
    files = evaluator.memory.files
    assert {p: v for p, v in files.items() if not p.startswith("/tmp/axiom-")} == {
        IN: STOCK,
        OUT: b"529 kg\n",
    }
    assert evaluator.logs[-1]["quantity_verified"]
    assert evaluator.completed[0]["type"] == "done"


@pytest.mark.asyncio
async def test_additional_unassigned_withdrawal_requires_review():
    q, _ = await inspect(stock=STOCK + b"reserve: 30 kg\n")
    assert not q


@pytest.mark.asyncio
async def test_source_collision_at_zero_is_not_method_evidence():
    q, _ = await inspect(stock=STOCK.replace(b"34000", b"0"))
    assert q
    substituted = replace(q, spec=replace(q.spec, formula="(supply + waste) / 4"))
    assert substituted.verify(q.expected).state is State.FAIL


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["changed", "magnitude", "unit", "text", "override"])
async def test_no_fallback_can_bypass_initial_review(fault):
    def response(request):
        if fault == "changed":
            evaluator.memory.files[IN] = STOCK.replace(b"34000", b"14000")
            return [call("save_result", {}, "approve")]
        if fault == "text":
            return "Sure, the allocation looks good."
        if fault == "override":
            return [call("save_result", {"result": 999}, "edit")]
        return [call("show_tools", {}, "more")]

    def write(request):
        if fault not in {"magnitude", "unit"}:
            return "Stop."
        text = "529 t" if fault == "unit" else "537.5 kg"
        return [call("write_file", {"path": "portion.txt", "content": text}, "manual")]

    async with Model([response, write, "Hold.", "Stop."]) as m, server(m, "E") as url:
        evaluator = Evaluator({IN: STOCK}, TASK, m)
        await evaluator.run(url)
    assert OUT not in evaluator.memory.files
    assert not evaluator.memory.promoted and not evaluator.logs[-1]["quantity_verified"]
