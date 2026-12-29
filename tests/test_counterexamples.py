"""Only a new, independently checked alternative is an observation."""

import json

import pytest

from tests.simulator import call
from tests.test_amendment import BAD, PATH, amend, plan, propose, review
from tests.test_approval import approval


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mistake",
    [
        approval("wrong", value=72),
        approval("begin"),
        [call("revise_formula", {}, "missing")],
        [call("unknown_tool", {}, "other")],
        amend("2*" + BAD, "alternate"),
    ],
)
@pytest.mark.parametrize("correct", [approval("final"), amend(ident="final")])
async def test_one_malformed_correction_can_be_reconsidered(mistake, correct):
    ev, seen, log = await review([propose(), mistake, correct])
    assert len(ev.memory.promoted) == 1 and ev.memory.files[PATH].strip() == b"72 m"
    assert log["method_evidence"] == log["method_updates"] == log["confirmed_relations"] == 1
    assert "Nothing written" in seen[1]["messages"][-1]["content"]
    prompt = seen[1]["messages"][-1]["content"].split("\nRemaining", 1)[0]
    data = json.loads(prompt)
    assert data["check"] == "physical/displacement"
    assert data["unit"] == "m"
    assert data["replacement"] == "displacement = acceleration*duration*duration/2"
    assert "approve_formula with no arguments" in data["decision"]
    assert "source verified" not in prompt.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [approval("second", value=72), approval("second", where="old.txt")])
async def test_two_invalid_calls_still_stop_before_promotion(extra):
    ev, _, m = await review([propose(), approval("bad", value=72), extra, approval("late")])
    assert m["method_evidence"] == 1 and m["stop_reason"] == "stalled"
    assert not ev.memory.promoted and m["calls"] == 3


@pytest.mark.asyncio
async def test_unsupported_rejection_never_counts_as_progress():
    body = plan()
    body["inputs"][1]["sources"][0]["field"] = "unresolved"
    ev, _, m = await review([[call("linked_outputs", body, "unverified")], approval(), propose()])
    assert m["stop_reason"] == "stalled" and m["calls"] == 2
    assert not ev.memory.promoted and not m["method_evidence"]


@pytest.mark.asyncio
async def test_repeated_bad_methods_do_not_extend_progress():
    ev, _, m = await review(
        [propose(), amend("2*" + BAD), amend("3*" + BAD, "attempt"), approval("late")]
    )
    assert not ev.memory.promoted and m["method_evidence"] == 1
    assert m["calls"] == 3 and m["stop_reason"] == "stalled"
