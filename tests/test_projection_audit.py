"""One final observation pair per publication, with no authorization from stale history."""

import asyncio
from dataclasses import replace

import pytest
import pytest_asyncio

from axiom.checks import State
from axiom.io import sha
from harness import Worker
from tests import test_printed as example
from tests import test_projection as table
from tests.memory import Memory

worker = example.worker
SAVED = b"-2.55\n"
SOURCE = example.SOURCE
TARGET = example.OUTPUT


@pytest_asyncio.fixture
async def issued(worker):
    await worker.dispatch("show_tools", {})
    await worker.dispatch("write_file", dict(path=TARGET, content=SAVED.decode()))
    assert not await worker.audit() and worker.field_attested()
    return worker


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "bad"),
    [
        (TARGET, SAVED[:-1]),
        (TARGET, SAVED.replace(b"\n", b"\r\n")),
        (TARGET, b"2.55\n"),
        (TARGET, None),
        (SOURCE, example.DATA.replace(b"mA", b"uA")),
        (SOURCE, example.DATA + b"\n"),
        (SOURCE, None),
    ],
)
async def test_review_checks_the_pair_once_and_recovers_after_exact_restoration(issued, path, bad):
    w = issued
    p = w.field
    memory = w.session
    original = memory.files.pop(path)
    if bad is not None:
        memory.files[path] = bad
    assert await w.audit() and not w.field_attested() and p.node in p.graph.stale
    assert p.verify(SAVED).state != State.PASS
    assert p.current(p.version).state == State.PASS and p.node in p.graph.stale
    assert w.io.written[TARGET] == p.graph.nodes[p.node].version == sha(SAVED)
    memory.files[path] = original
    start = len(memory.requests)
    assert not await w.audit() and w.field_attested() and p.node not in p.graph.stale
    assert sorted(memory.requests[start:]) == sorted([("read", SOURCE), ("read", TARGET)])
    assert len(memory.promoted) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [SOURCE, TARGET])
async def test_interrupted_review_does_not_inherit_a_success(issued, path, monkeypatch):
    w = issued
    original = w.session.read_result

    async def interrupt(name):
        if name == path:
            raise asyncio.CancelledError()
        return await original(name)

    with monkeypatch.context() as m:
        m.setattr(w.session, "read_result", interrupt)
        with pytest.raises(asyncio.CancelledError):
            await w.audit()
    assert w.audit_pending and not w.field_attested()
    assert w.field.node in w.field.graph.stale and "verified" not in w.closing("verified")
    assert not await w.audit() and w.field_attested()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["version", "readback", "identity", "receipt", "ancestor"])
async def test_semantics_cannot_replace_missing_provenance(issued, fault):
    w = issued
    p = w.field
    graph = p.graph
    node = graph.nodes[p.node]
    if fault == "receipt":
        del w.io.written[p.path]
    elif fault == "ancestor":
        graph.stale.update(node.dependencies)
    else:
        attrs = {
            "version": dict(version=sha(b"forged")),
            "readback": dict(read_back="UNKNOWN"),
            "identity": dict(path="/app/unrelated.txt"),
        }
        graph.nodes[p.node] = replace(node, **attrs[fault])
    assert await w.audit() and not w.field_attested()
    assert p.node in graph.stale and len(w.session.promoted) == 1
    assert "verified" not in w.closing("Both files were verified unchanged.")


@pytest.mark.asyncio
async def test_evidence_of_a_second_delivery_survives_a_failure(worker):
    second = table.TASK.replace("log.csv", "aux.csv").replace("request.tsv", "second.tsv")
    ctx = Memory({table.PATH: table.RAW, "/app/aux.csv": table.RAW})
    ctx.instruction = table.TASK + " " + second
    ctx.workdir = "/app"
    ctx.time_left = lambda: 120
    ctx.mcp_servers = []
    ctx.final_message = ""
    w = Worker(ctx)
    try:
        for path, target in [(table.PATH, table.DEST), ("/app/aux.csv", "/app/second.tsv")]:
            await w.dispatch("table_rows", dict(path=path, save_to=target, **table.QUERY))
        left, right = w.projections.values()
        assert not await w.audit()
        ctx.files[table.DEST] = table.EXPECTED.rstrip()
        assert await w.audit()
        assert left.node in left.graph.stale and right.node not in right.graph.stale
        assert "verified" not in w.closing("All verified.")
        ctx.files[table.DEST] = table.EXPECTED
        assert not await w.audit()
        assert left.node not in left.graph.stale and right.node not in right.graph.stale
        assert len(ctx.promoted) == 2
    finally:
        await w.gateway.close()
