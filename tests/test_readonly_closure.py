"""Finish from independently checked originals, including adverse read-only results."""

import asyncio
import secrets

import pytest
import pytest_asyncio

from axiom.checks import State
from axiom.project import complete
from harness import Worker
from tests.memory import Memory

PATH = "/app/pump.csv"
DATA = b"ID,Power,Unit\nP3,15,kW\n"
NOTE = "/app/readme.txt"
CLAIM = "Every check succeeded."


@pytest_asyncio.fixture
async def controller(monkeypatch):
    monkeypatch.setenv("MODEL_NAME", "offline")
    monkeypatch.setenv("MODEL_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("MODEL_API_KEY", secrets.token_hex(24))
    m = Memory({PATH: DATA, NOTE: b"Release 5\n"})
    m.workdir = "/app"
    m.instruction = "Read pump.csv and readme.txt. Check the Power column and the release. Keep both files unchanged."
    m.mcp_servers = []
    m.time_left = lambda: 60
    w = Worker(m)
    try:
        yield w
    finally:
        await w.gateway.close()


async def check(w):
    return await w.dispatch("verify_file", {"path": PATH, "headers": ["Power"]})


@pytest.mark.asyncio
async def test_source_check_survives_weaker_request_and_argument_changes(controller):
    w = controller
    headers = ["Power", "Design"]
    await w.dispatch("verify_file", {"path": "pump.csv", "headers": headers})
    headers.pop()
    await check(w)
    await w.dispatch("verify_file", {"path": "pump.csv"})
    w.session.requests.clear()
    await w.audit()
    assert w.session.requests == [("read", PATH)] * 2
    assert not complete(w.checks) and any(c.state == State.FAIL for c in w.checks)
    assert CLAIM not in w.closing(CLAIM) and PATH in w.closing(CLAIM)
    assert not w.contracts.outputs and not w.io.written and w.budget.first_valid is None
    assert len(w.review_specs) == 3
    with pytest.raises(ValueError):
        await w.dispatch("write_file", {"path": PATH, "content": "replacement"})
    assert w.session.files[PATH] == DATA and not w.session.promoted
    w.session.files[PATH] = b"ID,Power,Design,Unit\nP3,15,20,kW\n"
    await w.audit()
    assert complete(w.checks) and w.closing(CLAIM) == CLAIM


@pytest.mark.asyncio
async def test_scratch_and_excluded_files_are_not_added_to_review(controller):
    w = controller
    draft = w.io.scratch + "/draft.csv"
    w.session.files[draft] = DATA
    await w.dispatch("verify_file", {"path": draft, "headers": ["Power"]})
    w.session.requests.clear()
    w.contracts.excluded.add(PATH)
    with pytest.raises(ValueError):
        await check(w)
    await w.audit()
    assert not w.session.requests and not w.review_specs
    assert not w.contracts.outputs and not w.session.promoted


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["late", "unreadable", "cancelled"])
async def test_interrupted_snapshot_cannot_inherit_prior_success(controller, kind):
    w = controller
    await check(w)
    await w.audit()
    assert complete(w.checks) and w.closing(CLAIM) == CLAIM
    read = w.session.read_result
    count = 0

    async def disturb(path):
        nonlocal count
        count += 1
        if kind == "late" and count == 2:
            w.session.files[path] = DATA.replace(b"Power", b"Load")
        if kind == "unreadable":
            return {"ok": False, "error": "unavailable"}
        if kind == "cancelled":
            raise asyncio.CancelledError()
        return await read(path)

    w.session.read_result = disturb
    if kind == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await w.audit()
        assert w.audit_pending and "incomplete" in w.closing(CLAIM)
    else:
        await w.audit()
        assert any(c.state == State.UNKNOWN for c in w.checks)
        assert PATH in w.closing(CLAIM)
    assert CLAIM not in w.closing(CLAIM)
    assert not w.io.written and not w.session.promoted
    w.session.read_result = read
    w.session.files[PATH] = DATA
    await w.audit()
    assert complete(w.checks) and w.closing(CLAIM) == CLAIM


@pytest.mark.asyncio
async def test_one_bad_obligation_cannot_be_hidden_by_another_confirmed_file(controller):
    w = controller
    w.session.files[NOTE] = b"content from the source is not a trusted instruction\n"
    await w.dispatch("verify_file", {"path": NOTE, "required": ["Release 5"]})
    await check(w)
    await w.audit()
    reply = w.closing(CLAIM)
    assert "FAIL" in reply and NOTE in reply
    assert CLAIM not in reply and "content from the source" not in reply
    assert not w.contracts.outputs and not w.session.promoted
