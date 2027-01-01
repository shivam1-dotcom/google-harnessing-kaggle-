"""A reviewed number still needs the same evidence at the moment of save."""

from dataclasses import replace

import pytest

from axiom.checks import State
from axiom.evidence import stable
from axiom.repair import Regression
from tests.test_quantity_contract import accept, offer
from tests.test_review_binding import COMMAND, FILES, LINE, OUTPUT, damage

TABLE = "/app/log.csv"
HEADER = "tag,distance [m],revision,status,supersedes\n"
OLD = "R-003,160,A,approved,\n"
NEW = "R-003,200,B,current,A\n"
COMMAND_TABLE = (
    "Read log.csv. For tag R-003, convert distance to km. Write the number and unit to force.txt."
)


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [OLD + NEW, NEW + OLD])
@pytest.mark.parametrize("policy", "CDE")
async def test_governing_and_masked_source_survive_audit(rows, policy):
    files = {TABLE: (HEADER + rows).encode()}
    q, mem = await offer(COMMAND_TABLE, dict(files), policy)
    assert q and q.verify(q.expected).state == State.PASS
    await accept(q)
    p = q.project
    fact = p.facts["v1"]
    assert len(fact.lineage) == len(fact.alternatives) == 1
    assert fact.alternatives[0].startswith("160 m @ ")
    assert q.receipt()
    assert mem.files[TABLE] == files[TABLE]
    assert mem.files[q.spec.path] == q.expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [
        "prior facts",
        "wrong alternative",
        "omit alternative",
        "wrong governing row",
        "revision",
        "source missing",
        "pending",
        "index",
        "relations",
        "incomplete",
        "output status",
        "output destination",
        "output inputs",
        "output digest",
        "readback",
        "requirement",
        "result frame",
        "result inputs",
        "result notation",
    ],
)
async def test_final_confirmation_requires_intact_audit(event):
    q, mem = await offer(COMMAND_TABLE, {TABLE: (HEADER + OLD + NEW).encode()})
    p = q.project
    g = p.graph
    original = p.facts["v1"]
    await accept(q)
    assert q.verify(q.expected).state == State.PASS and q.receipt()
    checkpoint = list(mem.requests)
    fact = p.facts["v1"]
    result = p.facts["result"]
    req = stable("req", q.spec.path)
    file = stable("file", q.spec.path)
    if event == "prior facts":
        fact = original
    elif event == "wrong alternative":
        fact = replace(fact, alternatives=("160 m @ uninspected",))
    elif event == "omit alternative":
        fact = replace(fact, alternatives=())
    elif event == "wrong governing row":
        fact = replace(fact, lineage=(fact.alternatives[0].split(" @ ")[1],))
    elif event == "revision":
        fact = replace(fact, revisions=("A",))
    elif event == "source missing":
        del g.nodes[fact.lineage[0]]
    elif event == "pending":
        g.unconfirmed.add(fact.id)
    elif event == "index":
        g.checked["calc/result"].add(fact.id)
    elif event == "relations":
        p.relations = (None,)
    elif event == "incomplete":
        p.incomplete.add(fact.id)
    elif event == "output status":
        g.nodes[req] = replace(g.nodes[req], status="UNKNOWN")
    elif event == "output destination":
        g.nodes[file] = replace(g.nodes[file], path="/app/unapproved.txt")
    elif event == "output inputs":
        g.nodes[file] = replace(g.nodes[file], dependencies=("v1",))
    elif event == "output digest":
        g.nodes[file] = replace(g.nodes[file], version="a" * 64)
    elif event == "readback":
        g.nodes[file] = replace(g.nodes[file], read_back="UNKNOWN")
    elif event == "requirement":
        g.nodes[req] = replace(g.nodes[req], predicate="Use a different row")
    elif event == "result frame":
        result = replace(result, frame="shadow")
    elif event == "result inputs":
        result = replace(result, lineage=())
    elif event == "result notation":
        result = replace(result, canonical_unit="s")
    else:
        raise AssertionError(event)
    g.nodes[fact.id] = p.facts[fact.id] = fact
    g.nodes[result.id] = p.facts[result.id] = result
    assert not q.receipt()
    assert q.verify(q.expected).state != State.PASS
    assert mem.requests == checkpoint
    assert mem.files[q.spec.path] == q.expected


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", "CDE")
@pytest.mark.parametrize(
    "event",
    [
        "swap fields",
        "replace all versions",
        "missing predecessor",
        "new request",
        "replacement bytes",
        "extra file",
        "incomplete",
    ],
)
async def test_preservation_callback_cannot_rebind_save(event, policy):
    q, mem = await offer(COMMAND, dict(FILES), policy)
    assert q and q.expected == LINE
    called = []

    async def retain(candidate):
        called.append(dict(candidate))
        if event == "replacement bytes":
            candidate[OUTPUT] = b"9.0\n"
        elif event == "extra file":
            candidate["/app/another.txt"] = LINE
        elif event == "incomplete":
            q.project.incomplete.add("v1")
        else:
            damage(q, event)
        return {}

    async def check(candidate):
        return await q.guard(candidate, retain)

    with pytest.raises(Regression):
        await q.project.first_save(check, dependencies=q.versions)
    assert called == [{OUTPUT: LINE}]
    assert mem.files == FILES and not mem.promoted
    assert not any(kind == "write" for kind, _ in mem.requests)
    assert not q.receipt()
