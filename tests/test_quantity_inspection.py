"""Inspecting each input can reopen an unchanged proposal for exactly one model turn."""

import pytest

from axiom.checks.preview import summary
from axiom.quantity_request import prepare_quantity
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

SRC = "/app/measures.txt"
DST = "/app/time.txt"
TASK = "Read measures.txt. Compute time = route / speed. Save the number in s to time.txt."
DATA = {SRC: b"route: 800 m\nspeed: 2 m/s\n"}
MORE = [call("show_tools", {}, "more")]
READ = [call("read_file", {"path": SRC}, "view")]
SAVE = [call("save_result", {}, "accept")]


def tools(body):
    return [t["function"]["name"] for t in body["tools"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["C", "D", "E"])
@pytest.mark.parametrize("disk", [False, True])
async def test_inspect_then_approve_is_an_explicit_decision(policy, disk):
    def accept(req):
        assert not run.memory.promoted
        assert tools(req)[0] == "save_result" and "linked_outputs" in tools(req)
        assert "400" in req["messages"][-1]["content"]
        return SAVE

    async with Model([MORE, READ, accept, "Unneeded"]) as model, server(model, policy) as url:
        run = Evaluator(DATA, TASK, model, real_storage=disk)
        await run.run(url)
    assert len(model.seen) == 3 and "save_result" not in tools(model.seen[1])
    assert run.memory.files[DST] == b"400\n" and run.memory.files[SRC] == DATA[SRC]
    assert [p for _, p, _ in run.memory.promoted] == [DST]
    log = run.logs[-1]
    assert log["quantity_response"] == "show_tools" and log["quantity_revisited"]
    assert log["quantity_verified"]
    assert any(v["event"] == "source_audit" for v in run.logs)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        "No changes please.",
        [call("save_result", {"x": 1}, "extra")],
        [call("save_result", {}, "first"), call("save_result", {}, "second")],
        [call("read_file", {"path": SRC}, "second")],
        [call("session_state", {}, "state")],
    ],
)
async def test_no_implied_consent_or_persistent_approval_button(response):
    async with Model([MORE, READ, response, "No.", "No."]) as model, server(model, "D") as url:
        run = Evaluator(DATA, TASK, model)
        await run.run(url)
    assert all("save_result" not in tools(x) for x in model.seen[3:])
    assert not run.memory.promoted and run.memory.files == DATA
    assert run.logs[-1]["quantity_revisited"] and not run.logs[-1]["quantity_verified"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["source", "created", "late", "lateoutput"])
async def test_new_or_changed_file_prevents_a_stale_commit(change):
    def read(_):
        if change == "source":
            run.backing_file(SRC).write_bytes(DATA[SRC] + b" ")
        if change == "created":
            run.backing_file(DST).write_bytes(b"earlier")
        return READ

    def next_action(req):
        if change in {"source", "created"}:
            assert "save_result" not in tools(req)
            return "Uncertain."
        assert "save_result" in tools(req)
        if change == "late":
            run.backing_file(SRC).write_bytes(DATA[SRC].replace(b"800", b"250"))
        else:
            run.backing_file(DST).write_bytes(b"earlier")
        return SAVE

    async with (
        Model([MORE, read, next_action, "Review.", "Review."]) as model,
        server(model, "E") as url,
    ):
        run = Evaluator(DATA, TASK, model, real_storage=True)
        await run.run(url)
    assert not run.memory.promoted and not run.logs[-1]["quantity_verified"]
    assert run.memory.files.get(DST) != b"400\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("one_turn", [True, False])
async def test_all_named_sources_must_be_inspected(one_turn):
    other = "/app/cruise.txt"
    text = TASK.replace("measures.txt.", "measures.txt and cruise.txt.")
    files = {SRC: b"route: 8 km\n", other: b"speed: 16 m/s\n"}
    second = [call("read_file", {"path": other}, "other")]
    actions = [READ + second] if one_turn else [READ, second]
    async with Model([MORE, *actions, SAVE, "Failed."]) as model, server(model, "E") as url:
        run = Evaluator(files, text, model)
        await run.run(url)
    assert all("save_result" not in tools(x) for x in model.seen[1:-1])
    assert run.memory.files.get(DST) == b"500\n"
    assert run.logs[-1]["quantity_revisited"] and run.logs[-1]["quantity_verified"]


@pytest.mark.asyncio
async def test_no_second_approval_after_manual_delivery():
    direct = [call("write_file", {"path": DST, "content": "400"}, "direct")]
    async with Model([MORE, direct, READ, "Saved."]) as model, server(model, "C") as url:
        run = Evaluator(DATA, TASK, model)
        await run.run(url)
    assert not run.logs[-1]["quantity_revisited"] and run.logs[-1]["quantity_checked"]
    assert [p for _, p, _ in run.memory.promoted] == [DST]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["search", "offset", "later", "omitted", "incomplete", "changed"])
async def test_partial_evidence_cannot_reinstate_a_review(mode):
    p, _ = project(DATA, TASK)
    offer = await prepare_quantity(p.io, p.budget, "E")
    raw = DATA[SRC]
    view = summary(raw, SRC)
    assert offer.observed(SRC, view)
    changed = {
        "search": summary(raw, SRC, find="speed"),
        "offset": summary(raw, SRC, start=2),
        "later": dict(view, next=40),
        "omitted": dict(view, omitted_rows=1),
        "incomplete": dict(view, partial_rows=[{"row": 2}]),
        "changed": summary(raw + b" ", SRC),
    }
    assert not offer.observed(SRC, changed[mode])
