"""Independent time bases, unit changes, lost rows and method challenges."""

import itertools
from dataclasses import replace
from fractions import Fraction as F

import pytest

from axiom.checks import State
from axiom.checks.rate_table import integrated
from axiom.evidence import evaluate_exact
from axiom.rate_history import HistoryBrief
from axiom.requirements import Contracts
from tests.test_quantity_contract import accept, offer
from tests.test_rate_tables import OUT, schedule

SRC = "/app/run.csv"


def bind(task, raw):
    c = Contracts.parse(task, "/app")
    brief = HistoryBrief.match(c)
    assert brief
    return brief.bind(raw)


@pytest.mark.parametrize("linear", [False, True])
def test_exact_examples_against_areas(linear):
    # The right endpoint is excluded from a constant interval duration.
    # For a straight ramp compute the full rectangle plus the signed triangle.
    times = tuple(map(F, ["3/5", "13/4", "15/2", "101/4"]))
    for values in itertools.product(map(F, [0, 2, "8/17"]), repeat=4):
        if linear:
            answer = F(0)
            for j in range(1, 4):
                dx = times[j] - times[j - 1]
                answer += dx * values[j - 1] + dx * (values[j] - values[j - 1]) / 2
            assert integrated([x + F(2024) for x in times], values, True) == answer
        else:
            answer = sum(v * t for v, t in zip(values, times, strict=True))
            assert integrated(times[::-1], values[::-1], False) == answer
        assert integrated(times, values, linear) == answer


@pytest.mark.parametrize(
    "times,rates,linear",
    [
        ((0,), (3,), True),
        ((1, 1), (2, 3), True),
        ((2, 1), (1, 2), True),
        ((1, 0), (3, 2), False),
        ((-1, 2), (3, 2), False),
        ((1, 2), (1, -2), False),
        ((2, 3), (0,), True),
        ((-3, 0), (-1, 1), True),
    ],
)
def test_contradictory_measurements(times, rates, linear):
    with pytest.raises(ValueError):
        integrated(tuple(map(F, times)), tuple(map(F, rates)), linear)


@pytest.mark.parametrize("linear", [False, True])
@pytest.mark.parametrize("n", [2, 3, 6, 8])
@pytest.mark.parametrize("label", ["ID", "separate"])
@pytest.mark.asyncio
async def test_precision_direction_and_row_identity(linear, n, label):
    task, _ = schedule(linear=linear)
    task = task.replace("Write total", f"Include all {n} rows. Write the total").replace(
        "as a bare number", "as a number and unit rounded to 2 decimal places"
    )
    identity = label if label == "ID" else "Sample_ID" if linear else "Interval_ID"
    header = "Time" if linear else "Duration"
    data = f"Power (W),{identity},{header} [s]\r\n"
    # Lexical or numeric sorting of keys would reverse the series.
    data += "".join(f"{i * 1000},M{n + 1 - i:02d},{i * 360}\r\n" for i in range(1, n + 1))
    q, m = await offer(task, {SRC: data.encode()})
    assert q
    wh = (
        sum((i + i + 1) * 50 for i in range(1, n))
        if linear
        else sum(i * i * 100 for i in range(1, n + 1))
    )
    assert q.expected == f"{wh}.00 Wh\n".encode()
    assert q.verify(f"{wh} Wh\n".encode()).state == State.FAIL
    assert q.verify(f"{wh}.00 J\n".encode()).state == State.FAIL
    assert q.project.physical(probe=True)[0].state == State.PASS
    await accept(q)
    assert q.receipt() and m.files[OUT] == q.expected


@pytest.mark.parametrize("linear", [False, True])
@pytest.mark.parametrize(
    "change",
    [
        "extra row",
        "missing row",
        "coincident",
        "wrong role",
        "changed scale",
        "missing units",
        "alias",
        "too many",
        "draft",
        "aggregate",
        "pending",
        "formula",
        "notes",
        "control",
        "blank",
        "empty",
        "oversized",
        "changed sign",
        "fraction",
        "unit cell",
        "quote",
        "qualified",
        "held",
        "field status",
        "repeated units",
    ],
)
def test_literal_reader_rejects_unclear_or_partial_evidence(linear, change):
    task, files = schedule(linear=linear)
    task = task.replace("Write total", "Use all 3 rows. Write total")
    raw = files[SRC]
    name = b"Time" if linear else b"Duration"
    substitutions = {
        "coincident": (b"S1,11," if linear else b"S1,18,", b"S1,5," if linear else b"S1,0,"),
        "wrong role": (b"Power", b"Pressure"),
        "changed scale": (b"kW", b"kg"),
        "missing units": (b" [kW]", b""),
        "alias": (b"S01", b"s1"),
        "draft": (b"S01", b"draft3"),
        "aggregate": (b"S2", b"subtotal"),
        "pending": (b"S1", b"pending"),
        "formula": (b",4\n", b",=2+2\n"),
        "notes": (b"S1", b"S1_only-if-ready"),
        "control": (b"S1", b"S1\x00"),
        "blank": (b"S1", b""),
        "empty": (b",4\n", b",\n"),
        "oversized": (b",4\n", b"," + b"2" * 100 + b"\n"),
        "changed sign": (b",4\n", b",-0.5\n"),
        "fraction": (b",4\n", b",1/4\n"),
        "unit cell": (b",4\n", b",4 kW\n"),
        "quote": (b"S1", b'"S1"'),
        "qualified": (name, b"estimated " + name),
        "held": (b"S2", b"hold"),
        "field status": (b"ID,", b"ID,status,"),
        "repeated units": (b"[min]", b"[min] (min)"),
    }
    if change == "extra row":
        raw += b"S3,50,0\n"
    elif change == "missing row":
        raw = b"\n".join(raw.splitlines()[:3]) + b"\n"
    elif change == "too many":
        task = task.replace("all 3", "all")
        raw += b"".join(f"R{i},{i},1\n".encode() for i in range(41, 48))
    else:
        before, after = substitutions[change]
        assert before in raw
        raw = raw.replace(before, after)
    with pytest.raises(ValueError):
        bind(task, raw)


