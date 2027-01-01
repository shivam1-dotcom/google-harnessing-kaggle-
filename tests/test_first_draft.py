"""Offer the same guarded draft before a first reply only when explicitly enabled."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_calculation_draft import DATA, DEST, FIRST, SECOND, SRC, TASK, names, propose

MODE = {"AXIOM_EARLY_DRAFT": "1"}
ALT = "/app/deflection.txt"


def consent():
    return [call("save_result", {}, "confirm")]


def manual():
    return [call("show_tools", {}, "full")]


def materials(split):
    if not split:
        return TASK, dict(DATA)
    return TASK.replace("rig.txt", "rig.txt and deflection.txt"), {
        SRC: b"springRate: 20 N/m\n",
        ALT: b"travel: 500 mm\n",
    }


@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.asyncio
async def test_check_from_the_initial_turn(policy, split):
    task, files = materials(split)

    def review(req):
        assert DEST not in runner.memory.files and not runner.memory.promoted
        assert names(req) == ["save_result", "show_tools"]
        text = req["messages"][-1]["content"]
        assert FIRST in text and SECOND in text and "2.5" in text
        return consent()

    async with (
        Model([propose(FIRST, "one"), propose(SECOND, "two"), review, "Done."]) as m,
        server(m, policy, injected=MODE) as url,
    ):
        runner = Evaluator(dict(files), task, m, real_storage=True)
        await runner.run(url)
    assert len(m.seen) == 3
    assert names(m.seen[0]) == names(m.seen[1]) == ["draft_result", "show_tools"]
    assert "500" in json.dumps(m.seen[0])
    fresh = json.dumps(m.seen[1])
    assert len(m.seen[1]["messages"]) == 2
    for hint in ("500", "2.5", FIRST, "target_dimensions", "springRate*travel**2"):
        assert hint not in fresh
    assert [path for _, path, _ in runner.memory.promoted] == [DEST]
    assert runner.memory.files[DEST] == b"2.5\n"
    assert all(runner.memory.files[k] == v for k, v in files.items())
    stats = runner.logs[-1]
    assert stats["draft_initial"] and stats["draft_started"] and stats["draft_agreement"]
    assert stats["draft_accepted"] and stats["quantity_verified"] and stats["calls"] == 3
    assert not stats["draft_after_reads"] and not stats["read_loop"]


@pytest.mark.parametrize(
    "condition",
    [
        "default",
        "zero",
        "other",
        "B",
        "full",
        "instruction",
        "no access",
        "existing",
        "budget",
        "revision",
        "record",
        "only read",
        "mixed evidence",
    ],
)
@pytest.mark.asyncio
async def test_leave_the_existing_workflow_available(condition):
    policy = "B" if condition == "B" else "E"
    settings = dict(MODE)
    data = dict(DATA)
    task = TASK
    if condition == "full":
        settings["AXIOM_INTERFACE"] = "full"
    if condition == "default":
        settings = {}
    if condition in ("zero", "other"):
        settings["AXIOM_EARLY_DRAFT"] = "0" if condition == "zero" else "yes"
    if condition == "budget":
        settings["AXIOM_TOKEN_CAP"] = "8000"
    if condition == "no access":
        task = task.replace("Read", "Do not open")
    if condition == "existing":
        data[DEST] = b"prior result"
    if condition == "only read":
        task = task.replace("Write", "Do not write")
    if condition == "instruction":
        task = task.replace("Find", "If the batch passes inspection, find")
    if condition == "revision":
        data[SRC] += b"Rev 2 invalidates the original springRate.\n"
    if condition == "record":
        data[SRC] += b"travel: 600 mm\n"
    if condition == "mixed evidence":
        data[SRC] += b"Annotated free text.\n"
    async with (
        Model(["Consider.", "Check.", "Wait."]) as m,
        server(m, policy, injected=settings) as url,
    ):
        runner = Evaluator(dict(data), task, m)
        await runner.run(url)
    # A tight cap can prevent even the ordinary first request.
    assert m.seen or condition == "budget"
    assert not m.seen or "draft_result" not in names(m.seen[0])
    assert not runner.logs[-1].get("draft_initial")
    assert not runner.memory.promoted
    assert all(runner.memory.files[p] == raw for p, raw in data.items())


@pytest.mark.parametrize(
    "event",
    [
        "no approval",
        "caption",
        "batch",
        "different",
        "number",
        "signature",
        "changed first",
        "changed second",
        "changed final",
        "destination",
    ],
)
@pytest.mark.asyncio
async def test_do_not_promote_incomplete_or_superseded_drafts(event):
    task, data = materials(True)

    def act(step, expr):
        def receive(req):
            assert DEST not in runner.memory.files
            if event == "changed " + step:
                runner.memory.files[ALT] = b"travel: 500.0 mm\n"
            if step == "final":
                if event == "no approval":
                    return "Please save."
                if event == "batch":
                    return consent() + manual()
                if event == "caption":
                    return [call("save_result", {"value": "2.5"}, "tampered")]
                if event == "destination":
                    runner.memory.files[DEST] = b"pre-existing"
                return consent()
            if event == "different" and step == "second":
                expr2 = "springRate*travel**2"
            elif event == "number":
                expr2 = "2.5"
            elif event == "signature":
                expr2 = "F*x"
            else:
                expr2 = expr
            return propose(expr2, step)

        return receive

    actions = [act("first", FIRST), act("second", SECOND), act("final", None)]
    if event in {"number", "signature", "changed first"}:
        actions = actions[:1]
    if event in {"different", "changed second"}:
        actions = actions[:2]
    async with (
        Model(actions + ["Stop.", "Check.", "No action."]) as m,
        server(m, "E", injected=MODE) as url,
    ):
        runner = Evaluator(dict(data), task, m)
        await runner.run(url)
    assert names(m.seen[0])[0] == "draft_result" and runner.logs[-1]["draft_initial"]
    assert not runner.memory.promoted and not runner.logs[-1]["quantity_verified"]
    assert runner.memory.files.get(DEST) == (b"pre-existing" if event == "destination" else None)


@pytest.mark.parametrize("during", ("first", "second", "review"))
@pytest.mark.asyncio
async def test_expand_menu_returns_the_unmodified_assignment(during):
    actions = [propose(FIRST, "first"), propose(SECOND, "second")]
    script = actions[: ("first", "second", "review").index(during)] + [
        manual(),
        "Check.",
        "Stop.",
        "No action.",
    ]
    async with Model(script) as m, server(m, "D", injected=MODE) as url:
        runner = Evaluator(dict(DATA), TASK, m)
        await runner.run(url)
    assert runner.logs[-1]["draft_initial"]
    expanded = m.seen[("first", "second", "review").index(during) + 1]
    assert {"read_file", "write_file"} <= set(names(expanded))
    assert {"draft_result", "save_result"}.isdisjoint(names(expanded))
    assert TASK in expanded["messages"][1]["content"]
    assert not runner.memory.promoted and DEST not in runner.memory.files
