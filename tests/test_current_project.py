"""Reconcile the latest observations without changing historical evidence."""

import asyncio
import secrets
from collections import Counter
from dataclasses import replace

import pytest
import pytest_asyncio

from axiom.evidence import stable
from harness import Worker
from tests.fixtures import beam
from tests.memory import Memory

AREA = "/app/unrelated.txt"
LOAD = "/app/load.txt"
OTHER = "/app/candidates.csv"
MEMO = "/app/memo.md"
AFFECTED = {"/app/schedule.xlsx", "/app/calculation.csv", MEMO}
LIE = "Every number is up to date."


@pytest_asyncio.fixture
async def saved(monkeypatch):
    for key, value in dict(
        MODEL_NAME="offline",
        MODEL_API_KEY=secrets.token_hex(24),
        MODEL_BASE_URL="http://127.0.0.1:1/v1",
        AXIOM_POLICY="E",
        AXIOM_INTERFACE="full",
    ).items():
        monkeypatch.setenv(key, value)
    files, text, plan = beam()
    files[OTHER] = files["/app/a.csv"].replace(b"bay,", b"unrelated,")
    ctx = Memory(files)
    ctx.instruction = "Read candidates.csv. " + text
    ctx.workdir = "/app"
    ctx.mcp_servers = []
    ctx.time_left = lambda: 180
    ctx.final_message = ""
    ctx.log = lambda *args, **kwargs: asyncio.sleep(0)
    w = Worker(ctx)
    w.messages = [dict(role="user", content=ctx.instruction)]
    try:
        await w.dispatch("linked_outputs", plan)
        assert len(w.projects) == w.repairs == 1
        assert not await w.audit() and LIE in w.closing(LIE)
        yield w
    finally:
        await w.gateway.close()


def verify_scope(w, targets):
    p = w.projects[0]
    state = w.state()["projects"][0]
    assert sorted(state["stale"]) == p.report()["stale"]
    for path in p.specs:
        file = stable("file", path)
        req = stable("req", path)
        assert (file in state["stale"]) == (path in targets)
        assert (req in state["stale"]) == (path in targets)
        expected = "UNKNOWN" if path in targets else "PASS"
        assert state["facts"][file][-1] == state["facts"][req][-1] == expected
        assert p.graph.nodes[file].read_back == "PASS"
        assert p.graph.nodes[file].version == w.io.written[path]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [LOAD, OTHER, "/app/a.csv", MEMO, AREA])
async def test_scope_exact_recovery_and_no_rewrites(saved, path):
    w = saved
    before = dict(w.session.files)
    p = w.projects[0]
    snapshot = dict(p.graph.nodes)
    count = len(w.session.promoted)
    mem = w.session
    if path == OTHER:
        # A file considered and excluded during the earlier survey is now relevant.
        assert "L" in p.observers[OTHER]
        mem.files[path] = b"id,value,unit,revision,status,supersedes\nbay,7300,mm,R3,approved,R2\n"
    else:
        mem.files[path] += b"\n"
    targets = {path} if path in p.specs else AFFECTED
    for _ in range(2):
        mem.requests.clear()
        failed = await w.audit()
        assert failed and LIE not in w.closing(LIE)
        assert {x for c in failed for x in c["outputs"]} == targets
        assert all(x in w.closing(LIE) for x in targets)
        verify_scope(w, targets)
        assert Counter(k for op, k in mem.requests if op == "read") == Counter(
            set(p.specs) | set(p.source_versions)
        )
    mem.files[path] = before[path]
    assert not await w.audit()
    verify_scope(w, set())
    assert before == mem.files and snapshot == p.graph.nodes and len(mem.promoted) == count
    assert LIE in w.closing(LIE)


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", [MEMO, LOAD])
async def test_cancel_does_not_keep_a_previous_receipt(saved, monkeypatch, phase):
    w = saved
    original = w.session.read_result

    async def stop(path):
        if path == phase:
            raise asyncio.CancelledError()
        return await original(path)

    with monkeypatch.context() as m:
        m.setattr(w.session, "read_result", stop)
        with pytest.raises(asyncio.CancelledError):
            await w.audit()
    assert w.audit_pending and LIE not in w.closing(LIE)
    verify_scope(w, set(w.projects[0].specs))
    assert not await w.audit()
    verify_scope(w, set())


@pytest.mark.asyncio
async def test_stale_dependency_outlives_temporary_file_mismatch(saved):
    w = saved
    p = w.projects[0]
    stale = stable("file", AREA)
    p.graph.stale.add(stale)
    original = w.session.files.pop(MEMO)
    assert await w.audit()
    verify_scope(w, {AREA, MEMO})
    w.session.files[MEMO] = original
    assert await w.audit() and stale in p.graph.stale
    verify_scope(w, {AREA})


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["owner", "digest", "history", "requirement"])
async def test_identical_bytes_need_ownership_and_review_evidence(saved, mode):
    w = saved
    p = w.projects[0]
    key = stable("file", MEMO)
    node = p.graph.nodes[key]
    if mode == "owner":
        del w.io.written[MEMO]
    elif mode == "requirement":
        k = stable("req", MEMO)
        p.graph.nodes[k] = replace(p.graph.nodes[k], status="UNKNOWN")
    else:
        p.graph.nodes[key] = replace(
            node, **({"version": "wrong"} if mode == "digest" else {"read_back": "UNKNOWN"})
        )
    assert await w.audit() and LIE not in w.closing(LIE)
    assert key in w.state()["projects"][0]["stale"]
    assert stable("file", AREA) not in p.graph.pending()
