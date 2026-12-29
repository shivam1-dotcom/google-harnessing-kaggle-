"""Small reading tasks expose a short path while preserving application authority."""

from __future__ import annotations

import json

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_readback_exit import INSTRUCTION, Register
from tests.test_repeated_reads import ASK


def names(frame):
    return {item["function"]["name"] for item in frame["tools"]}


@pytest.mark.asyncio
async def test_focus_can_be_expanded_before_or_after_an_observation():
    station = Register(["AV98"])
    script = [
        [call("sensor_reference", {}, "measure")],
        [call("show_tools", {}, "more")],
        [call("write_file", dict(path="tag.txt", content="AV98"), "correct")],
        "Complete.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({}, INSTRUCTION, model, apps=station, real_storage=True)
        await ev.run(url)
    assert names(model.seen[0]) == {
        "sensor_reference",
        "mcp_read",
        "write_file",
        "read_file",
        "show_tools",
    }
    assert names(model.seen[1]) == names(model.seen[0])
    assert {"bash", "mcp_find", "mcp_preview", "review_inputs", "sensor_reference"} <= names(
        model.seen[2]
    )
    assert station.reads == 1
    assert ev.memory.files["/app/tag.txt"] == b"AV98"


@pytest.mark.asyncio
async def test_guidance_for_explicit_repeated_reads_is_based_on_observations():
    station = Register(["C41", "C51"])
    script = [
        [call("sensor_reference", {}, "one")],
        [call("sensor_reference", {}, "two")],
        "No result.",
    ]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator({}, ASK, model, apps=station, real_storage=True)
        await ev.run(url)
    assert station.reads == 2
    assert "one more" in model.seen[1]["messages"][-1]["content"]
    assert "disagree" in model.seen[2]["messages"][-1]["content"]
    assert not ev.memory.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("prior", [b"", b"prior-99\n", None])
async def test_file_gate_checked_without_broadcasting_prior_contents(prior):
    text = "Check tag.txt first. Only if it is missing, read sensor_reference and save the returned code verbatim to tag.txt. Preserve any existing file."
    station = Register(["D9"])
    script = [[call("sensor_reference", {}, "future")], "done", "done"]
    files = {} if prior is None else {"/app/tag.txt": prior}
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(files, text, model, apps=station, real_storage=True)
        await ev.run(url)
    payload = json.dumps(model.seen[0]["messages"])
    assert "prior-99" not in payload
    assert ("file is missing" if prior is None else "file already exists") in payload
    assert station.reads == int(prior is None)
    assert not ev.memory.promoted
    if prior is not None:
        assert ev.memory.files["/app/tag.txt"] == prior


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instruction",
    [
        "Read sensor_reference and dimensions.csv. Write a spreadsheet to results.xlsx.",
        "Read sensor_reference and close the ticket.",
        "Read sensor_reference and write the reply in label.txt and note.md.",
        "Do not call sensor_reference. Save no result in tag.txt.",
    ],
)
async def test_open_ended_or_prohibited_cases_keep_the_full_worker(instruction):
    station = Register(["X"])
    async with Model(["done", "done"]) as model, server(model, "E") as url:
        ev = Evaluator({}, instruction, model, apps=station)
        await ev.run(url)
    assert "mcp_preview" in names(model.seen[0])
    assert not station.reads


@pytest.mark.asyncio
@pytest.mark.parametrize("with_app", [False, True])
async def test_full_menu_can_be_selected_independently_of_review_policy(with_app):
    from tests.test_forms import FILES, TEXT

    text = INSTRUCTION if with_app else TEXT
    app = Register(["99"]) if with_app else None
    async with (
        Model(["stop", "end"]) as model,
        server(model, "D", injected={"AXIOM_INTERFACE": "full"}) as url,
    ):
        ev = Evaluator(dict(FILES), text, model, apps=app)
        await ev.run(url)
    first = names(model.seen[0])
    assert {"bash", "verify_file", "linked_outputs"} <= first
    assert ("sensor_reference" in first) == with_app
    assert not {"fill_table", "show_tools"} & first
    assert ev.logs[-1]["policy"] == "D" and ev.logs[-1]["interface"] == "full"
    assert not ev.logs[-1]["form_offered"] and not ev.logs[-1]["read_focus"]
    assert not ev.memory.promoted
