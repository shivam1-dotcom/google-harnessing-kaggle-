"""A one-file literal receipt is tied to the reviewed record and final bytes."""

import secrets

import pytest
import pytest_asyncio

from axiom.locations import prepare_locations
from harness import Regression, Worker
from tests.memory import Memory
from tests.test_field_projection import EXPECTED, FROM, PAIR, ROWS, TO


@pytest_asyncio.fixture
async def preview(monkeypatch):
    monkeypatch.setenv("AXIOM_FIELD_REVIEW", "1")
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_NAME", "no-inference")
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("AXIOM_POLICY", "E")
    monkeypatch.setenv("AXIOM_INTERFACE", "guided")
    ctx = Memory({FROM: ROWS})
    ctx.workdir = "/app"
    ctx.instruction = PAIR
    ctx.mcp_servers = []
    ctx.time_left = lambda: 120
    ctx.final_message = ""
    worker = Worker(ctx)
    worker.is_single_call = True
    worker.messages = [{"role": "system", "content": "Review"}, {"role": "user", "content": PAIR}]
    try:
        worker.locations = await prepare_locations(worker.io, worker.budget)
        await worker.focus_field()
        assert worker.field_pending and not worker.io.written
        worker.audit_pending = True
        yield worker
    finally:
        await worker.gateway.close()


@pytest_asyncio.fixture
async def review(preview):
    await preview.dispatch("save_field", {})
    assert preview.literal_review_due and preview.session.files[TO].decode().rstrip("\n") == EXPECTED
    return preview


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("term", "alternative"),
    [
        ("03-D", "03-D1"),
        ("depot.csv", "other.csv"),
        ("Feeder", "Rack"),
        ("amps.txt", "other.txt"),
        ("source order", "reverse order"),
    ],
)
async def test_review_is_bound_to_the_original_request_before_writing(preview, term, alternative):
    w = preview
    w.session.instruction = w.contracts.instruction = PAIR.replace(term, alternative)
    with pytest.raises(Regression, match="no longer matches"):
        await w.dispatch("save_field", {})
    assert not w.field_saved and not w.field_pending
    assert w.session.files == {FROM: ROWS}
    assert not w.io.written and not await w.finish_literal()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["prior_failure", "removed_output", "app", "new_source", "cancel"])
async def test_commit_cannot_outlive_scope_or_a_failed_check(preview, change):
    w = preview
    if change == "prior_failure":
        w.faults.append("earlier check failed")
    elif change == "removed_output":
        w.contracts.outputs.clear()
    elif change == "app":
        w.session.mcp_servers.append({"name": "later"})
    elif change == "new_source":
        w.contracts.sources.add("/app/other.csv")
    elif change == "cancel":
        w.session.cancelled.set()
    with pytest.raises(Regression):
        await w.dispatch("save_field", {})
    assert w.session.files == {FROM: ROWS}
    assert not w.io.written and not w.literal_review_due


@pytest.mark.asyncio
async def test_confirmation_is_consumed_and_checks_real_files(review):
    before = len(review.session.requests)
    assert await review.finish_literal()
    assert ("read", FROM) in review.session.requests[before:]
    assert ("read", TO) in review.session.requests[before:]
    assert not review.literal_review_due and not review.audit_pending
    assert review.literal_receipt and review.field_attested()
    assert not await review.finish_literal()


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
        "after_read",
        "late_condition",
        "no_preview",
        "rebound",
        "new_grid",
        "changed_id",
        "different_contract",
        "wrong_location",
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
        w.contracts.instruction = PAIR + " Also reply with a derivation."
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
        w.literal_review_due = False
    elif reason == "no_approval":
        w.field_saved = False
    elif reason == "new_source":
        w.contracts.sources.add("/app/revision.tsv")
    elif reason == "after_read":
        original = ctx.read_result

        async def reroute(path):
            result = await original(path)
            w.contracts.declare("/app/table.csv", "Unverified second request")
            return result

        ctx.read_result = reroute
    elif reason == "late_condition":
        w.contracts.conditions[TO] = set()
    elif reason == "no_preview":
        w.field_review_shown = False
    elif reason == "rebound":
        w.locations.versions[FROM] = "altered"
    elif reason == "new_grid":
        from dataclasses import replace

        w.locations = replace(w.locations, columns=None)
    elif reason == "changed_id":
        ctx.instruction = w.contracts.instruction = PAIR.replace("03-D", "03-D1")
    elif reason == "different_contract":
        ctx.instruction = w.contracts.instruction = PAIR.replace("Feeder", "Rack")
    elif reason == "wrong_location":
        ctx.instruction = w.contracts.instruction = PAIR.replace("depot.csv", "alt.csv")
    assert not await w.finish_literal()
    if reason == "after_read":
        assert any(check.key == "scope/outputs" for check in w.checks)
    assert not w.literal_receipt and not w.literal_review_due
    assert "checked against the requested source" not in ctx.final_message
