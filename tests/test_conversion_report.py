"""Withholding an answer can be the correct decision. It remains unresolved."""

import secrets
from dataclasses import replace

import pytest
import pytest_asyncio

from axiom.checks import State
from axiom.keyed import requested
from axiom.locations import prepare_locations
from harness import Worker
from tests.memory import Memory
from tests.simulator import Evaluator, Model, call, server
from tests.test_keyed import DATA, FROM, TASK, TO

DUPLICATE = DATA + b"N_E,212,approved\n"


@pytest_asyncio.fixture
async def dispute(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    monkeypatch.setenv("MODEL_NAME", "no-inference")
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("AXIOM_POLICY", "E")
    monkeypatch.setenv("AXIOM_INTERFACE", "guided")
    ctx = Memory({FROM: DUPLICATE, TO: b"unchanged"})
    ctx.workdir = "/app"
    ctx.instruction = TASK
    ctx.mcp_servers = []
    ctx.time_left = lambda: 120
    ctx.final_message = ""
    w = Worker(ctx)
    w.messages = [{"role": "system", "content": "Review"}, {"role": "user", "content": TASK}]
    try:
        request = requested(w.contracts)
        w.locations = await prepare_locations(w.io, w.budget, subject=request.subject)
        await w.focus_field(request)
        assert w.hold_pending and w.conversion_hold.issue and not w.io.written
        w.audit_pending = w.is_single_call = True
        w.rounds = 1
        yield w
    finally:
        await w.gateway.close()


@pytest.mark.asyncio
async def test_report_is_a_single_negative_decision(dispute):
    w = dispute
    ctx = w.session
    await w.dispatch("report_issue", {})
    before = len(ctx.requests)
    assert await w.finish_hold()
    assert set(ctx.requests[before:]) == {("read", FROM), ("read", TO)}
    assert w.conversion_report and w.stop_reason == "withheld"
    assert not w.conversion_receipt and not w.field_attested()
    assert not w.audit_pending and not w.hold_pending
    assert sum(c.state == State.UNKNOWN for c in w.checks) == 1
    assert "No new result was verified" in ctx.final_message
    assert not await w.finish_hold()
    with pytest.raises(ValueError):
        await w.dispatch("report_issue", {})
    assert not ctx.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason",
    [
        "deleted input",
        "deleted output",
        "new readings",
        "resolved",
        "changed prior",
        "prior error",
        "projections",
        "other file",
        "tool batch",
        "deadline",
        "cancelled",
        "new task",
        "stale snapshot",
        "new instruction",
        "edited output",
        "unobserved",
        "hold replaced",
        "earlier round",
        "new fault",
        "late interruption",
        "late drift",
        "late task",
        "late deadline",
        "late hold",
        "extra check",
        "missing check",
        "app",
        "probe",
    ],
)
async def test_rejects_changed_incomplete_or_disputed_evidence(dispute, reason):
    w = dispute
    ctx = w.session
    await w.dispatch("report_issue", {})
    if reason == "deleted input":
        del ctx.files[FROM]
    elif reason == "deleted output":
        del ctx.files[TO]
    elif reason == "new readings":
        ctx.files[FROM] += b"N_E,4190,current\n"
    elif reason == "resolved":
        ctx.files[FROM] = DATA
    elif reason == "changed prior":
        ctx.files[TO] = b"-3.25\n"
    elif reason == "prior error":
        w.faults.append("earlier error")
    elif reason == "other file":
        w.contracts.declare("/app/file.txt", "second delivery")
    elif reason == "projections":
        w.projections[TO] = object()
    elif reason == "tool batch":
        w.is_single_call = False
    elif reason == "cancelled":
        ctx.cancelled.set()
    elif reason == "deadline":
        w.budget.started -= w.budget.seconds
    elif reason == "new task":
        ctx.instruction += " Include a signed PDF."
    elif reason == "stale snapshot":
        w.locations.versions[FROM] = "stale"
    elif reason == "new instruction":
        w.contracts.instruction = TASK + " Use the latest issue."
    elif reason == "edited output":
        w.io.written[TO] = "different"
    elif reason == "unobserved":
        w.conversion_hold = replace(w.conversion_hold, observed=False)
    elif reason == "hold replaced":
        w.conversion_hold = replace(w.conversion_hold, issue="unresolved issue status")
    elif reason == "earlier round":
        w.rounds = 2
    elif reason == "app":
        ctx.mcp_servers.append({"name": "extra"})
    elif reason == "probe":
        w.review_specs["inspection"] = ("review", {})
    else:
        original = w.audit

        async def interleave():
            issues = await original()
            if reason == "late interruption":
                ctx.cancelled.set()
            elif reason == "late drift":
                w.locations.versions[FROM] = "different"
            elif reason == "late task":
                ctx.instruction = TASK.replace("mA to A", "mA to kA")
            elif reason == "late deadline":
                w.budget.started -= w.budget.seconds
            elif reason == "late hold":
                w.conversion_hold = replace(w.conversion_hold)
            elif reason == "new fault":
                w.faults.append("incomplete")
            elif reason == "extra check":
                w.checks.append(w.checks[-1])
            elif reason == "missing check":
                w.checks.pop()
            else:
                raise AssertionError(reason)
            return issues

        w.audit = interleave
    assert not await w.finish_hold()
    assert not w.conversion_report and not w.hold_review_due
    assert not w.conversion_receipt and not ctx.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["existing", "empty", "unit", "draft", "same", "conflict"])
