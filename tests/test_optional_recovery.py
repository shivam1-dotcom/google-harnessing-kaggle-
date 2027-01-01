"""Unused fallback paths should cost no extra model turns or source reads."""

import pytest

from tests.simulator import Evaluator, Model, call, server
from tests.test_calculation_draft import DATA, DEST, FIRST, SECOND, SRC, TASK, names, propose
from tests.test_read_history import read


@pytest.mark.asyncio
@pytest.mark.parametrize("control", [None, "0", "yes"])
@pytest.mark.parametrize("loop", [False, True], ids=["text", "repeat"])
async def test_optional_recovery_is_off_by_default(control, loop):
    env = {} if control is None else {"AXIOM_RECOVERY_DRAFT": control}
    initial = [read(), read(ident="again")] if loop else ["One reply.", "Second reply."]
    # An extra request could yield the right number. It must never be sent
    # unless this recovery experiment is explicitly selected.
    if_extra = [propose(FIRST, "a"), propose(SECOND, "b"), [call("save_result", {}, "c")]]
    async with Model([*initial, *if_extra]) as model, server(model, "E", injected=env) as url:
        run = Evaluator(dict(DATA), TASK, model)
        await run.run(url)

    record = run.logs[-1]
    assert len(model.seen) == record["calls"] == 2
    assert record["read_loop"] is loop
    if loop:
        assert record["stop_reason"] == "stalled"
    assert not record["draft_started"] and not record["draft_after_reads"]
    assert not record["quantity_saved"] and not record["quantity_verified"]
    assert all("draft_result" not in names(request) for request in model.seen)
    assert run.memory.files == DATA and DEST not in run.memory.files
    assert not run.memory.promoted
    # An actual read loop still gets the normal closing audit, including
    # one recheck of the observed source after inspecting the destination.
    assert run.memory.requests.count(("read", SRC)) == (3 if loop else 0)
    if loop:
        assert run.memory.requests == [("read", name) for name in (SRC, SRC, DEST, SRC)]
