"""Require all independent file witnesses for an explicitly ordered result."""

import secrets
from dataclasses import replace

import pytest
import pytest_asyncio

from axiom.checks import State
from axiom.io import sha
from axiom.locations import prepare_locations
from axiom.ordered import bind
from axiom.repair import Regression
from harness import Worker
from tests.memory import Memory, project
from tests.simulator import Evaluator, Model, call, server

SOURCES = {
    "/app/warehouse.csv": b"Member,Lot\nZ920,AB\nZ92,07\n",
    "/app/order.tsv": b"Lot\tMember\n010\tZ92\n",
}
TARGET = "/app/result.txt"
TEXT = "Read warehouse.csv and order.tsv. For member Z92, write the Lot codes to result.txt, in input order, one per line."
RAW = b"07\n010\n"
pytestmark = pytest.mark.asyncio


async def proof(text=TEXT, sources=None):
    p, m = project(SOURCES if sources is None else sources, text)
    c = p.io.contracts
    loc = await prepare_locations(p.io, p.budget)
    return bind(c, loc, lambda x: x) if loc else None


@pytest.mark.parametrize(
    "order,expected",
    [
        ("in input order", RAW),
        ("in file order", RAW),
        ("in reverse source order", b"010\n07"),
        ("order then warehouse", b"010\r\n07\r\n"),
        ("warehouse file followed by order file", RAW),
    ],
)
async def test_line_identity_links_both_registered_observations(order, expected):
    p = await proof(TEXT.replace("in input order", order))
    assert p and set(p.versions) == set(SOURCES)
    assert p.verify(expected).state == State.PASS
    assert len(p.graph.upstream[p.node]) == 2
    assert len(p.verify(expected).evidence) == 2
    p.saved(expected)
    assert p.graph.nodes[p.node].version == sha(expected)
    for name in p.versions:
        p.reconcile({**p.versions, name: "replaced"}, True)
        assert p.node in p.graph.stale
        p.reconcile(p.versions, True)
        assert p.node not in p.graph.stale
    p.reconcile(p.versions, False)
    assert p.node in p.graph.stale


@pytest.mark.parametrize(
    "raw",
    [
        b"7\n010\n",
        b"07\n10\n",
        b"07\n010\n\n",
        b"07\n",
        b"010\n07\n",
        b"07 010",
        b"07\n010\n0",
        b"07\r010",
        b"07\n010 ",
        b"\x0007\n010",
        b"\xff",
        None,
        b"",
        b"07\nAB",
    ],
)
async def test_a_different_representation_cannot_satisfy_the_ordered_request(raw):
    p = await proof()
    assert p.verify(raw).state == State.FAIL
    with pytest.raises(ValueError):
        p.saved(raw)
    assert p.graph.nodes[p.node].read_back == "UNKNOWN"


@pytest.mark.parametrize(
    "old,new",
    [
        ("and order", "or order"),
        ("codes", "converted"),
        ("Lot", "Lot and Member"),
        ("write", "summarize"),
        ("member Z92", "tag Z92"),
        ("Lot", "member"),
        ("one per line", "without repeats"),
        ("one per line", "one per line. Also compute the total"),
        ("in input order", "in width order"),
        ("in input order", "order then order"),
        ("in input order", "by date"),
        ("in input order", "upper followed by lower"),
        ("in input order", "first then later"),
        ("result.txt", "result.md"),
        ("one per line", "one per line. If available"),
        ("Read", "Do not read"),
        ("one per line", "one per line. Do not read warehouse.csv"),
        ("Lot", "largest Lot"),
        ("the Lot codes", "the Lot codes in cm"),
    ],
)
async def test_broader_requests_remain_available_for_manual_work(old, new):
    assert await proof(TEXT.replace(old, new)) is None


