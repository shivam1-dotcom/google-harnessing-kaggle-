"""An explicit hold for a missing or ambiguous register ID is binding on all file tools."""

import pytest

from axiom.checks import State
from axiom.projection import Coverage
from axiom.requirements import Contracts
from tests.memory import project
from tests.simulator import Evaluator, Model, call, server

REQUEST = (
    "Use stock.csv. Copy ref IDs AX3, AX5 in this order. Write picked.csv with columns ref, grade. "
    "If any requested ID is missing or duplicated, write no file. Name that ID in your answer."
)
SRC = "/app/stock.csv"
OUT = "/app/picked.csv"
GOOD = b"ref,grade\nAX3,A\nAX5,B\n"
WRONG = {"path": "picked.csv", "content": "ref,grade\nAX3,A\n"}


def bind(request):
    return Coverage.bind(Contracts.parse(request, "/app"))


@pytest.mark.parametrize(
    "tail",
    [
        "If any key is absent or repeated, create no output and state the gaps.",
        "When an ID is missing, save no file and flag the problem.",
        "If a listed identifier is not found, do not create a report.",
        "If one requested record is duplicated, never save the output and identify it in the reply.",
        "When any requested ID is not unique, produce no file. Explain.",
        "If a record is missing or repeated, then issue no file and explain why.",
    ],
)
def test_positive_holds(tail):
    condition = bind(REQUEST.split("If any", 1)[0] + tail)
    assert condition and condition.path == OUT and condition.source == SRC
    assert condition.ids == ("AX3", "AX5") and condition.field == "ref"


@pytest.mark.parametrize(
    "tail",
    [
        "If a given quantity is missing, omit only that item.",
        "Write no file before reviewing all records.",
        "If any ID is missing, create no file unless directed by the owner.",
        "If any ID is missing, create a file and list gaps.",
        "If any ID is missing, do not create a report with unsupported facts.",
        "When an ID is repeated, use the governing record.",
        "If any request was repeated, decline.",
        "If any input is stale, write no output.",
    ],
)
def test_no_broad_prohibition(tail):
    assert bind(REQUEST.split("If any", 1)[0] + tail) is None


@pytest.mark.asyncio
async def test_version_and_failure_states():
    condition = bind(REQUEST)
    obj, mem = project({SRC: GOOD}, REQUEST)
    versions = {}
    await condition.require(obj.io, versions)
    assert set(versions) == {SRC}
    mem.files[SRC] = GOOD + b"AX6,C\n"
    with pytest.raises(ValueError, match="changed"):
        await condition.require(obj.io, versions)
    mem.files[SRC] = GOOD + b"AX5,D\n"
    check, hold = await condition.review(obj.io, b"unauthorized")
    assert hold and check.state == State.FAIL
    del mem.files[SRC]
    check, hold = await condition.review(obj.io, None)
    assert not hold and check.state == State.UNKNOWN


@pytest.mark.asyncio
@pytest.mark.parametrize("menu", ["full", "guided"])
@pytest.mark.parametrize("kind", ["missing", "duplicated", "clear"])
async def test_controlled_write_after_subset_query(menu, kind):
    raw = GOOD
    if kind == "missing":
        raw = raw.replace(b"AX5", b"AX6")
    elif kind == "duplicated":
        raw += b"AX5,C\n"
    query = dict(path="stock.csv", id_field="ref", ids=["AX3"])
    save = WRONG if kind != "clear" else {**WRONG, "content": GOOD.decode()}
    actions = [
        [call("table_rows", query, "inspect")],
        [call("write_file", save, "save")],
        "Reviewed.",
        "Reviewed.",
    ]
    async with Model(actions) as model, server(model, "E", injected={"AXIOM_INTERFACE": menu}) as url:
        ev = Evaluator({SRC: raw}, REQUEST, model)
        reply = await ev.run(url)
    assert ev.memory.files[SRC] == raw
    if kind == "clear":
        assert ev.memory.files[OUT] == GOOD and ev.logs[-1]["check_failures"] == 0
    else:
        assert OUT not in ev.memory.files and not ev.memory.promoted
        assert "AX5" in reply and kind in reply.lower()
        assert ev.logs[-1]["check_failures"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw,allowed",
    [
        (GOOD, True),
        (GOOD.replace(b"AX5", b"AX6"), False),
        (GOOD + b"AX5,duplicate\n", False),
        (b"no,matching,heading\n", False),
    ],
)
async def test_shell_must_clear_the_same_prerequisite(raw, allowed):
    # The simulator accepts only this diagnostic command. No generated shell
    # runs on the test host. A real shell could otherwise write the held file.
    actions = [[call("bash", {"command": "pwd"}, "diagnostic")], "Reviewed.", "Reviewed."]
    async with Model(actions) as model, server(model, "E", injected={"AXIOM_INTERFACE": "full"}) as url:
        ev = Evaluator({SRC: raw}, REQUEST, model)
        await ev.run(url)
    reached = [f for f in ev.frames if f["type"] == "exec" and f.get("command") == "pwd"]
    assert bool(reached) == allowed
    assert ev.memory.files[SRC] == raw and OUT not in ev.memory.files