@pytest.mark.parametrize("linear", [False, True])
@pytest.mark.parametrize("policy", ["B", "C", "D", "E"])
@pytest.mark.asyncio
async def test_complete_identifiers_before_review(linear, policy):
    task, files = schedule(linear=linear)
    q, m = await offer(task, files, policy)
    assert (q is not None) == (policy != "B") and not m.promoted
    if q:
        assert q.spec.reduction.brief.process.kind == "energy"
        assert q.fields["r2"]["match"] == {"id": "S1"}
        assert q.fields["t3"]["match"] == {"id": "S01"}


@pytest.mark.parametrize("linear", [False, True])
@pytest.mark.parametrize(
    "fault",
    [
        "scale",
        "assumption",
        "negation",
        "exclude",
        "permission",
        "extra",
        "condition",
        "precision",
        "conflicting",
        "partial",
        "target",
        "missing count",
    ],
)
@pytest.mark.asyncio
async def test_unestablished_brief_gets_no_preview(linear, fault):
    task, files = schedule(linear=linear)
    head, law, output = task.split(". ")
    changes = {
        "scale": output.replace("Wh", "N*m"),
        "assumption": "Assume otherwise. " + output,
        "negation": "Do not " + output,
        "exclude": "Exclude S01. " + output,
        "permission": output + " Do not write to used.txt.",
        "extra": output + " Save the data to copy.csv.",
        "condition": "If complete, " + output,
        "precision": output + " Use significant figures.",
        "conflicting": "Power is constant over the full run. " + output,
        "partial": output.replace("total", "maximum"),
        "target": output.replace("total energy", "total charge"),
        "missing count": "Include all 4 rows. " + output,
    }
    q, m = await offer(". ".join([head, law, changes[fault]]), files)
    assert q is None and not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("linear", [False, True])
@pytest.mark.parametrize("reading", [0, 2])
async def test_counterfactual_catches_reused_rate_on_a_flat_history(linear, reading):
    task, files = schedule(linear=linear)
    raw = (
        files[SRC]
        .replace(b",4\n", b",2\n")
        .replace(b",6\n", b",2\n")
        .replace(b",2\n", f",{reading}\n".encode())
    )
    q, _ = await offer(task, {SRC: raw})
    assert q
    p = q.project
    keys = dict(p.relations[0].factors)
    calc = p.calcs["result"]
    calc["expression"] = calc["expression"].replace(keys["r2"], keys["r1"])
    assert p.physical()[0].state == State.PASS
    check = p.physical(probe=True)[0]
    assert check.state == State.FAIL and "rate change" in check.reason
    assert q.verify(q.expected).state == State.FAIL


@pytest.mark.asyncio
async def test_middle_sample_interaction():
    task, files = schedule(linear=True)
    raw = files[SRC].replace(b",4\n", b",2\n").replace(b",6\n", b",2\n")
    q, _ = await offer(task, {SRC: raw})
    p = q.project
    keys = dict(p.relations[0].factors)
    # The middle sample is one quarter of the way across this particular span.
    # Use that coincidence to manufacture a dimensionally sound bad algorithm.
    term = f"({keys['t1']} + ({keys['t3']} - {keys['t1']}) / 4)"
    calc = p.calcs["result"]
    calc["expression"] = calc["expression"].replace(keys["t2"], term)
    assert p.physical()[0].state == State.PASS
    check = p.physical(probe=True)[0]
    assert check.state == State.FAIL
    # A joint change at either end may already expose the defect. Exercise
    # both targeted middle-time challenges independently of probe order.
    law = p.relations[0]
    neighbours = [v for name, v in law.variations(p.facts) if "changed gap" in name]
    assert len(neighbours) == 2
    for facts in neighbours:
        wrong = evaluate_exact(calc["expression"], facts, calc["unit"])
        facts["result"] = facts["result"].with_exact(wrong)
        assert not law.assess(facts)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault",
    [
        "measurement",
        "identity",
        "relation",
        "locator",
        "unit",
        "source",
        "expression",
        "destination",
        "precision",
        "role",
        "version",
    ],
)
async def test_bound_evidence_survives_only_intact(fault):
    task, files = schedule(linear=True)
    q, _ = await offer(task, files)
    assert q and q.verify(q.expected).state == State.PASS
    p = q.project
    label = dict(p.relations[0].factors)["t3"]
    if fault == "measurement":
        q.fields["r1"]["value"] = "6"
    elif fault == "identity":
        q.fields["r1"]["match"] = {"id": "S1"}
    elif fault == "relation":
        p.relations = (replace(p.relations[0], linear=False),)
    elif fault == "locator":
        p.readings[label][0]["match"] = {"ID": "S1"}
    elif fault == "unit":
        q.fields["t3"]["unit"] = "s"
    elif fault == "source":
        q.fields["t1"]["files"] = []
    elif fault == "version":
        q.versions[SRC] = "0" * 64
    else:
        props = {
            "expression": {"formula": "t1*r1"},
            "destination": {"path": "/app/x.txt"},
            "precision": {"places": 2},
            "role": {"target": "mass"},
        }
        q = replace(q, spec=replace(q.spec, **props[fault]))
    assert q.verify(q.expected).state != State.PASS
    assert not q.receipt()
