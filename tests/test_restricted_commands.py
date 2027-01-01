"""Keep explicit file restrictions in force in the general command path."""

import pytest

from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

INPUT = {"/app/raw.txt": b"elevation: 4.1 m\n"}
BANS = (
    "Read raw.txt. Do not create any files.",
    "Use raw.txt. Write no files.",
    "Read raw.txt. Never write report.txt.",
    "Use raw.txt. Never report the number in cm to converted.txt.",
    "Read raw.txt. Do not change raw.txt. Save the value in converted.txt.",
    "Read raw.txt. Save converted.txt. Keep all files unchanged.",
    "Read raw.txt. Save converted.txt. No file writes allowed.",
)


@pytest.mark.asyncio
@pytest.mark.parametrize("task", BANS)
async def test_general_commands_cannot_bypass_file_restrictions(task):
    p, memory = project(INPUT, task)
    assert p.io.contracts.no_file_writes or p.io.contracts.denied
    with pytest.raises(ValueError, match="file tools"):
        await p.io.command("pwd")
    assert not memory.requests
    assert await p.io.read("raw.txt") == INPUT["/app/raw.txt"]
    assert memory.files == INPUT


@pytest.mark.asyncio
@pytest.mark.parametrize("task", BANS[:2] + BANS[-2:])
async def test_file_prohibition_covers_staging_itself(task):
    p, memory = project(INPUT, task)
    with pytest.raises(ValueError):
        await p.io.stage(p.io.scratch + "/draft", b"partial")
    assert not memory.requests and memory.files == INPUT


@pytest.mark.asyncio
@pytest.mark.parametrize("task", BANS)
async def test_model_cannot_request_hidden_commands_by_name(task):
    async with (
        Model([[call("bash", {"command": "pwd"}, "hidden")], "Stopped.", "Stopped."]) as model,
        server(model, "E") as url,
    ):
        job = Evaluator(INPUT, task, model)
        await job.run(url)
    assert all(t["function"]["name"] != "bash" for req in model.seen for t in req["tools"])
    assert not any(f["type"] == "exec" for f in job.frames)
    assert job.memory.files == INPUT


@pytest.mark.asyncio
async def test_unrestricted_project_retains_general_command_capability():
    async with (
        Model([[call("bash", {"command": "pwd"}, "location")], "Inspected."]) as model,
        server(model, "D") as url,
    ):
        job = Evaluator(INPUT, "Inspect the project directory.", model)
        await job.run(url)
    assert any(t["function"]["name"] == "bash" for t in model.seen[0]["tools"])
    assert [f["command"] for f in job.frames if f["type"] == "exec"] == ["pwd"]
    assert job.memory.files == INPUT