@pytest.mark.parametrize(
    "bad",
    [
        b"Member,Lot\nZ92,07\nZ92,12\n",
        b"Member,Lot\nZ93,07\n",
        b"Lot,Member\nZ92,07\n",
        b"Member,Lot,LOT\nZ92,07,07\n",
        b"Member,Lot\nZ92,Z92\n",
        b"Member,Lot\nZ92,=1+1\n",
        b"Member,Lot\nZ92,\n",
        b"Member,Lot\nZ92,one two\n",
        b"Member,Lot\nZ92,07\nother,entry,extra\n",
        b"Member,Lot\nZ92,07\nMember,Lot\n",
    ],
)
async def test_malformed_or_indeterminate_tables_do_not_bind(bad):
    assert not await proof(sources={**SOURCES, "/app/warehouse.csv": bad})


async def test_one_mismatch_in_a_shared_location_packet_disables_the_check():
    p, _ = project(SOURCES, TEXT)
    loc = await prepare_locations(p.io, p.budget)

    def clean(t):
        return t.replace("010", "hidden")

    assert bind(p.io.contracts, loc, clean) is None
    for v in [
        replace(loc, registers=()),
        replace(loc, count=1),
        replace(loc, versions={**loc.versions, "/app/order.tsv": "wrong"}),
    ]:
        assert not bind(p.io.contracts, v, lambda t: t)


@pytest_asyncio.fixture
async def worker(monkeypatch):
    for k, v in dict(
        MODEL_API_KEY=secrets.token_hex(24),
        MODEL_BASE_URL="http://127.0.0.1:1/v1",
        MODEL_NAME="offline",
        AXIOM_POLICY="E",
        AXIOM_INTERFACE="guided",
    ).items():
        monkeypatch.setenv(k, v)
    memory = Memory(SOURCES)
    memory.instruction = TEXT
    memory.workdir = "/app"
    memory.mcp_servers = []
    memory.time_left = lambda: 120
    memory.final_message = ""
    w = Worker(memory)
    w.messages = [{"role": "user", "content": TEXT}]
    try:
        w.locations = await prepare_locations(w.io, w.budget)
        await w.focus_field()
        assert w.ordered
        yield w
    finally:
        await w.gateway.close()


async def test_output_obligation_is_sticky_across_menu_changes_and_later_verification(worker):
    w = worker
    await w.dispatch("show_tools", {})
    for checking in (True, False):
        with pytest.raises(Regression):
            await w.retain({TARGET: b"010\n07\n"}, check_files=checking)
    versions = await w.retain({TARGET: RAW})
    assert versions == {k: sha(v) for k, v in SOURCES.items()}
    await w.dispatch("write_file", dict(path=TARGET, content=RAW.decode()))
    await w.dispatch("verify_file", dict(path=TARGET))
    assert not await w.audit()
    assert w.ordered.node not in w.ordered.graph.stale
    assert "each line was checked" in w.closing()
    w.session.files[TARGET] = b"07\n10\n"
    assert await w.audit()
    assert w.ordered.node in w.ordered.graph.stale
    assert "each line was checked" not in w.closing()


@pytest.mark.parametrize("path", [TARGET, *SOURCES])
async def test_current_content_and_all_sources_must_remain_available(worker, path):
    await worker.dispatch("write_file", dict(path=TARGET, content=RAW.decode()))
    del worker.session.files[path]
    assert await worker.audit()
    assert worker.ordered.node in worker.ordered.graph.stale
    assert "each line was checked" not in worker.closing()


async def test_changed_instruction_prevents_promotion(worker):
    worker.session.instruction += " Also provide a total."
    with pytest.raises(Regression):
        await worker.dispatch("write_file", dict(path=TARGET, content=RAW.decode()))
    assert not worker.session.promoted


async def test_publication_with_distinct_named_sources_and_same_value_repeats_both():
    files = {**SOURCES, "/app/order.tsv": b"Member\tLot\nZ92\t07\n"}
    script = [
        [call("write_file", dict(path=TARGET, content=raw), str(i))]
        for i, raw in enumerate(("07\n", "07\n07\n"))
    ]
    async with Model(script + ["Saved.", "Review."]) as m, server(m, "E") as url:
        ev = Evaluator(files, TEXT, m, real_storage=True)
        answer = await ev.run(url)
    assert "each line was checked" in answer and ev.logs[-1]["ordered_inputs"] == 2
    assert ev.memory.files[TARGET] == b"07\n07\n" and len(ev.memory.promoted) == 1