async def test_one_explicit_report_on_a_real_session(kind):
    files = {
        FROM: {
            "draft": DATA.replace(b"current", b"draft"),
            "same": DATA + b"N_E,-3251,current\n",
            "conflict": DUPLICATE,
            "unit": DATA.replace(b"mA", b"uA"),
        }.get(kind, DATA)
    }
    if kind in {"existing", "empty"}:
        files[TO] = b"previous" if kind == "existing" else b""
    async with (
        Model([[call("report_issue", {}, "hold")], "Verified."]) as m,
        server(m, "E", injected={"AXIOM_INTERFACE": "guided"}) as url,
    ):
        ev = Evaluator(dict(files), TASK, m, real_storage=True)
        answer = await ev.run(url)
    log = ev.logs[-1]
    assert len(m.seen) == len(ev.completed) == 1
    assert log["conversion_report"] and log["stop_reason"] == "withheld"
    assert not log["field_verified"] and not log["conversion_receipt"]
    assert log["unknown_checks"] == 1 and log["source_versions_rechecked"] == 1
    assert "No new result was verified" in answer and "Verified." not in answer
    assert not ev.memory.promoted and ev.memory.files == files
    for path in (FROM, TO):
        assert ev.memory.requests.count(("read", path)) >= 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["batch", "arguments", "expand", "invent", "unknown", "prior error"])
async def test_no_report_approval_by_side_effect(kind):
    show = call("show_tools", {}, "menu")
    yes = call("report_issue", {}, "hold")
    steps = {
        "batch": [[show, yes]],
        "arguments": [[call("report_issue", {"new": TO}, "bad")]],
        "expand": [[show], [yes], [call("read_file", {"path": FROM}, "inspect")]],
        "invent": [[call("save_field", {}, "guess")]],
        "unknown": ["Verified."],
        "prior error": [[call("save_field", {}, "bad")], [yes]],
    }[kind]
    async with (
        Model([*steps, "Verified.", "Verified."]) as m,
        server(m, "E", injected={"AXIOM_INTERFACE": "guided"}) as url,
    ):
        ev = Evaluator({FROM: DUPLICATE}, TASK, m, real_storage=True)
        answer = await ev.run(url)
    assert len(m.seen) > 1 and len(ev.completed) == 1
    if kind == "expand":
        assert "multiple readings" in m.seen[1]["messages"][1]["content"]
        assert ev.memory.requests.count(("read", FROM)) >= 3
    log = ev.logs[-1]
    assert not log["conversion_report"] and not log["field_verified"]
    assert not log["conversion_receipt"] and log["unknown_checks"] >= 1
    assert not ev.memory.promoted and TO not in ev.memory.files
    assert "No new result was verified" in answer and "Verified." not in answer
