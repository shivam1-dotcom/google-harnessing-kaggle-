"""File preparation can overlap. Promotion and rollback remain serial."""

import asyncio

import pytest

from axiom.io import batches
from tests.fixtures import beam
from tests.memory import project


@pytest.mark.asyncio
async def test_bound_and_key_order_under_out_of_order_completion():
    active = set()
    maximum = 0
    completion = []
    barrier = asyncio.Event()

    async def action(key):
        nonlocal maximum
        active.add(key)
        maximum = max(maximum, len(active))
        if len(active) == 4:
            barrier.set()
        if int(key) < 3:
            await barrier.wait()
        completion.append(key)
        active.remove(key)
        return int(key) ** 2

    keys = [str(i) for i in range(15)]
    async with asyncio.timeout(3):
        data = await batches(keys, action)
    assert maximum == 4 and completion[0] == "3" and not active
    assert list(data) == keys and data == {k: int(k) ** 2 for k in keys}
    assert await batches([], action) == {}
    with pytest.raises(ValueError, match="duplicate"):
        await batches(["A", "A"], action)


@pytest.mark.asyncio
@pytest.mark.parametrize("external", [True, False])
async def test_partial_staging_failure_joins_every_writer_and_leaves_files_intact(external):
    f, text, plan = beam()
    p, mem = project(f, text, "E")
    p.plan(**plan)
    arrived = asyncio.Event()
    live = set()
    cancelled = set()

    async def slow(path, data, append=False):
        live.add(path)
        try:
            if len(live) == 4:
                arrived.set()
                if not external:
                    raise OSError("disk failure")
            await asyncio.Event().wait()
        finally:
            live.remove(path)
            cancelled.add(path)

    mem.write_file = slow
    async with asyncio.timeout(4):
        task = asyncio.create_task(p.first_save())
        await arrived.wait()
        if external:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if external else OSError):
            await task
    assert len(cancelled) == 4 and not live and not mem.promoted
    assert mem.files == f and not p.saved and not p.tx.journal
    assert not p.io.written and not p.budget.first_valid


@pytest.mark.asyncio
async def test_failed_read_set_retains_no_partial_result(monkeypatch):
    p, mem = project({"/app/a.md": b"1234", "/app/b.md": b"5678"}, "Read a.md and b.md.")
    monkeypatch.setattr("axiom.io.MAX_PROJECT", 7)
    with pytest.raises(ValueError, match="budget"):
        await p.io.read_set(["a.md", "b.md"])
    assert not mem.promoted
