"""End-to-end mixed package recovery in a private task filesystem."""

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_linked_package import (
    AFFECTED,
    ALL,
    AREA,
    BOOK,
    IFC,
    MEMO,
    PAPER,
    PLAN,
    proposal,
    reopen,
)

REVISION = b"separate revision, still under review\n"


class Reviser(Evaluator):
    # After the real helper responds but before the worker can reopen the
    # edited member, preserve a third-party change in the task filesystem.
    async def promote(self, command):
        result = await super().promote(command)
        if self.memory.step == self.when:
            assert result["exit_code"] == 0
            self.backing_file(self.path).write_bytes(REVISION)
        if self.memory.step == self.when + 1:
            self.recovered = {
                k: self.backing_file(k).read_bytes() for k in ALL if self.backing_file(k).is_file()
            }
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize("when", [1, 2])
@pytest.mark.parametrize("edited", [AREA, BOOK, IFC, MEMO, PAPER, PLAN])
async def test_disk_edit_between_task_acknowledgement_and_readback(when, edited):
    files, task, body = proposal()
    script = [[call("linked_outputs", body, "prepare")], *(["Work verified."] * 3)]
    async with Model(script) as model, server(model, "E") as url:
        ev = Reviser(files, task, model, limit=60, real_storage=True)
        ev.when = when
        ev.path = edited
        result = await ev.run(url)
    assert ev.memory.step == when + 1 and len(ev.completed) == 1
    assert edited in AFFECTED
    assert ev.recovered[edited] == REVISION
    initial = {k: v for step, k, v in ev.memory.promoted if step == 1}
    assert set(initial) == ALL
    reopen(initial, length=4, breadth=2)
    remaining = {**(initial if when == 2 else {}), edited: REVISION}
    assert ev.recovered == remaining
    assert {k: v for k, v in ev.memory.files.items() if k in ALL} == remaining
    assert all(ev.memory.files[k] == v for k, v in files.items())
    (usage,) = [v for v in ev.logs if v.get("event") == "usage_summary"]
    assert not usage["repairs"] and not usage["rollbacks"]
    assert "Work verified." not in result
    assert "recovery" in result.lower() and edited in result
    assert "No files published" not in result
