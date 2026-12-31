"""Multi-sheet revision links, authority, and exact cell targets."""

from decimal import Decimal
from io import BytesIO
from time import monotonic

import openpyxl
import pytest

from axiom.checks import State
from axiom.checks.reading import Reader
from axiom.checks.sources import resolve
from axiom.control import Budget, Scheduler
from tests.memory import project

FILE = "/app/orders.xlsx"
LOC = {"path": "orders.xlsx", "sheet": "West", "field": "Width", "match": {"part-id": "N1"}}
CELL = {"path": "orders.xlsx", "sheet": "West", "field": "Width", "cell": "B2", "unit_cell": "C2"}
END = ("/app/final.txt",)
TASK = "Read orders.xlsx. Find the approved size. Write final.txt."


def data(
    *,
    candidate="N1",
    linked="A",
    state="approved",
    hidden=False,
    issue="F",
    width=2,
    many=0,
    active="West",
    offset=0,
):
    book = openpyxl.Workbook()
    w = book.active
    w.title = "West"
    w.append(["part-id", "Width", "Unit", "Revision", "Status", "Supersedes"])
    w.append(["N1", 150, "cm", "A", "current", None])
    x = book.create_sheet("Log")
    for _ in range(offset):
        x.append(["Register"])
    x.append(["Part ID", "Width", "Unit", "Revision", "Status", "Supersedes"])
    x.append([candidate, width, "m", issue, state, linked])
    if hidden:
        x.sheet_state = "hidden"
    for i in range(many):
        book.create_sheet("Cover" + str(i)).append(["Notes"])
    book.active = book[active]
    f = BytesIO()
    book.save(f)
    book.close()
    return f.getvalue()


async def read(raw, loc, text=TASK):
    p, mem = project({FILE: raw}, text, "E")
    rows, partial = await Reader(p.io, p.budget).gather([loc], END)
    return resolve(rows, "m", incomplete=partial), rows, mem


@pytest.mark.parametrize(
    "options,answer",
    [
        ({}, 2),
        ({"active": "Log"}, 2),
        ({"offset": 3}, 2),
        ({"candidate": "N11"}, 1.5),
        ({"state": "draft"}, 1.5),
        ({"width": 1.5, "linked": None}, 1.5),
        ({"hidden": True}, None),
        ({"linked": None}, None),
        ({"issue": "A"}, None),
        ({"state": "obsolete"}, 1.5),
        ({"many": 8}, None),
        ({"many": 6}, 2),
        ({"state": "tentative"}, None),
    ],
)
@pytest.mark.asyncio
async def test_match_by_subject_reconciles_sheets(options, answer):
    value, rows, mem = await read(data(**options), LOC)
    assert value.value == (Decimal(str(answer)) if answer is not None else None)
    assert value.independent_count == 1
    assert len(rows) == len({r.source.id for r in rows})
    assert mem.requests == [("read", FILE)]
    if answer == 2:
        assert {r.source.revision for r in rows} == {"A", "F"}
        assert set(value.proven) == {r.source.id for r in rows if r.source.revision == "F"}


@pytest.mark.asyncio
async def test_cell_cannot_be_retargeted_but_explicit_pair_can_be_verified():
    value, _, _ = await read(data(), CELL)
    assert value.state == State.UNKNOWN
    p, _ = project({FILE: data()}, TASK, "E")
    rows, partial = await Reader(p.io, p.budget).gather([CELL, {**CELL, "sheet": "Log"}], END)
    assert len(rows) == 2 and resolve(rows, "m", incomplete=partial).value == 2


@pytest.mark.parametrize("loc", [LOC, CELL])
@pytest.mark.asyncio
async def test_respect_explicit_sheet_without_touching_unrequested_sibling(loc, monkeypatch):
    import axiom.checks.sources as sources

    visits = []
    original = sources.measurement_rows

    def capture(raw, book, name, **kwargs):
        visits.append(name)
        return original(raw, book, name, **kwargs)

    monkeypatch.setattr(sources, "measurement_rows", capture)
    task = "Consult orders.xlsx on sheet West. Use only this tab. Write final.txt."
    value, _, _ = await read(data(), loc, task)
    assert value.value == Decimal("1.5") and visits == ["West"]
    wrong, _, mem = await read(data(), dict(loc, sheet="Log"), task)
    assert wrong.state == State.UNKNOWN and not mem.requests and visits == ["West"]


@pytest.mark.parametrize(
    "restriction",
    ["Do not inspect the Log worksheet.", "The Log tab is restricted.", "Skip sheet West."],
)
@pytest.mark.asyncio
async def test_do_not_infer_unrestricted_permission(restriction):
    v, _, mem = await read(data(), LOC, TASK + " " + restriction)
    assert v.state == State.UNKNOWN and not mem.requests


@pytest.mark.asyncio
async def test_search_is_mandatory_inside_the_closing_reserve_and_cached(monkeypatch):
    p, m = project({FILE: data(many=3)}, TASK, "E")
    b = Budget(120, 200_000, started=monotonic() - 112)
    assert 1 < b.left < b.reserve
    calls = []
    load = openpyxl.load_workbook

    def traced(*args, **kwargs):
        calls.append(1)
        return load(*args, **kwargs)

    monkeypatch.setattr(openpyxl, "load_workbook", traced)
    reader = Reader(p.io, b, Scheduler(True, family_cap=0))
    for _ in range(15):
        rows, partial = await reader.gather([LOC], END)
        assert resolve(rows, "m", incomplete=partial).value == 2
    assert m.requests == [("read", FILE)] and len(calls) == 2
    assert reader.schedule.done["revision-required"] == 15
    assert reader.schedule.done["revision-links"] == 0


@pytest.mark.asyncio
async def test_reusing_cache_does_not_reuse_a_changed_package():
    p, mem = project({FILE: data()}, TASK, "E")
    cache = {}
    for n in (2, 3, 2):
        mem.files[FILE] = data(width=n)
        rows, partial = await Reader(p.io, p.budget, parsed=cache).gather([LOC], END)
        assert resolve(rows, "m", incomplete=partial).value == n
    assert mem.requests == [("read", FILE)] * 3
