"""A project-wide clean state is required in addition to a number on disk."""

import secrets

import pytest
import pytest_asyncio

from axiom.keyed import requested
from axiom.locations import prepare_locations
from harness import Worker
from tests.memory import Memory
from tests.test_keyed import DATA, FROM, TASK, TO


@pytest_asyncio.fixture
async def review(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_NAME", "no-inference")
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("AXIOM_POLICY", "E")
    monkeypatch.setenv("AXIOM_INTERFACE", "guided")
    ctx = Memory({FROM: DATA})
    ctx.workdir = "/app"
    ctx.instruction = TASK
    ctx.mcp_servers = []
    ctx.time_left = lambda: 120
    ctx.final_message = ""
    worker = Worker(ctx)
    worker.is_single_call = True
    worker.messages = [{"role": "system", "content": "Review"}, {"role": "user", "content": TASK}]
    try:
        request = requested(worker.contracts)
        worker.locations = await prepare_locations(worker.io, worker.budget, subject=request.subject)
        await worker.focus_field(request)
        assert worker.field_pending and not worker.io.written
        worker.audit_pending = True
        await worker.dispatch("save_field", {})
        assert worker.conversion_review_due and ctx.files[TO].strip() == b"-3.25"
        yield worker
    finally:
        await worker.gateway.close()


@pytest.mark.asyncio
async def test_confirmation_is_consumed_and_checks_real_files(review):
    before = len(review.session.requests)
    assert await review.finish_conversion()
    assert ("read", FROM) in review.session.requests[before:]
    assert ("read", TO) in review.session.requests[before:]
    assert not review.conversion_review_due and not review.audit_pending
    assert review.conversion_receipt and review.field_attested()
    assert not await review.finish_conversion()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "late",
        "missing",
        "stale",
        "bad",
        "ambiguous",
        "other",
        "deadline",
        "cancel",
        "extra",
        "changed request",
        "same files different format",
        "stale location",
        "prior invalid action",
        "rollback",
        "tool_batch",
        "review",
        "app",
        "unreadable",
        "other output",
        "projection",
        "consumed",
        "no_approval",
        "new_source",
    ],
)
async def test_incomplete_or_changed_scope_cannot_auto_finish(review, reason):
    w = review
    ctx = w.session
    if reason == "late":
        original = ctx.read_result

        async def interrupted(path):
            result = await original(path)
            ctx.cancelled.set()
            return result

        ctx.read_result = interrupted
    elif reason == "missing":
        del ctx.files[TO]
    elif reason == "stale":
        ctx.files[FROM] += b"\n"
    elif reason == "bad":
        ctx.files[TO] = b"-3.26\n"
    elif reason == "ambiguous":
        w.contracts.ambiguous.add("/app/condition.txt")
    elif reason == "other":
        w.contracts.declare("/app/email.txt", "Requested note")
    elif reason == "deadline":
        w.budget.started -= w.budget.seconds
    elif reason == "cancel":
        ctx.cancelled.set()
    elif reason == "extra":
        w.contracts.excluded.add("/app/other.txt")
    elif reason == "changed request":
        w.contracts.instruction = TASK + " Also reply with a derivation."
    elif reason == "same files different format":
        ctx.instruction = w.contracts.instruction = TASK.replace("two decimal", "one decimal")
    elif reason == "stale location":
        w.locations.versions[FROM] = "different"
    elif reason == "prior invalid action":
        w.rounds = 2
    elif reason == "rollback":
        w.faults.append("earlier promotion failed")
    elif reason == "tool_batch":
        w.is_single_call = False
    elif reason == "review":
        w.review_specs["outstanding"] = ("summary", {})
    elif reason == "app":
        ctx.mcp_servers.append({"name": "test"})
    elif reason == "unreadable":
        del ctx.files[FROM]
    elif reason == "other output":
        w.io.written["/app/second.txt"] = "different"
    elif reason == "projection":
        w.projections.clear()
    elif reason == "consumed":
        w.conversion_review_due = False
    elif reason == "no_approval":
        w.field_saved = False
    elif reason == "new_source":
        w.contracts.sources.add("/app/revision.tsv")
    assert not await w.finish_conversion()
    assert not w.conversion_receipt and not w.conversion_review_due
    assert "checked against the source" not in ctx.final_message
