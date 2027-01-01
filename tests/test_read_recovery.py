"""Two complete derivations and an explicit review after redundant reads."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_calculation_draft import DATA, DEST, FIRST, RECOVERY, SECOND, SRC, TASK, names, propose
from tests.test_read_history import ARM, BOTH, TWO, read


@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("split", [False, True], ids=["one", "two"])
@pytest.mark.parametrize("real", [False, True], ids=["memory", "disk"])
@pytest.mark.asyncio
async def test_repeated_full_reads_allow_one_review(policy, split, real):
    data, task = (BOTH, TWO) if split else (DATA, TASK)
    steps = [read()]
    if split:
        steps.append(read(ARM, "arm"))
    steps.append(read("rig.txt", "again"))
    n = len(steps)
    steps.extend(
        [propose(FIRST, "first"), propose(SECOND, "second"), [call("save_result", {}, "approve")]]
    )
    async with Model(steps) as model, server(model, policy, injected=RECOVERY) as url:
        run = Evaluator(data, task, model, real_storage=real)
        answer = await run.run(url)
    assert run.memory.files.get(DEST) == b"2.5\n"
    assert all(run.memory.files.get(k) == v for k, v in data.items())
    assert [p for _, p, _ in run.memory.promoted] == [DEST]
    assert "Physical applicability requires independent review" in answer
    assert len(model.seen) == n + 3
    assert all("draft_result" not in names(t) for t in model.seen[:n])
    first, second, approval = model.seen[n:]
    assert names(first) == names(second) == ["draft_result", "show_tools"]
    assert names(approval) == ["save_result", "show_tools"]
    assert len(second["messages"]) == 2
    for value in ("500", "2.5", FIRST, "original_measurements", "tool_call_id"):
        assert value not in json.dumps(second)
    review = approval["messages"][-1]["content"]
    assert FIRST in review and SECOND in review and "2.5" in review
    log = run.logs[-1]
    assert log["read_loop"] and log["draft_after_reads"] and log["draft_started"]
    assert log["draft_agreement"] and log["draft_accepted"] and log["quantity_verified"]
    assert log["stop_reason"] == "receipt" and log["calls"] == n + 3


@pytest.mark.parametrize(
    "variant",
    [
        "disagree",
        "failed",
        "changed",
        "late change",
        "new file",
        "decline",
        "batch",
        "stale id",
        "override",
        "menu",
        "same again",
    ],
)
@pytest.mark.asyncio
async def test_repeated_reads_cannot_approve_without_a_matching_review(variant):
    def first(req):
        if variant == "failed":
            return propose("unknown", "first")
        if variant == "menu":
            return [call("show_tools", {}, "menu")]
        if variant == "same again":
            return read(ident="new")
        if variant == "stale id":
            return propose(FIRST, "one")
        return propose(FIRST, "first")

    def second(req):
        if variant == "changed":
            runner.memory.files[SRC] = DATA[SRC].replace(b"500", b"450")
        if variant == "menu":
            return read(ident="revisit")
        return propose("springRate*travel**2" if variant == "disagree" else SECOND, "second")

    def review(req):
        if variant == "late change":
            runner.memory.files[SRC] = DATA[SRC] + b"\n"
        if variant == "new file":
            runner.memory.files[DEST] = b"operator"
        if variant == "decline":
            return "Please stop."
        if variant == "batch":
            return [call("save_result", {}, "a"), call("save_result", {}, "b")]
        return [call("save_result", {"amount": 2.5} if variant == "override" else {}, "test")]

    steps = [read(), read(ident="two"), first, second, review, "Hold.", "No change.", "Stop."]
    async with Model(steps) as model, server(model, "E", injected=RECOVERY) as url:
        runner = Evaluator(dict(DATA), TASK, model)
        await runner.run(url)
    assert not runner.memory.promoted
    assert runner.memory.files.get(DEST) == (b"operator" if variant == "new file" else None)
    log = runner.logs[-1]
    assert log["draft_started"] and log["read_loop"] and log["draft_after_reads"]
    assert not log["quantity_saved"] and not log["quantity_verified"]
    assert sum("draft_result" in names(req) for req in model.seen) <= 2
    if variant in {"disagree", "failed", "changed", "menu", "stale id", "same again"}:
        assert not log["draft_agreement"]


@pytest.mark.asyncio
async def test_original_text_only_rescue_is_identifiable():
    async with (
        Model(["First.", "Second.", "Not sure."]) as model,
        server(model, "C", injected=RECOVERY) as url,
    ):
        runner = Evaluator(dict(DATA), TASK, model)
        await runner.run(url)
    last = runner.logs[-1]
    assert last["draft_started"] and not last["read_loop"] and not last["draft_after_reads"]
    assert not runner.memory.promoted and len(model.seen) == 3
