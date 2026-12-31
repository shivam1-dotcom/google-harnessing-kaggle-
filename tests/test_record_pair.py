"""Conflicting approvals need two readings, exact units and an unchanged decision."""

from dataclasses import replace
from fractions import Fraction

import pytest

from axiom import status_condition
from axiom.checks import State
from axiom.checks.pair import Comparison, Measurement
from axiom.repair import Regression
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server
from tests.test_approval_pair import DEST, LEFT, RIGHT, TEXT, A, B, C


@pytest.mark.parametrize(
    "bad",
    [
        b"status: approved\nstatus: approved",
        b"status: approved\nno measure",
        b"status: approved\nlength: 1",
        b"status: approved\nlength: 1 m\nnote: yes",
        b"status: current\nlength: 1 m",
        b"Status=approved\n//: 18 m",
        b"status: approved\nlength: 1_000 mm",
        b"status: approved\nlength: 2 ft or 3 ft",
        b"status=approved\nlength=1e90000 m",
        b"status=approved\nlength=0.003 c",
        b"status=approved\nlength=1a mm",
        b"status=approved\nlength=3 m\x00",
        b"status: approved\nlength: 1 mm\nlength: 2 mm",
        b"",
        b"\xff",
        b" " * 16001,
    ],
)
def test_numeric_reader_rejects_missing_ambiguous_or_untrusted_records(bad):
    with pytest.raises(ValueError):
        Measurement.from_record(bad, "approved")


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("equal", [False, True])
@pytest.mark.asyncio
async def test_numeric_details_use_task_order_and_common_units(reverse, equal):
    docs = (A, B if equal else C)
    left, right = reversed(docs) if reverse else docs
    p, m = project({RIGHT: right, LEFT: left}, TEXT)
    gate = await status_condition.inspect_status(p.io)
    pair = gate.comparison
    assert pair.decision == gate.decision == ("open" if equal else "withheld")
    expected = Fraction("1.2") if equal else Fraction("1.2001")
    assert (pair.first.canonical, pair.second.canonical) == (
        (expected, Fraction("1.2")) if reverse else (Fraction("1.2"), expected)
    )
    assert gate.guide().startswith("In the order given")
    assert ("1.2001 m" in gate.guide()) != equal
    assert (await gate.check(p.io)).state == State.PASS
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["decision", "comparison", "reader", "missing", "reverse"])
async def test_neither_route_can_decide_alone(monkeypatch, change):
    p, mem = project({LEFT: A, RIGHT: C}, TEXT)
    gate = await status_condition.inspect_status(p.io)
    assert gate.decision == "withheld" and gate.confirmable
    if change == "decision":
        gate = replace(gate, decision="open")
    elif change == "comparison":
        gate = replace(gate, comparison=replace(gate.comparison, second=gate.comparison.first))
    elif change == "missing":
        gate = replace(gate, comparison=None)
    elif change == "reverse":
        gate = replace(gate, comparison=Comparison(gate.comparison.second, gate.comparison.first))
    else:
        monkeypatch.setattr(status_condition.Agreement, "decide", lambda *_: "open")
    assert not await gate.current(p.io)
    assert (await gate.check(p.io)).state == State.UNKNOWN
    with pytest.raises(Regression):
        await gate.permission(p.io)
    assert not mem.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["round", "unit", "source", "field", "status", "drop"])
async def test_corrupt_catalog_does_not_authorize_publication(fault, monkeypatch):
    p, m = project({LEFT: A, RIGHT: C}, TEXT)
    index = status_condition.index

    def corrupt(blocks):
        groups = index(blocks)
        _, rows = next(iter(groups.values()))
        first, second = rows
        if fault == "round":
            rows[1] = replace(second, value=second.value * 0 + 120)
        if fault == "unit":
            rows[1] = replace(second, unit="m")
        if fault == "source":
            rows[1] = replace(second, source=first.source)
        if fault == "field":
            rows[1] = replace(second, field="width")
        if fault == "status":
            rows[1] = replace(second, source=replace(second.source, status="draft"))
        if fault == "drop":
            rows.pop()
        return groups

    monkeypatch.setattr(status_condition, "index", corrupt)
    gate = await status_condition.inspect_status(p.io)
    assert gate.decision == "unknown" and gate.comparison is None
    assert (await gate.check(p.io)).state == State.UNKNOWN and not gate.confirmable
    assert not m.promoted


@pytest.mark.asyncio
async def test_differing_titles_cannot_be_waved_through_by_the_general_reader(monkeypatch):
    p, _ = project({LEFT: A, RIGHT: B.replace(b"APPROVED", b"DRAFT")}, TEXT)
    monkeypatch.setattr(status_condition.Agreement, "decide", lambda *_: "open")
    gate = await status_condition.inspect_status(p.io)
    assert gate.decision == "unknown" and not gate.confirmable


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", ["7.2", "7.2000000000000000000000000000001"])
async def test_independent_values_preserve_a_subdisplay_difference(amount):
    first = "flow: 2 L/s\nstatus: approved\n"
    second = f"status: approved\nflow: {amount} m3/h\n"
    text = TEXT.replace("lengths", "flows").replace("length in mm", "flow in L/s")
    p, _ = project({LEFT: first.encode(), RIGHT: second.encode()}, text)
    gate = await status_condition.inspect_status(p.io)
    assert gate.decision == ("open" if amount == "7.2" else "withheld")
    assert gate.comparison.second.canonical == Fraction(amount) / 3600
    assert await gate.current(p.io)


@pytest.mark.asyncio
async def test_approval_reply_contains_only_the_prescribed_word():
    def accept(request):
        turn = request["messages"][-1]["content"]
        assert "1.2 m and 1.2001 m" in turn
        return [call("confirm_no_change", {}, "ok")]

    originals = {LEFT: A, RIGHT: C, DEST: b"original\n"}
    async with Model([accept, "Stop."]) as model, server(model, "E") as url:
        run = Evaluator(originals, TEXT, model, real_storage=True)
        assert await run.run(url) == "RECHECK"
    assert run.logs[-1]["status_acknowledged"]
    assert run.memory.files == originals and not run.memory.promoted
