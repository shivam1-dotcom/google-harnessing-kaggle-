"""An unavailable read must never cancel a conditional publication requirement."""

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_named_queries import available, item
from tests.test_readback_exit import Register
from tests.test_repeated_reads import ASK


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["guided", "full"])
@pytest.mark.parametrize("no_service", [False, True])
async def test_unavailable_named_read_cannot_authorize_publication(mode, no_service):
    app = None if no_service else Register(["new"])
    request = ASK.replace("sensor_reference", "acquire_dimension")
    script = [
        [call("write_file", {"path": "spool.txt", "content": "guessed"}, "guess")],
        "no",
        "finished",
    ]
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": mode}) as url:
        ev = Evaluator({}, request, model, apps=app, real_storage=True)
        answer = await ev.run(url)
    assert not ev.memory.promoted
    assert "/app/spool.txt" not in ev.memory.files
    assert "Unresolved" in answer
    if app:
        assert not app.reads


@pytest.mark.asyncio
async def test_full_menu_cannot_run_unchecked_task_script_on_a_conditional_delivery():
    app = Register(["R3", "R9"])
    script = [
        [call("sensor_reference", {}, "one"), call("sensor_reference", {}, "two")],
        [call("bash", {"command": "printf unverified > spool.txt"}, "bad")],
        "hold",
    ]
    async with Model(script) as model, server(model, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator({}, ASK, model, apps=app)
        await ev.run(url)
    assert app.reads == 2
    assert not [f for f in ev.frames if f["type"] == "exec"]
    assert not ev.memory.promoted


@pytest.mark.parametrize(
    "name,description",
    [
        ("get_station_mark", "Read the station mark."),
        ("read_meter_register", "Returns the current meter register."),
        ("poll_storage_register", "Read the poll storage register."),
        ("fetch_shift_schedule", "Retrieves the shift schedule."),
    ],
)
def test_noun_requires_corroborated_read_only_semantics(name, description):
    entry = item(name, annotations={"readOnlyHint": True}, description=description)
    app = available(entry)
    assert app.is_read("plant/" + name)
    assert app.named_queries("Call " + name + ".", set()) == {name: "plant/" + name}
    for hints in ({}, {"destructiveHint": True, "readOnlyHint": True}, {"readOnlyHint": False}):
        entry["annotations"] = hints
        assert not app.is_read("plant/" + name)
        assert not app.named_queries("Call " + name + ".", set())


@pytest.mark.parametrize(
    "name,description",
    [
        ("read_and_mark", "Read and mark."),
        ("get_or_register", "Read the register."),
        ("get_mark", "Read the mark and post it."),
        ("register", "Read the register."),
        ("poll_register", "Registers a client."),
        ("get_reset_mark", "Read the reset mark."),
        ("view_and_update", "Read the row."),
        ("read_reference", "Returns the reference then clears it."),
        ("fetch_shift_schedule", "Read and notify the shift schedule."),
        ("mark_station", "Read the location mark."),
        ("get_or_create_register", "Read the register."),
        ("read_last_mark", "Read the result and mark."),
        ("delete_register", "Read the delete register."),
    ],
)
def test_ambiguous_actions_remain_blocked_even_with_a_read_hint(name, description):
    entry = item(name, annotations={"readOnlyHint": True}, description=description)
    app = available(entry)
    assert not app.is_read("plant/" + name)
    assert not app.named_queries(name, set())
