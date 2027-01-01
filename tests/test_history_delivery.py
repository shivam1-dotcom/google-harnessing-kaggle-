"""Exercise the full review, file snapshot and closing audit for a rate history."""

import pytest

import taskbridge
from axiom.repair import Regression
from tests.simulator import Evaluator, Model, call, server
from tests.test_quantity_contract import accept, offer
from tests.test_rate_tables import OUT, schedule

SRC = "/app/run.csv"


def approval():
    return [call("save_result", {}, "review")]


def expand():
    return [call("show_tools", {}, "all")]


def names(request):
    return [d["function"]["name"] for d in request["tools"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("linear", [False, True])
@pytest.mark.parametrize(
    "event", ["value", "identity", "order", "source edition", "destination", "transaction"]
)
async def test_no_publication_after_a_changed_snapshot(event, linear):
    task, data = schedule(linear=linear)
    q, m = await offer(task, data)
    assert q
    raw = data[SRC]
    if event == "value":
        m.files[SRC] = raw.replace(b",4\n", b",7\n")
    elif event == "identity":
        m.files[SRC] = raw.replace(b"S01", b"S11")
    elif event == "order":
        header, *rows = raw.splitlines()
        m.files[SRC] = b"\n".join([header, *reversed(rows)]) + b"\n"
    elif event == "source edition":
        m.files[SRC] = raw.replace(b"\n", b"\r\n")
    elif event == "destination":
        m.files[OUT] = b"preexisting"
    else:
        m.fail_index = (1, 0)
    with pytest.raises((Regression, taskbridge.TaskError)):
        await accept(q)
    assert m.files.get(OUT) == (b"preexisting" if event == "destination" else None)
    assert not q.receipt()


@pytest.mark.asyncio
@pytest.mark.parametrize("linear", [False, True])
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize("inspect", [False, True])
async def test_explicit_approval_is_required_for_delivery(linear, policy, inspect):
    task, data = schedule(linear=linear)
    expected = b"1900\n" if linear else b"2800\n"

    def allow(request):
        assert names(request)[0] == "save_result" and OUT not in runner.memory.files
        assert "S01" in request["messages"][-1]["content"]
        assert "all 3 rows" in request["messages"][-1]["content"]
        return approval()

    actions = [expand(), [call("read_file", {"path": SRC}, "read")], allow] if inspect else [allow]
    async with Model(actions) as model, server(model, policy) as url:
        runner = Evaluator(data, task, model, real_storage=True)
        await runner.run(url)
    assert [path for _, path, _ in runner.memory.promoted] == [OUT]
    assert runner.memory.files[OUT] == expected and runner.memory.files[SRC] == data[SRC]
    stats = runner.logs[-1]
    assert stats["calls"] == len(actions)
    assert stats["quantity_revisited"] is inspect
    assert stats["quantity_verified"] and stats["check_failures"] == stats["unknown_checks"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event", ["words", "batch", "override", "revised", "stale_manual", "wrong_manual", "wrong_units"]
)
async def test_different_path_does_not_release_the_review(event):
    task, data = schedule()

    def act(request):
        if event in {"revised", "stale_manual"}:
            runner.memory.files[SRC] = data[SRC].replace(b",4\n", b",9\n")
        if event == "words":
            return "Save that."
        if event == "batch":
            return approval() + [call("show_tools", {}, "more")]
        if event == "override":
            return [call("save_result", {"answer": "2.8"}, "review")]
        if event == "revised":
            return approval()
        assert "write_file" in names(request)
        content = {"wrong_manual": "1900\n", "stale_manual": "2800\n", "wrong_units": "2800 Wh\n"}[
            event
        ]
        return [call("write_file", dict(path=OUT, content=content), "typed")]

    actions = [act, "Review.", "Hold.", "No change."]
    if event in {"stale_manual", "wrong_manual", "wrong_units"}:
        actions.insert(0, expand())
    async with Model(actions) as model, server(model, "E") as url:
        runner = Evaluator(data, task, model)
        await runner.run(url)
    assert OUT not in runner.memory.files and not runner.memory.promoted
    assert runner.logs[-1]["quantity_offered"] and not runner.logs[-1]["quantity_verified"]


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["time", "same value", "line"])
async def test_final_audit_rechecks_inputs_and_contents(event):
    task, data = schedule(linear=True)

    class Change(Evaluator):
        changed = False
        reopened = False

        async def answer(self, msg):
            if self.memory.promoted and msg["type"] == "read_file" and msg["path"] == OUT:
                if self.reopened and not self.changed:
                    self.changed = True
                    if event == "time":
                        self.memory.files[SRC] = data[SRC].replace(b",11,", b",12,")
                    elif event == "same value":
                        self.memory.files[SRC] = data[SRC].replace(b",11,", b",11.0,")
                    else:
                        self.memory.files[OUT] = b"external edit"
                self.reopened = True
            return await super().answer(msg)

    async with (
        Model([approval(), "Inspect.", "Hold.", "Check failed."]) as model,
        server(model, "E") as url,
    ):
        runner = Change(data, task, model)
        answer = await runner.run(url)
    assert runner.changed and not runner.logs[-1]["quantity_verified"]
    assert "Verified energy" not in answer
    assert runner.memory.files[OUT] == (b"external edit" if event == "line" else b"1900\n")
    assert [path for _, path, _ in runner.memory.promoted] == [OUT]
