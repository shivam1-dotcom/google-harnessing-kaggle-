"""Approval on a real socket is tied to the inspected numbers and final location."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_quantity_review import names
from tests.test_remainder import CASES, GROSS, IDS, SOURCE, TARGET, problem

FLAGS = {"AXIOM_BALANCE_REVIEW": "1"}


@pytest.mark.asyncio
@pytest.mark.parametrize("record", CASES, ids=IDS)
@pytest.mark.parametrize("policy", "CDE")
async def test_exact_balance_requires_explicit_approval_and_a_new_file(record, policy):
    task, files = problem(record)
    async with (
        Model([[call("save_result", {}, "save")]]) as model,
        server(model, policy, injected=FLAGS) as relay,
    ):
        trial = Evaluator(dict(files), task, model, real_storage=True)
        await trial.run(relay)
    assert names(model.seen[0]) == ["save_result", "show_tools"]
    message = json.dumps(model.seen[0]["messages"])
    assert "whole - deduction" in message and all(s in message for s in (record.before, record.after))
    assert trial.memory.files[SOURCE] == files[SOURCE]
    assert [path for _, path, _ in trial.memory.promoted] == [TARGET]
    assert trial.memory.files[TARGET] == b"8\n"
    end = trial.logs[-1]
    assert end["quantity_verified"] and end["calls"] == 1 and not end["unknown_checks"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event", ["similar", "newer", "destination", "extra", "decline", "words", "duplicate"]
)
async def test_ambiguity_does_not_trigger_a_write(event):
    task, files = problem(GROSS)

    def choose(request):
        assert names(request) == ["save_result", "show_tools"]
        if event == "similar":
            trial.backing_file(SOURCE).write_bytes(files[SOURCE].replace(b"3000 g", b"3 kg"))
        elif event == "newer":
            trial.backing_file(SOURCE).write_bytes(problem(GROSS, 15)[1][SOURCE])
        elif event == "destination":
            trial.backing_file(TARGET).write_bytes(b"external decision")
        elif event == "extra":
            return [call("save_result", {"file": "other.txt"}, "move")]
        elif event == "decline":
            return [call("show_tools", {}, "edit")]
        elif event == "words":
            return "Accepted."
        elif event == "duplicate":
            return [call("save_result", {}, "one"), call("save_result", {}, "two")]
        return [call("save_result", {}, "save")]

    async with (
        Model([choose, "Stop.", "Stop.", "Stop."]) as model,
        server(model, "E", injected=FLAGS) as relay,
    ):
        trial = Evaluator(dict(files), task, model, real_storage=True)
        await trial.run(relay)
    end = trial.logs[-1]
    assert end["quantity_offered"] and not end["quantity_verified"]
    assert not trial.memory.promoted
    assert trial.memory.files.get(TARGET) == (b"external decision" if event == "destination" else None)
    assert "/app/other.txt" not in trial.memory.files


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy,flag,interface", [("B", "1", "guided"), ("E", "0", "guided"), ("E", "1", "full")]
)
async def test_disabled_or_baseline_worker_keeps_its_tool_menu(policy, flag, interface):
    task, files = problem(GROSS)
    async with (
        Model(["Stop."] * 4) as model,
        server(
            model, policy, injected={"AXIOM_INTERFACE": interface, "AXIOM_BALANCE_REVIEW": flag}
        ) as relay,
    ):
        trial = Evaluator(dict(files), task, model, real_storage=True)
        await trial.run(relay)
    assert "save_result" not in names(model.seen[0])
    assert not trial.logs[-1]["quantity_offered"] and not trial.memory.promoted
