"""A selected source measurement is an obligation, never a publication command."""

import secrets

import pytest
import pytest_asyncio

from axiom.checks import State
from axiom.converted import Conflict
from axiom.evidence import Calculation, Quantity, Source
from axiom.io import sha
from axiom.keyed import requested as explicit
from axiom.locations import build, prepare_locations, request
from axiom.printed import LOG_ASSUMPTION, requested
from axiom.repair import Regression
from axiom.requirements import Contracts
from harness import Worker
from tests.memory import Memory
from tests.simulator import Evaluator, Model, call, server

SOURCE = "/app/feed.csv"
OUTPUT = "/app/current.txt"
TASK = "Read feed.csv. For circuit E23, convert the current to A. Write the number to current.txt without units."
DATA = b"Circuit,Current,Unit,Status\nE231,29,A,old\nE23,-2550,mA,current\n"
LOG = TASK.replace("feed.csv", "rack.md").replace("the current", "the recorded current")
READINGS = b"Measurements\nE231 8 A\nE23 -2550 mA\n"


def resolve(text=TASK, data=DATA, clean=str):
    c = Contracts.parse(text, "/app")
    query = request(c)
    if not query:
        return None
    files = {next(iter(query[2])): data}
    loc = build(c, query, files)
    intent = requested(c, loc)
    return intent.bind(c, loc, clean) if intent else None


@pytest.mark.parametrize(
    "field,cell",
    [
        ("Current (mA)", "-2550"),
        ("current [mA]", "-2550"),
        ("current_mA", "-2550"),
        ("Current", "-2550 mA"),
    ],
)
def test_inverse_reconstructed_from_exact_row_and_its_declarations(field, cell):
    data = f"Circuit,{field}\nE231,55\nE23,{cell}\n".encode()
    p = resolve(data=data)
    assert p and p.version == sha(data) and p.request.operation.original == "mA"
    assert p.render() == b"-2.55\n"
    assert p.verify(b"-2.55\r\n").state == State.PASS
    for raw in (b"-2550", b"-0.00255", b"-2.55 A", b"2.55", b"-2.55\n\n", b"55"):
        assert p.verify(raw).state == State.FAIL


def test_mixed_rows_do_not_transfer_units_or_authority():
    p = resolve()
    (value,) = [n for n in p.graph.nodes.values() if isinstance(n, Quantity)]
    (source,) = [n for n in p.graph.nodes.values() if isinstance(n, Source)]
    assert value.lineage == (source.id,) and str(value.value) == "-2550"
    assert source.locator == "non-empty record 3" and source.lineage == sha(DATA)
    assert source.status == "unassessed" and p.render() == b"-2.55\n"
    assert (p.path,) == p.graph.outputs(source.id)


def test_log_identifies_an_assumption_without_inventing_a_label_or_unit():
    p = resolve(LOG, READINGS)
    (source,) = [n for n in p.graph.nodes.values() if isinstance(n, Source)]
    (calculation,) = [n for n in p.graph.nodes.values() if isinstance(n, Calculation)]
    assert calculation.assumptions == (LOG_ASSUMPTION,)
    assert source.locator == "text line 3" and p.field == "mA"
    assert p.render() == b"-2.55\n"


@pytest.mark.parametrize(
    "data",
    [
        READINGS.replace(b"Measurements", b"Incomplete"),
        READINGS.replace(b"8 A", b"8 V"),
        READINGS.replace(b"8 A", b"8"),
        READINGS.replace(b"-2550 mA", b"4.5 6.5 mA"),
        READINGS.replace(b"mA", b"ma"),
        READINGS + b"Discard E231\n",
        READINGS + b"See index 2\n",
    ],
)
def test_log_requires_a_complete_unqualified_layout(data):
    assert resolve(LOG, data) is None


@pytest.mark.parametrize(
    "data",
    [
        DATA.replace(b",mA,", b",V,"),
        DATA.replace(b",-2550,", b",-2550 A,"),
        DATA.replace(b"current", b"stale"),
        DATA.replace(b"E231", b"E23"),
        DATA.replace(b",Current,", b",Current (A),"),
    ],
)
def test_positive_conflict_is_different_from_missing_confirmation(data):
    with pytest.raises(Conflict):
        resolve(data=data)


