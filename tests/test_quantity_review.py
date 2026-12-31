"""A user-supplied expression and destination must survive a single review."""

import json

import pytest

from tests.simulator import Evaluator, Model, call, server

BASE = (
    "Read teststand.txt. Calculate thrust = pressure * piston. "
    "Write thrust in N to force.txt as a number only."
)
DATA = {"/app/teststand.txt": b"pressure: 450 kPa\npiston: 84 cm2\n"}
FILE = "/app/force.txt"


@pytest.mark.asyncio
async def test_reviewed_calculation_reaches_the_worker_and_saved_file():
    async with Model([[call("save_result", {}, "approve")]]) as model, server(model, "E") as url:
        runner = Evaluator(DATA, BASE, model, real_storage=True)
        await runner.run(url)
    # 450,000 Pa x 0.0084 square metres.
    assert runner.memory.files.get(FILE) == b"3780\n"
    assert runner.memory.files["/app/teststand.txt"] == DATA["/app/teststand.txt"]
    assert [p for _, p, _ in runner.memory.promoted] == [FILE]
    (audit,) = [r for r in runner.logs if r.get("event") == "source_audit"]
    assert audit["failed"] == 0 and audit["checks"] > 0
    assert runner.logs[-1]["quantity_verified"]
    assert runner.logs[-1]["check_failures"] == runner.logs[-1]["unknown_checks"] == 0
    assert runner.logs[-1]["calls"] == 1
    assert "pressure * piston" in json.dumps(model.seen[0])


def names(request):
    return [t["function"]["name"] for t in request["tools"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event", ["text", "batch", "argument", "other_action", "expand", "replaced", "existing"]
)
async def test_preview_alone_never_commits_an_unapproved_or_stale_answer(event):
    def act(request):
        assert names(request) == ["save_result", "show_tools"]
        if event == "replaced":
            runner.memory.files["/app/teststand.txt"] = DATA["/app/teststand.txt"].replace(
                b"450", b"250"
            )
        if event == "existing":
            runner.memory.files[FILE] = b"supplied"
        return {
            "text": "I agree.",
            "argument": [call("save_result", {"number": "123"}, "proposal")],
            "other_action": [call("write_file", {"path": FILE, "content": "123"}, "other")],
            "batch": [call("save_result", {}, "a"), call("save_result", {}, "b")],
            "expand": [call("show_tools", {}, "inspect")],
        }.get(event, [call("save_result", {}, "only")])

    async with (
        Model([act, "Review required.", "No change.", "Unresolved."]) as model,
        server(model, "E") as url,
    ):
        runner = Evaluator(DATA, BASE, model)
        await runner.run(url)
    assert runner.memory.files.get(FILE) == (b"supplied" if event == "existing" else None)
    assert not runner.memory.promoted
    assert runner.logs[-1]["quantity_offered"]
    assert not runner.logs[-1]["quantity_verified"]
    if event == "expand":
        assert "linked_outputs" in names(model.seen[1]) and "save_result" not in names(model.seen[1])


@pytest.mark.asyncio
@pytest.mark.parametrize("policy,mode", [("B", "guided"), ("E", "full")])
async def test_unaffected_control_and_full_menu(policy, mode):
    async with (
        Model(["No change."] * 5) as model,
        server(model, policy, injected={"AXIOM_INTERFACE": mode}) as url,
    ):
        runner = Evaluator(DATA, BASE, model)
        await runner.run(url)
    assert "save_result" not in names(model.seen[0])
    assert "linked_outputs" in names(model.seen[0])
    assert not runner.logs[-1]["quantity_offered"]


@pytest.mark.asyncio
async def test_model_can_explicitly_choose_regular_linked_plan():
    plan = dict(
        inputs=[
            dict(
                key="p", value=450, unit="kPa", sources=[dict(path="teststand.txt", field="pressure")]
            ),
            dict(key="a", value=84, unit="cm2", sources=[dict(path="teststand.txt", field="piston")]),
        ],
        calculations=[dict(key="thrust", expression="p*a", unit="N")],
        outputs=[dict(path=FILE, text="{{thrust}}")],
    )
    async with (
        Model(
            [
                [call("show_tools", {}, "expanded")],
                [call("linked_outputs", plan, "explicit")],
                "Finished.",
            ]
        ) as model,
        server(model, "E") as url,
    ):
        runner = Evaluator(DATA, BASE, model)
        await runner.run(url)
    assert runner.memory.files[FILE] == b"3780\n"
    assert not runner.logs[-1]["quantity_verified"]
    assert any(r["event"] == "source_audit" for r in runner.logs)


@pytest.mark.asyncio
async def test_failed_reopen_does_not_confirm_the_proposal():
    async with (
        Model([[call("save_result", {}, "only")], "Review.", "Unresolved.", "Hold."]) as model,
        server(model, "E") as url,
    ):
        runner = Evaluator(DATA, BASE, model)
        runner.memory.corrupt = (1, 0)
        await runner.run(url)
    assert not runner.logs[-1]["quantity_verified"]
    assert runner.memory.files.get(FILE) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["source", "same_value", "file"])
async def test_changed_evidence_during_closing_review_never_confirms(changed):
    class LateChange(Evaluator):
        changed = False
        reopened = False

        async def answer(self, msg):
            if self.memory.promoted and msg["type"] == "read_file" and msg["path"] == FILE:
                if self.reopened and not self.changed:
                    source = "/app/teststand.txt"
                    self.changed = True
                    if changed == "file":
                        self.memory.files[FILE] = b"unrelated"
                    elif changed == "same_value":
                        self.memory.files[source] += b"\n"
                    else:
                        self.memory.files[source] = DATA[source].replace(b"450", b"800")
                self.reopened = True
            return await super().answer(msg)

    async with (
        Model([[call("save_result", {}, "only")], "Review.", "Unresolved.", "Hold."]) as model,
        server(model, "E") as url,
    ):
        runner = LateChange(DATA, BASE, model)
        answer = await runner.run(url)
    assert runner.changed
    assert not runner.logs[-1]["quantity_verified"] and "Verified thrust" not in answer
    assert [p for _, p, _ in runner.memory.promoted] == [FILE]
    assert runner.memory.files[FILE] == (b"unrelated" if changed == "file" else b"3780\n")
