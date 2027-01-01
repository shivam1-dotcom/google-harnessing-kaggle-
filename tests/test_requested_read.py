"""Keep the task in the first prompt and bind a measurement when read."""

import json

import pytest

from axiom.io import sha
from tests.simulator import Evaluator, Model, call, server
from tests.test_source_note import ASK, CHANGED, DEST, FILES, MENTION, SAME, SOURCE
from tests.test_source_note_worker import finish, save


def read(ident="levels", **options):
    return call("read_file", {"path": "bench.txt", **options}, ident)


@pytest.mark.asyncio
@pytest.mark.parametrize("control", [None, "0", "true", "yes", "2"])
@pytest.mark.parametrize("task", [ASK, MENTION])
async def test_ordinary_first_message_has_no_automatic_note(control, task):
    settings = {} if control is None else {"AXIOM_SOURCE_NOTE": control}
    async with Model(finish("Need a method.")) as model, server(model, "E", injected=settings) as url:
        run = Evaluator(FILES, task, model)
        await run.run(url)
    assert model.seen[0]["messages"][1]["content"] == task
    assert "91 cm" not in str(model.seen[0])
    assert not run.logs[-1]["source_context"] and not run.logs[-1]["source_reminder"]
    assert run.memory.files == FILES and not run.memory.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
async def test_bind_a_complete_read_without_changing_the_prompt(policy):
    async with Model(finish([read()], [save()])) as model, server(model, policy) as url:
        run = Evaluator(FILES, ASK, model, real_storage=True)
        await run.run(url)
    assert model.seen[0]["messages"][1]["content"] == ASK
    assert model.seen[1]["messages"][1]["content"] == ASK
    assert "91 cm" in model.seen[1]["messages"][-1]["content"]
    assert run.memory.files[DEST] == b"0\n" and run.memory.files[SOURCE] == SAME
    (journal,) = [json.loads(d) for p, d in run.memory.files.items() if p.endswith(".journal")]
    assert journal["dependencies"] == {SOURCE: sha(SAME)}
    end = run.logs[-1]
    assert end["source_from_read"] and not end["source_context"] and not end["source_reminder"]
    assert end["unknown_checks"] == end["check_failures"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event", ["removed", "line ending", "edited", "offset", "search", "batch", "complete"]
)
async def test_same_version_required_after_read(event):
    def change(req):
        assert "91 cm" in req["messages"][-1]["content"]
        if event == "removed":
            run.memory.files.pop(SOURCE)
        else:
            run.memory.files[SOURCE] = SAME + b"\n" if event == "line ending" else CHANGED
        if event in {"removed", "line ending", "edited"}:
            return [save()]
        options = {"offset": {"start": 2}, "search": {"find": "start"}}.get(event, {})
        update = read("updated", **options)
        return [update, save()] if event == "batch" else [update]

    steps = [[read()], change]
    if event in {"offset", "search", "batch", "complete"}:
        steps.append([save("3", "replacement")])
    async with Model(finish(*steps)) as model, server(model, "E") as url:
        run = Evaluator(FILES, ASK, model)
        await run.run(url)
    assert run.logs[-1]["source_from_read"]
    if event == "complete":
        assert run.memory.files[DEST] == b"3\n"
        assert "Recompute" in model.seen[2]["messages"][-1]["content"]
        assert run.logs[-1]["unknown_checks"] == 0
    else:
        assert DEST not in run.memory.files and not run.memory.promoted
        assert any("Source changed" in str(req["messages"]) for req in model.seen[1:])


@pytest.mark.asyncio
@pytest.mark.parametrize("event", ["mention", "B", "full", "search", "offset", "batch"])
async def test_no_unearned_confirmation(event):
    policy = "B" if event == "B" else "E"
    settings = {"AXIOM_INTERFACE": "full" if event == "full" else "guided"}
    task = MENTION if event == "mention" else ASK
    options = {"offset": {"start": 2}, "search": {"find": "start"}}.get(event, {})
    reads = [read(**options)]
    if event == "batch":
        reads.append(read("another"))
    async with Model(finish(reads)) as model, server(model, policy, injected=settings) as url:
        run = Evaluator(FILES, task, model)
        await run.run(url)
    assert not run.logs[-1]["source_from_read"]
    assert not run.memory.promoted
