"""A displayed calculation is an option. It is never consent to publish."""

from __future__ import annotations

import json
from time import monotonic

import pytest

from axiom.checks.steady import SteadyBalance
from axiom.control import Budget
from axiom.repair import Regression
from tests.simulator import Evaluator, Model, call, server
from tests.test_schedules import CORRECT, EXPECTED, TEXT, UPDATES, build, sources


@pytest.mark.asyncio
async def test_preview_matches_exact_unrounded_primary_schedule():
    p, m, f = await build()
    offer = f.proposal(p.io, p.budget, p.policy)
    view = json.loads(offer.preview)
    assert set(view["deliverables"]) == p.io.contracts.outputs.keys()
    assert view["worksheet"] == "Station"
    assert view["headers"] == ["Asset ID", "Power (W)"]
    assert view["expressions"] == CORRECT
    assert view["calculated_rows"] == [["Y4", "1.2"], ["004", "3.6"], ["Y40", "3"]]
    assert view["rows"][1][-1] == ["B"]
    assert not p.facts and not p.saved and not m.promoted and not p.io.written


@pytest.mark.asyncio
async def test_same_check_is_run_before_the_offer_and_on_approval(monkeypatch):
    p, m, f = await build()
    offer = f.proposal(p.io, p.budget, p.policy)
    monkeypatch.setattr(SteadyBalance, "candidate", lambda r: "*".join(k for _, k in r.factors) + "/2")
    assert f.proposal(p.io, p.budget, p.policy) is None
    assert not m.promoted
    p.plan(**f.compile(offer.restore(f)))
    m.files[UPDATES] = b"An update outside this session"
    with pytest.raises((Regression, ValueError)):
        await p.first_save(dependencies=f.versions)
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["inputs", "versions", "instructions", "order", "catalog", "output"])
async def test_acceptance_is_bound_to_the_reviewed_record_and_layout(change):
    p, m, f = await build()
    offer = f.proposal(p.io, p.budget, p.policy)
    row = f.forms[0]
    if change == "inputs":
        next(iter(row.inputs.values()))["value"] = "0"
    elif change == "versions":
        f.versions.clear()
    elif change == "instructions":
        row.instructions += " Superseded."
    elif change == "order":
        row.layout.record = "other"
    elif change == "catalog":
        next(iter(row.catalog.values()))["issues"] = []
    else:
        row.outputs = ("/app/else.csv",)
    with pytest.raises(ValueError, match="changed"):
        offer.restore(f)
    assert not m.promoted


@pytest.mark.asyncio
async def test_no_preview_for_an_unaudited_or_late_task():
    p, m, f = await build()
    assert f.proposal(p.io, p.budget, "B") is None
    late = Budget(120, 200000, started=monotonic() - 113)
    assert f.proposal(p.io, late, "E") is None
    p.io.written["x"] = "old"
    assert f.proposal(p.io, p.budget, "E") is None
    assert not m.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "choice", ["accept", "manual", "ordinary", "empty", "unexpected", "multiple", "no", "mixed"]
)
async def test_model_controls_schedule_approval_over_real_transport(choice):
    yes = call("approve_schedule", {}, "accept")
    manual = call("fill_table", CORRECT, "explicit")
    actions = {
        "accept": [[yes], [call("finish_table", {}, "done")]],
        "manual": [[manual], [call("finish_table", {}, "done")]],
        "ordinary": [[call("show_tools", {}, "all")], [yes]],
        "empty": [],
        "unexpected": [[call("approve_schedule", {"override": True}, "bad")]],
        "multiple": [[yes, call("approve_schedule", {}, "repeat")]],
        "mixed": [[manual, yes]],
        "no": [[call("show_tools", {}, "abstain")]],
    }
    script = [*actions[choice], "No output.", "Still no output.", "End."]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(sources(), TEXT, model, real_storage=True)
        answer = await ev.run(url)
    initial = model.seen[0]
    assert {t["function"]["name"] for t in initial["tools"]} == {
        "show_tools",
        "approve_schedule",
        "fill_table",
    }
    assert "calculated_rows" in initial["messages"][1]["content"]
    assert "004" not in initial["messages"][0]["content"]
    assert all(ev.memory.files[k] == v for k, v in sources().items())
    metrics = [r for r in ev.logs if "tool_calls" in r][0]
    assert metrics["schedule_offered"]
    assert metrics["schedule_accepted"] == (choice == "accept")
    if choice in {"accept", "manual"}:
        assert "004" in answer
        assert ev.memory.files["/app/values.csv"] == EXPECTED
        assert len(ev.memory.promoted) == 3
        assert metrics["confirmed_relations"] == 3
    else:
        assert not ev.memory.promoted
        assert not metrics["schedule_accepted"]
