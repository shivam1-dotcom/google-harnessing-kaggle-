"""Evaluate explicit application preconditions against actual files before contact."""

from __future__ import annotations

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_readback_exit import Register


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "instruction,exists,permit",
    [
        ("Only if tag.txt is missing, call sensor_reference. Save its result to tag.txt.", True, False),
        ("Only if tag.txt is missing, call sensor_reference. Save its result to tag.txt.", False, True),
        (
            "Check tag.txt. Only when that file is missing should you call sensor_reference and write the exact returned value to tag.txt.",
            True,
            False,
        ),
        ("Check tag.txt. If it is absent, read sensor_reference.", True, False),
        ("Check tag.txt. If it is absent, read sensor_reference.", False, True),
        ("Call sensor_reference only when tag.txt is present.", False, False),
        ("Call sensor_reference only when tag.txt is present.", True, True),
        ("Use sensor_reference if 'tag.txt' does not exist.", True, False),
        ("Use sensor_reference if 'tag.txt' does not exist.", False, True),
        ("Unless tag.txt exists, fetch sensor_reference.", True, False),
        ("Unless tag.txt exists, fetch sensor_reference.", False, True),
        ("Read a.txt and tag.txt. Only if it is missing, invoke sensor_reference.", True, False),
        ("Check 'tag.txt'. Only if 'a.txt' exists, query sensor_reference.", True, False),
        ("Only if tag.txt is missing, call station/sensor_reference.", True, False),
        ("Check tag.txt. Call sensor_reference. When tag.txt exists, report your checks.", True, True),
    ],
)
@pytest.mark.parametrize("alias", [True, False])
async def test_operation_is_guarded_at_call_time(instruction, exists, permit, alias):
    app = Register(["ZX-15"])
    request = (
        call("sensor_reference", {}, "read")
        if alias
        else call("mcp_read", {"tool": "station/sensor_reference", "arguments": {}}, "read")
    )
    files = {"/app/tag.txt": b""} if exists else {}
    script = [[request], "done", "finished"]
    async with Model(script) as model, server(model, "E") as url:
        ev = Evaluator(dict(files), instruction, model, real_storage=True, apps=app)
        await ev.run(url)
    assert app.reads == int(permit)
    assert all(ev.memory.files[k] == raw for k, raw in files.items())
    assert not ev.memory.promoted