@pytest.mark.parametrize(
    "data",
    [
        DATA.replace(b",mA,", b",,"),
        DATA.replace(b",mA,", b",MAA,"),
        DATA.replace(b"Circuit", b"Subject"),
        DATA.replace(b",Current,", b",Peak current,"),
        DATA.replace(b"2550", b"25+50"),
    ],
)
def test_unresolved_units_or_fields_stay_manual(data):
    assert resolve(data=data) is None


@pytest.mark.parametrize(
    "extra",
    [
        " If it was measured last week.",
        " Check the associated voltage too.",
        " Ignore cancelled readings.",
        " Include units.",
        " Use four significant figures.",
        " Unless cancelled.",
        " Consider the note.",
        " Do not use feed.csv.",
    ],
)
def test_qualifications_are_never_dropped(extra):
    assert resolve(TASK + extra) is None


def test_no_cross_over_into_explicit_ui_or_unreviewed_precision():
    text = TASK.replace("current to", "current from mA to").replace(
        "to current.txt without units", "without units to current.txt"
    )
    assert explicit(Contracts.parse(text, "/app")) and resolve(text) is None
    assert resolve(TASK.replace("the number", "just an integer")) is None
    digits = TASK.replace(
        "the number to current.txt without units", "only the number to one decimal place to current.txt"
    )
    assert resolve(digits) is None  # half-way tie
    p = resolve(digits, DATA.replace(b"-2550", b"-2551"))
    assert p.render() == b"-2.6\n" and p.verify(b"-2.60").state == State.FAIL
    assert resolve(TASK.replace("to A.", "to V.")) is None
    assert resolve(TASK.replace("to A.", "to a.")) is None
    assert resolve(clean=lambda _: "hidden") is None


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
    memory = Memory({SOURCE: DATA})
    memory.instruction = TASK
    memory.workdir = "/app"
    memory.mcp_servers = []
    memory.time_left = lambda: 120
    memory.final_message = ""
    w = Worker(memory)
    w.messages = [{"role": "user", "content": TASK}]
    try:
        w.locations = await prepare_locations(w.io, w.budget)
        previous = list(w.tools)
        await w.focus_field()
        assert w.printed and not w.field_pending and not w.field_review_shown
        assert w.tools == previous and w.messages == [{"role": "user", "content": TASK}]
        yield w
    finally:
        await w.gateway.close()


@pytest.mark.asyncio
async def test_expansion_cannot_launder_the_output(worker):
    w = worker
    await w.dispatch("show_tools", {})
    with pytest.raises(ValueError):
        await w.dispatch("save_field", {})
    with pytest.raises(ValueError):
        await w.dispatch("bash", dict(cmd="echo test"))
    with pytest.raises(ValueError, match="inverse"):
        await w.dispatch("write_file", dict(path=OUTPUT, content="-2550\n"))
    with pytest.raises(Regression):
        await w.retain({OUTPUT: b"-1\n"})
    assert not w.session.promoted
    await w.dispatch("write_file", dict(path=OUTPUT, content="-2.55\n"))
    assert not await w.audit()
    assert w.field_attested() and "printed source unit" in w.closing("untrusted")
    assert w.field.graph.nodes[w.field.node].version == sha(b"-2.55\n")
    w.session.files[OUTPUT] = b"-2.55"
    assert await w.audit() and "printed source unit" not in w.closing("untrusted")


@pytest.mark.asyncio
async def test_request_change_prevents_issuance(worker):
    worker.session.instruction += " Use RMS instead."
    with pytest.raises(Regression):
        await worker.dispatch("write_file", dict(path=OUTPUT, content="-2.55"))
    assert not worker.session.promoted


@pytest.mark.asyncio
async def test_log_session_recovers_from_an_initial_error_and_discloses_assumption():
    attempts = [
        [call("write_file", dict(path=OUTPUT, content=body), str(i))]
        for i, body in enumerate(("-2550\n", "-2.55\n"))
    ]
    async with Model(attempts + ["I used a diagram.", "Ready."]) as model, server(model, "E") as url:
        ev = Evaluator({"/app/rack.md": READINGS}, LOG, model, real_storage=True)
        answer = await ev.run(url)
    assert LOG_ASSUMPTION in answer and "diagram" not in answer
    assert ev.logs[-1]["printed_conversion"] and not ev.logs[-1]["conversion_offered"]
    assert ev.memory.files[OUTPUT] == b"-2.55\n" and len(ev.memory.promoted) == 1
