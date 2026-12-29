"""Only an explicit new expression may change a rejected typed proposal."""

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
async def test_rejection_and_one_malformed_decision_stop(mistake):
    ev, seen, log = await review([propose(), mistake, amend(ident="final")])
    assert not ev.memory.promoted and PATH not in ev.memory.files
    assert log["method_updates"] == log["confirmed_relations"] == 0
    assert log["stop_reason"] == "stalled" and log["calls"] == 2
    assert "Nothing written" in seen[1]["messages"][-1]["content"]
    assert "source verified" not in seen[1]["messages"][-1]["content"].lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [approval("second", value=72), approval("second", where="old.txt")])
async def test_two_invalid_calls_still_stop_before_promotion(extra):
    ev, _, m = await review([propose(), approval("bad", value=72), extra, approval("late")])
    assert m["stop_reason"] == "stalled"
    assert not ev.memory.promoted and m["calls"] == 2


@pytest.mark.asyncio
async def test_unsupported_rejection_never_counts_as_progress():
    body = plan()
    body["inputs"][1]["sources"][0]["field"] = "unresolved"
    ev, _, m = await review([[call("linked_outputs", body, "unverified")], approval(), propose()])
    assert m["stop_reason"] == "stalled" and m["calls"] == 2
    assert not ev.memory.promoted and m["method_updates"] == 0


@pytest.mark.asyncio
async def test_repeated_bad_methods_do_not_extend_progress():
    ev, _, m = await review(
        [propose(), amend("2*" + BAD), amend("3*" + BAD, "attempt"), approval("late")]
    )
    assert not ev.memory.promoted and m["method_updates"] == 0
    assert m["calls"] == 2 and m["stop_reason"] == "stalled"
