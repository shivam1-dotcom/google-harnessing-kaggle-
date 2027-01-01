"""Reopening a file must be possible while publication is unconfirmed."""

import asyncio
import secrets

import pytest
import pytest_asyncio

from axiom.project import complete
from axiom.quantity_request import prepare_quantity
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory
from tests.test_review_binding import COMMAND, FILES, LINE, OUTPUT, SPAN, damage


@pytest_asyncio.fixture(params=["C", "D", "E"])
async def delivered(request, monkeypatch):
    for k, v in {
        "AXIOM_POLICY": request.param,
        "AXIOM_INTERFACE": "guided",
        "MODEL_NAME": "offline",
        "MODEL_API_KEY": secrets.token_hex(24),
        "MODEL_BASE_URL": "http://127.0.0.1:1/v1",
    }.items():
        monkeypatch.setenv(k, v)
    ctx = Memory(dict(FILES))
    ctx.instruction = COMMAND
    ctx.workdir = "/app"
    ctx.mcp_servers = []
    ctx.time_left = lambda: 120
    ctx.final_message = ""
    ctx.log = lambda *args, **kwargs: asyncio.sleep(0)
    worker = Worker(ctx)
    try:
        worker.messages = [dict(role="user", content=COMMAND)]
        q = await prepare_quantity(worker.io, worker.budget, worker.policy)
        assert q and q.expected == LINE
        worker.quantity_offer = worker.quantity_contract = q
        worker.is_single_call = True
        await worker.dispatch("save_result", {})
        assert q.receipt() and ctx.files[OUTPUT] == LINE
        yield worker, q, ctx
    finally:
        await worker.gateway.close()


@pytest.mark.asyncio
async def test_repeated_fresh_audits_confirm_without_extra_promotions(delivered):
    worker, q, ctx = delivered
    for _ in range(2):
        assert not await worker.audit()
        assert not q.project.graph.pending()
        assert q.receipt()
    assert ctx.promoted == [(1, OUTPUT, LINE)] and worker.budget.calls == 0


@pytest.mark.asyncio
async def test_active_review_can_check_bytes_without_granting_permission(delivered):
    worker, q, ctx = delivered
    p = q.project
    p.begin_review()
    pending = set(p.graph.pending())
    assert pending and not q.receipt()
    assert not complete(await worker.reopen(OUTPUT, LINE))
    assert complete(await worker.reopen(OUTPUT, LINE, review=True))
    assert not complete(await worker.reopen(OUTPUT, b"90\n", review=True))
    assert set(p.graph.pending()) == pending and not q.receipt()
    with pytest.raises(ValueError):
        q.require({OUTPUT: LINE})
    with pytest.raises(Regression):
        await q.guard({OUTPUT: LINE}, worker.retain)
    assert ctx.promoted == [(1, OUTPUT, LINE)]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["source", "output", "cancelled", "binding", "stale"])
async def test_review_still_needs_unchanged_evidence_and_bytes(delivered, case):
    worker, q, ctx = delivered
    if case == "source":
        ctx.files[SPAN] += b"\n"
    elif case == "output":
        ctx.files[OUTPUT] = b"90\n"
    elif case == "cancelled":
        ctx.cancelled.set()
    elif case == "binding":
        damage(q, "swap fields")
    elif case == "stale":
        q.project.graph.stale.add("calc/result")
    assert await worker.audit()
    assert not q.receipt() and q.project.graph.pending()
    assert ctx.promoted == [(1, OUTPUT, LINE)]
